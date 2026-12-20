"""Transcribe Japanese speech in short, silence-bounded windows on the Mini."""

import json
import os
from pathlib import Path
import re
import subprocess
import sys
import wave


def windows(scores, duration):
    runs = []
    for i, score in enumerate(scores):
        if score < .45:
            continue
        if not runs or i - runs[-1][1] > 9:
            runs.append([i, i])
        else:
            runs[-1][1] = i
    groups = []
    for first, last in runs:
        if last - first < 4:
            continue
        start, stop = first * .032, (last + 1) * .032
        if not groups or stop - groups[-1][0] > 26 or start - groups[-1][1] > 5:
            groups.append([start, stop])
        else:
            groups[-1][1] = stop
    for i, (start, stop) in enumerate(groups):
        left = (groups[i - 1][1] + start) / 2 if i else 0
        right = (groups[i + 1][0] + stop) / 2 if i + 1 < len(groups) else duration
        yield max(start - .6, left), min(stop + .6, right)


def sound_windows(wav):
    helper = Path(__file__).with_name('caption_sounds.swift')
    data = subprocess.check_output(['/usr/bin/swift', str(helper), str(wav)],
                                   text=True, timeout=300)
    return [tuple(map(float, row.split())) for row in data.splitlines()]


def songs(sounds):
    """Require sustained music, recurring singing and no clear spoken passage."""
    run = []
    for window in [*sounds, None]:
        if window:
            a, b, music, singing, speech, _ = window
            if music >= 35 and speech < 75 and (speech < 60 or singing >= 40):
                run.append(window)
                continue
        if run and run[-1][1] - run[0][0] >= 30 and sum(w[3] >= 40 for w in run) >= 4:
            # Each adjacent classification overlaps half a window. Keep
            # transition audio available to the speech coverage check.
            yield run[0][0] + .75, run[-1][1] - .75
        run = []


def missing_speech(scores, left, right):
    return right - left > 4 and sum(v >= .6 for v in scores[int((left+.3)/.032):int((right-.3)/.032)]) >= 125


def collapsed(row):
    text = row['text']
    length = row['end'] - row['start']
    return (re.search(r'(.)\1{7,}', text) or len(text) > 100
            or (length >= 8 and len(text) < length)
            or text.rstrip('。!！') in ('エンディング', 'オープニング', 'ご視聴ありがとうございました'))


def recover(segments, scores, sounds, decode):
    """Re-decode damaged passages with context, retaining adjacent good cues."""
    duration = len(scores) * .032
    music = list(songs(sounds))
    for a, b in music:
        for i in range(int(a/.032), min(len(scores), int(b/.032))):
            scores[i] = 0

    def in_song(a, b):
        return any(min(b, end) - max(a, start) >= .8 * (b - a) for start, end in music)

    kept = [row for row in segments if not in_song(row['start'], row['end'])]
    result = []
    left = 0
    damaged = None
    damage_end = 0
    for row in [*kept, None]:
        if row and collapsed(row):
            if damaged is None:
                damaged = row['start']
            damage_end = row['end']
            continue
        right = row['start'] if row else duration
        if damaged is None and missing_speech(scores, left, right):
            laughs = [(a, b) for a, b, _, _, speech, laughter in sounds
                      if left <= a < b <= right and laughter >= 75 and speech < 30]
            for first, second in zip(laughs, laughs[1:]):
                if first[1] > second[0]:
                    result.append(dict(start=first[0], end=second[1], text='（笑い声）'))
                    left = second[1]
                    break
        if damaged is not None or missing_speech(scores, left, right):
            start = left if damaged is None else damaged
            stop = right
            # A stalled decode can lose the next short reply as well.
            if damaged is not None and sum(v >= .6 for v in scores[int(damage_end/.032):int(right/.032)]) < 32:
                stop = min(right, damage_end + 1)
            if stop - start <= 30:
                # Bound context to one Whisper window. Do not copy dialogue
                # from the surrounding padding into a damaged passage.
                before, after = (6, 4) if stop - start <= 20 else (4, 2)
                begin = max(0, int(start) - before, int(stop) + after - 30)
                for retry in decode(begin, min(duration, int(stop) + after, begin + 30)):
                    a, b = max(left, start - .5, retry['start']), min(stop, retry['end'])
                    if (b - a >= .12 and b - a >= .6 * (retry['end'] - retry['start'])
                            and not collapsed(retry) and not in_song(a, b)):
                        result.append(dict(start=a, end=b, text=retry['text']))
            damaged = None
        if row:
            result.append(row)
            left = row['end']
    return result


def verified_segments(transcript, duration, recognize):
    scores = transcript['activity']
    if not scores or abs(len(scores) * .032 - duration) > 2:
        raise ValueError('Speech activity duration mismatch')
    cues = []
    for start, end, text in recognize(transcript, duration):
        # Whisper often appends a whole sign-off to a fraction of a second of noise.
        if (re.fullmatch(r'(?:はい[、, ]*)?(?:ご視聴|どうも)?ありがとうございました[。.!！]*', text)
                and sum(v >= .5 for v in scores[int(start/.032):int(end/.032)]) < 12):
            continue
        cues.append((start, end, text))
    if not cues:
        raise ValueError('No Japanese dialogue found')
    # Hold a track if several seconds of detected speech have no transcription.
    for left, right in zip([0] + [e for _, e, _ in cues], [s for s, _, _ in cues] + [duration]):
        if missing_speech(scores, left, right):
            raise ValueError('Untranscribed speech interval')
    return cues


def check_amounts(segments, boundaries, decode):
    """Recheck a count heard as money just after a transcription window cut."""
    for previous, cue in zip(segments, segments[1:]):
        a, b = cue['start'], cue['end']
        amount = re.search(r'(\d+)(?:万|億)?円', cue['text'])
        if (not amount or b - a > 3 or a - previous['end'] > 2
                or not any(0 <= a - edge < 1 for edge in boundaries)):
            continue
        # A nearby repetition gives us an independent constraint on the unit.
        count = re.search(r'(?<!\d)' + amount[1] + r'[枚本個人冊台件回匹]', previous['text'])
        if not count:
            continue
        candidate = cue['text'][:amount.start()] + count[0] + cue['text'][amount.end():]
        votes = []
        for before, after in ((10, 6), (6, 10)):
            rows = decode(max(0, a - before), b + after)
            # A second decode may join this speech to the next line.
            matches = [s['text'] for s in rows if abs(s['start'] - a) < .5 and s['end'] >= b - .5]
            if len(matches) == 1:
                votes.append(matches[0])
        if len(votes) == 2 and all(v.startswith(candidate) for v in votes):
            cue['text'] = candidate
        elif len(votes) != 2 or not all(v.startswith(cue['text']) for v in votes):
            raise ValueError('Conflicting Japanese count and currency readings')


def load_audio(wav):
    import mlx.core as mx
    import numpy as np

    with wave.open(str(wav)) as f:
        if (f.getframerate(), f.getnchannels(), f.getsampwidth()) != (16000, 1, 2):
            raise ValueError('Expected 16 kHz mono PCM')
        samples = np.frombuffer(f.readframes(f.getnframes()), dtype='<i2').astype('float32') / 32768
    mx.set_cache_limit(256 * 1024**2)
    return samples


def decode(samples, model, start, end):
    from mlx_whisper import transcribe as recognize

    segments = []
    result = recognize(samples[round(start * 16000):round(end * 16000)],
                       path_or_hf_repo=str(model), language='ja', task='transcribe',
                       word_timestamps=True, condition_on_previous_text=False,
                       temperature=0.0, verbose=None)
    for seg in result['segments']:
        text = seg['text'].strip()
        a, b = round(start + seg['start'], 3), round(min(end, start + seg['end']), 3)
        if text and a < b:
            segments.append(dict(start=a, end=b, text=text))
    return segments


def readings(wav, model, targets):
    """Offer the reviewer a second local reading only for overlapping speech."""
    samples = load_audio(wav)
    answers = []
    for a, b in targets:
        rows = decode(samples, model, max(0, int(a)-6), min(len(samples)/16000, int(b)+5))
        matches = [row['text'] for row in rows if not collapsed(row)
                   and min(b, row['end']) - max(a, row['start']) >= .5 * (row['end']-row['start'])]
        answers.append(' '.join(matches))
    return answers


def transcribe(wav, whisper, silero):
    from functools import partial
    import numpy as np
    import torch

    samples = load_audio(wav)
    primary = partial(decode, samples, whisper)
    torch.set_num_threads(1)
    detector = torch.jit.load(str(silero), map_location='cpu').eval()
    detector.reset_states()
    scores = []
    with torch.inference_mode():
        for offset in range(0, len(samples), 512):
            chunk = samples[offset:offset + 512]
            if len(chunk) < 512:
                chunk = np.pad(chunk, (0, 512 - len(chunk)))
            scores.append(round(detector(torch.from_numpy(chunk), 16000).item(), 3))

    spans = list(windows(scores, len(samples) / 16000))
    segments = [seg for start, end in spans for seg in primary(start, end)]
    check_amounts(segments, [start for start, _ in spans], primary)
    retry = os.environ.get('LETTO_JAPANESE_RETRY_MODEL')
    if retry:
        if not Path(retry).is_absolute() or not Path(retry).is_dir():
            raise ValueError('Expected a local retry model')
        segments = recover(segments, scores, sound_windows(wav), partial(decode, samples, retry))
    return dict(language='ja', segments=segments, activity=scores)


if __name__ == '__main__':
    recheck = sys.argv[1] == '--recheck'
    audio, model, data, output = map(Path, sys.argv[2:] if recheck else sys.argv[1:])
    if (recheck and not model.is_absolute()) or not model.is_dir() or not data.is_file():
        raise ValueError('Expected a local model and input file')
    result = (readings(audio, model, json.loads(data.read_text())) if recheck
              else transcribe(audio, model, data))
    output.write_text(json.dumps(result, ensure_ascii=False))
