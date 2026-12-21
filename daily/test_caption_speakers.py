import unittest

from caption_speakers import cue_times, dominant_speaker, extract_speakers


class CaptionSpeakersTests(unittest.TestCase):
    def test_scene_starts_reset_names_and_keep_unknowns(self):
        cues = [(1, 2), (2, 3), (3, 4), (15, 16), (16, 17)]
        segments = [(1, 2, 3), (2, 3, 0), (16, 17, 0)]
        self.assertEqual(extract_speakers(cues, lambda *_: segments, 20),
                         ["/A", "B", "?", "/?", "A"])

    def test_overlap_and_short_evidence_are_uncertain(self):
        self.assertIsNone(dominant_speaker((1, 3), [(1, 2.8, 0), (1.5, 2.5, 1)]))
        self.assertIsNone(dominant_speaker((1, 3), [(1, 1.15, 0)]))

    def test_shifted_windows_compare_speakers_independently_of_slot_numbers(self):
        cues = [(1, 2), (5, 6), (9, 10), (13, 14), (17, 18)]
        primary = [(a, b, slot) for (a, b), slot in zip(cues, [0, 0, 1, 1, 0])]
        shifted = [(a, b, {0: 2, 1: 0}[slot]) for a, b, slot in primary]
        self.assertEqual(extract_speakers(cues, lambda *_: shifted, 20),
                         ["/A", "A", "B", "B", "A"])
        windows = iter([primary, shifted, shifted])
        self.assertEqual(extract_speakers(cues, lambda *_: next(windows), 20),
                         ["/A", "A", "B", "B", "A"])

    def test_one_window_collapsing_speakers_flags_the_disagreement(self):
        cues = [(1, 2), (5, 6), (9, 10), (13, 14), (17, 18)]
        collapsed = [(a, b, 0) for a, b in cues]
        split = [(a, b, 3 if a == 9 else 2) for a, b in cues]
        windows = iter([collapsed, split, split])
        self.assertEqual(extract_speakers(cues, lambda *_: next(windows), 20),
                         ["/A", "A", "?", "A", "A"])

    def test_invalid_or_out_of_order_cue_timing_is_rejected(self):
        for rows in ([[0, 1]], [[0, 6, "late"]], [[2, 3, "a"], [1, 2, "b"]],
                     [[float("nan"), 1, "invalid"]]):
            with self.subTest(rows=rows), self.assertRaises(ValueError):
                cue_times(rows, 5)


if __name__ == "__main__":
    unittest.main()
