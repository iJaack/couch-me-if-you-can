"""Exercise the scheduled entry point without provider modules or a live feed."""
from pathlib import Path
import shutil
import subprocess
import sys
import tempfile
import unittest


class MiniJob(unittest.TestCase):
    def test_only_enabled_job_runs_refresh_in_data_directory(self):
        with tempfile.TemporaryDirectory() as folder:
            code = Path(folder)/'Server'
            data = Path(folder)/'Letto'
            code.mkdir()
            data.mkdir()
            for name in ('mini_job.py', 'paths.py'):
                shutil.copyfile(Path(__file__).with_name(name), code/name)
            (data/'settings.local.json').write_text('{"streaming_profile":"A","blocked_streaming_profile":"B"}')
            (code/'refresh.py').write_text(
                'import os, pathlib\n'
                'assert "TVHUB_VIEWER" not in os.environ and "TVHUB_BLOCKED_VIEWER" not in os.environ\n'
                'with pathlib.Path("runs").open("a") as log: log.write("refresh")\n')
            command = [sys.executable, '-B', str(code/'mini_job.py')]
            env = {'TVHUB_DATA': str(data)}
            subprocess.run(command, cwd=folder, env=env, check=True, timeout=10)
            self.assertFalse((data/'runs').exists())
            (data/'enabled').touch()
            subprocess.run(command, cwd=folder, env=env, check=True, timeout=10)
            self.assertEqual((data/'runs').read_text(), 'refresh')
            self.assertFalse((data/'reader-status.json').exists())
