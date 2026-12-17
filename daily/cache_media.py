"""Prepare one complete TV-compatible file with the mini's existing tools."""

from contextlib import contextmanager
import json
import math
import os
from pathlib import Path
import re
import shutil
import socket
import subprocess
import tempfile
import threading
import time
import unicodedata

from stremio_sources import episode_match, fetch
import cache_subtitles


ENGINE = Path('/Applications/Stremio.app/Contents/MacOS')
FFMPEG = '/opt/homebrew/bin/ffmpeg'
FFPROBE = '/opt/homebrew/bin/ffprobe'
SOURCE_LIMIT = 2_500_000_000
CACHE_RATE = 8 * 1024**2
SOURCE_TRIALS = 6
EPISODE_SOURCE_COOLDOWN = 60 * 60
MAX_FAILED_EPISODE_SOURCES = 1024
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


class FailedEpisodeSources:
    """Keep recent source failures local to this worker and audio preference."""

    def __init__(self):
        self.deadlines = {}
        self.lock = threading.Lock()

    def eligible(self, episode, choices):
        with self.lock:
            untried = [choice for choice in choices if (episode, choice[1:3]) not in self.deadlines]
            if untried:
                return untried
            now = time.monotonic()
            return [choice for choice in choices if self.deadlines[episode, choice[1:3]] <= now]

    def reject(self, episode, choice):
        with self.lock:
            key = (episode, choice[1:3])
            self.deadlines.pop(key, None)
            self.deadlines[key] = time.monotonic() + EPISODE_SOURCE_COOLDOWN
            if len(self.deadlines) > MAX_FAILED_EPISODE_SOURCES:
                del self.deadlines[next(iter(self.deadlines))]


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
    return abs(duration-expected) <= max(90,expected*.015)


def audio_hints(value):
    found = {LANGUAGE_CODES[word] for word in words(value) if word in LANGUAGE_CODES}
    if '🇮🇹' in value:found.add('ita')
    if '🇬🇧' in value or '🇺🇸' in value:found.add('eng')
    return found


def audio_language(stream):
    tags = stream.get('tags') or {}
    raw = str(tags.get('language') or '').strip().lower()
    code = re.split(r'[-_]',raw,1)[0]
    if code in LANGUAGE_CODES:
        return LANGUAGE_CODES[code]
    if code in UNKNOWN_AUDIO:
        tagged = audio_hints(str(tags.get('title','')))
        return next(iter(tagged)) if len(tagged)==1 else 'und'
    return None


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
    desired=[(track,language) for language,track in found.items() if language!='und']
    if desired:
        return desired
    return [(found['und'],'und')] if 'und' in found else []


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


def select(item, streams):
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
        quality = re.search(r'\b(1080|720|480)p\b', label, re.I)
        peers = re.search(r'👤\s*(\d+)', label)
        if not size or not quality or not peers or not int(peers[1]):
            continue
        length = float(size[1]) * (1024**3 if size[2].lower() == 'gb' else 1024**2)
        if length > SOURCE_LIMIT:
            continue
        avc = bool(re.search(r'(?i)(?:x264|h[. ]?264|avc)', name))
        hints = audio_hints(label+' '+name)
        multilingual = bool(re.search(r'(?i)\b(?:multi(?:lingual|audio)?|dual[ ._-]*audio)\b',name))
        language_rank = 3 if len(hints)==2 else 2 if multilingual else len(hints)
        if preferred:
            language_rank = (4 if hints=={preferred} and not multilingual else
                             3 if preferred in hints else 2 if multilingual else int(not hints))
        if item['kind']=='movie':
            digital = bool(re.search(r'(?i)\b(?:web[. _-]?(?:dl|rip)|blu[. _-]?ray|bdrip|brrip)\b',name))
            rank = (language_rank,digital,avc,int(peers[1]),int(quality[1]),-length)
        else:
            rank = (language_rank,avc,int(quality[1]),int(peers[1]),-length)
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
         'stream=index,codec_name,codec_type,channels,width,height,pix_fmt,duration,avg_frame_rate:stream_tags=language,title:stream_disposition=default,forced:format=duration',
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
        _, audio, _, duration = probe(video)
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
            if (not v or v['codec_name']!='h264' or abs(end-duration)>2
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


def acquire(item, addon, work, commit, interrupted, budget, ports, rates, *,
            stage=lambda _status: None, failed_episodes=None):
    film = item['kind']=='movie'
    runtime = item.get('runtime')
    preferred = item.get('preferred_language')
    codes = (preferred,) if preferred else cache_subtitles.CODES
    if film and not movie_runtime(runtime):
        raise Unavailable('Missing feature runtime')
    media_id = item['imdb']
    if item['kind'] == 'series':
        media_id += f":{item['season']}:{item['episode']}"
    choices = select(item, fetch(addon, media_id, item['kind']))
    if not choices:
        raise Unavailable('No matching source')
    if interrupted():
        raise Interrupted()
    episode = (item['id'], preferred)
    if not film and failed_episodes is not None:
        choices = failed_episodes.eligible(episode, choices)
        if not choices:
            raise Unavailable('All matching episode sources recently failed')
    else:
        failed_episodes = None

    def reject_source(choice):
        if failed_episodes is not None and not interrupted():
            failed_episodes.reject(episode, choice)

    attempted = False
    runtime_mismatch = False
    fastest_partial = None
    shortest_estimate = math.inf
    has_untried_sources = failed_episodes is not None and len(choices) > SOURCE_TRIALS
    choices = choices[:SOURCE_TRIALS]
    with tempfile.TemporaryDirectory(prefix='job-', dir=work) as directory:
        trial = Path(directory)
        saved = None
        alternative_tried = False
        for position, choice in enumerate([*choices, None]):
            stage('Downloading')
            fallback = choice is None
            if saved and (fallback or choice[0][0]<2 or alternative_tried):
                break
            if fallback:
                if has_untried_sources or fastest_partial is None:
                    break
                choice = fastest_partial
            if interrupted():
                raise Interrupted()
            _, info_hash, index, length = choice
            maxsize = min(SOURCE_LIMIT, length + 70_000_000)
            held_size = saved[0].stat().st_size if saved else 0
            if not budget(2 * maxsize + SOURCE_LIMIT + 100_000_000 + held_size):
                continue
            if saved:
                alternative_tried = True
            attempted = True
            try:
                for port in ports:
                    with socket.socket() as test:
                        test.setsockopt(socket.SOL_SOCKET,socket.SO_REUSEADDR,1)
                        test.bind(('127.0.0.1',port))
            except OSError:
                if saved:
                    break
                raise EngineBusy()
            (trial/'loopback.cjs').write_text(ENGINE_PRELOAD)
            (trial/'data').mkdir(exist_ok=True)
            (trial/'server-settings.json').write_text(json.dumps({
                'cacheRoot': str(trial/'data'), 'cacheSize': min(length+50_000_000, SOURCE_LIMIT),
                'localAddonEnabled': False, 'btMaxConnections': 80 // len(PORT_PAIRS), 'btMinPeersForStable': 1,
                'btDownloadSpeedSoftLimit': CACHE_RATE // len(PORT_PAIRS),
                'btDownloadSpeedHardLimit': CACHE_RATE // len(PORT_PAIRS),
            }))
            raw, staged = trial/'source', trial/'ready.mp4'
            with rates.transfer(), subprocess.Popen([str(ENGINE/'node'), '--require', str(trial/'loopback.cjs'),
                                   str(ENGINE/'server.js')], env=dict(os.environ, APP_PATH=str(trial),
                                   FFMPEG_BIN=str(ENGINE/'ffmpeg'), FFPROBE_BIN=str(ENGINE/'ffprobe'),
                                   LETTO_STREAM_PORT=str(ports[0]), LETTO_ADDON_PORT=str(ports[1]),
                                   LETTO_CACHE_RATE=str(rates.path), LETTO_MIN_CACHE_RATE=str(CACHE_RATE//len(PORT_PAIRS)),
                                   LETTO_MAX_CACHE_RATE=str(CACHE_RATE)),
                                  stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL) as process:
                elapsed = 0
                try:
                    engine_ready(process, ports[0], interrupted)
                    url = f'http://127.0.0.1:{ports[0]}/{info_hash}/{index}'
                    timeout = 5400 if fallback else 1800
                    minimum_speed = 16384 if fallback else TRIAL_MIN_SPEED
                    speed_window = 75 if fallback else TRIAL_SPEED_WINDOW
                    cmd = ['/usr/bin/curl', '-q', '-fsS', '--noproxy', '*', '--proto', '=http',
                           '--max-time', str(timeout), '--speed-limit', str(minimum_speed),
                           '--speed-time', str(speed_window),
                           '--max-filesize', str(maxsize), '--limit-rate',
                           str(CACHE_RATE),
                           '-o', str(raw), url]
                    def check():
                        return interrupted() or not budget(0) or (raw.exists() and raw.stat().st_size > maxsize)
                    started = time.monotonic()
                    try:
                        good = run(cmd, check, timeout + 10)
                    except Interrupted:
                        if interrupted():
                            raise
                        good = False
                    finally:
                        elapsed = time.monotonic() - started
                except (EngineBusy, Unavailable):
                    if not saved:
                        raise
                    break
                finally:
                    if process.poll() is None:
                        process.terminate()
                        try:
                            process.wait(timeout=5)
                        except subprocess.TimeoutExpired:
                            process.kill()
                            process.wait()
            if not good or not raw.is_file() or raw.stat().st_size < 20_000_000:
                if interrupted():
                    raise Interrupted()
                if not budget(0):
                    if saved:
                        break
                    raise WaitingForSpace()
                reject_source(choice)
                received = raw.stat().st_size if raw.is_file() else 0
                if not fallback and not good and 0 < received < maxsize:
                    estimate = length * elapsed / received
                    if estimate < shortest_estimate:
                        fastest_partial, shortest_estimate = choice, estimate
                print('Cache source incomplete',item['id'],received,'bytes',round(elapsed),'seconds',flush=True)
                raw.unlink(missing_ok=True)
                continue
            try:
                try:
                    video, audio, subtitles, duration = probe(raw)
                except (ValueError, KeyError, subprocess.CalledProcessError):
                    reject_source(choice)
                    continue
                tracks=audio_plan(audio)
                if preferred:
                    tracks=[(track,code) for track,code in tracks if code==preferred]
                if not video or not tracks or not 240 < duration < 18000:
                    reject_source(choice)
                    continue
                if film and not matches_movie_runtime(runtime,duration):
                    runtime_mismatch = True
                    print('Cache rejected short or mismatched movie',item['id'],round(duration),'seconds',flush=True)
                    continue
                compatible = (video['codec_name'] == 'h264' and video.get('height', 0) <= 1080
                              and video.get('pix_fmt') == 'yuv420p')
                video_args = ['-c:v', 'copy'] if compatible else [
                    '-c:v', 'h264_videotoolbox', '-vf', r'scale=-2:min(1080\,ih)',
                    '-pix_fmt', 'yuv420p', '-g', '48', '-b:v', '3000k']
                stage('Converting')
                cmd = [FFMPEG, '-nostdin', '-y', '-v', 'error', '-threads', '2', '-i', str(raw),
                       '-map', '0:v:0', *video_args,*mux_audio(tracks),
                       '-fs', str(SOURCE_LIMIT), '-movflags', '+faststart', str(staged)]
                if not run(cmd, interrupted, 1800):
                    reject_source(choice)
                    continue
                v, a, _, end = probe(staged)
                labels=[lang for _,lang in tracks]
                if (not v or v['codec_name']!='h264' or not a or abs(end-duration)>2 or
                        any(x['codec_name']!='aac' for x in a) or [audio_language(x) for x in a]!=labels):
                    reject_source(choice)
                    continue
                if film and not movie_video_matches(runtime,v,a,end):
                    runtime_mismatch = True
                    continue
                if not 0 < staged.stat().st_size <= SOURCE_LIMIT or interrupted():
                    continue
                # Do not advertise a partly written or undecodable file.
                for sample_time in (5, int(end)-8):
                    if not decode_sample(staged,sample_time,interrupted):
                        reject_source(choice)
                        break
                else:
                    bilingual = set(labels)==set(cache_subtitles.CODES)
                    if saved and not bilingual:
                        break
                    execute = lambda args:run(args,interrupted,30)
                    verify = cache_subtitles.sync_verifier(FFMPEG,staged,a,end,execute)
                    captions = cache_subtitles.extract(FFMPEG,raw,trial,subtitles,end,execute,verify,codes=codes)
                    captions.update(cache_subtitles.find_missing(FFMPEG,raw,trial,item,v,end,captions,execute,verify))
                    remaining = choices[position+1:]
                    if preferred and preferred not in captions:
                        # Keep looking without replacing an existing playable edition.
                        reject_source(choice)
                        continue
                    try_alternative = (not preferred and not bilingual and
                                       any(candidate[0][0]>=2 for candidate in remaining))
                    if try_alternative:
                        held = trial/'playable.mp4'
                        staged.replace(held)
                        held_captions = {}
                        for code, path in captions.items():
                            stored = trial/f'playable.{code}.vtt'
                            path.replace(stored)
                            held_captions[code] = stored
                        saved = (held,held_captions,end)
                        continue
                    if commit(staged,captions,end):
                        return
                    raise Interrupted()
            except (OSError, ValueError, KeyError, subprocess.SubprocessError):
                pass
            finally:
                raw.unlink(missing_ok=True)
                staged.unlink(missing_ok=True)
        if saved:
            if not interrupted() and commit(*saved):
                return
            raise Interrupted()
    if not attempted:
        raise WaitingForSpace()
    if runtime_mismatch:
        raise Unavailable('No candidate passed the feature runtime check')
    raise Unavailable('No complete playable file within the cache limit')
