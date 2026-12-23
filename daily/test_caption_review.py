import json
import os
from pathlib import Path
import tempfile
import time
import unittest
from unittest.mock import Mock, patch

import cache_subtitles as subs
import caption_review as review
from caption_speech import check_amounts, windows, verified_segments


class SubtitleReviewTests(unittest.TestCase):
    def test_select_unflagged_reported_speech_and_confirmation(self):
        cues = [(i, i + 1, 'こんにちは') for i in range(25)]
        cues[3] = (3, 4, '彼に怒られたと')
        cues[17] = (17, 18, '済んだんですね')
        voices = ['/A'] + ['A'] * 17 + ['B'] * 7
        lines = ['Hello.'] * len(cues)
        lines[3] = 'He scolded me.'
        lines[17] = 'I finished.'
        lines[24] = '~Hi.'
        calls = []

        def ask(model, prompt):
            calls.append(model)
            if model == review.TERRA:
                self.assertNotIn('0.0', prompt)
                self.assertIn('B:こんにちは', prompt)
                return '\n'.join(f'#{i // 10 + 1}\n' + '\n'.join(lines[i:i + 10])
                                 for i in range(0, 25, 10))
            self.assertIn('4 彼に怒られたと|He scolded me.', prompt)
            self.assertIn('18 済んだんですね|I finished.', prompt)
            self.assertIn('25 こんにちは|~Hi.', prompt)
            self.assertNotIn('\n11 ', prompt)
            return '4|She says he scolded her.\n18|So you finished?\nEND'

        result = review.translate(cues, voices, ask)
        self.assertEqual(calls, [review.TERRA, review.SOL])
        self.assertEqual(result[3], (3, 4, 'She says he scolded her.'))
        self.assertEqual(result[17], (17, 18, 'So you finished?'))
        self.assertEqual(result[24], (24, 25, 'Hi.'))

    def test_skip_review_on_clear_lines(self):
        def ask(model, prompt):
            self.assertEqual(model, review.TERRA)
            return '#1\nHello.\nHi.'
        self.assertEqual(review.translate([(0, 1, 'どうも'), (2, 3, 'やあ')], ['/A', 'B'], ask),
                         [(0, 1, 'Hello.'), (2, 3, 'Hi.')])

    def test_select_third_person_names_and_unclear_referents(self):
        cues = [(i, i + 1, 'どうも') for i in range(13)]
        cues[6] = (6, 7, '佐藤さんです')
        cues[10] = (10, 11, 'あれを取って')
        lines = ['Hello.'] * len(cues)
        lines[2] = 'She found them.'
        lines[6] = 'Meet Sato.'
        lines[10] = 'Get that one.'
        self.assertEqual(review.review_indices(cues, ['/A'] + ['A'] * 12, lines),
                         [1, 2, 3, 5, 6, 7, 9, 10, 11])

    def test_ranma_context_and_names_are_limited_to_that_series(self):
        cues = [(0, 1, 'らんま'), (1, 2, 'どうも')]
        calls = []

        def ask(model, prompt):
            calls.append(model)
            self.assertIn('Ranma Saotome', prompt)
            self.assertIn('hot water', prompt)
            if model == review.TERRA:
                return '#1\nRanma!\nHi.'
            self.assertIn('1 /A:らんま|Ranma!', prompt)
            return 'END'

        self.assertEqual(review.translate(cues, ['/A', 'A'], ask, series='Ranma ½'),
                         [(0, 1, 'Ranma!'), (1, 2, 'Hi.')])
        self.assertEqual(calls, [review.TERRA, review.SOL])

        def ask_other(model, prompt):
            self.assertEqual(model, review.TERRA)
            self.assertNotIn('Ranma Saotome', prompt)
            self.assertNotIn('Other show', prompt)
            return '#1\nRanma!\nHi.'

        review.translate(cues, ['/A', 'A'], ask_other, series='Other show')

    def test_inline_uncertainty_is_forwarded_to_review(self):
        def ask(model, prompt):
            if model == review.TERRA:
                return "#1\nThat's ~enough."
            self.assertIn("1 /A:もういい|~That's enough.", prompt)
            return '1|Enough.\nEND'

        self.assertEqual(review.translate([(0, 1, 'もういい')], ['/A'], ask),
                         [(0, 1, 'Enough.')])

    def test_select_whole_split_sentence_without_crossing_scenes(self):
        cues = [(i, i + 1, 'はい') for i in range(7)]
        lines = ['Yes.', 'Please use', 'all of it', '~as you like.', "I'll give", 'it to you,', 'Sir.']
        self.assertEqual(review.review_indices(cues, ['/A'] + ['A'] * 5 + ['/B'], lines),
                         [1, 2, 3, 4, 5])

    def test_explicitly_unresolved_cues_preserve_remaining_text_and_times(self):
        for cue_count in (200, 310):
            with self.subTest(cue_count=cue_count):
                cues = [(i * 2.5, i * 2.5 + 1, 'どうも') for i in range(cue_count)]
                lines = ['Hello.'] * cue_count
                for i in (0, 100, cue_count - 1):
                    lines[i] = '~Hi.'
                replies = iter([
                    '\n'.join(f'#{i // 10 + 1}\n' + '\n'.join(lines[i:i + 10])
                              for i in range(0, cue_count, 10)),
                    f'1|Hi there.\n101|?\n{cue_count}|?\nEND',
                ])
                self.assertEqual(
                    review.translate(cues, ['/A'] + ['A'] * (cue_count - 1), lambda *_: next(replies)),
                    [(start, end, 'Hi there.' if i == 0 else 'Hello.')
                     for i, (start, end, _) in enumerate(cues) if i not in (100, cue_count - 1)],
                )

    def test_excessive_unresolved_cues_fail_closed(self):
        for cue_count, unresolved_count in ((99, 1), (199, 2), (310, 3)):
            with self.subTest(cue_count=cue_count, unresolved_count=unresolved_count):
                cues = [(i, i + 1, 'やあ') for i in range(cue_count)]
                replies = iter([
                    '\n'.join(f'#{i // 10 + 1}\n' + '\n'.join(['~Hi.'] * min(10, cue_count - i))
                              for i in range(0, cue_count, 10)),
                    '\n'.join([*(f'{i + 1}|?' for i in range(unresolved_count)), 'END']),
                ])
                with self.assertRaisesRegex(ValueError, 'Too many unresolved subtitle cues'):
                    review.translate(cues, ['/A'] + ['A'] * (cue_count - 1), lambda *_: next(replies))

    def test_recheck_ambiguous_gender_even_after_review_edit(self):
        replies = iter(['#1\nSaotome jumped.', '1|Saotome threw herself at Kuno.\nEND',
                        '1|Saotome jumped into Kuno’s arms!\nEND'])
        def ask(model, prompt):
            if 'ALT' in prompt:
                self.assertIn('Avoid himself/herself', prompt)
                self.assertIn('ALT 早乙女が飛び込んだ', prompt)
            return next(replies)
        result = review.translate([(0, 2, '早乙女が飛び込んだ')], ['/A'], ask, series='Ranma ½',
                                  recheck=lambda _: ['早乙女が飛び込んだ'])
        self.assertEqual(result[0][2], 'Saotome jumped into Kuno’s arms!')

    def test_second_review_requires_new_evidence_and_explicit_repair(self):
        cues = [(i, i+1, 'やあ') for i in range(3)]
        labels = ['/A', 'A', 'B']
        for decision, error in [('2|Then me too!\nEND', None), ('END', 'Too many'),
                                ('2|?\nEND', 'Too many'), ('1|Hi!\nEND', 'Invalid review')]:
            replies = iter(['#1\nHello.\n~Hi.\nHey.', '2|?\nEND', decision])
            def ask(model, prompt):
                if 'ALT' in prompt:
                    self.assertIn('2 A:やあ|~Hi.|ALT ならば私も!', prompt)
                    self.assertEqual(model, review.SOL)
                return next(replies)
            def recheck(targets):
                self.assertEqual(targets, [(1, 2)])
                return ['ならば私も!']
            if error:
                with self.assertRaisesRegex(ValueError, error):
                    review.translate(cues, labels, ask, recheck=recheck)
            else:
                result = review.translate(cues, labels, ask, recheck=recheck)
                self.assertEqual(result[1], (1, 2, 'Then me too!'))
        for alt in ('やあ', ''):
            replies = iter(['#1\nHello.\n~Hi.\nHey.', '2|?\nEND'])
            with self.assertRaisesRegex(ValueError, 'Too many'):
                review.translate(cues, labels, lambda *_: next(replies), recheck=lambda _: [alt])

    def test_incomplete_or_unresolved_drafts_and_edits_fail_closed(self):
        for response in ['#1', '#2\nHi.', '#1\nやあ', '#1\nHi.\nExtra', '#1\nA:hello', '#1\n?',
                         '#1\n~Hi~.', '#1\n~', '#1\n~A:Hello.']:
            with self.subTest(response=response), self.assertRaises(ValueError):
                review.draft(['A:やあ'], lambda *_: response)
        for response in ['', '1|Hello.', '1|?', '2|?\nEND', '1|\nEND', '+1|?\nEND',
                         '1|Hi.\n1|?\nEND', '1|?\n1|Hi.\nEND', '1|<br>\nEND']:
            with self.subTest(response=response), self.assertRaises(ValueError):
                replies = iter(['#1\n~Hi.', response])
                review.translate([(0, 1, 'やあ')], ['/A'], lambda *_: next(replies))
        with self.assertRaises(ValueError):
            review.labeled([(0, 1, 'やあ')], [])

    def availability(self):
        model = review.TERRA
        now = time.time()
        data = dict(checkedAt=now - 901, status='ready', installed=True, enabled=True,
                    auth=dict(email='test', workspaceId='one'), usageLimits=dict(checkedAt=now))
        catalog = dict(fetched_at=now, models=[dict(slug=model)])
        status = self.enterContext(patch.object(review, 'codex_status'))
        status.return_value = (
            dict(type='chatgpt', email='test'),
            dict(nextCursor=None, data=[dict(id=model, model=model, hidden=False,
                 supportedReasoningEfforts=[dict(reasoningEffort='medium')])]),
            dict(accountId='one', ordinaryUsageAllowed=True, rateLimits=dict(
                limitId='codex', spendControlReached=False, rateLimitReachedType=None,
                primary=dict(usedPercent=25, resetsAt=int(now + 600)), secondary=None)))
        options = dict(reasoningEffort='medium', serviceTier='default')
        policy = dict(ROUTES=dict(general=('codex', model, options)), MAX_AGE=900, timestamp=float,
                      choose=Mock(return_value=dict(action='hold', reason='T3 provider unavailable or stale.')),
                      direct_instance=Mock(return_value=True),
                      read_json=lambda p: data if p.name == 'codex.json' else catalog,
                      preflight=Mock(return_value=('select', 'Included allowance reported.')))
        self.enterContext(patch.object(review.runpy, 'run_path', return_value=policy))
        return data, policy, status

    def test_fresh_and_non_stale_decisions_skip_probe(self):
        _, policy, status = self.availability()
        route = policy['choose'].return_value
        route.update(action='select', reason='Included allowance reported.',
                     target=dict(providerInstanceId='codex', model=review.TERRA,
                                 options=policy['ROUTES']['general'][2]))
        self.assertTrue(review.included_model(review.TERRA, 'codex'))
        for denied in [None, dict(action='hold', reason='Account, harness or API override needs verification.'),
                       dict(action='select', reason='Existing OpenAI credits available.')]:
            policy['choose'].return_value = denied
            with patch('subprocess.run') as run, self.assertRaises(ValueError):
                review.complete(review.TERRA, 'private')
            run.assert_not_called()
        status.assert_not_called()

    def test_refresh_rechecks_both_allowances_without_mutating_t3(self):
        data, policy, status = self.availability()
        before = json.dumps(data)
        self.assertTrue(review.included_model(review.TERRA, 'codex'))
        status.assert_awaited_once_with('codex')
        cached, live = policy['preflight'].call_args_list
        self.assertEqual(cached.args[1]['usageLimits'], data['usageLimits'])
        self.assertEqual(live.args[1]['usageLimits']['windows'][0]['usedPercent'], 25)
        self.assertFalse(live.args[-1]())
        self.assertEqual(json.dumps(data), before)
        policy['preflight'].side_effect = [('select', 'Included allowance reported.'), ('hold', 'limit')]
        self.assertFalse(review.included_model(review.TERRA, 'codex'))
        data['usageLimits']['checkedAt'] = data['checkedAt']
        data['checkedAt'] = time.time()
        policy['choose'].return_value['reason'] = 'Stale allowance snapshot.'
        policy['preflight'].side_effect = [('select', 'Included allowance reported.')]
        self.assertTrue(review.included_model(review.TERRA, 'codex'))

    def test_recovery_denials_never_send_dialogue(self):
        data, policy, status = self.availability()
        account, models, usage = status.return_value
        with patch('subprocess.run') as run:
            for record, changes in [
                (data, dict(enabled=False)), (data, dict(checkedAt=time.time() + 60)),
                (account, dict(type='apiKey')), (account, dict(email='other')),
                (usage, dict(accountId='other')), (usage, dict(ordinaryUsageAllowed=None)),
                (usage['rateLimits'], dict(spendControlReached=True)),
                (models, dict(data=[])), (models['data'][0], dict(supportedReasoningEfforts=[])),
            ]:
                with patch.dict(record, changes), self.assertRaises(ValueError):
                    review.complete(review.TERRA, 'private')
            status.side_effect = TimeoutError
            with self.assertRaises(ValueError):
                review.complete(review.TERRA, 'private')
            run.assert_not_called()
        policy['preflight'].assert_not_called()

    def test_missing_voice_intervals_and_phantom_signoffs(self):
        transcript = dict(activity=[1] * 64 + [0] * 250,
                          segments=[dict(start=0, end=2, text='こんにちは'),
                                    dict(start=3, end=3.1, text='ご視聴ありがとうございました。'),
                                    dict(start=4, end=4.4, text='はい、どうもありがとうございました。')])
        self.assertEqual(verified_segments(transcript, 10, subs.recognized_segments),
                         [(0, 2, 'こんにちは')])
        transcript['activity'] = [1] * 314
        with self.assertRaises(ValueError):
            verified_segments(transcript, 10, subs.recognized_segments)

    def test_count_requires_both_audio_checks_and_previous_context(self):
        segments = [dict(start=8, end=10, text='切手を5枚買った'),
                    dict(start=11, end=12, text='切手5万円')]
        def replies(*lines):
            responses = iter(lines)
            return lambda *_: [dict(start=11.1, end=12.1, text=next(responses))]
        check_amounts(segments, [6], replies())
        with self.assertRaises(ValueError):
            check_amounts(segments, [11], replies('切手5枚', '切手5万円'))
        self.assertEqual(segments[1]['text'], '切手5万円')
        check_amounts(segments, [11], replies('切手5枚', '切手5枚です'))
        self.assertEqual(segments[1], dict(start=11, end=12, text='切手5枚'))

    def test_silence_splits_windows_without_overlap(self):
        spans = list(windows([1] * 30 + [0] * 170 + [1] * 40, 7.68))
        self.assertEqual(len(spans), 2)
        self.assertLessEqual(spans[0][1], spans[1][0])
        self.assertEqual(list(windows([0] * 100, 3.2)), [])

    def test_reviewed_episode_extends_only_short_displays_within_source_bounds(self):
        cues = [(0, .2, 'やあ'), (1, 1.1, 'はい'), (1.3, 1.4, 'あっ'),
                (2, 3, 'そうです'), (3.8, 3.9, 'どうも')]
        translated = [(0, .2, 'Hi.'), (1, 1.1, 'Yes.'), (2, 3, 'Right.'), (3.8, 3.9, 'Thanks.')]
        with tempfile.TemporaryDirectory() as work:
            folder = Path(work)
            fixture = folder/'fixture.wav'
            fixture.touch()
            (folder/'speech.json').write_text('{}')
            (folder/'speakers.json').write_text(json.dumps(['/A'] + ['A'] * 4))
            with patch.dict(os.environ, {'LETTO_SPEAKER_PYTHON': str(fixture),
                                        'LETTO_SPEAKER_MODEL': work,
                                        'LETTO_SILERO_MODEL': str(fixture)}), \
                    patch('caption_speech.verified_segments', return_value=cues), \
                    patch.object(review.wave, 'open'), \
                    patch.object(review, 'translate', return_value=translated) as translate:
                result = review.reviewed_episode(fixture, 'model', 4, lambda *_: True,
                                                 subs.recognized_segments, series='Ranma ½')
                self.assertEqual(translate.call_args.kwargs['series'], 'Ranma ½')
                self.assertEqual(result, [(0, .72, 'Hi.'), (1, 1.3, 'Yes.'),
                                          (2, 3, 'Right.'), (3.8, 4, 'Thanks.')])

    def test_autodetected_japanese_uses_pcm_and_defers_on_missing_dependency(self):
        with tempfile.TemporaryDirectory() as work, patch.dict(os.environ, {
                'LETTO_JAPANESE_REVIEW': 'terra-sol'}), patch.object(subs, 'auto_model', return_value=work):
            def execute(cmd, timeout):
                if cmd[0] == subs.WHISPER:
                    Path(cmd[1]).with_suffix('.json').write_text('{"language":"ja"}')
                return True
            with patch.object(review, 'reviewed_episode', side_effect=ImportError) as generate:
                self.assertFalse(subs.generate_missing(
                    'ffmpeg', Path(work)/'fixture.mp4', [dict(index=1, tags={'language':'other'})],
                    Path(work), 10, execute, lambda *_: self.fail()))
                self.assertEqual(generate.call_args.args[0].suffix, '.wav')

    def test_opt_in_worker_defers_and_preserves_existing_captions(self):
        with tempfile.TemporaryDirectory() as work, patch.dict(os.environ, {
                'LETTO_JAPANESE_REVIEW': 'terra-sol'}), patch.object(subs, 'auto_model', return_value=work):
            video = Path(work)/'fixture.mp4'
            def call():
                return subs.generate_missing('ffmpeg', video, [dict(index=1, tags={'language':'jpn'})],
                                             Path(work), 10, lambda *_: True, lambda *_: self.fail())
            with patch.object(review, 'reviewed_episode', side_effect=ValueError) as generate:
                self.assertFalse(call())
                generate.assert_called_once()
                self.assertEqual(generate.call_args.args[0].suffix, '.wav')
                self.assertFalse(subs.sidecar(video, 'eng').exists())
                subs.sidecar(video, 'eng').write_text('existing')
                self.assertTrue(call())
                generate.assert_called_once()
                self.assertEqual(subs.sidecar(video, 'eng').read_text(), 'existing')

    def test_included_model_accepts_live_codex_check_reason_suffix(self):
        _, policy, status = self.availability()
        route = policy['choose'].return_value
        route.update(
            action='select',
            reason='Included allowance reported. (live Codex check; T3 snapshot stale)',
            target=dict(providerInstanceId='codex', model=review.TERRA,
                        options=policy['ROUTES']['general'][2]),
        )
        self.assertTrue(review.included_model(review.TERRA, 'codex'))
        route['reason'] = 'Existing OpenAI credits available.'
        self.assertFalse(review.included_model(review.TERRA, 'codex'))
        status.assert_not_called()
