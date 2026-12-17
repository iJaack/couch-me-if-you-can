"""Private household YouTube subscription feed. No playback bytes pass through the Mini."""
from concurrent.futures import ThreadPoolExecutor
from contextlib import suppress
from dataclasses import dataclass
import json
import os
import re
import tempfile
import threading
import time
from urllib.error import HTTPError
from urllib.parse import urlencode, urlsplit
from urllib.request import Request, urlopen

OAUTH = "https://oauth2.googleapis.com/"
API = "https://www.googleapis.com/youtube/v3/"
SCOPE = "https://www.googleapis.com/auth/youtube.readonly"
VIDEO_ID = re.compile(r"[A-Za-z0-9_-]{11}", re.ASCII)
CHANNEL_ID = re.compile(r"UC[A-Za-z0-9_-]{22}", re.ASCII)
STALE_AFTER = 86400


class GoogleError(OSError):
    def __init__(self, status, code):
        super().__init__("YouTube request failed")
        self.status = status
        self.code = code


def google(url, *, form=None, token=None):
    headers = {"Authorization": f"Bearer {token}"} if token else {}
    request = Request(url, urlencode(form).encode() if form is not None else None, headers)
    try:
        with urlopen(request, timeout=7) as response:
            return json.loads(response.read(2_000_000) or b"{}")
    except HTTPError as error:
        with error:
            try:
                code = json.loads(error.read(8192)).get("error")
            except (ValueError, AttributeError):
                code = None
        raise GoogleError(error.code, code) from None


def read_private(path):
    try:
        with os.fdopen(os.open(path, os.O_RDONLY | os.O_NOFOLLOW)) as stream:
            return json.load(stream)
    except FileNotFoundError:
        return {}


def write_private(path, value):
    with tempfile.NamedTemporaryFile(mode="w", dir=path.parent, delete=False) as stream:
        temporary = stream.name
        try:
            json.dump(value, stream)
            stream.flush()
            os.replace(temporary, path)
        finally:
            with suppress(FileNotFoundError):
                os.unlink(temporary)


def batches(values):
    for index in range(0, len(values), 50):
        yield ",".join(values[index:index + 50])


def upload_feed(token, request=google):
    def api(resource, **params):
        return request(API + resource + "?" + urlencode(params), token=token)

    channels, visited = set(), set()
    page = ""
    while page not in visited:
        visited.add(page)
        data = api("subscriptions", part="snippet", mine="true", maxResults=50,
                   **({"pageToken": page} if page else {}))
        for item in data["items"]:
            channel = item["snippet"]["resourceId"].get("channelId", "")
            if CHANNEL_ID.fullmatch(channel):
                channels.add(channel)
        page = data.get("nextPageToken")
        if not page:
            break

    playlists = []
    for group in batches(sorted(channels)):
        for item in api("channels", part="contentDetails", id=group)["items"]:
            playlist = item["contentDetails"]["relatedPlaylists"].get("uploads")
            if playlist:
                playlists.append(playlist)

    def candidates(playlist):
        try:
            reply = api("playlistItems", part="contentDetails", playlistId=playlist, maxResults=5)
        except GoogleError as error:
            if error.status == 404:
                return []
            raise
        return [item["contentDetails"] for item in reply["items"]]

    newest = {}
    with ThreadPoolExecutor(max_workers=8) as pool:
        for entries in pool.map(candidates, playlists):
            for entry in entries:
                identity = entry.get("videoId", "")
                published = entry.get("videoPublishedAt", "")
                if VIDEO_ID.fullmatch(identity) and published:
                    newest[identity] = published

    videos = []
    ordered = sorted(newest, key=newest.get, reverse=True)[:50]
    for group in batches(ordered):
        for item in api("videos", part="snippet,status", id=group)["items"]:
            identity = item["id"]
            metadata = item["snippet"]
            if identity not in newest or item["status"].get("privacyStatus") != "public":
                continue
            if metadata.get("liveBroadcastContent") == "upcoming":
                continue
            videos.append(dict(id=identity, title=metadata["title"][:180],
                               channel=metadata["channelTitle"][:120],
                               published=newest[identity]))
    videos.sort(key=lambda video: (video["published"], video["id"]), reverse=True)
    return videos[:16], max(1800, len(playlists) * 20)


@dataclass
class Pending:
    owner: str
    device_code: str
    user_code: str
    verification_url: str
    expires: float
    interval: int
    next_poll: float

    def snapshot(self):
        return dict(status="authorizing", userCode=self.user_code, verificationURL=self.verification_url,
                    retryAfter=max(1, round(self.next_poll - time.monotonic())))


class YouTube:
    def __init__(self, base, request=google):
        self.config = base / "youtube-client.json"
        self.grant = base / "youtube-grant.json"
        self.feed = base / "youtube-feed.json"
        self.request = request
        self.lock = threading.Lock()
        self.wake = threading.Event()
        self.pending = None
        self.next_refresh = 0

    def client(self):
        config = read_private(self.config)
        return {key: config[key] for key in ("client_id", "client_secret")
                if isinstance(config.get(key), str) and config[key]}

    def publish(self, status, videos=(), updated=None, *, linked=False):
        value = dict(status=status, videos=list(videos), linked=linked)
        if updated is not None:
            value["updated"] = updated
        write_private(self.feed, value)
        return value

    def snapshot(self):
        value = read_private(self.feed)
        if value.get("updated", 0) < time.time() - STALE_AFTER and value.get("videos"):
            return dict(status="unavailable", videos=[], linked=value.get("linked", False))
        return value or dict(status="unconfigured", videos=[])

    def start(self, owner):
        client = self.client()
        if len(client) != 2 or read_private(self.grant):
            return self.snapshot()
        now = time.monotonic()
        if self.pending and self.pending.expires > now:
            return self.pending.snapshot() if self.pending.owner == owner else dict(status="busy")
        data = self.request(OAUTH + "device/code", form=dict(client_id=client["client_id"], scope=SCOPE))
        verification = data["verification_url"]
        url = urlsplit(verification)
        if url.scheme != "https" or url.netloc not in ("www.google.com", "google.com"):
            raise ValueError("Invalid Google verification URL")
        interval = max(5, int(data["interval"]))
        self.pending = Pending(owner, data["device_code"], data["user_code"],
                               verification, now + int(data["expires_in"]), interval, now + interval)
        return self.pending.snapshot()

    def poll(self, owner):
        pending = self.pending
        if not pending or pending.owner != owner:
            return self.snapshot()
        now = time.monotonic()
        if pending.expires <= now:
            self.pending = None
            return dict(status="expired")
        if now < pending.next_poll:
            return pending.snapshot()
        pending.next_poll = now + pending.interval
        try:
            data = self.request(OAUTH + "token", form=dict(
                **self.client(), device_code=pending.device_code,
                grant_type="urn:ietf:params:oauth:grant-type:device_code"))
        except GoogleError as error:
            if error.code == "slow_down":
                pending.interval += 5
                pending.next_poll = now + pending.interval
                return pending.snapshot()
            if error.code == "authorization_pending":
                return pending.snapshot()
            if error.code in ("access_denied", "expired_token"):
                self.pending = None
                return dict(status="denied" if error.code == "access_denied" else "expired")
            raise
        self.pending = None
        write_private(self.grant, dict(refresh_token=data["refresh_token"]))
        self.next_refresh = 0
        self.wake.set()
        return self.publish("loading", linked=True)

    def command(self, owner, action):
        with self.lock:
            if action == "start":
                return self.start(owner)
            if action == "poll":
                return self.poll(owner)
            if action == "cancel":
                if self.pending and self.pending.owner == owner:
                    self.pending = None
                return self.snapshot()
            if action == "disconnect":
                token = read_private(self.grant).get("refresh_token")
                self.pending = None
                self.publish("disconnected")
                self.grant.unlink(missing_ok=True)
                revoked = True
                if token:
                    try:
                        self.request(OAUTH + "revoke", form=dict(token=token))
                    except OSError:
                        revoked = False
                return dict(self.snapshot(), revoked=revoked)
            raise ValueError("Invalid YouTube action")

    def refresh(self):
        with self.lock:
            client = self.client()
            token = read_private(self.grant).get("refresh_token")
            # A missing configuration or removed grant also clears any previous shelf.
            if len(client) != 2 or not token:
                status = "disconnected" if len(client) == 2 else "unconfigured"
                if self.snapshot()["status"] != status:
                    self.publish(status)
                return
            now = time.monotonic()
            if self.next_refresh > now:
                return
            self.next_refresh = now + 900
        try:
            access = self.request(OAUTH + "token", form=dict(
                **client, refresh_token=token, grant_type="refresh_token"))["access_token"]
            videos, interval = upload_feed(access, self.request)
        except (OSError, ValueError, KeyError) as error:
            with self.lock:
                if read_private(self.grant).get("refresh_token") != token:
                    return
                if isinstance(error, GoogleError) and (error.code == "invalid_grant" or error.status == 401):
                    self.publish("disconnected")
                    self.grant.unlink(missing_ok=True)
                else:
                    previous = self.snapshot()
                    self.publish("unavailable", previous["videos"], previous.get("updated"), linked=True)
        else:
            with self.lock:
                if read_private(self.grant).get("refresh_token") == token:
                    self.publish("connected", videos, updated=time.time(), linked=True)
                    self.next_refresh = time.monotonic() + interval

    def run(self):
        while True:
            try:
                self.refresh()
            except (OSError, ValueError, KeyError):
                # A misconfigured client must not stop other companion features.
                with suppress(OSError):
                    self.publish("unavailable", linked=self.grant.is_file())
            self.wake.wait(60)
            self.wake.clear()
