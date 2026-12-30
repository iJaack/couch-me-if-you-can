from concurrent.futures import ThreadPoolExecutor
import json
from pathlib import Path
import stat
import subprocess
import sys
import tempfile
import unittest
from unittest.mock import patch

from cache_dashboard import Dashboard, serve
from cache_policy import CAP, State
from test_cache import CURRENT, NEXT, NOW


COMPANION = Path(__file__).resolve().parents[1] / "ios/Companion/mobile.py"


class CacheDashboard(unittest.TestCase):
    def setUp(self):
        temporary = tempfile.TemporaryDirectory(dir="/tmp")
        self.addCleanup(temporary.cleanup)
        self.base = Path(temporary.name)
        self.directory = self.base / "media-cache"
        self.media = self.directory / "media"
        self.media.mkdir(parents=True)
        self.path = self.directory / "state.json"
        self.state = State(self.path, self.media, lambda: NOW)
        self.current, self.next = CURRENT["id"], NEXT["id"]
        self.state.update([CURRENT], {"card": self.current}, [], [NEXT], set())
        self.dashboard = Dashboard(self.state, lambda: True)

    def request(self, *args):
        reply = subprocess.check_output(
            [sys.executable, "-B", str(COMPANION), "cache-dashboard", "--base", str(self.base), *args],
            timeout=8,
        )
        return json.loads(reply)

    def test_operator_reads_the_worker_and_retries_a_backoff_once(self):
        self.state.file(self.current).write_bytes(b"complete fixture")
        self.dashboard.finish(self.next, -600, language=None, message="Source unavailable")
        with serve(self.directory, self.dashboard):
            path = self.directory / "operator/control.sock"
            self.assertEqual(stat.S_IMODE(path.stat().st_mode), 0o600)
            snapshot = self.request()
            self.assertEqual((snapshot["bytes"], snapshot["limit"], snapshot["workerReady"]), (16, CAP, True))
            rows = {item["id"]: item for item in snapshot["items"]}
            self.assertEqual(rows[self.current]["status"], "Ready")
            self.assertEqual(rows[self.next]["status"], "Retry scheduled")
            self.assertEqual(rows[self.next]["retryAt"], NOW + 600)
            self.assertTrue(rows[self.next]["canRetry"])
            self.assertEqual(self.request("--retry", self.current), {"ok": False})
            with ThreadPoolExecutor(max_workers=2) as pool:
                replies = list(pool.map(lambda _: self.request("--retry", self.next), range(2)))
            self.assertCountEqual([reply["ok"] for reply in replies], [True, False])
            rows = {item["id"]: item for item in self.request()["items"]}
            self.assertEqual(rows[self.next]["status"], "Queued")
            self.assertFalse(rows[self.next]["canRetry"])
        self.assertFalse(path.exists())
        reloaded = State(self.path, self.media, lambda: NOW)
        self.assertNotIn(self.next, reloaded.db["retry"])
        self.assertEqual([entry["message"] for entry in reloaded.db["dashboard_history"][self.next]],
                         ["Manual retry requested", "Source unavailable"])

    def test_active_stage_and_failed_retry_persistence(self):
        self.state.downloads[self.next] = object()
        self.dashboard.start(self.next)
        self.dashboard.stage(self.next, "Converting")
        self.assertEqual(self.dashboard.snapshot()["items"][0]["status"], "Converting")
        self.assertEqual(self.dashboard.retry(self.next), {"ok": False})
        self.dashboard.finish(self.next, 300, language=None, message="Conversion failed")
        with patch.object(self.state, "persist", side_effect=OSError("fixture write failed")):
            with self.assertRaises(OSError):
                self.dashboard.retry(self.next)
        row = self.dashboard.snapshot()["items"][0]
        self.assertEqual(row["retryAt"], NOW + 300)
        self.assertEqual(row["attempts"][0]["message"], "Conversion failed")

    def test_rejects_an_unsafe_operator_path(self):
        operator = self.directory / "operator"
        operator.symlink_to(self.media, target_is_directory=True)
        with self.assertRaisesRegex(ValueError, "must be private"), serve(self.directory, self.dashboard):
            self.fail("An operator symlink must never be followed")
        operator.unlink()
        operator.mkdir(mode=0o700)
        path = operator / "control.sock"
        path.write_text("keep this file")
        with self.assertRaisesRegex(ValueError, "Unsafe"), serve(self.directory, self.dashboard):
            self.fail("A regular file must not be replaced by a socket")
        self.assertEqual(path.read_text(), "keep this file")

    def test_prioritize_and_health_on_operator_socket(self):
        self.dashboard.work = self.base
        self.dashboard.finish(self.next, 3600, language=None, message="No source")
        with serve(self.directory, self.dashboard):
            with patch("cache_policy.shutil.disk_usage",
                       return_value=type("D", (), {"free": 30_500_000_000})()):
                snap = self.request()
                self.assertEqual((snap["health"]["status"], snap["health"]["code"]), ("degraded", "low_disk"))
            rows = {item["id"]: item for item in self.request()["items"]}
            self.assertTrue(rows[self.next]["canPrioritize"])
            self.assertFalse(rows[self.next]["prioritized"])
            self.assertEqual(self.request("--prioritize", self.next), {"ok": True})
            self.assertEqual(self.request("--prioritize", self.next), {"ok": False})
            rows = {item["id"]: item for item in self.request()["items"]}
            self.assertTrue(rows[self.next]["prioritized"])
            self.assertFalse(rows[self.next]["canPrioritize"])
            self.assertNotIn(self.next, self.state.db["retry"])

    def test_progress_breakdown_and_manual_remove(self):
        self.state.file(self.current).write_bytes(b"0123456789")
        self.state.picture_file(self.current).write_bytes(b"1234")
        self.state.db["pins"] = [self.current]
        self.state.downloads[self.next] = object()
        self.dashboard.progress_for = lambda identity: (
            dict(bytes=512, totalBytes=1024, bytesPerSecond=128) if identity == self.next else None
        )
        self.dashboard.start(self.next)
        snap = self.dashboard.snapshot()
        self.assertEqual((snap["pinnedBytes"], snap["cacheBytes"], snap["tvBytes"], snap["bytes"]), (10, 0, 4, 14))
        rows = {item["id"]: item for item in snap["items"]}
        self.assertEqual(rows[self.next]["progress"], dict(received=512, total=1024, percent=50, speed=128, eta=4))
        self.assertEqual(rows[self.current]["bytes"], 14)
        self.assertTrue(rows[self.current]["pinned"])
        # Active download cannot be removed
        self.assertEqual(self.dashboard.remove(self.next), {"ok": False})
        # Converting clears byte progress
        self.dashboard.stage(self.next, "Converting")
        rows = {item["id"]: item for item in self.dashboard.snapshot()["items"]}
        self.assertIsNone(rows[self.next]["progress"])
        # Removing ready item frees bytes and clears pin
        self.assertEqual(self.dashboard.remove(self.current), {"ok": True, "freedBytes": 14})
        self.assertFalse(self.state.file(self.current).exists())
        self.assertFalse(self.state.picture_file(self.current).exists())
        self.assertNotIn(self.current, self.state.db["pins"])
