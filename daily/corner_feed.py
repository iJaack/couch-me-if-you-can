"""Sample the Canale 5 simulcast while a Letto corner is open."""

import subprocess
import tempfile
import threading
import time
from pathlib import Path


SOURCE = 'https://live02-seg.msf.cdn.mediaset.net/live/ch-c5/c5-clr.isml/index.m3u8'
COMMAND = ('/opt/homebrew/bin/ffmpeg', '-nostdin', '-loglevel', 'error',
           '-rw_timeout', '7000000', '-re', '-i', SOURCE, '-map', '0:v:0', '-an',
           '-vf', 'fps=4,scale=460:-2', '-q:v', '5',
           '-f', 'image2', '-update', '1', '-atomic_writing', '1')
IDLE = 12
FRESH = 5
STARTUP = 16


class CornerFeed:
    def __init__(self, work, stop, command=COMMAND):
        self.work = work
        self.stop = stop
        self.command = command
        self.lock = threading.Lock()
        self.worker = None
        self.requested = self.retry = self.updated = 0
        self.latest = None

    def frame(self):
        with self.lock:
            if self.stop.is_set():
                return None
            now = self.requested = time.monotonic()
            if self.worker is None and now >= self.retry:
                self.worker = threading.Thread(target=self.sample, name='canale5', daemon=True)
                self.worker.start()
            if now - self.updated <= FRESH:
                return self.latest
            return None

    def join(self):
        with self.lock:
            worker = self.worker
        if worker:
            worker.join()

    def sample(self):
        try:
            with tempfile.TemporaryDirectory(prefix='corner-', dir=self.work) as folder:
                path = Path(folder) / 'frame.jpg'
                process = subprocess.Popen([*self.command, str(path)], stdout=subprocess.DEVNULL,
                                           stderr=subprocess.DEVNULL)
                try:
                    self.read_frames(process, path)
                finally:
                    if process.poll() is None:
                        process.terminate()
                        try:
                            process.wait(2)
                        except subprocess.TimeoutExpired:
                            process.kill()
                            process.wait()
        except OSError:
            pass
        finally:
            with self.lock:
                self.worker = self.latest = None
                self.retry = time.monotonic() + 2

    def read_frames(self, process, path):
        last_frame = time.monotonic()
        signature = None
        while not self.stop.wait(.2) and process.poll() is None:
            now = time.monotonic()
            with self.lock:
                if now - self.requested > IDLE:
                    return
            try:
                stat = path.stat()
                fingerprint = (stat.st_ino, stat.st_mtime_ns)
                if fingerprint != signature and 0 < stat.st_size <= 256 * 1024:
                    frame = path.read_bytes()
                    signature = fingerprint
                    if frame.startswith(b'\xff\xd8') and frame.endswith(b'\xff\xd9'):
                        last_frame = now
                        with self.lock:
                            self.latest, self.updated = frame, now
            except FileNotFoundError:
                pass
            if now - last_frame > (STARTUP if signature is None else 2 * FRESH):
                return
