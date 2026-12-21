"""Prepare one complete TV-compatible file with the mini's existing tools."""

from contextlib import closing, contextmanager, nullcontext
from fractions import Fraction
from http.client import HTTPException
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
from urllib.parse import urlsplit

from stremio_sources import TOASTFLIX, episode_match, episode_source_alias, fetch_listing, public_https
from cache_hls import PlaylistRelay, playback_headers, public_address, public_target
import cache_subtitles
import cache_picture


ENGINE = Path('/Applications/Stremio.app/Contents/MacOS')
FFMPEG = '/opt/homebrew/bin/ffmpeg'
FFPROBE = '/opt/homebrew/bin/ffprobe'
SOURCE_LIMIT = 2_500_000_000
TV_SOURCE_LIMIT = 10_000_000_000
CACHE_RATE = 8 * 1024**2
SOURCE_TRIALS = 6
UPSCALE = re.compile(r'\bup[ ._-]*scal(?:e|ed|ing)\b', re.IGNORECASE)
HLS_TIMEOUT = 45 * 60
INCOMPLETE_TRANSFER_COOLDOWN = 30 * 60
UNVERIFIED_CAPTIONS_COOLDOWN = 6 * 60 * 60
TRIAL_MIN_SPEED = 128 * 1024
TRIAL_SPEED_WINDOW = 35
PORT_PAIRS = ((19370,19371),(19372,19373),(19374,19375),
              (19376,19377),(19378,19379),(19380,19381))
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
UNKNOWN_AUDIO = {'', 'und', 'unknown', 'mul', 'zxx', 'mis'}


class Unavailable(Exception):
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


class DownloadRates:
    def __init__(self, path):
        self.path = path
        self.active = 0
        self.lock = threading.Lock()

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


def audio_hints(value):
    found = {LANGUAGE_CODES[word] for word in words(value) if word in LANGUAGE_CODES}
    if '🇮🇹' in value:found.add('ita')
    if '🇬🇧' in value or '🇺🇸' in value:found.add('eng')
    return found


def audio_language(stream):
    tags = stream.get('tags') or {}
    raw = str(tags.get('language') or '').strip().lower()
    code = re.split(r'[-_]',raw,maxsplit=1)[0]
    if code in ('ja', 'jpn', 'japanese'):
        return 'jpn'
    if code in LANGUAGE_CODES or cache_subtitles.language(code) == 'spa':
        return cache_subtitles.language(code)
    if re.fullmatch(r'[a-z]{3}', code) and code not in UNKNOWN_AUDIO:
        return code
    if code in UNKNOWN_AUDIO:
        tagged = audio_hints(str(tags.get('title','')))
        return next(iter(tagged)) if len(tagged)==1 else 'und'
    return 'und'


def audio_plan(streams):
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
    desired=[(track,language) for language,track in found.items() if language in cache_subtitles.CODES]
    if desired:
        return desired
    if 'jpn' in found:
        return [(found['jpn'],'jpn')]
    return [(track, code) for code, track in found.items()][:1]


def mux_audio(tracks):
    args=[]
    for i,(track,language) in enumerate(tracks):
        cod=f'a:{i}'
        copy=track['codec_name']=='aac'
        args+=['-map',f"0:{track['index']}",f'-c:{cod}','copy' if copy else 'aac',
               f'-metadata:s:{cod}',f'language={language}',f'-disposition:{cod}','default' if i==0 else '0']
        if not copy:
            channels = track.get('channels') or 2
            if channels == 1:
                bitrate = '144k'
            elif channels == 2:
                bitrate = '256k'
            elif channels <= 6:
                bitrate = '384k'
            else:
                bitrate = '512k'
            args += [f'-b:{cod}', bitrate]
    return args


def select(item, streams, *, donor=False, tv_picture=True, minimum_height=0):
    choices = []
    preferred = item.get('preferred_language')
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
        if length > (TV_SOURCE_LIMIT if uhd else SOURCE_LIMIT):
            continue
        avc = bool(re.search(r'(?i)(?:x264|h[. ]?264|avc)', name))
        hints = audio_hints(label+' '+name)
        multilingual = bool(re.search(r'(?i)\b(?:multi(?:lingual|audio)?|dual[ ._-]*audio)\b',name))
        language_rank = 3 if len(hints)==2 else 2 if multilingual else len(hints)
        if preferred:
            language_rank = (4 if hints=={preferred} and not multilingual else
                             3 if preferred in hints else 2 if multilingual else int(not hints))
        if donor:
            if language_rank < 2:
                continue
            rank = (language_rank, int(peers[1]), -length)
        else:
            # Explicit language requests still win. For the same episode compare
            # resolution and file size before peer count or codec.
            digital = bool(re.search(r'(?i)\b(?:web[. _-]?(?:dl|rip)|blu[. _-]?ray|bdrip|brrip)\b',name))
            rank = (language_rank if preferred else 0, int(quality[1]), language_rank,
                    digital, length, int(peers[1]), avc)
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


def run(args, interrupted, timeout):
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
                return False
            time.sleep(.4)
        return command.returncode == 0


def probe(path):
    raw = subprocess.check_output(
        [FFPROBE, '-v', 'error', '-show_entries',
         'stream=index,codec_name,codec_type,channels,width,height,pix_fmt,duration,start_time,avg_frame_rate,'
         'profile,codec_tag_string,level,r_frame_rate,nb_frames,field_order,sample_aspect_ratio,channel_layout,'
         'color_range,color_space,color_transfer,color_primaries,bit_rate:stream_side_data:'
         'stream_tags=language,title:stream_disposition=default,forced,attached_pic:format=duration',
         '-of', 'json', str(path)], timeout=15, stderr=subprocess.DEVNULL)
    data = json.loads(raw)
    video = next((s for s in data['streams'] if s['codec_type'] == 'video'), None)
    audio = [s for s in data['streams'] if s['codec_type'] == 'audio']
    subtitles = [s for s in data['streams'] if s['codec_type'] == 'subtitle']
    return video, audio, subtitles, float(data['format']['duration'])


def movie_video_matches(runtime, video, audio, duration):
    return bool(video and audio and matches_movie_runtime(runtime,duration)
                and matches_movie_runtime(runtime,float(video.get('duration','nan'))))


def decode_sample(path, position, interrupted):
    return run([FFMPEG,'-nostdin','-v','error','-xerror','-abort_on','empty_output_stream',
                '-ss',str(position),'-i',str(path),'-map','0:v:0','-map','0:a',
                '-t','3','-f','null','-'],interrupted,25)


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
    (trial/'server-settings.json').write_text(json.dumps({
        'cacheRoot': str(trial/'data'), 'cacheSize': min(length+50_000_000, maxsize),
        'localAddonEnabled': False, 'btMaxConnections': 80 // len(PORT_PAIRS), 'btMinPeersForStable': 1,
        'btDownloadSpeedSoftLimit': CACHE_RATE // len(PORT_PAIRS),
        'btDownloadSpeedHardLimit': CACHE_RATE // len(PORT_PAIRS),
    }))
    raw = trial/'source'
    with rates.transfer(), subprocess.Popen([str(ENGINE/'node'), '--require', str(trial/'loopback.cjs'),
                           str(ENGINE/'server.js')], env=dict(os.environ, APP_PATH=str(trial),
                           FFMPEG_BIN=str(ENGINE/'ffmpeg'), FFPROBE_BIN=str(ENGINE/'ffprobe'),
                           LETTO_STREAM_PORT=str(ports[0]), LETTO_ADDON_PORT=str(ports[1]),
                           LETTO_CACHE_RATE=str(rates.path), LETTO_MIN_CACHE_RATE=str(CACHE_RATE//len(PORT_PAIRS)),
                           LETTO_MAX_CACHE_RATE=str(CACHE_RATE)),
                          stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL) as process:
        try:
            engine_ready(process, ports[0], interrupted)
            url = f'http://127.0.0.1:{ports[0]}/{info_hash}/{index}'
            timeout = 1800
            minimum_speed = TRIAL_MIN_SPEED
            speed_window = TRIAL_SPEED_WINDOW
            cmd = ['/usr/bin/curl', '-q', '-fsS', '--noproxy', '*', '--proto', '=http',
                   '--max-time', str(timeout), '--speed-limit', str(minimum_speed),
                   '--speed-time', str(speed_window),
                   '--max-filesize', str(maxsize), '--limit-rate',
                   str(CACHE_RATE),
                   '-o', str(raw), url]
            def check():
                return interrupted() or not budget(0) or (raw.exists() and raw.stat().st_size > maxsize)
            try:
                good = run(cmd, check, timeout + 10)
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
    return raw if good and raw.is_file() and raw.stat().st_size >= 20_000_000 else None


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
    for source, stream in streams:
        if not isinstance(stream, dict):
            continue
        url = stream.get('url')
        if not public_https(url) or not urlsplit(url).path.lower().endswith(('.mp4', '.m3u8')):
            continue
        title = str(stream.get('title', ''))[:1000]
        if item['kind'] == 'series' and not episode_match(
                stream, source['season'], source['episode'], 'toastflix'):
            # Some ToastFlix servers label the season-specific result "Show E01".
            match = re.fullmatch(r'(.+?)\s+E0*([0-9]+)', title.partition('\n')[0], re.I)
            if (not match or int(match[2]) != source['episode']
                    or words(match[1]) != words(item['name'])):
                continue
        hints = stream.get('behaviorHints')
        proxy = hints.get('proxyHeaders') if isinstance(hints, dict) else None
        headers = proxy.get('request') if isinstance(proxy, dict) else None
        choices.setdefault(url, (title, headers))
    preferred = item.get('preferred_language')
    return sorted(choices.items(), key=lambda entry: not bool(
        audio_hints(entry[1][0]) & ({preferred} if preferred else set(cache_subtitles.PREFERRED_CODES))))


def download_toastflix(url, headers, trial, interrupted, budget, *, preferred_language=None,
                       byte_limit=SOURCE_LIMIT, duration=None, target_mbps=None):
    try:
        parsed = public_target(url)
        if parsed.path.lower().endswith('.m3u8'):
            return download_hls(url, headers, trial, interrupted, budget, preferred_language,
                                byte_limit=byte_limit, duration=duration, target_mbps=target_mbps)
        host = parsed.hostname
        address = public_address(host)
    except (OSError, ValueError):
        return None
    raw = trial/'source.mp4'
    response = trial/'headers'
    timeout = 1800
    command = ['/usr/bin/curl', '-q', '-fsS', '--noproxy', '*', '--proto', '=https',
               '--resolve', f'{host}:443:{address}', '--connect-timeout', '10',
               '--max-time', str(timeout), '--speed-limit', str(TRIAL_MIN_SPEED),
               '--speed-time', str(TRIAL_SPEED_WINDOW), '--limit-rate', str(CACHE_RATE),
               '--max-filesize', str(SOURCE_LIMIT), '--dump-header', str(response)]
    for key, value in playback_headers(headers).items():
        command.extend(['--header', f'{key}: {value}'])
    def check():
        return interrupted() or not budget(0) or (
            raw.exists() and raw.stat().st_size > SOURCE_LIMIT)
    try:
        good = run([*command, '-o', str(raw), '--', url], check, timeout + 10)
    except Interrupted:
        if interrupted():
            raise
        if not budget(0):
            raise WaitingForSpace()
        return None
    if good and raw.is_file() and 0 < raw.stat().st_size <= SOURCE_LIMIT:
        with response.open('rb') as reply, raw.open('rb') as video:
            status = reply.readline(1024).split()
            if status[1:2] == [b'200'] and video.read(8)[4:] == b'ftyp':
                return raw
    return None


def download_hls(url, headers, trial, interrupted, budget, preferred_language=None, *,
                 byte_limit=SOURCE_LIMIT, duration=None, target_mbps=None):
    raw = trial/'source.mkv'
    def new_relay():
        return PlaylistRelay(headers, byte_limit, LANGUAGE_CODES, preferred_language,
                             duration=duration, target_mbps=target_mbps)

    relay = new_relay()
    deadline = time.monotonic() + HLS_TIMEOUT

    def check():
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
               minimum_height=0):
    """Rank sources from every known catalog ID, skipping excluded or cooling sources.

    Listings under the canonical ID do not hide the alternate ID: when the
    canonical transfers fail, the next attempt still reaches the alternate copy.
    """
    purpose = ('donor:' if donor else 'primary:') + (item.get('preferred_language') or '')
    groups = []
    for source in source_ids(item):
        streams = fetch_listing(addon, source_id(source), item['kind'])
        if streams is None:
            if unreachable is not None:
                unreachable.append(('stremio', source_id(source)))
            continue
        groups.append(select(source, streams, donor=donor, tv_picture=tv_picture,
                             minimum_height=minimum_height))
    choices = interleave(groups)
    if failures is not None:
        choices = failures.eligible(item['id'], choices, purpose)
    return choices


def acquire(item, addon, work, commit, interrupted, budget, ports, rates, *,
            stage=lambda _status: None, failures=None, tv_upgrade=None, target_mbps=None,
            prepare_source=None, minimum_height=0):
    film = item['kind']=='movie'
    runtime = item.get('runtime')
    preferred = item.get('preferred_language')
    default_codes = cache_subtitles.PREFERRED_CODES if film else cache_subtitles.CODES
    codes = (preferred,) if preferred else default_codes
    if film and not movie_runtime(runtime):
        raise Unavailable('Missing feature runtime')
    unreachable = []
    if prepare_source is None:
        def prepare_source(raw, trial):
            return prepare(raw, trial, item, codes, interrupted, stage)
    choices = candidates(item, addon, failures, tv_picture=tv_upgrade is not None or minimum_height > 0,
                         unreachable=unreachable, minimum_height=minimum_height)
    attempted = False
    for choice in choices[:SOURCE_TRIALS]:
        if interrupted():
            raise Interrupted()
        maxsize = source_budget(choice[3])
        if not budget(2 * maxsize + SOURCE_LIMIT + 100_000_000):
            continue
        attempted = True
        stage('Downloading')
        with tempfile.TemporaryDirectory(prefix='job-', dir=work) as directory:
            trial = Path(directory)
            raw = download_source(choice, trial, interrupted, budget, ports, rates)
            if raw is None:
                if not interrupted() and failures is not None:
                    failures.defer(item['id'], choice, INCOMPLETE_TRANSFER_COOLDOWN)
                    print('Cache source cooling down', item['id'], 'Incomplete download', flush=True)
                continue
            try:
                result = prepare_source(raw, trial)
            except CaptionsUnavailable:
                if not interrupted() and failures is not None:
                    failures.defer(item['id'], choice, UNVERIFIED_CAPTIONS_COOLDOWN, 'primary:' + preferred)
                    print('Cache source cooling down', item['id'], 'Matching captions could not be verified', flush=True)
                continue
            except (ValueError, KeyError, subprocess.CalledProcessError):
                result = None
            if result is False:
                # The file could still supply tracks in another language.
                if failures is not None and not interrupted():
                    failures.reject(item['id'], choice, 'primary:' + preferred)
                continue
            if result is None:
                if failures is not None and not interrupted():
                    failures.reject(item['id'], choice)
                continue
            if commit(*result):
                if tv_upgrade:
                    tv_upgrade(raw, trial, result[2])
                return choice
            raise Interrupted()
    if interrupted():
        raise Interrupted()
    direct = toastflix_sources(item, unreachable)
    for url, (title, headers) in direct[:3]:
        if interrupted():
            raise Interrupted()
        if minimum_height and UPSCALE.search(title):
            continue
        options = {}
        if target_mbps:
            options['target_mbps'] = target_mbps
        if (tv_upgrade and urlsplit(url).path.lower().endswith('.m3u8')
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
            language = item.get('preferred_language') or advertised
            raw = download_toastflix(url, headers, trial, interrupted, budget,
                                     preferred_language=language, **options)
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
    if not choices and not direct:
        if unreachable:
            # A timeout says nothing about availability. Retry soon instead of
            # waiting out the long "no source" delay.
            raise CatalogUnavailable(', '.join(f'{name} {video}' for name, video in unreachable))
        raise Unavailable('No eligible matching source')
    if not attempted:
        raise WaitingForSpace()
    raise Unavailable('No complete playable file within the cache limit')


def mobile_compatible(video, size):
    return (video['codec_name'] == 'h264' and video.get('height', 0) <= 1080
            and video.get('width', 0) <= 1920 and cache_picture.frame_rate(video) <= 60
            and video.get('color_transfer') not in ('smpte2084', 'arib-std-b67')
            and video.get('pix_fmt') == 'yuv420p' and size <= SOURCE_LIMIT)


def prepare(raw, trial, item, codes, interrupted, stage):
    preferred = item.get('preferred_language')
    film = item['kind'] == 'movie'
    runtime = item.get('runtime')
    video, audio, subtitles, duration = probe(raw)
    tracks = audio_plan(audio)
    if not video or not tracks or not 240 < duration < 18000:
        return None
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
            return None
        video = dict(video, bit_rate=int(total * 8 / duration))
    if not cache_picture.usable_source(video, audio, duration, raw.stat().st_size):
        return None
    if film and not matches_movie_runtime(runtime, duration):
        return None
    if preferred:
        tracks = [(track, code) for track, code in tracks if code == preferred]
        if not tracks:
            return False
    compatible = mobile_compatible(video, raw.stat().st_size)
    video_args = (['-c:v', 'copy'] if compatible else
                  cache_picture.mobile_video_args(video, duration, SOURCE_LIMIT, len(tracks),
                                                  hdr_lut=trial/'pq-linear.cube', source=raw))
    if not video_args:
        return None
    stage('Converting')
    staged = trial/'ready.mp4'
    cmd = [FFMPEG, '-nostdin', '-y', '-v', 'error', '-threads', '2', '-i', str(raw),
           '-map', '0:v:0', *video_args, *mux_audio(tracks),
           '-fs', str(SOURCE_LIMIT), '-movflags', '+faststart', str(staged)]
    if not run(cmd, interrupted, 1800 if compatible else max(1800, int(duration * 8))):
        return None
    v, a, _, end = probe(staged)
    if (not v or v['codec_name'] != 'h264' or not a or not abs(end-duration) <= 2
            or v.get('width', 0) > 1920 or v.get('height', 0) > 1080
            or v.get('pix_fmt') != 'yuv420p' or cache_picture.frame_rate(v) > 60.01
            or v.get('color_transfer') in ('smpte2084', 'arib-std-b67')
            or not abs(float(v.get('duration', end))-duration) <= 2
            or any(x['codec_name'] != 'aac' for x in a)
            or [audio_language(x) for x in a] != [lang for _, lang in tracks]
            or (film and not movie_video_matches(runtime, v, a, end))
            or not 0 < staged.stat().st_size <= SOURCE_LIMIT
            or not all(decode_sample(staged, p, interrupted) for p in (5, int(end)-8))):
        return None
    execute = lambda args: run(args, interrupted, 30)
    verify = cache_subtitles.sync_verifier(FFMPEG, staged, a, end, execute)
    captions = cache_subtitles.extract(FFMPEG, raw, trial, subtitles, end, execute, verify, codes=codes)
    captions.update(cache_subtitles.find_missing(FFMPEG, raw, trial, item, v, end,
                                               captions, execute, verify))
    if preferred and preferred not in captions:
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
    if not run([FFMPEG, '-nostdin', '-y', '-v', 'error', '-ss', str(start), '-i', str(video),
                '-map', '0:v:0', '-vf', f'fps={rate:.6f},scale=24:16:flags=area,format=gray',
                '-frames:v', str(count), '-threads', '1', '-f', 'rawvideo', str(output)],
               interrupted, 30):
        return ()
    raw = output.read_bytes()
    if len(raw) != count * FRAME_BYTES:
        return ()
    return tuple(raw[i:i + FRAME_BYTES] for i in range(0, len(raw), FRAME_BYTES))


def frame_distance(left, right):
    return sum(abs(a - b) for a, b in zip(left, right)) / FRAME_BYTES


def alignment(base, donor, video, donor_video, duration, donor_duration, trial, interrupted):
    ratios = [1.0]
    try:
        ratio = float(Fraction(video['avg_frame_rate']) / Fraction(donor_video['avg_frame_rate']))
        if .94 <= ratio <= 1.06 and abs(ratio - 1) > .005:
            ratios.append(ratio)
    except (ValueError, KeyError, ZeroDivisionError, TypeError):
        pass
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
        if abs(donor_duration - duration * ratio) > 3:
            continue
        scores = []
        for pos, ref in zip(positions, references):
            start = (pos - OFFSET_STEPS / MATCH_FPS) * ratio
            frames = match_frames(donor, start, MATCH_FPS / ratio, window + 2 * OFFSET_STEPS,
                                  output, interrupted)
            if not frames:
                break
            scores.append([
                sum(frame_distance(left, right) for left, right in zip(ref, frames[i:i + window])) / window
                for i in range(2 * OFFSET_STEPS + 1)
            ])
        if len(scores) != len(positions):
            continue
        errors = [sum(column) / len(scores) for column in zip(*scores)]
        best = min(range(len(errors)), key=errors.__getitem__)
        distant = [score for i, score in enumerate(errors) if abs(i - best) > 1]
        if (errors[best] <= 11 and min(distant) - errors[best] >= 2.5
                and all(scene[best] <= 15 and scene[best] <= min(scene) + 3 for scene in scores)):
            return ratio, (best - OFFSET_STEPS) * ratio / MATCH_FPS
    return None


def blend_tracks(base, raw, trial, item, missing, interrupted, base_probe):
    video, audio, _, duration = base_probe
    donor_video, donor_audio, subtitles, donor_duration = probe(raw)
    add_audio = missing not in {audio_language(track) for track in audio}
    donor = next((track for track, code in audio_plan(donor_audio) if code == missing), None)
    if not donor_video or (add_audio and not donor):
        return None
    timing = alignment(base, raw, video, donor_video, duration, donor_duration, trial, interrupted)
    if timing is None:
        return None
    rate, offset = timing
    staged = None
    final_video, final_audio, end = video, audio, duration
    if add_audio:
        # Preserve the cached video and all existing audio, including its default.
        staged = trial/'blend.mp4'
        index = len(audio)
        filters = [f'atrim=start={max(0, offset):.6f}', 'asetpts=PTS-STARTPTS', f'atempo={rate:.8f}']
        if offset < 0:
            filters.append(f'adelay={round(-offset / rate * 1000)}:all=1')
        filters.extend(['apad', f'atrim=duration={duration:.6f}'])
        cmd = [FFMPEG, '-nostdin', '-v', 'error', '-i', str(base), '-i', str(raw),
               '-map', '0:v:0', '-map', '0:a', '-map', f"1:{donor['index']}", '-c', 'copy',
               f'-c:a:{index}', 'aac', f'-filter:a:{index}', ','.join(filters),
               f'-metadata:s:a:{index}', f'language={missing}', f'-disposition:a:{index}', '0',
               '-fs', str(SOURCE_LIMIT), '-movflags', '+faststart', str(staged)]
        if not run(cmd, interrupted, 300):
            return None
        final_video, final_audio, _, end = probe(staged)
        if (not copied_video(video, final_video)
                or abs(end - duration) > .5 or staged.stat().st_size >= SOURCE_LIMIT
                or [audio_language(track) for track in final_audio] !=
                   [audio_language(track) for track in audio] + [missing]
                or not all(decode_sample(staged, p, interrupted) for p in (5, int(end) - 8))):
            return None
    execute = lambda args: run(args, interrupted, 30)
    verify = cache_subtitles.sync_verifier(FFMPEG, staged or base, final_audio, end, execute)
    if verify is None:
        return None
    def verify_donor_caption(path, code):
        return cache_subtitles.retime(path, end, rate, offset) and verify(path, code)

    captions = cache_subtitles.extract(FFMPEG, raw, trial, subtitles, donor_duration,
                                       execute, verify_donor_caption, codes=(missing,))
    if missing not in captions:
        captions = cache_subtitles.find_missing(FFMPEG, base, trial,
                                               dict(item, preferred_language=missing),
                                               final_video, end, {}, execute, verify)
    return (staged, captions[missing], end) if missing in captions else None


def upgrade(item, addon, work, base, primary, commit, interrupted, budget, ports, rates, failures):
    if interrupted() or not os.environ.get('LETTO_CAPTION_MODEL'):
        return False
    current = probe(base)
    video, audio, _, duration = current
    languages = {audio_language(track) for track in audio}
    if not video or not languages.intersection(cache_subtitles.PREFERRED_CODES):
        return False
    missing = [code for code in cache_subtitles.PREFERRED_CODES if code not in languages]
    if not missing:
        missing = [code for code in cache_subtitles.PREFERRED_CODES
                   if (caption := cache_subtitles.sidecar(base, code)).is_symlink()
                   or not cache_subtitles.valid(caption, duration)]
    if not missing:
        return False
    code = missing[0]
    donor_item = dict(item, preferred_language=code)
    choice = next((choice for choice in candidates(donor_item, addon, failures, donor=True)
                   if choice[1:3] != primary[1:3]), None)
    if choice is None:
        return False
    maxsize = min(SOURCE_LIMIT, choice[3] + 70_000_000)
    if not budget(2 * maxsize + SOURCE_LIMIT + 100_000_000):
        return False
    with tempfile.TemporaryDirectory(prefix='blend-', dir=work) as directory:
        trial = Path(directory)
        raw = download_source(choice, trial, interrupted, budget, ports, rates)
        try:
            result = blend_tracks(base, raw, trial, item, code, interrupted, current) if raw else None
        except (ValueError, KeyError, subprocess.CalledProcessError):
            result = None
        if result is None:
            if not interrupted() and failures is not None:
                if raw is None:
                    failures.defer(item['id'], choice, INCOMPLETE_TRANSFER_COOLDOWN)
                else:
                    failures.reject(item['id'], choice, 'donor:' + code)
            return False
        return commit(result[0], code, result[1], result[2])
