"""Run on macOS with python3 test_launch_path.py /path/to/TVHubServer."""
import json
import os
from pathlib import Path
import shutil
import subprocess
import sys
import tempfile
import time


def check(binary):
    with tempfile.TemporaryDirectory() as folder:
        root = Path(folder).resolve()
        executable = root / 'Test App.app/Contents/MacOS/TVHubServer'
        script = executable.parents[1] / 'Resources/Server/probe.py'
        executable.parent.mkdir(parents=True)
        script.parent.mkdir(parents=True)
        shutil.copy2(binary, executable)
        script.write_text('import os, pathlib\npathlib.Path("result").write_text(os.environ["TVHUB_HELPERS"])\n')
        job = dict(name='probe', cwd=str(root), run=['Server/probe.py'], every=300)
        (root / 'server.json').write_text(json.dumps(dict(python=sys.executable, services=[job])))
        # Mirror BundleProgram, including launchd's working directory and relative argv[0].
        process = subprocess.Popen(['Contents/MacOS/TVHubServer'], executable=executable, cwd='/',
                                   env=dict(os.environ, TVHUB_SERVER_HOME=str(root)))
        try:
            result = root / 'result'
            deadline = time.monotonic() + 10
            while not result.exists() and process.poll() is None and time.monotonic() < deadline:
                time.sleep(0.1)
            if not result.exists() or not Path(result.read_text()).samefile(executable.parent):
                raise RuntimeError('The server did not locate its bundled script and helpers')
        finally:
            process.terminate()
            try:
                process.wait(timeout=15)
            except subprocess.TimeoutExpired:
                process.kill()
                process.wait()
                raise


if __name__ == '__main__':
    check(sys.argv[1])
