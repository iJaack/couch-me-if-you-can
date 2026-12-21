import json
import shutil
import subprocess
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

import cache_media as media
import cache_picture as picture


def keep_running():
    return False


class SourceFloors(unittest.TestCase):
    def test_video_bitrate_floor_scales_with_height_and_codec(self):
        audio = [dict(bit_rate='192000')]
        hd = dict(codec_name='h264', width=1920, height=1080)
        for video, megabits, usable in (
                (hd, 1.6, True), (hd, 1.4, False),
                (dict(hd, codec_name='hevc'), 1.0, True),
                (dict(hd, width=1280, height=720), .9, True),
                (dict(hd, width=1280, height=720), .8, False),
                (dict(hd, width=3840, height=2160), 2.9, False),
                (dict(hd, width=720, height=576), .6, True)):
            with self.subTest(height=video['height'], codec=video['codec_name'], rate=megabits):
                video = dict(video, bit_rate=str(int(megabits * 1e6)))
                self.assertEqual(picture.usable_source(video, audio, 600, 10**10), usable)

    def test_container_size_caps_an_overstated_stream_rate(self):
        video = dict(codec_name='h264', width=1920, height=1080, bit_rate='8000000')
        # 600 s at 1 Mbps of total bytes cannot carry an 8 Mbps picture.
        self.assertFalse(picture.usable_source(video, [], 600, 600 * 1_000_000 // 8))
        for duration in (0, float('nan')):
            self.assertFalse(picture.usable_source(video, [], duration, 10**10))


class PicturePolicy(unittest.TestCase):
    def test_unspecified_content_light_matches_x265_zero_placeholder(self):
        unknown = {'Content light level metadata': {'max_content': 0, 'max_average': 0}}
        self.assertEqual(picture._hdr10_params(unknown), picture._hdr10_params({}))

    def test_mobile_budget_accounts_for_length_and_audio(self):
        video = dict(pix_fmt='yuv420p', avg_frame_rate='24000/1001')
        short = picture.mobile_video_args(video, 3600, 3_000_000_000, 1)
        long = picture.mobile_video_args(video, 7200, 3_000_000_000, 1)
        multi = picture.mobile_video_args(video, 7200, 3_000_000_000, 2)
        self.assertGreater(int(short[short.index('-b:v') + 1]), int(long[long.index('-b:v') + 1]))
        self.assertGreater(int(long[long.index('-b:v') + 1]), int(multi[multi.index('-b:v') + 1]))
        self.assertIsNone(picture.mobile_video_args(video, 7200, 100_000_000, 1))

    def test_mobile_rejects_unhandled_hdr_and_caps_high_frame_rate(self):
        video = dict(pix_fmt='yuv420p10le', avg_frame_rate='120/1',
                     color_primaries='bt2020', color_space='bt2020nc')
        for transfer in ('arib-std-b67', 'unknown', 'linear'):
            with self.subTest(transfer=transfer):
                self.assertIsNone(picture.mobile_video_args(
                    dict(video, color_transfer=transfer), 600, 1_000_000_000, 1))
        dv = dict(video, color_transfer='smpte2084',
                  side_data_list=[dict(side_data_type='DOVI configuration record')])
        self.assertIsNone(picture.mobile_video_args(dv, 600, 1_000_000_000, 1))
        hdr = picture.mobile_video_args(
            dict(video, color_transfer='smpte2084'), 600, 1_000_000_000, 1)
        self.assertIn('fps=60', hdr[hdr.index('-vf') + 1])


@unittest.skipUnless(shutil.which(media.FFMPEG) and shutil.which(media.FFPROBE),
                     'FFmpeg fixture tools unavailable')
class PictureFixtures(unittest.TestCase):
    def setUp(self):
        directory = tempfile.TemporaryDirectory()
        self.addCleanup(directory.cleanup)
        self.root = Path(directory.name)

    def ffmpeg(self, *args):
        command = [media.FFMPEG, '-nostdin', '-y', '-v', 'error', *map(str, args)]
        result = subprocess.run(command, capture_output=True, timeout=60, check=False)
        self.assertEqual(result.returncode, 0, result.stderr.decode(errors='replace'))
        return result.stdout

    def frame_metadata(self, path):
        result = subprocess.check_output(
            [media.FFPROBE, '-v', 'error', '-select_streams', 'v:0',
             '-read_intervals', '%+#6', '-show_entries', 'frame_side_data=side_data_type',
             '-of', 'json', str(path)], timeout=15,
        )
        return {side['side_data_type'] for frame in json.loads(result)['frames']
                for side in frame.get('side_data_list', [])}

    def frame_count(self, path):
        return int(subprocess.check_output(
            [media.FFPROBE, '-v', 'error', '-select_streams', 'v:0',
             '-count_packets', '-show_entries', 'stream=nb_read_packets',
             '-of', 'default=nw=1:nk=1', str(path)], timeout=15,
        ))

    def source(self, video_filter, *, hdr=False, sar=None, seconds='0.75'):
        path = self.root/'source.mkv'
        vf = []
        if hdr:
            vf.append('format=yuv420p10le')
        if sar:
            vf.append('setsar=' + sar)
        self.ffmpeg(
            '-f', 'lavfi', '-i', video_filter, '-f', 'lavfi', '-i', 'sine=frequency=660',
            '-t', seconds, *(['-vf', ','.join(vf)] if vf else []),
            '-c:v', 'libx265', '-preset', 'ultrafast',
            '-x265-params', 'log-level=error:pools=4:frame-threads=2' + (
                ':colorprim=bt2020:transfer=smpte2084:colormatrix=bt2020nc'
                ':hdr10=1:max-cll=1000,400:master-display=G(8500,39850)B(6550,2300)'
                'R(35400,14600)WP(15635,16450)L(10000000,1)' if hdr else
                ':colorprim=bt709:transfer=bt709:colormatrix=bt709'),
            '-color_primaries', 'bt2020' if hdr else 'bt709',
            '-colorspace', 'bt2020nc' if hdr else 'bt709',
            '-color_trc', 'smpte2084' if hdr else 'bt709', '-color_range', 'tv',
            '-c:a', 'aac', '-metadata:s:a:0', 'language=eng', path,
        )
        return path

    def tv_copy(self, source, **options):
        _, audio, _, duration = media.probe(source)
        destination = self.root/'tv.mp4'
        kind = picture.make_tv_copy(source, destination, media.audio_plan(audio),
                                    duration, options.pop('max_bytes', 20_000_000),
                                    keep_running, **options)
        return kind, destination

    def test_4k_hdr_keeps_hevc_and_compatible_audio(self):
        source = self.source('color=s=3840x2160:r=24:c=gray', hdr=True)
        kind, path = self.tv_copy(source)
        self.assertEqual(kind, 'hdr')
        video, audio, _, _ = media.probe(path)
        self.assertEqual((video['width'], video['height']), (3840, 2160))
        self.assertEqual(video['codec_tag_string'], 'hvc1')
        self.assertEqual(video['color_transfer'], 'smpte2084')
        self.assertEqual([media.audio_language(a) for a in audio], ['eng'])
        self.assertEqual([a['codec_name'] for a in audio], ['aac'])
        self.assertIn('Mastering display metadata', self.frame_metadata(path))
        self.assertIn('Content light level metadata', self.frame_metadata(path))

    def test_high_frame_rate_requires_opt_in_and_never_invents_frames(self):
        source = self.source('testsrc2=s=160x90:r=120')
        kind, path = self.tv_copy(source)
        self.assertIsNone(kind)
        self.assertFalse(path.exists())
        kind, path = self.tv_copy(source, allow_120=True)
        self.assertEqual(kind, 'hfr')
        video, _, _, _ = media.probe(path)
        self.assertEqual(video['avg_frame_rate'], '120/1')

    def test_sdr_uhd_keeps_original_size_and_color(self):
        source = self.source('color=s=3840x1600:r=24:c=blue')
        kind, path = self.tv_copy(source)
        self.assertEqual(kind, 'uhd')
        video, _, _, _ = media.probe(path)
        self.assertEqual((video['width'], video['height']), (3840, 1600))
        self.assertEqual(video['color_transfer'], 'bt709')
        self.assertEqual(video['pix_fmt'], 'yuv420p')

    def test_constrained_4k_hdr_preserves_resolution_cadence_and_static_hdr(self):
        source = self.source('testsrc2=s=3840x2160:r=24,noise=alls=24:allf=t+u', hdr=True)
        _, _, _, source_duration = media.probe(source)
        self.assertGreater(source.stat().st_size * 8 / source_duration, 12_000_000)
        kind, path = self.tv_copy(source, target_mbps=12)
        self.assertEqual(kind, 'hdr')
        video, _, _, duration = media.probe(path)
        self.assertEqual((video['width'], video['height']), (3840, 2160))
        self.assertEqual(video['avg_frame_rate'], '24/1')
        self.assertEqual(video['codec_tag_string'], 'hvc1')
        self.assertEqual(video['pix_fmt'], 'yuv420p10le')
        self.assertEqual(video['color_transfer'], 'smpte2084')
        self.assertIn('Mastering display metadata', self.frame_metadata(path))
        self.assertIn('Content light level metadata', self.frame_metadata(path))
        self.assertLessEqual(path.stat().st_size * 8 / duration, 12_000_000)

    def test_fractional_4k_120_hdr_decimates_to_fractional_60(self):
        source = self.source('color=s=3840x2160:r=120000/1001:c=gray', hdr=True, seconds='0.25')
        self.assertIsNone(self.tv_copy(source)[0])
        self.assertIsNone(self.tv_copy(source, target_mbps=20, allow_120=True)[0])
        kind, path = self.tv_copy(source, target_mbps=20)
        self.assertEqual(kind, 'hdr')
        video, _, _, _ = media.probe(path)
        self.assertEqual((video['width'], video['height']), (3840, 2160))
        self.assertEqual(video['avg_frame_rate'], '60000/1001')
        self.assertEqual(video['color_transfer'], 'smpte2084')
        self.assertEqual(self.frame_count(path), (self.frame_count(source) + 1) // 2)

    def test_upscale_preserves_display_aspect_cadence_and_byte_limit(self):
        source = self.source('testsrc2=s=960x720:r=24', sar='4/3', seconds='1.5')
        kind, path = self.tv_copy(source, upscale=True, max_bytes=1000)
        self.assertIsNone(kind)
        self.assertFalse(path.exists())
        kind, path = self.tv_copy(source, upscale=True)
        self.assertEqual(kind, 'upscaled')
        video, _, _, _ = media.probe(path)
        self.assertEqual((video['width'], video['height']), (1920, 1080))
        self.assertEqual(video['sample_aspect_ratio'], '1:1')
        self.assertEqual(video['avg_frame_rate'], '24/1')
        with patch.object(media, 'decode_sample', return_value=False):
            kind, path = self.tv_copy(source, upscale=True)
            self.assertIsNone(kind)
            self.assertFalse(path.exists())

    def test_hdr_fallback_produces_sdr_with_distinct_highlights(self):
        source = self.source(
            "nullsrc=s=192x108:r=24,format=yuv420p10le,"
            "geq=lum='if(lt(X,48),300,if(lt(X,96),509,if(lt(X,144),636,723)))':cb=512:cr=512",
            hdr=True,
        )
        destination = self.root/'mobile.mp4'
        video, audio, _, duration = media.probe(source)
        args = picture.mobile_video_args(video, duration, 20_000_000, 1,
                                         hdr_lut=self.root/"PQ, 'linear'.cube", source=source)
        self.assertIsNotNone(args)
        self.ffmpeg('-i', source, '-map', '0:v:0', *args,
                    *media.mux_audio(media.audio_plan(audio)), destination)
        video, _, _, _ = media.probe(destination)
        self.assertEqual(video['codec_name'], 'h264')
        self.assertEqual(video['color_space'], 'bt709')
        self.assertEqual(video['color_transfer'], 'bt709')
        self.assertEqual(video['color_primaries'], 'bt709')
        self.assertEqual(video['pix_fmt'], 'yuv420p')
        self.assertFalse({'Mastering display metadata', 'Content light level metadata'}
                         & self.frame_metadata(destination))
        luma = self.ffmpeg('-i', destination, '-frames:v', '1', '-pix_fmt', 'yuv420p',
                          '-f', 'rawvideo', '-')
        steps = [luma[54 * 192 + center] for center in (24, 72, 120, 168)]
        self.assertTrue(all(b - a >= 6 for a, b in zip(steps, steps[1:])), steps)


if __name__ == '__main__':
    unittest.main()
