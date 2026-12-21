"""Move an installed TV Hub companion to the app bundle, preserving its state."""
import argparse
import fcntl
import json
import os
from pathlib import Path
import plistlib
import re
import subprocess
import tempfile
import time
from urllib.error import HTTPError, URLError
from urllib.request import ProxyHandler, build_opener

LABEL = "me.jaack.tvhub.mobile"
MODULES = ("mobile.py", "catalogue.py", "living_room.py")


def bundled_arguments(executable, state, resources):
    # Keep Python's import cache out of the signed app bundle.
    return [executable, "-B", str(resources / "mobile.py"), "serve", "--root", str(state)]


def worker_path(plist):
    arguments = plistlib.loads(plist)["ProgramArguments"]
    return arguments[2] if arguments[1] == "-B" else arguments[1]


def migrated(original, state, resources):
    settings = plistlib.loads(original)
    current = settings.get("ProgramArguments", [])
    previous = state / "mobile.py"
    if (
        settings.get("Label") != LABEL or not settings.get("KeepAlive")
        or len(current) != 3 or current[1:] != [str(previous), "serve"]
        or not Path(current[0]).is_absolute() or not os.access(current[0], os.X_OK)
    ):
        raise ValueError("The installed companion launcher does not match the supported predecessor.")
    modules = MODULES
    if (state / "youtube.py").exists() or (resources / "youtube.py").exists():
        modules += ("youtube.py",)
    for name in modules:
        if (state / name).read_bytes() != (resources / name).read_bytes():
            raise ValueError(f"{name} differs from the installed worker. Review the worker version.")
    settings["ProgramArguments"] = bundled_arguments(current[0], state, resources)
    return plistlib.dumps(settings)


def atomic_write(path, data):
    with tempfile.NamedTemporaryFile(dir=path.parent, delete=False) as patch:
        try:
            patch.write(data)
            patch.flush()
            os.fsync(patch.fileno())
            os.replace(patch.name, path)
        finally:
            Path(patch.name).unlink(missing_ok=True)


class Agent:
    def __init__(self, path):
        self.path = path
        self.domain = f"gui/{os.getuid()}"
        self.target = f"{self.domain}/{LABEL}"

    def launchctl(self, *args, check=True):
        return subprocess.run(
            ["/bin/launchctl", *args], check=check, text=True,
            stdout=subprocess.PIPE, stderr=subprocess.PIPE,
        )

    def running(self, worker):
        status = self.launchctl("print", self.target, check=False)
        return (
            status.returncode == 0
            and re.search(r"^\s*state = running$", status.stdout, re.M)
            and str(worker) in status.stdout
        )

    def healthy(self, worker):
        # The companion rejects unsigned loopback requests before reading the library.
        opener = build_opener(ProxyHandler({}))
        for _ in range(20):
            if self.running(worker):
                try:
                    with opener.open("http://127.0.0.1:19189/v1/library", timeout=1):
                        pass
                except HTTPError as error:
                    if error.code == 403:
                        return
                except (URLError, TimeoutError):
                    pass
            time.sleep(0.5)
        raise RuntimeError("The companion did not start or did not protect its loopback endpoint.")

    def replace(self, expected, updated):
        if self.path.read_bytes() != expected:
            raise RuntimeError("The companion plist changed during preflight.")
        self.launchctl("bootout", self.target)
        try:
            atomic_write(self.path, updated)
            self.launchctl("bootstrap", self.domain, str(self.path))
            self.healthy(worker_path(updated))
        except (OSError, RuntimeError, subprocess.SubprocessError) as error:
            self.launchctl("bootout", self.target, check=False)
            try:
                atomic_write(self.path, expected)
                self.launchctl("bootstrap", self.domain, str(self.path))
                self.healthy(worker_path(expected))
            except (OSError, RuntimeError, subprocess.SubprocessError) as recovery:
                raise RuntimeError("The launcher update and automatic recovery failed. Inspect the saved plist.") from recovery
            raise RuntimeError("The launcher update failed. The previous companion is running.") from error


def require_idle(cache):
    records = json.loads(cache.read_bytes())["leases"]
    if not isinstance(records, dict) or any(entry["until"] > time.time() for entry in records.values()):
        raise RuntimeError("Playback is active. Try again when the cache has no live playback leases.")


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("action", choices=["check", "apply", "rollback"])
    parser.add_argument("app", type=Path)
    args = parser.parse_args()
    os.umask(0o077)
    app = args.app.resolve(strict=args.action != "rollback")
    state = Path.home() / "Library/Application Support/TV Hub Mobile"
    lease_file = Path.home() / "Library/Application Support/Letto/media-cache/state.json"
    plist = Path.home() / "Library/LaunchAgents" / f"{LABEL}.plist"
    backup = state / "launch-agent-before-mac-app.plist"
    resources = app / "Contents/Resources"
    agent = Agent(plist)

    if app.suffix != ".app" or plist.is_symlink() or backup.is_symlink():
        raise ValueError("Use a signed app bundle and regular launcher files.")
    if not (state / "owner.json").is_file() or not lease_file.is_file():
        raise ValueError("The existing companion or cache data is missing.")
    if args.action != "rollback":
        subprocess.run(["/usr/bin/codesign", "--verify", "--deep", "--strict", str(app)], check=True)
        info = plistlib.loads((app / "Contents/Info.plist").read_bytes())
        if info.get("CFBundleIdentifier") != "me.jaack.tvhub.mac":
            raise ValueError("The bundle is not the native TV Hub app.")
    if args.action == "check":
        previous = plist.read_bytes()
        migrated(previous, state, resources)
        agent.healthy(state / "mobile.py")
        require_idle(lease_file)
        print("Signed app, identical worker files, original launcher, and idle cache verified.")
        return

    with (state / "mac-app-migration.lock").open("a") as lock:
        fcntl.flock(lock, fcntl.LOCK_EX | fcntl.LOCK_NB)
        current = plist.read_bytes()
        if args.action == "rollback":
            original = backup.read_bytes()
            expected = plistlib.loads(original)
            expected["ProgramArguments"] = bundled_arguments(
                expected["ProgramArguments"][0], state, resources
            )
            if plistlib.loads(current) != expected:
                raise ValueError("The active launcher differs from the app installation.")
            require_idle(lease_file)
            agent.replace(current, original)
            print("Original companion launcher restored.")
        else:
            updated = migrated(current, state, resources)
            agent.healthy(state / "mobile.py")
            require_idle(lease_file)
            if backup.exists() and backup.read_bytes() != current:
                raise ValueError("The previous-launcher backup has different contents.")
            if not backup.exists():
                with backup.open("xb") as file:
                    file.write(current)
                    file.flush()
                    os.fsync(file.fileno())
            agent.replace(current, updated)
            print("App-bundled companion is running. The original launcher is saved for rollback.")


if __name__ == "__main__":
    try:
        main()
    except (OSError, ValueError, KeyError, TypeError, RuntimeError, subprocess.SubprocessError) as error:
        raise SystemExit(str(error))
