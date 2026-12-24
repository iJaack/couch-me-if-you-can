"""TV stream selection, cache lifecycle and compatibility with older clients."""

from contextlib import contextmanager
from http.client import HTTPConnection
from http.server import HTTPServer
from io import BytesIO
import json
from pathlib import Path
import tempfile
import threading
import unittest
from unittest.mock import patch

import cache_media as media
import cache_policy as policy
from cache_hls import PlaylistRelay
from cache_server import Service
from test_cache import CURRENT, NEXT, FILM_ITEM


MASTER = """#EXTM3U
#EXT-X-MEDIA:TYPE=AUDIO,GROUP-ID="en",LANGUAGE="en",URI="eng.m3u8"
#EXT-X-MEDIA:TYPE=AUDIO,GROUP-ID="it",LANGUAGE="it",URI="ita.m3u8"
#EXT-X-STREAM-INF:BANDWIDTH=4000000,RESOLUTION=1920x1080,CODECS="avc1.4d4028",AUDIO="it"
hd.m3u8
#EXT-X-STREAM-INF:BANDWIDTH=30000000,RESOLUTION=3840x2160,CODECS="hvc1",FRAME-RATE=60,VIDEO-RANGE=PQ,AUDIO="en"
big.m3u8
#EXT-X-STREAM-INF:BANDWIDTH=18000000,RESOLUTION=3840x2160,CODECS="hvc1",FRAME-RATE=60,VIDEO-RANGE=PQ,AUDIO="en"
hdr.m3u8
#EXT-X-STREAM-INF:BANDWIDTH=19000000,RESOLUTION=3840x2160,CODECS="hvc1",FRAME-RATE=120,VIDEO-RANGE=PQ,AUDIO="en"
hfr.m3u8
#EXT-X-STREAM-INF:BANDWIDTH=20000000,RESOLUTION=3840x2160,CODECS="dvh1",VIDEO-RANGE=PQ,AUDIO="en"
dv.m3u8
"""


class Sources(unittest.TestCase):
    def test_video_only_upgrade_prefers_available_source_over_audio_hint(self):
        def source(n, peers, language):
            return dict(name='Torrentio 2160p', title=f'👤 {peers} 💾 5 GB',
                        infoHash=str(n)*40, fileIdx=0,
                        behaviorHints=dict(filename=f'Example.S02E11.2160p.{language}.HEVC.mkv'))
        entries = [source(1, 1, 'ITA.ENG'), source(2, 45, 'ENG')]
        self.assertEqual(media.select(CURRENT, entries)[0][1], '1'*40)
        self.assertEqual(media.select(CURRENT, entries, minimum_height=2160)[0][1], '2'*40)

    def test_quality_respects_language_limits_and_donor_mode(self):
        def source(n, resolution, name, size):
            return dict(name=f'Torrentio {resolution}p', title=f'👤 20 💾 {size} GB',
                        infoHash=str(n)*40, fileIdx=0,
                        behaviorHints=dict(filename=f'Example.S02E11.{resolution}p.{name}.mkv'))

        entries = [source(1, 1080, 'ITA.x264', 1), source(2, 2160, 'ENG.HEVC', 5),
                   source(3, 2160, 'ITA.DV.x265', 5), source(4, 2160, 'ITA.x265', 12),
                   source(5, 2160, 'ITA.x264', 4)]
        self.assertEqual([x[1] for x in media.select(CURRENT, entries)], ['2'*40, '1'*40])
        italian = dict(CURRENT, preferred_language='ita')
        self.assertEqual(media.select(italian, entries)[0][1], '1'*40)
        for options in (dict(tv_picture=False), dict(donor=True)):
            self.assertEqual([x[1] for x in media.select(italian, entries, **options)], ['1'*40])

    def test_hls_prefers_native_hdr_within_target_and_respects_audio(self):
        def choose(preferred=None, target=20):
            relay = PlaylistRelay({}, media.TV_SOURCE_LIMIT, media.LANGUAGE_CODES,
                                  preferred, duration=600, target_mbps=target)
            return relay.select_variant(MASTER.splitlines())
        self.assertEqual(choose()[-1], 'hdr.m3u8')
        self.assertEqual(choose(target=None)[-1], 'big.m3u8')
        self.assertEqual(choose('ita')[-1], 'hd.m3u8')
        self.assertFalse(any('eng.m3u8' in line for line in choose('ita')))

    def test_episode_duration_limits_variant_before_fetching_segments(self):
        class Playlist(BytesIO):
            status = 200

        @contextmanager
        def child(url, byte_range):
            self.assertEqual(url, 'https://cdn.example.com/hdr.m3u8')
            yield Playlist(b'#EXTM3U\n#EXTINF:5000.0,\npart.ts\n#EXT-X-ENDLIST\n'), url

        relay = PlaylistRelay({}, media.TV_SOURCE_LIMIT, media.LANGUAGE_CODES, target_mbps=20)
        with patch.object(relay, 'open', child):
            relay.read_playlist(Playlist(MASTER.encode()), 'https://cdn.example.com/master.m3u8')
        self.assertEqual(relay.duration, 5000)
        self.assertIn(('https://cdn.example.com/hd.m3u8', True), relay.resources)
        self.assertNotIn(('https://cdn.example.com/hdr.m3u8', True), relay.resources)

    def test_episode_hls_prefers_hd_and_native_pass_requires_uhd(self):
        hd = PlaylistRelay({}, media.TV_SOURCE_LIMIT, media.LANGUAGE_CODES, prefer_hd=True)
        uhd = PlaylistRelay({}, media.TV_SOURCE_LIMIT, media.LANGUAGE_CODES,
                            duration=600, target_mbps=20, native_uhd=True)
        self.assertEqual(hd.select_variant(MASTER.splitlines())[-1], 'hd.m3u8')
        self.assertEqual(uhd.select_variant(MASTER.splitlines())[-1], 'hdr.m3u8')


class AutomaticDownloads(unittest.TestCase):
    def service(self, **settings):
        root = tempfile.TemporaryDirectory()
        self.addCleanup(root.cleanup)
        base = Path(root.name)
        (base/'stremio-up.json').write_text(json.dumps({'torrentioFilters': 'providers=yts|language=italian'}))
        svc = Service(base, dict(lan='10.77.0.21', clients=['10.77.0.22'], token='a'*48, **settings))
        self.addCleanup(svc.search_pool.shutdown)
        svc.trakt_ok.set()
        svc.state.update([CURRENT, NEXT], {}, [FILM_ITEM], [], set())
        svc.state.file(CURRENT['id']).write_bytes(b'existing')
        return svc

    def download(self, svc, item, *, accepted=True):
        identity = item['id']
        if item['kind'] == 'movie':
            svc.state.file(NEXT['id']).write_bytes(b'existing-next')

        def acquire(row, addon, work, commit, *args, **kwargs):
            self.assertEqual(row['id'], identity)
            staged = work/'ready.mp4'
            staged.write_bytes(b'checked')
            caption = work/'eng.vtt'
            caption.write_bytes(b'captions')
            self.assertEqual(commit(staged, {'eng': caption}, 8400 if accepted else 300), accepted)
            svc.stop.set()
            if not accepted:
                raise media.Interrupted()
            if svc.auto_4k:
                # The job is durable even if the worker exits during native TV preparation.
                saved = json.loads(svc.state.path.read_text())
                self.assertIn(identity, saved['auto_uhd'])
                self.assertIn(identity, svc.state.downloads)
            return ((), 'source', 0, 1000)

        with patch.object(media, 'acquire', side_effect=acquire) as attempt:
            svc.download(media.PORT_PAIRS[0], prefer_movies=item['kind'] == 'movie')
        attempt.assert_called_once()

    def test_only_new_successful_movies_and_episodes_are_enrolled(self):
        for item in (NEXT, FILM_ITEM):
            with self.subTest(kind=item['kind']):
                svc = self.service(tv_auto_4k=True, tv_upscale=True)
                self.assertFalse(svc.upscale)
                self.download(svc, item)
                key = item['id']
                self.assertTrue(svc.state.ready(key))
                self.assertIn(key, svc.state.pending_blends)
                saved = policy.State(svc.state.path, svc.media)
                self.assertEqual(saved.db['auto_uhd'], {
                    key: dict(source=list(saved.file_signature(key)), max_bytes=8400 * 770_000)})
        svc = self.service(tv_auto_4k=True)
        self.download(svc, FILM_ITEM, accepted=False)
        self.assertFalse(svc.state.db.get('auto_uhd'))

    def test_disabled_or_mistyped_flag_does_not_replace_downloads(self):
        for settings in ({}, dict(tv_auto_4k='true'), dict(tv_auto_4k=True, tv_picture=False)):
            with self.subTest(settings=settings):
                svc = self.service(**settings)
                self.download(svc, NEXT)
                self.assertFalse(svc.auto_4k)
                self.assertFalse(svc.state.db.get('auto_uhd'))

    def test_language_download_and_verified_audio_remux_keep_the_right_job(self):
        svc = self.service(tv_auto_4k=True)
        state = svc.state
        self.assertTrue(state.set_future_language(CURRENT['id'], 'eng'))
        self.download(svc, NEXT)
        key = NEXT['id']
        original = state.file_signature(key)
        staged, caption = svc.work/'blend.mp4', svc.work/'ita.vtt'
        staged.write_bytes(b'additional audio')
        caption.write_bytes(b'second caption')
        self.assertTrue(state.commit_blend(key, staged, 'ita', caption, 8400,
                                          language='eng', signature=original))
        saved = policy.State(state.path, svc.media)
        self.assertNotEqual(saved.file_signature(key), original)
        self.assertEqual(saved.db['auto_uhd'][key]['source'], list(saved.file_signature(key)))
        self.assertFalse(saved.replacement(key, saved.file_signature(key), 'eng'))
        self.assertEqual(set(saved.public()['items'][key]['subtitles']), {'ita', 'eng'})
        state.update([CURRENT], {}, [], [], {key})
        self.assertFalse(state.db['auto_uhd'])

    def test_local_track_reuse_only_follows_an_existing_job(self):
        for pending in (False, True):
            with self.subTest(pending=pending):
                svc = self.service(tv_auto_4k=True)
                state, key = svc.state, NEXT['id']
                state.file(key).write_bytes(b'local')
                original = state.file_signature(key)
                if pending:
                    state.db['auto_uhd'] = {key: dict(source=list(original), max_bytes=1000)}
                self.assertTrue(state.set_future_language(CURRENT['id'], 'ita'))

                def reuse(video, code, work, commit, *args):
                    staged, caption = work/'ready.mp4', work/'ita.vtt'
                    staged.write_bytes(b'local remux')
                    caption.write_bytes(b'captions')
                    svc.stop.set()
                    return commit(staged, {code: caption}, 600)

                with patch.object(media, 'reuse_language', side_effect=reuse), \
                        patch.object(media, 'acquire') as acquire:
                    svc.download(media.PORT_PAIRS[0])
                acquire.assert_not_called()
                self.assertNotEqual(original, state.file_signature(key))
                jobs = json.loads(state.path.read_text()).get('auto_uhd', {})
                self.assertEqual(key in jobs, pending)
                if pending:
                    self.assertEqual(jobs[key]['source'], list(state.file_signature(key)))


class TVCache(unittest.TestCase):
    def setUp(self):
        root = tempfile.TemporaryDirectory()
        self.addCleanup(root.cleanup)
        base = Path(root.name)
        (base/'stremio-up.json').write_text(json.dumps({'torrentioFilters': 'providers=yts|language=italian'}))
        self.svc = Service(base, dict(lan='10.77.0.21', clients=['10.77.0.22'], token='a'*48))
        self.addCleanup(self.svc.search_pool.shutdown)
        self.svc.trakt_ok.set()
        self.state = self.svc.state
        self.state.update([CURRENT, NEXT], {}, [], [], set())
        self.key = CURRENT['id']
        self.base = self.state.file(self.key)
        self.base.write_bytes(b'base')
        self.signature = self.state.file_signature(self.key)
        self.staged = self.svc.work/'staged.mp4'
        self.staged.write_bytes(b'original')
        self.space = self.enterContext(patch.object(policy.shutil, 'disk_usage'))
        self.space.return_value.free = policy.FREE + policy.CAP

    def reserve(self, size=8):
        return self.state.download_budget(self.key, size, self.svc.work, picture=True)

    def commit(self, kind='hdr'):
        return self.state.commit_picture(self.key, self.staged, kind, self.signature)

    def stage_native(self):
        self.assertTrue(self.state.download_budget(self.key, 8, self.svc.work, picture=True, native=True))
        self.assertTrue(self.state.commit_picture(self.key, self.staged, 'uhd', self.signature,
                                                  native_quality={'height': 2160, 'hdr': False}))
        self.state.finish(self.key)

    def test_native_fallback_survives_restart_and_both_profile_leases(self):
        peer = self.svc.secondary.state
        peer.update([CURRENT], {}, [], [], set())
        self.state.record_language(self.key, self.signature, 'ita')
        self.assertTrue(self.state.claim(self.key, 'ordinary-session', 'start'))
        self.stage_native()
        self.assertTrue(peer.claim(self.key, 'native-session', 'start'))
        self.assertFalse(peer.report_native(self.key, 'native-session', True))
        self.assertEqual(peer.select_native(self.key, 'native-session'), 'uhd')
        self.state.retire_native_fallbacks()
        self.assertEqual(self.base.read_bytes(), b'base')
        self.assertTrue(peer.report_native(self.key, 'native-session', True))
        restarted = policy.State(self.state.path, self.state.media)
        restarted.share_media(peer)
        restarted.retire_native_fallbacks()
        self.assertTrue(peer.claim(self.key, 'native-session', 'stop'))
        restarted.retire_native_fallbacks()
        self.assertEqual(self.base.read_bytes(), b'base')
        self.assertTrue(restarted.claim(self.key, 'ordinary-session', 'stop'))
        restarted.retire_native_fallbacks()
        self.assertEqual(self.base.read_bytes(), b'original')
        self.assertEqual(peer.quality(self.key)['height'], 2160)
        self.assertEqual(restarted.pending_caption(self.key), 'ita')
        self.assertFalse(restarted.picture_file(self.key).exists())

    def test_native_failure_on_close_keeps_hd_and_disables_native(self):
        self.stage_native()
        self.assertTrue(self.state.claim(self.key, 'native-session', 'start'))
        self.assertEqual(self.state.select_native(self.key, 'native-session'), 'uhd')
        self.assertTrue(self.state.report_native(self.key, 'native-session', True))
        self.assertTrue(self.state.claim(self.key, 'native-session', 'stop', uhd_failed=True))
        self.assertIsNone(self.state.playback_picture(self.key, upscale=True))
        self.state.retire_native_fallbacks()
        self.assertEqual(self.base.read_bytes(), b'base')
        self.assertFalse(self.state.picture_file(self.key).exists())

    def test_copy_is_bound_to_both_files_after_restart_and_counted_in_dashboard(self):
        self.assertTrue(self.reserve())
        self.assertEqual(self.svc.dashboard.snapshot()['items'][0]['status'], 'Ready')
        self.assertTrue(self.commit())
        self.assertEqual(self.svc.dashboard.snapshot()['bytes'], 12)
        state = policy.State(self.state.path, self.svc.media)
        self.assertEqual(state.picture(self.key), 'hdr')
        state.picture_file(self.key).write_bytes(b'changed')
        self.assertIsNone(state.picture(self.key))
        self.assertTrue(state.ready(self.key))
        state.remove_media(self.key)
        self.assertFalse(state.picture_file(self.key).exists())
        self.assertNotIn(self.key, state.db['pictures'])

    def test_viewer_replacement_and_invalid_outputs_prevent_swap(self):
        self.assertTrue(self.reserve(7))
        self.assertFalse(self.commit())
        self.assertTrue(self.reserve())
        self.assertFalse(self.commit('hfr'))
        self.assertTrue(self.state.claim(self.key, 'test-session', 'start'))
        self.assertFalse(self.commit())
        self.assertFalse(self.reserve())
        self.state.claim(self.key, 'test-session', 'stop')
        self.base.write_bytes(b'new cut')
        self.assertFalse(self.commit())
        self.assertIsNone(self.state.picture(self.key))
        self.assertTrue(self.state.ready(self.key))

    def test_space_floor_and_parallel_reservations_protect_primary_copies(self):
        self.space.return_value.free = policy.FREE + 7
        self.assertFalse(self.reserve())
        self.space.return_value.free = policy.FREE + policy.CAP
        with patch.object(policy, 'CAP', 4 + policy.SOURCE_LIMIT):
            self.assertTrue(self.reserve())
            self.assertFalse(self.state.download_budget(NEXT['id'], 100, self.svc.work))
            self.assertTrue(self.commit())
            self.state.finish(self.key)
            self.state.claim(self.key, 'test-session', 'start')
            self.assertFalse(self.state.download_budget(NEXT['id'], 100, self.svc.work))
            self.state.claim(self.key, 'test-session', 'stop')
            self.assertTrue(self.state.download_budget(NEXT['id'], 100, self.svc.work))
            self.assertIsNone(self.state.picture(self.key))
            self.assertEqual(self.base.read_bytes(), b'base')

    def test_impossible_download_keeps_idle_tv_copy(self):
        self.assertTrue(self.reserve())
        self.assertTrue(self.commit())
        self.state.finish(self.key)
        self.space.return_value.free = policy.FREE + 50
        self.assertFalse(self.state.download_budget(NEXT['id'], 100, self.svc.work))
        self.assertEqual(self.state.picture(self.key), 'hdr')
        self.assertEqual(self.state.picture_file(self.key).read_bytes(), b'original')

    def test_upgrade_failure_does_not_revoke_ready(self):
        audio = [dict(index=1, codec_name='aac', tags={'language': 'eng'})]
        with (patch.object(media, 'probe', return_value=({'codec_name': 'hevc'}, audio, [], 300)),
              patch.object(media.cache_picture, 'make_tv_copy', side_effect=RuntimeError) as encode):
            self.svc.upgrade_picture(CURRENT, self.staged, self.svc.work, 300, self.signature)
            self.assertEqual(encode.call_args.kwargs['target_mbps'], 20)
        self.state.finish(self.key)
        self.assertEqual(self.state.status(self.key), 'Ready')
        self.assertIsNone(self.state.picture(self.key))
        self.assertFalse(self.state.picture_reservations)

    def test_start_requires_explicit_capability_and_live_configuration(self):
        self.assertTrue(self.reserve())
        self.assertTrue(self.commit('upscaled'))
        with HTTPServer(('127.0.0.1', 0), self.svc.handler()) as server:
            worker = threading.Thread(target=server.serve_forever, args=(.01,), daemon=True)
            worker.start()
            def event(action='start', **extra):
                client = HTTPConnection('127.0.0.1', server.server_port, timeout=3)
                try:
                    body = dict(action=action, session='session-fixture', id=self.key, **extra)
                    client.request('POST', self.svc.prefix+'/api/event', json.dumps(body))
                    return json.loads(client.getresponse().read())
                finally:
                    client.close()
            try:
                self.assertEqual(event(tvPicture=True), {'ok': True})
                self.svc.upscale = True
                self.assertEqual(event(), {'ok': True})
                self.assertEqual(event(tvPicture=1), {'ok': True})
                self.assertEqual(event(tvPicture=True), {'ok': True, 'picture': 'upscaled'})
                self.svc.tv_picture = False
                self.assertEqual(event(tvPicture=True), {'ok': True})
                self.svc.tv_picture = True
                self.base.write_bytes(b'replacement')
                self.assertEqual(event(tvPicture=True), {'ok': True})
                self.assertEqual(event('stop'), {'ok': True})
                self.signature = self.state.file_signature(self.key)
                self.staged.write_bytes(b'native')
                self.stage_native()
                self.assertEqual(event(), {'ok': True})
                self.assertEqual(event('uhd-played'), {'ok': False})
                self.assertEqual(event('select-uhd'), {'ok': True})
                self.assertEqual(event('uhd-played'), {'ok': True})
                self.assertEqual(event(tvPicture=True), {'ok': True, 'picture': 'uhd', 'nativeUhd': True})
                self.assertEqual(event('stop', uhdFailed=True), {'ok': True})
                self.assertEqual(event(tvPicture=True), {'ok': True})
            finally:
                server.shutdown()
                worker.join(2)
