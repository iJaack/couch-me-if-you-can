"""Topic recommendations for the private TV cache API."""
from datetime import datetime, timedelta, timezone
from html import unescape
import json
import os
import re
import threading
import time
from urllib.parse import urlencode
from urllib.request import Request, urlopen

import cache_policy as policy

TOPICS = {
    "travel": "travel guide itinerary",
    "coffee": "specialty coffee brewing espresso",
    "design": "graphic design typography creative process",
    "tech": "technology review consumer tech",
    "cooking": "home cooking recipe technique",
    "photography": "photography technique video essay",
}
API = "https://www.googleapis.com/youtube/v3/"
TOKEN_URL = "https://oauth2.googleapis.com/token"
VIDEO_ID = re.compile(r"[A-Za-z0-9_-]{11}")
DURATION = re.compile(r"PT(?:(\d{1,3})H)?(?:(\d{1,2})M)?(?:(\d{1,2})S)?")
FRESH_FOR = 6 * 3600
RETRY_AFTER = 10 * 60


def valid_topics(value):
    return (isinstance(value, list) and len(value) <= len(TOPICS)
            and all(isinstance(topic, str) and topic in TOPICS for topic in value)
            and len(value) == len(set(value)))


class TopicPreferences:
    def __init__(self, path):
        self.path = path
        self.lock = threading.Lock()
        try:
            if path.is_symlink():
                raise ValueError("Unsafe topic preferences path")
            state = policy.load(path, {"revision": 0, "topics": None})
            if (not isinstance(state, dict) or set(state) != {"revision", "topics"}
                    or type(state["revision"]) is not int
                    or not (state == {"revision": 0, "topics": None}
                            or 0 < state["revision"] < 2**53 and valid_topics(state["topics"]))):
                raise ValueError("Invalid topic preferences")
            self.state = state
        except (OSError, ValueError):
            # Keep the cache available and preserve the file for recovery.
            self.state = None

    def snapshot(self):
        with self.lock:
            return self.state

    def save(self, payload):
        if not isinstance(payload, dict) or set(payload) != {"topics"} or not valid_topics(payload["topics"]):
            raise ValueError("Invalid topics")
        with self.lock:
            if self.state is None:
                raise OSError("Topic preferences unavailable")
            topics = [topic for topic in TOPICS if topic in payload["topics"]]
            updated = {"revision": self.state["revision"] + 1, "topics": topics}
            if updated["revision"] >= 2**53:
                raise OSError("Topic preferences revision exhausted")
            policy.save(self.path, updated)
            self.state = updated
            return updated


def read_private(path):
    try:
        with os.fdopen(os.open(path, os.O_RDONLY | os.O_NOFOLLOW)) as stream:
            value = json.load(stream)
    except FileNotFoundError:
        return {}
    if not isinstance(value, dict):
        raise ValueError("Invalid YouTube credentials")
    return value


def google(url, *, form=None, token=None):
    request = Request(url, urlencode(form).encode() if form else None,
                      {"Authorization": f"Bearer {token}"} if token else {})
    with urlopen(request, timeout=4) as response:
        return json.load(response)


def duration_label(value):
    match = DURATION.fullmatch(value or "")
    if not match:
        return ""
    hours, minutes, seconds = (int(part or 0) for part in match.groups())
    if hours:
        return f"{hours}:{minutes:02}:{seconds:02}"
    return f"{minutes}:{seconds:02}" if minutes or seconds else ""


def search_videos(items):
    for item in items:
        identity = item.get("id", {}).get("videoId", "")
        snippet = item.get("snippet", {})
        title, channel = snippet.get("title"), snippet.get("channelTitle")
        if (VIDEO_ID.fullmatch(identity) and isinstance(title, str) and title
                and isinstance(channel, str) and channel
                and snippet.get("liveBroadcastContent", "none") == "none"):
            yield {"id": identity, "title": unescape(title), "channel": unescape(channel)}


def mix(lists):
    videos = {}
    for index in range(max(map(len, lists), default=0)):
        for group in lists:
            if len(group) > index:
                video = group[index]
                videos.setdefault(video["id"], video)
    return list(videos.values())[:24]


class Discovery:
    def __init__(self, base, request=google, now=time.monotonic):
        self.base = base
        self.request = request
        self.now = now
        self.lock = threading.Lock()
        self.grant = None
        self.access = None
        self.access_until = 0
        self.results = {}
        self.retry_after = {}

    def credentials(self):
        grant = read_private(self.base / "youtube-grant.json").get("refresh_token")
        client = read_private(self.base / "youtube-client.json")
        key, secret = client.get("client_id"), client.get("client_secret")
        return (grant, key, secret) if all(isinstance(value, str) and value for value in (grant, key, secret)) else None

    def reset(self, grant):
        self.grant = grant
        self.access = None
        self.access_until = 0
        self.results.clear()
        self.retry_after.clear()

    def api(self, resource, **params):
        return self.request(API + resource + "?" + urlencode(params), token=self.access)["items"]

    def refresh_access(self):
        if self.access and self.now() < self.access_until:
            return
        grant, key, secret = self.grant
        token = self.request(TOKEN_URL, form={"grant_type": "refresh_token", "refresh_token": grant,
                                             "client_id": key, "client_secret": secret})
        self.access = token["access_token"]
        self.access_until = self.now() + max(0, min(3600, int(token.get("expires_in", 3600))) - 60)

    def fresh_topics(self, topics):
        pending = [topic for topic in topics if self.now() >= self.retry_after.get(topic, 0)
                   and (topic not in self.results or self.now() >= self.results[topic][0])]
        if not pending:
            return
        for topic in pending:
            self.retry_after[topic] = self.now() + RETRY_AFTER
        self.refresh_access()
        new = {}
        since = (datetime.now(timezone.utc) - timedelta(days=60)).strftime("%Y-%m-%dT%H:%M:%SZ")
        for topic in pending:
            try:
                new[topic] = list(search_videos(self.api(
                    "search", part="snippet", type="video", q=TOPICS[topic], order="relevance",
                    safeSearch="moderate", publishedAfter=since, maxResults=8)))
            except (OSError, ValueError, TypeError, KeyError, AttributeError):
                continue
        ids = dict.fromkeys(video["id"] for videos in new.values() for video in videos)
        durations = {}
        if ids:
            try:
                durations = {item["id"]: duration_label(item["contentDetails"].get("duration"))
                             for item in self.api("videos", part="contentDetails", id=",".join(ids))}
            except (OSError, ValueError, TypeError, KeyError, AttributeError):
                pass
        for topic, videos in new.items():
            for video in videos:
                video["duration"] = durations.get(video["id"], "")
            self.results[topic] = (self.now() + FRESH_FOR, videos)

    def feed(self, topics):
        unavailable = {"status": "unavailable", "videos": []}
        if not self.lock.acquire(timeout=4):
            return unavailable
        try:
            grant = self.credentials()
            if grant != self.grant:
                self.reset(grant)
            if not grant:
                return {"status": "disconnected", "videos": []}
            self.fresh_topics(topics)
            if self.credentials() != grant:
                self.reset(None)
                return {"status": "disconnected", "videos": []}
            groups = [self.results[topic][1] for topic in topics
                      if topic in self.results and self.now() < self.results[topic][0]]
            return {"status": "ready", "videos": mix(groups)} if groups else unavailable
        except (OSError, ValueError, TypeError, KeyError, AttributeError):
            return unavailable
        finally:
            self.lock.release()
