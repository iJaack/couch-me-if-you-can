import json
from pathlib import Path
import tempfile
import unittest
from unittest.mock import Mock, patch

import cache_policy as policy
import cache_segments as segments

EPISODE = dict(policy.episode(dict(title='Show', ids=dict(trakt=12, slug='show', imdb='tt1234567')),
                              2, 9), aired=True)
IDENTITY = EPISODE['id']
INTRO = {'start': 5.0, 'end': 18.0}


class SegmentTests(unittest.TestCase):
    def test_bounds_and_rounding(self):
        self.assertEqual(segments.valid_intro(5.04, 17.96, 100), INTRO)
        self.assertEqual(segments.valid_intro(0, 5, 10), {'start': 0.0, 'end': 5.0})
        for start, end, duration in [(True, 18, 100), ('5', 18, 100), (5, float('inf'), 100),
                                     (float('nan'), 18, 100), (-1, 18, 100), (5, 5, 100),
                                     (0, 4.99, 100), (1, 302, 700), (55, 60, 100),
                                     (5, 95.1, 100)]:
            with self.subTest(start=start, end=end, duration=duration):
                self.assertIsNone(segments.valid_intro(start, end, duration))

    def test_filename_exact_chapter_wins_without_network(self):
        def chapter(title, start, end):
            return dict(tags=dict(title=title), start_time=start, end_time=end)
        data = dict(format=dict(duration='100'), chapters=[
            chapter('Opening the Gates', '0', '8'),
            chapter('Main Title', '80', '90'),
            chapter('Intro', 'invalid', '18'),
            chapter(' OP 2 ', '5.04', '17.96'),
            chapter('Opening Credits', '22', '43'),
        ])
        fetch = Mock()
        with patch.object(segments.subprocess, 'check_output', return_value=json.dumps(data)) as probe:
            self.assertEqual(segments.detect_intro('episode.mp4', EPISODE, fetch=fetch),
                             (INTRO, 'chapters', True))
        self.assertEqual(probe.call_args.args[0], ['ffprobe', '-v', 'error', '-show_chapters',
                                                  '-show_entries', 'format=duration', '-of', 'json',
                                                  'episode.mp4'])
        self.assertEqual(probe.call_args.kwargs['timeout'], 15)
        fetch.assert_not_called()

    @patch.object(segments, 'chapters_intro', return_value=None)
    def test_network_fallback_and_miss_classification(self, chapters):
        first = ('api.theintrodb.org', '/v4/media?imdb_id=tt1234567&season=2&episode=9')
        second = ('api.introdb.app', '/segments?imdb_id=tt1234567&season=2&episode=9')
        fetch = Mock(return_value=(200, {'intro': [{'start_ms': True, 'end_ms': 12000},
                                                   {'start_ms': None, 'end_ms': 18000}]}))
        self.assertEqual(segments.detect_intro('video', EPISODE, 100, fetch=fetch),
                         ({'start': 0.0, 'end': 18.0}, 'theintrodb', True))
        fetch.assert_called_once_with(*first)
        for fallback in [{'start_sec': 5.0, 'end_sec': 18.0}, {'start_ms': 5000, 'end_ms': 18000}]:
            fetch = Mock(side_effect=[(404, None), (200, {'intro': fallback})])
            self.assertEqual(segments.detect_intro('video', EPISODE, 100, fetch=fetch),
                             (INTRO, 'introdb', True))
            self.assertEqual([call.args for call in fetch.call_args_list], [first, second])
        for responses, complete in [([(404, None), (503, None)], True),
                                    ([(429, None), (None, None)], False)]:
            self.assertEqual(segments.detect_intro('video', EPISODE, 100,
                                                   fetch=Mock(side_effect=responses)),
                             (None, None, complete))
        fetch = Mock()
        self.assertEqual(segments.detect_intro('video', dict(EPISODE, imdb='tt1234567&season=4'),
                                               fetch=fetch), (None, None, True))
        self.assertEqual(segments.detect_intro('video', {'id': 'm-4'}, fetch=fetch), (None, None, True))
        fetch.assert_not_called()

    def test_http_size_limit_and_redirect(self):
        with patch.object(segments.http.client, 'HTTPSConnection') as connect:
            connection = connect.return_value
            response = connection.getresponse.return_value.__enter__.return_value
            response.status = 302
            self.assertEqual(segments._http_get_json('example.test', '/intro'), (302, None))
            response.read.assert_not_called()
            connection.request.assert_called_once()
            response.status = 200
            response.read.return_value = b' ' * segments.MAX_RESPONSE_BYTES
            response.isclosed.return_value = False
            self.assertEqual(segments._http_get_json('example.test', '/intro'), (None, None))
            response.read.assert_called_once_with(segments.MAX_RESPONSE_BYTES)
            response.read.return_value = b'bad json'
            self.assertEqual(segments._http_get_json('example.test', '/intro'), (None, None))
            response.read.return_value = b'{"intro":null}'
            self.assertEqual(segments._http_get_json('example.test', '/intro'), (200, {'intro': None}))


class IntroStateTests(unittest.TestCase):
    def setUp(self):
        workspace = tempfile.TemporaryDirectory()
        self.addCleanup(workspace.cleanup)
        self.root = Path(workspace.name)
        media = self.root / 'media'
        media.mkdir()
        self.now = 100
        self.state = policy.State(self.root / 'state.json', media, lambda: self.now)
        self.state.update([EPISODE], {}, [], [], set())
        self.video = self.state.file(IDENTITY)
        self.video.write_bytes(b'current media')
        self.original = self.state.file_signature(IDENTITY)

    def test_retry_after_miss_or_transient_error_without_changing_readiness(self):
        self.assertEqual(self.state.unchecked_intros(), [(IDENTITY, self.video, self.original, EPISODE)])
        for complete, delay in [(True, policy.INTRO_MISS_RETRY), (False, policy.INTRO_ERROR_RETRY)]:
            self.state.record_intro(IDENTITY, self.original, None, complete=complete)
            self.assertEqual(self.state.unchecked_intros(), [])
            self.assertEqual(self.state.public()['items'][IDENTITY]['status'], 'Ready')
            self.assertNotIn('intro', self.state.public()['items'][IDENTITY])
            self.now += delay - 1
            self.assertEqual(self.state.unchecked_intros(), [])
            self.now += 1
            self.assertEqual(len(self.state.unchecked_intros()), 1)

    def test_public_and_persisted_intro_require_same_file(self):
        self.state.record_intro(IDENTITY, self.original, INTRO, 'chapters')
        public = self.state.public()['items'][IDENTITY]
        self.assertEqual(public['intro'], INTRO)
        public['intro']['end'] = 999
        restored = policy.State(self.state.path, self.state.media, lambda: self.now)
        self.assertEqual(restored.intro(IDENTITY), INTRO)
        self.video.write_bytes(b'a different cut')
        self.assertIsNone(self.state.intro(IDENTITY))
        self.state.record_intro(IDENTITY, self.original, INTRO, 'introdb')
        self.assertEqual(self.state.db['intros'][IDENTITY]['source'], 'chapters')
        self.assertEqual(len(self.state.unchecked_intros()), 1)
        self.state.remove_media(IDENTITY)
        self.assertNotIn(IDENTITY, self.state.db['intros'])

    def test_timeline_preserving_replacements_keep_intro(self):
        self.state.record_intro(IDENTITY, self.original, INTRO, 'chapters')
        staged = self.root / 'staged.mp4'
        staged.write_bytes(b'repaired media')
        self.assertTrue(self.state.commit_audio_repair(IDENTITY, self.original, staged))
        self.assertEqual(self.state.intro(IDENTITY), INTRO)

        previous = self.state.file_signature(IDENTITY)
        staged.write_bytes(b'upscaled media')
        verified = self.state.signature(staged)
        self.state.picture_reservations[IDENTITY] = verified[1]
        with patch.object(self.state, 'download_budget', return_value=True):
            self.assertTrue(self.state.replace_uhd(IDENTITY, previous, staged, verified))
        self.assertEqual(self.state.intro(IDENTITY), INTRO)

        previous = self.state.file_signature(IDENTITY)
        staged.write_bytes(b'remuxed media')
        staged.replace(self.video)
        self.state.follow_uhd_remux(IDENTITY, previous)
        self.assertEqual(self.state.intro(IDENTITY), INTRO)

    def test_new_rip_and_quality_repair_recheck_timing(self):
        self.state.record_intro(IDENTITY, self.original, INTRO, 'chapters')
        staged = self.root / 'staged.mp4'
        staged.write_bytes(b'quality repair')
        verified = self.state.signature(staged)
        self.state.quality_repairs.add(IDENTITY)
        with patch.object(self.state, 'download_budget', return_value=True):
            self.assertTrue(self.state.commit_quality_repair(IDENTITY, self.original, staged,
                                                            verified, {'height': 1080}))
        self.assertIsNone(self.state.intro(IDENTITY))
        self.assertEqual(len(self.state.unchecked_intros()), 1)
        self.state.record_intro(IDENTITY, verified, INTRO, 'chapters')

        staged.write_bytes(b'another rip')
        with patch.object(self.state, 'should_stop', return_value=False):
            self.assertTrue(self.state.commit(IDENTITY, staged, signature=verified))
        self.assertIsNone(self.state.intro(IDENTITY))
        self.assertEqual(len(self.state.unchecked_intros()), 1)
        self.video.unlink()
        self.state.update([], {}, [], [], set())
        self.assertNotIn(IDENTITY, self.state.db['intros'])

    def test_public_successor_preserves_episode_title(self):
        following = dict(id='e-12-2-10', name='Show', season=2, episode=10)
        following.update(policy.episode_metadata(' Episode Title '))
        self.state.update([EPISODE], {}, [], [], set(), successors={IDENTITY: following})
        self.assertEqual(self.state.public()['next'][IDENTITY],
                         dict(following, episodeTitle='Episode Title', status='Source unavailable'))
