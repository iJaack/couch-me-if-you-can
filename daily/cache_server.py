"""Private LAN control for the existing Caddy and Stremio playback path."""

from concurrent.futures import ThreadPoolExecutor
from contextlib import ExitStack
import copy
import datetime as dt
from zoneinfo import ZoneInfo
import fcntl
from functools import partial
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
import ipaddress
import json
import math
import os
from pathlib import Path
from urllib.parse import parse_qs, urlencode, urlsplit
import re
import shutil
import signal
import subprocess
import sys
import tempfile
import threading
import time

import cache_actions
import cache_dashboard
import paths
import cache_media
import cache_picture
import cache_segments
import cache_policy as policy
import cache_subtitles
import cache_uhd
from corner_feed import CornerFeed
import discover
import trakt_api
import trakt_sync
from stremio_sources import torrentio_endpoint
from youtube_discovery import Discovery, TopicPreferences, TOPICS


ROOT = paths.DATA
RECHECK = 300
EPISODE_SOURCE_RETRY = 5 * 60
DOWNLOAD_FAILURE_RETRY = 60 * 60
# Catalog timeouts are transient and say nothing about whether a source exists.
CATALOG_RETRY = 2 * 60
# A playable copy already exists, so searching again for the preferred
# language can wait instead of polling the catalogs every few minutes.
PREFERRED_UPGRADE_RETRY = 6 * 60 * 60
PREFETCH_DEPTH = 4
AUTO_UHD_BYTES_PER_SECOND = 770_000  # Combined video, copied audio and container budget.
CAPTION_MEMORY_RECHECK = 5
CACHE_GUARD_TEXT = (
    "TV Hub private media cache.\n"
    "Do not delete files in media/ with automated cleaners; TV Hub manages\n"
    "retention and eviction automatically.\n"
)


def caption_memory_available():
    if sys.platform != 'darwin':
        return True
    try:
        level = subprocess.check_output(
            ['/usr/sbin/sysctl', '-n', 'kern.memorystatus_vm_pressure_level'],
            stderr=subprocess.DEVNULL, timeout=1,
        )
    except (OSError, subprocess.SubprocessError):
        return False
    return level.strip() == b'1'  # Darwin reports normal pressure as 1.


class Service:
    viewer = 'jaack'
    secondary = None
    streaming_rows = None
    prefetch_depth = PREFETCH_DEPTH

    def __init__(self, base, config):
        self.base = base
        self.youtube_discovery = Discovery(base)
        self.services = policy.load(base/'settings.local.json',{}).get(
            'streaming_services',list(dict.fromkeys(discover.SERVICES.values())))
        self.lan = config['lan']
        self.clients = config['clients']
        self.token = config['token']
        if (not self.clients or len(self.clients)>20 or
                not all(ipaddress.IPv4Address(x).is_private for x in [self.lan]+self.clients)
                or not re.fullmatch(r'[0-9a-f]{48}',self.token)):
            raise ValueError('Invalid cache listener configuration')
        rooms = policy.load(base/'settings.local.json',{}).get('tv_rooms',{})
        self.rooms = {ip: name for ip, name in rooms.items()
                      if ip in self.clients and isinstance(name, str)
                      and re.fullmatch(r'[A-Za-z0-9][A-Za-z0-9 -]{0,30}', name)
                      and name not in ('Trakt','iPhone')} if isinstance(rooms,dict) else {}
        self.prefix = '/'+self.token
        self.config_path = base/'lan-cache.json'
        self.config_lock = threading.Lock()
        self.tv_picture = config.get('tv_picture', True) is True
        self.auto_4k = self.tv_picture and config.get('tv_auto_4k') is True
        self.upscale = not self.auto_4k and config.get('tv_upscale') is True
        self.target_mbps = config.get('tv_target_mbps', 20)
        if self.target_mbps is not None and (
                type(self.target_mbps) is not int or not 12 <= self.target_mbps <= 40):
            raise ValueError('Invalid TV bitrate target')
        self.picture_worker = threading.Lock()
        self.directory = base/'media-cache'
        self.media = self.directory/'media'
        self.work = self.directory/'work'
        for path in (self.directory,self.media,self.work):
            if path.is_symlink():
                raise ValueError('Unsafe cache directory')
            path.mkdir(mode=0o700,exist_ok=True)
        guard = self.directory/'README.txt'
        if not guard.is_symlink() and not guard.exists():
            try:
                guard.write_text(CACHE_GUARD_TEXT)
            except OSError:
                pass
        raw_langs = config.get('default_languages')
        default_langs = (
            tuple(raw_langs) if isinstance(raw_langs, list) and raw_langs
            else policy.DEFAULT_LANGUAGES
        )
        self.youtube_topics = TopicPreferences(self.directory/'youtube-topics.json')
        self.download_rates = cache_media.DownloadRates(self.work/'download-rate')
        self.failed_sources = cache_media.FailedSources(self.directory/'failed-sources.sqlite3')
        policy.migrate_household(self.directory)
        self.state = policy.State(self.directory/'state.json',self.media,
                                  default_languages=default_langs)
        config = policy.load(base/'stremio-up.json',{})
        self.addon = torrentio_endpoint(config,('italian','english'))
        if not self.addon:
            raise ValueError('Missing configured Torrentio source')
        self.stop = threading.Event()
        self.corner = CornerFeed(self.work,self.stop)
        self.trakt_ok = threading.Event()
        self.dashboard = cache_dashboard.Dashboard(
            self.state, self.trakt_ok.is_set,
            work=self.work, clear_cooldowns=self.failed_sources.clear_cooldowns,
            progress_for=self.download_rates.snapshot, extra=self.mini_meta)
        self.state._stages = self.dashboard.stages
        self.condition = threading.Event()
        self.account_wake = threading.Event()
        self.inspect_wake = threading.Event()
        self.last_home_trigger = 0
        self.home_lock = threading.Lock()
        self.search_lock = threading.Lock()
        self.search_cache = {}
        self.offers_cache = {}
        self.search_pool = ThreadPoolExecutor(max_workers=5)
        self.sync_guard = threading.Lock()
        self.details={}
        self.offers={}
        self._prioritize_cleared={}
        self.activity=trakt_sync.Activity(self)
        # Keep the existing owner's paths, credentials and scheduled refresh unchanged.
        other = copy.copy(self)
        other.viewer = 'alexa'
        other.state = policy.State(self.directory/'alexa-state.json',self.media,
                                   default_languages=default_langs)
        self.state.share_media(other.state)
        other.offers = {}
        other.trakt_ok = threading.Event()
        other.dashboard = cache_dashboard.Dashboard(
            other.state, other.trakt_ok.is_set, work=self.work,
            clear_cooldowns=self.failed_sources.clear_cooldowns,
            progress_for=other.download_rates.snapshot, extra=other.mini_meta)
        other.state._stages = other.dashboard.stages
        other.activity = trakt_sync.Activity(other, alexa=True)
        other.condition = threading.Event()
        other.account_wake = threading.Event()
        other.sync_guard = threading.Lock()
        other.home_lock = threading.Lock()
        other._prioritize_cleared = {}
        other.details = {}
        other.search_cache = {}
        self.secondary = other
        self.active_viewer_actions = other.active_viewer_actions = set()
        self.actions, other.actions = cache_actions.Actions(self), cache_actions.Actions(other)
        self.action_peer, other.action_peer = other.actions, self.actions

    def authorize_media(self, uri):
        # Caddy forwards the original URI before stripping the viewer prefix.
        match = re.fullmatch(re.escape(self.prefix) + r'/media/(?:(jaack|alexa)/)?'
                             r'([em]-[0-9-]+)\.(?:mp4|tv\.mp4|[a-z]{3}\.vtt)', uri)
        if not match or not policy.ID.fullmatch(match[2]):
            return False
        service = self.secondary if match[1]=='alexa' else self
        with service.state.lock:
            return service.state.owns(match[2]) and service.state.ready(match[2])


    def reader(self):
        with (self.base/'job.lock').open('a') as lock:
            fcntl.flock(lock,fcntl.LOCK_EX)
            if self.viewer=='alexa':
                return trakt_api.reader(alexa=True)
            return trakt_api.reader()

    def details_for(self, get, path):
        now = time.time()
        if path not in self.details or self.details[path][0]<=now:
            result = get(path)
            self.details[path] = (now+3600,result)
        return self.details[path][1]

    def film_offer(self,item,now):
        tmdb=item.get('tmdb')
        if not item.get('aired') or type(tmdb) is not int or tmdb<=0:
            return None
        until,existing=self.offers.get(tmdb,(0,None))
        if until>now:
            return existing
        choices=discover.lookup(tmdb,'movie')
        # Prefer exact IDs when the catalog supplies them. The lookup excludes
        # rent and buy offers, and already limits results to Italy.
        offer=sorted(choices or [],key=lambda value:':' not in value)[0] if choices else None
        self.offers[tmdb]=(now+(3600 if offer else 900),offer)
        return offer

    def audit_movies(self, movies, get):
        audits = []
        for item in movies.values():
            identity = item['id']
            if item['kind']!='movie':
                continue
            with self.state.lock:
                signature = self.state.file_signature(identity)
                previous = self.state.movie_checks.get(identity)
            if not signature:
                continue
            runtime = item.get('runtime')
            if not runtime:
                try:
                    detail = self.details_for(get,f"/movies/{item['trakt']}?extended=full")
                    runtime = policy.movie_runtime(detail.get('runtime'))
                except Exception:
                    continue
            if not runtime or previous==(signature,runtime):
                continue
            try:
                valid,duration = cache_media.verify_cached_movie(self.state.file(identity),runtime,self.stop.is_set)
            except (OSError,ValueError,KeyError,subprocess.SubprocessError):
                continue
            audits.append((identity,signature,runtime,valid,duration))
        return audits

    def sync(self):
        if not self.sync_guard.acquire(blocking=False):
            return
        try:
            get = self.reader()
            now = time.time()
            sections = trakt_api.exclusion_sections(get)
            dropped = sections['dropped']
            excluded = sections['progress_watched'].keys() | dropped.keys()
            if self.viewer=='alexa':
                queue,_ = trakt_api.collect(get,now,allow_empty=True)
                feed = {'up':queue}
            else:
                feed = policy.load(self.base/'daily.json',{})
            episodes,links = policy.episode_selection(
                feed.get('up',[]), excluded, now, lambda p:self.details_for(get,p))
            seen = set()
            films = []
            for record in policy.paged(get,'/sync/watchlist/movies?extended=full,images'):
                movie = record['movie']
                item = policy.movie(movie)
                if item['id'] not in seen:
                    item['aired'] = policy.release(movie.get('released'),now)
                    item['art'] = discover.trakt_art(movie,'movie','fanart') or discover.trakt_art(movie,'movie','poster')
                    seen.add(item['id'])
                    films.append(item)
            saved_shows = {}
            for record in policy.paged(get,'/sync/watchlist/shows?extended=full,images'):
                show = record['show']
                if show['ids']['trakt'] in excluded:
                    continue
                first_aired = show.get('first_aired')
                if first_aired and not policy.release(first_aired,now):
                    continue
                item = policy.episode(show,1,1)
                item['art'] = discover.picture(show) or discover.trakt_art(show,'show','poster')
                saved_shows[item['id']] = item
            with self.state.lock:
                before = self.state.db['items'].copy()
                active = self.state.playing()
                slow = self.state.slow_episodes()
                retained = self.state.downloads.keys() & (
                    set(self.state.db['hot']) | set(self.state.db.get('prefetch', []))
                )
                continuing = {before[i]['trakt'] for i in retained if i in before}
                previous_prefetch = set(self.state.db.get('prefetch', []))
                prefetch_shows = {before[i]['trakt'] for i in previous_prefetch if i in before}
                recent = {session['id'] for session in self.state.db.get('episode_sessions', {}).values()
                          if session['until'] > self.state.now()} - active
                cached_up = {item['id'] for item in episodes
                             if (item['id'] in recent or item['trakt'] in prefetch_shows)
                             and self.state.ready(item['id'])}
            viewing = [v for i,v in before.items() if i in active and v['kind']=='series']
            for record in get('/sync/playback/episodes?limit=20'):
                episode = record.get('episode')
                if (episode and now-30*60<=trakt_api.stamp(record.get('paused_at'))<=now
                        and 0 < float(record['progress']) < 100 and episode['season']>0):
                    viewing.append(policy.episode(record['show'],episode['season'],episode['number']))
            immediate, following = {}, {}
            prefetch_seeds = {}
            successors = {}
            for current in viewing:
                if current['trakt'] in excluded or current['id'] in successors:
                    continue
                seasons = self.details_for(get,f"/shows/{current['trakt']}/seasons?extended=episodes,full")
                item = policy.next_episode(current,seasons,now)
                if item:
                    immediate[item['id']] = item
                    successors[current['id']] = {k: item[k] for k in ('id', 'name', 'season', 'episode')}
                    successors[current['id']].update(policy.episode_metadata(item.get('episodeTitle')))
                    prefetch_seeds[item['id']] = (item, seasons)
            for item in episodes:
                identity, show = item['id'], item['trakt']
                if (identity in immediate or not item['aired'] or not item.get('imdb')
                        or (identity not in slow and show not in continuing
                            and identity not in cached_up)):
                    continue
                try:
                    seasons = self.details_for(get,f"/shows/{show}/seasons?extended=episodes,full")
                except trakt_api.Unavailable:
                    continue
                # Keep the lookahead anchored to the next episode after playback stops.
                if identity in cached_up:
                    next_item = policy.next_episode(item, seasons, now)
                    # The next episode was hot during playback and may never have been in prefetch.
                    if next_item and (identity in recent or next_item['id'] in previous_prefetch):
                        next_id = next_item['id']
                        following[next_id] = next_item
                        prefetch_seeds[next_id] = (next_item, seasons)
                        continue
                    if show not in continuing:
                        continue
                prefetch_seeds[identity] = (item, seasons)
            # Keep actively watched next episodes in hot (ahead of Up Next);
            # speculative multi-episode expansions go in prefetch (behind Up Next).
            for _ in range(PREFETCH_DEPTH):
                for head, (item, seasons) in list(prefetch_seeds.items()):
                    successor = policy.next_episode(item,seasons,now)
                    if not successor:
                        del prefetch_seeds[head]
                        continue
                    identity = successor['id']
                    if (head in immediate or head in following or head in previous_prefetch
                            or head in slow or identity in retained):
                        following[identity] = successor
                    prefetch_seeds[head] = (successor, seasons)
            hot = list(immediate.values())
            prefetch_items = [item for identity, item in following.items() if identity not in immediate]
            # Complete history reads are mandatory before any deletion.
            movie_plays = {policy.movie(r['movie'])['id']:r.get('last_watched_at') or ''
                           for r in policy.paged(get,'/sync/watched/movies')}
            watched = set(movie_plays)
            all_items = {**before,**{x['id']:x for x in episodes+hot+prefetch_items},**saved_shows}
            by_show = {}
            for item in all_items.values():
                if item['kind']=='series':
                    by_show.setdefault(item['trakt'],[]).append(item)
            for show_id,items in by_show.items():
                progress = get(f'/shows/{show_id}/progress/watched?specials=false&count_specials=false')
                watched.update(item['id'] for item in items if trakt_api.completed(
                    progress,dict(season=item['season'],number=item['episode'])))
            premieres = []
            for identity,item in saved_shows.items():
                if identity in watched:
                    continue
                try:
                    detail = self.details_for(get,f"/shows/{item['trakt']}/seasons/1/episodes/1?extended=full")
                except trakt_api.Unavailable as error:
                    if str(error)=='HTTP 404':
                        continue
                    raise
                if policy.release(detail.get('first_aired'),now):
                    premieres.append(dict(item,aired=True,**policy.episode_metadata(detail.get('title'))))
            premiere_ids = {item['trakt'] for item in premieres}
            episodes = [item for item in episodes if item['trakt'] not in premiere_ids]
            films = [f for f in films if f['id'] not in watched]
            with ThreadPoolExecutor(max_workers=4) as pool:
                offers=pool.map(lambda item:self.film_offer(item,now),films)
                for item,offer in zip(films,offers):
                    item['offer']=offer
            hot = [x for x in hot if x['id'] not in watched]
            prefetch_items = [x for x in prefetch_items if x['id'] not in watched]
            audits = self.audit_movies({**before,**{f['id']:f for f in films}},get)
            with self.state.wake:
                self.state.update(episodes,links,films,hot,watched,audits,successors,
                                  watchlist_shows=premieres,complete_feed=isinstance(feed.get('up'),list),
                                  dropped_shows=dropped,prefetch=prefetch_items,
                                  movie_plays=movie_plays)
                self.state.backfill_pending_blends()
                self.state.check_disk_recovery(self.work)
                self.trakt_ok.set()
                self.state.wake.notify_all()
            print('Cache sync',len(episodes),'episodes',len(films),'movies',flush=True)
        except Exception as error:
            # Provider failures must never turn into evidence that a file is watched.
            self.trakt_ok.clear()
            print('Cache sync deferred',type(error).__name__,flush=True)
        finally:
            self.sync_guard.release()

    def mini_meta(self):
        return dict(
            traktReady=self.trakt_ok.is_set(),
            captionsEnabled=bool(cache_subtitles.auto_model()),
            picture=dict(
                enabled=self.tv_picture,
                targetMbps=self.target_mbps,
                upscale=self.upscale,
                auto4k=self.auto_4k,
            ),
        )

    def set_picture(self, payload):
        if not isinstance(payload, dict):
            return None
        with self.config_lock:
            config = policy.load(self.config_path, {})
            enabled = payload.get('enabled', config.get('tv_picture', True) is True)
            if type(enabled) is not bool:
                return None
            auto4k = payload.get('auto4k', config.get('tv_auto_4k') is True)
            if type(auto4k) is not bool:
                return None
            upscale = payload.get('upscale', config.get('tv_upscale') is True)
            if type(upscale) is not bool:
                return None
            target = payload.get('targetMbps', config.get('tv_target_mbps', 20))
            if target is not None and (type(target) is not int or not 12 <= target <= 40):
                return None
            config['tv_picture'] = enabled
            config['tv_auto_4k'] = auto4k
            config['tv_upscale'] = upscale
            config['tv_target_mbps'] = target
            policy.save(self.config_path, config)
            self.tv_picture = enabled
            self.auto_4k = enabled and auto4k
            self.upscale = not self.auto_4k and upscale
            self.target_mbps = target
            return dict(enabled=self.tv_picture, targetMbps=self.target_mbps,
                        upscale=self.upscale, auto4k=self.auto_4k)

    def mini_action(self, payload):
        if not isinstance(payload, dict):
            return {'ok': False}
        action = payload.get('action')
        if action == 'retry':
            identity = payload.get('id')
            if isinstance(identity, str) and policy.ID.fullmatch(identity):
                return self.dashboard.retry(identity)
            return {'ok': False}
        if action == 'remove':
            identity = payload.get('id')
            if isinstance(identity, str) and policy.ID.fullmatch(identity):
                return self.dashboard.remove(identity)
            return {'ok': False}
        if action == 'refresh':
            self.home()
            return {'ok': True}
        if action == 'picture':
            updated = self.set_picture(payload.get('settings'))
            return {'ok': True, 'picture': updated} if updated is not None else {'ok': False}
        return {'ok': False}

    def event(self,data):
        if not isinstance(data,dict):
            return False
        identity,session,action = (data.get(k) for k in ('id','session','action'))
        if not isinstance(identity,str) or not policy.ID.fullmatch(identity):
            return False
        with self.state.lock:
            if action not in ('complete','stop','heartbeat') and not self.state.owns(identity):
                return False
        if action=='future-language':
            return self.state.set_future_language(identity,data.get('language'))
        if action=='track-preference':
            return self.state.set_track_preference(identity, audio=data.get('audio'),
                                                   subtitles=data.get('subtitles'))
        if action=='prioritize':
            ok = self.state.prioritize(identity)
            if ok:
                now = self.state.now()
                if now - self._prioritize_cleared.get(identity, 0) >= 60:
                    self._prioritize_cleared[identity] = now
                    self.failed_sources.clear_cooldowns(identity)
                with self.state.lock:
                    self.dashboard.record(identity, 'Prioritized by viewer')
                    try:
                        self.state.persist()
                    except OSError as error:
                        print('Cache prioritize history deferred', type(error).__name__, flush=True)
                self.condition.set()
            return ok
        if (not isinstance(session,str) or not re.fullmatch(r'[a-z0-9-]{12,64}',session) or
                action not in ('start','stop','heartbeat','pin','complete','checkpoint','resume-seed',
                               'select-uhd','uhd-played','uhd-failed')):
            return False
        if action in ('uhd-played','uhd-failed'):
            return self.state.report_native(identity, session, action == 'uhd-played')
        if action == 'select-uhd':
            return self.tv_picture and self.state.select_native(identity, session) is not None
        if action=='checkpoint':
            return 'point' in data and self.state.checkpoint(identity,session,data.get('step'),data['point'],
                                                               data.get('source'))
        if action=='resume-seed':
            return self.state.seed_resume(identity,data.get('point'))
        ok=self.state.claim(identity, session, action, resume=data.get('sharedResume') is True,
                            recover=data.get('recover'), uhd_failed=data.get('uhdFailed') is True)
        if ok and action in ('start','stop','pin'):
            self.condition.set()
        if ok and action == 'stop':
            self.inspect_wake.set()
        if ok and action=='complete':
            self.account_wake.set()
        return ok

    def home(self):
        with self.home_lock:
            now=time.monotonic()
            if now-self.last_home_trigger>=10:
                self.last_home_trigger=now
                self.account_wake.set()

    def account(self):
        from refresh import event_refresh
        check_home=False
        retry_at=0
        while not self.stop.is_set():
            pending=self.state.pending_completions()
            needed=self.state.db.get('refresh_needed')
            if check_home or pending or needed:
                if time.monotonic()>=retry_at:
                    try:
                        if pending:
                            get=self.activity.verified_reader() if hasattr(self, 'activity') else self.reader()
                            for session,receipt in pending:
                                _,show,season,episode=receipt['id'].split('-')
                                trakt_api.record_episode(get,int(show),int(season),int(episode),receipt['at'])
                                self.state.confirm_completion(session)
                                if hasattr(self, 'activity'): self.activity.request()
                                needed=True
                        if check_home or needed:
                            updated=(event_refresh(force=bool(needed)) if self.viewer=='jaack' else True)
                            self.state.refresh_complete()
                            if needed or updated:self.condition.set()
                        check_home=False
                    except Exception as error:
                        print('Trakt event deferred',type(error).__name__,flush=True)
                        retry_at=time.monotonic()+RECHECK
            timeout=max(0,retry_at-time.monotonic()) if check_home or pending or needed else None
            signalled=self.account_wake.wait(timeout)
            if signalled:
                self.account_wake.clear()
                check_home=True

    def search(self, query, availability=False):
        with self.search_lock:
            asked=time.monotonic()
            self.search_cache={k:v for k,v in self.search_cache.items() if asked<v[0]}
            key=query.casefold()
            if key not in self.search_cache:
                if self.viewer=='alexa':
                    # Public search needs an app ID only, never the owner's bearer token.
                    client = policy.load(self.base/'trakt-session.json',{})['client']
                    get = lambda path: trakt_api.request(path,client)
                else:
                    get=self.reader()
                rows=get('/search/movie,show?'+urlencode(dict(query=query,limit=15,extended='full,images')))
                candidates=discover.search_titles(rows)
                if len(self.search_cache)>=32:self.search_cache.pop(next(iter(self.search_cache)))
                self.search_cache[key]=(asked+300,candidates)
            candidates=self.search_cache[key][1]
        if availability:
            candidates=list(self.search_pool.map(self.title_availability,candidates))
        with self.state.lock:
            db=self.state.db
            ready={}
            for identity in dict.fromkeys(db['up']+list(db['items'])):
                item=db['items'][identity]
                lookup=('movie' if item['kind']=='movie' else 'show',item['trakt'])
                if lookup not in ready and self.state.owns(identity) and self.state.ready(identity):
                    ready[lookup]={k:item[k] for k in ('id','season','episode') if k in item}
        return [dict(row,cached=ready.get((row['type'],row['trakt']))) for row in candidates]

    def title_availability(self, row):
        key=(row['type'],row['tmdb'])
        if not row['tmdb']:return dict(row,offers=None)
        until,offers=self.offers_cache.get(key,(0,None))
        now=time.monotonic()
        if until<=now:
            offers=discover.lookup(row['tmdb'],'tv' if row['type']=='show' else 'movie')
            with self.search_lock:
                if len(self.offers_cache)>=256:self.offers_cache.pop(next(iter(self.offers_cache)))
                self.offers_cache[key]=(now+(900 if offers is not None else 60),offers)
        return dict(row,offers=offers)

    def streaming(self):
        today = dt.datetime.now(ZoneInfo('Europe/Rome')).date()
        suggestions, popular, additions = [], [], []
        if self.streaming_rows and self.streaming_rows[0] == today:
            _,suggestions,popular,additions = self.streaming_rows
        try:
            charts = policy.load(self.base/'netflix-italy.json',[])
        except (ValueError, OSError):
            charts = []
        return discover.streaming(self.services, charts if isinstance(charts,list) else [],
                                  suggestions, popular, additions, today)

    def update_streaming(self):
        """Availability checks stay off the request and playback paths."""
        while not self.stop.is_set():
            try:
                today = dt.datetime.now(ZoneInfo('Europe/Rome')).date()
                popular = []
                for kind in ('movie','show'):
                    try:
                        client = policy.load(self.base/'trakt-session.json',{})['client']
                        rows = trakt_api.request('/'+kind+'s/popular?limit=15&extended=full,images',client)
                        popular.extend(discover.search_titles([{'type':kind,kind:r} for r in rows]))
                    except (OSError,ValueError,KeyError,TypeError,AttributeError,trakt_api.Unavailable):
                        continue
                try:
                    additions = policy.load(self.base/'provider-additions-it.json',[])[:30]
                except (OSError,ValueError,TypeError):
                    additions = []
                def checked(rows):
                    result = []
                    for row in rows:
                        if self.stop.is_set():
                            break
                        if (isinstance(row,dict) and type(row.get('tmdb')) is int and row['tmdb']>0
                                and type(row.get('trakt')) is int and row['trakt']>0
                                and row.get('type') in ('movie','show')):
                            result.append(self.title_availability(row))
                    return result
                popular = checked(popular)
                additions = checked(additions)
                for worker in (self,self.secondary):
                    if worker:
                        picks = worker.activity.snapshot()['recommendations']
                        worker.streaming_rows = today, checked(picks), popular, additions
            except (OSError,ValueError,KeyError,TypeError,trakt_api.Unavailable) as error:
                print('Streaming listings unavailable', type(error).__name__, flush=True)
            self.stop.wait(1800 if self.streaming_rows else 300)

    def plan(self):
        while not self.stop.is_set():
            self.condition.clear()
            self.sync()
            self.condition.wait(RECHECK)

    def upgrade_picture(self, item, raw, trial, duration, signature):
        identity = item['id']

        def stopped():
            with self.state.lock:
                return (self.stop.is_set() or not self.trakt_ok.is_set()
                        or self.state.file_signature(identity) != signature
                        or identity not in self.state.ordered() or identity in self.state.live()
                        or not self.state.download_budget(identity, 0, self.work))

        # The primary is already published. A picture failure must never
        # penalize its source, revoke Ready or block track upgrades.
        try:
            video, audio, _, _ = cache_media.probe(raw)
            if not video or (not self.upscale and video['codec_name'] != 'hevc'):
                return
            if (video.get('width') and video.get('height')
                    and cache_picture.nominal_height(video) == 2160):
                source = self.state.file(identity)

                def native_stopped():
                    return (self.stop.is_set() or self.state.file_signature(identity) != signature
                            or self.state.has_foreground_queue(exclude=identity))

                if not native_stopped() and self.state.download_budget(identity, raw.stat().st_size, self.work):
                    result = cache_uhd.prepare_native_uhd(source, cache_media.probe(source),
                                                          raw, trial, native_stopped, self.target_mbps)
                    if result and not native_stopped():
                        staged, quality, _ = result
                        self.publish_native_picture(identity, signature, staged, quality)
                return
            tracks = cache_media.audio_plan(
                audio, native_language=None if item.get('preferred_language') else item.get('original_language'))
            if item.get('preferred_language'):
                tracks = [t for t in tracks if t[1] == item['preferred_language']]
            if not tracks:
                return
            size = raw.stat().st_size
            if self.upscale and video.get('height', 0) < 1080:
                size = max(size, int(duration * 1_000_000))
            limit = min(cache_media.TV_SOURCE_LIMIT, size + int(duration * 64_000 * len(tracks))
                        + max(1_000_000, size // 50))
            # Serialize x265 work. A queued primary always takes priority.
            while not self.picture_worker.acquire(timeout=1):
                if stopped() or self.state.task():
                    return
            try:
                if not self.state.download_budget(identity, limit, self.work, picture=True) or stopped():
                    return
                staged = trial/'picture.mp4'
                kind = cache_picture.make_tv_copy(raw, staged, tracks, duration, limit, stopped,
                                                  upscale=self.upscale, target_mbps=self.target_mbps)
                if kind and not stopped() and self.state.commit_picture(identity, staged, kind, signature):
                    print('Cache TV copy ready', identity, kind, flush=True)
            finally:
                self.picture_worker.release()
        except Exception as error:
            print('Cache TV copy deferred', identity, type(error).__name__, flush=True)

    def download(self, ports, prefer_movies=False, prioritize_next=True):
        turn = 0
        workers = [self, self.secondary] if self.secondary else [self]
        while not self.stop.is_set():
            blend = None
            repair = None
            viewer_task = None
            with self.state.wake:
                if self.stop.is_set():
                    return
                if self.work.is_dir():
                    self.state.check_disk_recovery(self.work)
                item = None
                for _ in workers:
                    worker = workers[turn]
                    turn = (turn+1) % len(workers)
                    if worker.trakt_ok.is_set():
                        item = worker.state.take(prefer_movies)
                        if item:
                            break
                if not item:
                    try:
                        for candidate in workers:
                            if hasattr(candidate, 'actions') and (task := candidate.actions.take()):
                                viewer_task = (candidate, task)
                                break
                    except OSError as error:
                        print('Cache viewer scheduling deferred', type(error).__name__, flush=True)
                if not item and not viewer_task and self.trakt_ok.is_set():
                    blend = self.take_blend()
                    if not blend:
                        try:
                            for worker in workers:
                                if worker.trakt_ok.is_set():
                                    repair = worker.state.take_quality_repair(native_uhd=worker.tv_picture)
                                    if repair:
                                        break
                        except OSError as error:
                            print('Cache native HD scheduling deferred', type(error).__name__, flush=True)
                if not item and not blend and not repair and not viewer_task:
                    self.state.wake.wait(30)
                    continue
            if viewer_task:
                viewer, task = viewer_task
                try:
                    viewer.actions.perform(task, ports)
                except OSError as error:
                    print('Cache viewer status write deferred', type(error).__name__, flush=True)
                continue
            if blend:
                with self.download_rates.reporting(blend[0]['id']):
                    self.upgrade_tracks(*blend, ports)
                continue
            if repair:
                with worker.download_rates.reporting(repair[0]['id']):
                    worker.upgrade_quality(*repair, ports)
                continue
            with worker.download_rates.reporting(item['id']):
                worker.download_item(item, ports, prioritize_next)

    def download_item(self, item, ports, prioritize_next):
        identity=item['id']
        language, signature = item.get('preferred_language'),item.get('cache_signature')
        committed_signature = None

        def interrupted():
            return (self.stop.is_set() or not self.trakt_ok.is_set() or
                    self.state.should_stop(identity,prioritize_next,language=language,signature=signature))

        def commit(path,captions,duration,*,reuse=False,fallback=False,code=None):
            nonlocal committed_signature
            with self.state.lock:
                if self.state.commit(identity,path,prioritize_next,captions,duration,
                                     language=code if fallback else language,signature=signature,
                                     fallback_for=language if fallback else None,
                                     defer_captions=item['kind'] == 'series' and not reuse):
                    committed_signature = self.state.file_signature(identity)
                    if reuse:
                        self.state.follow_uhd_remux(identity, signature)
                    elif self.auto_4k and committed_signature:
                        # Save before trying the native TV copy. The download reservation
                        # keeps the background encoder off this title until we finish.
                        limit = min(cache_media.TV_SOURCE_LIMIT, int(duration * AUTO_UHD_BYTES_PER_SECOND))
                        self.state.db.setdefault('auto_uhd', {})[identity] = dict(
                            source=list(committed_signature), max_bytes=limit)
                        self.state.persist()
                    self.inspect_wake.set()
                    return True
                return False

        def budget(size):
            return self.state.download_budget(identity,size,self.work)

        def race_budget(size):
            return self.state.download_budget(identity,size,self.work,allow_eviction=False)

        retry = 0
        primary = None
        fallback_code = False
        waiting_for_space = False
        outcome = 'Attempt interrupted'
        self.dashboard.start(identity)
        try:
            print('Cache download',identity,'port',ports[0],flush=True)
            reused = signature and cache_media.reuse_language(
                self.state.file(identity),language,self.work,partial(commit, reuse=True),interrupted,budget)
            if not reused:
                def attempt(target, save):
                    def target_picture(raw, trial, duration):
                        self.upgrade_picture(target, raw, trial, duration, committed_signature)
                    return cache_media.acquire(
                        target,self.addon,self.work,save,interrupted,budget,ports,self.download_rates,
                        stage=lambda status: self.dashboard.stage(identity, status),
                        failures=self.failed_sources,
                        tv_upgrade=target_picture if self.tv_picture else None,
                        target_mbps=self.target_mbps if self.tv_picture else None,
                        race_budget=race_budget if target['kind'] == 'series' and not signature else None)
                try:
                    primary = attempt(item, commit)
                except cache_media.Unavailable as error:
                    if not language or signature or item.get('original_audio'):
                        raise
                    try:
                        primary, fallback_code = self.language_fallback(
                            item, language, attempt, commit, interrupted)
                    except cache_media.Unavailable:
                        if isinstance(error, cache_media.UnwantedDub):
                            raise error
                        raise
        except cache_media.Interrupted:
            # A declined commit can leave exactly the same replacement eligible.
            # Genuine preemption, lease or preference changes follow normal scheduling.
            if signature and not committed_signature and not interrupted():
                retry = -cache_media.INCOMPLETE_TRANSFER_COOLDOWN
                outcome = 'Language replacement deferred'
                print('Cache language replacement deferred', identity, flush=True)
        except cache_media.WaitingForSpace:
            retry = -900
            waiting_for_space = self.state.note_space_wait(identity, self.work)
            outcome = 'Waiting for cache space'
        except cache_media.EngineBusy:
            retry = -60
            outcome = 'Download worker busy'
        except cache_media.CatalogUnavailable as error:
            retry = -CATALOG_RETRY
            outcome = 'Source catalogs did not respond'
            print('Cache catalogs unreachable',identity,error,flush=True)
        except Exception as error:
            source_unavailable = isinstance(error, cache_media.Unavailable)
            retry = (EPISODE_SOURCE_RETRY if source_unavailable and item['kind'] == 'series'
                     else DOWNLOAD_FAILURE_RETRY)
            if source_unavailable and signature:
                # The current copy stays playable while the preferred one is missing.
                retry = -PREFERRED_UPGRADE_RETRY
            reason = str(error) if source_unavailable else type(error).__name__
            if isinstance(error, cache_media.UnwantedDub):
                outcome = 'Skipped unwanted dub'
            elif reason.startswith('No eligible matching source'):
                outcome = 'No matching source yet'
            elif reason.startswith('No complete playable file'):
                outcome = 'Retrying slow source'
            else:
                outcome = 'No complete playable source was available'
            print('Cache source deferred',identity,reason,flush=True)
        else:
            outcome = 'Ready to play'
            print('Cache ready',identity,flush=True)
            if fallback_code is not False:
                # Keep looking for the preferred language later, without
                # replacing the playable fallback until that copy is verified.
                retry = -PREFERRED_UPGRADE_RETRY
                names = {'ita': 'Italian', 'eng': 'English'}
                outcome = (f"Ready with {names.get(fallback_code, 'original')} audio; "
                           f"{names.get(language, language)} not found yet")
            elif primary and committed_signature:
                with self.state.wake:
                    if not self.state.is_dropped(identity):
                        self.state.enqueue_blend(identity, primary, committed_signature)
        finally:
            self.dashboard.finish(identity,retry,language=language,message=outcome,
                                  waiting_for_space=waiting_for_space)

    @staticmethod
    def language_fallback(item, language, attempt, commit, interrupted):
        """Try the other preferred languages in order, then the original audio.

        Only used when no copy exists yet, so an episode is never left
        unplayable just because the saved audio language has no source.
        """
        order = [code for code in cache_subtitles.PREFERRED_CODES if code != language] + [None]
        for code in order:
            if interrupted():
                raise cache_media.Interrupted()
            target = {key: value for key, value in item.items()
                      if key not in ('preferred_language', 'cache_signature')}
            if code:
                target['preferred_language'] = code
            try:
                primary = attempt(target, partial(commit, fallback=True, code=code))
            except (cache_media.Unavailable, cache_media.CatalogUnavailable):
                continue
            print('Cache language fallback', item['id'], language, '->', code or 'original', flush=True)
            return primary, code
        raise cache_media.Unavailable(f'No source in {language} or any fallback language')

    def take_blend(self):
        if self.state.blends or self.state.has_foreground_queue():
            return None
        queued = set(self.state.ordered())
        live = self.state.live()
        changed = False
        for identity, entry in tuple(self.state.pending_blends.items()):
            if isinstance(entry, dict):
                signature = tuple(entry.get('signature', ()))
                pair = entry.get('primary') or []
                primary = ((), pair[0], pair[1], 0) if len(pair) == 2 else ()
                base_item = self.state.db['items'].get(identity)
                if base_item is None:
                    del self.state.pending_blends[identity]
                    changed = True
                    continue
                item = base_item.copy()
                if code := self.state.future_language(identity):
                    item['preferred_language'] = code
            else:
                item, primary, signature = entry
            if (identity not in queued or self.state.file_signature(identity) != signature
                    or self.state.future_language(identity) != item.get('preferred_language')):
                del self.state.pending_blends[identity]
                changed = True
            elif identity not in live and identity not in self.state.downloads:
                del self.state.pending_blends[identity]
                self.state.downloads[identity] = 0
                self.state.blends.add(identity)
                try:
                    self.state.persist()
                except OSError as error:
                    print('Cache blend save deferred', type(error).__name__, flush=True)
                return item, primary, signature
        if changed:
            try:
                self.state.persist()
            except OSError as error:
                print('Cache blend cleanup deferred', type(error).__name__, flush=True)

    def upgrade_quality(self, item, signature, ports):
        identity = item['id']
        source = self.state.file(identity)
        native = item.get('native_uhd') is True
        inbox_signature = item.get('inbox_signature')
        label = 'Cache native UHD' if native else 'Cache native HD'
        preempted = False
        refund = False
        retry_after = None

        def interrupted():
            nonlocal preempted
            with self.state.lock:
                preempted = (preempted or (not native and identity in self.state.live())
                             or self.state.has_foreground_queue(exclude=identity)
                             or (native and self.state.peer and self.state.peer.has_foreground_queue()))
                return (self.stop.is_set() or not self.trakt_ok.is_set()
                        or preempted or not self.state.repair_eligible(identity, native)
                        or self.state.file_signature(identity) != signature
                        or not self.state.download_budget(identity, 0, self.work))

        def commit(staged, verified, _duration):
            with self.state.lock:
                if interrupted():
                    return False
                if native:
                    return self.publish_native_picture(identity, signature, staged, verified)
                return self.state.commit_quality_repair(identity, signature, staged, *verified)

        try:
            if interrupted():
                return
            original = cache_media.probe(source)
            if native:
                def prepare(raw, trial):
                    return cache_uhd.prepare_native_uhd(source, original, raw, trial, interrupted, self.target_mbps)

                sources = []
                if inbox_signature:
                    inbox = self.directory/'native-uhd'
                    path = inbox/f'{identity}.mp4'
                    if inbox.is_symlink() or self.state.signature(path) != inbox_signature:
                        return
                    sources.append(path)
                elif self.state.picture(identity) in ('hdr', 'uhd'):
                    sources.append(self.state.picture_file(identity))
                for local in sources:
                    local_signature = self.state.signature(local)
                    if not local_signature:
                        continue
                    if not self.state.download_budget(identity, local_signature[1], self.work):
                        if inbox_signature:
                            raise cache_media.WaitingForSpace()
                    else:
                        with tempfile.TemporaryDirectory(prefix='native-uhd-', dir=self.work) as directory:
                            result = prepare(local, Path(directory))
                            if result and self.state.signature(local) == local_signature and commit(*result):
                                print(label, 'ready', identity, flush=True)
                                return
                if inbox_signature:
                    return
                # The existing cached audio is reused, so the UHD source can be in any language.
                item.pop('preferred_language', None)
            else:
                def prepare(raw, trial):
                    return cache_uhd.prepare_native_repair(source, original, raw, trial, interrupted)
            cache_media.acquire(
                item, self.addon, self.work, commit, interrupted,
                lambda size: self.state.download_budget(identity, size, self.work),
                ports, self.download_rates, minimum_height=2160 if native else 720,
                prepare_source=prepare, failures=self.failed_sources if native else None,
                target_mbps=self.target_mbps if native else None)
            print(label, 'ready', identity, flush=True)
        except cache_media.Interrupted:
            preempted = preempted or native
        except cache_media.IncompleteTransfer:
            retry_after = cache_media.INCOMPLETE_TRANSFER_COOLDOWN
            print(label, 'deferred', identity, 'Incomplete download', flush=True)
        except cache_media.Unavailable as error:
            print(label, 'deferred', identity, str(error), flush=True)
        except cache_media.WaitingForSpace:
            refund = True
            retry_after = 15 * 60
            self.state.note_space_wait(identity, self.work)
            print(label, 'deferred', identity, 'WaitingForSpace', flush=True)
        except subprocess.TimeoutExpired:
            refund = bool(inbox_signature)
            retry_after = 15 * 60
            print(label, 'deferred', identity, 'local media check timed out', flush=True)
        except (cache_media.EngineBusy, cache_media.CatalogUnavailable) as error:
            refund = True
            retry_after = CATALOG_RETRY
            print(label, 'deferred', identity, type(error).__name__, flush=True)
        except (OSError, KeyError, TypeError, ValueError, OverflowError,
                subprocess.SubprocessError) as error:
            print(label, 'deferred', identity, type(error).__name__, flush=True)
        finally:
            try:
                self.state.finish_quality_repair(identity, signature, preempted=preempted,
                                                 refund=refund, retry_after=retry_after, inbox=bool(inbox_signature))
            except OSError as error:
                print(label, 'retry save deferred', identity, type(error).__name__, flush=True)

    def publish_native_picture(self, identity, signature, staged, quality):
        size = staged.stat().st_size
        with self.state.lock:
            if not self.state.download_budget(identity, size, self.work, picture=True, native=True):
                raise cache_media.WaitingForSpace()
            try:
                return self.state.commit_picture(identity, staged, 'hdr' if quality['hdr'] else 'uhd',
                                                 signature, native_quality=quality)
            finally:
                self.state.picture_reservations.pop(identity, None)

    def upgrade_tracks(self, item, primary, signature, ports):
        identity = item['id']
        language = item.get('preferred_language')
        preempted = False
        upgraded = False
        completed_all = False
        transient = False

        def interrupted():
            nonlocal preempted
            with self.state.lock:
                if (self.stop.is_set() or not self.trakt_ok.is_set()
                        or identity not in self.state.ordered()
                        or self.state.file_signature(identity) != signature
                        or self.state.future_language(identity) != language):
                    return True
                preempted = self.state.has_foreground_queue(exclude=identity)
                return preempted

        def commit(staged, code, caption, duration):
            with self.state.wake:
                while identity in self.state.live() and not interrupted():
                    self.state.wake.wait(5)
                return not interrupted() and self.state.commit_blend(
                    identity, staged, code, caption, duration,
                    language=language, signature=signature)

        def budget(size):
            return self.state.download_budget(identity, size, self.work)

        def mark_complete():
            nonlocal completed_all
            completed_all = True
            with self.state.lock:
                self.state.mark_blend_checked(identity, signature)
                try:
                    self.state.persist()
                except OSError as error:
                    print('Cache blend check save deferred', type(error).__name__, flush=True)

        try:
            upgraded = bool(cache_media.upgrade(
                item, self.addon, self.work, self.state.file(identity), primary,
                commit, interrupted, budget, ports, self.download_rates,
                self.failed_sources,
                default_languages=self.state.default_languages,
                on_complete=mark_complete))
            if upgraded:
                print('Cache audio upgrade ready', identity, flush=True)
        except (cache_media.Interrupted, cache_media.WaitingForSpace, cache_media.EngineBusy):
            transient = True
        except Exception as error:
            print('Cache audio upgrade deferred', identity, type(error).__name__, flush=True)
        finally:
            with self.state.wake:
                self.state.blends.discard(identity)
                self.state.downloads.pop(identity, None)
                if not self.state.is_dropped(identity):
                    try:
                        if preempted or upgraded:
                            current_sig = self.state.file_signature(identity)
                            if current_sig is not None:
                                self.state.enqueue_blend(identity, primary, current_sig)
                                self.state.persist()
                        elif not completed_all:
                            self.state.mark_blend_checked(
                                identity, signature,
                                retry_after=900 if transient else policy.BLEND_RETRY)
                            self.state.persist()
                    except OSError as error:
                        print('Cache blend retry save deferred', type(error).__name__, flush=True)
                self.state.wake.notify_all()

    def handler(self):
        root=self
        class Handler(BaseHTTPRequestHandler):
            def log_message(self,*args):
                return

            def reply(self,status,data=None,content_type='application/json'):
                body=data if isinstance(data,bytes) else b''
                if data is not None and not isinstance(data,bytes):
                    body=json.dumps(data).encode()
                self.send_response(status)
                self.send_header('Content-Type',content_type)
                self.send_header('Content-Length',str(len(body)))
                self.send_header('Cache-Control','no-store')
                self.send_header('Access-Control-Allow-Origin','*')
                self.send_header('Access-Control-Allow-Methods','GET,POST,OPTIONS')
                self.send_header('Access-Control-Allow-Headers','Content-Type')
                self.end_headers()
                if body:
                    try:
                        self.wfile.write(body)
                    except (BrokenPipeError,ConnectionResetError):
                        pass

            def do_OPTIONS(self):
                self.reply(204 if self.path.startswith(root.prefix+'/api/') else 404)

            def scoped(self):
                prefix = root.prefix+'/api/'
                for viewer in ('jaack','alexa'):
                    route = prefix+'profiles/'+viewer+'/'
                    if self.path.startswith(route):
                        self.path = prefix+self.path[len(route):]
                        return root.secondary if viewer=='alexa' else root
                return root  # Unversioned routes belong to legacy Jaack clients.

            def do_GET(self):
                service = self.scoped()
                if self.path==root.prefix+'/api/authorize':
                    return self.reply(204 if root.authorize_media(self.headers.get('X-Forwarded-Uri','')) else 403)
                if self.path==service.prefix+'/api/state':
                    data=service.state.public(
                        tv_picture=service.tv_picture, upscale=service.upscale,
                        work=service.work, trakt_ok=service.trakt_ok.is_set(),
                        stages=service.dashboard.stages)
                    if hasattr(service, 'activity'):
                        data.setdefault('resume', {}).update(service.activity.shared_resume())
                    if hasattr(service,'services'):
                        data['streaming']=service.streaming()
                    data['viewer']=service.viewer
                    data['feed']=policy.load(service.base/'delivered.json','') if service.viewer=='jaack' else ''
                    if service.viewer=='alexa':
                        with service.state.lock:
                            data['upNext']=[service.state.db['items'][i] for i in service.state.db['up']
                                            if i in data['items']]
                    if hasattr(service, 'actions'):
                        data['miniActions']=True
                    data['corner']=True
                    data['youtubeTopics']=service.youtube_topics.snapshot()
                    subscriptions=policy.load(service.base/'youtube-feed.json',{})
                    if subscriptions.get('status') not in (None,'unconfigured'):
                        if subscriptions.get('videos') and subscriptions.get('updated',0)<time.time()-86400:
                            subscriptions={'status':'unavailable','videos':[]}
                        data['youtube']=subscriptions
                    self.reply(200,data)
                elif (len(self.path) <= 512 and urlsplit(self.path).path == service.prefix+'/api/title-actions'
                      and hasattr(service, 'actions')):
                    args = parse_qs(urlsplit(self.path).query)
                    try:
                        data = service.actions.status(args.get('id', [''])[0],
                                                      include_next=args.get('next') == ['1'])
                    except (OSError, ValueError):
                        self.reply(503)
                    else:
                        self.reply(200, data)
                elif self.path==service.prefix+'/api/trakt':
                    self.reply(200,service.activity.snapshot())
                elif self.path==service.prefix+'/api/mini':
                    self.reply(200,service.dashboard.snapshot())
                elif len(self.path)<=512 and urlsplit(self.path).path==service.prefix+'/api/corner/frame':
                    frame=service.corner.frame()
                    if frame:
                        self.reply(200,frame,'image/jpeg')
                    else:
                        self.reply(503)
                elif len(self.path)<=512 and urlsplit(self.path).path==service.prefix+'/api/youtube/for-you':
                    queries=parse_qs(urlsplit(self.path).query).get('topics',[])
                    topics=queries[0].split(',') if len(queries)==1 else []
                    if not topics or len(topics)!=len(set(topics)) or any(topic not in TOPICS for topic in topics):
                        self.reply(400)
                        return
                    self.reply(200,service.youtube_discovery.feed(topics))
                elif len(self.path)<=2048 and urlsplit(self.path).path==service.prefix+'/api/search':
                    params=parse_qs(urlsplit(self.path).query)
                    query=' '.join(params.get('q',[''])[0].split())
                    if not 2<=len(query)<=80 or any(ord(c)<32 for c in query):
                        self.reply(400)
                        return
                    try:self.reply(200,{'titles':service.search(query,params.get('availability')==['1'])})
                    except (OSError,ValueError,TypeError,KeyError,trakt_api.Unavailable):self.reply(503)
                else:
                    self.reply(404)

            def do_POST(self):
                service = self.scoped()
                if self.path==service.prefix+'/api/home':
                    service.home()
                    self.reply(200,{'ok':True})
                    return
                if self.path==service.prefix+'/api/mini':
                    try:
                        size=int(self.headers.get('Content-Length','0'))
                        if not 0<size<=2048:
                            raise ValueError('Invalid payload')
                        self.connection.settimeout(4)
                        payload=json.loads(self.rfile.read(size))
                        result=service.mini_action(payload)
                        self.reply(200 if result.get('ok') else 409,result)
                    except (ValueError,OSError):
                        self.reply(400)
                    return
                if self.path not in (service.prefix+'/api/event',service.prefix+'/api/trakt',
                                     service.prefix+'/api/youtube/topics', service.prefix+'/api/title-actions'):
                    self.reply(404)
                    return
                try:
                    size=int(self.headers.get('Content-Length','0'))
                    if not 0<size<=2048:
                        raise ValueError('Invalid payload')
                    self.connection.settimeout(4)
                    event=json.loads(self.rfile.read(size))
                    if self.path==service.prefix+'/api/title-actions':
                        if not hasattr(service, 'actions'):
                            self.reply(404)
                        else:
                            self.reply(200, service.actions.command(event))
                        return
                    if self.path==service.prefix+'/api/youtube/topics':
                        try:
                            topics=service.youtube_topics.save(event)
                        except OSError:
                            self.reply(503)
                        else:
                            self.reply(200,topics)
                        return
                    if self.path==service.prefix+'/api/trakt':
                        self.reply(200,service.activity.accept(event))
                        return
                    if isinstance(event,dict) and event.get('action')=='checkpoint':
                        # Caddy supplies the peer address. Only a local display label is shared.
                        peer=self.headers.get('X-Forwarded-For','').split(',')[-1].strip()
                        event['source']=service.rooms.get(peer,'TV')
                    ok=service.event(event)
                    reply={'ok':ok}
                    if (ok and event['action']=='start' and service.tv_picture
                            and event.get('tvPicture') is True):
                        with service.state.lock:
                            if kind := service.state.playback_picture(event['id'], service.upscale):
                                if service.state.select_native(event['id'], event['session']):
                                    reply['nativeUhd'] = True
                                reply['picture']=kind
                    if ok and event['action']=='start' and event.get('sharedResume') is True:
                        reply.update(service.state.resume(event['id']))
                        if hasattr(service, 'activity'):
                            shared=service.activity.shared_resume(event['id'])
                            if event['id'] in shared: reply['resume']=shared[event['id']]
                    self.reply(200,reply)
                except (ValueError,OSError):
                    self.reply(400)
        return Handler

    def caddyfile(self):
        clients=' '.join(sorted(set(self.clients+[self.lan])))
        return f"""{{
 admin off
 auto_https off
 persist_config off
}}
:19187 {{
 bind {self.lan}
 @allowed {{
   remote_ip {clients}
 }}
 handle @allowed {{
   handle {self.prefix}/media/* {{
     route {{
     forward_auth 127.0.0.1:19186 {{
       uri {self.prefix}/api/authorize
     }}
     uri strip_prefix {self.prefix}/media
     uri strip_prefix /jaack
     uri strip_prefix /alexa
     root * "{self.media}"
     header Cache-Control no-store
     header Access-Control-Allow-Origin *
     file_server
     }}
   }}
   handle {self.prefix}/api/* {{
     reverse_proxy 127.0.0.1:19186
   }}
   handle {{
     respond 404
   }}
 }}
 handle {{
   respond 404
 }}
}}
"""

    def run(self):
        with ThreadingHTTPServer(('127.0.0.1',19186),self.handler()) as http, ExitStack() as stack:
            try:
                stack.enter_context(cache_dashboard.serve(self.directory, self.dashboard))
            except (OSError, ValueError):
                print('Cache operator controls unavailable',flush=True)
            self.run_workers(http)

    def caption_episode(self, identity, signature):
        with self.state.lock:
            if (not self.state.ready(identity) or self.state.file_signature(identity) != signature
                    or self.state.has_foreground_queue()):
                return False
            item = self.state.db['items'][identity].copy()
            preferred = self.state.pending_caption(identity)
            if preferred:
                item['preferred_language'] = preferred
        video = self.state.file(identity)
        picture, audio, subtitles, duration = cache_media.probe(video)
        if not picture or not audio or not math.isfinite(duration) or duration <= 0:
            return False
        # The mono 16 kHz, 16-bit intermediate is at most 32 kB/s before compression.
        if shutil.disk_usage(self.work).free < policy.FREE + duration * 32_000 + 10_000_000:
            return False

        def interrupted():
            return (self.stop.is_set() or self.state.has_foreground_queue()
                    or self.state.file_signature(identity) != signature)

        def publish(code, caption):
            with self.state.lock, cache_subtitles.media_lock(self.media):
                if interrupted() or not self.state.ready(identity):
                    return False
                target = cache_subtitles.sidecar(video, code)
                if not target.exists() or target.is_symlink():
                    os.replace(caption, target)
                    print('Cache subtitles backfilled', identity, code, flush=True)
                return True

        existing = {code for code in cache_subtitles.CODES
                    if cache_subtitles.sidecar(video, code).is_file()
                    and not cache_subtitles.sidecar(video, code).is_symlink()}
        existing.update(code for track in subtitles
                        if (code := cache_subtitles.language((track.get('tags') or {}).get('language'))))
        if existing.issuperset(cache_subtitles.CODES):
            return True
        with self.state.lock:
            self.state.caption_stages[identity] = 'Checking subtitles'
        try:
            def execute(args, timeout=30):
                return cache_media.run(args, interrupted, timeout)

            with tempfile.TemporaryDirectory(prefix='caption-lookup-', dir=self.work) as directory:
                if interrupted():
                    return False
                verify = cache_subtitles.sync_verifier(cache_media.FFMPEG, video, audio, duration, execute)
                found = cache_subtitles.find_missing(cache_media.FFMPEG, video, Path(directory), item,
                                                    picture, duration, existing, execute, verify)
                for code, path in found.items():
                    if publish(code, path):
                        existing.add(code)
            if interrupted():
                return False
            if existing.issuperset(cache_subtitles.CODES):
                return True

            next_memory_check = 0
            memory_available = True

            def generation_interrupted():
                nonlocal next_memory_check, memory_available
                if interrupted() or not memory_available:
                    return True
                now = time.monotonic()
                if now >= next_memory_check:
                    memory_available = caption_memory_available()
                    next_memory_check = now + CAPTION_MEMORY_RECHECK
                    if not memory_available:
                        print('Cache subtitle generation deferred: memory pressure not normal',
                              identity, flush=True)
                return not memory_available

            def generation_execute(args, timeout=30):
                if generation_interrupted():
                    raise cache_media.Interrupted()
                return cache_media.run(args, generation_interrupted, timeout)

            if generation_interrupted():
                return False
            with self.state.lock:
                self.state.caption_stages[identity] = 'Generating subtitles'
            return cache_subtitles.generate_missing(
                cache_media.FFMPEG, video, audio, self.work, duration,
                generation_execute, publish, existing=existing)
        finally:
            with self.state.lock:
                self.state.caption_stages.pop(identity, None)

    def backfill_audio(self, identity, signature):
        def interrupted():
            with self.state.lock:
                return (self.stop.is_set() or self.state.has_foreground_queue()
                        or identity in self.state.live() or identity in self.state.downloads
                        or self.state.file_signature(identity) != signature)

        if interrupted() or shutil.disk_usage(self.work).free < policy.FREE + policy.SOURCE_LIMIT:
            return False
        with tempfile.TemporaryDirectory(prefix='audio-repair-', dir=self.work) as directory:
            result = cache_media.repair_cached_audio(self.state.file(identity), Path(directory), interrupted)
            if interrupted():
                return False
            if result:
                staged, reason = result
                if not self.state.commit_audio_repair(identity, signature, staged):
                    return False
                print('Cache audio repaired', identity, reason, flush=True)
            return True

    def inspect_pictures(self):
        """Probe each published file once so clients can show what they really play."""
        states = [self.state, self.secondary.state] if self.secondary else [self.state]
        checked = {}
        while not self.stop.is_set():
            self.inspect_wake.clear()
            try:
                for state in states:
                    state.retire_native_fallbacks()
            except OSError as error:
                print('Cache native UHD cleanup deferred', type(error).__name__, flush=True)
            pending = ((state, *row) for state in states for row in state.unchecked_quality())
            for state, identity, kind, path, signature in pending:
                if self.stop.is_set():
                    return
                # Retry an unreadable file only after it changes.
                key = state, identity, kind
                if checked.get(key) == signature:
                    continue
                checked[key] = signature
                try:
                    video, _, _, _ = cache_media.probe(path)
                    state.record_quality(identity, kind, signature, cache_picture.describe(video))
                except (OSError, ValueError, TypeError, KeyError, subprocess.SubprocessError) as error:
                    print('Cache quality check deferred', identity, type(error).__name__, flush=True)
            for identity, path, signature, item in self.state.unchecked_intros():
                if self.stop.is_set():
                    return
                try:
                    _, _, _, duration = cache_media.probe(path)
                    intro, source, complete = cache_segments.detect_intro(
                        path, item, duration, ffprobe=cache_media.FFPROBE)
                except (OSError, ValueError, TypeError, KeyError, subprocess.SubprocessError) as error:
                    print('Cache intro check deferred', identity, type(error).__name__, flush=True)
                    intro, source, complete = None, None, False
                try:
                    self.state.record_intro(identity, signature, intro, source, complete=complete)
                except OSError as error:
                    print('Cache intro check deferred', identity, type(error).__name__, flush=True)
            if not self.stop.is_set():
                self.inspect_wake.wait(60)

    def backfill_captions(self):
        workers = [self, self.secondary] if self.secondary else [self]
        next_check = {}
        audio_checked = {}
        while not self.stop.is_set():
            with self.state.lock:
                owners = {}
                for worker in workers:
                    for identity in worker.state.db['items']:
                        if (identity.startswith(('e-', 'm-')) and worker.state.owns(identity)
                                and worker.state.ready(identity)):
                            if identity not in owners or worker.state.pending_caption(identity):
                                owners[identity] = worker
                ready = {identity: worker.state.file_signature(identity) for identity, worker in owners.items()}
                ordered = sorted(ready, key=lambda key: not owners[key].state.pending_caption(key))
            next_check = {identity: record for identity, record in next_check.items()
                          if ready.get(identity) == record[0]}
            audio_checked = {identity: signature for identity, signature in audio_checked.items()
                             if ready.get(identity) == signature}
            for identity in ordered:
                if self.stop.is_set() or any(worker.state.has_foreground_queue() for worker in workers):
                    break
                owner = owners[identity]
                signature = ready[identity]
                try:
                    if shutil.disk_usage(self.work).free < policy.FREE:
                        break
                    if audio_checked.get(identity) != signature and owner.backfill_audio(identity, signature):
                        signature = self.state.file_signature(identity)
                        audio_checked[identity] = signature
                    if next_check.get(identity, (None, 0))[1] > time.monotonic():
                        continue
                    okay = owner.caption_episode(identity, signature)
                except (OSError, ValueError, TypeError, KeyError, subprocess.SubprocessError,
                        cache_media.Interrupted):
                    okay = False
                if self.state.has_foreground_queue():
                    break
                if not okay and not self.stop.is_set():
                    print('Cache subtitles deferred', identity, flush=True)
                next_check[identity] = (signature, time.monotonic() + (600 if okay else 3600))
            self.stop.wait(60)

    def run_workers(self, http):
        cfg=self.directory/'Caddyfile'
        cfg.write_text(self.caddyfile())
        background=[threading.Thread(target=http.serve_forever,daemon=True),
                    threading.Thread(target=self.plan,daemon=True),
                    threading.Thread(target=self.account,daemon=True),
                    threading.Thread(target=self.activity.run,daemon=True)]
        if self.secondary:
            for fn in (self.secondary.plan, self.secondary.account, self.secondary.activity.run):
                background.append(threading.Thread(target=fn,daemon=True))
        for index,ports in enumerate(cache_media.ACTIVE_PORT_PAIRS):
            movies_first = index == len(cache_media.ACTIVE_PORT_PAIRS) - 1
            background.append(threading.Thread(target=self.download,args=(ports,movies_first,True),daemon=True))
        background.append(threading.Thread(target=self.update_streaming, daemon=True))
        background.append(threading.Thread(target=self.backfill_captions, daemon=True))
        for thread in background:
            thread.start()
        # Optional picture work must never take down the playback service.
        upgrades = []
        if not self.tv_picture and (self.directory/'uhd-plan.json').is_file():
            upgrades.append(cache_uhd.migrate)
        if self.auto_4k:
            upgrades.append(partial(cache_uhd.automatic, native_uhd=self.tv_picture))
        workers = [threading.Thread(target=upgrade, daemon=True,
                                    args=(self.state, self.work, self.stop, self.picture_worker))
                   for upgrade in upgrades]
        workers.append(threading.Thread(target=self.inspect_pictures, daemon=True))
        for worker in workers:
            worker.start()
        with subprocess.Popen(['/opt/homebrew/bin/caddy','run','--config',str(cfg),'--adapter','caddyfile'],
                              stdout=subprocess.DEVNULL,stderr=subprocess.DEVNULL) as caddy:
            try:
                while caddy.poll() is None and not self.stop.wait(2):
                    if not all(t.is_alive() for t in background):
                        raise RuntimeError('Cache worker stopped')
                if not self.stop.is_set():
                    raise RuntimeError('Cache listener stopped')
            finally:
                self.stop.set()
                self.inspect_wake.set()
                self.corner.join()
                self.condition.set()
                self.account_wake.set()
                with self.state.wake:
                    self.state.wake.notify_all()
                http.shutdown()
                if caddy.poll() is None:
                    caddy.terminate()
                for thread in background:
                    thread.join(timeout=10)
                for worker in workers:
                    worker.join(timeout=10)
                self.search_pool.shutdown(wait=False)


def main():
    os.umask(0o077)
    conf=policy.load(ROOT/'lan-cache.json',None)
    if not conf:
        return
    service=Service(ROOT,conf)
    signal.signal(signal.SIGTERM,lambda *_:service.stop.set())
    signal.signal(signal.SIGINT,lambda *_:service.stop.set())
    service.run()


if __name__=='__main__':
    main()
