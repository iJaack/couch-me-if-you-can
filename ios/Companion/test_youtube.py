"""Coverage for consent, account privacy and the subscription-to-TV handoff."""
import json
from pathlib import Path
import tempfile
import threading
import time
import unittest
from unittest.mock import patch
from urllib.parse import parse_qs, urlsplit

from living_room import Rooms
from youtube import GoogleError, YouTube, upload_feed, write_private


class YouTubeTests(unittest.TestCase):
    def setUp(self):
        folder = tempfile.TemporaryDirectory()
        self.addCleanup(folder.cleanup)
        self.root = Path(folder.name)
        self.service = YouTube(self.root)
        write_private(self.service.config, dict(client_id="sample", client_secret="fixture"))
        self.calls = []
        self.failure = "authorization_pending"
        self.service.request = self.google

    def google(self, url, *, form=None, token=None):
        self.calls.append((url, form))
        if url.endswith("/device/code"):
            return dict(device_code="device", user_code="TEST-CODE", expires_in=600, interval=5,
                        verification_url="https://www.google.com/device")
        if url.endswith("/revoke"):
            return {}
        if self.failure:
            raise GoogleError(400, self.failure)
        return dict(refresh_token="private-refresh")

    def test_device_consent_is_bound_to_the_initiating_pairing(self):
        self.service.refresh()
        response = self.service.command("first", "start")
        self.assertEqual(response["userCode"], "TEST-CODE")
        self.assertNotIn("device", response)
        self.assertEqual(self.service.command("second", "start")["status"], "busy")
        self.assertEqual(self.service.command("second", "poll")["status"], "disconnected")
        self.assertEqual(self.service.command("first", "poll")["status"], "authorizing")
        self.assertEqual(len(self.calls), 1)
        self.service.pending.next_poll = 0
        self.assertEqual(self.service.command("first", "poll")["status"], "authorizing")
        self.service.pending.next_poll = 0
        self.failure = "slow_down"
        self.assertGreaterEqual(self.service.command("first", "poll")["retryAfter"], 9)
        self.service.pending.next_poll = 0
        self.failure = None
        self.assertEqual(self.service.command("first", "poll")["status"], "loading")
        self.assertEqual(self.service.grant.stat().st_mode & 0o777, 0o600)
        self.assertNotIn("private-refresh", self.service.feed.read_text())
        self.assertTrue(self.service.command("first", "disconnect")["revoked"])
        self.assertEqual(self.service.snapshot()["videos"], [])
        self.assertFalse(self.service.grant.exists())
        self.assertEqual(self.calls[-1][1]["token"], "private-refresh")

    def test_denial_expiry_and_cancel_allow_a_fresh_attempt(self):
        self.service.command("phone", "start")
        self.service.pending.next_poll = 0
        self.failure = "access_denied"
        self.assertEqual(self.service.command("phone", "poll")["status"], "denied")
        self.service.command("phone", "start")
        self.service.pending.expires = 0
        self.assertEqual(self.service.command("phone", "poll")["status"], "expired")
        self.service.command("phone", "start")
        self.service.command("phone", "cancel")
        self.assertIsNone(self.service.pending)
        self.assertFalse(self.service.grant.exists())

    def test_refresh_in_flight_cannot_restore_disconnected_shelf(self):
        started = threading.Event()
        resume = threading.Event()
        write_private(self.service.grant, dict(refresh_token="private-refresh"))

        def upload_feed(*args):
            started.set()
            resume.wait(2)
            return [dict(id="BBBBBBBBBBB")], 1800

        self.service.request = lambda *args, **kwargs: dict(access_token="short")
        with patch("youtube.upload_feed", side_effect=upload_feed):
            worker = threading.Thread(target=self.service.refresh)
            worker.start()
            self.assertTrue(started.wait(1))
            self.service.command("phone", "disconnect")
            resume.set()
            worker.join(2)
        self.assertEqual(self.service.snapshot()["status"], "disconnected")
        self.assertEqual(self.service.snapshot()["videos"], [])

    def test_feed_orders_public_uploads_across_subscription_pages(self):
        sent = []

        def request(url, *, token=None):
            self.assertEqual(token, "short")
            location = urlsplit(url)
            resource = location.path.split("/")[-1]
            args = parse_qs(location.query)
            sent.append(resource)
            if resource == "subscriptions":
                self.assertEqual(args["mine"], ["true"])
                channel = "B" if "pageToken" in args else "A"
                item = dict(snippet=dict(resourceId=dict(channelId="UC" + channel * 22)))
                return dict(items=[item], **({"nextPageToken": "two"} if channel == "A" else {}))
            if resource == "channels":
                self.assertEqual(len(args["id"][0].split(",")), 2)
                return dict(items=[dict(contentDetails=dict(relatedPlaylists=dict(uploads=key)))
                                   for key in ("first", "second")])
            if resource == "playlistItems":
                return dict(items=[dict(contentDetails=dict(videoId=key * 11,
                                 videoPublishedAt=f"2026-12-{day}T08:00:00Z")) for key, day in (
                                     ("A", "15"), ("B", "17"), ("C", "16"))])
            self.assertEqual(resource, "videos")
            return dict(items=[dict(id=key * 11, snippet=dict(title=key, channelTitle="Creator"),
                               status=dict(privacyStatus="private" if key == "B" else "public"))
                               for key in ("A", "B", "C")])

        videos, interval = upload_feed("short", request)
        self.assertEqual([video["id"] for video in videos], ["CCCCCCCCCCC", "AAAAAAAAAAA"])
        self.assertEqual(sent.count("subscriptions"), 2)
        self.assertEqual(sent.count("playlistItems"), 2)
        self.assertGreaterEqual(interval, 1800)

    def test_revocation_removes_metadata_and_timeout_hides_old_items(self):
        self.service.publish("connected", [dict(id="BBBBBBBBBBB")], time.time() - 86401, linked=True)
        self.assertEqual(self.service.snapshot()["videos"], [])
        write_private(self.service.grant, dict(refresh_token="private-refresh"))
        self.failure = "invalid_grant"
        self.service.refresh()
        self.assertFalse(self.service.grant.exists())
        self.assertEqual(self.service.snapshot()["status"], "disconnected")

    def test_phone_can_only_launch_a_video_on_the_current_shelf(self):
        self.service.publish("connected", [dict(id="AAAAAAAAAAA")], time.time(), linked=True)
        path = self.root / "mobile-rooms.json"
        path.write_text(json.dumps(dict(launcher="/fixture/ares-launch",
                                       rooms=dict(den=dict(name="Den", apps=["youtube"])))))
        rooms = Rooms(path, self.service.snapshot)
        with patch.object(rooms, "run") as run:
            self.assertIsNone(rooms.command("phone", dict(room="den", action="youtube-BBBBBBBBBBB")))
            run.assert_not_called()
            action = dict(room="den", action="youtube-AAAAAAAAAAA")
            prompt = rooms.command("phone", action)
            self.assertIsNone(rooms.command("other", dict(action, confirm=prompt["confirmation"])))
            reply = rooms.command("phone", dict(action, confirm=prompt["confirmation"]))
            self.assertEqual(reply, {"ok": True})
            args = run.call_args.args[0]
            self.assertEqual(args[-1], "youtube.leanback.v4")
            self.assertEqual(json.loads(args[-2]), {"contentTarget": "https://www.youtube.com/tv?v=AAAAAAAAAAA"})
            self.assertIsNone(rooms.command("phone", dict(action, confirm=prompt["confirmation"])))
