import unittest
from unittest.mock import patch

import stremio_sources as sources


EPISODE = dict(name='Example', slug='example', imdb='tt1234567', season=3,
               episode=9, fresh='2026-12-12')
CONFIG = {'torrentioFilters': 'providers=yts,nyaasi|language=italian'}
TOAST = dict(url='https://media.example/stream.m3u8', title='Example S03 E09 🇮🇹',
             behaviorHints={'notWebReady': True})
TORRENT = dict(infoHash='a'*40, fileIdx=7,
               behaviorHints={'filename': 'Example.S03E09.1080p.mkv'})


class StremioSources(unittest.TestCase):
    def test_exact_episode_and_source_type(self):
        self.assertTrue(sources.episode_match(TOAST, 3, 9, 'toastflix'))
        self.assertTrue(sources.episode_match(TORRENT, 3, 9, 'stremio'))
        for item, name in [
            ({'externalUrl': 'https://media.example/', 'title': 'Example S03E09'}, 'toastflix'),
            ({**TOAST, 'title': 'Example S03E090'}, 'toastflix'),
            ({**TOAST, 'title': 'Example S04E09'}, 'toastflix'),
            ({**TOAST, 'url': 'http://localhost:3000'}, 'toastflix'),
            ({**TORRENT, 'fileIdx': None}, 'stremio'),
        ]:
            with self.subTest(item=item):
                self.assertFalse(sources.episode_match(item, 3, 9, name))

    def test_priority_and_fallback(self):
        torrentio = sources.torrentio_endpoint(CONFIG)
        with patch.object(sources, 'fetch', return_value=[TOAST]) as fetch:
            self.assertEqual(sources.lookup(EPISODE, torrentio), 'toastflix')
            fetch.assert_called_once_with(sources.TOASTFLIX, 'tt1234567:3:9')
        with patch.object(sources, 'fetch', side_effect=[[], [TORRENT]]):
            self.assertEqual(sources.lookup(EPISODE, torrentio), 'stremio')
        with patch.object(sources, 'fetch', return_value=[]):
            self.assertIsNone(sources.lookup(EPISODE, torrentio))

    def test_keep_native_route_and_deduplicate_releases(self):
        native = dict(EPISODE, target=['example', 3, 9, '12345678'])
        other = dict(title='Other', ids=dict(slug='other', imdb='tt7654321'))
        existing = dict(title='Example', ids=dict(slug='example', imdb='tt1234567'))
        release = dict(season=3, episode=9, fresh='2026-12-12')
        queue = [native]
        with patch.object(sources, 'fetch', return_value=[TOAST]) as fetch:
            sources.add_sources(queue, [(existing, release), (other, release)], CONFIG)
            fetch.assert_called_once_with(sources.TOASTFLIX, 'tt7654321:3:9')
        self.assertNotIn('watchSource', native)
        self.assertEqual([r['slug'] for r in queue], ['example', 'other'])
        self.assertEqual(queue[1]['watchSource'], 'toastflix')

    def test_only_allowlisted_ids_and_filters(self):
        self.assertIsNone(sources.torrentio_endpoint({'torrentioFilters': 'token=secret'}))
        with patch.object(sources, 'fetch') as fetch:
            self.assertIsNone(sources.lookup(dict(EPISODE, imdb='../../url'), None))
            fetch.assert_not_called()

    def test_cache_can_request_english_and_italian_without_editing_profile(self):
        endpoint=sources.torrentio_endpoint(CONFIG,('italian','english'))
        self.assertIn('language=italian,english',endpoint)
        self.assertTrue(CONFIG['torrentioFilters'].endswith('language=italian'))
