"""Trakt selection and retention for Letto's private media cache."""

import datetime as dt
import json
import math
import os
from pathlib import Path
import re
import shutil
import threading
import tempfile
import time
from urllib.parse import quote

from source import key
from trakt_api import stamp
from discover import SERVICES
import cache_subtitles
from cache_media import SOURCE_LIMIT, matches_movie_runtime, movie_runtime


CAP = 30_000_000_000
FREE = 30_000_000_000
RETENTION = 7 * 86400
SLOW_EPISODE_SECONDS = 5 * 60
ID = re.compile(r'(?:m-[1-9][0-9]{0,11}|e-[1-9][0-9]{0,11}-[1-9][0-9]{0,2}-[1-9][0-9]{0,3})')
REJECTED = re.compile(r'(m-[1-9][0-9]{0,11})-[a-z0-9_]{8}')
IMDB = re.compile(r'tt[0-9]{7,10}')
SLUG = re.compile(r'[a-z0-9-]{1,120}')


def load(path, default):
    return json.loads(path.read_text()) if path.is_file() else default


def save(path, data):
    tmp = path.with_suffix(path.suffix+'.tmp')
    tmp.write_text(json.dumps(data, ensure_ascii=False, separators=(',', ':')))
    os.replace(tmp, path)


def paged(get, path):
    sep = '&' if '?' in path else '?'
    for page in range(1, 41):
        batch = get(f'{path}{sep}limit=100&page={page}')
        if not isinstance(batch, list) or len(batch) > 100:
            raise ValueError('Unverifiable Trakt page')
        yield from batch
        if len(batch) < 100:
            return
    raise ValueError('Trakt pagination incomplete')


def lookup(row):
    return '|'.join(str(row.get(k) or '') for k in ('slug','season','episode','name'))


def episode_metadata(title):
    if isinstance(title,str) and title.strip():
        return {'episodeTitle':title.strip()[:120]}
    return {}


def episode(show, season, number):
    trakt = str(show['ids']['trakt'])
    slug = show['ids'].get('slug', '')
    identity = f'e-{trakt}-{season}-{number}'
    if not ID.fullmatch(identity) or not SLUG.fullmatch(slug):
        raise ValueError('Invalid episode identifier')
    imdb = show['ids'].get('imdb')
    return dict(id=identity,kind='series',trakt=int(trakt),slug=slug,name=show['title'][:110],
                imdb=imdb if isinstance(imdb,str) and IMDB.fullmatch(imdb) else None,
                season=int(season),episode=int(number))


def movie(show):
    ID_ = 'm-'+str(show['ids']['trakt'])
    if not ID.fullmatch(ID_):
        raise ValueError('Invalid film identifier')
    imdb = show['ids'].get('imdb')
    return dict(id=ID_,kind='movie',trakt=int(show['ids']['trakt']),name=show['title'][:110],
                year=show.get('year'),tmdb=show['ids'].get('tmdb'),
                runtime=movie_runtime(show.get('runtime')),
                imdb=imdb if isinstance(imdb,str) and IMDB.fullmatch(imdb) else None)


def release(value, now):
    if not isinstance(value, str) or not value:
        return False
    if len(value)==10:
        return value <= dt.datetime.fromtimestamp(now, dt.timezone.utc).date().isoformat()
    return 0 < stamp(value) <= now


def episode_selection(rows, excluded, now, details):
    items, links = [], {}
    for row in rows:
        if not row.get('episode') or not row.get('season'):
            continue
        slug = row.get('slug') or ''
        if not row.get('provider') and SLUG.fullmatch(slug):
            show = details(f'/shows/{slug}?extended=full')
        else:
            name = row['name']
            candidates = details('/search/show?limit=8&query='+quote(name,safe=''))
            matches = [x['show'] for x in candidates if key(x['show']['title'])==key(name)]
            if len(matches) != 1:
                continue
            show = matches[0]
        if show['ids']['trakt'] in excluded:
            continue
        item = episode(show,row['season'],row['episode'])
        info = details(f"/shows/{item['trakt']}/seasons/{item['season']}/episodes/{item['episode']}?extended=full")
        item['aired'] = release(info.get('first_aired'), now)
        item.update(episode_metadata(info.get('title')) or episode_metadata(row.get('episodeTitle')))
        links[lookup(row)] = item['id']
        items.append(item)
    return items,links


def next_episode(show, detail, now):
    current = (show['season'],show['episode'])
    if not detail:
        return None
    episodes = sorted((x for season in detail if season['number']>0
                       for x in season.get('episodes',[]) if x['number']>0),
                      key=lambda x:(x['season'],x['number']))
    after = next((x for x in episodes if (x['season'],x['number'])>current),None)
    if not after or not release(after.get('first_aired'),now):
        return None
    ids = dict(trakt=show['trakt'],imdb=show['imdb'],slug=show['slug'])
    item = episode(dict(ids=ids,title=show['name']),after['season'],after['number'])
    item['aired'] = True
    item.update(episode_metadata(after.get('title')))
    return item


class State:
    def __init__(self, path, media, now=time.time):
        self.path,self.media,self.now = Path(path),Path(media),now
        self.lock = threading.RLock()
        self.wake = threading.Condition(self.lock)
        self.downloads = {}
        self.blends = set()
        self.episode_started = {}
        self.movie_checks = {}
        self.movie_repairs = set()
        self.db = load(self.path, {'items':{},'leases':{},'links':{},'films':[],
                                  'up':[],'hot':[],'pins':[],'watched':[],'retry':{}})

    def file(self, identity):
        if not isinstance(identity,str) or not ID.fullmatch(identity):
            raise ValueError('Invalid media identifier')
        return self.media/(identity+'.mp4')

    def file_signature(self, identity):
        path=self.file(identity)
        try:
            if not path.is_symlink() and path.is_file():
                info = path.stat()
                if info.st_size>0:
                    return info.st_ino,info.st_size,info.st_mtime_ns
        except FileNotFoundError:
            pass

    def is_dropped(self, identity):
        return (identity.startswith('e-') and
                int(identity.split('-',2)[1]) in self.db.get('dropped_shows',()))

    def ready(self, identity):
        if self.is_dropped(identity):
            return False
        signature = self.file_signature(identity)
        if not signature:
            return False
        if identity.startswith('m-'):
            runtime = self.db['items'].get(identity,{}).get('runtime')
            return self.movie_checks.get(identity)==(signature,runtime)
        return True

    def live(self):
        return {v['id'] for v in self.db['leases'].values() if v['until']>self.now()}

    def persist(self):
        self.db['leases']={k:v for k,v in self.db['leases'].items() if v['until']>self.now()}
        if 'episode_sessions' in self.db:
            self.db['episode_sessions']={k:v for k,v in self.db['episode_sessions'].items() if v['until']>self.now()}
        save(self.path,self.db)

    def update(self, episodes, links, movies, hot, watched, audits=(), successors=None, *,
               watchlist_shows=(), complete_feed=True, dropped_shows=()):
        """Only call after a complete, successful Trakt snapshot."""
        with self.lock:
            self.db['dropped_shows']=sorted(dropped_shows)
            episodes=[item for item in episodes if not self.is_dropped(item['id'])]
            hot=[item for item in hot if not self.is_dropped(item['id'])]
            watchlist_shows=[item for item in watchlist_shows if not self.is_dropped(item['id'])]
            links={key:identity for key,identity in links.items() if not self.is_dropped(identity)}
            self.db['items'].update({x['id']:x for x in (*episodes,*movies,*hot,*watchlist_shows)})
            self.db.update(links=links,up=[x['id'] for x in episodes],films=[x['id'] for x in movies],
                           watchlist_shows=[x['id'] for x in watchlist_shows],
                           hot=[x['id'] for x in hot],watched=sorted(watched))
            if successors is not None:
                self.db['successors']=successors
            if 'successors' in self.db:
                self.db['successors']={head:next_item for head,next_item in self.db['successors'].items()
                                       if not self.is_dropped(head) and not self.is_dropped(next_item['id'])}
            self.db['pins']=[identity for identity in self.db['pins'] if not self.is_dropped(identity)]
            live,pins=self.live(),set(self.db['pins'])
            keep=set(self.db['up']+self.db['films']+self.db['watchlist_shows']+self.db['hot'])|pins|live
            with cache_subtitles.media_lock(self.media):
                self.evict_dropped(live | self.downloads.keys())
                for identity in watched-pins-live:
                    if (not self.is_dropped(identity) and identity in self.db['items']
                            and self.file_signature(identity)):
                        self.remove_media(identity)
                for identity,signature,runtime,valid,duration in audits:
                    if identity not in self.db['items'] or self.file_signature(identity)!=signature:
                        continue
                    self.db['items'][identity]['runtime'] = runtime
                    if valid:
                        self.movie_checks[identity] = signature,runtime
                    elif identity not in live:
                        self.quarantine_movie(identity,duration)
                if complete_feed:
                    now=self.now()
                    self.expire_off_queue(keep,now)
                    self.expire_rejected(now)
                else:
                    # A missing Up Next snapshot breaks the observed absence streak.
                    self.db.pop('off_queue_since',None)
            for identity in self.db['items'].keys()-keep:
                if not self.file_signature(identity):
                    del self.db['items'][identity]
                    self.db['retry'].pop(identity,None)
            self.persist()

    def evict_dropped(self, busy):
        if not self.db['dropped_shows']:
            return
        for identity in tuple(self.db['retry']):
            if self.is_dropped(identity):
                del self.db['retry'][identity]
        suffixes={'.mp4', *('.'+code+'.vtt' for code in cache_subtitles.CODES)}
        identities=set()
        for path in self.media.glob('e-*'):
            identity, _, extension=path.name.partition('.')
            if '.'+extension in suffixes and ID.fullmatch(identity) and self.is_dropped(identity):
                identities.add(identity)
        for identity in identities-busy:
            self.remove_media(identity)

    def remove_media(self, identity):
        video = self.file(identity)
        video.unlink(missing_ok=True)
        for code in cache_subtitles.CODES:
            cache_subtitles.sidecar(video,code).unlink(missing_ok=True)
        self.movie_checks.pop(identity,None)
        self.db.get('language_versions',{}).pop(identity,None)

    def expire_off_queue(self, keep, now):
        previous=self.db.get('off_queue_since',{})
        pending={}
        for identity in self.db['items'].keys()-keep-self.downloads.keys():
            if not self.file_signature(identity):
                continue
            since=min(previous.get(identity,now),now)
            if now-since<RETENTION:
                pending[identity]=since
            else:
                self.remove_media(identity)
                print('Cache expired off-queue video',identity,flush=True)
        self.db['off_queue_since']=pending

    def expire_rejected(self, now):
        directory=self.media.parent/'rejected'
        if directory.is_symlink() or not directory.is_dir():
            return
        for folder in directory.iterdir():
            entry=REJECTED.fullmatch(folder.name)
            if not entry or folder.is_symlink() or not folder.is_dir():
                continue
            try:
                if now-folder.stat().st_mtime<RETENTION:
                    continue
                video=folder/(entry[1]+'.mp4')
                expected={video}|{cache_subtitles.sidecar(video,code) for code in cache_subtitles.CODES}
                contents=list(folder.iterdir())
                if any(path not in expected or path.is_symlink() or not path.is_file() for path in contents):
                    continue
                for path in contents:
                    path.unlink()
                folder.rmdir()
                print('Cache expired quarantined movie',entry[1],flush=True)
            except OSError as error:
                print('Cache quarantine cleanup deferred',type(error).__name__,flush=True)

    def ordered(self):
        blocked=set(self.db['watched'])-set(self.db['pins'])
        repairs = [i for i in self.db['films'] if i in self.movie_repairs]
        ordered = dict.fromkeys(self.db['hot']+self.db['up']+repairs+self.db['films']+
                                self.db.get('watchlist_shows',[])+self.db['pins'])
        return [i for i in ordered if i not in blocked and self.db['items'][i].get('aired')
                and self.db['items'][i].get('imdb')
                and (not i.startswith('m-') or movie_runtime(self.db['items'][i].get('runtime')))]

    def future_language(self, identity):
        if not identity.startswith('e-'):
            return None
        show, season, episode = map(int,identity.split('-')[1:])
        saved = self.db.get('future_languages',{}).get(str(show))
        if saved and (season,episode)>tuple(saved['after']):
            return saved['language']
        return None

    def set_future_language(self, identity, code):
        if code not in cache_subtitles.CODES:
            return False
        with self.wake:
            item = self.db['items'].get(identity,{})
            if item.get('kind')!='series':
                return False
            show = str(item['trakt'])
            preferences = self.db.setdefault('future_languages',{})
            saved = preferences.get(show)
            if saved and saved['language']==code:
                return True
            retries = self.db['retry']
            self.db['retry']={key:value for key,value in retries.items() if not key.startswith('e-'+show+'-')}
            preferences[show]={'language':code,'after':[item['season'],item['episode']]}
            try:
                self.persist()
            except OSError:
                self.db['retry']=retries
                if saved is None:
                    preferences.pop(show)
                else:
                    preferences[show]=saved
                raise
            self.wake.notify_all()
            return True

    def replacement(self, identity, signature, code):
        # Only upcoming episodes are eligible for replacement. Keep their old
        # files playable until the new source is complete and no lease is live.
        if not code or (identity not in self.db['hot'] and identity not in self.db['up']):
            return False
        caption = cache_subtitles.sidecar(self.file(identity),code)
        return (identity not in self.live() and
                (self.db.get('language_versions',{}).get(identity)!=[list(signature),code]
                 or caption.is_symlink() or not caption.is_file()))

    def record_language(self, identity, signature, code):
        self.db.setdefault('language_versions',{})[identity]=[list(signature),code]

    def task(self, prefer_movies=False):
        with self.lock:
            ordered = self.ordered()
            if prefer_movies:
                ordered.sort(key=lambda i: self.db['items'][i]['kind'] != 'movie')
            for i in ordered:
                if i in self.downloads or abs(self.db['retry'].get(i,0))>self.now():
                    continue
                signature, code = self.file_signature(i), self.future_language(i)
                if not signature or self.replacement(i,signature,code):
                    item = self.db['items'][i].copy()
                    if code:
                        item.update(preferred_language=code,cache_signature=signature)
                    return item

    def take(self, prefer_movies=False):
        with self.lock:
            item = self.task(prefer_movies)
            if item:
                identity = item['id']
                self.downloads[identity] = 0
                if item['kind'] == 'series':
                    self.episode_started[identity] = self.now()
            return item

    def slow_episodes(self):
        with self.lock:
            now = self.now()
            delayed = {i for i, start in self.episode_started.items()
                       if now - start >= SLOW_EPISODE_SECONDS}
            retries = {i for i, deadline in self.db['retry'].items()
                       if i.startswith('e-') and deadline > 0}
            return {i for i in delayed | retries if not self.ready(i)}

    def should_stop(self, identity, prioritize_next=True, *, language=None, signature=None):
        with self.lock:
            if (identity not in self.ordered() or self.future_language(identity)!=language
                    or self.file_signature(identity)!=signature
                    or (signature and not self.replacement(identity,signature,language))):
                return True
            if not prioritize_next or identity in self.db['hot']:
                return False
            todo = self.task()
            return bool(todo and todo['id']!=identity and todo['id'] in self.db['hot'])

    def commit(self, identity, staged, prioritize_next=True, captions=None, duration=None, *,
               language=None, signature=None):
        with self.lock, cache_subtitles.media_lock(self.media):
            film = identity.startswith('m-')
            runtime = self.db['items'].get(identity,{}).get('runtime')
            if self.should_stop(identity,prioritize_next,language=language,signature=signature):
                return False
            if language and (not captions or language not in captions):
                return False
            if film and (duration is None or not matches_movie_runtime(runtime,duration)):
                return False
            video = self.file(identity)
            if language:
                # Publish the pair under the media lock. Restore the old cut's
                # captions if either file cannot be installed.
                with tempfile.TemporaryDirectory(dir=self.media) as backup:
                    target = cache_subtitles.sidecar(video,language)
                    moved = []
                    installed = False
                    try:
                        for code in cache_subtitles.CODES:
                            old = cache_subtitles.sidecar(video,code)
                            if old.is_symlink() or old.exists():
                                saved = Path(backup)/old.name
                                os.replace(old,saved)
                                moved.append((saved,old))
                        os.replace(captions[language],target)
                        installed = True
                        os.replace(staged,video)
                    except OSError:
                        if installed:
                            target.unlink(missing_ok=True)
                        for saved,old in moved:
                            os.replace(saved,old)
                        raise
                self.record_language(identity,self.file_signature(identity),language)
                return True
            os.replace(staged,video)
            if film:
                self.movie_checks[identity] = self.file_signature(identity),runtime
                self.movie_repairs.discard(identity)
            for code in cache_subtitles.CODES:
                if captions and code in captions:
                    try:
                        os.replace(captions[code],cache_subtitles.sidecar(video,code))
                    except OSError:
                        print('Cache subtitle deferred',identity,code,flush=True)
            return True

    def commit_blend(self, identity, staged, code, caption, duration, *, language, signature):
        with self.lock, cache_subtitles.media_lock(self.media):
            if (identity not in self.ordered() or identity in self.live()
                    or self.future_language(identity) != language
                    or self.file_signature(identity) != signature):
                return False
            film = identity.startswith('m-')
            runtime = self.db['items'][identity].get('runtime')
            if film and not matches_movie_runtime(runtime, duration):
                return False
            video = self.file(identity)
            target = cache_subtitles.sidecar(video, code)
            with tempfile.TemporaryDirectory(dir=self.media) as backup:
                previous = Path(backup)/target.name
                had_caption = target.is_symlink() or target.exists()
                if had_caption:
                    os.replace(target, previous)
                try:
                    os.replace(caption, target)
                    if staged is not None:
                        os.replace(staged, video)
                except OSError:
                    if had_caption:
                        os.replace(previous, target)
                    else:
                        target.unlink(missing_ok=True)
                    raise
            if language:
                self.record_language(identity, self.file_signature(identity), language)
            if film:
                self.movie_checks[identity] = self.file_signature(identity), runtime
            return True

    def quarantine_movie(self, identity, duration):
        directory = self.media.parent/'rejected'
        if directory.is_symlink():
            raise ValueError('Unsafe rejected cache directory')
        directory.mkdir(mode=0o700,exist_ok=True)
        target = Path(tempfile.mkdtemp(prefix=identity+'-',dir=directory))
        video = self.file(identity)
        video.replace(target/video.name)
        for code in cache_subtitles.CODES:
            sidecar = cache_subtitles.sidecar(video,code)
            if sidecar.exists():
                sidecar.replace(target/sidecar.name)
        self.movie_checks.pop(identity,None)
        self.db['retry'].pop(identity,None)
        self.movie_repairs.add(identity)
        print('Cache quarantined movie',identity,round(duration),'seconds',flush=True)

    def claim(self, identity, session, action, *, resume=False, recover=None):
        with self.lock:
            if action=='complete':
                return self.complete(identity,session)
            if identity not in self.db['items']:
                return False
            if action=='pin':
                if self.is_dropped(identity):
                    return False
                if identity in self.db['pins']:
                    self.db['pins'].remove(identity)
                else:
                    self.db['pins'].append(identity)
                    self.db.get('off_queue_since',{}).pop(identity,None)
            elif action=='start':
                if not self.ready(identity):
                    return False
                if resume:
                    if isinstance(recover,dict) and 'point' in recover:
                        self._checkpoint(identity,recover.get('session'),recover.get('step'),recover.get('point'))
                    entry=self.db.setdefault('resume',{}).setdefault(identity,{})
                    if entry.get('session')!=session:
                        entry.update(session=session,step=0,finished=False)
                self.db['leases'][session]={'id':identity,'until':self.now()+150}
                self.db.get('off_queue_since',{}).pop(identity,None)
                if identity.startswith('e-'):
                    self.db.setdefault('episode_sessions',{})[session]={'id':identity,'until':self.now()+2*86400}
            else:
                lease=self.db['leases'].get(session)
                if not lease or lease['id']!=identity:
                    return False
                if action=='stop':
                    self.db['leases'].pop(session,None)
                elif action=='heartbeat':
                    lease['until']=self.now()+150
                else:
                    return False
            self.persist()
            if action!='heartbeat':
                self.wake.notify_all()
            return True

    @staticmethod
    def valid_point(point):
        if not isinstance(point,dict):
            return False
        position,duration=point.get('position'),point.get('duration')
        return (type(position) in (int,float) and type(duration) in (int,float) and
                0.25<=position<duration<=86400 and math.isfinite(position) and math.isfinite(duration))

    def resume(self, identity):
        with self.lock:
            entry=self.db.get('resume',{}).get(identity,{})
            return {'resume':entry['point']} if 'point' in entry else {}

    def seed_resume(self, identity, point):
        with self.lock:
            if identity not in self.db['items'] or not self.ready(identity) or not self.valid_point(point):
                return False
            entry=self.db.setdefault('resume',{}).setdefault(identity,{})
            if 'point' not in entry:
                entry['point']={key:point[key] for key in ('position','duration')}
                self.persist()
            return True

    def _checkpoint(self, identity, session, step, point):
        entry=self.db.get('resume',{}).get(identity)
        if (not entry or entry.get('finished') or not isinstance(session,str) or entry.get('session')!=session or
                type(step) is not int or not 1<=step<=1000000 or
                (point is not None and not self.valid_point(point))):
            return False
        if step>entry['step']:
            entry.update(step=step,point=None if point is None else
                         {key:point[key] for key in ('position','duration')})
        return True

    def checkpoint(self, identity, session, step, point, source=None):
        with self.lock:
            entry=self.db.get('resume',{}).get(identity,{})
            previous=entry.get('step')
            ok=self._checkpoint(identity,session,step,point)
            if ok and entry['step']!=previous:
                entry.update(at=self.now(),source=source or 'TV')
                self.persist()
            return ok

    def complete(self, identity, session):
        receipts=self.db.setdefault('completed',{})
        if session in receipts:
            return receipts[session]['id']==identity
        play=self.db.get('episode_sessions',{}).get(session)
        if not play or play['id']!=identity or play['until']<=self.now():
            return False
        receipts[session]={'id':identity,'at':int(self.now())}
        entry=self.db.setdefault('resume',{}).setdefault(identity,{})
        if entry.get('session') in (None,session):
            entry.update(point=None,finished=True,at=self.now(),source='TV')
        self.persist()
        return True

    def pending_completions(self):
        with self.lock:
            return [(session,receipt.copy()) for session,receipt in self.db.get('completed',{}).items()
                    if not receipt.get('confirmed')]

    def confirm_completion(self, session):
        with self.lock:
            self.db['completed'][session]['confirmed']=True
            self.db['refresh_needed']=True
            self.persist()

    def refresh_complete(self):
        with self.lock:
            self.db.pop('refresh_needed',None)
            self.db['completed']={session:receipt for session,receipt in self.db.get('completed',{}).items()
                                  if not receipt.get('confirmed') or self.now()-receipt['at']<7*86400}
            self.persist()

    def finish(self, identity, retry=0, *, language=None):
        with self.lock:
            self.downloads.pop(identity,None)
            self.episode_started.pop(identity,None)
            if (retry and identity in self.db['items'] and not self.is_dropped(identity)
                    and self.future_language(identity)==language):
                self.db['retry'][identity]=(self.now()+abs(retry))*(1 if retry>0 else -1)
            else:
                self.db['retry'].pop(identity,None)
            self.persist()
            self.wake.notify_all()

    def status(self, identity):
        item=self.db['items'][identity]
        if self.ready(identity):
            return 'Ready'
        if (not item.get('imdb') or not item.get('aired') or self.db['retry'].get(identity,0)>self.now()
                or (identity.startswith('m-') and not movie_runtime(item.get('runtime')))):
            return 'Source unavailable'
        return 'Queued'

    def public(self):
        with self.lock:
            statuses = {}
            for identity, metadata in self.db['items'].items():
                if self.is_dropped(identity):
                    continue
                status = self.status(identity)
                item = {'status':status,'pinned':identity in self.db['pins']}
                item.update(episode_metadata(metadata.get('episodeTitle')))
                if status=='Ready':
                    video = self.file(identity)
                    item['subtitles'] = [code for code in cache_subtitles.CODES
                                         if cache_subtitles.sidecar(video,code).is_file()
                                         and not cache_subtitles.sidecar(video,code).is_symlink()]
                statuses[identity] = item
            films=[]
            for identity in self.db['films']:
                item=self.db['items'][identity]
                provider,_,target=(item.get('offer') or '').partition(':')
                listed=item.get('aired') and provider in SERVICES.values()
                if self.ready(identity) or listed:
                    films.append(dict(id=identity,name=item['name'],year=item.get('year'),art=item.get('art'),
                                      service=provider if listed else None,
                                      providerId=target if listed else None))
            pins=[dict(id=i,name=self.db['items'][i]['name'],year=self.db['items'][i].get('year'),
                       season=self.db['items'][i].get('season'),episode=self.db['items'][i].get('episode'))
                  for i in self.db['pins']]
            premieres=[{key:self.db['items'][identity].get(key) for key in ('id','name','slug','season','episode','art')}
                       for identity in self.db.get('watchlist_shows',[])]
            successors={}
            for identity,next_item in self.db.get('successors',{}).items():
                target=next_item['id']
                status=statuses.get(target,{}).get('status','Source unavailable')
                successors[identity]=dict(next_item,status=status)
            resume={identity:entry['point'] for identity,entry in self.db.get('resume',{}).items()
                    if 'point' in entry and statuses.get(identity,{}).get('status')=='Ready'}
            return dict(up=self.db['links'].copy(),films=films,watchlistShows=premieres,pins=pins,
                        items=statuses,next=successors,resume=resume,
                        futureLanguageAfter={show:saved['after'] for show,saved
                                             in self.db.get('future_languages',{}).items()},
                        futureLanguages={show:saved['language'] for show,saved
                                         in self.db.get('future_languages',{}).items()})

    def budget(self, temporary_bytes, outputs, work, extra=0):
        cached=sum(p.stat().st_size for p in self.media.glob('*.mp4') if not p.is_symlink())
        return cached+outputs*SOURCE_LIMIT+extra<=CAP and shutil.disk_usage(work).free-temporary_bytes>=FREE

    def download_budget(self, identity, incoming, work):
        with self.lock:
            reservations={key:size for key,size in self.downloads.items() if size}
            if incoming:
                reservations[identity]=incoming
            # A committed video already counts toward cached bytes until its worker finishes.
            outputs, growth = 0, 0
            for key in reservations:
                signature = self.file_signature(key)
                if not signature:
                    outputs += 1
                elif key in self.blends or self.replacement(key,signature,self.future_language(key)):
                    growth += max(0,SOURCE_LIMIT-signature[1])
            if not self.budget(sum(reservations.values()),outputs,work,extra=growth):
                return False
            if incoming:
                self.downloads[identity] = incoming
            return True
