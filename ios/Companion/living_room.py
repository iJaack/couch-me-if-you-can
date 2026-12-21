"""Optional, owner-configured webOS launch targets. No device discovery or pairing."""
import json
from pathlib import Path
import re
import secrets
import subprocess
import threading
import time

from youtube import VIDEO_ID

# Only these services and input types can be published by the local config.
APPS = {
    "netflix": ("Netflix", "netflix"), "prime": ("Prime Video", "amazon"),
    "youtube": ("YouTube", "youtube.leanback.v4"), "apple": ("Apple TV", "com.apple.appletv"),
    "disney": ("Disney+", "com.disney.disneyplus-prod"), "max": ("HBO Max", "com.wbd.stream"),
    "rai": ("RaiPlay", "it.rainet.raiplay"), "now": ("NOW", "com.atlas.tv"),
    "mediaset": ("Mediaset Infinity", "com.5412449.198417"),
}
STATIONS = {1: "Rai 1", 2: "Rai 2", 3: "Rai 3", 4: "Rete 4", 5: "Canale 5", 6: "Italia 1",
            7: "La7", 8: "TV8", 9: "Nove", 21: "Rai 4", 24: "Rai Movie", 34: "Cine34",
            35: "Focus", 39: "Top Crime", 54: "Rai Storia", 58: "Rai Sport"}


def guide(feed, now):
    rows = []
    listings = feed.get("guide")
    if not isinstance(listings, dict):
        return rows
    for number, name in STATIONS.items():
        entries = listings.get(str(number))
        if not isinstance(entries, list):
            continue
        for entry in entries[:80]:
            if (isinstance(entry, list) and len(entry) == 3 and type(entry[0]) is int
                    and type(entry[1]) is int and entry[0] <= now < entry[1]
                    and isinstance(entry[2], str)):
                rows.append(dict(id=f"channel-{number}", name=name, number=number, program=entry[2][:120],
                                 start=entry[0], end=entry[1]))
                break
    return rows


def destinations(room):
    result = {}
    for key in APPS:
        if key in room.get("apps", []):
            result[key] = (APPS[key][0], APPS[key][1], None)
    for port in range(1, 5):
        if port in room.get("hdmi", []):
            result[f"hdmi-{port}"] = (f"HDMI {port}", f"com.webos.app.hdmi{port}", None)
    for number, name in STATIONS.items():
        channel = room.get("channels", {}).get(str(number))
        if isinstance(channel, str) and re.fullmatch(r"[a-zA-Z0-9._-]{1,120}", channel):
            result[f"channel-{number}"] = (name, "com.webos.app.livetv", {"channelId": channel})
    return result


class Rooms:
    def __init__(self, path, subscriptions=None):
        self.path = path
        self.subscriptions = subscriptions
        self.lock = threading.Lock()
        self.pending = {}

    def targets(self):
        try:
            config = json.loads(self.path.read_text())
        except FileNotFoundError:
            return {}
        tool = config["launcher"]
        if not Path(tool).is_absolute() or Path(tool).name != "ares-launch":
            raise ValueError("Invalid launcher")
        result = {}
        for slug, room in config["rooms"].items():
            if not re.fullmatch(r"[a-zA-Z0-9][a-zA-Z0-9_-]{0,40}", slug):
                continue
            result[slug] = (str(room["name"])[:48], [tool, "--device", slug], destinations(room))
        return result

    @staticmethod
    def run(command):
        try:
            subprocess.run(command, timeout=6, stdin=subprocess.DEVNULL, stdout=subprocess.DEVNULL,
                           stderr=subprocess.DEVNULL, check=True)
        except subprocess.SubprocessError as exc:
            raise OSError("TV did not confirm the command") from exc

    def list(self):
        return [dict(id=slug, name=name, actions=[dict(id=k, name=v[0]) for k, v in actions.items()])
                for slug, (name, _, actions) in self.targets().items() if actions]

    def command(self, key, data):
        # Resolve all launch arguments on the Mini. Never forward a phone-supplied
        # app identifier, channel ID, device address or command-line argument.
        if set(data) not in ({"room", "action"}, {"room", "action", "confirm"}):
            return None
        name, command, actions = self.targets()[data["room"]]
        action = data["action"]
        if isinstance(action, str) and action.startswith("youtube-"):
            identity = action.removeprefix("youtube-")
            if ("youtube" not in actions or not VIDEO_ID.fullmatch(identity) or not self.subscriptions
                    or not any(video["id"] == identity for video in self.subscriptions()["videos"])):
                return None
            label, app, _ = actions["youtube"]
            params = {"contentTarget": "https://www.youtube.com/tv?v=" + identity}
        else:
            label, app, params = actions[action]
        target = (key, name, command, label, app, params)
        with self.lock:
            self.pending = {k: v for k, v in self.pending.items() if v[0] > time.monotonic()}
            if "confirm" not in data:
                self.run(command + ["--running"])
                code = secrets.token_hex(16)
                self.pending[key] = (time.monotonic() + 30, code, target)
                return dict(confirmation=code, room=name, action=label)
            pending = self.pending.pop(key, None)
            if not pending or pending[1:] != (data["confirm"], target):
                return None
            self.run(command + (["--params", json.dumps(params)] if params else []) + [app])
            return dict(ok=True)
