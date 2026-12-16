import json
from pathlib import Path
import tempfile
import unittest
from unittest.mock import Mock, patch

import living_room
import mobile


class ViewingTests(unittest.TestCase):
    def setUp(self):
        directory = tempfile.TemporaryDirectory()
        self.addCleanup(directory.cleanup)
        self.base = Path(directory.name)
        (self.base / "lan-cache.json").write_text(json.dumps({"token": "fixture"}))
        self.backend = mobile.Companion(self.base)

    def test_only_live_guide_rows(self):
        feed = {"guide": {"1": [[1, 4, "Expired"], [4, 9, "Now"], [9, 15, "Next"]],
                          "9": [[6, 8, "Later"]], "200": [[2, 55, "Other"]]}}
        self.assertEqual([row["program"] for row in living_room.guide(feed, 4)], ["Now"])
        self.assertEqual(living_room.guide(feed, 15), [])

    def test_library_uses_the_same_guide_as_tv_without_mutating_the_feed(self):
        self.backend.call = Mock(return_value={"items": {}, "up": {}})
        self.backend.items = Mock(return_value={})
        daily = self.base / "daily.json"
        extras = self.base / "extras.json"
        daily.write_text("{}")
        extras.write_text(json.dumps({"guide": {"1": [[1, 100, "On TV"]]}}))
        with patch("mobile.time.time", return_value=42):
            self.assertEqual(self.backend.library()["guide"], [])
            (self.base / "extras.enabled").touch()
            self.assertEqual([r["program"] for r in self.backend.library()["guide"]], ["On TV"])
            self.assertEqual(daily.read_text(), "{}")
            for bad in ("{", "[]", '{"guide": {"1": null}}', '{"guide": 1}'):
                extras.write_text(bad)
                self.assertEqual(self.backend.library()["guide"], [])
            extras.unlink()
            self.assertEqual(self.backend.library()["guide"], [])
            daily.write_text(json.dumps({"guide": {"1": [[1, 100, "Inline"]]}}))
            self.assertEqual(self.backend.library()["guide"][0]["program"], "Inline")

    def test_availability_uses_id_and_category(self):
        self.backend.call = Mock(return_value={"titles": [
            {"trakt": 12, "type": "movie", "offers": ["prime"]},
            {"trakt": 11, "type": "show", "offers": ["disney"]},
            {"trakt": 12, "type": "show", "offers": ["netflix:81111111", "unknown", 4]}
        ]})
        query = {"trakt": 12, "type": "show", "name": "Series"}
        self.assertEqual(self.backend.availability(query), {"offers": ["netflix:81111111"], "region": "IT"})
        with self.assertRaises(OSError):
            self.backend.availability(dict(query, trakt=13))

    def test_pin_requires_readback_and_retries_are_idempotent(self):
        pinned = {"items": {"m-1": {"pinned": True}}}
        unpinned = {"items": {"m-1": {"pinned": False}}}
        self.backend.call = Mock(side_effect=[unpinned, unpinned, unpinned, pinned, pinned, pinned])
        self.backend.event = Mock(return_value=True)
        self.assertFalse(self.backend.keep("m-1", True))
        self.assertTrue(self.backend.keep("m-1", True))
        self.assertTrue(self.backend.keep("m-1", True))
        self.assertFalse(self.backend.keep("m-2", False))
        self.assertEqual(self.backend.event.call_count, 2)

    def test_room_choices_confirmation_and_expiry(self):
        rooms = self.backend.rooms
        self.assertEqual(rooms.list(), [])
        config = {"launcher": "/example/ares-launch", "rooms": {
            "study": {"name": "Study", "apps": ["netflix", "other"], "hdmi": [2, 7],
                      "channels": {"1": "TV_1", "2": ""}}}}
        rooms.path.write_text(json.dumps(config))
        rooms.run = Mock()
        self.assertEqual([a["id"] for a in rooms.list()[0]["actions"]], ["netflix", "hdmi-2", "channel-1"])
        target = {"room": "study", "action": "channel-1"}
        self.assertIsNone(rooms.command("a", dict(target, extra=True)))
        with patch("living_room.time.monotonic", return_value=1):
            attempt = rooms.command("a", target)
        rooms.run.assert_called_once_with(["/example/ares-launch", "--device", "study", "--running"])
        with patch("living_room.time.monotonic", return_value=32):
            self.assertIsNone(rooms.command("a", dict(target, confirm=attempt["confirmation"])))
        attempt = rooms.command("a", target)
        confirmed = dict(target, confirm=attempt["confirmation"])
        self.assertIsNone(rooms.command("b", confirmed))
        self.assertIsNone(rooms.command("a", dict(confirmed, action="hdmi-2")))
        attempt = rooms.command("a", target)
        confirmed = dict(target, confirm=attempt["confirmation"])
        self.assertTrue(rooms.command("a", confirmed)["ok"])
        self.assertIsNone(rooms.command("a", confirmed))
        self.assertEqual(rooms.run.call_args.args[0][-1], "com.webos.app.livetv")
        self.assertEqual(rooms.run.call_count, 4)
