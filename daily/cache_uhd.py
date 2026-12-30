"""Upgrade selected or newly downloaded progressive SDR titles on the Mini."""

import math
from pathlib import Path
import re
import subprocess
import tempfile

import cache_media as media
import cache_picture as picture
import cache_policy as policy


# VideoToolbox constant quality. Across eight scenes, an episode needed 2.4 Mbps
# instead of 4.7 at nearly the same SSIM. An animated film used 11% less and its
# worst scene improved. 65 pushed busy scenes over the budget for no visible gain.
# Adding -maxrate silently turns this mode off, so -fs remains the only ceiling.
QUALITY = 60


def _scale(video):
    # Double the existing display-aspect-aware HD fit, including anamorphic SD.
    width, height = (2 * n for n in picture._upscale_dimensions(video))
    filters = [f'scale_vt=w={width}:h={height}']
    if (width, height) != (3840, 2160):
        # Only letterboxed or pillarboxed frames need to leave VideoToolbox.
        filters += ['hwdownload', 'format=nv12', 'pad=3840:2160:(ow-iw)/2:(oh-ih)/2']
    return ','.join(filters + ['setsar=1'])


def _same_timing(before, after):
    before_duration, after_duration = media.stream_duration(before), media.stream_duration(after)
    return (before_duration is not None and after_duration is not None
            and abs(before_duration - after_duration) <= .1
            and abs(float(before.get('start_time', 0)) - float(after.get('start_time', 0))) <= .03)


def _audio_plan(audio):
    # AVFoundation can omit 6-channel AAC with an unspecified channel layout.
    # Put a stereo mix first for that language and retain every original packet.
    args, expected = [], []
    for i, track in enumerate(audio):
        index = len(expected)
        if track['channels'] == 6 and track.get('channel_layout') in (None, 'unknown'):
            args += ['-map', f'0:a:{i}', f'-c:a:{index}', 'aac', f'-ac:a:{index}', '2',
                     f'-b:a:{index}', '192k', f'-metadata:s:a:{index}', 'handler_name=Stereo',
                     f'-metadata:s:a:{index+1}', 'handler_name=Original 5.1',
                     f'-disposition:a:{index+1}', '0']
            expected.append(dict(track, channels=2, bit_rate=192000))
            track = dict(track, disposition={'default': 0})
        args += ['-map', f'0:a:{i}']
        expected.append(track)
    return args, expected


def _same_audio(before, after):
    def identity(track):
        return (track['codec_name'], track['channels'], track.get('tags', {}).get('language'),
                track.get('disposition', {}).get('default'))

    return len(before) == len(after) and all(
        identity(a) == identity(b) and _same_timing(a, b) for a, b in zip(before, after))


def verify(source, destination, interrupted, original=None):
    video, audio, subs, duration = original or media.probe(source)
    out, tracks, _, end = media.probe(destination)
    if (not video or not audio or subs or video['codec_name'] != 'h264'
            or picture._picture(video) != 'sdr' or not out or not picture._compatible_hevc(out, False)
            or picture._picture(out) != 'sdr' or out['codec_tag_string'] != 'hvc1'
            or out['sample_aspect_ratio'] != '1:1' or (out['width'], out['height']) != (3840, 2160)
            or not abs(end - duration) <= .1 or not _same_timing(video, out)
            or video.get('nb_frames') != out.get('nb_frames')
            or not _same_audio(_audio_plan(audio)[1], tracks)
            or abs(picture._rate(video['avg_frame_rate']) - picture._rate(out['avg_frame_rate'])) > .1):
        return False
    # FFmpeg can succeed after hitting -fs. Check late seeks as well as metadata.
    tail = min(float(s['duration']) for s in [out, *tracks])
    return all(media.decode_sample(destination, pos, interrupted)
               for pos in sorted({0, max(0, tail - 6)})) and not interrupted()


def _audio_hashes(path):
    raw = subprocess.check_output(
        [media.FFMPEG, '-nostdin', '-v', 'error', '-xerror', '-i', str(path),
         '-map', '0:a', '-c', 'copy', '-f', 'streamhash', '-hash', 'sha256', '-'],
        stderr=subprocess.DEVNULL, timeout=90)
    return re.findall(rb'SHA256=([a-f0-9]{64})', raw)


def prepare_native_repair(source, original, raw, trial, interrupted):
    """Keep the original timeline and audio while staging a better native picture."""
    video, audio, subs, duration = original
    donor, donor_audio, _, end = media.probe(raw)
    size = raw.stat().st_size
    if (not video or not audio or subs or duration <= 8 or not donor
            or picture.nominal_height(donor) < 720
            or not picture.usable_source(donor, donor_audio, end, size)
            or abs(duration - end) > .25):
        return None
    if media.alignment(source, raw, video, donor, duration, end, trial, interrupted) != (1, 0):
        return None
    video_args = (['-c:v', 'copy'] if media.mobile_compatible(donor, size) else
                  picture.mobile_video_args(donor, end, media.SOURCE_LIMIT, len(audio),
                                            hdr_lut=trial/'repair-pq.cube', source=raw))
    if not video_args:
        return None
    staged = trial/'quality.mp4'
    if not media.run([media.FFMPEG, '-nostdin', '-y', '-v', 'error', '-threads', '2',
                      '-i', str(source), '-i', str(raw), '-map', '1:v:0', '-map', '0:a',
                      *video_args, '-c:a', 'copy', '-fs', str(media.SOURCE_LIMIT),
                      '-movflags', '+faststart', str(staged)],
                     interrupted, max(1800, int(duration * 8))):
        return None
    signature = policy.State.signature(staged)
    out, tracks, _, finished = media.probe(staged)
    if (not signature or not out or not media.mobile_compatible(out, signature[1])
            or picture.nominal_height(out) < 720 or abs(finished - duration) > .1
            or not _same_timing(video, out) or not _same_audio(audio, tracks)
            or not all(media.decode_sample(staged, pos, interrupted) for pos in (0, duration - 6))
            or not picture.improves_detail(source, staged, out['width'], out['height'],
                                           duration, interrupted)):
        return None
    return staged, (signature, picture.describe(out)), finished


def prepare_native_uhd(source, original, raw, trial, interrupted, target_mbps=None):
    """Keep the playable copy's audio and timeline and verify a native UHD picture."""
    video, audio, subtitles, duration = original
    donor, donor_audio, _, end = media.probe(raw)
    if (not video or not audio or subtitles or duration <= 16 or not donor
            or any(track['codec_name'] != 'aac' for track in audio)
            or not picture._compatible_hevc(donor, False) or not picture._picture(donor)
            or max(donor['width'] / 3840, donor['height'] / 2160) < .98
            or abs(duration - end) > 1
            or not picture.usable_source(donor, donor_audio, end, raw.stat().st_size)):
        print('Cache native UHD rejected', 'incompatible media or duration', flush=True)
        return None
    if picture._frame_metadata(raw, donor['index'], end, media.FFPROBE) is None:
        print('Cache native UHD rejected', 'frame metadata', flush=True)
        return None
    alignment = media.alignment(source, raw, video, donor, duration, end, trial, interrupted,
                                native_uhd=True)
    if not alignment or alignment[0] != 1 or abs(alignment[1]) > .05:
        print('Cache native UHD rejected picture alignment', alignment or 'inconclusive', flush=True)
        return None
    staged = trial/'native-uhd.mp4'
    if not media.run([media.FFMPEG, '-nostdin', '-y', '-v', 'error', '-xerror',
                      '-i', str(raw), '-i', str(source), '-map', '0:v:0', '-map', '1:a',
                      '-c', 'copy', '-tag:v', 'hvc1', '-movflags', '+faststart+write_colr',
                      str(staged)], interrupted, 1800):
        print('Cache native UHD rejected', 'remux', flush=True)
        return None
    signature = policy.State.signature(staged)
    output, tracks, _, finished = media.probe(staged)
    bandwidth = (target_mbps * 1_000_000) if target_mbps else picture.TV_MAX_RATE
    if (not signature or signature[1] > media.TV_SOURCE_LIMIT or not output
            or signature[1] * 8 / duration > bandwidth or abs(finished - duration) > 1
            or not _same_timing(donor, output) or not _same_audio(audio, tracks)
            or picture.describe(output) != picture.describe(donor)
            or not all(media.decode_sample(staged, pos, interrupted, native_uhd=True)
                       for pos in (5, duration / 2, min(duration, finished) - 6))):
        print('Cache native UHD rejected', 'output verification', flush=True)
        return None
    return staged, picture.describe(output), finished



def follow_audio_remux(source, alternate, trial, interrupted, target_mbps=None):
    """Copy an already verified TV picture onto the unchanged base timeline."""
    _, audio, subtitles, duration = media.probe(source)
    picture_track, _, _, _ = media.probe(alternate)
    if not picture_track or not audio or not math.isfinite(duration) or duration <= 16:
        return None
    before = _audio_hashes(source)
    if len(before) != len(audio):
        return None
    staged = trial/'tv-audio.mp4'
    if not media.run([media.FFMPEG, '-nostdin', '-v', 'error', '-xerror',
                      '-i', str(alternate), '-i', str(source), '-map', '0:v:0', '-map', '1:a',
                      '-map', '1:s?', '-c', 'copy', '-tag:v', 'hvc1', '-movflags', '+faststart+write_colr',
                      str(staged)], interrupted, 1800):
        return None
    video, tracks, subs, end = media.probe(staged)
    bandwidth = target_mbps * 1_000_000 if target_mbps else picture.TV_MAX_RATE
    if (not video or not _same_timing(picture_track, video)
            or picture.describe(video) != picture.describe(picture_track)
            or abs(end - duration) > .5 or staged.stat().st_size > media.TV_SOURCE_LIMIT
            or staged.stat().st_size * 8 / duration > bandwidth
            or not _same_audio(audio, tracks) or len(subtitles) != len(subs)
            or before != _audio_hashes(staged)
            or not all(media.decode_sample(staged, p, interrupted, native_uhd=True)
                       for p in (5, duration / 2, min(duration, end) - 6))):
        return None
    return staged

def check_quality(source, destination, interrupted):
    """Require intact AAC payloads and compare decoded samples at source resolution."""
    video, audio, _, duration = media.probe(source)
    before = _audio_hashes(source)
    if interrupted() or len(before) != len(audio):
        return False
    after = _audio_hashes(destination)
    if [h for h in after if h in before] != before:
        return False
    width, height = (2 * n for n in picture._upscale_dimensions(video))
    graph = (f"[1:v]crop={width}:{height},scale={video['width']}:{video['height']}:flags=lanczos,"
             "setpts=PTS-STARTPTS[check];[0:v]setpts=PTS-STARTPTS[ref];"
             "[check][ref]ssim=stats_file=-")
    for fraction in (.12, .5, .86):
        if interrupted():
            return False
        seek = str(duration * fraction)
        raw = subprocess.check_output(
            [media.FFMPEG, '-nostdin', '-v', 'error', '-xerror', '-ss', seek, '-i', str(source),
             '-ss', seek, '-i', str(destination), '-lavfi', graph, '-frames:v', '24',
             '-an', '-f', 'null', '-'], stderr=subprocess.DEVNULL, timeout=30)
        scores = [float(s) for s in re.findall(rb'All:([0-9.]+)', raw)]
        if len(scores) < 24 or sum(scores) / len(scores) < .95:
            return False
    return picture.improves_detail(source, destination, width, height, duration, interrupted)


def encode(source, destination, max_bytes, interrupted):
    """Write a new candidate only. Leave existing paths and installation to the caller."""
    source, destination = Path(source), Path(destination)
    created = verified = False
    try:
        if interrupted() or max_bytes <= 0:
            return False
        video, audio, subtitles, duration = media.probe(source)
        if (picture._picture(video) != 'sdr' or video['codec_name'] != 'h264'
                or video['pix_fmt'] != 'yuv420p' or video.get('field_order') != 'progressive'
                or picture._display_matrix(video) or not 0 < video['width'] <= 1920
                or not 0 < video['height'] <= 1080 or not 0 < picture.frame_rate(video) <= 60
                or not math.isfinite(duration) or duration <= 0 or subtitles or not audio
                or any(track['codec_name'] != 'aac' for track in audio)):
            return False
        # Skip weak primaries and avoid multiplying storage for marginal gains.
        if (picture.nominal_height(video) < 720
                or not picture.usable_source(video, audio, duration, source.stat().st_size)):
            return False
        max_bytes = min(max_bytes, source.stat().st_size * 2)
        # Budget for every copied track and leave room for MP4 overhead and rate variance.
        mappings, expected = _audio_plan(audio)
        audio_rate = sum(int(a.get('bit_rate') or 512_000) for a in expected)
        rate = min(8_000_000, int(max_bytes * .94 * 8 / duration) - audio_rate)
        if rate < 2_000_000:
            return False
        fps = picture.frame_rate(video)
        command = lambda control: [
            media.FFMPEG, '-nostdin', '-y', '-v', 'error', '-xerror',
            '-hwaccel', 'videotoolbox', '-hwaccel_output_format', 'videotoolbox_vld',
            '-i', str(source), '-map', '0:v:0', '-c:a', 'copy', *mappings,
            '-vf', _scale(video), '-c:v', 'hevc_videotoolbox', '-profile:v', 'main',
            # Real-time VideoToolbox can drop frames even with passthrough timestamps.
            '-tag:v', 'hvc1', '-realtime', '0', '-prio_speed', '1',
            '-fps_mode', 'passthrough', '-enc_time_base', 'demux', '-g', str(round(2 * fps)),
            *control, '-fs', str(max_bytes),
            '-movflags', '+faststart', '-f', 'mp4', str(destination)]
        destination.touch(mode=0o600, exist_ok=False)
        created = True
        timeout = max(120, duration * 2)
        encoded = media.run(command(['-q:v', str(QUALITY)]), interrupted, timeout)
        # -fs ends a file early without an error. Fit demanding titles to the budget instead.
        if encoded and destination.stat().st_size > max_bytes * .95 and not interrupted():
            encoded = media.run(command(['-b:v', str(rate), '-maxrate:v', str(2 * rate)]),
                                interrupted, timeout)
        if not encoded or not 0 < destination.stat().st_size <= max_bytes or interrupted():
            return False
        verified = verify(source, destination, interrupted, (video, audio, subtitles, duration))
        return verified
    except (OSError, ValueError, KeyError, TypeError, OverflowError, media.Interrupted,
            subprocess.SubprocessError):
        return False
    finally:
        if created and not verified:
            destination.unlink(missing_ok=True)


def _origin(source):
    # Labels are optional. A verified upgrade must not fail over missing metadata.
    try:
        video = media.probe(source)[0]
        origin = dict(sourceHeight=picture.nominal_height(video))
        bitrate = picture._integer(video.get('bit_rate'))
        if bitrate:
            origin['sourceMbps'] = round(bitrate / 1e6, 1)
        return origin
    except (OSError, KeyError, TypeError, ValueError, subprocess.SubprocessError):
        return {}


def _convert(state, work, identity, job, cancelled):
    original = tuple(job['source'])
    limit = job['max_bytes']
    if not policy.ID.fullmatch(identity) or type(limit) is not int or not 0 < limit <= media.TV_SOURCE_LIMIT:
        return 'invalid'
    source = state.file(identity)
    with state.lock:
        if state.file_signature(identity) != original or identity not in state.db['items']:
            return 'changed'
        if (identity in state.downloads or identity in state.live() or not state.ready(identity)
                or cancelled()):
            return 'waiting'
        if state.picture_file(identity).exists():
            return 'changed'
        if not state.download_budget(identity, limit, work, picture=True):
            return 'space'

    # An encoder stopped by a brief playback lease can return after that lease ends.
    deferred = False

    def interrupted():
        nonlocal deferred
        with state.lock:
            deferred = (deferred or cancelled() or state.file_signature(identity) != original
                        or identity in state.live() or not state.download_budget(identity, 0, work))
            return deferred

    try:
        with tempfile.TemporaryDirectory(prefix='uhd-', dir=work) as directory:
            if 'tested' in job:
                # Only a staged pilot explicitly checked on the TVs may skip encoding.
                staged = work/'tested-uhd.mp4'
                expected = tuple(job['tested'])
                if not expected or state.signature(staged) != expected:
                    return 'changed'
                ok = verify(source, staged, interrupted)
            else:
                staged = Path(directory)/'candidate.mp4'
                ok = encode(source, staged, limit, interrupted)
                expected = state.signature(staged)
            if interrupted():
                return 'waiting'
            if not ok or not expected or expected[1] > limit:
                return 'validation'
            quality = check_quality(source, staged, interrupted)
            if interrupted():
                return 'waiting'
            if not quality:
                return 'quality'
            if state.replace_uhd(identity, original, staged, expected, _origin(source)):
                return 'replaced'
            return 'waiting' if interrupted() else 'changed'
    finally:
        with state.wake:
            state.downloads.pop(identity, None)
            state.picture_reservations.pop(identity, None)
            state.wake.notify_all()


def automatic(state, work, stop, picture_worker, *, native_uhd=False):
    """Process only primaries enrolled at download time, including after a restart."""
    print('Automatic UHD worker started', flush=True)
    while not stop.is_set():
        with state.lock:
            jobs = tuple(state.db.get('auto_uhd', {}).items())
        for identity, job in jobs:
            if stop.is_set() or not picture_worker.acquire(blocking=False):
                break

            def cancelled():
                # _convert checks this under state.lock before reserving the file and
                # during encoding. Let foreground queue, audio and language changes go first.
                wait_for_native = native_uhd and identity.startswith(('e-', 'm-'))
                return (stop.is_set() or wait_for_native or state.db.get('auto_uhd', {}).get(identity) is not job
                        or identity in state.pending_blends or identity in state.blends
                        or state.has_foreground_queue(exclude=identity)
                        or state.replacement(identity, job['source'], state.future_language(identity)))

            try:
                # Only the owner's migration may reuse a manually tested candidate.
                if not isinstance(job, dict) or job.keys() != {'source', 'max_bytes'}:
                    result = 'invalid'
                else:
                    result = _convert(state, work, identity, job, cancelled)
            except media.Interrupted:
                result = 'waiting'
            except (OSError, KeyError, TypeError, ValueError, OverflowError,
                    subprocess.SubprocessError) as error:
                result = type(error).__name__
            finally:
                picture_worker.release()

            if result in ('waiting', 'space'):
                continue
            print('Automatic UHD', identity, result, flush=True)
            with state.lock:
                queue = state.db.get('auto_uhd', {})
                if identity in queue and queue[identity] is job:
                    del queue[identity]
                    try:
                        state.persist()
                    except OSError as error:
                        print('Automatic UHD save', type(error).__name__, flush=True)

        with state.wake:
            if not stop.is_set():
                # Lease expiry and reclaimed disk space may have no notification.
                state.wake.wait(30)


def migrate(state, work, stop, picture_worker):
    """Run only the owner's frozen list. No automatic enrollment of new files."""
    plan = work.parent/'uhd-plan.json'
    progress = work.parent/'uhd-progress.json'
    stamp = state.signature(plan)
    if not stamp:
        return
    jobs = policy.load(plan, {})
    if not jobs or not isinstance(jobs, dict) or 'tested' not in next(iter(jobs.values())):
        return
    saved = policy.load(progress, {})
    results = saved.get('results', {}) if saved.get('plan') == list(stamp) else {}

    def cancelled():
        return stop.is_set() or state.signature(plan) != stamp

    while not cancelled():
        waiting = False
        for identity, job in jobs.items():
            if cancelled():
                return
            if results.get(identity) == 'replaced':
                continue
            if 'tested' in job and identity != next(iter(jobs)):
                return
            if identity not in results or results[identity] in ('waiting', 'working'):
                with picture_worker:
                    if cancelled():
                        return
                    results[identity] = 'working'
                    policy.save(progress, dict(plan=stamp, results=results))
                    try:
                        result = _convert(state, work, identity, job, cancelled)
                    except (OSError, KeyError, TypeError, ValueError, media.Interrupted,
                            subprocess.SubprocessError) as error:
                        result = 'waiting' if cancelled() else 'error'
                        print('UHD check', identity, type(error).__name__, flush=True)
                    results[identity] = result
                    policy.save(progress, dict(plan=stamp, results=results))
                    if result != 'waiting':
                        print('UHD', identity, result, flush=True)
            waiting |= results[identity] == 'waiting'
            if 'tested' in job and results[identity] != 'replaced':
                break
        if not waiting or stop.wait(30):
            return
