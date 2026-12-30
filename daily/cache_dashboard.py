"""Local cache management for the account running the worker."""

from contextlib import contextmanager, suppress
import json
import os
import shutil
import socketserver
import stat
import threading

import cache_policy as policy


class Dashboard:
    def __init__(self, state, worker_ready, *, work=None, clear_cooldowns=None,
                 progress_for=None, extra=None):
        self.state = state
        self.worker_ready = worker_ready
        self.work = work
        self.clear_cooldowns = clear_cooldowns
        self.progress_for = progress_for
        self.extra = extra
        self.stages = {}

    def record(self, identity, message):
        history = self.state.db.setdefault("dashboard_history", {})
        entries = history.pop(identity, [])
        history[identity] = [dict(at=self.state.now(), message=message), *entries[:5]]
        while len(history) > 96:
            del history[next(iter(history))]

    def stage(self, identity, status):
        with self.state.lock:
            self.stages[identity] = status

    def start(self, identity):
        with self.state.lock:
            self.stages[identity] = "Downloading"
            self.record(identity, "Worker started download")

    def finish(self, identity, retry, *, language, message, waiting_for_space=False):
        with self.state.lock:
            self.stages.pop(identity, None)
            self.record(identity, message)
            self.state.finish(identity, retry, language=language,
                              waiting_for_space=waiting_for_space)

    def can_retry(self, identity):
        state = self.state
        if identity in state.downloads or abs(state.db["retry"].get(identity, 0)) <= state.now():
            return False
        signature = state.file_signature(identity)
        return not signature or state.replacement(identity, signature, state.future_language(identity))

    def retry(self, identity):
        state = self.state
        with state.wake:
            if identity not in state.ordered() or not self.can_retry(identity):
                return {"ok": False}
            previous = state.db.get("dashboard_history", {}).copy()
            deadline = state.db["retry"].pop(identity)
            self.record(identity, "Manual retry requested")
            try:
                state.persist()
            except OSError:
                state.db["retry"][identity] = deadline
                state.db["dashboard_history"] = previous
                raise
            state.wake.notify_all()
            return {"ok": True}

    def can_prioritize(self, identity, ordered):
        state = self.state
        return (identity in ordered and not state.ready(identity)
                and not state.is_dropped(identity)
                and identity not in state.db.get("urgent", ()))

    def prioritize(self, identity):
        state = self.state
        with state.wake:
            ordered = state.ordered()
            if not self.can_prioritize(identity, ordered):
                return {"ok": False}
            previous = state.db.get("dashboard_history", {}).copy()
            if not state.prioritize(identity):
                return {"ok": False}
            self.record(identity, "Prioritized by operator")
            try:
                state.persist()
            except OSError:
                state.db["dashboard_history"] = previous
                raise
            if self.clear_cooldowns is not None:
                self.clear_cooldowns(identity)
            state.wake.notify_all()
            return {"ok": True}

    def remove(self, identity):
        state = self.state
        with state.wake:
            if (identity not in state.db["items"]
                    or identity in state.downloads
                    or identity in state.live()):
                return {"ok": False}
            freed = 0
            for path in (state.file(identity), state.picture_file(identity)):
                with suppress(FileNotFoundError):
                    meta = path.lstat()
                    if stat.S_ISREG(meta.st_mode):
                        freed += meta.st_size
            had_file = state.file_signature(identity) is not None
            if had_file:
                state.remove_media(identity)
            if identity in state.db["pins"]:
                state.db["pins"] = [x for x in state.db["pins"] if x != identity]
            state.db["retry"].pop(identity, None)
            state.db.get("off_queue_since", {}).pop(identity, None)
            self.record(identity, "Removed from cache manually")
            state.persist()
            state.wake.notify_all()
            return {"ok": True, "freedBytes": freed}

    def _progress(self, identity):
        if self.progress_for is None:
            return None
        sample = self.progress_for(identity)
        if not isinstance(sample, dict):
            return None
        received = max(0, int(sample.get("bytes") or 0))
        raw_total = sample.get("totalBytes")
        total = int(raw_total) if isinstance(raw_total, (int, float)) and raw_total > 0 else None
        raw_speed = sample.get("bytesPerSecond")
        speed = int(raw_speed) if isinstance(raw_speed, (int, float)) and raw_speed >= 0 else None
        percent = min(99, int(received * 100 // total)) if total else None
        eta = (int((total - received) // speed)
               if total and speed and speed > 0 and total > received else None)
        return dict(received=received, total=total, percent=percent, speed=speed, eta=eta)

    def snapshot(self):
        state = self.state
        with state.lock:
            ordered = state.ordered()
            urgent = set(state.db.get("urgent", ()))
            pins = set(state.db["pins"])
            local_files = {}
            tv_files = {}
            for file in state.media.glob("*.mp4"):
                with suppress(FileNotFoundError):
                    metadata = file.lstat()
                    if stat.S_ISREG(metadata.st_mode) and policy.ID.fullmatch(file.stem):
                        local_files[file.stem] = metadata
                    elif (stat.S_ISREG(metadata.st_mode) and file.stem.endswith('.tv')
                          and policy.ID.fullmatch(file.stem[:-3])):
                        tv_files[file.stem[:-3]] = metadata
            pinned_bytes = sum(meta.st_size for key, meta in local_files.items() if key in pins)
            cache_bytes = sum(meta.st_size for key, meta in local_files.items() if key not in pins)
            tv_bytes = sum(meta.st_size for meta in tv_files.values())
            total_bytes = pinned_bytes + cache_bytes + tv_bytes
            try:
                free_bytes = shutil.disk_usage(state.media.parent).free
            except OSError:
                free_bytes = None
            recent = sorted(local_files, key=lambda key: local_files[key].st_mtime, reverse=True)
            identities = dict.fromkeys([*state.downloads, *ordered, *recent])
            rows = []
            for identity in identities:
                item = state.db["items"].get(identity)
                if item is None:
                    continue
                language = state.future_language_choice(identity)
                deadline = abs(state.db["retry"].get(identity, 0))
                scheduled = identity in ordered and self.can_retry(identity)
                prioritized = identity in urgent
                can_prioritize = self.can_prioritize(identity, ordered)
                worker_stage = self.stages.get(identity, "Downloading")
                active_progress = None
                if identity in state.downloads and state.ready(identity) and (
                        identity in state.blends or identity in state.picture_reservations):
                    status = "Ready"
                elif identity in state.downloads:
                    status = worker_stage
                    if status == "Downloading":
                        active_progress = self._progress(identity)
                elif scheduled:
                    status = "Retry scheduled"
                elif state.ready(identity):
                    status = "Ready"
                elif identity in ordered:
                    status = "Queued"
                else:
                    continue
                primary_size = local_files[identity].st_size if identity in local_files else 0
                item_tv_size = tv_files[identity].st_size if identity in tv_files else 0
                rows.append(dict(id=identity, name=item["name"], season=item.get("season"),
                                 episode=item.get("episode"), status=status, canRetry=scheduled,
                                 retryAt=deadline if scheduled else None, language=language,
                                 prioritized=prioritized, canPrioritize=can_prioritize,
                                 pinned=identity in pins,
                                 bytes=primary_size + item_tv_size,
                                 tvBytes=item_tv_size,
                                 progress=active_progress,
                                 detail=state.detail(identity),
                                 caption_stage=state.caption_stages.get(identity),
                                 attempts=state.db.get("dashboard_history", {}).get(identity, [])))
                if len(rows) == 128:
                    break
            result = dict(bytes=total_bytes, pinnedBytes=pinned_bytes, cacheBytes=cache_bytes,
                          tvBytes=tv_bytes, freeBytes=free_bytes, limit=policy.CAP,
                          workerReady=self.worker_ready(), items=rows)
            if self.work is not None:
                result["health"] = state.health(self.work, trakt_ok=self.worker_ready())
            if self.extra is not None:
                result.update(self.extra())
            return result


class Control(socketserver.UnixStreamServer):
    """Serve a bounded local request on a socket in an owner-only directory."""

    def __init__(self, path, dashboard):
        self.dashboard = dashboard
        super().__init__(str(path), Handler)


class Handler(socketserver.StreamRequestHandler):
    def handle(self):
        self.request.settimeout(2)
        try:
            raw = self.rfile.readline(385)
            if len(raw) > 384 or not raw.endswith(b"\n"):
                return
            request = json.loads(raw)
            if request == {"action": "status"}:
                result = self.server.dashboard.snapshot()
            elif (isinstance(request, dict) and request.get("action") == "retry"
                  and isinstance(request.get("id"), str) and policy.ID.fullmatch(request["id"])):
                result = self.server.dashboard.retry(request["id"])
            elif (isinstance(request, dict) and request.get("action") == "prioritize"
                  and isinstance(request.get("id"), str) and policy.ID.fullmatch(request["id"])):
                result = self.server.dashboard.prioritize(request["id"])
            elif (isinstance(request, dict) and request.get("action") == "remove"
                  and isinstance(request.get("id"), str) and policy.ID.fullmatch(request["id"])):
                result = self.server.dashboard.remove(request["id"])
            else:
                result = {"ok": False}
            self.wfile.write(json.dumps(result, separators=(",", ":")).encode() + b"\n")
        except (OSError, ValueError):
            return


@contextmanager
def serve(directory, dashboard):
    private = directory / "operator"
    private.mkdir(mode=0o700, exist_ok=True)
    metadata = private.lstat()
    if (not stat.S_ISDIR(metadata.st_mode) or metadata.st_uid != os.getuid()
            or metadata.st_mode & 0o077):
        raise ValueError("Cache operator directory must be private")
    path = private / "control.sock"
    try:
        existing = path.lstat()
    except FileNotFoundError:
        pass
    else:
        if not stat.S_ISSOCK(existing.st_mode) or existing.st_uid != os.getuid():
            raise ValueError("Unsafe cache operator socket")
        path.unlink()
    with Control(path, dashboard) as server:
        path.chmod(0o600)
        thread = threading.Thread(target=server.serve_forever, daemon=True)
        thread.start()
        try:
            yield
        finally:
            server.shutdown()
            thread.join()
            path.unlink(missing_ok=True)
