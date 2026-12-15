"""Prepare and attach optional text subtitles for the private cache."""

import argparse
from contextlib import contextmanager
import fcntl
from fractions import Fraction
from http.client import HTTPSConnection, HTTPException
import json
from pathlib import Path
import re
import struct
import subprocess
import tempfile
from urllib.parse import urlencode, urlsplit


LANGUAGES = {'it':'ita','ita':'ita','italian':'ita','italiano':'ita',
             'en':'eng','eng':'eng','english':'eng','inglese':'eng'}
CODES = ('ita','eng')
TEXT_CODECS = {'ass','ssa','subrip','webvtt','mov_text','text'}
MAX_BYTES = 2_000_000
ADDON_HOST = 'opensubtitles-v3.strem.io'
CAPTION_HOST = 'subs5.strem.io'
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


def find_missing(ffmpeg, source, work, item, video, duration, existing, execute):
    missing = set(CODES) - set(existing)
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
        code = language(entry.get('lang'))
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
                if seconds(cues[0][0])<duration*.25 and seconds(cues[-1][1])>duration*.65:
                    found[code] = output
        except (OSError,ValueError):
            continue
        if found.keys()==missing:
            break
    return found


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
