import json
import subprocess
from pathlib import Path
import tempfile
import unittest
from unittest.mock import patch

import cache_media as media
import cache_policy as policy
import cache_subtitles as subtitles
import cache_uhd as uhd
from cache_server import Service
from test_cache import CURRENT, FILM_ITEM, NEXT


class NativeRepair(unittest.TestCase):
    def setUp(self):
        trial = tempfile.TemporaryDirectory()
        self.addCleanup(trial.cleanup)
        root = Path(trial.name)
        (root/'stremio-up.json').write_text(json.dumps({'torrentioFilters': 'providers=yts|language=italian'}))
        self.service = Service(root, dict(lan='10.77.0.21', clients=['10.77.0.22'], token='a'*48))
        self.addCleanup(self.service.search_pool.shutdown)
        self.now = 1_800_000_000
        self.state = self.service.state
        self.state.now = lambda: self.now
        self.id = CURRENT['id']
        self.state.update([CURRENT], {}, [], [], set())
        self.source = self.state.file(self.id)
        self.source.write_bytes(b'original')
        self.signature = self.state.file_signature(self.id)
        self.caption = subtitles.sidecar(self.source, 'ita')
        self.caption.write_bytes(b'WEBVTT original')
        self.state.record_language(self.id, self.signature, 'ita')
        self.state.record_quality(self.id, 'quality', self.signature, dict(height=480, hdr=False))
        self.service.trakt_ok.set()
        budget = patch.object(self.state, 'budget', return_value=True)
        self.budget = budget.start()
        self.addCleanup(budget.stop)

    def test_retained_episode_and_movie_upgrade_without_requeueing(self):
        movie = FILM_ITEM['id']
        self.state.update([], {}, [FILM_ITEM], [], set())
        self.state.file(movie).write_bytes(b'film')
        self.state.movie_checks[movie] = self.state.file_signature(movie), FILM_ITEM['runtime']
        for key in (self.id, movie):
            self.state.record_quality(key, 'quality', self.state.file_signature(key), dict(height=1080))
        for key in (movie, self.id):
            job = self.state.take_quality_repair(native_uhd=True)
            self.assertEqual(job[0]['id'], key)
            self.assertTrue(job[0]['native_uhd'])
            def acquire(item, addon, work, commit, *args, **opts):
                self.assertEqual(opts['minimum_height'], 2160)
                staged = work/'staged.mp4'
                staged.write_bytes(b'checked UHD')
                self.assertTrue(commit(staged, dict(height=2160, hdr=False), 1200))
            with patch.object(media, 'acquire', side_effect=acquire), patch.object(media, 'probe'):
                self.service.upgrade_quality(*job, media.PORT_PAIRS[0])
            self.state.retire_native_fallbacks()
            self.assertEqual(self.state.quality(key)['height'], 1080)
            self.assertTrue(self.state.native_picture(key))
        self.assertEqual(self.state.ordered(), [movie])
        self.assertTrue(self.state.claim(movie, 'movie-session', 'start'))
        self.assertEqual(self.state.select_native(movie, 'movie-session'), 'uhd')
        self.assertTrue(self.state.report_native(movie, 'movie-session', True))
        self.assertTrue(self.state.claim(movie, 'movie-session', 'stop'))
        self.state.retire_native_fallbacks()
        self.assertTrue(self.state.ready(movie))
        self.assertEqual(self.state.quality(movie)['height'], 2160)

    def test_released_item_is_excluded_even_if_still_on_disk(self):
        self.state.record_quality(self.id, 'quality', self.signature, dict(height=1080))
        self.state.db['released'] = [self.id]
        self.assertIsNone(self.state.take_quality_repair(native_uhd=True))

    def test_incomplete_uhd_retries_after_cooldown_without_replacing_hd(self):
        self.state.record_quality(self.id, 'quality', self.signature, dict(height=1080))
        choice = ((0, 2160), 'a'*40, 0, 3_000_000_000)
        with patch.object(media, 'probe'), patch.object(media, 'candidates', return_value=[choice]), \
                patch.object(media, 'download_source', return_value=None), \
                patch.object(media, 'toastflix_sources', return_value=[]):
            self.service.upgrade_quality(*self.state.take_quality_repair(native_uhd=True),
                                         media.PORT_PAIRS[0])
        self.assertEqual(self.source.read_bytes(), b'original')
        self.assertEqual(self.state.db['quality_retries'][self.id][1:],
                         [1, self.now + media.INCOMPLETE_TRANSFER_COOLDOWN])
        self.assertIsNone(self.state.take_quality_repair(native_uhd=True))
        self.now += media.INCOMPLETE_TRANSFER_COOLDOWN
        self.assertIsNotNone(self.state.take_quality_repair(native_uhd=True))

    def test_uhd_recovers_after_three_attempts_and_old_six_hour_timer(self):
        self.state.record_quality(self.id, 'quality', self.signature, dict(height=1080))
        self.state.db['quality_retries'] = {self.id: [list(self.signature), 3, self.now + 21600]}
        self.state.persist()
        def restart():
            return policy.State(self.state.path, self.state.media, lambda: self.now)
        state = restart()
        self.assertIsNone(state.take_quality_repair(native_uhd=True))
        self.now += 3600
        self.assertIsNotNone(state.take_quality_repair(native_uhd=True))
        state = restart()
        self.assertIsNone(state.take_quality_repair(native_uhd=True))
        self.now += 3600
        self.assertIsNotNone(state.take_quality_repair(native_uhd=True))

    def test_paused_episode_precedes_fresh_movie_but_respects_cooldown(self):
        movie = FILM_ITEM['id']
        self.state.update([], {}, [FILM_ITEM], [], set())
        self.state.file(movie).write_bytes(b'film')
        self.state.movie_checks[movie] = self.state.file_signature(movie), FILM_ITEM['runtime']
        for key in (movie, self.id):
            self.state.record_quality(key, 'quality', self.state.file_signature(key), dict(height=1080))
        partial = self.service.work/('paused-uhd-' + self.id + '-' + 'a'*64)
        partial.write_bytes(b'prefix')
        self.state.db['quality_retries'] = {self.id: [list(self.signature), 3, self.now + 21600]}
        self.state.persist()
        self.state = self.service.state = policy.State(self.state.path, self.state.media, lambda: self.now)
        self.state.movie_checks[movie] = self.state.file_signature(movie), FILM_ITEM['runtime']
        self.state.budget = self.budget
        job = self.state.take_quality_repair(native_uhd=True)
        self.assertEqual(job[0]['id'], self.id)
        with patch.object(media, 'probe'), patch.object(media, 'acquire', side_effect=media.Interrupted):
            self.service.upgrade_quality(*job, media.PORT_PAIRS[0])
        self.assertEqual(self.state.db['quality_retries'][self.id][1:], [3, self.now + 60])
        self.assertEqual(self.state.take_quality_repair(native_uhd=True)[0]['id'], movie)

    def test_inbox_timeouts_do_not_consume_network_attempts(self):
        self.state.record_quality(self.id, 'quality', self.signature, dict(height=1080))
        inbox = self.service.directory/'native-uhd'
        inbox.mkdir()
        raw = inbox/(self.id + '.mp4')
        raw.write_bytes(b'local')
        spent = [list(self.signature), policy.QUALITY_ATTEMPTS, self.now + 3600]
        self.state.db['quality_retries'] = {self.id: spent.copy()}
        def take():
            return self.state.take_quality_repair(native_uhd=True)
        with (patch.object(media, 'acquire') as network, patch.object(media, 'probe'),
              patch.object(uhd, 'prepare_native_uhd', side_effect=[
                  subprocess.TimeoutExpired('ffprobe', 15), None, None]) as prepare):
            self.service.upgrade_quality(*take(), media.PORT_PAIRS[0])
            self.assertIsNone(take())
            self.now += 901
            self.service.upgrade_quality(*take(), media.PORT_PAIRS[0])
            self.now += 900
            self.assertIsNone(take())
            raw.write_bytes(b'new local file')
            self.service.upgrade_quality(*take(), media.PORT_PAIRS[0])
            self.assertEqual(prepare.call_count, 3)
            network.assert_not_called()
        self.assertEqual(self.state.db['quality_retries'][self.id], spent)
        self.assertEqual(self.source.read_bytes(), b'original')

    def test_local_uhd_after_network_exhaustion_preserves_hd(self):
        self.state.record_quality(self.id, 'quality', self.signature, dict(height=1080))
        inbox = self.service.directory/'native-uhd'
        inbox.mkdir()
        (inbox/(self.id + '.mp4')).write_bytes(b'local')
        self.state.db['quality_retries'] = {self.id: [list(self.signature), policy.QUALITY_ATTEMPTS, 0]}
        def prepare(source, original, raw, trial, *args):
            staged = trial/'checked.mp4'
            staged.write_bytes(b'checked')
            return staged, dict(height=2160, hdr=False), 1200
        with (patch.object(uhd, 'prepare_native_uhd', side_effect=prepare),
              patch.object(media, 'acquire') as network, patch.object(media, 'probe')):
            self.service.upgrade_quality(*self.state.take_quality_repair(native_uhd=True),
                                         media.PORT_PAIRS[0])
            network.assert_not_called()
        self.assertNotIn(self.id, self.state.downloads)
        self.assertTrue(self.state.native_picture(self.id))
        self.assertEqual(self.source.read_bytes(), b'original')

    def test_transfer_time_tracks_size_with_bounds(self):
        self.assertEqual(media.transfer_timeout(50_000_000), 1800)
        self.assertGreater(media.transfer_timeout(9_000_000_000), 3600)
        self.assertEqual(media.transfer_timeout(20_000_000_000), 24 * 3600)

    def test_existing_uhd_is_checked_before_network_and_not_promoted(self):
        self.state.record_quality(self.id, 'quality', self.signature, dict(height=1080))
        alternate = self.state.picture_file(self.id)
        alternate.write_bytes(b'old UHD')
        self.state.db['pictures'] = {self.id: dict(base=self.signature, kind='uhd',
                                                    file=self.state.signature(alternate))}
        def prepare(source, original, raw, trial, *args):
            self.assertEqual(raw, alternate)
            staged = trial/'checked.mp4'
            staged.write_bytes(b'remux')
            return staged, dict(height=2160, hdr=False), 1200
        with patch.object(uhd, 'prepare_native_uhd', side_effect=prepare), \
                patch.object(media, 'acquire') as acquire, patch.object(media, 'probe'):
            self.service.upgrade_quality(*self.state.take_quality_repair(native_uhd=True),
                                         media.PORT_PAIRS[0])
            acquire.assert_not_called()
        self.state.retire_native_fallbacks()
        self.assertEqual(self.source.read_bytes(), b'original')
        self.assertEqual(alternate.read_bytes(), b'remux')
        self.assertTrue(self.state.native_picture(self.id))

    def test_selects_sd_and_known_sd_upscales_only(self):
        for quality, eligible in (
                (dict(height=720), False),
                (dict(height=2160, upscaled=True, sourceHeight=1080), False),
                (dict(height=2160, upscaled=True, sourceHeight=480), True)):
            self.state.db['quality'][self.id] = dict(quality, file=self.signature)
            self.assertEqual(self.state.take_quality_repair() is not None, eligible)

    def test_attempts_are_bounded_and_survive_restart(self):
        for _ in range(policy.QUALITY_ATTEMPTS):
            self.assertIsNotNone(self.state.take_quality_repair())
            self.state = policy.State(self.state.path, self.state.media, lambda: self.now)
            self.assertIsNone(self.state.take_quality_repair())
            self.now += policy.QUALITY_RETRY
        self.assertIsNone(self.state.take_quality_repair())
        staged = self.service.work/'changed.mp4'
        staged.write_bytes(b'changed SD source')
        staged.replace(self.source)
        self.state.record_quality(self.id, 'quality', self.state.file_signature(self.id), dict(height=480))
        self.assertIsNotNone(self.state.take_quality_repair())

    def test_only_queued_episodes_are_repaired(self):
        self.state.update([NEXT], {}, [FILM_ITEM], [], set())
        movie = FILM_ITEM['id']
        self.state.file(movie).write_bytes(b'SD movie')
        signature = self.state.file_signature(movie)
        self.state.movie_checks[movie] = signature, FILM_ITEM['runtime']
        self.state.record_quality(movie, 'quality', signature, dict(height=480))
        self.assertIsNone(self.state.take_quality_repair())
        self.state.update([CURRENT], {}, [FILM_ITEM], [], set())
        self.assertIsNotNone(self.state.take_quality_repair())

    def attempt(self, *, interrupt=None):
        def acquire(item, addon, work, commit, interrupted, budget, ports, rates, **options):
            self.assertEqual(options['minimum_height'], 720)
            self.assertTrue(budget(100))
            staged = work/'staged.mp4'
            staged.write_bytes(b'verified native HD')
            verified = self.state.signature(staged), dict(height=720, hdr=False)
            if interrupt:
                interrupt(staged)
            if not commit(staged, verified, 1200):
                raise media.Interrupted()
            return ('fixture',)

        with patch.object(media, 'acquire', side_effect=acquire), patch.object(media, 'probe'):
            self.service.upgrade_quality(*self.state.take_quality_repair(), media.PORT_PAIRS[0])
        self.assertNotIn(self.id, self.state.downloads)
        self.assertEqual(self.caption.read_bytes(), b'WEBVTT original')

    def test_service_swaps_only_when_idle_and_keeps_captions_and_language(self):
        self.attempt()
        self.assertEqual(self.source.read_bytes(), b'verified native HD')
        signature = self.state.file_signature(self.id)
        self.assertEqual(self.state.db['language_versions'][self.id], [list(signature), 'ita'])
        self.assertEqual(self.state.quality(self.id), dict(height=720, hdr=False))

    def test_lease_acquired_during_staging_preserves_original(self):
        self.attempt(interrupt=lambda _: self.state.db['leases'].update(
            tv=dict(id=self.id, until=self.now + 60)))
        self.assertEqual(self.state.file_signature(self.id), self.signature)
        self.assertEqual(self.state.db['quality_retries'][self.id][1], 0)

    def test_foreground_demand_during_staging_preserves_original_and_retry(self):
        self.attempt(interrupt=lambda _: self.state.update([CURRENT, NEXT], {}, [], [], set()))
        self.assertEqual(self.state.file_signature(self.id), self.signature)
        self.assertEqual(self.state.db['quality_retries'][self.id][1], 0)

    def test_insufficient_publish_budget_keeps_original(self):
        self.attempt(interrupt=lambda _: setattr(self.budget, 'return_value', False))
        self.assertEqual(self.state.file_signature(self.id), self.signature)

    def test_atomic_rename_failure_keeps_original(self):
        replace = policy.os.replace

        def fail_media(source, target):
            if target == self.source:
                raise OSError('fixture')
            replace(source, target)

        with patch.object(policy.os, 'replace', side_effect=fail_media):
            self.attempt()
        self.assertEqual(self.state.file_signature(self.id), self.signature)

    def test_stage_rejects_misalignment_lost_audio_and_no_detail_gain(self):
        base = dict(width=720, height=480, duration='1200', start_time='0')
        native = dict(base, width=1280, height=720, codec_name='h264', pix_fmt='yuv420p',
                      avg_frame_rate='24/1', bit_rate='2000000')
        audio = [dict(codec_name='aac', channels=channels, duration='1200', tags=dict(language=code))
                 for code, channels in [('ita', 2), ('eng', 6)]]
        original = (base, audio, [], 1200)
        raw = self.service.work/'raw.mp4'
        raw.write_bytes(b'fixture')

        def mux(args, stop, timeout):
            self.assertIn('0:a', args)
            self.assertEqual(args[args.index('-c:a') + 1], 'copy')
            Path(args[-1]).write_bytes(b'muxed')
            return True

        for offset, final_tracks, sharper, accepted in (
                (.125, audio, True, False), (0, audio[:1], True, False),
                (0, audio, False, False), (0, audio, True, True)):
            with self.subTest(offset=offset, tracks=len(final_tracks), sharper=sharper), \
                    patch.object(media, 'probe', side_effect=[
                        (native, [], [], 1200), (native, final_tracks, [], 1200)]), \
                    patch.object(media, 'alignment', return_value=(1, offset)), \
                    patch.object(media, 'run', side_effect=mux), \
                    patch.object(media, 'decode_sample', return_value=True), \
                    patch.object(uhd.picture, 'usable_source', return_value=True), \
                    patch.object(uhd.picture, 'improves_detail', return_value=sharper):
                result = uhd.prepare_native_repair(self.source, original, raw, self.service.work, lambda: False)
            self.assertEqual(result is not None, accepted)

    def test_waiting_for_space_does_not_burn_quality_attempts_and_recovers_on_free_space(self):
        low = type('D', (), {'free': policy.FREE + 500_000_000})()
        recovered = type('D', (), {'free': policy.FREE + policy.DISK_RECOVERY_HEADROOM + 1})()
        with patch.object(policy.shutil, 'disk_usage', return_value=low), \
                patch.object(media, 'probe'), patch.object(media, 'acquire', side_effect=media.WaitingForSpace):
            for _ in range(policy.QUALITY_ATTEMPTS):
                job = self.state.take_quality_repair()
                self.assertIsNotNone(job)
                self.service.upgrade_quality(*job, media.PORT_PAIRS[0])
                self.assertEqual(self.state.db['quality_retries'][self.id][1], 0)
                self.assertIn(self.id, self.state.db['space_waiters'])
                self.assertTrue(self.state.db.get('disk_low'))
                self.now += 15 * 60 + 1
        with patch.object(policy.shutil, 'disk_usage', return_value=recovered):
            self.assertTrue(self.state.check_disk_recovery(self.service.work))
        self.assertEqual(self.state.db['quality_retries'][self.id][2], 0)
        self.assertEqual(self.state.db['space_waiters'], [])
        self.assertIsNone(self.state.db.get('disk_low'))
        self.assertIsNotNone(self.state.take_quality_repair())

    def test_hd_sources_tried_before_sd_fallback(self):
        sd = ((0, 576, 3, True, True, 200_000_000, 50), 's'*40, 0, 200_000_000)
        hd = ((0, 1080, 1, True, True, 900_000_000, 10), 'h'*40, 0, 900_000_000)
        order = []

        def download(choice, *args):
            order.append(choice[1])
            return None

        with patch.object(media, 'candidates', return_value=[hd, sd]), \
                patch.object(media, 'toastflix_sources', return_value=[]), \
                patch.object(media, 'download_source', side_effect=download):
            with self.assertRaises(media.Unavailable):
                media.acquire(CURRENT, 'fixture', self.service.work, lambda *_: False,
                              lambda: False, lambda _: True, media.PORT_PAIRS[0], None)
        self.assertEqual(order, ['h'*40, 's'*40])


if __name__ == '__main__':
    unittest.main()
