import unittest
from unittest.mock import Mock, call, patch

import cache_media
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

    def test_exact_episode_accepts_ep_but_rejects_neighbor(self):
        listing = dict(TORRENT, behaviorHints={'filename': 'Shinya.Shokudou.S06EP05.mkv'})
        self.assertTrue(sources.episode_match(listing, 6, 5, 'stremio'))
        self.assertFalse(sources.episode_match(listing, 6, 1, 'stremio'))
        self.assertFalse(sources.episode_match(listing, 3, 5, 'stremio'))

    def test_candidate_fallback_uses_alias_and_canonical_failure_key(self):
        cases = (
            ('e-248545-1-36', 'tt32766897', 1, 36, 'tt32766897:3:12', 'S03E12'),
            ('e-112510-3-5', 'tt6150576', 3, 5, 'tt1882928:6:5', 'S06EP05'),
        )
        for identity, imdb, season, episode, alias, label in cases:
            with self.subTest(identity=identity):
                item = dict(kind='series', id=identity, imdb=imdb, season=season, episode=episode)
                listing = dict(TORRENT, name='1080p', title='👤 8 💾 600 MB',
                               behaviorHints={'filename': f'Example.{label}.1080p.mkv'})
                failures = Mock()
                failures.eligible.side_effect = lambda _id, choices, _purpose: choices
                with patch.object(cache_media, 'fetch_listing', side_effect=[[], [listing]]) as fetch:
                    choices = cache_media.candidates(item, 'addon', failures)
                self.assertEqual(fetch.call_args_list, [
                    call('addon', f'{imdb}:{season}:{episode}', 'series'),
                    call('addon', alias, 'series'),
                ])
                self.assertEqual(len(choices), 1)
                failures.eligible.assert_called_with(identity, choices, 'primary:')
                self.assertEqual((item['imdb'], item['season'], item['episode']), (imdb, season, episode))

    def test_canonical_listing_does_not_hide_alternate_id_and_preserves_japanese_audio(self):
        item = dict(kind='series', id='e-112510-3-9', imdb='tt6150576', season=3, episode=9)
        canonical = dict(TORRENT, name='1080p', title='👤 8 💾 600 MB')
        alternate = dict(TORRENT, infoHash='b'*40, fileIdx=2, name='1080p', title='👤 3 💾 700 MB',
                         behaviorHints={'filename': 'Shinya.Shokudou.S06E09.1080p.mkv'})
        with patch.object(cache_media, 'fetch_listing', side_effect=[[canonical], [alternate]]) as fetch:
            choices = cache_media.candidates(item, 'addon', None)
        self.assertEqual(fetch.call_args_list, [call('addon', 'tt6150576:3:9', 'series'),
                                                call('addon', 'tt1882928:6:9', 'series')])
        # Canonical first, then the alternate, so a failed canonical transfer
        # still reaches the alternate copy within the same attempt.
        self.assertEqual([c[1:3] for c in choices], [('a'*40, 7), ('b'*40, 2)])
        japanese = dict(index=1, tags={'language': 'jpn'})
        self.assertEqual(cache_media.audio_plan([japanese]), [(japanese, 'jpn')])

    def test_cooling_canonical_sources_leave_alternate_candidates(self):
        item = dict(kind='series', id='e-112510-3-6', imdb='tt6150576', season=3, episode=6)
        canonical = dict(TORRENT, name='1080p', title='👤 8 💾 600 MB',
                         behaviorHints={'filename': 'Midnight.Diner.Tokyo.Stories.S03E06.1080p.mkv'})
        alternate = dict(TORRENT, infoHash='b'*40, fileIdx=2, name='1080p', title='👤 3 💾 700 MB',
                         behaviorHints={'filename': 'Shinya.Shokudou.S06E06.1080p.mkv'})
        failures = Mock()
        failures.eligible.side_effect = lambda _id, choices, _purpose: [
            c for c in choices if c[1] != 'a'*40]
        with patch.object(cache_media, 'fetch_listing', side_effect=[[canonical], [alternate]]):
            choices = cache_media.candidates(item, 'addon', failures)
        self.assertEqual([c[1:3] for c in choices], [('b'*40, 2)])

    def test_unreachable_catalog_is_reported_separately_from_empty(self):
        item = dict(kind='series', id='e-112510-3-6', imdb='tt6150576', season=3, episode=6)
        unreachable = []
        with patch.object(cache_media, 'fetch_listing', side_effect=[None, []]):
            self.assertEqual(cache_media.candidates(item, 'addon', None, unreachable=unreachable), [])
        self.assertEqual(unreachable, [('stremio', 'tt6150576:3:6')])

    def test_fetch_listing_retries_once_and_distinguishes_failure_from_empty(self):
        empty = b'{"streams": []}'
        with patch.object(sources.subprocess, 'check_output',
                          side_effect=[sources.subprocess.TimeoutExpired('curl', 7), empty]) as curl:
            self.assertEqual(sources.fetch_listing('https://addon.example', 'tt1:1:1'), [])
        self.assertEqual(curl.call_count, 2)
        with patch.object(sources.subprocess, 'check_output',
                          side_effect=sources.subprocess.TimeoutExpired('curl', 7)) as curl:
            self.assertIsNone(sources.fetch_listing('https://addon.example', 'tt1:1:1'))
            self.assertEqual(sources.fetch('https://addon.example', 'tt1:1:1'), [])
        self.assertEqual(curl.call_count, 3)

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
