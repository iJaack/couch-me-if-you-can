from contextlib import contextmanager
from io import BytesIO
from pathlib import Path
from tempfile import TemporaryDirectory
from threading import Barrier
import unittest
from unittest.mock import Mock, patch

from cache_hls import PlaylistRelay, public_target
import cache_media as media


class HLS(unittest.TestCase):
    def setUp(self):
        self.relay = PlaylistRelay({}, 100_000)
        self.url = 'https://cdn.example.com/film/master.m3u8'

    def test_selects_movie_hls_listing_and_ignores_browser_links(self):
        item = dict(kind='movie', imdb='tt1254207', name='Example')
        with patch.object(media, 'fetch_listing', return_value=[
            {'externalUrl': self.url}, {'url': self.url}, {'url': self.url},
        ]):
            self.assertEqual(media.toastflix_sources(item), [(self.url, ('', None))])

    def test_rewrites_master_audio_video_and_encrypted_media_segments(self):
        master = b'''#EXTM3U
#EXT-X-MEDIA:TYPE=AUDIO,GROUP-ID="sound",URI="../audio/list.m3u8"
#EXT-X-MEDIA:TYPE=SUBTITLES,GROUP-ID="cc",URI="../cc/list.m3u8"
#EXT-X-STREAM-INF:BANDWIDTH=400000,AUDIO="sound",SUBTITLES="cc"
video.m3u8
'''
        media_playlist = b'''#EXTM3U
#EXT-X-MAP:URI="init.mp4"
#EXT-X-KEY:METHOD=AES-128, URI="https://keys.example.com/key"
#EXTINF:6,
piece.m4s?token=sample
#EXT-X-ENDLIST
'''
        master_result = self.relay.rewrite(master, self.url).decode()
        media_result = self.relay.rewrite(media_playlist, self.url).decode()
        self.assertIn('#EXT-X-ENDLIST', media_result)
        self.assertNotIn('SUBTITLES', master_result)
        self.assertNotIn('https://', master_result + media_result)
        self.assertEqual(list(self.relay.resources), [
            ('https://cdn.example.com/audio/list.m3u8', True),
            ('https://cdn.example.com/film/video.m3u8', True),
            ('https://cdn.example.com/film/init.mp4', False),
            ('https://keys.example.com/key', False),
            ('https://cdn.example.com/film/piece.m4s?token=sample', False),
        ])

    def test_rejects_live_and_non_public_resources(self):
        live = b'#EXTM3U\n#EXTINF:6,\nsegment.ts\n'
        self.assertRaisesRegex(ValueError, 'finite', self.relay.rewrite, live, self.url)
        private = live.replace(b'segment.ts', b'https://127.0.0.1/segment.ts') + b'#EXT-X-ENDLIST\n'
        self.assertRaisesRegex(ValueError, 'public HTTPS', self.relay.rewrite, private, self.url)
        for url in ('http://cdn.example.com/video', 'https://cdn.example.com:8443/video',
                    'https://cdn.example.com\\@127.0.0.1/video'):
            with self.subTest(url=url):
                self.assertRaises(ValueError, public_target, url)

    def test_retries_a_cdn_timeout_before_headers(self):
        slow, fast = Mock(), Mock()
        slow.getresponse.side_effect = TimeoutError
        with patch('cache_hls.PinnedHTTPS', side_effect=(slow, fast)):
            connection, response = self.relay.request('cdn.example.com', '1.1.1.1', '/clip', {})
        self.assertIs(connection, fast)
        self.assertIs(response, fast.getresponse.return_value)
        slow.close.assert_called_once_with()

    def test_selects_first_variant_and_supported_audio_before_registering_resources(self):
        playlist = b'''#EXTM3U
#EXT-X-MEDIA:TYPE=AUDIO,GROUP-ID="sound",LANGUAGE="it-IT",URI="it.m3u8"
#EXT-X-MEDIA:TYPE=AUDIO,GROUP-ID="sound",LANGUAGE="en",URI="en.m3u8"
#EXT-X-MEDIA:TYPE=AUDIO,GROUP-ID="sound",LANGUAGE="fr",URI="fr.m3u8"
#EXT-X-STREAM-INF:BANDWIDTH=400000,AUDIO="sound"
sd.m3u8
#EXT-X-STREAM-INF:BANDWIDTH=800000,AUDIO="sound"
hd.m3u8
'''
        relay = PlaylistRelay({}, 100_000, media.LANGUAGE_CODES)
        relay.rewrite(playlist, self.url)
        self.assertEqual(list(relay.resources), [
            ('https://cdn.example.com/film/it.m3u8', True),
            ('https://cdn.example.com/film/en.m3u8', True),
            ('https://cdn.example.com/film/sd.m3u8', True),
        ])
        italian = PlaylistRelay({}, 100_000, media.LANGUAGE_CODES, 'ita')
        italian.rewrite(playlist, self.url)
        self.assertEqual(list(italian.resources), [
            ('https://cdn.example.com/film/it.m3u8', True),
            ('https://cdn.example.com/film/sd.m3u8', True),
        ])

    def test_stages_segments_concurrently_and_keeps_playlist_order(self):
        playlist = b'#EXTM3U\n#EXTINF:6,\nfirst.ts\n#EXTINF:6,\nsecond.ts\n#EXT-X-ENDLIST\n'
        simultaneous = Barrier(2, timeout=3)

        @contextmanager
        def response(url, byte_range):
            if url != self.url:
                simultaneous.wait()
            body = playlist if url == self.url else url.rsplit('/', 1)[-1].encode()
            stream = BytesIO(body)
            stream.status, stream.length = 200, len(body)
            yield stream, url

        with TemporaryDirectory() as directory, patch.object(self.relay, 'open', response):
            local = self.relay.stage(self.url, Path(directory), lambda: False)
            names = [line for line in local.read_text().splitlines() if not line.startswith('#')]
            self.assertEqual([(local.parent / name).read_bytes() for name in names],
                             [b'first.ts', b'second.ts'])

    def test_failed_or_interrupted_staging_returns_no_source(self):
        with TemporaryDirectory() as directory:
            trial = Path(directory)
            with patch.object(PlaylistRelay, 'stage', side_effect=OSError), patch.object(media, 'run') as run:
                self.assertIsNone(media.download_hls(self.url, {}, trial, lambda: False, lambda _: True))
                with self.assertRaises(media.Interrupted):
                    media.download_hls(self.url, {}, trial, lambda: True, lambda _: True)
                run.assert_not_called()
            self.assertEqual(list(trial.iterdir()), [])

    def test_byte_ranges_use_streaming_without_downloading_the_whole_object(self):
        playlist = b'#EXTM3U\n#EXTINF:6,\n#EXT-X-BYTERANGE:300@0\nlarge.ts\n#EXT-X-ENDLIST\n'

        @contextmanager
        def response(url, byte_range):
            self.assertEqual((url, byte_range), (self.url, 'bytes=0-'))
            stream = BytesIO(playlist)
            stream.status = 200
            yield stream, url

        with TemporaryDirectory() as directory, patch.object(self.relay, 'open', response):
            self.assertIsNone(self.relay.stage(self.url, Path(directory), lambda: False))
            self.assertEqual(list(Path(directory).iterdir()), [])
