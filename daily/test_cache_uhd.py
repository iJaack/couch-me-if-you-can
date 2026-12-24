import shutil
import subprocess
import sys
import tempfile
import threading
import unittest
from pathlib import Path
from unittest.mock import patch

import cache_media as media
import cache_policy as policy
import cache_uhd as uhd


class NativeCandidateTests(unittest.TestCase):
    def test_frame_timeout_is_not_a_rejected_cut(self):
        with patch.object(media.subprocess, 'Popen') as start, \
                patch.object(media.time, 'monotonic', side_effect=[0, 121]):
            child = start.return_value.__enter__.return_value
            child.poll.return_value = None
            with self.assertRaises(subprocess.TimeoutExpired):
                media.match_frames('source', 5, 8, 16, Path('frames.raw'), lambda: False)
            child.terminate.assert_called_once()

    def test_native_frame_check_needs_a_consistent_peak_within_50ms(self):
        video = dict(avg_frame_rate='24000/1001')
        def check(offset, wrong=False):
            def frames(path, start, rate, count, output, interrupted):
                first = round(start * rate)
                if path == 'donor':
                    first += offset + (6 if wrong and start > 600 else 0)
                return tuple(bytes([(i * 73) % 251]) * media.FRAME_BYTES
                             for i in range(first, first + count))
            with patch.object(media, 'match_frames', side_effect=frames):
                return media.native_frame_offset('hd', 'donor', video, video,
                                                 [100, 300, 500, 700, 900], Path('.'), lambda: False)
        self.assertAlmostEqual(check(1), -1001/24000)
        self.assertAlmostEqual(check(-1), 1001/24000)
        self.assertIsNone(check(2))
        self.assertIsNone(check(1, wrong=True))

    def test_native_mkv_keeps_cached_audio_and_rejects_misaligned_cut(self):
        with tempfile.TemporaryDirectory() as directory:
            trial = Path(directory)
            source, raw = trial/'hd.mp4', trial/'donor.mkv'
            raw.write_bytes(b'donor')
            duration = 1200
            donor = dict(index=0, codec_name='hevc', profile='Main', pix_fmt='yuv420p',
                         width=3840, height=2160, avg_frame_rate='24/1', level=153,
                         tags={'DURATION': '00:20:00.000'})
            italian = dict(codec_name='aac', channels=2, duration='1200',
                           tags={'language': 'ita'}, disposition={'default': 1})
            english = dict(italian, tags={'language': 'eng'})
            original = (dict(codec_name='h264'), [italian], [], duration)

            def mux(args, _interrupted, _timeout):
                self.assertEqual(args[args.index('-map') + 1], '0:v:0')
                self.assertIn('1:a', args)
                self.assertIn('hvc1', args)
                Path(args[-1]).write_bytes(b'remuxed')
                return True

            with (patch.object(uhd.picture, 'usable_source', return_value=True),
                  patch.object(uhd.picture, '_frame_metadata', return_value={}),
                  patch.object(media, 'alignment', side_effect=[(1, .5), (1, 0), (1, 0)]),
                  patch.object(media, 'run', side_effect=mux) as remux,
                  patch.object(media, 'decode_sample', return_value=True) as decode,
                  patch.object(media, 'probe') as probe):
                probe.return_value = (donor, [english], [], duration)
                self.assertIsNone(uhd.prepare_native_uhd(source, original, raw, trial, lambda: False))
                remux.assert_not_called()
                output = dict(donor, duration='1200', tags={})
                probe.side_effect = [(donor, [english], [], duration), (output, [italian], [], duration),
                                     (donor, [english], [], duration), (output, [english], [], duration)]
                staged, quality, _ = uhd.prepare_native_uhd(source, original, raw, trial, lambda: False)
                self.assertEqual(staged.read_bytes(), b'remuxed')
                self.assertEqual(quality['height'], 2160)
                self.assertEqual([call.args[1] for call in decode.call_args_list], [5, 600, 1194])
                self.assertIsNone(uhd.prepare_native_uhd(source, original, raw, trial, lambda: False))


class CandidateTests(unittest.TestCase):
    def setUp(self):
        work = tempfile.TemporaryDirectory()
        self.addCleanup(work.cleanup)
        self.source = Path(work.name) / 'source.mp4'
        self.source.write_bytes(b'original')
        # A sparse 30 MB primary keeps the doubled-size ceiling above the 50 MB test budget.
        with self.source.open('r+b') as source:
            source.truncate(30_000_000)
        usable = patch.object(uhd.picture, 'usable_source', return_value=True)
        self.usable = usable.start()
        self.addCleanup(usable.stop)
        self.destination = Path(work.name) / 'stage.mp4'
        self.video = dict(codec_name='h264', width=1920, height=800, field_order='progressive',
                          avg_frame_rate='24000/1001', duration='60', pix_fmt='yuv420p')
        self.audio = [dict(codec_name='aac', channels=2, duration='60', bit_rate='192000',
                           tags={'language': lang}) for lang in ('ita', 'eng')]
        self.out = dict(self.video, codec_name='hevc', codec_tag_string='hvc1', profile='Main',
                        level=150, width=3840, height=2160, sample_aspect_ratio='1:1')

    def encode(self, budget=50_000_000):
        return uhd.encode(self.source, self.destination, budget, lambda: False)

    def test_scale_fits_display_aspect(self):
        self.assertIn('3840:h=1600,hwdownload,format=nv12,pad=3840:2160', uhd._scale(self.video))
        sd = dict(width=640, height=480)
        self.assertIn('2880:h=2160,hwdownload', uhd._scale(sd))
        self.assertEqual(uhd._scale(dict(sd, sample_aspect_ratio='4:3')),
                         'scale_vt=w=3840:h=2160,setsar=1')

    def test_track_changes_keep_the_upgraded_primary(self):
        self.assertTrue(media.copied_video(self.out, self.out))
        self.assertTrue(media.copied_video(self.video, self.video))
        for result in (self.video, dict(self.out, codec_tag_string='hev1'),
                       dict(self.out, height=1080), None):
            self.assertFalse(media.copied_video(self.out, result))

    def test_apple_stereo_fallback_retains_original_language_and_packets(self):
        unknown = dict(self.audio[0], channels=6, disposition={'default': 1})
        args, tracks = uhd._audio_plan([unknown, self.audio[1]])
        self.assertEqual(args.count('0:a:0'), 2)
        self.assertEqual([a['channels'] for a in tracks], [2, 6, 2])
        self.assertEqual([a['tags']['language'] for a in tracks], ['ita', 'ita', 'eng'])
        self.assertEqual(tracks[1]['disposition']['default'], 0)
        known = dict(unknown, channel_layout='5.1')
        self.assertEqual(uhd._audio_plan([known])[1], [known])

    def test_rejects_unsupported_or_unaffordable_source_before_encoding(self):
        for video, audio, budget in (
                (dict(self.video, color_transfer='smpte2084'), self.audio, 50_000_000),
                (self.video, [dict(self.audio[0], codec_name='ac3')], 50_000_000),
                (self.video, self.audio, 1_000)):
            with patch.object(media, 'probe', return_value=(video, audio, [], 60)), \
                    patch.object(media, 'run') as run:
                self.assertFalse(self.encode(budget))
                run.assert_not_called()
                self.assertFalse(self.destination.exists())

    def test_does_not_replace_preexisting_paths(self):
        with patch.object(media, 'probe', return_value=(self.video, self.audio, [], 60)), \
                patch.object(media, 'run') as run:
            self.destination = self.source
            self.assertFalse(self.encode())
            run.assert_not_called()
            self.assertEqual(self.source.read_bytes()[:8], b'original')

    def test_offline_encoder_keeps_demux_timestamps_without_real_time_drops(self):
        with patch.object(media, 'probe', return_value=(self.video, self.audio, [], 60)), \
                patch.object(media, 'run', return_value=False) as run:
            self.assertFalse(self.encode())
        command = run.call_args.args[0]
        for flag, value in (('-realtime', '0'), ('-fps_mode', 'passthrough'),
                            ('-enc_time_base', 'demux')):
            self.assertEqual(command[command.index(flag) + 1], value)

    def test_constant_quality_first_and_bitrate_only_near_the_ceiling(self):
        def write(size):
            def run(command, *args):
                self.destination.write_bytes(b'x' * size)
                return True
            return run

        for size, passes in ((1_000, 1), (49_000_000, 2)):
            with self.subTest(size=size), \
                    patch.object(media, 'probe', return_value=(self.video, self.audio, [], 60)), \
                    patch.object(media, 'run', side_effect=write(size)) as run, \
                    patch.object(uhd, 'verify', return_value=None):
                self.encode()
                self.assertEqual(run.call_count, passes)
                first = run.call_args_list[0].args[0]
                self.assertEqual(first[first.index('-q:v') + 1], str(uhd.QUALITY))
                self.assertNotIn('-maxrate:v', first)
                if passes == 2:
                    self.assertIn('-maxrate:v', run.call_args.args[0])

    def test_weak_or_sub_hd_primaries_are_not_upscaled(self):
        for video, usable in ((dict(self.video, width=1280, height=536), True),
                              (dict(self.video, width=960, height=400), True),
                              (self.video, False)):
            with self.subTest(height=video['height'], usable=usable), \
                    patch.object(media, 'probe', return_value=(video, self.audio, [], 60)), \
                    patch.object(media, 'run') as run:
                self.usable.return_value = usable
                if video['width'] == 1280:
                    self.encode()
                    run.assert_called()
                    continue
                self.assertFalse(self.encode())
                run.assert_not_called()
        self.usable.return_value = True

    def test_interruption_cleans_partial_output(self):
        with patch.object(media, 'probe', return_value=(self.video, self.audio, [], 60)), \
                patch.object(media, 'run', side_effect=media.Interrupted):
            self.assertFalse(self.encode())
            self.assertFalse(self.destination.exists())
            self.assertEqual(self.source.read_bytes()[:8], b'original')

    def test_oversized_candidate_is_removed_even_if_ffmpeg_succeeds(self):
        def overshoot(*args):
            with self.destination.open('wb') as output:
                output.truncate(50_000_001)
            return True

        with patch.object(media, 'probe', return_value=(self.video, self.audio, [], 60)), \
                patch.object(media, 'run', side_effect=overshoot):
            self.assertFalse(self.encode())
            self.assertFalse(self.destination.exists())

    def test_validation_rejects_bad_tracks_timing_and_late_decode(self):
        def write_candidate(*args):
            self.destination.write_bytes(b'candidate')
            return True

        for out, tracks in ((self.out, self.audio[::-1]), (self.out, self.audio[:1]),
                            (dict(self.out, nb_frames='12'), self.audio),
                            (self.out, [self.audio[0], dict(self.audio[1], start_time='.15')]),
                            (dict(self.out, duration='58'), self.audio),
                            (dict(self.out, avg_frame_rate='30/1'), self.audio),
                            (self.out, self.audio)):
            probes = [(self.video, self.audio, [], 60), (out, tracks, [], 60)]
            with patch.object(media, 'probe', side_effect=probes), \
                    patch.object(media, 'run', side_effect=write_candidate), \
                    patch.object(media, 'decode_sample', side_effect=[True, False]) as decode:
                self.assertFalse(self.encode())
                self.assertFalse(self.destination.exists())
                self.assertEqual(decode.call_count, 2 if out == self.out and tracks == self.audio else 0)

    @unittest.skipUnless(sys.platform == 'darwin' and shutil.which(media.FFMPEG)
                         and shutil.which(media.FFPROBE), 'Mini VideoToolbox required')
    def test_hardware_encode_preserves_cadence_and_aac(self):
        subprocess.run([
            media.FFMPEG, '-nostdin', '-v', 'error', '-y',
            '-f', 'lavfi', '-i', 'testsrc2=s=1920x800:r=24000/1001',
            '-f', 'lavfi', '-i', 'sine=frequency=440',
            '-f', 'lavfi', '-i', 'sine=frequency=660',
            '-map', '0:v', '-map', '1:a', '-map', '2:a', '-t', '1.001',
            '-c:v', 'libx264', '-c:a', 'aac', '-metadata:s:a:0', 'language=ita',
            '-metadata:s:a:1', 'language=eng', str(self.source)], timeout=30, check=True)
        self.assertTrue(self.encode())
        out, audio, _, _ = media.probe(self.destination)
        self.assertEqual((out['width'], out['height'], out['codec_tag_string'],
                          out['avg_frame_rate']), (3840, 2160, 'hvc1', '24000/1001'))
        self.assertEqual([a['tags']['language'] for a in audio], ['ita', 'eng'])
        frame = subprocess.check_output([
            media.FFMPEG, '-nostdin', '-v', 'error', '-i', str(self.destination), '-frames:v', '1',
            '-vf', 'scale=384:216', '-pix_fmt', 'gray', '-f', 'rawvideo', '-'], timeout=10)
        # A 2.4:1 picture has 28 black rows above and below at this scale.
        self.assertLess(max(frame[:26 * 384] + frame[-26 * 384:]), 10)
        self.assertGreater(max(frame[29 * 384:30 * 384]), 100)
        for index in (0, 1):
            def packets(path):
                return subprocess.check_output([
                    media.FFMPEG, '-nostdin', '-v', 'error', '-i', str(path), '-map',
                    f'0:a:{index}', '-c:a', 'copy', '-f', 'adts', '-'], timeout=10)
            self.assertEqual(packets(self.source), packets(self.destination))


class MigrationTests(unittest.TestCase):
    def setUp(self):
        root = tempfile.TemporaryDirectory()
        self.addCleanup(root.cleanup)
        base = Path(root.name)
        self.work = base/'work'
        self.work.mkdir()
        self.state = policy.State(base/'state.json', base/'media')
        self.state.media.mkdir()
        self.first, self.next = 'e-12-1-2', 'm-98'
        self.plan = base/'uhd-plan.json'
        self.progress = base/'uhd-progress.json'
        self.tested = self.work/'tested-uhd.mp4'
        self.tested.write_bytes(b'checked')
        self.jobs = {}
        for key in (self.first, self.next):
            self.state.db['items'][key] = dict(id=key, runtime=90)
            self.state.file(key).write_bytes(b'original')
            self.jobs[key] = dict(source=self.state.file_signature(key), max_bytes=1000)
        self.state.movie_checks[self.next] = self.jobs[self.next]['source'], 90
        self.jobs[self.first]['tested'] = self.state.signature(self.tested)
        self.state.record_language(self.first, self.jobs[self.first]['source'], 'eng')
        policy.save(self.plan, self.jobs)
        space = patch.object(policy.shutil, 'disk_usage')
        space.start().return_value.free = policy.FREE + 10_000
        self.addCleanup(space.stop)

    def run_queue(self):
        uhd.migrate(self.state, self.work, threading.Event(), threading.Lock())
        return policy.load(self.progress, {})['results']

    def test_pilot_failure_keeps_original_and_blocks_rest(self):
        with patch.object(uhd, 'verify', return_value=False), patch.object(uhd, 'encode') as encode:
            self.assertEqual(self.run_queue(), {self.first: 'validation'})
            encode.assert_not_called()
        self.assertEqual(self.state.file(self.first).read_bytes(), b'original')
        self.assertEqual(self.state.downloads, {})
        self.assertEqual(self.state.picture_reservations, {})

    def test_replaces_once_and_preserves_captions_language_and_movie_status(self):
        def encode(_, path, *args):
            path.write_bytes(b'4k')
            return True

        caption = self.state.file(self.first).with_suffix('.eng.vtt')
        caption.write_bytes(b'WEBVTT')
        with patch.object(uhd, 'verify', return_value=True) as verify, \
                patch.object(uhd, 'check_quality', return_value=True), \
                patch.object(uhd, 'encode', side_effect=encode) as encoder:
            for _ in range(2):
                self.assertEqual(self.run_queue(), {self.first: 'replaced', self.next: 'replaced'})
            self.assertEqual(encoder.call_count, 1)
            self.assertEqual(verify.call_count, 1)
        self.assertEqual(self.state.file(self.first).read_bytes(), b'checked')
        self.assertEqual(self.state.file(self.next).read_bytes(), b'4k')
        self.assertTrue(self.state.ready(self.next))
        self.assertEqual(caption.read_bytes(), b'WEBVTT')
        self.assertEqual(self.state.db['language_versions'][self.first],
                         [list(self.state.file_signature(self.first)), 'eng'])
        self.assertFalse(any(self.work.iterdir()))

    def test_capacity_active_playback_and_changed_pilot_cannot_replace(self):
        def attempt():
            return uhd._convert(self.state, self.work, self.first, self.jobs[self.first], lambda: False)

        with patch.object(policy, 'CAP', 100):
            self.assertEqual(attempt(), 'space')
        self.state.db['leases']['tv'] = dict(id=self.first, until=self.state.now()+60)
        self.assertEqual(attempt(), 'waiting')
        self.state.db['leases'].clear()
        self.tested.write_bytes(b'other contents')
        self.assertEqual(attempt(), 'changed')
        self.assertEqual(self.state.file(self.first).read_bytes(), b'original')

    def test_source_change_during_validation_does_not_replace_new_video(self):
        def change(*_):
            self.state.file(self.first).write_bytes(b'new download')
            return True

        with patch.object(uhd, 'verify', side_effect=change):
            self.assertEqual(uhd._convert(self.state, self.work, self.first, self.jobs[self.first],
                                          lambda: False), 'waiting')
        self.assertEqual(self.state.file(self.first).read_bytes(), b'new download')

    def test_quality_rejection_keeps_the_original_and_stops_pilot(self):
        with patch.object(uhd, 'verify', return_value=True), \
                patch.object(uhd, 'check_quality', return_value=False):
            self.assertEqual(self.run_queue(), {self.first: 'quality'})
        self.assertEqual(self.state.file(self.first).read_bytes(), b'original')


class AutomaticTests(unittest.TestCase):
    def setUp(self):
        root = tempfile.TemporaryDirectory()
        self.addCleanup(root.cleanup)
        base = Path(root.name)
        self.work = base/'work'
        self.work.mkdir()
        self.worker = threading.Lock()
        self.state = policy.State(base/'state.json', base/'media')
        self.state.media.mkdir()
        self.identity = 'e-12-1-2'
        self.state.db['items'][self.identity] = dict(id=self.identity)
        self.source = self.state.file(self.identity)
        self.source.write_bytes(b'original')
        self.job = dict(source=list(self.state.file_signature(self.identity)), max_bytes=1000)
        self.state.db['auto_uhd'] = {self.identity: self.job}
        self.state.persist()
        space = patch.object(policy.shutil, 'disk_usage')
        space.start().return_value.free = policy.FREE + 10_000
        self.addCleanup(space.stop)

    def run_pass(self, quality=True):
        stop = threading.Event()
        busy = self.worker.locked()

        def encode(_, path, *args):
            self.assertTrue(self.worker.locked())
            path.write_bytes(b'4k')
            return True

        def idle(timeout):
            self.assertGreater(timeout, 0)
            self.assertEqual(self.worker.locked(), busy)
            stop.set()

        with patch.object(self.state.wake, 'wait', side_effect=idle), \
                patch.object(uhd, 'encode', side_effect=encode) as encoder, \
                patch.object(uhd, 'check_quality', side_effect=quality if callable(quality) else [quality]):
            uhd.automatic(self.state, self.work, stop, self.worker)
        self.assertFalse(any(self.work.iterdir()))
        self.assertFalse(self.state.picture_reservations)
        return encoder.call_count

    def test_restart_converts_only_enrolled_primary_without_using_migration(self):
        other = self.state.file('m-12')
        other.write_bytes(b'keep')
        plan = self.work.parent/'uhd-plan.json'
        plan.write_bytes(b'private plan')
        self.state = policy.State(self.state.path, self.state.media)
        self.assertEqual(self.run_pass(), 1)
        self.assertEqual(self.source.read_bytes(), b'4k')
        self.assertEqual(other.read_bytes(), b'keep')
        self.assertNotIn(self.identity, policy.load(self.state.path, {}).get('auto_uhd', {}))
        self.assertEqual(plan.read_bytes(), b'private plan')
        self.assertFalse((plan.parent/'uhd-progress.json').exists())

    def test_waits_for_space_playback_and_downloads_then_recovers(self):
        with self.worker:
            self.assertEqual(self.run_pass(), 0)
        with patch.object(policy, 'CAP', 100):
            self.assertEqual(self.run_pass(), 0)
        self.state.db['leases']['tv'] = dict(id=self.identity, until=self.state.now()+60)
        self.assertEqual(self.run_pass(), 0)
        self.state.db['leases'].clear()
        self.state.downloads[self.identity] = 123
        self.assertEqual(self.run_pass(), 0)
        self.assertEqual(self.state.downloads.pop(self.identity), 123)
        self.state.db['up'] = [self.identity]
        self.state.db['future_languages'] = {'12': dict(after=[1, 1], language='ita')}
        self.assertEqual(self.run_pass(), 0)
        self.state.db['future_languages'].clear()
        self.assertEqual(self.source.read_bytes()[:8], b'original')
        self.assertEqual(self.run_pass(), 1)

    def test_native_picture_takes_precedence_after_pending_audio_work(self):
        self.state.picture_file(self.identity).write_bytes(b'native')
        self.state.pending_blends[self.identity] = object()
        self.assertEqual(self.run_pass(), 0)
        self.assertIn(self.identity, self.state.db['auto_uhd'])
        self.state.pending_blends.clear()
        self.assertEqual(self.run_pass(), 0)
        self.assertNotIn(self.identity, self.state.db.get('auto_uhd', {}))
        self.assertEqual(self.source.read_bytes()[:8], b'original')

    def test_interrupted_quality_retries_but_rejection_does_not(self):
        def play(*args):
            self.state.db['leases']['tv'] = dict(id=self.identity, until=self.state.now()+60)
            self.assertTrue(args[-1]())
            self.state.db['leases'].clear()
            return False

        self.assertEqual(self.run_pass(play), 1)
        self.assertEqual(self.run_pass(media.Interrupted), 1)
        self.assertFalse(self.state.downloads)
        self.assertEqual(self.run_pass(False), 1)
        self.assertEqual(self.run_pass(), 0)
        self.assertEqual(self.source.read_bytes()[:8], b'original')
        self.assertFalse(policy.load(self.state.path, {}).get('auto_uhd'))

    def test_failure_does_not_remove_new_job_and_changed_source_is_never_used(self):
        def change(*_):
            self.source.write_bytes(b'new download')
            self.state.db['auto_uhd'][self.identity] = dict(
                self.job, source=list(self.state.file_signature(self.identity)))
            raise subprocess.TimeoutExpired('quality', 5)

        self.assertEqual(self.run_pass(change), 1)
        self.assertNotEqual(self.state.db['auto_uhd'][self.identity], self.job)
        self.source.write_bytes(b'another download')
        self.assertEqual(self.run_pass(), 0)
        self.assertFalse(self.state.db.get('auto_uhd'))
        self.assertEqual(self.source.read_bytes(), b'another download')

    def test_automatic_uhd_yields_when_up_next_or_urgent_is_queued(self):
        self.state.update([dict(policy.episode(dict(title='Show', ids=dict(trakt=12, imdb='tt1234567', slug='show')), 1, 2), aired=True),
                           dict(policy.episode(dict(title='Show', ids=dict(trakt=12, imdb='tt1234567', slug='show')), 1, 3), aired=True)],
                          {}, [], [], set())
        self.assertEqual(self.run_pass(), 0)
        self.assertIn(self.identity, self.state.db['auto_uhd'])
        # Clear pending up-next item; upscale proceeds.
        other = self.state.file('e-12-1-3')
        other.write_bytes(b'ready')
        self.assertEqual(self.run_pass(), 1)
