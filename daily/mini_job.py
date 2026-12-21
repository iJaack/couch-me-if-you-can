"""Scheduled Mini refresh. The Mac app runs it at 06:55, 07:00 and every 30 minutes."""
import subprocess
import sys

import paths


def main():
    if not (paths.DATA/'enabled').exists():
        return
    subprocess.run([sys.executable, '-B', str(paths.CODE/'refresh.py')], cwd=paths.DATA, check=True)


if __name__ == '__main__':
    main()
