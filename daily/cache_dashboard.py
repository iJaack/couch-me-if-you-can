"""Local cache management for the account running the worker."""

from contextlib import contextmanager, suppress
import json
import os
import socketserver
import stat
import threading

import cache_policy as policy


class Dashboard:
    def __init__(self, state, worker_ready, *, work=None, clear_cooldowns=None):
        self.state = state
        self.worker_ready = worker_ready
        self.work = work
        self.clear_cooldowns = clear_cooldowns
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

    def snapshot(self):
        state = self.state
        with state.lock:
            ordered = state.ordered()
            urgent = set(state.db.get("urgent", ()))
            local_files = {}
            picture_bytes = 0
            for file in state.media.glob("*.mp4"):
                with suppress(FileNotFoundError):
                    metadata = file.lstat()
                    if stat.S_ISREG(metadata.st_mode) and policy.ID.fullmatch(file.stem):
                        local_files[file.stem] = metadata
                    elif (stat.S_ISREG(metadata.st_mode) and file.stem.endswith('.tv')
                          and policy.ID.fullmatch(file.stem[:-3])):
                        picture_bytes += metadata.st_size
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
                if identity in state.downloads and state.ready(identity) and (
                        identity in state.blends or identity in state.picture_reservations):
                    status = "Ready"
                elif identity in state.downloads:
                    status = worker_stage
                elif scheduled:
                    status = "Retry scheduled"
                elif state.ready(identity):
                    status = "Ready"
                elif identity in ordered:
                    status = "Queued"
                else:
                    continue
                rows.append(dict(id=identity, name=item["name"], season=item.get("season"),
                                 episode=item.get("episode"), status=status, canRetry=scheduled,
                                 retryAt=deadline if scheduled else None, language=language,
                                 prioritized=prioritized, canPrioritize=can_prioritize,
                                 detail=state.detail(identity),
                                 caption_stage=state.caption_stages.get(identity),
                                 attempts=state.db.get("dashboard_history", {}).get(identity, [])))
                if len(rows) == 128:
                    break
            result = dict(bytes=picture_bytes + sum(meta.st_size for meta in local_files.values()),
                          limit=policy.CAP, workerReady=self.worker_ready(), items=rows)
            if self.work is not None:
                result["health"] = state.health(self.work, trakt_ok=self.worker_ready())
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
