"""Scheduled Mini refresh. The Mac app runs it at 06:55, 07:00 and every 30 minutes."""
import datetime
import subprocess
import sys
from zoneinfo import ZoneInfo

import paths
from refresh import save, read
import temporary


def main():
    if not (paths.DATA/'enabled').exists():
        return
    now = datetime.datetime.now(ZoneInfo('Europe/Rome'))
    if (now.hour, now.minute) >= (6, 55) and now.hour < 12:
        last = read('reader-status.json', {})
        if last.get('day') != now.date().isoformat() or last.get('state') not in ('saved', 'recent'):
            try:
                state = temporary.preflight()
            except Exception as exc:
                state = type(exc).__name__
            save('reader-status.json', dict(day=now.date().isoformat(), state=state))
    subprocess.run([sys.executable, '-B', str(paths.CODE/'refresh.py')], cwd=paths.DATA, check=True)


if __name__ == '__main__':
    main()
