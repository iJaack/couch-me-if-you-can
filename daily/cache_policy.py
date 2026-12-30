"""Trakt selection and retention for Letto's private media cache."""

import datetime as dt
from contextlib import suppress
import copy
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
from cache_media import (
    ISO639_1_TO_2,
    ISO639_2_ALIASES,
    SOURCE_LIMIT,
    matches_movie_runtime,
    movie_runtime,
    normalize_language,
    paused_title,
)


CAP = 75_000_000_000
FREE = 30_000_000_000
DISK_LOW_HEADROOM = 2_000_000_000
DISK_RECOVERY_HEADROOM = 4_000_000_000
RETENTION = 7 * 86400
SLOW_EPISODE_SECONDS = 5 * 60
QUALITY_RETRY = 6 * 60 * 60
QUALITY_ATTEMPTS = 3
UHD_RETRY = 60 * 60
INTRO_MISS_RETRY = 24 * 60 * 60
INTRO_ERROR_RETRY = 60 * 60
BLEND_RETRY = 24 * 60 * 60
MAX_URGENT = 5
DEFAULT_LANGUAGES = ('ita', 'eng')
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
    if isinstance(title, str) and title.strip():
        return {'episodeTitle':title.strip()[:120]}
    return {}


def episode(show, season, number):
    trakt = str(show['ids']['trakt'])
    slug = show['ids'].get('slug', '')
    identity = f'e-{trakt}-{season}-{number}'
    if not ID.fullmatch(identity) or not SLUG.fullmatch(slug):
        raise ValueError('Invalid episode identifier')
    imdb = show['ids'].get('imdb')
    item = dict(id=identity,kind='series',trakt=int(trakt),slug=slug,name=show['title'][:110],
                imdb=imdb if isinstance(imdb,str) and IMDB.fullmatch(imdb) else None,
                season=int(season),episode=int(number))
    original = normalize_language(show.get('language') or show.get('original_language'))
    if original:
        item['original_language'] = original
    return item


def movie(show):
    ID_ = 'm-'+str(show['ids']['trakt'])
    if not ID.fullmatch(ID_):
        raise ValueError('Invalid film identifier')
    imdb = show['ids'].get('imdb')
    item = dict(id=ID_,kind='movie',trakt=int(show['ids']['trakt']),name=show['title'][:110],
                year=show.get('year'),tmdb=show['ids'].get('tmdb'),
                runtime=movie_runtime(show.get('runtime')),
                imdb=imdb if isinstance(imdb,str) and IMDB.fullmatch(imdb) else None)
    original = normalize_language(show.get('language') or show.get('original_language'))
    if original:
        item['original_language'] = original
    return item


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
    payload = dict(ids=ids,title=show['name'])
    if show.get('original_language'):
        payload['original_language'] = show['original_language']
    item = episode(payload,after['season'],after['number'])
    item['aired'] = True
    item.update(episode_metadata(after.get('title')))
    return item


def migrate_household(directory):
    """Legacy files stay authoritative for Jaack. Publish the marker last."""
    marker = directory/'profiles-v1.json'
    if marker.exists():
        if load(marker, {}) != {'version': 1, 'legacy': 'jaack'}:
            raise ValueError('Unknown viewer migration')
        return
    snapshot = directory/'before-profiles'
    snapshot.mkdir(mode=0o700, exist_ok=True)
    for name in ('state.json', 'activity-v1.json'):
        source = directory/name
        if source.exists() and not (snapshot/name).exists():
            save(snapshot/name, load(source, {}))
    save(marker, {'version': 1, 'legacy': 'jaack'})


def snapshot_for_rollback(directory, destination):
    """Run offline with both workers stopped, before reverting to a single-viewer build."""
    if load(directory/'profiles-v1.json', {}) != {'version': 1, 'legacy': 'jaack'}:
        raise ValueError('Missing household migration')
    if destination.resolve().is_relative_to(directory.resolve()):
        raise ValueError('Rollback destination must be outside the cache')
    destination.mkdir(mode=0o700)
    for name in ('profiles-v1.json', 'state.json', 'activity-v1.json',
                 'alexa-state.json', 'alexa-activity-v1.json'):
        path = directory/name
        if path.exists():
            save(destination/name, load(path, {}))
    # Legacy Caddy cannot enforce ownership. Separate all non-owner media before it starts.
    state = load(destination/'state.json', {})
    owners = set(state.get('items', {})) - set(state.get('released', []))
    dropped = set(state.get('dropped_shows', []))
    media = destination/'media'
    media.mkdir(mode=0o700)
    for path in (directory/'media').iterdir():
        identity = path.name.split('.')[0]
        if path.is_symlink() or identity not in owners or (
                identity.startswith('e-') and (not identity.split('-')[1].isdigit()
                                               or int(identity.split('-')[1]) in dropped)):
            path.rename(media/path.name)
    save(destination/'complete.json', {'version': 1})


class State:
    peer = None

    def share_media(self, peer):
        if self.media != peer.media:
            raise ValueError('Different media directories')
        self.peer, peer.peer = peer, self
        # All writes and space reservations serialize against the same physical files.
        for key in ('lock', 'wake', 'downloads', 'picture_reservations', 'movie_checks',
                    'quality_repairs', 'blends'):
            setattr(peer, key, getattr(self, key))

    def owns(self, identity):
        return (identity in self.db['items'] and not self.is_dropped(identity)
                and identity not in self.db.get('released', ()))

    def __init__(self, path, media, now=time.time, *, default_languages=DEFAULT_LANGUAGES):
        self.path,self.media,self.now = Path(path),Path(media),now
        self.default_languages = tuple(
            code for code in (normalize_language(c) for c in default_languages) if code
        ) or DEFAULT_LANGUAGES
        self.lock = threading.RLock()
        self.wake = threading.Condition(self.lock)
        self.downloads = {}
        self.picture_reservations = {}
        self.quality_repairs = set()
        self.inbox_checks = {}
        self.blends = set()
        self.episode_started = {}
        self.movie_checks = {}
        self.movie_repairs = set()
        self._planned_removals = 0
        self._was_low_disk = False
        self._stages = None
        self.caption_stages = {}
        self.db = load(self.path, {'items':{},'leases':{},'links':{},'films':[],
                                  'up':[],'hot':[],'prefetch':[],'urgent':[],
                                  'pins':[],'watched':[],'retry':{},
                                  'pending_blends':{},'blend_checked':{},'space_waiters':[]})
        self.db.setdefault('urgent', [])
        self.db.setdefault('prefetch', [])
        self.db.setdefault('pending_blends', {})
        self.db.setdefault('blend_checked', {})
        self.db.setdefault('space_waiters', [])
        self._was_low_disk = bool(self.db.get('disk_low'))
        # Bring existing six-hour UHD timers forward once. Keep the same
        # three-field row so the previous worker can still read it.
        now = self.now()
        paused = paused_title(self.media.parent/'work')
        changed = False
        for identity, retry in self.db.get('quality_retries', {}).items():
            if retry[2] > now + UHD_RETRY:
                quality = self.db.get('quality', {}).get(identity, {})
                if 720 <= (quality.get('sourceHeight') or quality.get('height') or 0) < 2160:
                    retry[2] = now if identity == paused else now + UHD_RETRY
                    changed = True
        if self.detect_external_wipe() or changed:
            self.persist()

    @property
    def pending_blends(self):
        return self.db.setdefault('pending_blends', {})

    @pending_blends.setter
    def pending_blends(self, value):
        self.db['pending_blends'] = value

    def file(self, identity):
        if not isinstance(identity,str) or not ID.fullmatch(identity):
            raise ValueError('Invalid media identifier')
        return self.media/(identity+'.mp4')

    def file_signature(self, identity):
        return self.signature(self.file(identity))

    @staticmethod
    def signature(path):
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

    def picture_file(self, identity):
        return self.file(identity).with_suffix('.tv.mp4')

    def picture(self, identity):
        with self.lock:
            row = self.db.get('pictures', {}).get(identity)
            if (row and self.ready(identity)
                    and self.file_signature(identity) == tuple(row['base'])
                    and self.signature(self.picture_file(identity)) == tuple(row['file'])):
                return row['kind']

    def playback_picture(self, identity, upscale):
        native = self.native_picture(identity, include_failed=True)
        if native:
            return None if native[1].get('failed') else native[1]['kind']
        kind = self.picture(identity)
        if kind in ('hdr', 'uhd') or (kind == 'upscaled' and upscale):
            return kind

    def native_picture(self, identity, *, include_failed=False):
        for owner in (self, self.peer):
            if owner is None:
                continue
            row = owner.db.get('pictures', {}).get(identity)
            if (row and row.get('native') and (include_failed or not row.get('failed'))
                    and owner.picture(identity)):
                return owner, row
        return None

    def discard_picture(self, identity):
        self.db.get('pictures', {}).pop(identity, None)
        try:
            self.picture_file(identity).unlink(missing_ok=True)
        except OSError as error:
            print('Cache TV copy cleanup deferred', identity, type(error).__name__, flush=True)

    def commit_picture(self, identity, staged, kind, signature, *, native_quality=None):
        with self.lock, cache_subtitles.media_lock(self.media):
            output = self.signature(staged)
            if (not signature or self.file_signature(identity) != signature or not self.ready(identity)
                    or not self.repair_eligible(identity, native_quality is not None) or not output
                    or (identity in self.live() and (native_quality is None
                                                     or self.picture_file(identity).exists()))
                    or output[1] > self.picture_reservations.get(identity, 0)
                    or kind not in ('uhd', 'hdr', 'upscaled')):
                return False
            os.replace(staged, self.picture_file(identity))
            row = dict(base=signature, file=output, kind=kind)
            if native_quality is not None:
                row['native'] = True
                self.db.setdefault('tv_quality', {})[identity] = dict(native_quality, file=output)
                self.db.get('auto_uhd', {}).pop(identity, None)
            self.db.setdefault('pictures', {})[identity] = row
            self.picture_reservations.pop(identity, None)
            self.downloads[identity] = 0
            self.persist()
            return True

    def select_native(self, identity, session):
        with self.lock:
            lease = self.db['leases'].get(session)
            current = self.native_picture(identity)
            if (not lease or lease['id'] != identity or lease['until'] <= self.now()
                    or not self.owns(identity) or current is None):
                return None
            lease['native'] = list(current[1]['file'])
            self.persist()
            return current[1]['kind']

    def report_native(self, identity, session, played):
        with self.lock:
            lease = self.db['leases'].get(session)
            current = self.native_picture(identity, include_failed=True)
            if not lease or lease['id'] != identity or lease['until'] <= self.now() or current is None:
                return False
            owner, row = current
            if lease.get('native') != list(row['file']):
                return False
            if played and not row.get('failed'):
                row['played'] = True
            elif not played:
                row['failed'] = True
                row.pop('played', None)
            owner.persist()
            return True

    def retire_native_fallbacks(self):
        with self.lock, cache_subtitles.media_lock(self.media):
            for identity in tuple(self.db.get('pictures', {})):
                current = self.native_picture(identity, include_failed=True)
                if (not current or current[0] is not self or identity in self.live()
                        or identity in self.downloads):
                    continue
                _, row = current
                if row.get('failed'):
                    signature = list(self.file_signature(identity))
                    retries = self.db.setdefault('quality_retries', {})
                    retry = retries.get(identity)
                    attempts = retry[1] if retry and retry[0] == signature else 1
                    retries[identity] = [signature, attempts, self.now() + QUALITY_RETRY]
                    self.discard_picture(identity)
                    self.db.get('tv_quality', {}).pop(identity, None)
                    self.persist()
                    continue
                if not row.get('played'):
                    continue
                quality = self.quality(identity, 'tv_quality')
                if not quality or quality['height'] != 2160:
                    continue
                original, output = self.file_signature(identity), tuple(row['file'])
                os.replace(self.picture_file(identity), self.file(identity))
                if identity.startswith('m-'):
                    self.movie_checks[identity] = output, self.db['items'][identity]['runtime']
                for owner in (self, self.peer):
                    if owner is None or identity not in owner.db['items']:
                        continue
                    owner._follow_intro(identity, original, output)
                    language = owner.db.get('language_versions', {}).get(identity)
                    if language and language[0] == list(original):
                        owner.record_language(identity, output, language[1])
                    for kind in ('pictures', 'tv_quality', 'auto_uhd'):
                        owner.db.get(kind, {}).pop(identity, None)
                    owner.db.setdefault('quality', {})[identity] = dict(quality, file=output)
                    owner.persist()

    def replace_uhd(self, identity, original, staged, verified, origin=None):
        """Publish a verified, single-copy upgrade without changing the title or its sidecars."""
        with self.lock, cache_subtitles.media_lock(self.media):
            if (not verified or self.signature(staged) != verified
                    or self.file_signature(identity) != original or not self.ready(identity)
                    or identity not in self.db['items'] or identity in self.live()
                    or identity in self.blends or self.picture_file(identity).exists()
                    or verified[1] > self.picture_reservations.get(identity, 0)
                    or not self.download_budget(identity, 0, staged.parent)):
                return False
            os.replace(staged, self.file(identity))
            self._follow_intro(identity, original, verified)
            self.db.get('auto_uhd', {}).pop(identity, None)
            self.db.setdefault('quality', {})[identity] = dict(
                file=verified, height=2160, hdr=False, upscaled=True, **(origin or {}))
            if identity.startswith('m-'):
                self.movie_checks[identity] = verified, self.db['items'][identity]['runtime']
            language = self.db.get('language_versions', {}).get(identity)
            if language and language[0] == list(original):
                self.record_language(identity, verified, language[1])
            self.persist()
            return True

    def quality(self, identity, kind='quality'):
        """Return the checked picture of the current file, without a probe."""
        path = self.file(identity) if kind == 'quality' else self.picture_file(identity)
        row = self.db.get(kind, {}).get(identity)
        if row and self.signature(path) == tuple(row['file']):
            return {key: value for key, value in row.items() if key != 'file'}

    def intro(self, identity):
        row = self.db.get('intros', {}).get(identity)
        if (row and self.file_signature(identity) == tuple(row.get('file') or ())
                and isinstance(row.get('intro'), dict)):
            return row['intro'].copy()

    def unchecked_intros(self):
        with self.lock:
            pending = []
            now = self.now()
            for identity, item in self.db['items'].items():
                if not identity.startswith('e-') or not self.ready(identity):
                    continue
                path = self.file(identity)
                signature = self.signature(path)
                if not signature:
                    continue
                row = self.db.get('intros', {}).get(identity)
                if (not row or row.get('file') != list(signature)
                        or (row.get('intro') is None and row.get('retry_after') is not None
                            and row['retry_after'] <= now)):
                    pending.append((identity, path, signature, item.copy()))
            return pending

    def record_intro(self, identity, signature, intro, source=None, *, complete=True):
        with self.lock:
            if not signature or signature != self.file_signature(identity) or identity not in self.db['items']:
                return
            now = self.now()
            rows = self.db.setdefault('intros', {})
            retry = INTRO_MISS_RETRY if complete else INTRO_ERROR_RETRY
            rows[identity] = dict(file=list(signature), intro=intro, source=source, checked=now,
                                  retry_after=None if intro else now + retry)
            for stale in rows.keys() - self.db['items'].keys():
                del rows[stale]
            self.persist()

    def _follow_intro(self, identity, previous, current):
        row = self.db.get('intros', {}).get(identity)
        if previous and current and row and row.get('file') == list(previous):
            row['file'] = list(current)
            return True
        return False

    def unchecked_quality(self):
        with self.lock:
            pending = []
            for identity in self.db['items']:
                if not self.ready(identity):
                    continue
                if not self.quality(identity):
                    path = self.file(identity)
                    pending.append((identity, 'quality', path, self.signature(path)))
                if self.picture(identity) and not self.quality(identity, 'tv_quality'):
                    path = self.picture_file(identity)
                    pending.append((identity, 'tv_quality', path, self.signature(path)))
            return pending

    def repair_eligible(self, identity, native):
        if not native:
            return identity in self.ordered()
        item = self.db['items'].get(identity)
        return bool(item and self.owns(identity) and item.get('aired') and item.get('imdb')
                    and (identity not in self.db['watched'] or identity in self.db['pins'])
                    and (identity.startswith('e-') or
                         (identity.startswith('m-') and movie_runtime(item.get('runtime')))))

    def take_quality_repair(self, *, native_uhd=False):
        with self.lock:
            if self.quality_repairs or self.has_foreground_queue():
                return None
            queued = dict.fromkeys(self.ordered())
            candidates = queued | dict.fromkeys(self.db['items']) if native_uhd else queued
            if native_uhd:
                paused = paused_title(self.media.parent/'work')
                if paused in candidates:
                    candidates = {paused: None} | candidates
            for identity in candidates:
                if identity in self.downloads or not self.ready(identity):
                    continue
                found = self.quality(identity)
                if not found:
                    continue
                height = found.get('sourceHeight', found['height']) if found.get('upscaled') else found['height']
                hd_repair = (identity in queued and identity.startswith('e-')
                             and 0 < height < 720 and identity not in self.live())
                uhd_repair = (native_uhd and 720 <= height < 2160
                              and self.repair_eligible(identity, True)
                              and not self.native_picture(identity, include_failed=True)
                              and (not self.picture_file(identity).exists() or identity not in self.live()))
                if not hd_repair and not uhd_repair:
                    continue
                signature = self.file_signature(identity)
                # An operator-supplied local file needs no network attempt.
                # Check once per file pair per worker, with one transient retry.
                if uhd_repair:
                    inbox = self.media.parent/'native-uhd'
                    local = None if inbox.is_symlink() else self.signature(inbox/f'{identity}.mp4')
                    if local:
                        pair, count, due = self.inbox_checks.get(identity, (None, 0, 0))
                        if pair != (signature, local):
                            count, due = 0, 0
                        if count < 2 and due <= self.now():
                            self.inbox_checks[identity] = ((signature, local), count + 1, math.inf)
                            self.downloads[identity] = 0
                            self.quality_repairs.add(identity)
                            return dict(self.db['items'][identity], native_uhd=True, inbox_signature=local), signature
                retries = self.db.setdefault('quality_retries', {})
                source, attempts, retry_at = retries.get(identity, (None, 0, 0))
                if source != list(signature):
                    attempts, retry_at = 0, 0
                if (not uhd_repair and attempts >= QUALITY_ATTEMPTS) or retry_at > self.now():
                    continue
                delay = UHD_RETRY if uhd_repair else QUALITY_RETRY
                retries[identity] = [list(signature), attempts + 1, self.now() + delay]
                self.persist()
                self.downloads[identity] = 0
                self.quality_repairs.add(identity)
                return dict(self.db['items'][identity], native_uhd=uhd_repair), signature

    def finish_quality_repair(self, identity, signature, *, preempted=False, refund=False, retry_after=None,
                              inbox=False):
        with self.wake:
            self.quality_repairs.discard(identity)
            self.downloads.pop(identity, None)
            self.wake.notify_all()
            if inbox:
                if preempted or refund:
                    pair, count, _ = self.inbox_checks[identity]
                    self.inbox_checks[identity] = (pair, count, self.now() + (retry_after or 60))
                return
            retries = self.db.get('quality_retries', {})
            retry = retries.get(identity)
            if retry and retry[0] == list(signature) and (preempted or refund or retry_after is not None):
                attempts = max(0, retry[1] - 1) if (preempted or refund) else retry[1]
                delay = (60 if (preempted or refund) else QUALITY_RETRY) if retry_after is None else retry_after
                retries[identity] = [retry[0], attempts, self.now() + delay]
                self.persist()

    def commit_quality_repair(self, identity, original, staged, verified, quality):
        with self.lock, cache_subtitles.media_lock(self.media):
            if (identity not in self.quality_repairs or not self.ready(identity)
                    or identity not in self.ordered() or identity in self.live()
                    or self.file_signature(identity) != original
                    or not verified or verified != self.signature(staged)
                    or verified[1] > SOURCE_LIMIT or quality['height'] < 720
                    or not self.download_budget(identity, 0, staged.parent)):
                return False
            alternate = self.picture(identity)
            os.replace(staged, self.file(identity))
            if alternate in ('uhd', 'hdr'):
                self.db['pictures'][identity]['base'] = verified
            else:
                self.discard_picture(identity)
            self.db.get('auto_uhd', {}).pop(identity, None)
            self.db.get('quality_retries', {}).pop(identity, None)
            self.db.setdefault('quality', {})[identity] = dict(quality, file=verified)
            if identity.startswith('m-'):
                self.movie_checks[identity] = verified, self.db['items'][identity]['runtime']
            language = self.db.get('language_versions', {}).get(identity)
            if language and language[0] == list(original):
                self.record_language(identity, verified, language[1])
            self.persist()
            return True

    def commit_audio_repair(self, identity, original_sig, staged):
        with self.lock, cache_subtitles.media_lock(self.media):
            if (not self.ready(identity) or identity in self.live() or identity in self.downloads
                    or self.file_signature(identity) != original_sig):
                return False
            new_sig = self.signature(staged)
            if not new_sig or new_sig[1] > SOURCE_LIMIT:
                return False
            staged.chmod(0o600)
            os.replace(staged, self.file(identity))
            self._follow_intro(identity, original_sig, new_sig)
            if identity.startswith('m-'):
                self.movie_checks[identity] = new_sig, self.db['items'][identity]['runtime']
            for table, field in (('quality', 'file'), ('pictures', 'base')):
                row = self.db.get(table, {}).get(identity)
                if row and tuple(row.get(field) or ()) == original_sig:
                    row[field] = new_sig
            language = self.db.get('language_versions', {}).get(identity)
            if language and tuple(language[0]) == original_sig:
                self.record_language(identity, new_sig, language[1])
            self.persist()
            return True

    def record_quality(self, identity, kind, signature, found):
        with self.lock:
            path = self.file(identity) if kind == 'quality' else self.picture_file(identity)
            if not signature or self.signature(path) != signature:
                return
            # Downloads are published at 1080p or less. A larger primary is always an upgrade.
            upscaled = (found['height'] == 2160 if kind == 'quality'
                        else self.picture(identity) == 'upscaled')
            rows = self.db.setdefault(kind, {})
            rows[identity] = dict(found, file=signature, **({'upscaled': True} if upscaled else {}))
            self.db[kind] = {key: row for key, row in rows.items() if key in self.db['items']}
            self.persist()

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

    def playing(self):
        return {v['id'] for v in self.db['leases'].values() if v['until']>self.now()}

    def live(self):
        return self.playing() | (self.peer.playing() if self.peer else set())

    def persist(self):
        self.db['leases']={k:v for k,v in self.db['leases'].items() if v['until']>self.now()}
        if 'episode_sessions' in self.db:
            self.db['episode_sessions']={k:v for k,v in self.db['episode_sessions'].items() if v['until']>self.now()}
        snapshot = self.db
        pending = self.db.get('pending_blends')
        if isinstance(pending, dict) and any(not isinstance(value, dict) for value in pending.values()):
            snapshot = dict(self.db, pending_blends={k: v for k, v in pending.items() if isinstance(v, dict)})
        save(self.path, snapshot)

    def update(self, episodes, links, movies, hot, watched, audits=(), successors=None, *,
               watchlist_shows=(), complete_feed=True, dropped_shows=(), prefetch=(), movie_plays=None):
        """Only call after a complete, successful Trakt snapshot."""
        with self.lock:
            seen=set(self.db['watched'])
            self.db['dropped_shows']=sorted(dropped_shows)
            episodes=[item.copy() for item in episodes if not self.is_dropped(item['id'])]
            hot=[item.copy() for item in hot if not self.is_dropped(item['id'])]
            prefetch=[item.copy() for item in prefetch if not self.is_dropped(item['id'])]
            watchlist_shows=[item.copy() for item in watchlist_shows if not self.is_dropped(item['id'])]
            links={key:identity for key,identity in links.items() if not self.is_dropped(identity)}
            show_languages = {}
            for existing in self.db['items'].values():
                if existing.get('kind') == 'series' and existing.get('original_language'):
                    show_languages[existing['trakt']] = existing['original_language']
            for incoming in (*episodes, *hot, *prefetch, *watchlist_shows):
                if incoming.get('kind') == 'series' and incoming.get('original_language'):
                    show_languages[incoming['trakt']] = incoming['original_language']
            for group in (episodes, hot, prefetch, watchlist_shows):
                for item in group:
                    if (item.get('kind') == 'series' and not item.get('original_language')
                            and item['trakt'] in show_languages):
                        item['original_language'] = show_languages[item['trakt']]
            self.db['items'].update({x['id']:x for x in (*episodes,*movies,*hot,*prefetch,*watchlist_shows)})
            for existing in self.db['items'].values():
                if (existing.get('kind') == 'series' and not existing.get('original_language')
                        and existing['trakt'] in show_languages):
                    existing['original_language'] = show_languages[existing['trakt']]
            self.db.update(links=links,up=[x['id'] for x in episodes],films=[x['id'] for x in movies],
                           watchlist_shows=[x['id'] for x in watchlist_shows],
                           hot=[x['id'] for x in hot],prefetch=[x['id'] for x in prefetch],
                           watched=sorted(watched))
            if successors is not None:
                self.db['successors']=successors
            if 'successors' in self.db:
                self.db['successors']={head:next_item for head,next_item in self.db['successors'].items()
                                       if not self.is_dropped(head) and not self.is_dropped(next_item['id'])}
            busy = self.live() | self.downloads.keys()
            idle_watched = watched - busy
            self.db['pins'] = [i for i in self.db['pins'] if not self.is_dropped(i)
                               and not (i.startswith('e-') and i in idle_watched)]
            self.release_movie_pins(seen, idle_watched, movie_plays or {})
            pins = set(self.db['pins'])
            keep=(set(self.db['up']+self.db['films']+self.db['watchlist_shows']
                      +self.db['hot']+self.db['prefetch'])|pins|busy)
            if self.peer:
                # A peer's playback protects the blob but cannot grant a new reference.
                wanted = set(self.db['up'] + self.db['films'] + self.db['watchlist_shows']
                             + self.db['hot'] + self.db['prefetch']) | pins
                self.db['released'] = sorted(set(self.db.get('released', ())) - wanted)
            with cache_subtitles.media_lock(self.media):
                self.evict_dropped(busy)
                for identity in idle_watched-pins:
                    if (not self.is_dropped(identity) and identity in self.db['items']
                            and self.file_signature(identity)):
                        self.remove_media(identity)
                for identity,signature,runtime,valid,duration in audits:
                    if identity not in self.db['items'] or self.file_signature(identity)!=signature:
                        continue
                    self.db['items'][identity]['runtime'] = runtime
                    if valid:
                        self.movie_checks[identity] = signature,runtime
                    elif identity not in busy:
                        self.quarantine_movie(identity,duration)
                if complete_feed:
                    now=self.now()
                    self.expire_off_queue(keep,now)
                    self.expire_rejected(now)
                else:
                    # A missing Up Next snapshot breaks the observed absence streak.
                    self.db.pop('off_queue_since',None)
                self.detect_external_wipe()
            ordered_set = set(self.ordered())
            self.db['urgent'] = [i for i in self.db.get('urgent', [])
                                 if i in ordered_set and not self.is_dropped(i) and not self.ready(i)]
            for identity in tuple(self.pending_blends):
                if self.is_dropped(identity) or identity not in ordered_set:
                    del self.pending_blends[identity]
            for identity in self.db['items'].keys()-keep:
                if not self.file_signature(identity):
                    del self.db['items'][identity]
                    self.db.get('intros', {}).pop(identity, None)
                    self.db['retry'].pop(identity,None)
                    self.db.get('blend_checked',{}).pop(identity,None)
                    self.pending_blends.pop(identity,None)
                    if identity in self.db.get('space_waiters',[]):
                        self.db['space_waiters'].remove(identity)
            self.persist()

    def release_movie_pins(self, seen, idle_watched, plays):
        """A new play ends a movie pin. Pinning an already watched movie keeps it for a rewatch."""
        previous=self.db.get('pin_plays',{})
        baselines={i:previous.get(i,plays.get(i,'') if i in seen else '')
                   for i in self.db['pins'] if i.startswith('m-')}
        finished={i for i,baseline in baselines.items()
                  if i in idle_watched and plays.get(i,'')>baseline}
        self.db['pins']=[i for i in self.db['pins'] if i not in finished]
        self.db['pin_plays']={i:baseline for i,baseline in baselines.items() if i not in finished}

    def evict_dropped(self, busy):
        if not self.db['dropped_shows']:
            return
        for identity in tuple(self.db['retry']):
            if self.is_dropped(identity):
                del self.db['retry'][identity]
        identities=set()
        for path in self.media.glob('e-*'):
            identity, _, extension=path.name.partition('.')
            if re.fullmatch(r'(?:tv\.)?mp4|[a-z]{3}\.vtt', extension) and ID.fullmatch(identity) and self.is_dropped(identity):
                identities.add(identity)
        for identity in identities-busy:
            self.remove_media(identity)

    def remove_media(self, identity):
        if self.peer:
            if identity in self.live() or identity in self.downloads:
                return
            if identity in self.db['items'] and identity not in self.db.setdefault('released', []):
                self.db['released'].append(identity)
            if self.peer.owns(identity):
                return
        video = self.file(identity)
        if not video.is_symlink() and video.is_file():
            self._planned_removals += 1
        self.discard_picture(identity)
        video.unlink(missing_ok=True)
        for sidecar in cache_subtitles.sidecars(video):
            sidecar.unlink(missing_ok=True)
        self.movie_checks.pop(identity,None)
        self.db.get('intros', {}).pop(identity, None)
        self.db.get('language_versions',{}).pop(identity,None)
        self.db.get('auto_uhd', {}).pop(identity, None)
        self.db.get('quality_retries', {}).pop(identity, None)
        self.db.get('blend_checked', {}).pop(identity, None)
        self.db.get('pending_blends', {}).pop(identity, None)

    def detect_external_wipe(self):
        with self.lock:
            if not self.media.is_dir():
                return False
            current_ready = sum(
                1 for p in self.media.glob('*.mp4')
                if not p.is_symlink() and p.is_file() and ID.fullmatch(p.stem)
            )
            previous = self.db.get('last_ready_count', 0)
            planned = self._planned_removals
            self._planned_removals = 0
            wiped = False
            if previous >= 3 and current_ready == 0 and planned < previous:
                print('Cache unexpected media loss detected; rebuilding Up Next first', previous, flush=True)
                self.db['rebuilding'] = {'at': self.now(), 'lost': previous}
                for identity in self.db.get('up', []):
                    self.db['retry'].pop(identity, None)
                self.db['space_waiters'] = []
                wiped = True
            elif self.db.get('rebuilding'):
                ordered_set = set(self.ordered())
                eligible_up = [i for i in self.db.get('up', []) if i in ordered_set]
                if all(self.ready(i) for i in eligible_up):
                    self.db.pop('rebuilding', None)
            self.db['last_ready_count'] = current_ready
            return wiped

    def note_space_wait(self, identity, work=None):
        with self.lock:
            if work is not None:
                try:
                    free = shutil.disk_usage(work).free
                except OSError:
                    free = 0
                if free >= FREE + DISK_RECOVERY_HEADROOM:
                    return False
            self._was_low_disk = True
            self.db['disk_low'] = True
            waiters = self.db.setdefault('space_waiters', [])
            if identity not in waiters:
                waiters.append(identity)
            return True

    def check_disk_recovery(self, work):
        with self.wake:
            try:
                free = shutil.disk_usage(work).free
            except OSError:
                return False
            if free < FREE + DISK_LOW_HEADROOM:
                self._was_low_disk = True
                if not self.db.get('disk_low'):
                    self.db['disk_low'] = True
                    try:
                        self.persist()
                    except OSError as error:
                        print('Cache low disk save deferred', type(error).__name__, flush=True)
                return False
            if free >= FREE + DISK_RECOVERY_HEADROOM and self._was_low_disk:
                waiters = list(self.db.get('space_waiters', []))
                self._was_low_disk = False
                self.db.pop('disk_low', None)
                qretries = self.db.get('quality_retries', {})
                for identity in waiters:
                    self.db['retry'].pop(identity, None)
                    if identity in qretries:
                        row = qretries[identity]
                        qretries[identity] = [row[0], row[1], 0]
                self.db['space_waiters'] = []
                try:
                    self.persist()
                except OSError as error:
                    print('Cache disk recovery save deferred', type(error).__name__, flush=True)
                self.wake.notify_all()
                return True
            return False

    def health(self, work, *, trakt_ok=True):
        with self.lock:
            free_bytes = shutil.disk_usage(work).free
            cache_bytes = (sum(p.stat().st_size for p in self.media.glob('*.mp4') if not p.is_symlink())
                           if self.media.is_dir() else 0)
            headroom = free_bytes - FREE
            ordered_set = set(self.ordered())
            queued_up = sum(1 for i in self.db.get('up', []) if i in ordered_set and not self.ready(i))
            active_downloads = len(self.downloads)
            if free_bytes < FREE + DISK_LOW_HEADROOM or (
                    self._was_low_disk and free_bytes < FREE + DISK_RECOVERY_HEADROOM):
                status = 'degraded'
                code = 'low_disk'
                message = f'Mini disk low ({max(0, headroom) / 1e9:.1f} GB above 30 GB reserve) — downloads paused'
            elif self.db.get('rebuilding'):
                status = 'degraded'
                code = 'rebuilding'
                message = 'Media cache rebuilding — Up Next prioritized'
            elif not trakt_ok:
                status = 'degraded'
                code = 'sync_paused'
                message = 'Waiting for Trakt sync'
            else:
                status = 'ok'
                code = None
                message = None
            return dict(status=status, code=code, message=message,
                        freeBytes=free_bytes, reserveBytes=FREE,
                        cacheBytes=cache_bytes, cacheLimit=CAP,
                        activeDownloads=active_downloads, queuedUpNext=queued_up)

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
                expected={video, *cache_subtitles.sidecars(video)}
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
        ordered = dict.fromkeys(
            self.db.get('urgent', [])
            + self.db['hot']
            + self.db['up']
            + repairs
            + self.db.get('prefetch', [])
            + self.db['films']
            + self.db.get('watchlist_shows', [])
            + self.db['pins']
        )
        return [i for i in ordered if i in self.db['items'] and i not in blocked
                and self.db['items'][i].get('aired')
                and self.db['items'][i].get('imdb')
                and (not i.startswith('m-') or movie_runtime(self.db['items'][i].get('runtime')))]

    def priority_tier(self, identity):
        if identity in self.db.get('urgent', ()):
            return 0
        if identity in self.db['hot']:
            return 1
        if identity in self.db['up']:
            return 2
        if identity in self.movie_repairs:
            return 3
        if identity in self.db.get('prefetch', ()):
            return 4
        return 5

    def has_foreground_queue(self, *, exclude=None):
        with self.lock:
            now = self.now()
            for identity in self.ordered():
                if identity == exclude or self.priority_tier(identity) > 2:
                    continue
                if (identity in self.downloads and identity not in self.picture_reservations
                        and identity not in self.blends and identity not in self.quality_repairs):
                    return True
                if not self.ready(identity) and abs(self.db['retry'].get(identity, 0)) <= now:
                    return True
            return False

    def prioritize(self, identity):
        return self.prioritize_many([identity])

    def prioritize_many(self, identities):
        with self.wake:
            ordered = set(self.ordered())
            if (not identities or len(identities) > MAX_URGENT
                    or any(not isinstance(i, str) or not ID.fullmatch(i) or self.is_dropped(i)
                           or self.ready(i) or i not in ordered for i in identities)):
                return False
            previous_urgent = list(self.db.get('urgent', []))
            previous_retry = self.db['retry'].copy()
            previous_waiters = list(self.db.get('space_waiters', []))
            for identity in identities:
                self.db['retry'].pop(identity, None)
            self.db['urgent'] = list(dict.fromkeys([*identities, *previous_urgent]))[:MAX_URGENT]
            self.db['space_waiters'] = [i for i in previous_waiters if i not in identities]
            try:
                self.persist()
            except OSError:
                self.db['urgent'] = previous_urgent
                self.db['retry'] = previous_retry
                self.db['space_waiters'] = previous_waiters
                raise
            self.wake.notify_all()
            return True

    def target_languages(self, identity, default_languages=None):
        explicit = self.future_language_choice(identity)
        base = list(default_languages or self.default_languages)
        native = normalize_language(self.db['items'].get(identity, {}).get('original_language'))
        if explicit == 'original':
            return [native] if native else base
        if explicit:
            return [explicit]
        if native and native not in base:
            base.append(native)
        return base

    def enqueue_blend(self, identity, primary, signature):
        if not signature:
            return
        with self.lock:
            pair = list(primary[1:3]) if isinstance(primary, (tuple, list)) and len(primary) >= 3 else []
            self.db.setdefault('pending_blends', {})[identity] = {
                'signature': list(signature),
                'primary': pair,
            }

    def mark_blend_checked(self, identity, signature, *, retry_after=None):
        if not signature:
            return
        with self.lock:
            self.db.setdefault('blend_checked', {})[identity] = {
                'signature': list(signature),
                'next': None if retry_after is None else self.now() + retry_after,
            }

    def backfill_pending_blends(self):
        with self.lock:
            now = self.now()
            for identity in dict.fromkeys(self.db['hot'] + self.db['up']):
                if (self.is_dropped(identity) or not self.ready(identity)
                        or identity in self.blends or identity in self.pending_blends
                        or self.future_language(identity)):
                    continue
                sig = self.file_signature(identity)
                if not sig:
                    continue
                entry = self.db.get('blend_checked', {}).get(identity)
                if entry == list(sig):
                    continue
                if isinstance(entry, dict) and entry.get('signature') == list(sig):
                    next_try = entry.get('next')
                    if next_try is None or next_try > now:
                        continue
                self.enqueue_blend(identity, (), sig)

    def future_language_choice(self, identity):
        if not identity.startswith('e-'):
            return None
        show, season, episode = map(int,identity.split('-')[1:])
        saved = self.db.get('future_languages',{}).get(str(show))
        if saved and (season,episode)>tuple(saved['after']):
            return saved['language']
        return None

    def future_language(self, identity):
        saved = self.future_language_choice(identity)
        if saved == 'original':
            return normalize_language(self.db['items'].get(identity, {}).get('original_language'))
        return saved

    def set_track_preference(self, identity, *, audio=None, subtitles=None):
        if (audio is None and subtitles is None
                or audio is not None and (not isinstance(audio, str)
                                          or not re.fullmatch(r'[a-z]{3}|original', audio))
                or subtitles is not None and (not isinstance(subtitles, str) or not re.fullmatch(r'[a-z]{3}|off', subtitles))):
            return False
        with self.lock:
            item = self.db['items'].get(identity)
            if not item or self.is_dropped(identity):
                return False
            if (subtitles is not None and subtitles not in (*cache_subtitles.CODES, 'off')
                    and subtitles != normalize_language(item.get('original_language'))):
                return False
            key = identity if identity.startswith('m-') else str(item['trakt'])
            preferences = self.db.setdefault('show_tracks', {})
            previous = preferences.get(key)
            saved = dict(previous or {}, at=self.now())
            if audio is not None:
                saved['audio'] = audio
            if subtitles is not None:
                saved['subtitles'] = subtitles
            preferences[key] = saved
            try:
                self.persist()
            except OSError:
                if previous is None:
                    preferences.pop(key)
                else:
                    preferences[key] = previous
                raise
            return True

    def set_future_language(self, identity, code):
        if code not in (*cache_subtitles.PREFERRED_CODES, 'original'):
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
        return (identity not in self.live()
                and self.db.get('language_versions', {}).get(identity) != [list(signature), code])

    def record_language(self, identity, signature, code):
        self.db.setdefault('language_versions',{})[identity]=[list(signature),code]

    def task(self, prefer_movies=False):
        with self.lock:
            ordered = self.ordered()
            eligible = []
            now = self.now()
            for i in ordered:
                if i in self.downloads or abs(self.db['retry'].get(i,0))>now:
                    continue
                signature, code = self.file_signature(i), self.future_language(i)
                if not signature or self.replacement(i,signature,code):
                    eligible.append((i, signature, code))
            if not eligible:
                return None
            chosen = eligible[0]
            # Movie preference only skips speculative/background items (tier >= 3),
            # never urgent, actively watching next, or visible Up Next episodes.
            if prefer_movies and self.priority_tier(chosen[0]) >= 3:
                chosen = next((row for row in eligible if self.db['items'][row[0]]['kind'] == 'movie'), chosen)
            i, signature, code = chosen
            item = self.db['items'][i].copy()
            if self.future_language_choice(i) == 'original':
                item['original_audio'] = True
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

    def should_stop(self, identity, prioritize_next=True, *, language=None, signature=None,
                    fallback_for=None):
        """fallback_for names the saved preference a fallback copy stands in for."""
        with self.lock:
            expected = language if fallback_for is None else fallback_for
            if (identity not in self.ordered() or self.future_language(identity)!=expected
                    or self.file_signature(identity)!=signature
                    or (signature and not self.replacement(identity,signature,language))):
                return True
            my_tier = self.priority_tier(identity)
            if my_tier == 0:
                return False
            todo = self.task()
            if not todo or todo['id'] == identity:
                return False
            todo_tier = self.priority_tier(todo['id'])
            # Always preempt background/prefetch/movie work for urgent, hot, or Up Next.
            if my_tier >= 3 and todo_tier <= 2:
                return True
            if not prioritize_next:
                return False
            return todo_tier < my_tier and todo_tier <= 1

    def commit(self, identity, staged, prioritize_next=True, captions=None, duration=None, *,
               language=None, signature=None, fallback_for=None, defer_captions=False):
        with self.lock, cache_subtitles.media_lock(self.media):
            film = identity.startswith('m-')
            runtime = self.db['items'].get(identity,{}).get('runtime')
            if fallback_for is not None and (signature or self.file_signature(identity)):
                # A fallback only fills an empty slot. It never replaces a playable copy.
                return False
            if self.should_stop(identity,prioritize_next,language=language,signature=signature,
                                fallback_for=fallback_for):
                return False
            original_audio = self.future_language_choice(identity) == 'original'
            # Episode preparation has verified the requested audio. The caption
            # worker follows the new file signature when extraction yields no match.
            pending = defer_captions and not film and captions is not None
            if language and not original_audio and not pending and (not captions or language not in captions):
                return False
            if film and (duration is None or not matches_movie_runtime(runtime,duration)):
                return False
            video = self.file(identity)
            if language or self.file_signature(identity):
                # Publish the pair under the media lock. Restore the old cut's
                # captions if either file cannot be installed.
                with tempfile.TemporaryDirectory(dir=self.media) as backup:
                    moved = []
                    installed = []
                    try:
                        for old in cache_subtitles.sidecars(video):
                            if old.is_symlink() or old.exists():
                                saved = Path(backup)/old.name
                                os.replace(old,saved)
                                moved.append((saved,old))
                        for code in cache_subtitles.CODES:
                            if captions and code in captions:
                                target = cache_subtitles.sidecar(video, code)
                                os.replace(captions[code], target)
                                installed.append(target)
                        os.replace(staged,video)
                    except OSError:
                        for target in installed:
                            target.unlink(missing_ok=True)
                        for saved,old in moved:
                            os.replace(saved,old)
                        raise
                if language:
                    self.record_language(identity, self.file_signature(identity), language)
                else:
                    self.db.get('language_versions', {}).pop(identity, None)
            else:
                os.replace(staged,video)
                for code in cache_subtitles.CODES:
                    if captions and code in captions:
                        try:
                            os.replace(captions[code],cache_subtitles.sidecar(video,code))
                        except OSError:
                            print('Cache subtitle deferred',identity,code,flush=True)
            self.discard_picture(identity)
            if identity in self.db.get('urgent', []):
                self.db['urgent'].remove(identity)
            if identity in self.db.get('space_waiters', []):
                self.db['space_waiters'].remove(identity)
            if film:
                self.movie_checks[identity] = self.file_signature(identity),runtime
                self.movie_repairs.discard(identity)
            return True

    def follow_uhd_remux(self, identity, signature):
        """Under the publication lock, follow a verified video copy only if it was queued."""
        if self._follow_intro(identity, signature, self.file_signature(identity)):
            self.persist()
        checked = self.db.get('quality', {}).get(identity)
        if signature and checked and tuple(checked['file']) == tuple(signature):
            # The copied video keeps its upscaling history in the new container.
            self.db['quality'][identity] = dict(checked, file=self.file_signature(identity))
            self.persist()
        job = self.db.get('auto_uhd', {}).get(identity)
        if signature and job and job.get('source') == list(signature):
            self.db['auto_uhd'][identity] = dict(job, source=list(self.file_signature(identity)))
            self.persist()

    def commit_blend(self, identity, staged, code, caption, duration, *, language, signature):
        with self.lock, cache_subtitles.media_lock(self.media):
            if (staged is None and caption is None
                    or identity not in self.ordered() or identity in self.live()
                    or self.future_language(identity) != language
                    or self.file_signature(identity) != signature):
                return False
            film = identity.startswith('m-')
            runtime = self.db['items'][identity].get('runtime')
            if film and not matches_movie_runtime(runtime, duration):
                return False
            video = self.file(identity)
            if caption is None:
                os.replace(staged, video)
            else:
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
            if staged is not None:
                self.discard_picture(identity)
            if language:
                self.record_language(identity, self.file_signature(identity), language)
            if film:
                self.movie_checks[identity] = self.file_signature(identity), runtime
            if staged is not None:
                self.follow_uhd_remux(identity, signature)
            return True

    def commit_viewer_audio(self, identity, signature, staged, duration, alternate):
        """Publish a verified, track-only remux while every household lease is idle."""
        with self.lock, cache_subtitles.media_lock(self.media):
            if (not self.owns(identity) or not self.ready(identity) or identity in self.live()
                    or self.file_signature(identity) != signature):
                return False
            movie = identity.startswith('m-')
            runtime = self.db['items'][identity].get('runtime')
            if movie and not matches_movie_runtime(runtime, duration):
                return False
            source, picture = self.file(identity), self.picture_file(identity)
            output = self.signature(staged)
            if not output:
                return False
            owners = [owner for owner in (self, self.peer) if owner and owner.owns(identity)]
            has_picture = any(owner.picture(identity) for owner in owners)
            if has_picture != bool(alternate):
                return False
            replacements = [(staged, source)]
            if alternate:
                new_picture, original_picture = alternate
                picture_sig = self.signature(new_picture)
                if self.signature(picture) != original_picture or not picture_sig:
                    return False
                replacements.append((new_picture, picture))
            tables = ('intros', 'quality', 'pictures', 'tv_quality', 'auto_uhd', 'language_versions')
            copies = [(owner, {key: copy.deepcopy(owner.db.get(key)) for key in tables})
                      for owner in owners]
            with tempfile.TemporaryDirectory(prefix='.audio-backup-', dir=self.media) as backup:
                saved = []
                replaced = []
                try:
                    for _, target in replacements:
                        previous = Path(backup) / target.name
                        os.link(target, previous, follow_symlinks=False)
                        saved.append((previous, target))
                    for candidate, target in replacements:
                        os.replace(candidate, target)
                        replaced.append(target)
                    for owner in owners:
                        owner._follow_intro(identity, signature, output)
                        for table, field in (('quality', 'file'), ('auto_uhd', 'source')):
                            row = owner.db.get(table, {}).get(identity)
                            if row and tuple(row.get(field, ())) == signature:
                                row[field] = output
                        language = owner.db.get('language_versions', {}).get(identity)
                        if language and tuple(language[0]) == signature:
                            owner.record_language(identity, output, language[1])
                        row = owner.db.get('pictures', {}).get(identity)
                        if row and tuple(row.get('base', ())) == signature:
                            if alternate and tuple(row['file']) == original_picture:
                                # Revalidate TV playback and seeking for the new container.
                                row.pop('played', None)
                                row.update(base=output, file=picture_sig)
                                tv_quality = owner.db.get('tv_quality', {}).get(identity)
                                if tv_quality and tuple(tv_quality['file']) == original_picture:
                                    tv_quality['file'] = picture_sig
                            else:
                                owner.db['pictures'].pop(identity, None)
                        owner.persist()
                except OSError:
                    for previous, target in saved:
                        if target in replaced:
                            os.replace(previous, target)
                    for owner, original in copies:
                        for key, value in original.items():
                            if value is None:
                                owner.db.pop(key, None)
                            else:
                                owner.db[key] = value
                        with suppress(OSError):
                            owner.persist()
                    raise
            if movie:
                self.movie_checks[identity] = output, runtime
            return True

    def quarantine_movie(self, identity, duration):
        if self.peer and self.peer.owns(identity):
            return
        directory = self.media.parent/'rejected'
        if directory.is_symlink():
            raise ValueError('Unsafe rejected cache directory')
        directory.mkdir(mode=0o700,exist_ok=True)
        target = Path(tempfile.mkdtemp(prefix=identity+'-',dir=directory))
        video = self.file(identity)
        if not video.is_symlink() and video.is_file():
            self._planned_removals += 1
        video.replace(target/video.name)
        self.db.get('auto_uhd', {}).pop(identity, None)
        self.discard_picture(identity)
        for sidecar in cache_subtitles.sidecars(video):
            if sidecar.is_file() and not sidecar.is_symlink():
                sidecar.replace(target/sidecar.name)
        self.movie_checks.pop(identity,None)
        self.db['retry'].pop(identity,None)
        self.movie_repairs.add(identity)
        print('Cache quarantined movie',identity,round(duration),'seconds',flush=True)

    def claim(self, identity, session, action, *, resume=False, recover=None, uhd_failed=False):
        with self.lock:
            if action=='complete':
                return self.complete(identity,session)
            if identity not in self.db['items'] or (action in ('pin','start') and not self.owns(identity)):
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
                    if uhd_failed:
                        self.report_native(identity, session, False)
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

    def finish(self, identity, retry=0, *, language=None, waiting_for_space=False):
        with self.lock:
            self.downloads.pop(identity,None)
            self.picture_reservations.pop(identity,None)
            self.episode_started.pop(identity,None)
            waiters = self.db.setdefault('space_waiters', [])
            if waiting_for_space and not self.ready(identity):
                if identity not in waiters:
                    waiters.append(identity)
            elif identity in waiters:
                waiters.remove(identity)
            if self.ready(identity) and identity in self.db.get('urgent', []):
                self.db['urgent'].remove(identity)
            if self.db.get('rebuilding'):
                ordered_set = set(self.ordered())
                if all(self.ready(i) for i in self.db.get('up', []) if i in ordered_set):
                    self.db.pop('rebuilding', None)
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

    def detail(self, identity):
        if caption_stage := self.caption_stages.get(identity):
            return caption_stage
        if identity in self.db.get('space_waiters', ()):
            return 'Waiting for cache space'
        history = self.db.get('dashboard_history', {}).get(identity, ())
        if history:
            message = history[0]['message']
            if message != 'Ready to play' and (abs(self.db['retry'].get(identity, 0)) > self.now()
                                               or message.startswith('Ready with ')):
                return message
        return None

    def sidecar_languages(self, identity):
        video = self.file(identity)
        present = {file.name[len(video.stem)+1:-4] for file in cache_subtitles.sidecars(video)
                   if not file.is_symlink() and file.is_file()}
        return [code for code in cache_subtitles.CODES if code in present] + sorted(present-set(cache_subtitles.CODES))

    def pending_caption(self, identity):
        language = self.db.get('language_versions', {}).get(identity)
        if (not identity.startswith('e-') or not language
                or language[0] != list(self.file_signature(identity) or ())):
            return None
        code = language[1]
        if code in cache_subtitles.CODES:
            caption = cache_subtitles.sidecar(self.file(identity), code)
            if caption.is_symlink() or not caption.is_file():
                return code

    def public(self, *, tv_picture=True, upscale=False, work=None, trakt_ok=True, stages=None):
        with self.lock:
            urgent = set(self.db.get('urgent', ()))
            stage_map = stages if stages is not None else self._stages
            statuses = {}
            for identity, metadata in self.db['items'].items():
                if not self.owns(identity):
                    continue
                status = self.status(identity)
                item = {'status':status,'pinned':identity in self.db['pins'],
                        'prioritized':identity in urgent}
                if status != 'Ready' and stage_map and identity in stage_map:
                    item['stage'] = stage_map[identity]
                if detail := self.detail(identity):
                    item['detail'] = detail
                if native := normalize_language(metadata.get('original_language')):
                    item['original_language'] = native
                item.update(episode_metadata(metadata.get('episodeTitle')))
                if status=='Ready':
                    if code := self.pending_caption(identity):
                        item['pendingCaption'] = code
                    if intro := self.intro(identity):
                        item['intro'] = intro
                    if found := self.quality(identity):
                        item['quality'] = found
                    if tv_picture and self.playback_picture(identity, upscale):
                        native = self.native_picture(identity)
                        item['tvQuality'] = (native[0] if native else self).quality(identity, 'tv_quality')
                        if native:
                            item['nativeUhd'] = True
                    item['subtitles'] = self.sidecar_languages(identity)
                statuses[identity] = item
            films=[]
            for identity in self.db['films']:
                if not self.owns(identity):
                    continue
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
            result = dict(up=self.db['links'].copy(),films=films,watchlistShows=premieres,pins=pins,
                          items=statuses,next=successors,resume=resume,
                          trackPreferences={show: dict(saved) for show, saved
                                            in self.db.get('show_tracks', {}).items()},
                          futureLanguageAfter={show:saved['after'] for show,saved
                                               in self.db.get('future_languages',{}).items()},
                          futureLanguages={show:saved['language'] for show,saved
                                           in self.db.get('future_languages',{}).items()})
            for name, prefix in (('movies', 'm-'), ('episodes', 'e-')):
                result[name] = [{k: self.db['items'][i].get(k)
                                 for k in ('id', 'name', 'art', 'year', 'season', 'episode')}
                                for i, info in statuses.items()
                                if i.startswith(prefix) and info['status']=='Ready']
            if work is not None:
                result['health'] = self.health(work, trakt_ok=trakt_ok)
            return result

    def budget(self, temporary_bytes, outputs, work, extra=0, *, reclaimable=0):
        cached=sum(p.stat().st_size for p in self.media.glob('*.mp4') if not p.is_symlink())
        return (cached + outputs * SOURCE_LIMIT + extra - reclaimable <= CAP
                and shutil.disk_usage(work).free + reclaimable - temporary_bytes >= FREE)

    def download_budget(self, identity, incoming, work, *, picture=False, native=False, allow_eviction=True):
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
                elif (key in self.blends or key in self.quality_repairs
                      or self.replacement(key,signature,self.future_language(key))
                      or (self.peer and self.peer.replacement(key,signature,self.peer.future_language(key)))):
                    growth += max(0,SOURCE_LIMIT-signature[1])
            growth += sum(size for key, size in self.picture_reservations.items()
                          if not picture or key != identity)
            if picture:
                if (not incoming or not self.ready(identity)
                        or (identity in self.live() and (not native or self.picture_file(identity).exists()))):
                    return False
                growth += incoming
            needed = sum(reservations.values())
            if not self.budget(needed,outputs,work,extra=growth):
                if not allow_eviction or picture or not incoming or self.ready(identity):
                    return False
                # Make room for a primary only by retiring known, idle TV copies.
                protected = self.live() | self.downloads.keys() | set(self.db['pins'])
                if self.peer:
                    protected.update(self.peer.db['pins'])
                candidates = {key: row['file'][1] for key, row in self.db.get('pictures', {}).items()
                              if key not in protected
                              and self.signature(self.picture_file(key)) == tuple(row['file'])}
                # Large source probes can fall back to a smaller download.
                # Leave every copy intact if even a full eviction cannot fit.
                if not candidates or not self.budget(needed, outputs, work, extra=growth,
                                                     reclaimable=sum(candidates.values())):
                    return False
                for key in candidates:
                    self.discard_picture(key)
                    if self.budget(needed,outputs,work,extra=growth):
                        break
                else:
                    return False
            if incoming:
                self.downloads[identity] = incoming
                if picture:
                    self.picture_reservations[identity] = incoming
            return True
