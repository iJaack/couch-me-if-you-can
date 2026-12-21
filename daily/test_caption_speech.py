import os
from pathlib import Path
import tempfile
import unittest
from unittest.mock import patch

import cache_subtitles as subs
from caption_speech import recover, verified_segments


def cue(a, b, text):
    return dict(start=a, end=b, text=text)


def checked(rows, scores):
    return verified_segments(dict(segments=rows, activity=scores),
                             len(scores)*.032, subs.recognized_segments)


class SpeechRecoveryTests(unittest.TestCase):
    def test_songs_remove_lyrics_and_voice_activity_only_in_song(self):
        sounds = [(i, i+3, 80, 60, 10, 0) for i in range(3, 39, 3)]
        rows = [cue(1, 3, 'こんにちは'), cue(4, 9, '歌詞'), cue(39, 40, 'またね')]
        scores = [1] * 1250
        result = recover(rows, scores, sounds, lambda *_: self.fail())
        self.assertEqual(result, [rows[0], rows[-1]])
        self.assertEqual(len(checked(result, scores)), 2)
        self.assertEqual((scores[50], scores[500], scores[-1]), (1, 0, 1))

    def test_protect_speech_over_music_and_short_singing(self):
        for singing, speech, length in [(0, 30, 40), (10, 92, 40), (70, 90, 40), (75, 4, 15)]:
            sounds = [(i, i+3, 90, singing, speech, 0) for i in range(0, length, 3)]
            rows = [cue(4, 5, '台詞')]
            self.assertEqual(recover(rows, [0]*1400, sounds, lambda *_: self.fail()), rows)

    def test_laughter_must_be_continuous_and_not_speech(self):
        rows = [cue(0, 1, 'こんにちは'), cue(6, 8, 'そう')]
        sounds = [(1, 4, 0, 0, 5, 85), (2.5, 5.5, 0, 0, 8, 80)]
        scores = [1]*250
        result = recover(rows, scores, sounds, lambda *_: self.fail())
        self.assertEqual(checked(result, scores)[1], (1, 5.5, '（笑い声）'))
        for unclear in [sounds[:1], [(*s[:4], 85, 85) for s in sounds]]:
            with self.assertRaisesRegex(ValueError, 'Untranscribed'):
                checked(recover(rows, scores, unclear, lambda *_: []), scores)

    def test_adjacent_loops_are_retried_once_without_padding_or_bad_text(self):
        rows = [cue(0, 2, '前'), cue(2, 6, 'あ'*90), cue(6, 11, 'い'*9), cue(11, 12, '後')]
        calls = []
        def retry(a, b):
            calls.append((a, b))
            return [rows[0], cue(2, 5, '本当か'), cue(5, 8, 'そうだよ'), rows[2], rows[-1]]
        scores = [1]*375
        result = recover(rows, scores, [], retry)
        self.assertEqual(calls, [(0, 12)])
        self.assertEqual([x[2] for x in checked(result, scores)], ['前', '本当か', 'そうだよ', '後'])

    def test_recover_stalled_name_and_following_reply_or_hold(self):
        rows = [cue(0, 1, '前'), cue(1, 16, '良牙'), cue(19, 20, '後')]
        scores = [1]*625
        def retry(a, b):
            return [cue(i, i+3, str(i)) for i in range(1, 19, 3)]
        self.assertEqual(checked(recover(rows, scores, [], retry), scores)[-2], (16, 19, '16'))
        with self.assertRaisesRegex(ValueError, 'Untranscribed'):
            checked(recover(rows, scores, [], lambda *_: rows), scores)

    def test_only_exact_ranma_series_receives_context(self):
        with tempfile.TemporaryDirectory() as work, patch.dict(os.environ, {
                'LETTO_JAPANESE_REVIEW': 'terra-sol'}), patch.object(subs, 'auto_model', return_value=work), \
                patch('caption_review.reviewed_episode', side_effect=ValueError) as review:
            for name, series in [('e-248545-2-9', 'Ranma ½'), ('e-2485450-1-2', ''), ('m-248545', '')]:
                self.assertFalse(subs.generate_missing(
                    'ffmpeg', Path(work)/(name+'.mp4'), [dict(index=1, tags={'language':'jpn'})],
                    Path(work), 10, lambda *_: True, lambda *_: self.fail()))
                self.assertEqual(review.call_args.kwargs['series'], series)
