import tempfile
import threading
import unittest
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import Mock, patch

import cache_actions
import cache_media
import cache_policy


SHOW = dict(title='Fixture', ids=dict(trakt=12, imdb='tt1234567', slug='fixture'))
ITEMS = [dict(cache_policy.episode(SHOW, 1, n), aired=True, original_language='ja')
         for n in range(1, 7)]
FIRST, SECOND = (item['id'] for item in ITEMS[:2])


class ViewerActionsTests(unittest.TestCase):
    def setUp(self):
        directory = tempfile.TemporaryDirectory()
        self.addCleanup(directory.cleanup)
        self.root = Path(directory.name)
        self.media = self.root / 'media'
        self.media.mkdir()
        self.now = 1800000000
        self.reserved = set()
        self.main = self.actions('main')
        self.peer = self.actions('peer')
        self.main.state.share_media(self.peer.state)
        self.main.service.action_peer = self.peer
        self.peer.service.action_peer = self.main
        self.main.state.file(FIRST).write_bytes(b'playable HD')

    def actions(self, name):
        state = cache_policy.State(self.root / (name + '.json'), self.media, lambda: self.now)
        state.update(ITEMS, {'card': FIRST}, [], [], set())
        state.has_foreground_queue = Mock(return_value=False)
        service = SimpleNamespace(
            state=state, action_peer=None, active_viewer_actions=self.reserved,
            download_rates=cache_media.DownloadRates(self.root / 'rates.json'), trakt_ok=threading.Event(),
            stop=threading.Event(), work=self.root, tv_picture=True, upscale=False,
            dashboard=Mock(), addon='fixture', failed_sources=None)
        service.trakt_ok.set()
        result = cache_actions.Actions(service)
        result.tracks = Mock(return_value=(['eng'], ['eng']))
        return result

    def send(self, actions, kind, **options):
        return actions.command(dict(id=FIRST, action=kind, **options))

    def test_scoped_track_and_restart(self):
        self.assertFalse(self.main.status('e-77-1-1')['ok'])
        self.assertFalse(self.send(self.main, 'subtitles', language='jpn')['ok'])
        self.assertEqual(self.send(self.main, 'subtitles', language='original')['language'], 'jpn')
        self.assertTrue(self.send(self.main, 'subtitles', language='original')['ok'])
        self.assertFalse(self.peer.requests)
        reloaded = self.actions('main')
        key = self.main.key(FIRST, 'subtitles', 'jpn')
        self.assertEqual(set(reloaded.requests), {key})
        with reloaded.state.wake:
            task = reloaded.take()
        with patch.object(reloaded, 'subtitle', return_value=True) as subtitles:
            reloaded.perform(task, ())
        self.assertEqual(subtitles.call_args.args[2:4], ('jpn', 'subtitles'))
        self.assertEqual(reloaded.requests[key]['status'], 'verified')
        self.assertEqual(reloaded.state.file(FIRST).read_bytes(), b'playable HD')

    def test_peer_can_keep_4k_search_and_reservation_is_released(self):
        with patch.object(self.main, 'can_uhd', return_value=True), patch.object(
                self.peer, 'can_uhd', return_value=True):
            self.assertTrue(self.send(self.main, '4k')['ok'])
            self.assertTrue(self.send(self.peer, '4k')['ok'])
        with self.main.state.wake:
            task = self.main.take()
            self.assertIsNone(self.peer.take())

        def find(_title, _signature, _ports, stopped, _stage):
            self.assertTrue(self.send(self.main, 'stop-4k')['ok'])
            self.assertFalse(stopped())
            return True

        with patch.object(self.main, 'picture', side_effect=find):
            self.main.perform(task, ())
        key = self.main.key(FIRST, '4k')
        self.assertEqual(self.main.requests[key]['status'], 'cancelled')
        self.assertEqual(self.peer.requests[key]['status'], 'verified')
        self.assertFalse(self.reserved)
        self.assertEqual(self.main.state.file(FIRST).read_bytes(), b'playable HD')

    def test_prepare_requires_exact_still_eligible_review(self):
        with patch.object(self.main, 'upcoming', return_value=(ITEMS[1:5], None)):
            preview = self.main.status(FIRST, include_next=True)
            self.assertIn(SECOND, preview['prepare'])
            self.main.state.file(SECOND).write_bytes(b'now ready')
            self.assertFalse(self.send(self.main, 'prepare', episodes=preview['prepare'])['ok'])
            self.assertFalse(self.main.state.db.get('urgent'))
            preview = self.main.status(FIRST, include_next=True)
            self.assertTrue(self.send(self.main, 'prepare', episodes=preview['prepare'])['ok'])
            self.assertEqual(self.main.state.db['urgent'], preview['prepare'])

    def test_space_wait_and_audio_recheck_preserve_existing_file(self):
        self.assertTrue(self.send(self.main, 'audio-recheck', language='eng')['ok'])
        with self.main.state.wake:
            task = self.main.take()
        with patch.object(self.main, 'audio', side_effect=cache_media.WaitingForSpace) as audio:
            self.main.perform(task, ())
        audio.assert_called_once()
        self.assertTrue(audio.call_args.kwargs['replace'])
        status = self.main.requests[self.main.key(FIRST, 'audio-recheck', 'eng')]
        self.assertEqual(status['message'], 'Waiting for cache space')
        self.assertEqual(status['retryAt'], self.now + 900)
        self.assertEqual(self.main.state.file(FIRST).read_bytes(), b'playable HD')
        with self.main.state.wake:
            self.assertIsNone(self.main.take())

    def test_subtitle_only_donor_must_match_cut_and_never_replaces_video(self):
        state = self.main.state
        current = state.file(FIRST)
        safe = current.with_suffix('.jpn.vtt')
        previous = 'WEBVTT\n\n00:00:08.000 --> 00:00:11.000\nPrevious\n'
        safe.write_text(previous)
        base = ({}, [{'index': 1}], [], 60)
        donor = ({'codec_name': 'h264'}, [{'tags': {'language': 'jpn'}}], [], 61)
        base[0]['codec_name'] = 'h264'
        source = self.root / 'donor.mp4'
        verify_base = Mock(languages={'eng'})
        verify_donor = Mock(languages={'jpn'})

        def verify_caption(_video, _probe, trial, _item, _code, _execute, verify):
            self.assertIs(verify, verify_donor)
            path = trial / 'jpn.vtt'
            path.write_text('WEBVTT\n\n00:00:11.000 --> 00:00:14.000\nVerified\n')
            return path

        with patch.object(state, 'download_budget', return_value=True), \
                patch.object(cache_media, 'probe', side_effect=lambda path: base if path == current else donor), \
                patch.object(cache_media, 'candidates', return_value=[(None, None, None, 1000)]), \
                patch.object(cache_media, 'download_source', return_value=source), \
                patch.object(cache_media, 'alignment', side_effect=[None, (1, 1)]), \
                patch.object(cache_actions.captions, 'sync_verifier',
                             side_effect=lambda _ffmpeg, path, *_: verify_base if path == current else verify_donor), \
                patch.object(self.main, 'verified_caption', side_effect=verify_caption):
            args = (FIRST, state.file_signature(FIRST), 'jpn', 'recheck', (), lambda: False, Mock())
            self.assertFalse(self.main.subtitle(*args))
            self.assertEqual(safe.read_text(), previous)
            self.assertTrue(self.main.subtitle(*args))
        self.assertIn('00:00:10.000 --> 00:00:13.000', safe.read_text())
        self.assertEqual(current.read_bytes(), b'playable HD')

    def test_transfer_reports_only_live_measurements(self):
        path = self.root / 'incoming'
        path.write_bytes(b'12345')
        rates = self.main.service.download_rates
        with rates.reporting(FIRST):
            with patch('cache_media.time.monotonic', return_value=100):
                rates.observe(path, 20)
                self.assertEqual(rates.snapshot(FIRST)['bytes'], 5)
                self.assertIsNone(rates.snapshot(FIRST)['bytesPerSecond'])
            path.write_bytes(b'123456789')
            with patch('cache_media.time.monotonic', return_value=102):
                rates.observe(path, 20)
                self.assertEqual(rates.snapshot(FIRST)['bytesPerSecond'], 2)
            with patch('cache_media.time.monotonic', return_value=107):
                self.assertIsNone(rates.snapshot(FIRST))
