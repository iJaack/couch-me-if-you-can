"""Extract scene-local speaker hints from local audio with MLX Sortformer."""

import argparse
from collections import Counter
import json
import math
from pathlib import Path
import wave


RATE = 16000
SCENE_GAP = 9
WINDOW_LIMIT = 58
PADDING = 1.5


def cue_times(rows, duration):
    if not isinstance(rows, list):
        raise ValueError("cues must be a JSON list")
    times = []
    for row in rows:
        if not isinstance(row, list) or len(row) != 3 or not isinstance(row[2], str):
            raise ValueError("each cue must contain start, end and text")
        start, end, _ = row
        if (type(start) not in (int, float) or type(end) not in (int, float)
                or not math.isfinite(start) or not math.isfinite(end)
                or not 0 <= start < end <= duration + 0.1
                or (times and start < times[-1][0])):
            raise ValueError("invalid or out-of-order cue timing")
        times.append((start, end))
    return times


def scenes(cues):
    """Split at cue gaps, keeping bounded inference windows in long scenes."""
    first = 0
    for i, (start, end) in enumerate(cues):
        if i == first:
            continue
        if start - cues[i - 1][1] >= SCENE_GAP:
            yield cues[first:i]
            first = i
        elif end - cues[first][0] > WINDOW_LIMIT:
            # Prefer a gap within the latter part of the window.
            splits = (k for k in range(first + 1, i + 1) if cues[k][0] - cues[first][0] >= 35)
            split = max(splits, key=lambda k: cues[k][0] - cues[k - 1][1], default=i)
            yield cues[first:split]
            first = split
    if first < len(cues):
        yield cues[first:]


def dominant_speaker(cue, segments):
    start, end = cue
    scores = Counter()
    for left, right, speaker in segments:
        overlap = min(end, right) - max(start, left)
        if overlap > 0:
            scores[speaker] += overlap
    ranked = scores.most_common(2)
    if not ranked:
        return None
    speaker, seconds = ranked[0]
    if seconds < max(0.12, 0.34 * (end - start)):
        return None
    if len(ranked) == 2 and ranked[1][1] >= 0.35 * seconds:
        return None
    return speaker


def majority(votes):
    candidate, count = votes.most_common(1)[0]
    if count > 0.6 * votes.total():
        return candidate
    return None


def disagreements(primary, check):
    """Align permuted model slots only when both sides support the match."""
    pairs = [(main, other) for main, other in zip(primary, check)
             if main is not None and other is not None]
    same = {speaker: majority(Counter(other for main, other in pairs if main == speaker))
            for speaker, _ in pairs}
    reverse = {speaker: majority(Counter(main for main, other in pairs if other == speaker))
               for _, speaker in pairs}
    return {i for i, (main, other) in enumerate(zip(primary, check))
            if main is not None and other is not None
            and (same[main] != other or reverse[other] != main)}


def extract_speakers(cues, infer, duration):
    labels = []
    for group in scenes(cues):
        start, end = group[0][0], max(right for _, right in group)
        left, right = max(0, start - PADDING), min(duration, end + PADDING)
        primary_segments = infer(left, right)
        primary = [dominant_speaker(cue, primary_segments) for cue in group]
        uncertain = set()
        if end - start >= 12 and len(group) >= 3:
            # Changing context exposes speaker-slot collapse and unstable assignments.
            shift = 0.16 * (end - start)
            for a, b in ((left, end - shift), (start + shift, right)):
                segments = infer(a, b)
                check = [dominant_speaker(cue, segments)
                         if a + 0.25 <= cue[0] and cue[1] <= b - 0.25 else None
                         for cue in group]
                uncertain.update(disagreements(primary, check))
        names = {}
        for i, speaker in enumerate(primary):
            label = "?"
            if speaker is not None and i not in uncertain:
                label = names.setdefault(speaker, chr(ord("A") + len(names)))
            labels.append(("/" if i == 0 else "") + label)
    return labels


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("model", type=Path)
    parser.add_argument("wav", type=Path)
    parser.add_argument("cues", type=Path)
    parser.add_argument("output", type=Path)
    args = parser.parse_args()
    if not args.model.is_dir():
        parser.error("model must be an installed local Sortformer directory")
    if args.output.resolve() in (args.wav.resolve(), args.cues.resolve()):
        parser.error("output must be separate from the audio and cues")

    import mlx.core as mx
    import numpy as np
    from mlx_audio.vad import load

    mx.set_cache_limit(256 * 1024**2)
    with wave.open(str(args.wav), "rb") as audio:
        if (audio.getframerate(), audio.getnchannels(), audio.getsampwidth()) != (RATE, 1, 2):
            parser.error("wav must be mono 16 kHz 16-bit PCM audio")
        duration = audio.getnframes() / RATE
        cues = cue_times(json.loads(args.cues.read_text(encoding="utf-8")), duration)
        model = load(args.model)

        def infer(start, end):
            first, last = round(start * RATE), round(end * RATE)
            audio.setpos(first)
            samples = np.frombuffer(audio.readframes(last - first), dtype="<i2")
            # Very short or silent clips carry no reliable speaker signal.
            if len(samples) < RATE // 4 or not samples.any():
                return []
            offset = first / RATE
            segments = model.generate(samples.astype(np.float32) / 32768, sample_rate=RATE).segments
            return [(segment.start + offset, segment.end + offset, segment.speaker)
                    for segment in segments]

        labels = extract_speakers(cues, infer, duration)
    args.output.write_text(json.dumps(labels) + "\n", encoding="utf-8")


if __name__ == "__main__":
    main()
