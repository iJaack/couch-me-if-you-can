"""Prepare and attach optional text subtitles for the private cache."""

import argparse
from contextlib import contextmanager
from difflib import SequenceMatcher
import fcntl
from fractions import Fraction
from html import escape, unescape
from http.client import HTTPSConnection, HTTPException
from itertools import groupby
import json
import math
import os
from pathlib import Path
import re
from statistics import median
import struct
import subprocess
import tempfile
import textwrap
import unicodedata
from urllib.parse import urlencode, urlsplit
import paths


LANGUAGES = {'it':'ita','ita':'ita','italian':'ita','italiano':'ita',
             'en':'eng','eng':'eng','english':'eng','inglese':'eng',
             'es':'spa','spa':'spa','spanish':'spa','español':'spa','spagnolo':'spa'}
PREFERRED_CODES = ('ita','eng')
CODES = (*PREFERRED_CODES, 'spa')
WHISPER_LANGUAGES = {'eng': 'en', 'ita': 'it', 'spa': 'es', 'ja': 'ja', 'jpn': 'ja'}
WHISPER = '/opt/homebrew/bin/mlx_whisper'
MLX_PYTHON = '/opt/homebrew/bin/python3'
TEXT_CODECS = {'ass','ssa','subrip','webvtt','mov_text','text'}
MAX_BYTES = 2_000_000
ADDON_HOST = 'opensubtitles-v3.strem.io'
CAPTION_HOST = 'subs5.strem.io'
CUE = re.compile(r'^((?:\d{2,}:)?\d{2}:\d{2}\.\d{3}) --> ((?:\d{2,}:)?\d{2}:\d{2}\.\d{3})(?: .*)?$',re.M)


def language(value):
    return LANGUAGES.get(re.split(r'[-_]',str(value).strip().lower(),maxsplit=1)[0])



def track_language(track):
    # Normalize ISO tags the same way as audio and original title metadata.
    from cache_media import normalize_language
    return normalize_language((track.get('tags') or {}).get('language'))

def sidecars(video):
    prefix = video.stem + '.'
    return [path for path in video.parent.glob(prefix + '???.vtt')
            if re.fullmatch(r'[a-z]{3}', path.name[len(prefix):-4])]


def sidecar(video, code):
    return video.with_suffix('.'+code+'.vtt')


@contextmanager
def media_lock(media):
    with (media.parent/'subtitle.lock').open('a') as lock:
        fcntl.flock(lock,fcntl.LOCK_EX)
        yield


def seconds(timestamp):
    total = 0
    for part in timestamp.split(':'):
        total = 60 * total + float(part)
    return total


def valid(path, duration):
    if not path.is_file() or not 0 < path.stat().st_size <= MAX_BYTES:
        return False
    data = path.read_text(encoding='utf-8-sig')
    timings = CUE.findall(data)
    return data.startswith('WEBVTT\n') and bool(timings) and all(
        0 <= seconds(start) < seconds(end) <= duration + 2 for start,end in timings)


def retime(path, duration, rate, offset):
    def timestamp(time):
        milliseconds = round(max(0, min(duration, (seconds(time) - offset) / rate)) * 1000)
        total, fraction = divmod(milliseconds, 1000)
        hours, remainder = divmod(total, 3600)
        minutes, whole = divmod(remainder, 60)
        return f'{hours:02}:{minutes:02}:{whole:02}.{fraction:03}'

    def cue(match):
        settings = match[0][match.end(2) - match.start():]
        return f'{timestamp(match[1])} --> {timestamp(match[2])}{settings}'

    path.write_text(CUE.sub(cue, path.read_text(encoding='utf-8-sig')), encoding='utf-8')
    return valid(path, duration)


def conversion(ffmpeg, source, output, stream, source_format=None):
    demux = ['-f',source_format] if source_format else []
    return [ffmpeg,'-nostdin','-v','error','-y',*demux,'-i',str(source),
            '-map',stream,'-c:s','webvtt','-fs',str(MAX_BYTES),'-f','webvtt',str(output)]


def words(text):
    plain = re.sub(r'<[^>]+>|\[[^]]+\]|\([^)]*\)', ' ', text)
    normalized = unicodedata.normalize('NFKC', unescape(plain)).casefold().replace('’', "'")
    return re.findall(r"[^\W_]+(?:'[^\W_]+)*", normalized)


def cue_words(path):
    content = path.read_text(encoding='utf-8-sig')
    cues = []
    for block in re.split(r'\n[ \t]*\n',content):
        cue = CUE.search(block)
        if cue:
            cues.append((seconds(cue[1]),words(block[cue.end():])))
    return cues


def sample_offset(cues, heard, start, duration):
    # Match sustained dialogue, then compare the start of each anchored cue.
    # A wider cue window lets us identify timing errors instead of losing matches.
    expected = [(word, position, index) for position, tokens in cues
                if start-30 <= position <= start+duration+30 and tokens
                for index, word in enumerate(tokens)]
    matcher = SequenceMatcher(
        None, [word for word, _ in heard], [word for word, _, _ in expected], autojunk=False)
    offsets = []
    for a,b,n in matcher.get_matching_blocks():
        if n < 5:
            continue
        offsets.extend(heard[a+i][1] - position for i,(_,position,index) in enumerate(expected[b:b+n])
                       if index == 0 and start+.5 < heard[a+i][1] < start+duration-.5)
    if len(offsets) < 3:
        return None
    return median(offsets)


def synchronized(path, samples):
    if not samples:
        return False
    cues = cue_words(path)
    matched = [(start, offset) for start, duration, heard in samples
               if (offset := sample_offset(cues, heard, start, duration)) is not None]
    return (len(matched) >= 3 and matched[-1][0] - matched[0][0] >= samples[-1][0]*.45
            and all(abs(offset) <= 1.0 for _,offset in matched))


def whisper_languages():
    from cache_media import ISO639_1_TO_2
    return {**{code: language for language, code in ISO639_1_TO_2.items()}, **WHISPER_LANGUAGES}


def sync_verifier(ffmpeg, video, audio, duration, execute):
    """Return a per-video validator using a locally provisioned Whisper model."""
    model = os.environ.get('LETTO_CAPTION_MODEL')
    if not model:
        return None
    if not Path(WHISPER).is_file() or not Path(model).is_dir():
        return lambda _path, _code: False
    languages = whisper_languages()
    track_indices = {code: track['index'] for track in audio
                     if (code := track_language(track)) in languages}
    transcribed = {}

    def sample_audio(code):
        samples = []
        if code not in track_indices:
            return samples
        with tempfile.TemporaryDirectory(prefix='.caption-samples-',dir=video.parent) as temp:
            folder = Path(temp)
            wave = folder/'dialogue.wav'
            transcript = wave.with_suffix('.json')
            length = 32
            for fraction in (.12,.28,.46,.64,.82,.92):
                start = round(min(duration-length,duration*fraction))
                heard = []
                samples.append((start,length,heard))
                if not execute([ffmpeg,'-nostdin','-v','error','-y','-ss',str(start),'-i',str(video),
                                '-map',f'0:{track_indices[code]}','-t',str(length),
                                '-ac','1','-ar','16000',str(wave)]):
                    continue
                transcript.unlink(missing_ok=True)
                if not execute([WHISPER,str(wave),'--model',model,'--language',languages[code],
                                '--word-timestamps','True','--output-dir',str(folder),
                                '--output-format','json','--verbose','False']):
                    continue
                try:
                    segments = json.loads(transcript.read_text())['segments']
                    heard.extend([(word, start+float(entry['start'])) for segment in segments
                                  for entry in segment.get('words',[]) for word in words(entry['word'])])
                except (OSError,ValueError,TypeError,KeyError):
                    continue
        return samples

    def verify(path, code):
        if code not in transcribed:
            transcribed[code] = sample_audio(code)
        return synchronized(path,transcribed[code])

    verify.languages = frozenset(track_indices)
    verify.audio_languages = frozenset(code for track in audio if (code := tagged_audio(track)))
    return verify


def transcribe_episode(ffmpeg, video, audio, work, code, duration, execute, verify):
    """Generate a sidecar from the selected output track and verify its timing."""
    model = os.environ.get('LETTO_CAPTION_MODEL')
    whisper_language = whisper_languages().get(code)
    if (verify is None or not model or not Path(model).is_dir()
            or not Path(WHISPER).is_file() or not whisper_language):
        return None
    track = next((track for track in audio if track_language(track) == code), None)
    if track is None:
        return None
    try:
        with tempfile.TemporaryDirectory(prefix='.caption-recovery-', dir=work) as directory:
            folder = Path(directory)
            sound = folder/'dialogue.flac'
            caption = sound.with_suffix('.vtt')
            if not execute([ffmpeg, '-nostdin', '-v', 'error', '-i', str(video),
                            '-map', f"0:{track['index']}", '-ac', '1', '-ar', '16000', str(sound)], 60):
                return None
            if not execute([WHISPER, str(sound), '--model', model, '--language', whisper_language,
                            '--word-timestamps', 'True', '--condition-on-previous-text', 'False',
                            '--output-dir', str(folder), '--output-format', 'vtt', '--verbose', 'False'], 600):
                return None
            if valid(caption, duration) and verify(caption, code):
                return caption.replace(work/(code+'.vtt'))
    except (OSError, ValueError):
        pass
    return None



def tagged_audio(track):
    tags = track.get('tags') or {}
    raw = re.split(r'[-_]', str(tags.get('language', '')).strip().lower(), maxsplit=1)[0]
    return language(raw) or (raw if raw not in ('', 'und', 'unknown', 'mul', 'zxx', 'mis') else None)


def auto_model():
    if not Path(WHISPER).is_file():
        return None
    for key in ('LETTO_AUTO_CAPTION_MODEL', 'LETTO_CAPTION_MODEL'):
        configured = os.environ.get(key)
        if configured and Path(configured).is_dir():
            return configured
    return None


def recognized_segments(transcript, duration):
    speech = []
    for segment in transcript['segments']:
        line = ' '.join(segment['text'].split())
        key = tuple(words(line))
        # Whisper retains empty, zero-duration segments in its JSON output.
        if not key or segment.get('no_speech_prob', 0) > .6:
            continue
        start, stop = float(segment['start']), float(segment['end'])
        if not (math.isfinite(start) and math.isfinite(stop) and 0 <= start < stop <= duration + 2):
            raise ValueError('Invalid generated subtitle timing')
        speech.append((key, start, stop, line))

    segments = []
    end = 0
    repeated = 0
    for _, consecutive in groupby(speech, key=lambda segment: segment[0]):
        run = list(consecutive)
        if len(run) >= 4:
            repeated += len(run)
            continue
        for _, start, stop, line in run:
            start, stop = max(start, end), min(stop, duration)
            if round(stop * 1000) > round(start * 1000):
                segments.append((start, stop, line))
                end = stop
    # Omit isolated recognition loops. Retry if they affect over 10% of speech cues.
    if repeated * 10 > len(speech):
        raise ValueError('Repeated generated dialogue')
    if not segments:
        raise ValueError('No verified speech segments')
    return segments


def timing_agrees(reference, translation):
    def covered(source, target):
        total = sum(end - start for start, end, _ in source)
        overlap = sum(max(0, min(end, other_end) - max(start, other_start))
                      for start, end, _ in source for other_start, other_end, _ in target)
        return overlap >= .70 * total

    return covered(reference, translation) and covered(translation, reference)


def translate_japanese(reference, folder, duration, execute):
    model = os.environ.get('LETTO_JAPANESE_TRANSLATION_MODEL')
    if not model or not Path(model).is_dir():
        raise ValueError('Local Japanese translation model is unavailable')
    python = Path(os.environ.get('LETTO_JAPANESE_TRANSLATION_PYTHON') or MLX_PYTHON)
    if not python.is_absolute() or not python.is_file():
        raise ValueError('Local Japanese translation runtime is unavailable')
    source = folder/'japanese.json'
    output = folder/'english.json'
    source.write_text(json.dumps(reference, ensure_ascii=False))
    helper = Path(__file__).with_name('caption_japanese.py')
    if not execute([str(python), '-B', str(helper), model, str(source), str(output)],
                   max(900, round(duration * 2))):
        raise ValueError('Local Japanese translation failed')
    translated = json.loads(output.read_text())
    if ([(start, stop) for start, stop, _ in translated]
            != [(start, stop) for start, stop, _ in reference]
            or any(not isinstance(text, str) or not text.strip() for _, _, text in translated)):
        raise ValueError('Japanese translation did not preserve source cues')
    return translated


def write_generated_caption(path, segments):
    def stamp(value):
        whole, fraction = divmod(round(value * 1000), 1000)
        minutes, seconds = divmod(whole, 60)
        hours, minutes = divmod(minutes, 60)
        return f'{hours:02}:{minutes:02}:{seconds:02}.{fraction:03}'

    blocks = ['WEBVTT']
    for start, end, line in segments:
        text = '\n'.join(escape(part, quote=False) for part in textwrap.wrap(line, width=42))
        blocks.append(f'{stamp(start)} --> {stamp(end)}\n{text}')
    path.write_text('\n\n'.join(blocks) + '\n', encoding='utf-8')
    path.chmod(0o600)


def generate_missing(ffmpeg, video, audio, work, duration, execute, publish, *, existing=()):
    """Fill missing sidecars from the exact cached audio. Return False for a retry."""
    model = auto_model()
    if not model or not audio or not math.isfinite(duration) or duration <= 0:
        return False

    def exists(code):
        path = sidecar(video, code)
        return code in existing or path.exists() or path.is_symlink()

    ordered = sorted(audio, key=lambda track: (
        bool(re.search(r'commentary|audio description|descrizione audio|audiodescripci',
                       (track.get('tags') or {}).get('title', ''), re.I)),
        tagged_audio(track) != 'eng', not (track.get('disposition') or {}).get('default'),
        track['index']))
    checked = set()
    okay = True
    for track in ordered:
        tagged = tagged_audio(track)
        wanted = tagged if tagged in ('ita', 'spa') else 'eng'
        if ((tagged and (wanted in checked or exists(wanted)))
                or all(exists(code) for code in CODES)):
            continue
        try:
            with tempfile.TemporaryDirectory(prefix='.auto-caption-', dir=work) as directory:
                folder = Path(directory)
                review = os.environ.get('LETTO_JAPANESE_REVIEW') == 'terra-sol'
                # Unknown language tags may still be detected as Japanese by Whisper.
                use_pcm = review and WHISPER_LANGUAGES.get(tagged) in ('ja', None)
                sound = folder/('dialogue.wav' if use_pcm else 'dialogue.flac')
                if not execute([ffmpeg, '-nostdin', '-v', 'error', '-i', str(video),
                                '-map', f"0:{track['index']}", '-ac', '1', '-ar', '16000', str(sound)], 120):
                    okay = False
                    continue

                def recognize(task, code=None):
                    result = folder/'dialogue.json'
                    result.unlink(missing_ok=True)
                    source = ['--language', code] if code else []
                    if not execute([WHISPER, str(sound), '--model', model, '--task', task, *source,
                                    '--word-timestamps', 'True', '--condition-on-previous-text', 'False',
                                    '--output-dir', str(folder), '--output-format', 'json',
                                    '--verbose', 'False'], max(600, round(duration * 2))):
                        raise ValueError('Local speech recognition failed')
                    return json.loads(result.read_text())

                japanese = ('ja', 'jpn')
                if review and tagged in japanese:
                    source = 'ja'
                else:
                    original = recognize('transcribe', WHISPER_LANGUAGES.get(tagged))
                    source = original['language']
                if not re.fullmatch(r'[a-z]{2,3}', source):
                    raise ValueError('Speech language unavailable')
                code = language(source) or 'eng'
                if code in checked or exists(code):
                    continue
                if review and source in japanese:
                    from caption_review import reviewed_episode
                    series = 'Ranma ½' if re.fullmatch(r'e-248545-\d+-\d+\.mp4', video.name) else ''
                    cues = reviewed_episode(sound, model, duration, execute, recognized_segments,
                                            series=series)
                else:
                    reference = recognized_segments(original, duration)
                    cues = reference
                    if source in japanese:
                        cues = translate_japanese(reference, folder, duration, execute)
                    elif code == 'eng' and source != 'en':
                        cues = recognized_segments(recognize('translate', source), duration)
                        if not timing_agrees(reference, cues):
                            raise ValueError('Translation timing differs from source dialogue')
                caption = folder/(code+'.vtt')
                write_generated_caption(caption, cues)
                if (caption.stat().st_size <= 750_000 and valid(caption, duration)
                        and publish(code, caption)):
                    checked.add(code)
                else:
                    okay = False
        except (OSError, KeyError, TypeError, ValueError, ImportError) as error:
            print('Cache subtitles error', video.name, type(error).__name__, str(error)[:120], flush=True)
            okay = False
    return okay


def extract(ffmpeg, source, work, tracks, duration, execute, verify=None, *, codes=CODES):
    results = {}
    verify_languages = getattr(verify, 'languages', None)
    audio_languages = getattr(verify, 'audio_languages', frozenset())
    def rank(track):
        flags = track.get('disposition') or {}
        return bool(flags.get('forced')),not flags.get('default')
    for track in sorted(tracks,key=rank):
        code = track_language(track)
        if code not in codes or code in results or track['codec_name'] not in TEXT_CODECS:
            continue
        out = work/(code+'.vtt')
        try:
            if not (execute(conversion(ffmpeg,source,out,f"0:{track['index']}")) and valid(out,duration)):
                continue
            if verify is None or verify_languages is None or code in verify_languages:
                accepted = verify is None or verify(out,code)
            else:
                cues = CUE.findall(out.read_text(encoding='utf-8-sig'))
                accepted = (
                    bool(audio_languages)
                    and not (track.get('disposition') or {}).get('forced')
                    and (len(cues) >= 10 or duration < 300)
                    and seconds(cues[0][0]) < duration * 0.35
                    and seconds(cues[-1][1]) > duration * 0.55
                )
            if accepted:
                results[code] = out
        except (OSError,ValueError):
            continue
    return results


def video_hash(path):
    block_size = 65536
    with path.open('rb') as file:
        file.seek(0, 2)
        size = file.tell()
        if size < 2 * block_size:
            return None
        file.seek(0)
        first = file.read(block_size)
        file.seek(-block_size, 2)
        last = file.read(block_size)
    if len(first) != block_size or len(last) != block_size:
        return None
    checksum = size + sum(struct.unpack('<8192Q', first)) + sum(struct.unpack('<8192Q', last))
    return f'{checksum & ((1 << 64) - 1):016x}', size


def fetch(host, path):
    connection = HTTPSConnection(host, timeout=5)
    try:
        connection.request('GET', path, headers={'User-Agent':'TV-Hub/1.0'})
        response = connection.getresponse()
        if response.status == 200:
            data = response.read(MAX_BYTES + 1)
            if 0 < len(data) <= MAX_BYTES:
                return data
    except (OSError, HTTPException, ValueError):
        pass
    finally:
        connection.close()
    return b''


def find_missing(ffmpeg, source, work, item, video, duration, existing, execute, verify=None, *, codes=None):
    code = None if item.get('original_audio') else item.get('preferred_language')
    default_codes = CODES if item.get('kind') == 'series' else PREFERRED_CODES
    missing = set(codes if codes is not None else (code,) if code else default_codes) - set(existing)
    if not missing:
        return {}
    imdb, kind = item.get('imdb'), item.get('kind')
    if not isinstance(imdb, str) or not re.fullmatch(r'tt\d{7,10}', imdb):
        return {}
    if kind == 'series':
        season, episode = item['season'], item['episode']
        media_id = f'{imdb}:{season}:{episode}'
    elif kind == 'movie':
        season = episode = 0
        media_id = imdb
    else:
        return {}
    try:
        fps = round(Fraction(video['avg_frame_rate']) * 1000)
        fingerprint = video_hash(source)
        if fps <= 0 or not fingerprint:
            return {}
        signature, size = fingerprint
        args = urlencode(dict(videoHash=signature, videoSize=size))
        payload = json.loads(fetch(ADDON_HOST,f'/subtitles/{kind}/{media_id}/{args}.json'))
        entries = payload.get('subtitles') if isinstance(payload,dict) else None
    except (OSError, KeyError, TypeError, ValueError, ZeroDivisionError):
        return {}
    if not isinstance(entries,list):
        return {}
    found = {}
    attempts = dict.fromkeys(missing,0)
    for entry in entries:
        if not isinstance(entry,dict):
            continue
        code = track_language({'tags': {'language': entry.get('lang')}})
        entry_fps = entry.get('fpsMilli')
        if (code not in missing or code in found or attempts[code]>=3
                or type(entry_fps) is not int or abs(entry_fps-fps)>12
                or (entry.get('season'),entry.get('episode'))!=(season,episode)):
            continue
        try:
            target = urlsplit(entry.get('url',''))
        except (TypeError, ValueError):
            continue
        if (target.scheme!='https' or target.netloc!=CAPTION_HOST
                or not target.path.startswith('/') or target.fragment):
            continue
        attempts[code] += 1
        body = fetch(CAPTION_HOST, target.path + ('?'+target.query if target.query else ''))
        if not body:
            continue
        original, output = work/'external.srt', work/(code+'.vtt')
        try:
            original.write_bytes(body)
            if execute(conversion(ffmpeg,original,output,'0:s:0','srt')) and valid(output,duration):
                cues = CUE.findall(output.read_text(encoding='utf-8-sig'))
                if (seconds(cues[0][0])<duration*.25 and seconds(cues[-1][1])>duration*.65
                        and (verify is None or verify(output,code))):
                    found[code] = output
        except (OSError,ValueError):
            continue
        if found.keys()==missing:
            break
    return found


def attach(base, identity, code, source, ffmpeg='/opt/homebrew/bin/ffmpeg', ffprobe='/opt/homebrew/bin/ffprobe'):
    from cache_policy import ID
    if not ID.fullmatch(identity) or code not in CODES:
        raise ValueError('Use an exact cache ID and language ita, eng or spa')
    formats = {'.srt':'srt','.vtt':'webvtt'}
    source_format = formats.get(source.suffix.lower())
    if not source_format or not source.is_file() or not 0 < source.stat().st_size <= MAX_BYTES:
        raise ValueError('Use a nonempty SRT or WebVTT file under 2 MB')
    media = base/'media-cache/media'
    video = media/(identity+'.mp4')
    with tempfile.TemporaryDirectory(prefix='.subtitle-',dir=media.parent) as temp:
        output = Path(temp)/'converted.vtt'
        subprocess.run(conversion(ffmpeg,source,output,'0:s:0',source_format),check=True,timeout=20)
        with media_lock(media):
            if not video.is_file() or video.is_symlink() or not video.stat().st_size:
                raise ValueError('That title has no completed cached video')
            raw = subprocess.check_output([ffprobe,'-v','error','-show_entries','format=duration',
                                           '-of','json',str(video)],timeout=15)
            duration = float(json.loads(raw)['format']['duration'])
            if not valid(output,duration):
                raise ValueError('Subtitle timing does not fit the cached video')
            output.chmod(0o600)
            output.replace(sidecar(video,code))


if __name__ == '__main__':
    parser = argparse.ArgumentParser(description='Attach Italian, English or Spanish subtitles to a completed cached video.')
    parser.add_argument('id',help='Exact cache ID, such as e-455-38-11 or m-326808')
    parser.add_argument('language',choices=CODES)
    parser.add_argument('file',type=Path)
    args = parser.parse_args()
    try:
        attach(paths.DATA,args.id,args.language,args.file)
    except (OSError,ValueError,subprocess.SubprocessError) as error:
        parser.exit(1,f'{error}\n')
    print(f'Attached {args.language} subtitles to {args.id}')
