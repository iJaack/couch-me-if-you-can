"""Local TV representation and mobile-compatible picture encoding."""

from fractions import Fraction
import json
import math
import re
import subprocess


TV_MAX_RATE = 50_000_000
SDR_TRANSFERS = {'bt709', 'gamma22', 'gamma28', 'smpte170m', 'smpte240m',
                 'iec61966-2-1', 'bt2020-10', 'bt2020-12'}
UNKNOWN = {None, 'unknown', 'unspecified', 'reserved'}
CHROMA_420 = {'yuv420p', 'yuv420p10le'}


def _rate(value):
    try:
        return max(0, Fraction(value or 0))
    except (ValueError, ZeroDivisionError, TypeError):
        return 0


def frame_rate(video):
    return max(_rate(video.get('avg_frame_rate')), _rate(video.get('r_frame_rate')))


def _unsupported_metadata(metadata):
    for side in metadata:
        name = side.get('side_data_type', '').lower()
        if any(kind in name for kind in ('dovi', 'dolby vision', 'dynamic hdr',
                                         'hdr10+', 'smpte2094')):
            return True
    return False


def _picture(video):
    if not video or (video.get('disposition') or {}).get('attached_pic'):
        return None
    sides = video.get('side_data_list') or []
    if _unsupported_metadata(sides):
        return None
    transfer = video.get('color_transfer')
    if transfer == 'smpte2084':
        if (video.get('pix_fmt') in {'yuv420p10le', 'yuv422p10le', 'yuv444p10le',
                                    'p010le', 'yuv420p12le'}
                and video.get('color_primaries') == 'bt2020'
                and video.get('color_space') == 'bt2020nc'):
            return 'hdr'
        return None
    if transfer in SDR_TRANSFERS:
        return 'sdr'
    if (transfer in UNKNOWN and video.get('pix_fmt') in
            {'yuv420p', 'yuvj420p', 'yuv422p', 'yuv444p', 'nv12'}
            and video.get('color_primaries') != 'bt2020'
            and video.get('color_space') not in {'bt2020nc', 'bt2020c'}
            and not any('mastering' in side.get('side_data_type', '').lower()
                        for side in sides)):
        return 'sdr'
    return None


def _video_rate(duration, max_bytes, audio_count, ceiling, floor):
    if not math.isfinite(duration) or duration <= 0 or max_bytes <= 0 or audio_count < 1:
        return None
    # Reserve 5% for container overhead and rate-control variance. AAC can
    # reach 512 kb/s per multichannel track in the standard cache mux.
    budget = min(ceiling, int(max_bytes * .95 * 8 / duration) - 512_000 * audio_count)
    return budget if budget >= floor else None


def _scale(width, height):
    return (f'scale=w={width}:h={height}:force_original_aspect_ratio=decrease:'
            'force_divisible_by=2:reset_sar=1:flags=lanczos+accurate_rnd')


def _pq_to_linear(channel):
    # ST 2084 EOTF. Float RGB retains values above SDR reference white
    # (100 cd/m²); the native scale transfer clips those before tone mapping.
    return (f"{channel}='st(0,pow(clip({channel}(X,Y),0,1),32/2523));"
            "100*pow(max(ld(0)-3424/4096,0)/(2413/128-2392/128*ld(0)),16384/2610)'")


def _pq_lut(path):
    size = 4096
    with path.open('w', encoding='ascii') as cube:
        cube.write(f'LUT_1D_SIZE {size}\n')
        for i in range(size):
            pq = (i / (size - 1)) ** (32 / 2523)
            light = 100 * (max(pq - 3424 / 4096, 0) / (2413 / 128 - 2392 / 128 * pq)) ** (16384 / 2610)
            cube.write(f'{light:.9g} {light:.9g} {light:.9g}\n')
    # FFmpeg unescapes filter options and then the filtergraph separately.
    filename = str(path).replace('\\', '\\\\').replace("'", "\\'").replace(':', '\\:')
    filename = filename.replace('\\', '\\\\')
    for special in "',;[]":
        filename = filename.replace(special, '\\' + special)
    return 'lut1d=file=' + filename


def mobile_video_args(video, duration, max_bytes, audio_count, *, hdr_lut=None, source=None):
    """Return bounded H.264 encode arguments or None for an unsafe conversion."""
    picture = _picture(video)
    fps = frame_rate(video) if picture else 0
    bitrate = _video_rate(duration, max_bytes, audio_count, 8_000_000, 750_000)
    if not fps or bitrate is None:
        return None
    if source is not None and (picture == 'hdr' or video.get('codec_name') == 'hevc'):
        from cache_media import FFPROBE

        if _frame_metadata(source, video['index'], duration, FFPROBE) is None:
            return None
    filters = []
    if video.get('field_order') in {'tt', 'bb', 'tb', 'bt'}:
        filters.append('bwdif=mode=send_frame')
    if fps > 60:
        filters.append('fps=60')
    scale = _scale(
        r"min(1920\,iw*if(gt(sar\,0)\,sar\,1))", r'min(1080\,ih)',
    )
    color_args = []
    if picture == 'hdr':
        # Resize the still-PQ picture before the per-pixel EOTF. FFmpeg then
        # compresses the highlight range and converts linear BT.2020 to BT.709.
        linear = (_pq_lut(hdr_lut) if hdr_lut is not None else
                  'geq=' + ':'.join(_pq_to_linear(channel) for channel in 'rgb'))
        filters += [
            scale, 'format=gbrpf32le', linear,
            'setparams=range=full:color_primaries=bt2020:color_trc=linear:colorspace=gbr',
            'tonemap=hable:desat=2:peak=100',
            'sidedata=delete:type=MASTERING_DISPLAY_METADATA',
            'sidedata=delete:type=CONTENT_LIGHT_LEVEL',
            'scale=out_primaries=bt709:out_transfer=bt709:out_color_matrix=bt709:out_range=tv',
        ]
        color_args = ['-colorspace', 'bt709', '-color_trc', 'bt709',
                      '-color_primaries', 'bt709', '-color_range', 'tv']
    else:
        filters.append(scale + ':out_range=tv')
    filters.append('format=yuv420p')
    return ['-c:v', 'h264_videotoolbox', '-profile:v', 'high', '-level:v', '4.2',
            '-vf', ','.join(filters), '-pix_fmt', 'yuv420p', '-fps_mode', 'passthrough',
            '-b:v', str(bitrate), '-maxrate', str(bitrate), '-bufsize', str(2 * bitrate),
            *color_args]


def _display_matrix(video):
    return any(s.get('side_data_type') == 'Display Matrix' and s.get('rotation', 0) != 0
               for s in video.get('side_data_list') or [])


def _compatible_hevc(video, allow_120):
    fps = frame_rate(video)
    return (video.get('codec_name') == 'hevc'
            and video.get('profile') in {'Main', 'Main 10'}
            and video.get('pix_fmt') in CHROMA_420
            and 0 < video.get('width', 0) <= 3840
            and 0 < video.get('height', 0) <= 2160
            and video.get('field_order') in {'progressive', 'unknown', None}
            and 0 < fps <= (Fraction(12001, 100) if allow_120 else Fraction(6001, 100))
            and 0 < (video.get('level') or 0) <= (156 if fps > Fraction(6001, 100) else 153)
            and not _display_matrix(video))


def _frame_metadata(source, video_index, duration, ffprobe):
    # Some MKV/HEVC files expose dynamic HDR only on decoded frames.
    intervals = f'%+#24,{max(0, duration - 5):.3f}%+#24'
    try:
        result = subprocess.check_output(
            [ffprobe, '-v', 'error', '-select_streams', str(video_index),
             '-read_intervals', intervals, '-show_entries', 'frame_side_data',
             '-of', 'json', str(source)], stderr=subprocess.DEVNULL, timeout=15,
        )
        frames = json.loads(result).get('frames', [])
    except (OSError, ValueError, subprocess.SubprocessError):
        return None
    metadata = {}
    for frame in frames:
        for side in frame.get('side_data_list') or []:
            if _unsupported_metadata([side]):
                return None
            metadata.setdefault(side['side_data_type'], side)
    return metadata if frames else None


def _hdr10_params(metadata):
    params = ['colorprim=bt2020', 'transfer=smpte2084', 'colormatrix=bt2020nc', 'hdr10=1']
    if mastering := metadata.get('Mastering display metadata'):
        values = []
        for label, channel in [('G', 'green'), ('B', 'blue'), ('R', 'red'), ('WP', 'white_point')]:
            x = round(Fraction(mastering[f'{channel}_x']) * 50_000)
            y = round(Fraction(mastering[f'{channel}_y']) * 50_000)
            values.append(f'{label}({x},{y})')
        maximum = round(Fraction(mastering['max_luminance']) * 10_000)
        minimum = round(Fraction(mastering['min_luminance']) * 10_000)
        params.append('master-display=' + ''.join(values) + f'L({maximum},{minimum})')
    light = metadata.get('Content light level metadata') or {}
    # x265 can emit zero values for unspecified content light information.
    if light.get('max_content') or light.get('max_average'):
        params.append(f"max-cll={light['max_content']},{light['max_average']}")
    return params


def _integer(value):
    try:
        return int(value)
    except (TypeError, ValueError):
        return 0


def _upscale_dimensions(video):
    try:
        sar = Fraction(video.get('sample_aspect_ratio', '1:1').replace(':', '/'))
    except (ValueError, ZeroDivisionError, AttributeError):
        sar = Fraction(1)
    if sar <= 0:
        sar = Fraction(1)
    dar = video['width'] * sar / video['height']
    if dar >= Fraction(16, 9):
        return 1920, max(2, 2 * round(960 / dar))
    return max(2, 2 * round(540 * dar)), 1080


def nominal_height(video):
    """Name a picture by its delivery format, so a 1920x800 film counts as 1080p."""
    sar = _rate((video.get('sample_aspect_ratio') or '1:1').replace(':', '/')) or 1
    lines = max(video['height'], video['width'] * sar * 9 / 16)
    # Encoders crop a few lines, for example 718 or 574.
    return next((size for size in (480, 576, 720, 1080, 1440) if lines <= size * 1.02), 2160)


def usable_source(video, audio, duration, size):
    """Conservative video-only floors. Container bytes give an upper bound."""
    if not math.isfinite(duration) or duration <= 0 or not size:
        return False
    height = nominal_height(video)
    floor = (3_000_000 if height > 1080 else 1_500_000 if height == 1080
             else 850_000 if height == 720 else 550_000)
    if video.get('codec_name') in ('hevc', 'av1', 'vp9'):
        floor *= .65
    audio_rate = sum(max(0, _integer(a.get('bit_rate'))) for a in audio)
    available = size * 8 / duration - audio_rate
    rate = _integer(video.get('bit_rate'))
    return (min(rate, available) if rate > 0 else available) >= floor


def improves_detail(source, candidate, width, height, duration, interrupted):
    """Compare equal-size central crops against ordinary bicubic playback."""
    from cache_media import FFMPEG

    def measure(path, seek, scale):
        filters = [f'scale={width}:{height}:flags=bicubic'] if scale else []
        filters += [f'crop={min(width, 960)}:{min(height, 540)}', 'blurdetect', 'blockdetect']
        log = subprocess.run(
            [FFMPEG, '-nostdin', '-hide_banner', '-nostats', '-ss', str(seek), '-i', str(path),
             '-map', '0:v:0', '-vf', ','.join(filters), '-frames:v', '4', '-an', '-f', 'null', '-'],
            capture_output=True, check=True, timeout=30).stderr
        values = dict(re.findall(rb'(blur|block) mean: ([0-9.]+)', log))
        return float(values.get(b'blur', 0)), float(values.get(b'block', 0))

    gains = 0
    for fraction in (.12, .5, .86):
        if interrupted():
            return False
        reference, blocks = measure(source, duration * fraction, True)
        result, artifacts = measure(candidate, duration * fraction, False)
        if min(reference, blocks, result, artifacts) <= 0:
            continue
        if artifacts > blocks * 1.05 or result > reference * 1.05:
            return False
        gains += result < reference * .97
    return gains >= 2


def describe(video):
    """Summarize a published picture for the details screens."""
    if not video or not video.get('width') or not video.get('height'):
        raise ValueError('Missing video stream')
    return dict(height=nominal_height(video),
                hdr=video.get('color_transfer') in ('smpte2084', 'arib-std-b67'))


def make_tv_copy(source, destination, tracks, duration, max_bytes, interrupted, *,
                 upscale=False, allow_120=False, target_mbps=None):
    """Create and verify an alternate TV MP4. Return its picture kind on success."""
    from cache_media import FFMPEG, FFPROBE, audio_language, decode_sample, mux_audio, probe, run

    if not tracks or not math.isfinite(duration) or duration <= 0 or max_bytes <= 0:
        return None
    if target_mbps is not None and (type(target_mbps) is not int or not 12 <= target_mbps <= 40):
        return None
    video, _, _, _ = probe(source)
    picture = _picture(video)
    if not picture:
        return None
    width, height = video.get('width', 0), video.get('height', 0)
    fps = frame_rate(video)
    average = _rate(video.get('avg_frame_rate')) or fps
    video_bitrate = _integer(video.get('bit_rate'))
    audio_bitrate = sum((_integer(track.get('bit_rate')) or 512_000)
                        if track.get('codec_name') == 'aac' else 512_000 for track, _ in tracks)
    max_rate = target_mbps * 1_000_000 if target_mbps is not None else TV_MAX_RATE
    uhd = height > 1080 or width > 1920
    half_rate = None
    if target_mbps is not None and not allow_120 and uhd:
        for nominal in (Fraction(120), Fraction(120_000, 1001)):
            if abs(average - nominal) < Fraction(1, 100) and abs(fps - nominal) < Fraction(1, 100):
                half_rate = nominal / 2
                break
    passthrough_120 = allow_120 and target_mbps is None
    encode = False
    if _compatible_hevc(video, passthrough_120 or half_rate) and (picture == 'hdr' or uhd or fps > 60):
        kind = 'hfr' if fps > 60 and not half_rate else 'hdr' if picture == 'hdr' else 'uhd'
        estimated_rate = (video_bitrate + audio_bitrate if video_bitrate else
                          source.stat().st_size * 8 / duration)
        if not half_rate and estimated_rate <= max_rate and estimated_rate * duration / 8 <= max_bytes:
            args = ['-c:v', 'copy']
        elif target_mbps is not None and uhd and (fps <= 60 or half_rate):
            ceiling = int(max_rate * .92) - audio_bitrate
            bitrate = _video_rate(duration, max_bytes, len(tracks), ceiling, 6_000_000)
            if bitrate is None:
                return None
            encode = True
            args = ['-pix_fmt', video['pix_fmt']]
            if half_rate:
                # Keep every other decoded frame. Use its exact new timebase
                # to avoid Matroska's millisecond rounding becoming jitter.
                timebase = 1 / half_rate
                args += ['-vf', fr'select=not(mod(n\,2)),settb={timebase},setpts=STARTPTS+N,'
                         f'fps={half_rate}:eof_action=pass',
                         '-enc_time_base', 'filter']
                average = half_rate
        else:
            return None
    elif (upscale and picture == 'sdr' and 0 < width < 1920 and 0 < height < 1080
          and 0 < fps <= 60 and video.get('field_order') == 'progressive'
          and not _display_matrix(video)):
        bitrate = _video_rate(duration, max_bytes, len(tracks), 7_000_000, 2_500_000)
        if bitrate is None:
            return None
        kind = 'upscaled'
        encode = True
        out_width, out_height = _upscale_dimensions(video)
        args = ['-vf', f'scale={out_width}:{out_height}:flags=lanczos+accurate_rnd,'
                'setsar=1,unsharp=5:5:0.25:5:5:0',
                '-pix_fmt', video['pix_fmt'] if video.get('pix_fmt') in CHROMA_420 else 'yuv420p']
    else:
        return None

    success = False
    try:
        if picture == 'hdr' or video.get('codec_name') == 'hevc':
            metadata = _frame_metadata(source, video['index'], duration, FFPROBE)
            if metadata is None:
                return None
            for side in video.get('side_data_list') or []:
                metadata.setdefault(side['side_data_type'], side)
        if encode:
            params = ['log-level=error', 'pools=4', 'frame-threads=2']
            if picture == 'hdr':
                params += _hdr10_params(metadata)
                if video.get('color_range') == 'pc':
                    params.append('range=full')
            if kind != 'upscaled':
                params.append('vbv-init=0.25')
                # At film cadences x265's default 250-frame interval can leave
                # the LG player waiting for over ten seconds at startup.
                if average < 50:
                    params.append(f'keyint={max(1, round(average * 2))}')
            args += ['-c:v', 'libx265', '-preset', 'veryfast', '-crf', '20',
                     '-x265-params', ':'.join(params),
                     '-maxrate', str(bitrate), '-bufsize',
                     str(bitrate if kind == 'upscaled' else bitrate // 2),
                     '-fps_mode', 'passthrough']
        decoder_threads = '4' if encode and kind != 'upscaled' else '2'
        command = [FFMPEG, '-nostdin', '-y', '-v', 'error', '-xerror', '-threads', decoder_threads,
                   '-i', str(source), '-map', f"0:{video['index']}", *args,
                   '-tag:v', 'hvc1', *mux_audio(tracks), '-fs', str(max_bytes),
                   '-movflags', '+faststart+write_colr', str(destination)]
        timeout = 1800
        if encode:
            # The Mini took up to 14 seconds per second of 4K60 in paired
            # tests. A film-length job needs the same headroom as a short one.
            factor = 2 if kind == 'upscaled' else 20 if average >= 50 else 10
            timeout = max(timeout, duration * factor)
        if not run(command, interrupted, timeout) or not 0 < destination.stat().st_size <= max_bytes:
            return None
        out, audio, _, end = probe(destination)
        tolerance = min(2, max(.15, duration * .01))
        if (not out or not _compatible_hevc(out, passthrough_120) or _picture(out) != picture
                or out.get('codec_tag_string') != 'hvc1'
                or not end > 0 or not abs(end - duration) <= tolerance
                or not abs(float(out.get('duration', 'nan')) - duration) <= tolerance
                or abs((_rate(out.get('avg_frame_rate')) or frame_rate(out)) - average) > Fraction(1, 10)
                or any(track.get('codec_name') != 'aac' for track in audio)
                or [audio_language(track) for track in audio] != [lang for _, lang in tracks]
                or destination.stat().st_size * 8 / end > max_rate
                or (kind == 'upscaled' and not (out['width'] <= 1920 and out['height'] <= 1080))
                or (kind != 'upscaled' and (out['width'], out['height']) != (width, height))):
            return None
        if encode and picture == 'hdr':
            output_metadata = _frame_metadata(destination, out['index'], end, FFPROBE)
            if output_metadata is None:
                return None
            for side in out.get('side_data_list') or []:
                output_metadata.setdefault(side['side_data_type'], side)
            if _hdr10_params(metadata) != _hdr10_params(output_metadata):
                return None
        starts = {min(5, end / 4), max(0, end - 8)}
        success = all(decode_sample(destination, start, interrupted) for start in sorted(starts))
        if success and kind == 'upscaled':
            success = improves_detail(source, destination, out_width, out_height, duration, interrupted)
        return kind if success else None
    except (KeyError, OSError, ValueError, ZeroDivisionError, subprocess.SubprocessError):
        return None
    finally:
        if not success:
            destination.unlink(missing_ok=True)
