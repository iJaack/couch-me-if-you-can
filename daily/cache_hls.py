"""Stage finite HLS playlists for FFmpeg without giving it remote URLs."""

from concurrent.futures import FIRST_COMPLETED, ThreadPoolExecutor, wait
from contextlib import contextmanager
import http.client
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
import ipaddress
import re
import secrets
import socket
import ssl
import threading
import time
from urllib.parse import urljoin, urlsplit

from stremio_sources import public_https


MAX_PLAYLIST = 2_000_000
MAX_RESOURCES = 20_000
TIMEOUT = 15
DOWNLOAD_WORKERS = 16
USER_AGENT = ('Mozilla/5.0 (Macintosh; Intel Mac OS X 10_15_7) AppleWebKit/537.36 '
              'Chrome/131.0.0.0 Safari/537.36 Stremio/4.4.168')
URI = re.compile(r'(?<=[,:])\s*URI\s*=\s*"([^"]+)"')
SUBTITLE_GROUP = re.compile(r',\s*(?:SUBTITLES|CLOSED-CAPTIONS)=(?:"[^"]*"|[^,]+)')
# Pass only tags understood by this relay. URI-bearing extensions need explicit handling.
PLAYLIST_TAGS = frozenset({
    '#EXTM3U', '#EXTINF', '#EXT-X-BYTERANGE', '#EXT-X-DISCONTINUITY',
    '#EXT-X-DISCONTINUITY-SEQUENCE', '#EXT-X-ENDLIST', '#EXT-X-INDEPENDENT-SEGMENTS',
    '#EXT-X-KEY', '#EXT-X-MAP', '#EXT-X-MEDIA', '#EXT-X-MEDIA-SEQUENCE',
    '#EXT-X-PLAYLIST-TYPE', '#EXT-X-PROGRAM-DATE-TIME', '#EXT-X-SESSION-KEY',
    '#EXT-X-START', '#EXT-X-STREAM-INF', '#EXT-X-TARGETDURATION', '#EXT-X-VERSION',
})


def public_target(url):
    if not public_https(url) or re.search(r'[\x00-\x20\x7f\\]', url):
        raise ValueError('Expected public HTTPS')
    parsed = urlsplit(url)
    if not re.fullmatch(r'[a-z0-9.-]+', parsed.hostname) or parsed.port not in (443, None):
        raise ValueError('Unsupported HTTPS destination')
    return parsed


def public_address(host):
    records = socket.getaddrinfo(host, 443, socket.AF_INET, socket.SOCK_STREAM)
    for record in records:
        address = ipaddress.ip_address(record[4][0])
        if address.is_global and not address.is_multicast:
            return str(address)
    raise ValueError('No public address')


def playback_headers(headers):
    return {key: value for key, value in (headers.items() if isinstance(headers, dict) else ())
            if key.lower() in ('user-agent', 'referer', 'origin') and isinstance(value, str)
            and re.fullmatch(r'[ -~]{1,2048}', value)}


class PinnedHTTPS(http.client.HTTPSConnection):
    def __init__(self, host, address, context):
        super().__init__(host, timeout=TIMEOUT, context=context)
        self.address = address
        self.tls = context

    def connect(self):
        connection = socket.create_connection((self.address, 443), self.timeout)
        try:
            self.sock = self.tls.wrap_socket(connection, server_hostname=self.host)
        except OSError:
            connection.close()
            raise


def attributes(line):
    return {key: quoted or bare for key, quoted, bare in
            re.findall(r'(?:[:,])\s*([A-Z-]+)=(?:"([^"]*)"|([^,]*))', line)}


class PlaylistRelay:
    def __init__(self, headers, byte_limit, languages=None, preferred_language=None, *,
                 duration=None, target_mbps=None, prefer_hd=False, native_uhd=False):
        self.headers = {key.lower(): value for key, value in playback_headers(headers).items()}
        self.headers.setdefault('user-agent', USER_AGENT)
        self.headers['accept'] = '*/*'
        self.byte_limit = byte_limit
        self.tls = ssl.create_default_context()
        self.token = secrets.token_urlsafe(18)
        self.paths = {}
        self.resources = {}
        self.addresses = {}
        self.lock = threading.Lock()
        self.received = 0
        self.failed = threading.Event()
        self.closed = threading.Event()
        self.languages = languages
        self.preferred_language = preferred_language
        self.duration = duration
        self.target_rate = (target_mbps or 50) * 1_000_000
        self.can_halve = target_mbps is not None
        self.prefer_hd = prefer_hd
        self.native_uhd = native_uhd

    def register(self, url, playlist=False):
        parsed = public_target(url)
        resource = url, playlist
        with self.lock:
            if resource not in self.resources:
                if len(self.paths) >= MAX_RESOURCES:
                    raise ValueError('Too many HLS resources')
                extension = 'm3u8' if playlist else parsed.path.rsplit('/', 1)[-1].rpartition('.')[-1]
                suffix = extension if re.fullmatch(r'[a-zA-Z0-9]{1,8}', extension) else 'ts'
                path = f'/{self.token}/{len(self.paths)}.{suffix}'
                self.paths[path] = resource
                self.resources[resource] = path
            return self.resources[resource]

    def rewrite(self, data, url):
        lines = [line.strip() for line in data.decode('utf-8-sig').splitlines() if line.strip()]
        if not lines or lines[0].strip() != '#EXTM3U':
            raise ValueError('Invalid HLS playlist')
        master = any(line.startswith('#EXT-X-STREAM-INF:') for line in lines)
        if master and self.languages is not None:
            lines = self.select_variant(lines)
        if not master and not any(line.strip() == '#EXT-X-ENDLIST' for line in lines):
            raise ValueError('Expected a finite HLS playlist')
        result = []
        for line in lines:
            line = line.strip()
            if not line:
                continue
            if line.startswith('#'):
                tag = line.partition(':')[0]
                if tag in PLAYLIST_TAGS:
                    # The cache extracts and verifies its own captions after the remux.
                    if tag == '#EXT-X-MEDIA' and re.search(
                            r'(?:[:,])\s*TYPE=(?:SUBTITLES|CLOSED-CAPTIONS)(?:,|$)', line):
                        continue
                    if tag == '#EXT-X-STREAM-INF':
                        line = SUBTITLE_GROUP.sub('', line)
                    line = URI.sub(lambda match: 'URI="' + self.register(
                        urljoin(url, match[1]), tag == '#EXT-X-MEDIA') + '"', line)
                    for target in re.findall(r'(?<=[,:])\s*URI\s*=\s*([^,]*)', line):
                        if not target.startswith(f'"/{self.token}/'):
                            raise ValueError('Invalid HLS URI attribute')
                    result.append(line)
            else:
                result.append(self.register(urljoin(url, line), master))
        return ('\n'.join(result) + '\n').encode()

    def select_variant(self, lines):
        groups = {}
        preferred = set()
        for line in lines:
            if line.startswith('#EXT-X-MEDIA:'):
                attr = attributes(line)
                if attr.get('TYPE') == 'AUDIO' and attr.get('GROUP-ID'):
                    group = attr['GROUP-ID']
                    groups.setdefault(group, []).append((line, attr))
                    language = re.split(r'[-_]', attr.get('LANGUAGE', '').lower(), maxsplit=1)[0]
                    if self.preferred_language and self.languages.get(language) == self.preferred_language:
                        preferred.add(group)

        # A master can begin with the lowest rendition, or a Dolby Vision
        # layer. Pick one video and only the audio group it actually declares.
        candidates = []
        for index, line in enumerate(lines[:-1]):
            if not line.startswith('#EXT-X-STREAM-INF:') or lines[index+1].startswith('#'):
                continue
            attr = attributes(line)
            codecs = attr.get('CODECS', '').lower()
            hevc = 'hvc1' in codecs or 'hev1' in codecs
            pq = attr.get('VIDEO-RANGE') == 'PQ'
            if (any(tag in codecs for tag in ('dvh1','dvhe','dva1','dvav'))
                    or (codecs and not hevc and 'avc1' not in codecs)
                    or attr.get('VIDEO-RANGE', 'SDR') not in ('SDR','PQ') or (pq and not hevc)):
                continue
            try:
                w, h = map(int, attr.get('RESOLUTION', '0x0').split('x'))
                fps = float(attr.get('FRAME-RATE', 0))
                peak = int(attr.get('BANDWIDTH', 0))
                rate = int(attr.get('AVERAGE-BANDWIDTH', peak))
            except ValueError:
                continue
            half_rate = (self.can_halve and hevc and (w > 1920 or h > 1080)
                         and min(abs(fps - 120), abs(fps - 120000 / 1001)) < .01)
            if not (0 <= w <= 3840 and 0 <= h <= 2160 and (0 <= fps <= 60 or half_rate)
                    and 0 <= rate <= peak <= 50_000_000):
                continue
            if self.duration and rate * self.duration > self.byte_limit * 8 * .95:
                continue
            if self.native_uhd and (not hevc or half_rate or max(w / 3840, h / 2160) < .98):
                continue
            group = attr.get('AUDIO')
            # At equal resolution and range prefer a rendition we can
            # remux directly. Preserve the advertised video quality when
            # audio groups vary only by their audio codec.
            hd = (0 < w <= 1920 and 0 < h <= 1080) if self.prefer_hd else False
            rank = (group in preferred, hd, w*h, pq, hevc, not half_rate, rate <= self.target_rate,
                    'mp4a' in codecs, fps, rate if w*h else 0)
            candidates.append((rank, index, group))
        if not candidates:
            raise ValueError('No compatible HLS variant within the cache limit')
        _, index, group = max(candidates, key=lambda row: row[0])
        variant, video = lines[index:index+2]
        audio = groups.get(group, [])
        audio.sort(key=lambda entry: (bool(re.search(
            r'commentary|audio description|descrizione audio', entry[1].get('NAME', ''), re.I)),
            entry[1].get('DEFAULT') != 'YES'))
        selected = {}
        for line, attr in audio:
            language = re.split(r'[-_]', attr.get('LANGUAGE', '').lower(), maxsplit=1)[0]
            if language in self.languages:
                selected.setdefault(self.languages[language], line)
        if self.preferred_language in selected:
            tracks = [selected[self.preferred_language]]
        else:
            tracks = list(selected.values()) or [line for line, _ in audio[:1]]
        metadata = [line for line in lines if line.startswith((
            '#EXT-X-VERSION:', '#EXT-X-INDEPENDENT-SEGMENTS', '#EXT-X-SESSION-KEY:'))]
        return ['#EXTM3U', *metadata, *tracks, variant, video]

    def playlist_bytes(self, response):
        data = response.read(MAX_PLAYLIST + 1)
        self.count(len(data))
        if len(data) > MAX_PLAYLIST:
            raise ValueError('HLS playlist too large')
        if response.status == 206 and response.getheader('Content-Range') != (
                f'bytes 0-{len(data)-1}/{len(data)}'):
            raise ValueError('Partial HLS playlist')
        return data

    def read_playlist(self, response, url):
        data = self.playlist_bytes(response)
        if self.languages is not None and not self.duration and b'#EXT-X-STREAM-INF:' in data:
            # Episodes often lack a runtime. Read one child manifest before
            # staging any segments so selection can account for its length.
            lines = [s.strip() for s in data.decode('utf-8-sig').splitlines() if s.strip()]
            child = self.select_variant(lines)[-1]
            with self.open(urljoin(url, child), 'bytes=0-') as (response, _):
                media = self.playlist_bytes(response)
            if b'#EXT-X-ENDLIST' in media:
                self.duration = sum(float(x) for x in re.findall(
                    rb'(?m)^#EXTINF:([0-9]+(?:\.[0-9]+)?)(?:,|\s|$)', media))
        return self.rewrite(data, url)

    def stage(self, url, directory, stopped):
        """Return a local playlist, or None when HLS needs byte-range streaming."""
        master = self.register(url, playlist=True)
        visited = set()
        pending = [master]
        prefix = f'/{self.token}/'.encode()
        while pending:
            for path in pending:
                if stopped():
                    raise OSError('HLS stopped')
                with self.open(self.paths[path][0], 'bytes=0-') as (response, final_url):
                    data = self.read_playlist(response, final_url)
                if b'#EXT-X-BYTERANGE:' in data or b'BYTERANGE=' in data:
                    return None
                (directory / path.rsplit('/', 1)[-1]).write_bytes(data.replace(prefix, b''))
            visited.update(pending)
            pending = [path for path, (_, playlist) in self.paths.items()
                       if playlist and path not in visited]

        def download(path):
            target = directory / path.rsplit('/', 1)[-1]
            url = self.paths[path][0]
            for attempt in range(3):
                if self.closed.is_set():
                    raise OSError('HLS stopped')
                try:
                    with self.open(url, '') as (response, _):
                        if response.status != 200:
                            raise ValueError('Expected a complete HLS resource')
                        expected = response.length
                        if expected is not None and expected > self.byte_limit:
                            raise ValueError('HLS resource too large')
                        received = 0
                        with target.open('wb') as out:
                            while chunk := response.read(64 * 1024):
                                if self.closed.is_set():
                                    raise OSError('HLS stopped')
                                self.count(len(chunk))
                                out.write(chunk)
                                received += len(chunk)
                        if not received or (expected is not None and received != expected):
                            raise OSError('Incomplete HLS resource')
                    return
                except (TimeoutError, ConnectionResetError, http.client.IncompleteRead):
                    if attempt == 2:
                        raise
                    time.sleep(.5 * (attempt + 1))

        resources = [path for path, (_, playlist) in self.paths.items() if not playlist]
        with ThreadPoolExecutor(max_workers=DOWNLOAD_WORKERS) as pool:
            try:
                jobs = {pool.submit(download, path) for path in resources}
                while jobs:
                    if stopped():
                        raise OSError('HLS stopped')
                    done, jobs = wait(jobs, timeout=.4, return_when=FIRST_COMPLETED)
                    for job in done:
                        job.result()
            except BaseException:
                self.closed.set()
                pool.shutdown(cancel_futures=True)
                raise
        return directory / master.rsplit('/', 1)[-1]

    @contextmanager
    def open(self, url, byte_range):
        for _ in range(5):
            if self.closed.is_set():
                raise OSError('HLS relay closed')
            parsed = public_target(url)
            host = parsed.hostname
            address = self.addresses.get(host)
            if not address:
                address = self.addresses[host] = public_address(host)
            path = parsed.path or '/'
            if parsed.query:
                path += '?' + parsed.query
            headers = dict(self.headers)
            if byte_range:
                headers['Range'] = byte_range
            connection, response = self.request(host, address, path, headers)
            try:
                with response:
                    if response.status in (301, 302, 303, 307, 308):
                        location = response.getheader('Location')
                        if not location:
                            raise ValueError('Missing HLS redirect target')
                        url = urljoin(url, location)
                        continue
                    if response.status not in (200, 206):
                        raise OSError(f'HLS upstream HTTP {response.status}')
                    yield response, url
                    return
            finally:
                connection.close()
        raise ValueError('Too many HLS redirects')

    def request(self, host, address, path, headers):
        # A CDN can time out before headers without invalidating the rest of the film.
        for attempt in range(2):
            connection = PinnedHTTPS(host, address, self.tls)
            try:
                connection.request('GET', path, headers=headers)
                return connection, connection.getresponse()
            except (TimeoutError, ConnectionResetError):
                connection.close()
                if attempt or self.closed.is_set():
                    raise
            except (OSError, ValueError, http.client.HTTPException):
                connection.close()
                raise

    def count(self, size):
        with self.lock:
            self.received += size
            if self.received > self.byte_limit:
                raise ValueError('HLS source too large')

    def serve(self, client):
        resource = self.paths.get(client.path)
        if resource is None:
            client.send_error(404)
            return
        url, playlist = resource
        byte_range = client.headers.get('Range', '')
        if playlist:
            byte_range = 'bytes=0-'
        elif not re.fullmatch(r'bytes=[0-9]+-[0-9]*', byte_range):
            byte_range = ''
        started = False
        try:
            with self.open(url, byte_range) as (response, final_url):
                if playlist:
                    data = self.read_playlist(response, final_url)
                    client.send_response(200)
                    client.send_header('Content-Type', 'application/vnd.apple.mpegurl')
                    client.send_header('Content-Length', str(len(data)))
                    client.end_headers()
                    started = True
                    self.write(client, data)
                    return

                expected = response.length
                if expected is not None and expected > self.byte_limit:
                    raise ValueError('HLS resource too large')
                client.send_response(response.status)
                if expected is not None:
                    client.send_header('Content-Length', str(expected))
                for name in ('Content-Range', 'Accept-Ranges'):
                    value = response.getheader(name)
                    if value and re.fullmatch(r'[ -~]{1,128}', value):
                        client.send_header(name, value)
                client.end_headers()
                started = True
                size = 0
                while not self.closed.is_set():
                    data = response.read(64 * 1024)
                    if not data:
                        break
                    size += len(data)
                    self.count(len(data))
                    if not self.write(client, data):
                        return
                if expected is not None and size != expected and not self.closed.is_set():
                    raise OSError('Incomplete HLS resource')
        except (OSError, ValueError, http.client.HTTPException):
            self.failed.set()
            if not started:
                client.send_error(502)

    @staticmethod
    def write(client, data):
        try:
            client.wfile.write(data)
            return True
        except (BrokenPipeError, ConnectionResetError):
            # FFmpeg can close a rendition probe before consuming its whole segment.
            return False

    @contextmanager
    def listen(self, url):
        relay = self

        class Handler(BaseHTTPRequestHandler):
            def log_message(self, *_args):
                pass

            def do_GET(self):
                relay.serve(self)

        path = self.register(url, playlist=True)
        with ThreadingHTTPServer(('127.0.0.1', 0), Handler) as server:
            server.daemon_threads = False
            worker = threading.Thread(target=server.serve_forever)
            worker.start()
            try:
                yield f'http://127.0.0.1:{server.server_port}{path}'
            finally:
                self.closed.set()
                server.shutdown()
                worker.join()
