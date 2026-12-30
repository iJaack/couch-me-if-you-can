"""Prepare one complete TV-compatible file with the mini's existing tools."""

from concurrent.futures import ThreadPoolExecutor, as_completed
from contextlib import closing, contextmanager, nullcontext
from fractions import Fraction
from html.parser import HTMLParser
from http.client import HTTPException, parse_headers
import hashlib
import json
import math
import os
from pathlib import Path
import re
import shutil
import socket
import sqlite3
import subprocess
import tempfile
import threading
import time
import unicodedata
from urllib.parse import urljoin, urlsplit

from stremio_sources import TOASTFLIX, episode_match, episode_source_alias, fetch_listing, public_https
from cache_hls import PlaylistRelay, playback_headers, public_address, public_target
import cache_subtitles
import cache_picture


ENGINE = Path('/Applications/Stremio.app/Contents/MacOS')
FFMPEG = '/opt/homebrew/bin/ffmpeg'
FFPROBE = '/opt/homebrew/bin/ffprobe'
SOURCE_LIMIT = 2_500_000_000
INPUT_SOURCE_LIMIT = 5_000_000_000
TV_SOURCE_LIMIT = 10_000_000_000
# Shared torrent budget in bytes/s. Leave direct HTTP transfers uncapped.
CACHE_RATE = 1_000_000_000 // 8
SOURCE_TRIALS = 6
PROGRESSIVE_SUFFIXES = ('.mp4', '.m4v', '.mov', '.mkv', '.webm')
UPSCALE = re.compile(r'\bup[ ._-]*scal(?:e|ed|ing)\b', re.IGNORECASE)
HLS_TIMEOUT = 45 * 60
INCOMPLETE_TRANSFER_COOLDOWN = 30 * 60
UNVERIFIED_CAPTIONS_COOLDOWN = 6 * 60 * 60
TRIAL_MIN_SPEED = 128 * 1024
TRIAL_SPEED_WINDOW = 60
PORT_PAIRS = ((19370,19371),(19372,19373),(19374,19375),
              (19376,19377),(19378,19379),(19380,19381))
ACTIVE_PORT_PAIRS = PORT_PAIRS[:3]
RACE_PORT_PAIR = PORT_PAIRS[len(ACTIVE_PORT_PAIRS)]
ENGINE_PRELOAD = r"""const {EventEmitter}=require('events');
const fs=require('fs'),net=require('net'),listen=net.Server.prototype.listen;
const stream=Number(process.env.LETTO_STREAM_PORT),addon=Number(process.env.LETTO_ADDON_PORT);
net.Server.prototype.listen=function(...a){
  const redirect=p=>Number(p)===11470?stream:Number(p)===12470?addon:p;
  const first=a[0];
  if(typeof first==='number'||typeof first==='string'&&/^\d+$/.test(first)){
    a[0]=redirect(first);
    if(typeof a[1]==='string')a[1]='127.0.0.1';else a.splice(1,0,'127.0.0.1');
  }else if(first&&typeof first==='object'&&first.port!==undefined){
    a[0]=Object.assign({},first,{port:redirect(first.port),host:'127.0.0.1'});
  }
  return listen.apply(this,a);
};

// EngineFS publishes its options before constructing the torrent engine.
// Both swarm controls compare the rate repeatedly during a transfer.
const emit=EventEmitter.prototype.emit;
const minimum=Number(process.env.LETTO_MIN_CACHE_RATE), maximum=Number(process.env.LETTO_MAX_CACHE_RATE);
let rate=minimum, readAgain=0;
function currentRate(){
  const now=Date.now();
  if(now>=readAgain){
    readAgain=now+200;
    rate=minimum;
    try {
      const current=Number(fs.readFileSync(process.env.LETTO_CACHE_RATE,'utf8'));
      if(Number.isSafeInteger(current)&&current>=minimum&&current<=maximum)rate=current;
    } catch {}
  }
  return rate;
}
EventEmitter.prototype.emit=function(event,...args){
  if(event==='engine-create'&&args[1]?.swarmCap&&args[1]?.growler){
    const options=args[1];
    Object.defineProperty(options.swarmCap,'maxSpeed',{get:currentRate,enumerable:true});
    options.growler.pulse={valueOf:currentRate,toJSON:currentRate};
  }
  return emit.call(this,event,...args);
};
"""
LANGUAGE_CODES = {
    'it':'ita', 'ita':'ita', 'italian':'ita', 'italiano':'ita',
    'en':'eng', 'eng':'eng', 'english':'eng', 'inglese':'eng',
}
ISO639_1_TO_2 = {
    'en': 'eng', 'it': 'ita', 'es': 'spa', 'ja': 'jpn', 'ko': 'kor',
    'fr': 'fre', 'de': 'ger', 'pt': 'por', 'zh': 'chi', 'ru': 'rus',
    'hi': 'hin', 'tr': 'tur', 'sv': 'swe', 'da': 'dan', 'no': 'nor',
    'nb': 'nor', 'nn': 'nor', 'nl': 'dut', 'pl': 'pol', 'ar': 'ara',
    'th': 'tha', 'id': 'ind', 'cs': 'cze', 'hu': 'hun', 'el': 'gre',
    'he': 'heb', 'vi': 'vie', 'uk': 'ukr', 'ro': 'rum', 'fi': 'fin',
}
ISO639_2_ALIASES = {
    'fra': 'fre', 'deu': 'ger', 'zho': 'chi', 'nld': 'dut', 'ces': 'cze',
    'ell': 'gre', 'ron': 'rum', 'nob': 'nor', 'nno': 'nor', 'fas': 'per',
    'msa': 'may', 'slk': 'slo', 'sqi': 'alb', 'hye': 'arm', 'eus': 'baq',
    'kat': 'geo', 'isl': 'ice', 'mkd': 'mac', 'cym': 'wel', 'mya': 'bur',
}
ISO_AUDIO_MAP = {**ISO639_1_TO_2, **ISO639_2_ALIASES, 'japanese': 'jpn'}
SD_FALLBACK_TRIALS = 2


def normalize_language(value):
    if not isinstance(value, str):
        return None
    code = re.split(r'[-_]', value.strip().lower(), maxsplit=1)[0]
    if code in ISO_AUDIO_MAP:
        return ISO_AUDIO_MAP[code]
    if code in LANGUAGE_CODES:
        return LANGUAGE_CODES[code]
    mapped = cache_subtitles.language(code)
    if mapped:
        return mapped
    if re.fullmatch(r'[a-z]{3}', code) and code not in UNKNOWN_AUDIO:
        return code
    return None
FLAG_PAIR = re.compile(r'[\U0001F1E6-\U0001F1FF]{2}')
MAX_TRUSTED_AUDIO_FLAGS = 4
MAX_DURATION_DIFF = 20
AUDIO_ALIGN_RADIUS = 18
AUDIO_ALIGN_WINDOW = 10
COARSE_OFFSET_SECONDS = 15
UNKNOWN_AUDIO = {'', 'und', 'unknown', 'mul', 'zxx', 'mis'}
FOREIGN_DUB_TOKENS = {
    'rus': frozenset({'ru', 'rus', 'russian', 'coldfilm', 'lostfilm', 'ultradox', 'hdrezka',
                      'newstudio', 'baibako', 'jaskier', 'kubik', 'redheadsound', 'rhs', 'amedia'}),
    'ukr': frozenset({'ukr', 'ukrainian'}),
    'pol': frozenset({'lektor', 'polish'}),
    'fre': frozenset({'vff', 'vfq', 'vfi', 'truefrench', 'french'}),
    'ger': frozenset({'german', 'deutsch'}),
    'por': frozenset({'dublado'}),
}
FOREIGN_DUB_FLAGS = {
    '🇷🇺': 'rus', '🇺🇦': 'ukr', '🇵🇱': 'pol', '🇫🇷': 'fre', '🇩🇪': 'ger', '🇧🇷': 'por',
}
_FOREIGN_TOKEN_TO_LANG = {token: lang for lang, tokens in FOREIGN_DUB_TOKENS.items() for token in tokens}


class Unavailable(Exception):
    pass


class IncompleteTransfer(Unavailable):
    pass


class UnwantedDub(Unavailable):
    pass


class Interrupted(Exception):
    pass


class WaitingForSpace(Exception):
    pass


class EngineBusy(Exception):
    pass


class CaptionsUnavailable(ValueError):
    pass


class CatalogUnavailable(Exception):
    """No source catalog answered, so the absence of sources is unknown."""


class FailedSources:
    """Store incompatible sources and temporary failures per title."""

    def __init__(self, path, *, clock=time.time):
        self.path = path
        self.clock = clock
        with self.connect() as db:
            db.execute("""
                CREATE TABLE IF NOT EXISTS failed_sources (
                    content TEXT, source TEXT, file_index INTEGER, purpose TEXT,
                    PRIMARY KEY (content, source, file_index, purpose)
                )
            """)

            # A separate table keeps the previous worker's exclusion schema usable.
            db.execute("""
                CREATE TABLE IF NOT EXISTS source_cooldowns (
                    content TEXT, source TEXT, file_index INTEGER, purpose TEXT,
                    retry_at REAL NOT NULL,
                    PRIMARY KEY (content, source, file_index, purpose)
                )
            """)

    @contextmanager
    def connect(self):
        with closing(sqlite3.connect(self.path)) as db, db:
            yield db

    def eligible(self, content, choices, purpose=''):
        with self.connect() as db:
            rejected = set(db.execute(
                """SELECT source, file_index FROM failed_sources WHERE content = ? AND purpose IN ('', ?)
                   UNION
                   SELECT source, file_index FROM source_cooldowns
                   WHERE content = ? AND purpose IN ('', ?) AND retry_at > ?""",
                (content, purpose, content, purpose, self.clock())))
        return [choice for choice in choices if choice[1:3] not in rejected]

    def reject(self, content, choice, purpose=''):
        with self.connect() as db:
            db.execute('INSERT OR IGNORE INTO failed_sources VALUES (?, ?, ?, ?)',
                       (content, *choice[1:3], purpose))

    def defer(self, content, choice, seconds, purpose=''):
        now = self.clock()
        with self.connect() as db:
            db.execute('DELETE FROM source_cooldowns WHERE retry_at <= ?', (now,))
            db.execute("""
                INSERT INTO source_cooldowns VALUES (?, ?, ?, ?, ?)
                ON CONFLICT(content, source, file_index, purpose)
                DO UPDATE SET retry_at = MAX(retry_at, excluded.retry_at)
                """, (content, *choice[1:3], purpose, now + seconds))

    def clear_cooldowns(self, content):
        with self.connect() as db:
            db.execute('DELETE FROM source_cooldowns WHERE content = ?', (content,))


class DownloadRates:
    def __init__(self, path):
        self.path = path
        self.active = 0
        self.lock = threading.Lock()
        self.race_slot = threading.Lock()
        self.report_title = threading.local()
        self.samples = {}

    @contextmanager
    def reporting(self, identity, source=None):
        key = (identity, source)
        self.report_title.key = key
        try:
            yield
        finally:
            with self.lock:
                self.samples.pop(key, None)
            self.report_title.key = None

    def observe(self, path, total=None):
        key = getattr(self.report_title, 'key', None)
        if key is None:
            return
        try:
            size = path.stat().st_size
        except FileNotFoundError:
            return
        now = time.monotonic()
        with self.lock:
            previous = self.samples.get(key)
            if previous and previous[0] == path:
                delta = now - previous[1]
                if delta < 1:
                    return
                speed = max(0, round((size - previous[2]) / delta)) if size >= previous[2] else None
            else:
                speed = None
            self.samples[key] = (path, now, size, total, speed)

    def snapshot(self, identity):
        now = time.monotonic()
        with self.lock:
            recent = [sample for (title, _), sample in self.samples.items()
                      if title == identity and now - sample[1] <= 4]
        if not recent:
            return None
        _, _, size, total, speed = max(recent, key=lambda row: row[2] / (row[3] or math.inf))
        return dict(bytes=size, totalBytes=total if total and size <= total else None,
                    bytesPerSecond=speed)

    def publish(self, active):
        rate = CACHE_RATE // max(1, active)
        pending = self.path.with_suffix('.tmp')
        pending.write_text(str(rate))
        pending.replace(self.path)

    @contextmanager
    def transfer(self):
        with self.lock:
            self.publish(self.active + 1)
            self.active += 1
        try:
            yield
        finally:
            with self.lock:
                self.active -= 1
                self.publish(self.active)


def filename(stream):
    hints = stream.get('behaviorHints')
    return str(hints.get('filename', '')) if isinstance(hints, dict) else ''


def words(value):
    return re.findall(r'[a-z0-9]+', unicodedata.normalize('NFKD', value.casefold())
                      .encode('ascii', 'ignore').decode())


def movie_match(stream, item):
    name = words(filename(stream))
    title = words(item['name'])
    year = str(item.get('year', ''))
    start = len(title)
    if not title or not year.isdigit() or name[:start]!=title or year not in name[start:start+3]:
        return False
    edition = ' '.join(name[name.index(year,start)+1:])
    return not re.search(r'\b(?:cam|camrip|hd ?cam|hd ?ts|hd ?tc|telesync|telecine|'
                         r'sample|trailer|extras?|bonus|featurette|(?:part|pt|cd|disc|disk)\s*0?[1-9])\b',edition)


def movie_runtime(runtime):
    return runtime if type(runtime) is int and 1 <= runtime <= 299 else None


def matches_movie_runtime(runtime, duration):
    if not movie_runtime(runtime) or not math.isfinite(duration):
        return False
    expected = runtime * 60
    tolerance = max(90, expected * .015)
    # Alternate releases can include extra logos or credits. Keep the existing
    # minimum duration so a missing ending still fails the cache check.
    return expected - tolerance <= duration <= expected + max(240, tolerance)


def audio_hints(value, name=''):
    """Extract likely audio languages while ignoring Torrentio subtitle-flag dumps."""
    found = {LANGUAGE_CODES[word] for word in words(name) if word in LANGUAGE_CODES}
    lines = str(value).splitlines()
    flags = set(FLAG_PAIR.findall(value))
    if len(flags) <= MAX_TRUSTED_AUDIO_FLAGS:
        found.update(LANGUAGE_CODES[word] for word in words(value) if word in LANGUAGE_CODES)
        if '🇮🇹' in value:
            found.add('ita')
        if '🇬🇧' in value or '🇺🇸' in value:
            found.add('eng')
    else:
        for line in lines:
            if not FLAG_PAIR.search(line):
                found.update(LANGUAGE_CODES[word] for word in words(line) if word in LANGUAGE_CODES)
    return found


def foreign_dub_hints(value, name='', *, title_words=()):
    """Detect unwanted foreign-dub markers while ignoring subtitle-flag dumps and title words."""
    ignored = set(title_words)
    found = {_FOREIGN_TOKEN_TO_LANG[word] for word in words(name)
             if word in _FOREIGN_TOKEN_TO_LANG and word not in ignored}
    text = str(value)
    lines = text.splitlines()
    flags = set(FLAG_PAIR.findall(text))
    if len(flags) <= MAX_TRUSTED_AUDIO_FLAGS:
        found.update(_FOREIGN_TOKEN_TO_LANG[word] for word in words(text)
                     if word in _FOREIGN_TOKEN_TO_LANG and word not in ignored)
        for flag, code in FOREIGN_DUB_FLAGS.items():
            if flag in text:
                found.add(code)
    else:
        for line in lines:
            if not FLAG_PAIR.search(line):
                found.update(_FOREIGN_TOKEN_TO_LANG[word] for word in words(line)
                             if word in _FOREIGN_TOKEN_TO_LANG and word not in ignored)
    return found


def audio_language(stream):
    tags = stream.get('tags') or {}
    raw = str(tags.get('language') or '').strip().lower()
    normalized = normalize_language(raw)
    if normalized:
        return normalized
    code = re.split(r'[-_]', raw, maxsplit=1)[0]
    if code in UNKNOWN_AUDIO:
        tagged = audio_hints(str(tags.get('title', '')))
        return next(iter(tagged)) if len(tagged) == 1 else 'und'
    return 'und'


def audio_plan(streams, native_language=None):
    """Keep the original default when eligible, and one main track per language."""
    ranked=sorted(streams,key=lambda s:(
        bool(re.search(r'(?i)commentary|audio description|descrizione audio',
                       str((s.get('tags') or {}).get('title','')))),
        not (s.get('disposition') or {}).get('default'),s['index']))
    found={}
    for stream in ranked:
        language=audio_language(stream)
        if language:
            found.setdefault(language,stream)
    native = normalize_language(native_language) if native_language else None
    if native:
        wanted = set(cache_subtitles.PREFERRED_CODES) | {native}
        desired = [(track, language) for language, track in found.items() if language in wanted]
    else:
        desired = [(track, language) for language, track in found.items() if language in cache_subtitles.CODES]
    if desired:
        return desired
    if 'jpn' in found:
        return [(found['jpn'],'jpn')]
    if 'und' in found:
        return [(found['und'],'und')]
    return []


def audio_bitrate(track):
    channels = track.get('channels') or 2
    if channels == 1:
        return '144k'
    if channels == 2:
        return '256k'
    if channels <= 6:
        return '384k'
    return '512k'


def canonical_aac_layout(track):
    channels = track.get('channels') or 0
    if channels <= 2:
        return None
    if channels == 6:
        return '5.1'
    if channels == 8:
        return '7.1'
    return 'stereo'


def needs_channel_layout_fix(track):
    channels = track.get('channels') or 0
    if channels <= 2:
        return False
    layout = str(track.get('channel_layout') or '').strip().lower()
    canonical = canonical_aac_layout(track)
    if track.get('codec_name') == 'aac':
        return layout == 'unknown' or (bool(layout) and layout != canonical) or ('channel_layout' in track and not layout)
    return True


def mux_audio(tracks, *, repair=False):
    args=[]
    for i,(track,language) in enumerate(tracks):
        cod=f'a:{i}'
        fix_layout=needs_channel_layout_fix(track)
        copy=(repair or track['codec_name']=='aac') and not fix_layout
        default = (track.get('disposition') or {}).get('default') if repair else i == 0
        args+=['-map',f"0:{track['index']}",f'-c:{cod}','copy' if copy else 'aac',
               f'-metadata:s:{cod}',f'language={language}',f'-disposition:{cod}','default' if default else '0']
        if not copy:
            args += [f'-b:{cod}', audio_bitrate(track)]
        if fix_layout:
            args += [f'-filter:{cod}', f'aformat=channel_layouts={canonical_aac_layout(track)}']
    return args


def select(item, streams, *, donor=False, tv_picture=True, minimum_height=0, skipped_dubs=None):
    choices = []
    preferred = item.get('preferred_language')
    allowed_langs = set(cache_subtitles.CODES)
    if preferred:
        allowed_langs.add(preferred)
    original_lang = normalize_language(item.get('original_language'))
    if original_lang:
        allowed_langs.add(original_lang)
    title_words = words(item.get('name', ''))
    for stream in streams:
        if not isinstance(stream, dict):
            continue
        info_hash, index = stream.get('infoHash'), stream.get('fileIdx')
        if (not isinstance(info_hash, str) or not re.fullmatch(r'[a-fA-F0-9]{40}', info_hash)
                or type(index) is not int or index < 0):
            continue
        name = filename(stream)
        if not re.search(r'(?i)\.(?:mkv|mp4|m4v|avi|ts)$', name):
            continue
        if item['kind'] == 'series':
            if not episode_match(stream, item['season'], item['episode'], 'stremio'):
                continue
        elif not movie_match(stream, item):
            continue
        label = ' '.join(str(stream.get(k, '')) for k in ('name', 'title'))
        size = re.search(r'💾\s*(\d+(?:\.\d+)?)\s*(GB|MB)\b', label, re.I)
        quality = re.search(r'\b(1080|720|576|540|480)p\b' if donor or not tv_picture else
                            r'\b(2160|1080|720|576|540|480)p\b', label, re.I)
        peers = re.search(r'👤\s*(\d+)', label)
        if not size or not quality or not peers or not int(peers[1]):
            continue
        if minimum_height and (int(quality[1]) < minimum_height or UPSCALE.search(label+' '+name)):
            continue
        length = float(size[1]) * (1024**3 if size[2].lower() == 'gb' else 1024**2)
        uhd = not donor and quality[1] == '2160'
        if uhd and (not re.search(r'(?i)\b(?:x265|h[. ]?265|hevc)\b', label+' '+name)
                    or re.search(r'(?i)\b(?:DV|DoVi|Dolby[ .-]?Vision)\b', label+' '+name)):
            continue
        if length > (TV_SOURCE_LIMIT if uhd else INPUT_SOURCE_LIMIT):
            continue
        avc = bool(re.search(r'(?i)(?:x264|h[. ]?264|avc)', name))
        hints = audio_hints(label, name)
        multilingual = bool(re.search(r'(?i)\b(?:multi(?:lingual|audio)?|dual[ ._-]*audio)\b',name))
        foreign = foreign_dub_hints(label, name, title_words=title_words) - allowed_langs
        if foreign and not hints and not multilingual:
            if skipped_dubs is not None:
                skipped_dubs.add((info_hash.lower(), index))
            continue
        language_rank = 3 if len(hints)==2 else 2 if multilingual else len(hints)
        if preferred:
            language_rank = (4 if hints=={preferred} and not multilingual else
                             3 if preferred in hints else 2 if multilingual else int(not hints))
        if donor:
            if language_rank < 2:
                continue
            rank = (language_rank, int(peers[1]), -length)
        else:
            peer_count = int(peers[1])
            healthy_peers = 2 if peer_count >= 10 else 1 if peer_count >= 3 else 0
            fits_copy = length <= SOURCE_LIMIT
            digital = bool(re.search(r'(?i)\b(?:web[. _-]?(?:dl|rip)|blu[. _-]?ray|bdrip|brrip)\b',name))
            # Native UHD keeps the cached audio. Rank by availability instead.
            if minimum_height == 2160:
                language_rank = 0
            rank = (language_rank if preferred else 0, int(quality[1]), language_rank,
                    healthy_peers, digital, fits_copy and avc, fits_copy, peer_count, length)
        choices.append((rank,info_hash.lower(),index,int(length)))
    ranked=sorted(choices,reverse=True)
    sources=set()
    distinct=[]
    for choice in ranked:
        identity=choice[1:3]
        if identity not in sources:
            sources.add(identity)
            distinct.append(choice)
    return distinct


def run(args, interrupted, timeout, *, raise_timeout=False):
    with subprocess.Popen(args, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL) as command:
        deadline = time.monotonic() + timeout
        while command.poll() is None:
            if interrupted() or time.monotonic() >= deadline:
                command.terminate()
                try:
                    command.wait(timeout=3)
                except subprocess.TimeoutExpired:
                    command.kill()
                    command.wait()
                if interrupted():
                    raise Interrupted()
                if raise_timeout:
                    raise subprocess.TimeoutExpired(args, timeout)
                return False
            time.sleep(.4)
        if command.returncode and args[0] == '/usr/bin/curl':
            print('Cache transfer curl exit', command.returncode, flush=True)
            if command.returncode == 28 and args[-1].startswith('http://127.0.0.1:'):
                raise subprocess.TimeoutExpired(args, timeout)
        return command.returncode == 0


def probe(path, *, timeout=15):
    raw = subprocess.check_output(
        [FFPROBE, '-v', 'error', '-show_entries',
         'stream=index,codec_name,codec_type,channels,width,height,pix_fmt,duration,start_time,avg_frame_rate,'
         'profile,codec_tag_string,level,r_frame_rate,nb_frames,field_order,sample_aspect_ratio,channel_layout,'
         'color_range,color_space,color_transfer,color_primaries,bit_rate:stream_side_data:'
         'stream_tags:stream_disposition=default,forced,attached_pic:format=duration',
         '-of', 'json', str(path)], timeout=timeout, stderr=subprocess.DEVNULL)
    data = json.loads(raw)
    video = next((s for s in data['streams'] if s['codec_type'] == 'video'), None)
    audio = [s for s in data['streams'] if s['codec_type'] == 'audio']
    for track in audio:
        track.setdefault('channel_layout', None)
    subtitles = [s for s in data['streams'] if s['codec_type'] == 'subtitle']
    return video, audio, subtitles, float(data['format']['duration'])


def stream_duration(stream):
    raw_duration = stream.get('duration')
    if raw_duration is not None:
        try:
            value = float(raw_duration)
        except (TypeError, ValueError):
            value = float('nan')
        if math.isfinite(value) and value > 0:
            return value
    tags = stream.get('tags') or {}
    for key, raw in tags.items():
        upper = key.upper()
        if upper == 'DURATION' or upper.startswith('DURATION-'):
            match = re.fullmatch(r'(\d+):(\d{2}):(\d{2}(?:\.\d+)?)', str(raw).strip())
            if match:
                value = int(match[1]) * 3600 + int(match[2]) * 60 + float(match[3])
                if value > 0:
                    return value
    return None


def expected_media_duration(video, tracks, subtitles, container_duration):
    v_dur = stream_duration(video)
    a_durs = [stream_duration(track) for track, _ in tracks]
    if v_dur is not None and a_durs and all(d is not None for d in a_durs):
        mapped_max = max([v_dur, *a_durs])
        if (240 < mapped_max <= container_duration + 2
                and abs(v_dur - max(a_durs)) <= 5
                and container_duration - mapped_max <= 120
                and mapped_max >= container_duration * 0.95
                and any((stream_duration(sub) or 0) >= container_duration - 2 for sub in subtitles)):
            return mapped_max, v_dur
    return container_duration, container_duration


def movie_video_matches(runtime, video, audio, duration):
    return bool(video and audio and matches_movie_runtime(runtime,duration)
                and matches_movie_runtime(runtime,float(video.get('duration','nan'))))


def decode_sample(path, position, interrupted, *, native_uhd=False):
    return run([FFMPEG,'-nostdin','-v','error','-xerror','-abort_on','empty_output_stream',
                '-ss',str(position),'-i',str(path),'-map','0:v:0','-map','0:a',
                '-t','3','-f','null','-'],interrupted,120 if native_uhd else 25,
               raise_timeout=native_uhd)


def verify_cached_movie(path, runtime, interrupted):
    video,audio,_,duration = probe(path)
    if not movie_video_matches(runtime,video,audio,duration):
        return False,duration
    return decode_sample(path,int(duration)-8,interrupted),duration


def engine_ready(process, port, interrupted):
    # The streaming server's administrative endpoints stay on the loopback interface.
    deadline = time.monotonic() + 25
    while time.monotonic() < deadline and process.poll() is None:
        if interrupted():
            raise Interrupted()
        try:
            with socket.create_connection(('127.0.0.1', port), timeout=1):
                return
        except OSError:
            time.sleep(.3)
    if process.poll() is None:
        raise EngineBusy()
    raise Unavailable('streaming engine exited before accepting connections')


def reuse_language(video, code, work, commit, interrupted, budget):
    caption = cache_subtitles.sidecar(video,code)
    if caption.is_symlink() or not caption.is_file():
        return False
    try:
        original, audio, _, duration = probe(video)
        tracks = [(track,lang) for track,lang in audio_plan(audio) if lang==code]
        if not tracks or not cache_subtitles.valid(caption,duration):
            return False
        execute = lambda args:run(args,interrupted,30)
        verify = cache_subtitles.sync_verifier(FFMPEG,video,[track for track,_ in tracks],duration,execute)
        if verify is not None and not verify(caption,code):
            return False
        if not budget(video.stat().st_size + 1_000_000):
            return False
        with tempfile.TemporaryDirectory(prefix='language-',dir=work) as directory:
            staged = Path(directory)/'ready.mp4'
            sidecar = Path(directory)/(code+'.vtt')
            shutil.copyfile(caption,sidecar)
            args = [FFMPEG,'-nostdin','-v','error','-i',str(video),'-map','0:v:0','-c:v','copy',
                    *mux_audio(tracks),'-movflags','+faststart',str(staged)]
            if not run(args,interrupted,300):
                return False
            v, a, _, end = probe(staged)
            if (not copied_video(original, v) or abs(end-duration)>2
                    or [audio_language(track) for track in a]!=[code]
                    or not 0<staged.stat().st_size<=SOURCE_LIMIT
                    or not all(decode_sample(staged,p,interrupted) for p in (5,int(end)-8))):
                return False
            if commit(staged,{code:sidecar},end):
                return True
            raise Interrupted()
    except (OSError,ValueError,KeyError,subprocess.SubprocessError):
        pass
    return False


def copied_video(original, result):
    """Track-only remuxes must preserve the primary, including in-place 4K upgrades."""
    return bool(original and result and original['codec_name'] in ('h264', 'hevc')
                and all(original.get(key) == result.get(key)
                        for key in ('codec_name', 'width', 'height'))
                and (original['codec_name'] != 'hevc' or result.get('codec_tag_string') == 'hvc1'))


def source_budget(length):
    return min(TV_SOURCE_LIMIT if length > SOURCE_LIMIT else SOURCE_LIMIT, length + 70_000_000)


_pause_lock = threading.Lock()


_PAUSED_NAME = re.compile(r'paused-uhd-(?:(e-\d+-\d+-\d+|m-\d+)-)?[0-9a-f]{64}')


def paused_title(work):
    for path in work.glob('paused-uhd-*'):
        match = _PAUSED_NAME.fullmatch(path.name)
        if match and match[1] and not path.is_symlink() and path.is_file():
            return match[1]


def paused_path(work, identity, choice):
    key = hashlib.sha256(json.dumps([identity, *choice[1:]]).encode()).hexdigest()
    legacy = work / ('paused-uhd-' + key)
    if legacy.is_file() and not legacy.is_symlink():
        return legacy
    name = f'paused-uhd-{identity}-{key}'
    return work / name if _PAUSED_NAME.fullmatch(name) else legacy


@contextmanager
def paused_uhd(work, identity, choice, trial):
    paused = paused_path(work, identity, choice)
    raw = trial / 'source'
    with _pause_lock:
        if not paused.is_symlink() and paused.is_file():
            paused.replace(raw)
            print('Cache native UHD resuming', identity, raw.stat().st_size, flush=True)
    try:
        yield
    except Interrupted:
        if raw.is_file() and not raw.is_symlink() and 0 < raw.stat().st_size < source_budget(choice[3]):
            with _pause_lock:
                for old in work.glob('paused-uhd-*'):
                    if _PAUSED_NAME.fullmatch(old.name) and not old.is_dir():
                        old.unlink(missing_ok=True)
                raw.replace(paused)
                print('Cache native UHD paused', identity, paused.stat().st_size, flush=True)
        raise


def transfer_timeout(length):
    # Give a source meeting curl's minimum speed enough time to finish.
    seconds = (length + TRIAL_MIN_SPEED - 1) // TRIAL_MIN_SPEED
    return max(1800, min(24 * 3600, seconds + 120))


def download_source(choice, trial, interrupted, budget, ports, rates):
    _, info_hash, index, length = choice
    maxsize = source_budget(length)
    try:
        for port in ports:
            with socket.socket() as test:
                test.setsockopt(socket.SOL_SOCKET,socket.SO_REUSEADDR,1)
                test.bind(('127.0.0.1',port))
    except OSError:
        raise EngineBusy()
    (trial/'loopback.cjs').write_text(ENGINE_PRELOAD)
    (trial/'data').mkdir(exist_ok=True)
    worker_count = len(ACTIVE_PORT_PAIRS)
    (trial/'server-settings.json').write_text(json.dumps({
        'cacheRoot': str(trial/'data'), 'cacheSize': min(length+50_000_000, maxsize),
        'localAddonEnabled': False, 'btMaxConnections': 80 // worker_count, 'btMinPeersForStable': 1,
        'btDownloadSpeedSoftLimit': CACHE_RATE // worker_count,
        'btDownloadSpeedHardLimit': CACHE_RATE // worker_count,
    }))
    raw = trial/'source'
    with rates.transfer(), subprocess.Popen([str(ENGINE/'node'), '--require', str(trial/'loopback.cjs'),
                           str(ENGINE/'server.js')], env=dict(os.environ, APP_PATH=str(trial),
                           FFMPEG_BIN=str(ENGINE/'ffmpeg'), FFPROBE_BIN=str(ENGINE/'ffprobe'),
                           LETTO_STREAM_PORT=str(ports[0]), LETTO_ADDON_PORT=str(ports[1]),
                           LETTO_CACHE_RATE=str(rates.path), LETTO_MIN_CACHE_RATE=str(CACHE_RATE//(worker_count + 1)),
                           LETTO_MAX_CACHE_RATE=str(CACHE_RATE)),
                          stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL) as process:
        try:
            engine_ready(process, ports[0], interrupted)
            url = f'http://127.0.0.1:{ports[0]}/{info_hash}/{index}'
            timeout = transfer_timeout(length)
            minimum_speed = TRIAL_MIN_SPEED
            # Large sources may need longer to find their first pieces.
            speed_window = TRIAL_SPEED_WINDOW * (2 if length > SOURCE_LIMIT else 1)
            cmd = ['/usr/bin/curl', '-q', '-fsS', '--noproxy', '*', '--proto', '=http',
                   '--max-time', str(timeout), '--speed-limit', str(minimum_speed),
                   '--speed-time', str(speed_window),
                   '--max-filesize', str(maxsize),
                   '-o', str(raw), url]
            def check():
                rates.observe(raw, length)
                return interrupted() or not budget(0) or (raw.exists() and raw.stat().st_size > maxsize)
            try:
                deadline = time.monotonic() + timeout
                good = False
                for attempt in range(2):
                    start = raw.stat().st_size if raw.exists() else 0
                    request = cmd.copy()
                    if start:
                        request[2:2] = ['--continue-at', '-']
                    try:
                        good = run(request, check, timeout + 10)
                        break
                    except subprocess.TimeoutExpired:
                        received = raw.stat().st_size if raw.exists() else 0
                        timeout = int(deadline - time.monotonic())
                        print('Cache transfer timeout bytes, remaining seconds', received, timeout, flush=True)
                        if (attempt or received - start < 1024**2 or received >= maxsize
                                or timeout < speed_window or check()):
                            break
                        # Keep the engine and its pieces alive. Curl requires a
                        # range response before appending to the same file.
                        cmd[cmd.index('--max-time') + 1] = str(timeout)
                        cmd[cmd.index('--speed-time') + 1] = str(min(2 * speed_window, timeout))
                        print('Cache transfer resuming after timeout', received, flush=True)
            except Interrupted:
                if interrupted():
                    raise
                good = False
        finally:
            if process.poll() is None:
                process.terminate()
                try:
                    process.wait(timeout=5)
                except subprocess.TimeoutExpired:
                    process.kill()
                    process.wait()
    if interrupted():
        raise Interrupted()
    if not budget(0):
        raise WaitingForSpace()
    return raw if good and raw.is_file() and 20_000_000 <= raw.stat().st_size <= maxsize else None


def source_id(item):
    media_id = item['imdb']
    if item['kind'] == 'series':
        media_id += f":{item['season']}:{item['episode']}"
    return media_id


def source_ids(item):
    """The canonical lookup and any known alternate catalog numbering."""
    alias = episode_source_alias(item)
    return [item] if alias is None else [item, alias]


def interleave(groups):
    """Alternate between catalog IDs so one ID's failures cannot hide the other."""
    merged, seen = [], set()
    for row in range(max((len(group) for group in groups), default=0)):
        for group in groups:
            if row < len(group) and group[row][1:3] not in seen:
                seen.add(group[row][1:3])
                merged.append(group[row])
    return merged


def toastflix_sources(item, unreachable=None):
    streams = []
    for source in source_ids(item):
        listing = fetch_listing(TOASTFLIX, source_id(source), item['kind'])
        if listing is None:
            if unreachable is not None:
                unreachable.append(('toastflix', source_id(source)))
            continue
        streams.extend((source, stream) for stream in listing)
    choices = {}
    direct = set()
    for source, stream in streams:
        if not isinstance(stream, dict):
            continue
        url = stream.get('url')
        external = not public_https(url)
        if external:
            url = stream.get('externalUrl')
        try:
            parsed = public_target(url)
        except ValueError:
            continue
        # External links can point straight at a CDN. Only inspect generic
        # browser handoffs from the configured add-on.
        if (external and parsed.hostname != urlsplit(TOASTFLIX).hostname
                and not parsed.path.lower().endswith((*PROGRESSIVE_SUFFIXES, '.m3u8'))):
            continue
        title = str(stream.get('title', ''))[:1000]
        if item['kind'] == 'series' and not episode_match(
                dict(stream, url=url), source['season'], source['episode'], 'toastflix'):
            # Some ToastFlix servers label the season-specific result "Show E01".
            match = re.fullmatch(r'(.+?)\s+E0*([0-9]+)', title.partition('\n')[0], re.I)
            if (not match or int(match[2]) != source['episode']
                    or words(match[1]) != words(item['name'])):
                continue
        hints = stream.get('behaviorHints')
        proxy = hints.get('proxyHeaders') if isinstance(hints, dict) else None
        headers = proxy.get('request') if isinstance(proxy, dict) else None
        if not external and url not in direct:
            direct.add(url)
            choices[url] = (title, headers)
        else:
            choices.setdefault(url, (title, headers))
    preferred = item.get('preferred_language')
    languages = {preferred} if preferred else set(cache_subtitles.PREFERRED_CODES)
    return sorted(choices.items(), key=lambda entry: (
        not bool(audio_hints(entry[1][0]) & languages), entry[0] not in direct))


class VideoSources(HTMLParser):
    """Read static HTML video alternatives only. Never run a provider page."""

    def __init__(self):
        super().__init__()
        self.in_video = False
        self.urls = []

    def handle_starttag(self, tag, attrs):
        if tag == 'video':
            self.in_video = True
        if self.in_video and tag in ('video', 'source'):
            src = dict(attrs).get('src')
            if src and src not in self.urls and len(self.urls) < SOURCE_TRIALS:
                self.urls.append(src)

    def handle_endtag(self, tag):
        if tag == 'video':
            self.in_video = False


def progressive_container(prefix):
    if prefix[4:8] == b'ftyp':
        return 'mp4'
    if prefix.startswith(b'\x1a\x45\xdf\xa3'):
        return 'mkv'  # Matroska and WebM use the same EBML container.
    return None


def toastflix_targets(url, headers, *, allow_page):
    """Resolve a bounded public HTTPS response without handing remote URLs to FFmpeg."""
    relay = PlaylistRelay(headers, SOURCE_LIMIT)
    with relay.open(url, None) as (response, final_url):
        if response.status != 200:
            return []
        prefix = response.read(512)
        if prefix.removeprefix(b'\xef\xbb\xbf').lstrip().startswith(b'#EXTM3U'):
            return [(final_url, True)]
        if progressive_container(prefix):
            return [(final_url, False)]
        content_type = response.getheader('Content-Type', '').partition(';')[0].strip().lower()
        if not allow_page or content_type != 'text/html':
            return []
        page = prefix + response.read(256 * 1024)
        if len(page) > 256 * 1024:
            return []
    parser = VideoSources()
    try:
        parser.feed(page.decode('utf-8', 'replace'))
        parser.close()
    except AssertionError:  # HTMLParser rejects malformed declarations.
        return []
    targets = []
    for src in parser.urls:
        try:
            target = urljoin(final_url, src)
            public_target(target)
        except ValueError:
            continue
        targets.append((target, None))
    return targets


def _content_length(header_path):
    try:
        with header_path.open('rb') as reply:
            status = reply.readline(1024).split()[1:2]
            if status != [b'200']:
                return None
            length = parse_headers(reply).get('Content-Length')
            if length and length.strip().isdigit():
                value = int(length.strip())
                return value if value > 0 else None
    except (OSError, ValueError):
        return None
    return None


def download_toastflix(url, headers, trial, interrupted, budget, *, preferred_language=None,
                       byte_limit=SOURCE_LIMIT, duration=None, target_mbps=None,
                       prefer_hd=False, native_uhd=False, rates=None):
    # Resolve at most one static page. Revalidate each redirect and each
    # alternate independently, including destinations with no file suffix.
    pending = [(url, None)]
    visited = set()
    while pending and len(visited) < 2 * (SOURCE_TRIALS + 1):
        target, playlist = pending.pop(0)
        if (target, playlist) in visited:
            continue
        visited.add((target, playlist))
        if interrupted():
            raise Interrupted()
        if not budget(0):
            raise WaitingForSpace()
        try:
            path = public_target(target).path.lower()
            if playlist is None:
                if path.endswith('.m3u8'):
                    playlist = True
                elif path.endswith(PROGRESSIVE_SUFFIXES):
                    playlist = False
                else:
                    pending[:0] = toastflix_targets(target, headers, allow_page=target == url)
                    continue
            # A failed alternative may have left a partial transfer.
            (trial/'source.mp4').unlink(missing_ok=True)
            (trial/'source.mkv').unlink(missing_ok=True)
            if playlist:
                raw = download_hls(target, headers, trial, interrupted, budget, preferred_language,
                                   byte_limit=byte_limit, duration=duration, target_mbps=target_mbps,
                                   prefer_hd=prefer_hd, native_uhd=native_uhd, rates=rates)
            else:
                raw = download_progressive(target, headers, trial, interrupted, budget,
                                           min(byte_limit, SOURCE_LIMIT), rates=rates)
                if isinstance(raw, str):
                    pending.insert(0, (raw, None))
                    continue
        except (OSError, ValueError, HTTPException):
            continue
        if raw:
            return raw
    return None


def download_progressive(url, headers, trial, interrupted, budget, byte_limit, *, rates=None):
    """Return a verified container path, a redirect URL, or None."""
    host = public_target(url).hostname
    address = public_address(host)
    raw = trial/'source.mp4'
    response = trial/'headers'
    total = None
    timeout = 1800
    command = ['/usr/bin/curl', '-q', '-fsS', '--noproxy', '*', '--proto', '=https',
               '--resolve', f'{host}:443:{address}', '--connect-timeout', '10',
               '--max-time', str(timeout), '--speed-limit', str(TRIAL_MIN_SPEED),
               '--speed-time', str(TRIAL_SPEED_WINDOW),
               '--max-filesize', str(byte_limit), '--dump-header', str(response)]
    for key, value in playback_headers(headers).items():
        command.extend(['--header', f'{key}: {value}'])
    def check():
        nonlocal total
        if rates is not None:
            if total is None and response.exists():
                total = _content_length(response)
            rates.observe(raw, total)
        return interrupted() or not budget(0) or (
            raw.exists() and raw.stat().st_size > byte_limit)
    try:
        good = run([*command, '-o', str(raw), '--', url], check, timeout + 10)
    except Interrupted:
        if interrupted():
            raise
        if not budget(0):
            raise WaitingForSpace()
        return None
    if not good:
        return None
    with response.open('rb') as reply:
        status = reply.readline(1024).split()[1:2]
        if status and status[0] in (b'301', b'302', b'303', b'307', b'308'):
            location = parse_headers(reply).get('Location')
            raw.unlink(missing_ok=True)
            return urljoin(url, location) if location else None
    if status != [b'200'] or not raw.is_file() or not 0 < raw.stat().st_size <= byte_limit:
        raw.unlink(missing_ok=True)
        return None
    with raw.open('rb') as video:
        container = progressive_container(video.read(8))
    if not container:
        raw.unlink()
        return None
    return raw.rename(trial / ('source.' + container))


def download_hls(url, headers, trial, interrupted, budget, preferred_language=None, *,
                 byte_limit=SOURCE_LIMIT, duration=None, target_mbps=None, prefer_hd=False,
                 native_uhd=False, rates=None):
    raw = trial/'source.mkv'
    def new_relay():
        return PlaylistRelay(headers, byte_limit, LANGUAGE_CODES, preferred_language,
                             duration=duration, target_mbps=target_mbps,
                             prefer_hd=prefer_hd, native_uhd=native_uhd)

    relay = new_relay()
    deadline = time.monotonic() + HLS_TIMEOUT

    def check():
        if rates is not None:
            rates.observe(raw, None)
        return (interrupted() or not budget(0) or relay.failed.is_set()
                or time.monotonic() >= deadline
                or (raw.exists() and raw.stat().st_size > byte_limit))

    complete = False
    try:
        with tempfile.TemporaryDirectory(prefix='hls-', dir=trial) as directory:
            staged = relay.stage(url, Path(directory), check)
            if staged is None:
                # Byte ranges can point into an object larger than the cached feature.
                relay = new_relay()
                source = relay.listen(url)
                protocols = ['-protocol_whitelist', 'http,tcp,crypto', '-http_proxy', '']
            else:
                source = nullcontext(str(staged))
                protocols = ['-protocol_whitelist', 'file,crypto']
            if not check():
                with source as local:
                    command = [FFMPEG, '-nostdin', '-y', '-v', 'error', '-xerror', *protocols,
                               '-f', 'hls', '-allowed_extensions', 'ALL', '-extension_picky', '0',
                               '-max_reload', '2', '-i', local, '-map', '0:p:0:v:0', '-map', '0:p:0:a',
                               '-c', 'copy', str(raw)]
                    complete = run(command, check, max(0, deadline - time.monotonic()))
    except (OSError, ValueError, HTTPException, Interrupted):
        complete = False
    if interrupted():
        raise Interrupted()
    if not budget(0):
        raise WaitingForSpace()
    if complete and not relay.failed.is_set() and raw.is_file() and 0 < raw.stat().st_size <= byte_limit:
        return raw
    return None


def candidates(item, addon, failures, *, donor=False, tv_picture=True, unreachable=None,
               minimum_height=0, skipped_dubs=None):
    """Rank sources from every known catalog ID, skipping excluded or cooling sources.

    Listings under the canonical ID do not hide the alternate ID: when the
    canonical transfers fail, the next attempt still reaches the alternate copy.
    """
    purpose = ('donor:' if donor else 'native-uhd:' if minimum_height == 2160 else 'primary:')
    purpose += item.get('preferred_language') or ''
    groups = []
    for source in source_ids(item):
        streams = fetch_listing(addon, source_id(source), item['kind'])
        if streams is None:
            if unreachable is not None:
                unreachable.append(('stremio', source_id(source)))
            continue
        groups.append(select(source, streams, donor=donor, tv_picture=tv_picture,
                             minimum_height=minimum_height, skipped_dubs=skipped_dubs))
    choices = interleave(groups)
    if failures is not None:
        choices = failures.eligible(item['id'], choices, purpose)
    return choices


def acquire(item, addon, work, commit, interrupted, budget, ports, rates, *,
            stage=lambda _status: None, failures=None, tv_upgrade=None, target_mbps=None,
            prepare_source=None, minimum_height=0, race_budget=None):
    film = item['kind']=='movie'
    runtime = item.get('runtime')
    preferred = item.get('preferred_language')
    purpose = ('native-uhd:' if minimum_height == 2160 else 'primary:') + (preferred or '')
    default_codes = cache_subtitles.PREFERRED_CODES if film else cache_subtitles.CODES
    codes = (preferred,) if preferred and not item.get('original_audio') else default_codes
    if film and not movie_runtime(runtime):
        raise Unavailable('Missing feature runtime')
    unreachable = []
    skipped_dubs = set()
    if prepare_source is None:
        def prepare_source(raw, trial):
            return prepare(raw, trial, item, codes, interrupted, stage, defer_captions=not film)
    choices = candidates(item, addon, failures, tv_picture=tv_upgrade is not None or minimum_height > 0,
                         unreachable=unreachable, minimum_height=minimum_height, skipped_dubs=skipped_dubs)
    attempted = incomplete = False

    def accept_torrent(choice, raw, trial):
        nonlocal incomplete
        if interrupted():
            raise Interrupted()
        if raw is None:
            incomplete = True
            if failures is not None:
                failures.defer(item['id'], choice, INCOMPLETE_TRANSFER_COOLDOWN)
                print('Cache source cooling down', item['id'], 'Incomplete download', flush=True)
            return None
        try:
            result = prepare_source(raw, trial)
        except CaptionsUnavailable:
            if not interrupted() and failures is not None:
                failures.defer(item['id'], choice, UNVERIFIED_CAPTIONS_COOLDOWN, purpose)
                print('Cache source cooling down', item['id'], 'Matching captions could not be verified', flush=True)
            return None
        except (ValueError, KeyError, subprocess.CalledProcessError):
            result = None
        if result is False:
            # The file could still supply tracks in another language.
            if failures is not None and not interrupted():
                failures.reject(item['id'], choice, purpose)
            return None
        if result is None:
            if failures is not None and not interrupted():
                if minimum_height == 2160:
                    failures.reject(item['id'], choice, purpose)
                else:
                    failures.reject(item['id'], choice)
            return None
        if interrupted() or not commit(*result):
            raise Interrupted()
        return result[2]

    def race_torrents(subset):
        nonlocal attempted
        if interrupted():
            raise Interrupted()
        with tempfile.TemporaryDirectory(prefix='race-', dir=work) as directory:
            if not rates.race_slot.acquire(blocking=False):
                return None, subset
            try:
                # The engines store pieces as well as downloaded files. Media
                # preparation runs on one candidate at a time.
                needed = 2 * sum(source_budget(choice[3]) for choice in subset[:2]) + SOURCE_LIMIT + 100_000_000
                if not race_budget(needed):
                    return None, subset
                attempted = True
                stage('Downloading')
                retry = set()
                winner = None
                stop_losers = threading.Event()

                def transfer(choice, trial, pair):
                    with rates.reporting(item['id'], trial):
                        return download_source(choice, trial, lambda: stop_losers.is_set() or interrupted(),
                                               budget, pair, rates)

                with ThreadPoolExecutor(max_workers=2) as pool:
                    futures = {}
                    try:
                        for index, (choice, pair) in enumerate(zip(subset[:2], (ports, RACE_PORT_PAIR))):
                            trial = Path(directory)/str(index)
                            trial.mkdir()
                            futures[pool.submit(transfer, choice, trial, pair)] = (index, choice, trial)
                        for future in as_completed(futures):
                            index, choice, trial = futures[future]
                            try:
                                raw = future.result()
                            except (EngineBusy, Unavailable):
                                # A worker startup failure says nothing about the source.
                                retry.add(index)
                                continue
                            duration = accept_torrent(choice, raw, trial)
                            if duration is not None:
                                winner = (choice, raw, trial, duration)
                                break
                            stage('Downloading')
                    finally:
                        stop_losers.set()
                if winner:
                    choice, raw, trial, duration = winner
                    for other in Path(directory).iterdir():
                        if other != trial:
                            shutil.rmtree(other)
                    race_budget(source_budget(choice[3]))
            finally:
                rates.race_slot.release()
            if winner:
                if tv_upgrade:
                    tv_upgrade(raw, trial, duration)
                return choice, []
        return None, [choice for index, choice in enumerate(subset) if index >= 2 or index in retry]

    def try_torrent_choices(subset, limit=SOURCE_TRIALS, *, race=False):
        nonlocal attempted
        subset = subset[:limit]
        if race and race_budget is not None and len(subset) >= 2:
            chosen, subset = race_torrents(subset)
            if chosen is not None:
                return chosen
        for choice in subset:
            if interrupted():
                raise Interrupted()
            maxsize = source_budget(choice[3])
            if not budget(2 * maxsize + SOURCE_LIMIT + 100_000_000):
                continue
            attempted = True
            stage('Downloading')
            with tempfile.TemporaryDirectory(prefix='job-', dir=work) as directory:
                trial = Path(directory)
                pause = paused_uhd(work, item['id'], choice, trial) if minimum_height == 2160 else nullcontext()
                with pause, (rates.reporting(item['id'], trial) if rates is not None else nullcontext()):
                    raw = download_source(choice, trial, interrupted, budget, ports, rates)
                duration = accept_torrent(choice, raw, trial)
                if duration is not None:
                    if tv_upgrade:
                        tv_upgrade(raw, trial, duration)
                    return choice
        return None

    if minimum_height == 0:
        hd_choices = [c for c in choices if len(c[0]) < 2 or c[0][1] >= 720]
        if not film:
            # Keep the existing language order within each picture tier.
            hd_choices.sort(key=lambda c: {1080: 0, 720: 1, 2160: 2}.get(c[0][1], 0)
                            if len(c[0]) >= 2 else 0)
        sd_choices = [c for c in choices if len(c[0]) >= 2 and c[0][1] < 720]
    else:
        hd_choices = choices
        if minimum_height == 2160:
            # Only reorder eligible choices, before applying the trial limit.
            def fresh(choice):
                path = paused_path(work, item['id'], choice)
                return path.is_symlink() or not path.is_file()
            hd_choices = sorted(choices, key=fresh)
        sd_choices = []

    if (chosen := try_torrent_choices(hd_choices, race=not film and minimum_height == 0)) is not None:
        return chosen
    if interrupted():
        raise Interrupted()
    direct = toastflix_sources(item, unreachable)
    for url, (title, headers) in direct[:SOURCE_TRIALS]:
        if interrupted():
            raise Interrupted()
        if minimum_height and UPSCALE.search(title):
            continue
        options = {}
        is_hls = urlsplit(url).path.lower().endswith('.m3u8')
        if is_hls:
            if not film and minimum_height == 0:
                options['prefer_hd'] = True
            if minimum_height == 2160:
                options['native_uhd'] = True
        if target_mbps:
            options['target_mbps'] = target_mbps
        if ((tv_upgrade or minimum_height == 2160) and is_hls
                and budget(2 * TV_SOURCE_LIMIT + SOURCE_LIMIT + 100_000_000)):
            options['byte_limit'] = TV_SOURCE_LIMIT
        elif not budget(3 * SOURCE_LIMIT + 100_000_000):
            break
        if film:
            options['duration'] = runtime * 60
        attempted = True
        stage('Downloading')
        with tempfile.TemporaryDirectory(prefix='job-', dir=work) as directory:
            trial = Path(directory)
            languages = audio_hints(title)
            advertised = next(iter(languages)) if len(languages) == 1 else None
            language = preferred if item.get('original_audio') else preferred or advertised
            with (rates.reporting(item['id'], trial) if rates is not None else nullcontext()):
                raw = download_toastflix(url, headers, trial, interrupted, budget,
                                         preferred_language=language, rates=rates, **options)
            if raw is None:
                continue
            try:
                result = prepare_source(raw, trial)
            except (ValueError, KeyError, subprocess.SubprocessError):
                continue
            if result:
                if commit(*result):
                    if tv_upgrade:
                        tv_upgrade(raw, trial, result[2])
                    return (), 'toastflix', 0, SOURCE_LIMIT
                raise Interrupted()
    if interrupted():
        raise Interrupted()
    # Fall back to SD only after every HD torrent and direct source failed (bounded trials).
    if sd_choices and (chosen := try_torrent_choices(sd_choices, limit=min(SD_FALLBACK_TRIALS, SOURCE_TRIALS))) is not None:
        return chosen
    if interrupted():
        raise Interrupted()
    if not choices and not direct:
        if unreachable:
            # A timeout says nothing about availability. Retry soon instead of
            # waiting out the long "no source" delay.
            raise CatalogUnavailable(', '.join(f'{name} {video}' for name, video in unreachable))
        if skipped_dubs:
            raise UnwantedDub('Skipped unwanted dub')
        raise Unavailable('No eligible matching source')
    if not attempted:
        raise WaitingForSpace()
    if incomplete and minimum_height:
        raise IncompleteTransfer('Incomplete download')
    raise Unavailable('No complete playable file within the cache limit')


def mobile_compatible(video, size):
    return (video['codec_name'] == 'h264' and video.get('height', 0) <= 1080
            and video.get('width', 0) <= 1920 and cache_picture.frame_rate(video) <= 60
            and video.get('color_transfer') not in ('smpte2084', 'arib-std-b67')
            and video.get('pix_fmt') == 'yuv420p' and size <= SOURCE_LIMIT)


def detect_audio_language(path, stream_index, duration, interrupted):
    model = os.environ.get('LETTO_CAPTION_MODEL')
    if (not model or not Path(model).is_dir() or not Path(cache_subtitles.WHISPER).is_file()
            or not math.isfinite(duration) or duration <= 0):
        return None
    starts = []
    for pos in (round(min(max(0, duration - 20), max(30, duration * 0.15))),
                round(min(max(0, duration - 20), duration * 0.5))):
        if pos not in starts:
            starts.append(pos)
    clip_len = min(20, max(1, round(duration)))
    try:
        with tempfile.TemporaryDirectory(prefix='.lang-detect-', dir=path.parent) as temp:
            folder = Path(temp)
            wave = folder/'sample.wav'
            transcript = folder/'sample.json'
            for start in starts:
                if interrupted():
                    raise Interrupted()
                wave.unlink(missing_ok=True)
                transcript.unlink(missing_ok=True)
                if not run([FFMPEG, '-nostdin', '-v', 'error', '-y', '-ss', str(start), '-i', str(path),
                            '-map', f'0:{stream_index}', '-t', str(clip_len),
                            '-ac', '1', '-ar', '16000', str(wave)], interrupted, 25):
                    continue
                if not run([cache_subtitles.WHISPER, str(wave), '--model', model,
                            '--task', 'transcribe', '--output-dir', str(folder),
                            '--output-format', 'json', '--verbose', 'False'], interrupted, 90):
                    continue
                try:
                    payload = json.loads(transcript.read_text())
                except (OSError, ValueError):
                    continue
                segments = payload.get('segments') or []
                if any(seg.get('no_speech_prob', 0) <= 0.6 and cache_subtitles.words(str(seg.get('text', '')))
                       for seg in segments):
                    detected = normalize_language(payload.get('language'))
                    if detected:
                        return detected
    except OSError:
        return None
    return None


def repair_cached_audio(video, work, interrupted):
    staged = work/'audio-repaired.mp4'
    try:
        picture, audio, subtitles, duration = probe(video)
        if not picture or not audio or not math.isfinite(duration) or duration <= 0:
            return None
        tracks = [(track, audio_language(track)) for track in audio]
        args = [FFMPEG, '-nostdin', '-y', '-v', 'error', '-i', str(video)]
        if any(needs_channel_layout_fix(track) for track in audio):
            args += ['-map', f"0:{picture['index']}", '-c:v', 'copy', *mux_audio(tracks, repair=True)]
            if subtitles:
                args += ['-map', '0:s', '-c:s', 'copy']
            reason = 'Repaired multichannel audio layout'
        elif len(audio) == 1 and tracks[0][1] == 'und' and os.environ.get('LETTO_CAPTION_MODEL'):
            language = normalize_language(detect_audio_language(video, audio[0]['index'], duration, interrupted))
            if not language or language == 'und':
                return None
            args += ['-map', '0', '-c', 'copy', '-metadata:s:a:0', f'language={language}']
            tracks[0] = (audio[0], language)
            reason = f'Tagged original audio as {language}'
        else:
            return None
        if interrupted() or not run([*args, '-fs', str(SOURCE_LIMIT), '-movflags', '+faststart',
                                     str(staged)], interrupted, 1800):
            return None
        verified, repaired, _, end = probe(staged)
        if (not verified or verified['codec_name'] != picture['codec_name']
                or not abs(end - duration) <= 2 or not 0 < staged.stat().st_size <= SOURCE_LIMIT
                or [audio_language(track) for track in repaired] != [code for _, code in tracks]
                or any(needs_channel_layout_fix(track) for track in repaired)
                or not all(decode_sample(staged, position, interrupted) for position in (5, int(end) - 8))):
            return None
        return staged, reason
    except (OSError, ValueError, KeyError, TypeError, subprocess.SubprocessError):
        return None


def prepare(raw, trial, item, codes, interrupted, stage, *, defer_captions=False):
    def reject(reason):
        print('Cache prepare rejected', item['id'], reason, flush=True)
        return None
    preferred = item.get('preferred_language')
    film = item['kind'] == 'movie'
    runtime = item.get('runtime')
    video, audio, subtitles, duration = probe(raw)
    tracks = audio_plan(audio, native_language=item.get('original_language') if not preferred
                        or item.get('original_audio') else None)
    if not video or not tracks or not 240 < duration < 18000:
        return reject('probe')
    if len(tracks) == 1 and tracks[0][1] == 'und':
        detected = detect_audio_language(raw, tracks[0][0]['index'], duration, interrupted)
        if detected:
            native = normalize_language(item.get('original_language'))
            general_allowed = set(cache_subtitles.CODES) | {'jpn'} | ({native} if native else set())
            if preferred:
                if detected == preferred:
                    tracks = [(tracks[0][0], detected)]
                elif detected in general_allowed:
                    return False
                else:
                    return reject(f'detected_lang:{detected}')
            else:
                allowed = (set(cache_subtitles.PREFERRED_CODES) | {native}) if native else general_allowed
                if detected in allowed:
                    tracks = [(tracks[0][0], detected)]
                else:
                    return reject(f'detected_lang:{detected}')
    expected_end, expected_video = expected_media_duration(video, tracks, subtitles, duration)
    # Matroska often omits per-track rates. Count only video packets so
    # large audio tracks cannot make a starved picture look acceptable.
    if not video.get('bit_rate') or video.get('bit_rate') == 'N/A':
        sizes = trial/'video-sizes.csv'
        with sizes.open('wb') as output:
            subprocess.run([FFPROBE, '-v', 'error', '-select_streams', 'v:0',
                            '-show_entries', 'packet=size', '-of', 'csv=p=0', str(raw)],
                           stdout=output, stderr=subprocess.DEVNULL, check=True, timeout=90)
        with sizes.open('rb') as packets:
            total = sum(int(row.split(b',', 1)[0]) for row in packets if row[:1].isdigit())
        if not total:
            return reject('no_video_packets')
        video = dict(video, bit_rate=int(total * 8 / expected_video))
    if not cache_picture.usable_source(video, audio, duration, raw.stat().st_size):
        return reject('usable_source')
    if film and not matches_movie_runtime(runtime, expected_end):
        return reject('movie_runtime')
    if preferred:
        tracks = [(track, code) for track, code in tracks if code == preferred]
        if not tracks:
            return False
    expected_end, expected_video = expected_media_duration(video, tracks, subtitles, duration)
    compatible = mobile_compatible(video, raw.stat().st_size)
    video_args = (['-c:v', 'copy'] if compatible else
                  cache_picture.mobile_video_args(video, duration, SOURCE_LIMIT, len(tracks),
                                                  hdr_lut=trial/'pq-linear.cube', source=raw))
    if not video_args:
        return reject('video_args')
    stage('Converting')
    staged = trial/'ready.mp4'
    cmd = [FFMPEG, '-nostdin', '-y', '-v', 'error', '-threads', '2', '-i', str(raw),
           '-map', '0:v:0', *video_args, *mux_audio(tracks),
           '-fs', str(SOURCE_LIMIT), '-movflags', '+faststart', str(staged)]
    if not run(cmd, interrupted, 1800 if compatible else max(1800, int(duration * 8))):
        return reject('ffmpeg_failed')
    v, a, _, end = probe(staged)
    if not v or v['codec_name'] != 'h264':
        return reject('video_codec')
    if not a:
        return reject('no_audio')
    if not abs(end - expected_end) <= 2:
        return reject(f'end_duration_diff:{end:.1f}_vs_{expected_end:.1f}')
    if v.get('width', 0) > 1920 or v.get('height', 0) > 1080:
        return reject('dimensions')
    if v.get('pix_fmt') != 'yuv420p':
        return reject('pix_fmt')
    if cache_picture.frame_rate(v) > 60.01:
        return reject('fps')
    if v.get('color_transfer') in ('smpte2084', 'arib-std-b67'):
        return reject('hdr_transfer')
    if not abs(float(v.get('duration', end)) - expected_video) <= 2:
        return reject(f"video_duration_diff:{v.get('duration')}_vs_{expected_video:.1f}")
    if any(x['codec_name'] != 'aac' or needs_channel_layout_fix(x) for x in a):
        return reject('audio_codec_or_layout')
    if [audio_language(x) for x in a] != [lang for _, lang in tracks]:
        return reject('audio_lang_mismatch')
    if film and not movie_video_matches(runtime, v, a, end):
        return reject('movie_match')
    if not 0 < staged.stat().st_size <= SOURCE_LIMIT:
        return reject('size_limit')
    for p in (5, int(end)-8):
        if not decode_sample(staged, p, interrupted):
            return reject(f'decode_sample:{p}')
    execute = lambda args: run(args, interrupted, 30)
    verify = cache_subtitles.sync_verifier(FFMPEG, staged, a, end, execute)
    captions = cache_subtitles.extract(FFMPEG, raw, trial, subtitles, end, execute, verify, codes=codes)
    if not defer_captions:
        captions.update(cache_subtitles.find_missing(FFMPEG, raw, trial, item, v, end,
                                                   captions, execute, verify))
    if not defer_captions and preferred and not item.get('original_audio') and preferred not in captions:
        caption = None
        if item['kind'] == 'series':
            caption = cache_subtitles.transcribe_episode(
                FFMPEG, staged, a, trial, preferred, end,
                lambda args, timeout: run(args, interrupted, timeout), verify)
        if caption is None:
            raise CaptionsUnavailable
        captions[preferred] = caption
    return staged, captions, end


FRAME_BYTES = 24 * 16
MATCH_FPS = 8
OFFSET_STEPS = 16


def match_frames(video, start, rate, count, output, interrupted):
    # Normalize resolution and cadence without comparing catalog labels.
    if not run([FFMPEG, '-nostdin', '-y', '-v', 'error', '-filter_threads', '1',
                '-threads', '2', '-ss', str(start), '-i', str(video),
                '-map', '0:v:0', '-vf', f'fps={rate:.6f},scale=24:16:flags=area,format=gray',
                '-frames:v', str(count), '-threads', '1', '-f', 'rawvideo', str(output)],
               interrupted, 120, raise_timeout=True):
        return ()
    raw = output.read_bytes()
    if len(raw) != count * FRAME_BYTES:
        return ()
    return tuple(raw[i:i + FRAME_BYTES] for i in range(0, len(raw), FRAME_BYTES))


def frame_distance(left, right):
    return sum(abs(a - b) for a, b in zip(left, right)) / FRAME_BYTES


def _sample_pcm(path, stream_index, start, length, rate, fmt, interrupted):
    if start < 0 or length <= 0:
        return b''
    cmd = [FFMPEG, '-nostdin', '-v', 'error', '-ss', f'{start:.3f}', '-i', str(path),
           '-map', f'0:{stream_index}', '-t', f'{length:.3f}', '-vn', '-ac', '1',
           '-ar', str(rate), '-f', fmt, '-']
    try:
        output = subprocess.check_output(cmd, stderr=subprocess.DEVNULL, timeout=25)
    except (OSError, subprocess.SubprocessError):
        if interrupted():
            raise Interrupted()
        return b''
    return output


def _rms_envelope(raw, samples_per_bin):
    import array
    pcm = array.array('h')
    pcm.frombytes(raw[:len(raw) - (len(raw) % 2)])
    bins = len(pcm) // samples_per_bin
    if bins <= 0:
        return []
    out = []
    for i in range(bins):
        chunk = pcm[i * samples_per_bin:(i + 1) * samples_per_bin]
        out.append(math.sqrt(sum(s * s for s in chunk) / samples_per_bin))
    return out


def _audio_correlate_stdlib(x_env, y_env, rate_hz):
    n = len(x_env)
    if n < 20 or len(y_env) < n:
        return None
    x_mean = sum(x_env) / n
    xc = [v - x_mean for v in x_env]
    x_norm = math.sqrt(sum(v * v for v in xc))
    if x_norm <= 1e-6:
        return None
    scores = []
    for k in range(len(y_env) - n + 1):
        y_win = y_env[k:k + n]
        y_mean = sum(y_win) / n
        y_var = sum((v - y_mean) ** 2 for v in y_win)
        if y_var <= 1e-6:
            scores.append(0.0)
            continue
        dot = sum(a * (b - y_mean) for a, b in zip(xc, y_win))
        scores.append(dot / (x_norm * math.sqrt(y_var)))
    best_k = max(range(len(scores)), key=scores.__getitem__)
    best_s = scores[best_k]
    guard = max(1, int(0.5 * rate_hz))
    distant = [s for i, s in enumerate(scores) if abs(i - best_k) > guard]
    margin = best_s - (max(distant) if distant else 0.0)
    return best_k / rate_hz, best_s, margin


def _audio_correlate_numpy(x_bytes, y_bytes, sr):
    import numpy as np
    from scipy import signal
    x_trim = len(x_bytes) - (len(x_bytes) % 4)
    y_trim = len(y_bytes) - (len(y_bytes) % 4)
    x = np.frombuffer(x_bytes[:x_trim], dtype=np.float32).astype(np.float64)
    y = np.frombuffer(y_bytes[:y_trim], dtype=np.float32).astype(np.float64)
    n = len(x)
    if n < sr or len(y) < n:
        return None
    x = x - x.mean()
    x_energy = float(np.dot(x, x))
    if x_energy <= 1e-8 or float(np.std(x)) < 1e-4:
        return None
    acc = np.concatenate(([0.0], np.cumsum(y)))
    sq = np.concatenate(([0.0], np.cumsum(y * y)))
    win_var = sq[n:] - sq[:-n] - (acc[n:] - acc[:-n]) ** 2 / n
    denom = np.sqrt(np.maximum(win_var, 1e-10) * x_energy)
    scores = signal.correlate(y, x, mode='valid') / denom
    k = int(np.argmax(scores))
    s = float(scores[k])
    near = scores.copy()
    guard = max(1, int(0.1 * sr))
    near[max(0, k - guard):k + guard + 1] = 0.0
    margin = s - float(near.max()) if len(near) else s
    return k / sr, s, margin


def audio_alignment(base, donor, audio, donor_audio, duration, donor_duration, interrupted):
    """Match a donor sharing an audio language track across up to +-18s offsets."""
    if not audio or not donor_audio or duration < 90 or abs(donor_duration - duration) > MAX_DURATION_DIFF:
        return None
    base_langs = {audio_language(t): t['index'] for t in audio if audio_language(t) != 'und'}
    donor_langs = {audio_language(t): t['index'] for t in donor_audio if audio_language(t) != 'und'}
    shared = next((code for code in ('eng', 'ita', *base_langs) if code in base_langs and code in donor_langs), None)
    if not shared:
        return None
    bi, di = base_langs[shared], donor_langs[shared]
    try:
        import numpy  # noqa: F401
        from scipy import signal  # noqa: F401
        use_numpy = True
    except ImportError:
        use_numpy = False
    low = max(AUDIO_ALIGN_RADIUS + 2, duration * 0.08)
    high = min(duration - AUDIO_ALIGN_WINDOW - AUDIO_ALIGN_RADIUS - 2,
               donor_duration - AUDIO_ALIGN_WINDOW - 2,
               duration * 0.92)
    if high <= low + 10:
        return None
    steps = 8
    positions = [low + (high - low) * i / (steps - 1) for i in range(steps)]
    offsets = []
    min_score, min_margin = (0.55, 0.15) if use_numpy else (0.65, 0.15)
    for pos in positions:
        if interrupted():
            raise Interrupted()
        y_start = max(0.0, pos - AUDIO_ALIGN_RADIUS)
        y_end = min(donor_duration, pos + AUDIO_ALIGN_WINDOW + AUDIO_ALIGN_RADIUS)
        y_len = y_end - y_start
        if y_len < AUDIO_ALIGN_WINDOW + 1:
            continue
        if use_numpy:
            sr = 4000
            xb = _sample_pcm(base, bi, pos, AUDIO_ALIGN_WINDOW, sr, 'f32le', interrupted)
            yb = _sample_pcm(donor, di, y_start, y_len, sr, 'f32le', interrupted)
            if len(xb) < sr * AUDIO_ALIGN_WINDOW * 4 or len(yb) < len(xb):
                continue
            found = _audio_correlate_numpy(xb, yb, sr)
        else:
            sr = 2000
            xb = _sample_pcm(base, bi, pos, AUDIO_ALIGN_WINDOW, sr, 's16le', interrupted)
            yb = _sample_pcm(donor, di, y_start, y_len, sr, 's16le', interrupted)
            x_env = _rms_envelope(xb, 10)  # 200 Hz envelope (5 ms bins)
            y_env = _rms_envelope(yb, 10)
            found = _audio_correlate_stdlib(x_env, y_env, 200.0)
        if not found:
            continue
        rel, score, margin = found
        if score >= min_score and margin >= min_margin:
            offsets.append((y_start + rel) - pos)
    if len(offsets) < 6:
        return None
    offsets.sort()
    med = offsets[len(offsets) // 2]
    consistent = [o for o in offsets if abs(o - med) <= 0.15]
    if len(consistent) < 6:
        return None
    return 1.0, sum(consistent) / len(consistent)


def _track_has_audio(path, stream_index, duration, interrupted):
    if duration < 30:
        return True
    positions = [duration * f for f in (0.15, 0.5, 0.85)]
    saw_samples = False
    for pos in positions:
        raw = _sample_pcm(path, stream_index, pos, 5, 2000, 's16le', interrupted)
        if len(raw) < 200:
            continue
        saw_samples = True
        env = _rms_envelope(raw, 200)
        if any(level >= 20.0 for level in env):
            return True
    return not saw_samples


def _frame_sweep(base, donor, positions, references, ratio, center_offset, radius_steps,
                 fps, window, output, interrupted):
    scores = []
    for pos, ref in zip(positions, references):
        start = (pos + center_offset - radius_steps / fps) * ratio
        if start < 0:
            return None
        frames = match_frames(donor, start, fps / ratio, window + 2 * radius_steps, output, interrupted)
        if not frames:
            return None
        scores.append([
            sum(frame_distance(left, right) for left, right in zip(ref, frames[i:i + window])) / window
            for i in range(2 * radius_steps + 1)
        ])
    if len(scores) != len(positions):
        return None
    return scores


def native_frame_offset(base, donor, video, donor_video, positions, output, interrupted):
    """Resolve a near-zero UHD match at actual frame cadence, without retiming."""
    try:
        rate = Fraction(video['avg_frame_rate'])
        if rate != Fraction(donor_video['avg_frame_rate']) or not 20 <= rate <= 60:
            return None
    except (ValueError, KeyError, ZeroDivisionError, TypeError):
        return None
    fps = float(rate)
    window = round(2 * fps)
    refs = [match_frames(base, pos, fps, window, output, interrupted) for pos in positions]
    if not all(refs):
        return None
    radius = 4
    scores = _frame_sweep(base, donor, positions, refs, 1, 0, radius, fps, window, output, interrupted)
    if not scores:
        return None
    errors = [sum(column) / len(scores) for column in zip(*scores)]
    best = min(range(len(errors)), key=errors.__getitem__)
    offset = (best - radius) / fps
    if (abs(offset) <= .05 and errors[best] <= 5
            and min(errors[:best] + errors[best + 1:]) - errors[best] >= 2.5
            and all(scene[best] <= min(8, min(scene) + 1) for scene in scores)):
        return offset
    return None


def alignment(base, donor, video, donor_video, duration, donor_duration, trial, interrupted,
              *, audio=None, donor_audio=None, native_uhd=False):
    ratios = [1.0]
    try:
        ratio = float(Fraction(video['avg_frame_rate']) / Fraction(donor_video['avg_frame_rate']))
        if .94 <= ratio <= 1.06 and abs(ratio - 1) > .005:
            ratios.append(ratio)
    except (ValueError, KeyError, ZeroDivisionError, TypeError):
        pass
    if len(ratios) == 1 and audio and donor_audio:
        found = audio_alignment(base, donor, audio, donor_audio, duration, donor_duration, interrupted)
        if found is not None:
            return found
    window = 16
    edge = (window + OFFSET_STEPS) / MATCH_FPS + .5
    positions = [min(duration - edge, duration * fraction)
                 for fraction in (.12, .23, .36, .51, .64, .76, .86, .96)]
    output = trial/'frames.raw'
    references = [match_frames(base, pos, MATCH_FPS, window, output, interrupted) for pos in positions]
    if not all(references):
        return None
    # Require multiple moving scenes so black frames and opening titles cannot
    # establish a match on their own.
    moving = sum(frame_distance(ref[0], ref[-1]) >= 12 for ref in references)
    if moving < 3:
        return None
    for ratio in ratios:
        if abs(donor_duration - duration * ratio) > MAX_DURATION_DIFF:
            continue
        scores = _frame_sweep(base, donor, positions, references, ratio, 0.0, OFFSET_STEPS,
                              MATCH_FPS, window, output, interrupted)
        if scores is not None:
            errors = [sum(column) / len(scores) for column in zip(*scores)]
            best = min(range(len(errors)), key=errors.__getitem__)
            distant = [score for i, score in enumerate(errors) if abs(i - best) > 1]
            if (errors[best] <= 11 and min(distant) - errors[best] >= 2.5
                    and all(scene[best] <= 15 and scene[best] <= min(scene) + 3 for scene in scores)):
                return ratio, (best - OFFSET_STEPS) * ratio / MATCH_FPS
            # A single frame can exceed the error limit during fast motion
            # even though its offset is smaller than the 125 ms sampling step.
            if native_uhd and ratio == 1 and best == OFFSET_STEPS and errors[best] <= 11:
                offset = native_frame_offset(base, donor, video, donor_video, positions, output, interrupted)
                if offset is not None:
                    print('Cache native UHD frame offset seconds', round(offset, 5), flush=True)
                    return 1, offset
        # Stage 2: coarse 1 fps sweep across +-15s, then 8 fps fine refinement.
        coarse_fps = 1
        coarse_window = 6
        coarse_edge = coarse_window + COARSE_OFFSET_SECONDS + 1
        if duration <= coarse_edge * 2:
            continue
        coarse_positions = [max(coarse_edge, min(duration - coarse_edge, duration * fraction))
                            for fraction in (.15, .32, .50, .68, .85)]
        coarse_refs = [match_frames(base, pos, coarse_fps, coarse_window, output, interrupted)
                       for pos in coarse_positions]
        if not all(coarse_refs):
            continue
        coarse_scores = _frame_sweep(base, donor, coarse_positions, coarse_refs, ratio,
                                     0.0, COARSE_OFFSET_SECONDS, coarse_fps, coarse_window,
                                     output, interrupted)
        if coarse_scores is None:
            continue
        coarse_errors = [sum(column) / len(coarse_scores) for column in zip(*coarse_scores)]
        coarse_best = min(range(len(coarse_errors)), key=coarse_errors.__getitem__)
        if coarse_errors[coarse_best] > 24:
            continue
        center = (coarse_best - COARSE_OFFSET_SECONDS) * ratio
        # Refine at 8 fps inside +-2s around the coarse peak.
        fine_edge = (window + OFFSET_STEPS) / MATCH_FPS + abs(center) + 1
        if duration <= fine_edge * 2:
            continue
        fine_positions = [max(fine_edge, min(duration - fine_edge, duration * fraction))
                          for fraction in (.15, .28, .42, .56, .70, .84)]
        fine_refs = [match_frames(base, pos, MATCH_FPS, window, output, interrupted)
                     for pos in fine_positions]
        if not all(fine_refs):
            continue
        refined = _frame_sweep(base, donor, fine_positions, fine_refs, ratio,
                               center / ratio, OFFSET_STEPS, MATCH_FPS, window, output, interrupted)
        if refined is None:
            continue
        errors = [sum(column) / len(refined) for column in zip(*refined)]
        best = min(range(len(errors)), key=errors.__getitem__)
        distant = [score for i, score in enumerate(errors) if abs(i - best) > 1]
        if (errors[best] <= 11 and min(distant) - errors[best] >= 2.5
                and all(scene[best] <= 15 and scene[best] <= min(scene) + 3 for scene in refined)):
            return ratio, center + (best - OFFSET_STEPS) * ratio / MATCH_FPS
    return None


def blend_tracks(base, raw, trial, item, missing, interrupted, base_probe, *, audio_only=False, replace_audio=False):
    video, audio, _, duration = base_probe
    donor_video, donor_audio, subtitles, donor_duration = probe(raw)
    existing = [i for i, track in enumerate(audio) if audio_language(track) == missing]
    if replace_audio and len(existing) != 1:
        return None
    add_audio = not existing
    needs_audio = add_audio or replace_audio
    donor = next((track for track, code in audio_plan(
        donor_audio, native_language=item.get('original_language')) if code == missing), None)
    if not donor_video or (needs_audio and not donor):
        return None
    timing = alignment(base, raw, video, donor_video, duration, donor_duration, trial, interrupted,
                       audio=None if replace_audio else audio,
                       donor_audio=None if replace_audio else donor_audio)
    if timing is None:
        return None
    rate, offset = timing
    staged = None
    final_video, final_audio, end = video, audio, duration
    if needs_audio:
        # Replace only the explicitly reported language, preserving the other tracks.
        staged = trial/'blend.mp4'
        index = existing[0] if replace_audio else len(audio)
        tracks = [f"0:{track['index']}" for track in audio]
        tracks[index:index + 1] = [f"1:{donor['index']}"]
        maps = [part for track in tracks for part in ('-map', track)]
        disposition = ('default' if replace_audio and audio[index].get('disposition', {}).get('default')
                       else '0')
        filters = [f'atrim=start={max(0, offset):.6f}', 'asetpts=PTS-STARTPTS', f'atempo={rate:.8f}']
        if offset < 0:
            filters.append(f'adelay={round(-offset / rate * 1000)}:all=1')
        filters.extend(['apad', f'atrim=duration={duration:.6f}'])
        if target_layout := canonical_aac_layout(donor):
            filters.append(f'aformat=channel_layouts={target_layout}')
        video_tag = ['-tag:v', 'hvc1'] if video.get('codec_name') == 'hevc' else []
        size_limit = (TV_SOURCE_LIMIT if audio_only and base.stat().st_size > SOURCE_LIMIT
                      else SOURCE_LIMIT)
        cmd = [FFMPEG, '-nostdin', '-v', 'error', '-i', str(base), '-i', str(raw),
               '-map', '0:v:0', *maps, *(['-map', '0:s?'] if audio_only else []), '-c', 'copy',
               *video_tag,
               f'-c:a:{index}', 'aac', f'-b:a:{index}', audio_bitrate(donor),
               f'-filter:a:{index}', ','.join(filters),
               f'-metadata:s:a:{index}', f'language={missing}', f'-disposition:a:{index}', disposition,
               '-fs', str(size_limit), '-movflags', '+faststart', str(staged)]
        if not run(cmd, interrupted, 300):
            return None
        final_video, final_audio, _, end = probe(staged)
        if (not copied_video(video, final_video)
                or abs(end - duration) > .5 or staged.stat().st_size >= size_limit
                or [audio_language(track) for track in final_audio] !=
                   [audio_language(track) for track in audio] + ([missing] if add_audio else [])
                or not all(decode_sample(staged, p, interrupted) for p in (5, int(end) - 8))
                or not _track_has_audio(staged, final_audio[index]['index'], end, interrupted)):
            return None
    captions = {}
    if not audio_only and missing in cache_subtitles.CODES:
        execute = lambda args: run(args, interrupted, 30)
        verify = cache_subtitles.sync_verifier(FFMPEG, staged or base, final_audio, end, execute)
        if verify is not None:
            def verify_donor_caption(path, code):
                return cache_subtitles.retime(path, end, rate, offset) and verify(path, code)

            captions = cache_subtitles.extract(FFMPEG, raw, trial, subtitles, donor_duration,
                                               execute, verify_donor_caption, codes=(missing,))
            if missing not in captions:
                captions = cache_subtitles.find_missing(FFMPEG, base, trial,
                                                       dict(item, preferred_language=missing),
                                                       final_video, end, {}, execute, verify)
    if missing in captions:
        return staged, captions[missing], end
    return (staged, None, end) if staged is not None else None


def upgrade(item, addon, work, base, primary, commit, interrupted, budget, ports, rates, failures,
            *, default_languages=None, on_complete=None, audio_only=False, replace_audio=False):
    if interrupted() or (not audio_only and not os.environ.get('LETTO_CAPTION_MODEL')):
        return False
    current = probe(base)
    video, audio, _, duration = current
    output_limit = TV_SOURCE_LIMIT if audio_only and base.stat().st_size > SOURCE_LIMIT else SOURCE_LIMIT
    languages = {audio_language(track) for track in audio}
    if not video:
        return False
    preferred = item.get('preferred_language')
    if preferred:
        targets = [preferred]
    else:
        targets = list(default_languages or cache_subtitles.PREFERRED_CODES)
        native = normalize_language(item.get('original_language'))
        if native and native not in targets:
            targets.append(native)
    if not audio_only and not languages.intersection(targets) and not languages.intersection(cache_subtitles.PREFERRED_CODES):
        return False
    missing = [code for code in targets if (code in languages) == replace_audio]
    if not missing and not audio_only:
        caption_targets = [code for code in cache_subtitles.PREFERRED_CODES if code in targets]
        missing = [code for code in caption_targets
                   if (caption := cache_subtitles.sidecar(base, code)).is_symlink()
                   or not cache_subtitles.valid(caption, duration)]
    if not missing:
        if on_complete is not None:
            on_complete()
        return False
    code = missing[0]
    donor_item = dict(item, preferred_language=code)
    primary_id = primary[1:3] if isinstance(primary, (tuple, list)) and len(primary) >= 3 else None

    def blend(raw, trial):
        if raw is None or interrupted():
            return None
        try:
            return blend_tracks(base, raw, trial, item, code, interrupted, current,
                                **({'audio_only': True, 'replace_audio': replace_audio} if audio_only else {}))
        except (ValueError, KeyError, subprocess.SubprocessError):
            return None

    choices = (choice for choice in candidates(donor_item, addon, failures, donor=True)
               if choice[1:3] != primary_id)
    for choice in list(choices)[:SOURCE_TRIALS if audio_only else 1]:
        maxsize = source_budget(choice[3])
        if not budget(2 * maxsize + output_limit + 100_000_000):
            if audio_only:
                raise WaitingForSpace()
            return False
        with tempfile.TemporaryDirectory(prefix='blend-', dir=work) as directory:
            trial = Path(directory)
            raw = download_source(choice, trial, interrupted, budget, ports, rates)
            result = blend(raw, trial)
            if result is not None:
                return commit(result[0], code, result[1], result[2])
            if not interrupted() and failures is not None:
                if raw is None:
                    failures.defer(item['id'], choice, INCOMPLETE_TRANSFER_COOLDOWN)
                else:
                    failures.reject(item['id'], choice, 'donor:' + code)

    if interrupted() or not budget(2 * SOURCE_LIMIT + output_limit + 100_000_000):
        return False
    for url, (title, headers) in toastflix_sources(donor_item)[:SOURCE_TRIALS]:
        if interrupted():
            return False
        if code not in audio_hints(title):
            continue
        with tempfile.TemporaryDirectory(prefix='blend-', dir=work) as directory:
            trial = Path(directory)
            raw = download_toastflix(url, headers, trial, interrupted, budget,
                                     preferred_language=code, duration=duration)
            result = blend(raw, trial)
            if result is not None:
                return commit(result[0], code, result[1], result[2])
    return False
