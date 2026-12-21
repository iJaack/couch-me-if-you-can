"""Scheduled Mini refresh. The Mac app runs it at 06:55, 07:00 and every 30 minutes."""
import subprocess
import sys

import paths


def main():
    if not (paths.DATA/'enabled').exists():
        return
    if (paths.DATA/'live.enabled').is_file():
        try:
            subprocess.run([sys.executable, '-B', str(paths.CODE/'live_feed.py')],
                           cwd=paths.DATA, check=True, timeout=100)
        except subprocess.SubprocessError:
            print('Live TV refresh unavailable', file=sys.stderr)
    subprocess.run([sys.executable, '-B', str(paths.CODE/'refresh.py')], cwd=paths.DATA, check=True)


if __name__ == '__main__':
    main()
