"""Check public episode listings. Publish source names, never stream locators."""

import concurrent.futures
import ipaddress
import json
import re
import subprocess
from urllib.parse import quote, urlsplit


TOASTFLIX = 'https://toastflix.stremio-italia.eu'
TORRENTIO = 'https://torrentio.strem.fun'
IMDB = re.compile(r'tt[0-9]{7,10}')
FILTERS = re.compile(r'providers=[a-z0-9._,-]{1,260}\|language=[a-z,]{2,30}', re.I)


def torrentio_endpoint(config, languages=None):
    if not isinstance(config, dict):
        return None
    filters = config.get('torrentioFilters')
    if not isinstance(filters, str) or not FILTERS.fullmatch(filters):
        return None
    if not all(re.fullmatch(r'[a-z0-9._-]{1,28}', p, re.I)
               for p in filters.split('|')[0].removeprefix('providers=').split(',')):
        return None
    if languages:
        if not set(languages).issubset({'italian','english'}):
            return None
        filters=filters.split('|')[0]+'|language='+','.join(languages)
    return TORRENTIO + '/' + quote(filters, safe='=,')


def fetch_listing(endpoint, video, kind='series', attempts=2):
    """Return the catalog's streams, or None when the catalog did not answer validly.

    An empty list means the catalog answered and has no streams. A transient
    failure is retried once so a single timeout does not look like no source.
    """
    seconds = 9 if endpoint == TOASTFLIX else 6
    for _ in range(attempts):
        try:
            raw = subprocess.check_output(
                ['/usr/bin/curl', '-q', '-fsS', '--proto', '=https',
                 '--max-time', str(seconds), '--max-filesize', '4000000',
                 endpoint + '/stream/' + kind + '/' + video + '.json'],
                timeout=seconds+1, stderr=subprocess.DEVNULL,
            )
            data = json.loads(raw)
            if isinstance(data, dict) and isinstance(data.get('streams'), list):
                return data['streams']
        except (OSError, ValueError, subprocess.SubprocessError):
            pass
    return None


def fetch(endpoint, video, kind='series'):
    return fetch_listing(endpoint, video, kind, attempts=1) or []


def public_https(value):
    if not isinstance(value, str):
        return False
    try:
        url = urlsplit(value)
        host = url.hostname
        if url.scheme != 'https' or not host or url.username or url.password:
            return False
        try:
            return ipaddress.ip_address(host).is_global
        except ValueError:
            return '.' in host and not host.endswith(('.local', '.localhost', '.internal'))
    except ValueError:
        return False


def episode_match(stream, season, episode, source):
    if not isinstance(stream, dict):
        return False
    hints = stream.get('behaviorHints')
    hints = hints if isinstance(hints, dict) else {}
    pattern = re.compile(
        rf'(?i)(?<![a-z0-9])(?:s0*{season}[ ._-]*ep?0*{episode}|0*{season}x0*{episode})(?![0-9])'
    )
    labels = [hints.get('filename'), stream.get('title'), stream.get('description')]
    if not any(pattern.search(label[:1000]) for label in labels if isinstance(label, str)):
        return False
    if source == 'toastflix':
        # ToastFlix returns external links even for nonexistent episodes.
        # A direct HTTPS entry identifies a listing. Native playback remains unverified.
        return public_https(stream.get('url'))
    info_hash = stream.get('infoHash')
    index = stream.get('fileIdx')
    return (isinstance(info_hash, str) and bool(re.fullmatch(r'[a-f0-9]{40}', info_hash, re.I))
            and type(index) is int and index >= 0)


def episode_source_alias(item):
    """Translate known catalog numbering differences for cache source lookup."""
    if item['kind'] != 'series':
        return None
    imdb, season, episode = (item[key] for key in ('imdb', 'season', 'episode'))
    if imdb == 'tt32766897' and season == 1 and 13 <= episode <= 36:
        # Ranma counts continuously in Trakt and resets after each 12-episode season.
        source_season, offset = divmod(episode - 1, 12)
        return dict(item, season=source_season + 1, episode=offset + 1)
    if imdb == 'tt6150576' and season == 3 and 1 <= episode <= 10:
        # Tokyo Stories S3 is S6 of the original Midnight Diner catalog.
        return dict(item, imdb='tt1882928', season=6)
    return None


def lookup(row, torrentio):
    imdb, season, episode = (row.get(k) for k in ('imdb', 'season', 'episode'))
    if (not isinstance(imdb, str) or not IMDB.fullmatch(imdb) or
            type(season) is not int or not 1 <= season < 1000 or
            type(episode) is not int or not 1 <= episode < 10000):
        return None
    for source, endpoint in [('toastflix', TOASTFLIX), ('stremio', torrentio)]:
        if endpoint and any(episode_match(s, season, episode, source)
                            for s in fetch(endpoint, f'{imdb}:{season}:{episode}')):
            return source
    return None


def add_sources(queue, releases, config):
    """Keep resume and episode links. Add matches for aired Trakt candidates only."""
    existing = {row.get('slug') for row in queue}
    existing_names = {row['name'].strip().casefold() for row in queue}
    recent = [
        row for row in queue
        if row.get('fresh') and not row.get('provider') and not row.get('target')
    ]
    additions = [
        dict(name=show['title'], slug=show['ids']['slug'], imdb=show['ids'].get('imdb'), **episode)
        for show, episode in releases
        if show['ids']['slug'] not in existing and 0 < len(show['title']) <= 110
        and show['title'].strip().casefold() not in existing_names
    ]
    candidates = (recent + additions)[:12]
    torrentio = torrentio_endpoint(config)
    with concurrent.futures.ThreadPoolExecutor(max_workers=4) as executor:
        matches = executor.map(lambda row: lookup(row, torrentio), candidates)
        for row, source in zip(candidates, matches):
            if source:
                row['watchSource'] = source
                if row in additions and len(queue) < 12:
                    queue.append(row)
