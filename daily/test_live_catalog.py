import copy
from http.client import HTTPMessage
import json
from pathlib import Path
import tempfile
import unittest
from unittest.mock import MagicMock, patch

import live_catalog as live

STREAM = "https://tv.broadcaster.example/live/index.m3u8"
LOGO = "https://images.broadcaster.example/live.png"
SPORTITALIA_PATH = "/sportitalia/sihd_abr2/playlist.m3u8"
SOLOCALCIO_PATH = "/sportitalia/sisolocalcio_abr/playlist.m3u8"
SPORTITALIA = "https://distribution.sportitalialive.it" + SPORTITALIA_PATH
SPORTITALIA_ORIGIN = "https://origin-001.streamup.eu" + SPORTITALIA_PATH
LIVE_PLAYLIST = b"#EXTM3U\n#EXT-X-TARGETDURATION:6\n#EXTINF:6,\nchunk-1.ts\n"
MEDIA = (b"\x47" + 187 * b"\0") * 2


def channel(id="News.it", **overrides):
    return {
        "id": id, "name": id, "country": "IT", "categories": ["news"],
        "is_nsfw": False, "closed": None,
    } | overrides


def stream(id="News.it", url=STREAM, **overrides):
    return {
        "channel": id, "feed": None, "url": url, "referrer": None,
        "user_agent": None, "quality": "720p", "labels": [],
    } | overrides


def fixtures():
    return {
        "channels": [channel()],
        "streams": [stream()],
        "logos": [{"channel": "News.it", "feed": None, "in_use": True, "url": LOGO}],
        "guides": [{"channel": "News.it", "feed": None, "site": "guide.example", "site_id": "news"}],
        "blocklist": [{"channel": "BlockedElsewhere.es"}],
    }


class CatalogTests(unittest.TestCase):
    def setUp(self):
        temporary = tempfile.TemporaryDirectory()
        self.addCleanup(temporary.cleanup)
        base = Path(temporary.name)
        self.feed = base / "live.json"
        self.report = base / "report.json"
        self.allowlist = base / "owner.json"
        self.data = fixtures()
        self.probes = []
        self.logo_checks = []

    def approve(self, *rows):
        self.allowlist.write_text(json.dumps(rows))

    def approval(self, **overrides):
        return {"id": "News.it", "stream": STREAM, "access": "free-to-air"} | overrides

    def build(self, *, allowlist=True, fetch=None, probe_stream=None):
        return live.build(
            self.feed, self.report, self.allowlist if allowlist else None,
            get_dataset=fetch or self.data.__getitem__,
            probe_stream=probe_stream or self.probes.append,
            check_logo=self.logo_checks.append,
        )

    def read_feed(self):
        return json.loads(self.feed.read_text())

    def read_report(self):
        return json.loads(self.report.read_text())

    def test_selects_italy_and_international_sports_and_excludes_unsafe_rows(self):
        self.data["channels"] += [
            channel("sports.gb", country="GB", categories=["sports"]),
            channel("general.gb", country="GB"),
            channel("nsfw.it", is_nsfw=True),
            channel("closed.it", closed="2025-01-01"),
            channel("blocked.it"),
        ]
        self.data["blocklist"] = [{"channel": "blocked.it"}]
        for meta in self.data["channels"][1:]:
            self.data["streams"].append(stream(meta["id"]))
        self.data["streams"] += [
            stream(url=STREAM + "?referrer", referrer="https://broadcaster.example/"),
            stream(url=STREAM + "?agent", user_agent="Custom"),
            stream(url=STREAM + "?geo", labels=["Geo-blocked"]),
            stream(url=STREAM + "?time", labels=["Not 24/7"]),
            stream(url=STREAM + "?unknown", labels=["new upstream advisory"]),
            stream(url=STREAM.replace("https:", "http:")),
            stream(url="https://192.0.2.1/channel.m3u8"),
            stream(url="https://[2001:4860::1]/channel.m3u8"),
            stream(url="https://foo.local/live.m3u8"),
            stream(url="https://user:pass@tv.broadcaster.example/live.m3u8"),
            stream(url="https://tv.broadcaster.example:8443/live.m3u8"),
            stream(id=None),
        ]
        self.assertEqual(self.build(allowlist=False), (2, 0, 0))
        report = self.read_report()["candidates"]
        self.assertEqual({row["id"] for row in report}, {"News.it", "sports.gb"})
        self.assertEqual({row["probe"] for row in report}, {"awaiting_review"})
        self.assertEqual(self.read_feed()["channels"], [])
        self.assertEqual(self.probes, [])
        self.assertEqual(self.logo_checks, [])

    def test_exact_approval_publishes_feed_fields_and_only_probes_reviewed_source(self):
        self.approve(self.approval(logo=LOGO, number="42"))
        self.data["streams"].append(stream(url=STREAM + "?alternative"))
        self.assertEqual(self.build(), (2, 1, 0))
        self.assertEqual(self.probes, [STREAM])
        self.assertEqual(self.logo_checks, ["images.broadcaster.example"])
        self.assertEqual(self.read_feed()["channels"], [{
            "id": "News.it", "name": "News.it", "country": "IT", "categories": ["news"],
            "quality": "720p", "stream": STREAM, "guide_key": "news", "guide_site": "guide.example",
            "logo": LOGO, "number": "42",
        }])
        self.assertEqual(self.read_report()["candidates"][1]["probe"], "different_url")

    def test_api_add_remove_and_change_are_reported_without_auto_approval(self):
        self.data["channels"].append(channel("Removed.it"))
        self.data["streams"].append(stream("Removed.it"))
        self.approve(self.approval(), self.approval(id="Removed.it"))
        self.build()
        self.probes.clear()
        self.data["channels"] = [channel(), channel("New.it")]
        self.data["streams"] = [stream(url=STREAM + "?changed"), stream("New.it")]
        self.assertEqual(self.build(), (2, 0, 2))
        report = self.read_report()
        self.assertEqual(report["missing_approvals"], ["News.it", "Removed.it"])
        self.assertEqual([row["probe"] for row in report["candidates"]], ["awaiting_review", "different_url"])
        self.assertEqual(self.read_feed()["channels"], [])
        self.assertEqual(self.probes, [])

    def test_paid_or_duplicate_approval_is_rejected(self):
        self.approve(self.approval(access="subscription"))
        with self.assertRaises(ValueError):
            self.build()
        self.approve(self.approval(), self.approval(stream=STREAM + "?other"))
        with self.assertRaises(ValueError):
            self.build()
        self.assertFalse(self.feed.exists())
        self.assertEqual(self.probes, [])

    def test_failed_probe_is_reported_and_channel_is_dropped(self):
        self.approve(self.approval())
        self.build()

        def fail(_url):
            raise TimeoutError()

        self.assertEqual(self.build(probe_stream=fail), (1, 0, 0))
        self.assertEqual(self.read_report()["candidates"][0]["probe"], "failed")
        self.assertEqual(self.read_feed()["channels"], [])

    def test_api_outage_and_schema_drift_keep_stale_snapshot_and_report(self):
        self.approve(self.approval())
        self.build()
        feed, report = self.feed.read_bytes(), self.report.read_bytes()

        def outage(_name):
            raise OSError("offline")

        with self.assertRaises(OSError):
            self.build(fetch=outage)
        self.assertEqual(self.feed.read_bytes(), feed)
        self.assertEqual(self.report.read_bytes(), report)
        invalid = copy.deepcopy(self.data)
        del invalid["streams"][0]["labels"]
        with self.assertRaisesRegex(ValueError, "streams"):
            self.build(fetch=invalid.__getitem__)
        self.assertEqual(self.feed.read_bytes(), feed)
        self.assertEqual(self.report.read_bytes(), report)
        invalid = copy.deepcopy(self.data)
        invalid["blocklist"] = []
        with self.assertRaisesRegex(ValueError, "blocklist"):
            self.build(fetch=invalid.__getitem__)
        self.assertEqual(self.feed.read_bytes(), feed)
        self.assertEqual(self.report.read_bytes(), report)

    def test_owner_removal_takes_effect_even_when_api_is_down(self):
        self.approve(self.approval())
        self.build()
        generated_at = self.read_feed()["generated_at"]
        self.approve()

        def outage(_name):
            raise OSError("offline")

        with self.assertRaises(OSError):
            self.build(fetch=outage)
        self.assertEqual(self.read_feed()["channels"], [])
        self.assertEqual(self.read_feed()["generated_at"], generated_at)

    def test_stream_feed_selects_matching_guide_and_logo(self):
        self.approve(self.approval(logo=LOGO))
        self.data["streams"][0]["feed"] = "Special"
        self.data["guides"].append({
            "channel": "News.it", "feed": "Special", "site": "guide.example", "site_id": "special",
        })
        self.data["logos"].append({
            "channel": "News.it", "feed": "Special", "in_use": True, "url": LOGO + "?new",
        })
        self.build()
        self.assertEqual(self.read_feed()["channels"][0]["guide_key"], "special")
        self.assertIsNone(self.read_feed()["channels"][0]["logo"])
        self.assertEqual(self.logo_checks, [])

    def test_publishes_approved_sportitalia_url_after_probing_origin(self):
        self.data["streams"][0]["url"] = SPORTITALIA
        self.approve(self.approval(stream=SPORTITALIA))

        def request(url, *, limit, segment=False):
            if url == SPORTITALIA:
                raise live.HTTPRedirect(SPORTITALIA_ORIGIN)
            return MEDIA if segment else LIVE_PLAYLIST

        self.assertEqual(self.build(probe_stream=lambda url: live.probe(url, request)), (1, 1, 0))
        self.assertEqual(self.read_feed()["channels"][0]["stream"], SPORTITALIA)


class ProbeTests(unittest.TestCase):
    def test_master_playlist_and_first_media_segment(self):
        paths = {
            STREAM: b"#EXTM3U\n#EXT-X-STREAM-INF:BANDWIDTH=400000\n720.m3u8\n",
            STREAM.replace("index.m3u8", "720.m3u8"): (
                b"#EXTM3U\n#EXT-X-TARGETDURATION:6\n#EXTINF:6,\nchunk-1.ts\n#EXTINF:6,\nchunk-2.ts\n"
            ),
            STREAM.replace("index.m3u8", "chunk-1.ts"): (b"\x47" + 187 * b"\0") * 2,
        }
        seen = []

        def request(url, *, limit, segment=False):
            seen.append((url, segment))
            return paths[url]

        live.probe(STREAM, request)
        self.assertEqual(seen, [(url, url.endswith(".ts")) for url in paths])

    def test_approved_initial_302_rebases_relative_hls_to_verified_origin(self):
        for path in (SPORTITALIA_PATH, SOLOCALCIO_PATH):
            for host in ("origin-001.streamup.eu", "origin-003.b-cdn.net"):
                with self.subTest(path=path, host=host):
                    source = "https://distribution.sportitalialive.it" + path
                    target = "https://" + host + path
                    directory = target.rsplit("/", 1)[0]
                    responses = {
                        target: b"#EXTM3U\n#EXT-X-STREAM-INF:BANDWIDTH=400000\n720.m3u8\n",
                        directory + "/720.m3u8": LIVE_PLAYLIST,
                        directory + "/chunk-1.ts": MEDIA,
                    }
                    seen = []

                    def request(url, *, limit, segment=False):
                        seen.append((url, segment))
                        if url == source:
                            raise live.HTTPRedirect(target)
                        return responses[url]

                    live.probe(source, request)
                    self.assertEqual(seen, [
                        (source, False), (target, False),
                        (directory + "/720.m3u8", False), (directory + "/chunk-1.ts", True),
                    ])

    def test_other_redirect_targets_and_initial_urls_are_rejected(self):
        pairs = [
            (SPORTITALIA, target) for target in (
                "//origin-001.streamup.eu" + SPORTITALIA_PATH,
                "http://origin-001.streamup.eu" + SPORTITALIA_PATH,
                "https://origin-002.streamup.eu" + SPORTITALIA_PATH,
                "https://origin-001.streamup.eu:443" + SPORTITALIA_PATH,
                "https://origin-001.streamup.eu:8443" + SPORTITALIA_PATH,
                "https://origin-001.streamup.eu" + SOLOCALCIO_PATH,
                SPORTITALIA_ORIGIN + "?",
                SPORTITALIA_ORIGIN + "?token=1",
                SPORTITALIA_ORIGIN + "#fragment",
            )
        ] + [
            (source, SPORTITALIA_ORIGIN) for source in (STREAM, SPORTITALIA_ORIGIN, SPORTITALIA + "?token=1")
        ]
        for source, target in pairs:
            with self.subTest(source=source, target=target):
                request = MagicMock(side_effect=live.HTTPRedirect(target))
                with self.assertRaises(live.HTTPRedirect):
                    live.probe(source, request)
                request.assert_called_once_with(source, limit=live.PLAYLIST_LIMIT)

    def test_second_hop_nested_and_segment_redirects_are_rejected(self):
        redirected = live.HTTPRedirect(SPORTITALIA_ORIGIN)
        master = b"#EXTM3U\n#EXT-X-STREAM-INF:BANDWIDTH=400000\n720.m3u8\n"
        for responses in (
            [redirected, redirected],
            [redirected, master, redirected],
            [redirected, LIVE_PLAYLIST, redirected],
            [master.replace(b"720.m3u8", b"playlist.m3u8"), redirected],
        ):
            with self.subTest(responses=responses):
                request = MagicMock(side_effect=responses)
                with self.assertRaises(live.HTTPRedirect):
                    live.probe(SPORTITALIA, request)
                self.assertEqual(request.call_count, len(responses))

    def test_redirected_playlist_children_cannot_leave_the_verified_origin(self):
        playlist = LIVE_PLAYLIST.replace(b"chunk-1.ts", SPORTITALIA.encode())
        request = MagicMock(side_effect=[live.HTTPRedirect(SPORTITALIA_ORIGIN), playlist])
        with self.assertRaisesRegex(ValueError, "leaves the approved hostname"):
            live.probe(SPORTITALIA, request)
        self.assertEqual(request.call_count, 2)

    def test_public_reader_surfaces_only_unambiguous_302_without_following_it(self):
        for status, locations, error in (
            (302, [SPORTITALIA_ORIGIN], live.HTTPRedirect),
            (302, [], ValueError),
            (302, [SPORTITALIA_ORIGIN, STREAM], ValueError),
            (307, [SPORTITALIA_ORIGIN], ValueError),
        ):
            with self.subTest(status=status, locations=locations):
                response = MagicMock(status=status, headers=HTTPMessage())
                for location in locations:
                    response.headers.add_header("Location", location)
                connection = MagicMock()
                connection.getresponse.return_value.__enter__.return_value = response
                with patch.object(live, "PublicHTTPSConnection", return_value=connection) as opener:
                    with self.assertRaises(error) as failure:
                        live.read_https(SPORTITALIA, limit=live.PLAYLIST_LIMIT)
                self.assertIs(type(failure.exception), error)
                opener.assert_called_once()
                connection.request.assert_called_once_with("GET", SPORTITALIA_PATH, headers={})
                response.read.assert_not_called()
                connection.close.assert_called_once()

    def test_probe_rejects_bad_playlist_segment_and_off_host_references(self):
        media = b"#EXTM3U\n#EXT-X-TARGETDURATION:6\n#EXTINF:6,\n"
        for playlist, segment in (
            (b"<html>Error</html>", b""),
            (media + b"//other.example/chunk.ts\n", b""),
            (media + b"chunk.ts\n", b"<html>Login</html>"),
            (media + b"chunk.ts\n#EXT-X-ENDLIST\n", b""),
            (media + b"#EXT-X-KEY:METHOD=AES-128,URI=\"key\"\nchunk.ts\n", b""),
        ):
            with self.subTest(playlist=playlist), self.assertRaises(ValueError):
                live.probe(STREAM, lambda url, **kwargs: segment if kwargs.get("segment") else playlist)

    def test_dns_rejects_mixed_public_and_nonpublic_addresses(self):
        for unsafe in ("127.0.0.1", "169.254.169.254", "224.1.1.1", "::ffff:192.168.0.1"):
            records = [(0, 0, 0, "", (ip, 443)) for ip in ("8.8.8.8", unsafe)]
            with self.subTest(address=unsafe), patch.object(live.socket, "getaddrinfo", return_value=records):
                with self.assertRaises(ValueError):
                    live.public_addresses("tv.broadcaster.example")


if __name__ == "__main__":
    unittest.main()
