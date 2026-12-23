import json
from pathlib import Path
import sys
import tempfile
from types import SimpleNamespace
import unittest
from unittest.mock import patch

import cache_media
import cache_policy
import cache_subtitles as captions
import caption_japanese
from cache_server import Service
from test_cache import CURRENT, FILM_ITEM


class AutoCaptionTests(unittest.TestCase):
    def setUp(self):
        directory = tempfile.TemporaryDirectory()
        self.addCleanup(directory.cleanup)
        base = Path(directory.name)
        (base/'stremio-up.json').write_text(json.dumps({'torrentioFilters': 'providers=yts|language=italian'}))
        self.service = Service(base, dict(lan='10.77.0.21', clients=['10.77.0.22'], token='a' * 48))
        self.addCleanup(self.service.search_pool.shutdown)
        self.identity = CURRENT['id']
        self.service.state.update([CURRENT], {'card': self.identity}, [], [], set())
        self.video = self.service.state.file(self.identity)
        self.video.write_bytes(b'current media')
        self.signature = self.service.state.file_signature(self.identity)

    def backfill(self, audio, detected=None, *, shift=0, repeated=False, replace=False, edited=False,
                 japanese_model=True):
        calls = []
        text = {
            'it': 'Benvenuti, la cena è pronta.',
            'es': 'Bienvenidos, la cena está lista.',
            'en': 'Welcome, dinner is ready.',
            'ja': 'もう夕食の準備ができました。',
            'fr': 'Bienvenue, le dîner est prêt.',
        }

        def run(args, interrupted, timeout):
            if args[0] == cache_media.FFMPEG:
                calls.append(args[args.index('-map') + 1])
                return True
            if args[0] == captions.MLX_PYTHON:
                calls.append('contextual Japanese translation')
                reference = json.loads(Path(args[-2]).read_text())
                Path(args[-1]).write_text(json.dumps([
                    [start + shift, stop + shift, text['en']] for start, stop, _ in reference
                ]))
                return True
            mode = args[args.index('--task') + 1]
            source = args[args.index('--language') + 1] if '--language' in args else detected
            calls.append((mode, source))
            start = 10 + (shift if mode == 'translate' else 0)
            segments = [{'start': start, 'end': start + 3,
                         'text': text['en' if mode == 'translate' else source]}]
            if repeated:
                segments *= 4
            Path(args[1]).with_suffix('.json').write_text(json.dumps({
                'language': source, 'segments': segments,
            }))
            if replace:
                next_video = self.video.with_suffix('.next')
                next_video.write_bytes(b'new media')
                next_video.replace(self.video)
            if edited:
                captions.sidecar(self.video, captions.language(source)).write_text('existing subtitle')
            return True

        with patch.object(captions, 'auto_model', return_value='fixture-model'), \
                patch.object(captions, 'MLX_PYTHON', sys.executable), \
                patch.dict('os.environ', {'LETTO_JAPANESE_TRANSLATION_MODEL':
                                          str(self.service.work) if japanese_model else '',
                                          'LETTO_JAPANESE_TRANSLATION_PYTHON': ''}), \
                patch.object(cache_media, 'probe', return_value=({'avg_frame_rate': '24/1'}, audio, [], 60)), \
                patch.object(cache_media, 'run', side_effect=run), \
                patch('cache_server.shutil.disk_usage', return_value=SimpleNamespace(free=cache_policy.FREE + 50_000_000)):
            result = self.service.caption_episode(self.identity, self.signature)
        self.assertEqual(list(self.service.work.glob('.auto-caption-*')), [])
        return result, calls

    def test_language_routing_and_cache_state(self):
        for tagged, detected, code in [('ita', None, 'ita'), ('spa', None, 'spa'),
                                       ('eng', None, 'eng'), ('und', 'es', 'spa'), ('jpn', 'ja', 'eng')]:
            with self.subTest(tagged=tagged, detected=detected):
                track = dict(index=2, tags={'language': tagged})
                okay, calls = self.backfill([track], detected)
                self.assertTrue(okay)
                self.assertEqual(calls[0], '0:2')
                self.assertEqual(len(calls), 3 if tagged == 'jpn' else 2)
                if tagged == 'jpn':
                    self.assertEqual(calls, ['0:2', ('transcribe', 'ja'),
                                             'contextual Japanese translation'])
                state = self.service.state.public()['items'][self.identity]
                self.assertEqual(state['status'], 'Ready')
                self.assertEqual(state['subtitles'], [code])
                self.assertTrue(captions.valid(captions.sidecar(self.video, code), 60))
                captions.sidecar(self.video, code).unlink()

    def test_existing_caption_is_kept_and_english_track_wins(self):
        spanish = captions.sidecar(self.video, 'spa')
        spanish.write_text('curated Spanish caption')
        tracks = [dict(index=1, tags={'language': 'jpn'}, disposition={'default': 1}),
                  dict(index=2, tags={'language': 'spa'}), dict(index=3, tags={'language': 'eng'})]
        okay, calls = self.backfill(tracks)
        self.assertTrue(okay)
        self.assertEqual(calls, ['0:3', ('transcribe', 'en')])
        self.assertEqual(spanish.read_text(), 'curated Spanish caption')
        self.assertEqual(self.backfill(tracks), (True, []))

    def test_rejects_repeated_dialogue_or_shifted_translation(self):
        tracks = [dict(index=2, tags={'language': 'jpn'})]
        for failure in ({'shift': 12}, {'repeated': True}):
            with self.subTest(failure=failure):
                okay, _ = self.backfill(tracks, 'ja', **failure)
                self.assertFalse(okay)
                self.assertFalse(captions.sidecar(self.video, 'eng').exists())
                self.assertEqual(self.service.state.public()['items'][self.identity]['status'], 'Ready')

    def test_japanese_model_unavailable_keeps_episode_playable_without_raw_translation(self):
        track = dict(index=2, tags={'language': 'jpn'})
        okay, calls = self.backfill([track], japanese_model=False)
        self.assertFalse(okay)
        self.assertEqual(calls, ['0:2', ('transcribe', 'ja')])
        self.assertFalse(captions.sidecar(self.video, 'eng').exists())
        self.assertEqual(self.service.state.public()['items'][self.identity]['status'], 'Ready')

    def test_other_foreign_audio_keeps_whisper_translation(self):
        track = dict(index=2, tags={'language': 'fra'})
        okay, calls = self.backfill([track], 'fr')
        self.assertTrue(okay)
        self.assertEqual(calls, ['0:2', ('transcribe', 'fr'), ('translate', 'fr')])

    def test_japanese_model_uses_configured_runtime(self):
        source = [(1, 2, '広田さん？')]
        with tempfile.TemporaryDirectory() as folder, patch.dict('os.environ', {
            'LETTO_JAPANESE_TRANSLATION_MODEL': folder,
            'LETTO_JAPANESE_TRANSLATION_PYTHON': sys.executable,
        }):
            def execute(args, timeout):
                self.assertEqual(args[0], sys.executable)
                self.assertEqual(json.loads(Path(args[-2]).read_text()), [[1, 2, '広田さん？']])
                Path(args[-1]).write_text(json.dumps([[1, 2, 'Hirota?']]))
                return True

            self.assertEqual(captions.translate_japanese(source, Path(folder), 60, execute),
                             [[1, 2, 'Hirota?']])

    def test_contextual_review_corrects_referent_at_source_cue_time(self):
        source = [(1, 2, '広田さん？'), (3, 5, '奥さんの写真だよ。')]
        responses = iter(['1|Hirota?\n2|My wife’s photo.\n\nEND', '2|His wife’s photo.\nEND'])
        prompts = []

        def complete(prompt):
            prompts.append(prompt)
            return next(responses)

        self.assertEqual(caption_japanese.translate(source, complete),
                         [(1, 2, 'Hirota?'), (3, 5, 'His wife’s photo.')])
        self.assertIn('広田さん', prompts[1])
        self.assertIn('My wife’s photo.', prompts[1])

    def test_incomplete_or_duplicate_model_rows_are_rejected(self):
        for response in ['1|Hello', '1|Hello\n1|Goodbye\nEND', '1|こんにちは\nEND']:
            with self.subTest(response=response), self.assertRaises(ValueError):
                caption_japanese.translate([(1, 2, 'こんにちは')], lambda prompt: response)

    def test_low_disk_space_defers_without_running_whisper(self):
        track = dict(index=2, tags={'language': 'eng'})
        with patch.object(cache_media, 'probe', return_value=({}, [track], [], 60)), \
                patch('cache_server.shutil.disk_usage', return_value=SimpleNamespace(free=cache_policy.FREE)), \
                patch.object(captions, 'generate_missing') as generate:
            self.assertFalse(self.service.caption_episode(self.identity, self.signature))
        generate.assert_not_called()

    def test_never_attaches_to_a_replacement_or_overwrites_a_concurrent_caption(self):
        tracks = [dict(index=2, tags={'language': 'eng'})]
        target = captions.sidecar(self.video, 'eng')
        okay, _ = self.backfill(tracks, edited=True)
        self.assertTrue(okay)
        self.assertEqual(target.read_text(), 'existing subtitle')
        target.unlink()
        okay, _ = self.backfill(tracks, replace=True)
        self.assertFalse(okay)
        self.assertFalse(target.exists())

    def test_video_conversion_does_not_block_background_captions(self):
        with self.service.picture_worker, \
                patch.object(captions, 'auto_model', return_value='fixture-model'), \
                patch('cache_server.shutil.disk_usage', return_value=SimpleNamespace(free=cache_policy.FREE + 50_000_000)), \
                patch.object(self.service.stop, 'wait', side_effect=lambda timeout: self.service.stop.set()), \
                patch.object(self.service, 'caption_episode', return_value=True) as caption:
            self.service.backfill_captions()
        caption.assert_called_once_with(self.identity, self.signature)

    def test_movie_checks_verified_external_captions_before_whisper(self):
        state = self.service.state
        state.update([CURRENT], {}, [FILM_ITEM], [], set())
        identity = FILM_ITEM['id']
        video = state.file(identity)
        video.write_bytes(b'validated movie')
        signature = state.file_signature(identity)
        state.movie_checks[identity] = signature, FILM_ITEM['runtime']
        track = dict(index=2, tags={'language': 'eng'})
        picture = {'avg_frame_rate': '24/1'}
        verifier = object()

        def find(ffmpeg, source, work, item, stream, duration, existing, execute, verify):
            self.assertEqual(source, video)
            self.assertEqual(item['kind'], 'movie')
            self.assertIs(verify, verifier)
            candidate = work/'eng.vtt'
            candidate.write_text('verified external captions')
            return {'eng': candidate}

        def generate(ffmpeg, source, audio, work, duration, execute, publish, *, existing):
            self.assertEqual(existing, {'eng'})
            self.assertEqual(state.public()['items'][identity]['detail'], 'Generating subtitles')
            self.assertEqual(captions.sidecar(video, 'eng').read_text(), 'verified external captions')
            return True

        with patch.object(cache_media, 'probe', return_value=(picture, [track], [], 8400)), \
                patch('cache_server.shutil.disk_usage',
                      return_value=SimpleNamespace(free=cache_policy.FREE + 500_000_000)), \
                patch.object(captions, 'sync_verifier', return_value=verifier), \
                patch.object(captions, 'find_missing', side_effect=find) as external, \
                patch.object(captions, 'generate_missing', side_effect=generate) as local:
            self.assertTrue(self.service.caption_episode(identity, signature))
        external.assert_called_once()
        local.assert_called_once()
        self.assertNotIn(identity, state.caption_stages)
        self.assertEqual(state.public()['items'][identity]['subtitles'], ['eng'])

    def test_maintenance_prioritizes_episodes_and_checks_audio_once_per_signature(self):
        state = self.service.state
        state.update([CURRENT], {}, [FILM_ITEM], [], set())
        identity = FILM_ITEM['id']
        state.file(identity).write_bytes(b'validated movie')
        movie_signature = state.file_signature(identity)
        state.movie_checks[identity] = movie_signature, FILM_ITEM['runtime']
        calls = []
        cycles = 0

        def wait(_):
            nonlocal cycles
            cycles += 1
            if cycles == 1:
                replacement = self.video.with_suffix('.next')
                replacement.write_bytes(b'updated episode')
                replacement.replace(self.video)
            if cycles == 2:
                self.service.stop.set()

        with patch.object(self.service.stop, 'wait', side_effect=wait), \
                patch('cache_server.shutil.disk_usage', return_value=SimpleNamespace(free=cache_policy.FREE)), \
                patch.object(captions, 'auto_model', return_value='fixture'), \
                patch.object(self.service, 'backfill_audio',
                             side_effect=lambda *args: calls.append(('audio', *args)) or True), \
                patch.object(self.service, 'caption_episode',
                             side_effect=lambda *args: calls.append(('captions', *args)) or True):
            self.service.backfill_captions()
        self.assertEqual(calls, [
            ('audio', self.identity, self.signature), ('captions', self.identity, self.signature),
            ('audio', identity, movie_signature), ('captions', identity, movie_signature),
            ('audio', self.identity, state.file_signature(self.identity)),
            ('captions', self.identity, state.file_signature(self.identity)),
        ])

    def test_foreground_queue_pauses_backfill(self):
        self.video.unlink()
        with patch.object(self.service.stop, 'wait', side_effect=lambda _: self.service.stop.set()), \
                patch.object(self.service, 'caption_episode') as caption, \
                patch.object(self.service, 'backfill_audio') as repair:
            self.service.backfill_captions()
        caption.assert_not_called()
        repair.assert_not_called()

    def test_recognition_ignores_empty_instantaneous_segments(self):
        transcript = {'segments': [
            {'text': '', 'start': 0, 'end': 0},
            {'text': 'Welcome home.', 'start': 2, 'end': 3},
        ]}
        self.assertEqual(captions.recognized_segments(transcript, 20), [(2, 3, 'Welcome home.')])
        transcript['segments'][1]['end'] = 2
        with self.assertRaisesRegex(ValueError, 'Invalid generated subtitle timing'):
            captions.recognized_segments(transcript, 20)

    def test_isolated_recognition_loop_keeps_the_rest_of_the_episode(self):
        transcript = {'segments': [
            {'text': 'Repeated line' if 20 <= i < 24 else f'Dialogue {i}',
             'start': i, 'end': i + 1}
            for i in range(50)
        ]}
        cues = captions.recognized_segments(transcript, 60)
        self.assertEqual(len(cues), 46)
        self.assertEqual(cues[19:21], [(19, 20, 'Dialogue 19'), (24, 25, 'Dialogue 24')])

    def test_auto_model_falls_back_when_primary_auto_model_dir_is_missing(self):
        with tempfile.TemporaryDirectory() as folder:
            root = Path(folder)
            whisper = root/'mlx_whisper'
            whisper.write_text('')
            fallback = root/'small-mlx'
            fallback.mkdir()
            with patch.object(captions, 'WHISPER', str(whisper)), patch.dict('os.environ', {
                'LETTO_AUTO_CAPTION_MODEL': str(root/'deleted-hf-snapshot'),
                'LETTO_CAPTION_MODEL': str(fallback),
            }):
                self.assertEqual(captions.auto_model(), str(fallback))
            with patch.object(captions, 'WHISPER', str(whisper)), patch.dict('os.environ', {
                'LETTO_AUTO_CAPTION_MODEL': str(root/'deleted-hf-snapshot'),
                'LETTO_CAPTION_MODEL': str(root/'also-missing'),
            }):
                self.assertIsNone(captions.auto_model())
