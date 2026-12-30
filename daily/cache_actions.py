"""Viewer operations for owned titles, using the existing cache and playback gates."""

from contextlib import suppress
from pathlib import Path
import math
import os
import subprocess
import tempfile
import time

import cache_media as media
import cache_policy as policy
import cache_subtitles as captions
import cache_uhd
import trakt_api


ACTIVE = ('queued', 'searching', 'checking')
TERMINAL_AGE = 7 * 86400
MAX_REQUESTS = 64
SOURCE_FAILURES = {
    'No matching source yet', 'Retrying slow source', 'Skipped unwanted dub',
    'No complete playable source was available',
}


class Actions:
    def __init__(self, service):
        self.service = service
        self.state = service.state
        self.inventory = {}

    @property
    def requests(self):
        return self.state.db.setdefault('viewer_requests', {})

    def save(self, records):
        previous = self.requests
        self.state.db['viewer_requests'] = records
        try:
            self.state.persist()
        except OSError:
            self.state.db['viewer_requests'] = previous
            raise
        self.state.wake.notify_all()

    def update(self, key, status, message=None, *, retry=None):
        with self.state.wake:
            entry = self.requests.get(key)
            if not entry or entry['status'] not in ACTIVE:
                return
            if (entry['status'], entry.get('message'), entry.get('retryAt')) == (status, message, retry):
                return
            record = dict(entry, status=status, updated=self.state.now(),
                          message=message, retryAt=retry)
            self.save({**self.requests, key: record})

    @staticmethod
    def key(identity, kind, code=None):
        return ':'.join(filter(None, (identity, kind, code)))

    def tracks(self, identity):
        with self.state.lock:
            if not self.state.owns(identity):
                return [], []
            signature = self.state.file_signature(identity) if self.state.ready(identity) else None
            previous = self.inventory.get(identity)
        if not signature:
            return [], []
        if not previous or previous[0] != signature:
            try:
                _, audio, embedded, _ = media.probe(self.state.file(identity), timeout=2)
            except (OSError, ValueError, subprocess.SubprocessError):
                return [], []
            previous = (signature,
                        sorted({code for track in audio if (code := media.audio_language(track))}),
                        sorted({code for track in embedded if (code := captions.track_language(track))}))
            with self.state.lock:
                if self.state.file_signature(identity) != signature:
                    return [], []
                if len(self.inventory) >= 96:
                    self.inventory.pop(next(iter(self.inventory)))
                self.inventory[identity] = previous
        return previous[1], sorted(set(previous[2]) | set(self.state.sidecar_languages(identity)))

    def summary(self, identity, *, track_info=None):
        state = self.state
        ready = state.ready(identity)
        quality = state.quality(identity) if ready else None
        native = state.native_picture(identity) if ready and self.service.tv_picture else None
        retry = abs(state.db['retry'].get(identity, 0))
        audio, subtitles = track_info or (None, state.sidecar_languages(identity) if ready else [])
        item = state.db['items'][identity]
        detail = state.detail(identity)
        return dict(
            id=identity, name=item['name'], episodeTitle=item.get('episodeTitle'),
            season=item.get('season'), episode=item.get('episode'), status=state.status(identity),
            stage=(state._stages or {}).get(identity), detail=detail,
            retryAt=retry if retry > state.now() else None,
            quality=quality, miniQuality=native[0].quality(identity, 'tv_quality') if native else (
                state.quality(identity, 'tv_quality') if self.service.upscale and state.picture(identity) else quality),
            nativeUhd=bool(native),
            originalLanguage=media.normalize_language(item.get('original_language')),
            audio=audio, subtitles=subtitles, ready=ready,
            canRetry=self.can_retry(identity, detail),
            canLookFor4K=self.can_uhd(identity, quality),
            transfer=self.service.download_rates.snapshot(identity),
            requests=[entry for entry in self.requests.values()
                      if entry['id'] == identity and entry['updated'] >= state.now() - TERMINAL_AGE],
        )

    def can_retry(self, identity, detail):
        return (not self.state.ready(identity) and identity in self.state.ordered()
                and self.service.dashboard.can_retry(identity)
                and detail in SOURCE_FAILURES)

    def can_uhd(self, identity, quality):
        height = quality.get('sourceHeight', quality['height']) if quality and quality.get('upscaled') else (
            quality['height'] if quality else 0)
        return bool(self.service.tv_picture and 0 < height < 2160
                    and self.state.repair_eligible(identity, True)
                    and not self.state.native_picture(identity, include_failed=True))

    def upcoming(self, identity):
        state = self.state
        with state.lock:
            item = state.db['items'].get(identity, {}).copy()
        if item.get('kind') != 'series':
            return [], None
        path = f"/shows/{item['trakt']}/seasons?extended=episodes,full"
        try:
            known = self.service.details.get(path)
            seasons = known[1] if known and known[0] > time.time() else (
                self.service.details_for(self.service.reader(), path))
        except (OSError, trakt_api.Unavailable):
            return [], 'Episode schedule unavailable'
        upcoming = []
        for _ in range(self.service.prefetch_depth):
            item = policy.next_episode(item, seasons, state.now())
            if not item:
                break
            upcoming.append(item)
        return upcoming, None

    def prepare_ids(self, upcoming):
        state = self.state
        ordered = set(state.ordered())
        urgent = state.db.get('urgent', ())
        slots = max(0, policy.MAX_URGENT - len(urgent))
        eligible = [i for item in upcoming if (i := item['id']) in ordered and state.owns(i)
                    and i not in state.db['watched'] and i not in state.downloads
                    and i not in urgent and not state.ready(i)]
        return eligible[:slots]

    def status(self, identity, *, include_next=False):
        if not isinstance(identity, str) or not policy.ID.fullmatch(identity):
            return {'ok': False, 'message': 'Title unavailable'}
        with self.state.lock:
            if not self.state.owns(identity):
                return {'ok': False, 'message': 'Title unavailable'}
        upcoming, schedule_error = self.upcoming(identity) if include_next else ([], None)
        tracks = self.tracks(identity)
        upcoming_tracks = {item['id']: self.tracks(item['id']) for item in upcoming if self.state.owns(item['id'])}
        with self.state.lock:
            state = self.state
            if not state.owns(identity):
                return {'ok': False, 'message': 'Title unavailable'}
            prepare = self.prepare_ids(upcoming)
            rows = []
            for item in upcoming:
                target = item['id']
                if state.owns(target):
                    row = self.summary(target, track_info=upcoming_tracks.get(target))
                else:
                    row = dict(id=target, name=item['name'], status='Outside automatic queue',
                               season=item['season'], episode=item['episode'],
                               episodeTitle=item.get('episodeTitle'))
                if target in state.db['watched']:
                    row['status'] = 'Watched'
                rows.append(row)
            result = dict(ok=True, sampledAt=state.now(), title=self.summary(identity, track_info=tracks),
                          mini=state.health(self.service.work, trakt_ok=self.service.trakt_ok.is_set()))
            if include_next:
                result.update(upcoming=rows, prepare=prepare, scheduleError=schedule_error)
            return result

    def command(self, data):
        if not isinstance(data, dict):
            return {'ok': False, 'message': 'Invalid request'}
        identity, action = data.get('id'), data.get('action')
        if not isinstance(identity, str) or not policy.ID.fullmatch(identity):
            return {'ok': False, 'message': 'Title unavailable'}
        with self.state.lock:
            if not self.state.owns(identity):
                return {'ok': False, 'message': 'Title unavailable'}
        upcoming, _ = self.upcoming(identity) if action == 'prepare' else ([], None)
        audio, subtitles = self.tracks(identity) if action in ('audio', 'audio-recheck', 'subtitles', 'recheck') else ([], [])
        state = self.state
        with state.wake:
            if not state.owns(identity):
                return {'ok': False, 'message': 'Title unavailable'}
            if action == 'prepare':
                eligible = self.prepare_ids(upcoming)
                if data.get('episodes') != eligible or not eligible:
                    return {'ok': False, 'message': 'The queue changed. Review the episodes again.'}
                if not state.prioritize_many(eligible):
                    return {'ok': False, 'message': 'The queue changed. Review the episodes again.'}
                return {'ok': True, 'message': 'Episodes queued'}
            if action == 'retry':
                if self.can_retry(identity, state.detail(identity)) and state.prioritize(identity):
                    return {'ok': True, 'message': 'Looking for another source'}
                return {'ok': False, 'message': 'No alternate attempt is eligible right now'}
            if action == 'stop-4k':
                key = self.key(identity, '4k')
                previous = self.requests.get(key)
                if not previous or previous['status'] not in (*ACTIVE, 'cancelled'):
                    return {'ok': False, 'message': 'No extra 4K search is active'}
                self.update(key, 'cancelled', 'Extra 4K search stopped')
                return {'ok': True, 'message': 'Extra 4K search stopped'}
            if action not in ('audio', 'audio-recheck', 'subtitles', 'recheck', '4k') or not state.ready(identity):
                return {'ok': False, 'message': 'This action needs a playable copy'}
            code = data.get('language')
            if action == '4k':
                code = None
                if not self.can_uhd(identity, state.quality(identity)):
                    return {'ok': False, 'message': 'A 4K search is unavailable for this picture'}
            else:
                if code == 'original':
                    code = media.normalize_language(state.db['items'][identity].get('original_language'))
                    if not code:
                        return {'ok': False, 'message': 'Original language is unknown'}
                elif code not in ('ita', 'eng'):
                    return {'ok': False, 'message': 'Choose Italian, English or Original language'}
                if action == 'audio-recheck' and code not in audio:
                    return {'ok': False, 'message': 'There is no audio track to recheck'}
                if action == 'recheck' and code not in subtitles:
                    return {'ok': False, 'message': 'There is no subtitle track to recheck'}
                if (action == 'audio' and code in audio) or (action == 'subtitles' and code in subtitles):
                    return {'ok': True, 'message': 'Track available', 'language': code}
            key = self.key(identity, action, code)
            previous = self.requests.get(key)
            if previous and previous['status'] in ACTIVE:
                return {'ok': True, 'message': 'Request already active', 'language': code}
            if previous and previous.get('retryAt') and previous['retryAt'] > state.now():
                return {'ok': False, 'message': 'Try again after the subtitle or source check cooldown'}
            if previous and previous['status'] == 'cancelled' and identity in self.service.active_viewer_actions:
                return {'ok': False, 'message': 'The earlier search is stopping. Refresh before trying again.'}
            records = {k: v for k, v in self.requests.items()
                       if v['status'] in ACTIVE or v['updated'] >= state.now() - TERMINAL_AGE}
            records.pop(key, None)
            while len(records) >= MAX_REQUESTS:
                old = min((k for k in records if records[k]['status'] not in ACTIVE),
                          key=lambda k: records[k]['updated'], default=None)
                if old is None:
                    return {'ok': False, 'message': 'The Mini has too many active requests'}
                del records[old]
            records[key] = dict(id=identity, action=action, language=code, status='queued',
                                updated=state.now())
            self.save(records)
            return {'ok': True, 'message': 'Request queued on the Mini', 'language': code}

    def take(self):
        """Reserve one title across both viewer states under the shared wake lock."""
        state = self.state
        if not self.service.trakt_ok.is_set() or state.has_foreground_queue():
            return None
        for key, entry in self.requests.items():
            if entry['status'] not in ACTIVE or (entry.get('retryAt') or 0) > state.now():
                continue
            identity = entry['id']
            if identity in state.downloads or identity in self.service.active_viewer_actions:
                continue
            if not state.owns(identity) or not state.ready(identity):
                self.update(key, 'unavailable', 'Playable copy is unavailable')
                continue
            if entry['action'] in ('audio', 'audio-recheck') and identity in state.live():
                continue
            if state.peer and state.peer.has_foreground_queue():
                return None
            self.update(key, 'searching', 'Looking for a matching source')
            self.service.active_viewer_actions.add(identity)
            state.downloads[identity] = 0
            self.state.blends.add(identity)
            return key, entry, state.file_signature(identity)

    def perform(self, task, ports):
        key, entry, signature = task
        state = self.state
        identity, kind, code = (entry[k] for k in ('id', 'action', 'language'))
        peers = [self]
        secondary = self.service.action_peer
        if secondary:
            peers.append(secondary)

        def interested():
            return any(peer.requests.get(key, {}).get('status') in ACTIVE for peer in peers)

        def interrupted():
            return (self.service.stop.is_set() or not interested() or
                    not state.owns(identity) or state.file_signature(identity) != signature
                    or state.has_foreground_queue(exclude=identity)
                    or (state.peer and state.peer.has_foreground_queue(exclude=identity)))

        def stage(status, message):
            for peer in peers:
                peer.update(key, status, message)

        try:
            with self.service.download_rates.reporting(identity):
                if kind == '4k':
                    ok = self.picture(identity, signature, ports, interrupted, stage)
                elif kind in ('audio', 'audio-recheck'):
                    ok = self.audio(identity, signature, code, ports, interrupted, stage,
                                    replace=kind == 'audio-recheck')
                else:
                    ok = self.subtitle(identity, signature, code, kind, ports, interrupted, stage)
            if ok:
                stage('verified', 'Timing verified' if kind in ('audio-recheck', 'recheck') else 'Verified and available')
            elif interrupted():
                raise media.Interrupted()
            else:
                stage('unavailable', 'No matching track or picture could be verified')
        except media.Interrupted:
            for peer in peers:
                peer.update(key, 'queued', 'Waiting to resume', retry=state.now()+30)
        except media.WaitingForSpace:
            for peer in peers:
                peer.update(key, 'queued', 'Waiting for cache space', retry=state.now()+900)
        except (media.CatalogUnavailable, media.EngineBusy, media.IncompleteTransfer, subprocess.TimeoutExpired):
            for peer in peers:
                peer.update(key, 'queued', 'Source or worker temporarily unavailable', retry=state.now()+120)
        except media.Unavailable:
            for peer in peers:
                peer.update(key, 'unavailable', 'No eligible matching source', retry=state.now()+300)
        except (OSError, ValueError, KeyError, subprocess.SubprocessError) as error:
            print('Cache viewer request deferred', identity, kind, type(error).__name__, flush=True)
            with suppress(OSError):
                stage('unavailable', 'The Mini could not verify this request')
        finally:
            with state.wake:
                self.service.active_viewer_actions.discard(identity)
                state.downloads.pop(identity, None)
                state.blends.discard(identity)
                state.wake.notify_all()

    def picture(self, identity, signature, ports, interrupted, stage):
        service, state = self.service, self.state
        if state.native_picture(identity):
            return True
        if not self.can_uhd(identity, state.quality(identity)):
            return False
        source = state.file(identity)
        original = media.probe(source)
        item = dict(state.db['items'][identity])
        item.pop('preferred_language', None)

        def prepare(raw, trial):
            stage('checking', 'Checking 4K picture against the playable copy')
            return cache_uhd.prepare_native_uhd(source, original, raw, trial, interrupted,
                                                service.target_mbps)

        def commit(staged, verified, _duration):
            with state.lock:
                return not interrupted() and service.publish_native_picture(identity, signature, staged, verified)

        inbox = service.directory/'native-uhd'
        raw = inbox/f'{identity}.mp4'
        if not inbox.is_symlink() and state.signature(raw):
            with tempfile.TemporaryDirectory(prefix='viewer-4k-', dir=service.work) as directory:
                if not state.download_budget(identity, raw.stat().st_size, service.work):
                    raise media.WaitingForSpace()
                result = prepare(raw, Path(directory))
                if result and commit(*result):
                    return True
        media.acquire(item, service.addon, service.work, commit, interrupted,
                      lambda size: state.download_budget(identity, size, service.work),
                      ports, service.download_rates, minimum_height=2160,
                      prepare_source=prepare, failures=service.failed_sources,
                      target_mbps=service.target_mbps,
                      stage=lambda _status: stage('searching', 'Downloading a candidate'))
        return bool(state.native_picture(identity))

    def audio(self, identity, signature, code, ports, interrupted, stage, *, replace=False):
        service, state = self.service, self.state
        source = state.file(identity)
        if not replace and code in self.tracks(identity)[0]:
            return True

        def commit(staged, _code, _caption, duration):
            stage('checking', 'Checking audio and preserving the playable picture')
            if not staged or interrupted():
                return False
            with state.lock:
                raw = state.picture_file(identity)
                alternate = state.signature(raw) if (
                    state.picture(identity) or state.peer and state.peer.picture(identity)) else None
            updated_picture = None
            with tempfile.TemporaryDirectory(prefix='viewer-audio-', dir=service.work) as directory:
                if alternate:
                    if not state.download_budget(identity, alternate[1] + staged.stat().st_size, service.work):
                        raise media.WaitingForSpace()
                    output = cache_uhd.follow_audio_remux(
                        staged, raw, Path(directory), interrupted, service.target_mbps)
                    if not output:
                        return False
                    updated_picture = output, alternate
                with state.lock:
                    if identity in state.live():
                        raise media.Interrupted()
                    if interrupted():
                        return False
                    return state.commit_viewer_audio(identity, signature, staged, duration, updated_picture)

        return media.upgrade(
            dict(state.db['items'][identity], preferred_language=code), service.addon, service.work,
            source, (), commit, interrupted,
            lambda size: state.download_budget(identity, size, service.work), ports,
            service.download_rates, service.failed_sources, audio_only=True, replace_audio=replace)

    def subtitle(self, identity, signature, code, kind, ports, interrupted, stage):
        service, state = self.service, self.state
        video = state.file(identity)
        picture, audio, embedded, duration = media.probe(video)
        if not picture or not audio or not math.isfinite(duration) or duration <= 0:
            return False
        if not state.download_budget(identity, int(duration * 32_000) + 10_000_000, service.work):
            raise media.WaitingForSpace()
        target = captions.sidecar(video, code)
        existing = not target.is_symlink() and captions.valid(target, duration)
        if existing and kind == 'subtitles':
            return True
        stage('checking', 'Checking subtitle timing against this copy')

        def execute(args, timeout=30):
            return media.run(args, interrupted, timeout)

        verifier = captions.sync_verifier(media.FFMPEG, video, audio, duration, execute)
        if not getattr(verifier, 'languages', ()):
            return False
        with tempfile.TemporaryDirectory(prefix='viewer-caption-', dir=service.work) as directory:
            work = Path(directory)
            item = state.db['items'][identity]
            verified = None
            if code in verifier.languages:
                if existing and verifier(target, code):
                    return True
                verified = self.verified_caption(
                    video, (picture, audio, embedded, duration), work, item, code, execute, verifier)
            if verified is None:
                budget = lambda size: state.download_budget(identity, size, service.work)
                base = picture, audio, embedded, duration
                verified = self.donor_caption(video, base, work, item, code, ports, interrupted, execute, budget)
            if verified is None:
                return False
            with state.lock, captions.media_lock(state.media):
                if interrupted() or not state.ready(identity) or state.file_signature(identity) != signature:
                    return False
                os.replace(verified, target)
                return True

    def verified_caption(self, video, probe, work, item, code, execute, verify):
        picture, audio, embedded, duration = probe
        found = captions.extract(media.FFMPEG, video, work, embedded, duration, execute, verify, codes=(code,))
        if code not in found:
            found = captions.find_missing(media.FFMPEG, video, work, item,
                                          picture, duration, (), execute, verify, codes=(code,))
        return found.get(code) or captions.transcribe_episode(
            media.FFMPEG, video, audio, work, code, duration, execute, verify)

    def donor_caption(self, video, base, work, item, code, ports, interrupted, execute, budget):
        """Verify against matching dialogue on a donor and transfer only the timed text."""
        service = self.service
        picture, _, _, duration = base
        choices = media.candidates(dict(item, preferred_language=code), service.addon,
                                   service.failed_sources, donor=True)
        for choice in list(choices)[:3]:
            if interrupted():
                break
            if not budget(2 * media.source_budget(choice[3]) + 100_000_000):
                raise media.WaitingForSpace()
            with tempfile.TemporaryDirectory(prefix='caption-donor-', dir=work) as directory:
                trial = Path(directory)
                raw = media.download_source(choice, trial, interrupted, budget, ports, service.download_rates)
                if raw is None:
                    continue
                donor = media.probe(raw)
                donor_picture, donor_audio, _, end = donor
                if not donor_picture or not any(captions.track_language(track) == code for track in donor_audio):
                    continue
                timing = media.alignment(video, raw, picture, donor_picture, duration, end, trial, interrupted)
                if timing is None:
                    continue
                verify = captions.sync_verifier(media.FFMPEG, raw, donor_audio, end, execute)
                if code not in getattr(verify, 'languages', ()):
                    continue
                verified = self.verified_caption(raw, donor, trial, item, code, execute, verify)
                if verified is not None and captions.retime(verified, duration, *timing):
                    return verified.replace(work / (code + '.vtt'))
        return None
