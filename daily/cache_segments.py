"""Find an episode's opening without delaying publication of the media."""
import http.client
import json
import math
import re
import subprocess

MIN_INTRO_SECONDS = 5.0
MAX_INTRO_SECONDS = 300.0
MAX_START_FRACTION = 0.55
MIN_TAIL_SECONDS = 5.0
MAX_RESPONSE_BYTES = 65_536
HTTP_TIMEOUT = 6
INTRO_CHAPTER = re.compile(
    r'^(?:intro(?:duction)?|opening(?:\s+(?:credits?|theme|sequence|titles?))?|main\s+titles?|title\s+sequence|theme(?:\s+song)?|op(?:\s+\d+)?)$', re.I)
IMDB_ID = re.compile(r'^tt[0-9]{7,10}$')


def _number(value):
    return type(value) is int or (type(value) is float and math.isfinite(value))


def valid_intro(start, end, duration=None):
    if not (_number(start) and _number(end) and 0 <= start < end):
        return None
    try:
        start, end = float(start), float(end)
        if not MIN_INTRO_SECONDS <= end - start <= MAX_INTRO_SECONDS:
            return None
        if _number(duration) and duration > 0:
            if start / duration >= MAX_START_FRACTION or end > duration - MIN_TAIL_SECONDS:
                return None
        return {'start': round(start, 1), 'end': round(end, 1)}
    except OverflowError:
        return None


def chapters_intro(path, duration=None, *, ffprobe='ffprobe'):
    try:
        data = json.loads(subprocess.check_output(
            [ffprobe, '-v', 'error', '-show_chapters', '-show_entries', 'format=duration',
             '-of', 'json', str(path)], timeout=15, stderr=subprocess.DEVNULL))
    except (OSError, ValueError, subprocess.SubprocessError):
        return None
    if not isinstance(data, dict):
        return None
    if duration is None:
        try:
            duration = float(data['format']['duration'])
        except (KeyError, TypeError, ValueError):
            pass
    chapters = data.get('chapters')
    if not isinstance(chapters, list):
        return None
    for chapter in chapters:
        try:
            title = ((chapter.get('tags') or {}).get('title') or '').strip()
            if INTRO_CHAPTER.fullmatch(title):
                if intro := valid_intro(float(chapter['start_time']), float(chapter['end_time']), duration):
                    return intro
        except (AttributeError, KeyError, TypeError, ValueError, OverflowError):
            continue
    return None


def _http_get_json(host, path):
    conn = http.client.HTTPSConnection(host, timeout=HTTP_TIMEOUT)
    try:
        conn.request('GET', path, headers={'Accept': 'application/json', 'User-Agent': 'CouchMeIfYouCan'})
        with conn.getresponse() as response:
            if response.status != 200:
                return response.status, None
            body = response.read(MAX_RESPONSE_BYTES)
            if len(body) < MAX_RESPONSE_BYTES or response.isclosed():
                return response.status, json.loads(body)
    except (OSError, http.client.HTTPException, ValueError, RecursionError):
        pass
    finally:
        conn.close()
    return None, None


def _milliseconds(value):
    if _number(value):
        try:
            return value / 1000.0
        except OverflowError:
            pass
    return None


def fetch_theintrodb(imdb_id, season, episode, duration=None, *, fetch=_http_get_json):
    status, data = fetch('api.theintrodb.org',
                         f'/v4/media?imdb_id={imdb_id}&season={int(season)}&episode={int(episode)}')
    entries = data.get('intro') if status == 200 and isinstance(data, dict) else None
    if isinstance(entries, list):
        for entry in entries:
            if isinstance(entry, dict):
                start, end = entry.get('start_ms'), entry.get('end_ms')
                if intro := valid_intro(0 if start is None else _milliseconds(start),
                                        _milliseconds(end), duration):
                    return intro, True
    return None, status in (200, 404)


def fetch_introdb(imdb_id, season, episode, duration=None, *, fetch=_http_get_json):
    status, data = fetch('api.introdb.app',
                         f'/segments?imdb_id={imdb_id}&season={int(season)}&episode={int(episode)}')
    entry = data.get('intro') if status == 200 and isinstance(data, dict) else None
    if isinstance(entry, dict):
        start, end = entry.get('start_sec'), entry.get('end_sec')
        if intro := valid_intro(_milliseconds(entry.get('start_ms')) if start is None else start,
                                _milliseconds(entry.get('end_ms')) if end is None else end, duration):
            return intro, True
    return None, status in (200, 404)


def detect_intro(path, item, duration=None, *, ffprobe='ffprobe', fetch=_http_get_json):
    if item.get('kind') != 'series' and not str(item.get('id', '')).startswith('e-'):
        return None, None, True
    if intro := chapters_intro(path, duration, ffprobe=ffprobe):
        return intro, 'chapters', True
    imdb, season, episode = (item.get(key) for key in ('imdb', 'season', 'episode'))
    if not isinstance(imdb, str) or not IMDB_ID.fullmatch(imdb):
        return None, None, True
    if not all(type(value) is int or (isinstance(value, str) and value.isascii()
                                     and value.isdecimal() and len(value) <= 4)
               for value in (season, episode)) or not (0 <= int(season) <= 999 and 1 <= int(episode) <= 9999):
        return None, None, True
    intro, tid_ok = fetch_theintrodb(imdb, season, episode, duration, fetch=fetch)
    if intro:
        return intro, 'theintrodb', True
    intro, idb_ok = fetch_introdb(imdb, season, episode, duration, fetch=fetch)
    if intro:
        return intro, 'introdb', True
    return None, None, tid_ok or idb_ok
