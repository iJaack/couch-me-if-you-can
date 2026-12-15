"""Prepare and attach optional text subtitles for the private cache."""

import argparse
from contextlib import contextmanager
import fcntl
import json
from pathlib import Path
import re
import subprocess
import tempfile


LANGUAGES = {'it':'ita','ita':'ita','italian':'ita','italiano':'ita',
             'en':'eng','eng':'eng','english':'eng','inglese':'eng'}
CODES = ('ita','eng')
TEXT_CODECS = {'ass','ssa','subrip','webvtt','mov_text','text'}
MAX_BYTES = 2_000_000
CUE = re.compile(r'^((?:\d{2,}:)?\d{2}:\d{2}\.\d{3}) --> ((?:\d{2,}:)?\d{2}:\d{2}\.\d{3})(?: .*)?$',re.M)


def language(value):
    return LANGUAGES.get(re.split(r'[-_]',str(value).strip().lower(),1)[0])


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


def conversion(ffmpeg, source, output, stream, source_format=None):
    demux = ['-f',source_format] if source_format else []
    return [ffmpeg,'-nostdin','-v','error','-y',*demux,'-i',str(source),
            '-map',stream,'-c:s','webvtt','-fs',str(MAX_BYTES),'-f','webvtt',str(output)]


def extract(ffmpeg, source, work, tracks, duration, execute):
    results = {}
    def rank(track):
        flags = track.get('disposition') or {}
        return bool(flags.get('forced')),not flags.get('default')
    for track in sorted(tracks,key=rank):
        code = language((track.get('tags') or {}).get('language'))
        if not code or code in results or track['codec_name'] not in TEXT_CODECS:
            continue
        out = work/(code+'.vtt')
        try:
            if execute(conversion(ffmpeg,source,out,f"0:{track['index']}")) and valid(out,duration):
                results[code] = out
        except (OSError,ValueError):
            continue
    return results


def attach(base, identity, code, source, ffmpeg='/opt/homebrew/bin/ffmpeg', ffprobe='/opt/homebrew/bin/ffprobe'):
    from cache_policy import ID
    if not ID.fullmatch(identity) or code not in CODES:
        raise ValueError('Use an exact cache ID and language ita or eng')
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
    parser = argparse.ArgumentParser(description='Attach Italian or English subtitles to a completed cached video.')
    parser.add_argument('id',help='Exact cache ID, such as e-455-38-11 or m-326808')
    parser.add_argument('language',choices=CODES)
    parser.add_argument('file',type=Path)
    args = parser.parse_args()
    try:
        attach(Path(__file__).resolve().parent,args.id,args.language,args.file)
    except (OSError,ValueError,subprocess.SubprocessError) as error:
        parser.exit(1,f'{error}\n')
    print(f'Attached {args.language} subtitles to {args.id}')
