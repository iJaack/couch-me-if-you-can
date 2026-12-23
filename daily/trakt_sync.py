"""Household activity for paired clients. Trakt credentials stay on the Mini."""
from datetime import datetime, timezone
import hashlib
import re
import threading
import time
from urllib.parse import urlencode

import cache_policy as policy
import discover
from local_settings import setting
import trakt_api


KEY = re.compile(r'(?:[ms]-[1-9]\d{0,11}|e-[1-9]\d{0,11}-[1-9]\d{0,2}-[1-9]\d{0,3})', re.ASCII)
IMDB = re.compile(r'(movie|show)-(tt[0-9]{7,10})')
SOURCES = ('iPhone', 'TV')
LIMIT = 250
PLAYBACK = ('start', 'pause', 'position')
ACTIONS = (*PLAYBACK, 'finish', 'watch', 'remove', 'save', 'unsave', 'rate', 'unrate')


def family(key):
    return 's-' + key.split('-')[1] if key.startswith('e-') else key


def clean_card(row):
    """Identifiers are provider IDs, never a title match or a row index."""
    item = row.get('movie') or row.get('show') or {}
    kind = 'movie' if row.get('movie') else 'show'
    ids = item.get('ids') or {}
    trakt = ids.get('trakt')
    if type(trakt) != int or not isinstance(item.get('title'), str):
        raise ValueError('Missing Trakt identity')
    key = kind[0] + '-' + str(trakt)
    episode = row.get('episode')
    if episode:
        key = f"e-{trakt}-{episode['season']}-{episode['number']}"
    if not KEY.fullmatch(key):
        raise ValueError('Invalid identity')
    card = dict(id=key, name=item['title'][:110], type=kind, status='Unavailable',
                synopsis=(item.get('overview') or '')[:600], trakt=trakt,
                poster=discover.trakt_art(item, kind, 'poster'))
    if type(ids.get('tmdb')) is int:
        card['tmdb'] = ids['tmdb']
    if episode:
        card.update(season=episode['season'], episode=episode['number'])
    if type(item.get('year')) == int:
        card['year'] = item['year']
    if re.fullmatch('tt[0-9]{7,10}', ids.get('imdb') or ''):
        card['imdb'] = ids['imdb']
    score = (episode or item).get('rating')
    if type(score) in (float, int) and 0 < score <= 10:
        card['score'] = round(score, 1)
    if 'watched_at' in row:
        if type(row.get('id')) != int or row['id'] <= 0:
            raise ValueError('Missing play identifier')
        card.update(historyId=str(row['id']), watchedAt=trakt_api.stamp(row['watched_at']))
    if type(row.get('rating')) == int and 1 <= row['rating'] <= 10:
        card['rating'] = row['rating']
    return card


def resolve(get, key):
    parts = key.split('-')
    kind = dict(m='movie', s='show', e='episode')[parts[0]]
    ident = int(parts[1])
    if kind == 'episode':
        season, number = map(int, parts[2:])
        episode = get(f'/shows/{ident}/seasons/{season}/episodes/{number}')
        ident = episode['ids']['trakt']
        if (type(ident) != int or ident <= 0 or
                trakt_api.number(episode) != (season, number)):
            raise ValueError('Episode mismatch')
    return kind, ident


def post_action(get, entry):
    key, op = entry['key'], entry['op']
    when = entry['at']
    if op == 'remove':
        result = get('/sync/history/remove', {'ids': [int(entry['historyId'])]})
        if not (sum(result.get('deleted', {}).values()) == 1 or
                int(entry['historyId']) in (result.get('not_found') or {}).get('ids', [])):
            raise trakt_api.Unavailable('Play removal unconfirmed')
        return
    kind, ident = resolve(get, key)
    title = {'ids': {'trakt': ident}}
    group = kind + 's'
    if op in ('start', 'pause'):
        percent = min(99.99, round(100 * entry['position'] / entry['duration'], 3))
        # Never use /stop for an interruption. At 80% Trakt turns it into a play.
        if op == 'pause' and percent < 1:
            return
        response = get('/scrobble/' + op, {kind: title, 'progress': percent})
        if response.get('action') != op:
            raise trakt_api.Unavailable('Activity unconfirmed')
        return
    if op in ('watch', 'finish'):
        def iso(t):
            return datetime.fromtimestamp(t, timezone.utc).isoformat().replace('+00:00', 'Z')
        query = urlencode(dict(start_at=iso(when - 1), end_at=iso(when + 1), limit=100))
        plays = get(f'/sync/history/{group}/{ident}?{query}')
        if not isinstance(plays, list) or len(plays) >= 100:
            raise trakt_api.Unavailable('History incomplete')
        if any(p[kind]['ids']['trakt'] == ident and
               int(trakt_api.stamp(p['watched_at'])) == int(when) for p in plays):
            return
        title['watched_at'] = iso(when)
        route = 'history'
    elif op in ('save', 'unsave'):
        route = 'watchlist' if op == 'save' else 'watchlist/remove'
    else:
        route = 'ratings' if op == 'rate' else 'ratings/remove'
        if op == 'rate':
            title['rating'] = entry['rating']
    reply = get('/sync/' + route, {group: [title]})
    if route.endswith('/remove'):
        # Desired membership may already have been removed on another device.
        if not isinstance(reply.get('deleted'), dict):
            raise trakt_api.Unavailable('Unconfirmed removal')
    elif not any(reply.get(state, {}).get(group) == 1 for state in ('added', 'updated', 'existing')):
        raise trakt_api.Unavailable('Unconfirmed change')


class Activity:
    """Single writer with a durable inbox, scoped to the verified Trakt user."""
    def __init__(self, service, *, alexa=False):
        self.alexa = alexa
        self.service = service
        self.path = service.directory / ('alexa-activity-v1.json' if alexa else 'activity-v1.json')
        self.lock = threading.RLock()
        self.wake = threading.Event()
        self.db = policy.load(self.path, {})
        self.available = False
        self.requested = True
        self.expected = (trakt_api.expected_username(True) if self.alexa else setting('trakt_username')).casefold()
        self.owner = hashlib.sha256(self.expected.encode()).hexdigest()[:24] if self.expected else ''
        if self.db.get('owner') != self.owner:
            self.db = {}
        self.last = 0

    def persist(self):
        policy.save(self.path, self.db)

    def request(self):
        self.requested = True
        self.wake.set()

    def snapshot(self):
        with self.lock:
            data = self.db
            result = {k: data.get(k, []) for k in ('watchlist', 'history', 'ratings', 'recommendations')}
            pending = data.get('accepted', []) + data.get('queue', [])
            result.update(account=data.get('account', ''), available=self.available,
                          aliases=data.get('aliases', {}), unmatched=list(data.get('unmatched', {})), pending=len(pending),
                          updated=data.get('updated', 0), progress={},
                          changes=[dict(q, account=data['account']) for q in pending if q['op'] not in PLAYBACK])
            if not result['account']:
                return result
            with self.service.state.lock:
                for key, entry in self.service.state.db.get('resume', {}).items():
                    if 'point' in entry:
                        result['progress'][key] = dict(entry['point'] or {},
                            at=entry.get('at', 0), source=entry.get('source', 'TV'))
            for key, point in data.get('external', {}).items():
                local = result['progress'].get(key)
                if local is None or (local['at'] and point['at'] > local['at'] + 30):
                    result['progress'][key] = point
            return result

    def shared_resume(self, target=None):
        # Both the Home card and the player's start reply use this same selection.
        # Keep a null point for completed items to suppress older local positions.
        progress = self.snapshot()['progress']
        return {key: (dict(position=point['position'], duration=point['duration'])
                      if 'position' in point else None)
                for key, point in progress.items() if not target or target == key}

    def accept(self, data):
        if not isinstance(data, dict):
            raise ValueError('Invalid request')
        with self.lock:
            account = self.db.get('account')
            if not account or data.get('account') != account:
                return dict(ok=False, reason='account')
            if data.get('op') == 'retry':
                self.request()
                return dict(ok=True)
            op, key, request = (data.get(k) for k in ('op', 'key', 'request'))
            if (not isinstance(key, str) or not (KEY.fullmatch(key) or IMDB.fullmatch(key))
                    or op not in ACTIONS or not isinstance(request, str)
                    or not re.fullmatch('[a-zA-Z0-9-]{12,90}', request)):
                raise ValueError('Invalid event')
            if request in self.db.get('receipts', []):
                return dict(ok=True)
            now = time.time()
            at = data.get('at', now)
            if type(at) not in (int, float) or not 1 <= at <= now + 300:
                raise ValueError('Invalid date')
            if op in ('save', 'unsave'):
                key = family(key)
            if op in ('watch', 'finish', *PLAYBACK) and not policy.ID.fullmatch(key):
                raise ValueError('Specify an exact episode or movie')
            entry = dict(op=op, key=key, request=request, at=at)
            if op == 'remove':
                play = data.get('historyId')
                if not any(play and c.get('historyId') == play and c['id'] == key
                           for c in self.db.get('history', [])):
                    return dict(ok=False, reason='play')
                entry['historyId'] = play
            if op == 'rate':
                if type(data.get('rating')) != int or not 1 <= data['rating'] <= 10:
                    raise ValueError('Invalid score')
                entry['rating'] = data['rating']
            queue = self.db.setdefault('queue', [])
            if len(queue) >= 500:
                return dict(ok=False, reason='busy')
            if op in PLAYBACK or op == 'finish':
                if not self.checkpoint(data, entry):
                    return dict(ok=False, reason='conflict')
                if op in ('start', 'pause', 'finish'):
                    queue[:] = [q for q in queue if q['key'] != key or q['op'] not in PLAYBACK]
            if op != 'position':
                queue.append(entry)
            self.db['receipts'] = (self.db.get('receipts', []) + [request])[-3000:]
            self.persist()
            if op != 'position':
                self.wake.set()
            return dict(ok=True)

    def checkpoint(self, data, entry):
        state = self.service.state
        key, at, op = entry['key'], entry['at'], entry['op']
        if data.get('source') not in SOURCES:
            raise ValueError('Invalid device')
        position, duration = data.get('position'), data.get('duration')
        if op != 'finish':
            if (type(position) not in (float, int) or type(duration) not in (float, int)
                    or not 0 <= position < duration <= 86400):
                raise ValueError('Invalid position')
            entry.update(position=position, duration=duration)
        with state.lock:
            current = state.db.setdefault('resume', {}).setdefault(key, {})
            if data['source'] != 'iPhone':
                # webOS checkpoints already use a session and step fence.
                return current.get('session') == data.get('session') and bool(data.get('session'))
            base = data.get('base', 0)
            if type(base) not in (int, float) or not 0 <= base <= time.time() + 300:
                raise ValueError('Invalid baseline')
            shared = self.snapshot()['progress'].get(key, current)
            if shared.get('at', 0) > at or (data.get('offline') and
                    shared.get('at', 0) > base and shared.get('source') != 'iPhone'):
                return False
            point = current.get('point')
            if op != 'finish' and point and abs(point['duration'] - duration) > 2 and not data.get('replace'):
                return False
            if op == 'start' and position < .25:
                return True
            current.update(point=None if op == 'finish' or position < .25 else
                           dict(position=position, duration=duration), source='iPhone',
                           at=at, session=entry['request'], finished=op == 'finish', step=0)
            state.persist()
            return True


    def verified_reader(self):
        get = self.service.reader()
        user = get('/users/settings')['user']
        if (not self.expected or user['username'].casefold() != self.expected or
                (trakt_api.expected_username(True) if self.alexa else setting('trakt_username')).casefold() != self.expected):
            raise trakt_api.Unavailable('Reconnect the original account')
        identity = (user.get('ids') or {}).get('uuid') or self.expected
        account = hashlib.sha256((self.owner + '/' + identity).encode()).hexdigest()[:32]
        with self.lock:
            if self.db.get('account', account) != account:
                raise trakt_api.Unavailable('Different account')
            self.db.update(owner=self.owner, account=account)
        return get

    def refresh(self, get):
        def cards(path, limit=LIMIT):
            rows = []
            for p in range(1, 41):
                batch = get(f'/sync/{path}?extended=full,images&limit=100&page={p}')
                if not isinstance(batch, list):
                    raise trakt_api.Unavailable('Invalid activity')
                for item in batch:
                    if not (item.get('movie') or item.get('show')) or item.get('season') or (
                            item.get('episode') and item['episode'].get('season') == 0):
                        continue
                    rows.append(clean_card(item))
                if len(batch) < 100 or len(rows) >= limit:
                    return rows[:limit]
            raise trakt_api.Unavailable('Incomplete activity')
        watchlist = cards('watchlist/movies', 4000) + cards('watchlist/shows', 4000)
        history = cards('history')
        ratings = cards('ratings/movies') + cards('ratings/shows') + cards('ratings/episodes')
        recommendations = []
        try:
            for kind in ('movie', 'show'):
                for row in get(f'/recommendations/{kind}s?limit=12&extended=full,images&ignore_watchlisted=true'):
                    recommendations.append(clean_card({kind: row}))
        except (trakt_api.Unavailable, OSError, TypeError, ValueError):
            recommendations = self.db.get('recommendations', [])
        external = {}
        for row in get('/sync/playback?limit=100&extended=full'):
            if not (row.get('movie') or row.get('episode')):
                continue
            card = clean_card(row)
            target = row.get('movie') or row['episode']
            minutes = target.get('runtime')
            if not minutes or not 0 < row.get('progress', 0) < 100:
                continue
            at = trakt_api.stamp(row['paused_at'])
            if any(h['id'] == card['id'] and h.get('watchedAt', 0) >= at for h in history):
                continue
            external.setdefault(card['id'], dict(position=minutes * .6 * row['progress'],
                duration=minutes * 60, at=at, source='Trakt'))
        with self.lock:
            self.db['accepted'] = []
            aliases = self.db.setdefault('aliases', {})
            for row in watchlist + history + ratings + recommendations:
                if row.get('imdb'):
                    aliases[row['type'] + '-' + row['imdb']] = family(row['id'])
            self.db.update(watchlist=watchlist, history=history, ratings=ratings,
                           updated=time.time(), external=external, recommendations=recommendations)
            self.persist()
            self.last = time.monotonic()

    def flush(self):
        get = self.verified_reader()
        refresh = self.requested or bool(self.db.get('accepted')) or time.monotonic() - self.last >= 180
        self.requested = False
        while not self.service.stop.is_set():
            with self.lock:
                queue = self.db.get('queue', [])
                if not queue:
                    break
                entry = dict(queue[0])
            old_key = entry['key']
            match = IMDB.fullmatch(old_key)
            if match:
                kind, imdb = match.groups()
                rows = get(f'/search/imdb/{imdb}?type={kind}')
                hits = {clean_card(r)['id'] for r in rows if r.get('type') == kind and
                        r[kind]['ids'].get('imdb') == imdb}
                if len(hits) != 1:
                    with self.lock:
                        self.db.setdefault('unmatched', {})[old_key] = True
                        self.db['queue'] = [q for q in self.db['queue'] if q['request'] != entry['request']]
                        self.persist()
                    continue
                entry['key'] = hits.pop()
                with self.lock:
                    self.db.setdefault('aliases', {})[old_key] = entry['key']
                    self.db.get('unmatched', {}).pop(old_key, None)
            expired = entry['op'] in ('start', 'pause') and time.time() - entry['at'] > 180
            if not expired:
                post_action(get, entry)
            if entry['op'] not in PLAYBACK:
                refresh = True
                self.service.condition.set()
                if entry['op'] in ('watch', 'finish', 'remove'):
                    self.service.home()
            with self.lock:
                if entry['op'] not in PLAYBACK:
                    # Preserve the optimistic edit until the matching read completes,
                    # without replaying a confirmed write if a refresh fails.
                    self.db.setdefault('accepted', []).append(entry)
                self.db['queue'] = [q for q in self.db['queue'] if q['request'] != entry['request']]
                self.persist()
            if self.service.stop.wait(1.05):
                return
        if refresh:
            self.refresh(get)
        self.available = True

    def run(self):
        wait = 0
        while not self.service.stop.is_set():
            self.wake.wait(wait)
            self.wake.clear()
            if self.service.stop.is_set():
                return
            try:
                self.flush()
                wait = 180
            except Exception as error:
                # The last complete snapshot and unacknowledged inbox survive outages.
                self.available = False
                self.requested = True
                print('Trakt sync deferred', type(error).__name__, flush=True)
                wait = 60
