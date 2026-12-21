"""Send the current Home feed to every additional TV listed in settings.local.json.

The main TV receives its feed from refresh.py. Each entry in "feed_copies" names
another TV, for example {"name": "den", "target": "root@tv.lan",
"known_hosts": "tv_hosts_den", "key": "delivery-den"}. Files are relative to the
data folder.
"""
import fcntl
import hashlib
import json
import re
import subprocess
import sys

from extras import supplement
import paths
from publish import render
from refresh import now, read, save


def copies():
    try:
        entries = json.loads((paths.DATA/'settings.local.json').read_text()).get('feed_copies', [])
    except FileNotFoundError:
        return []
    valid = []
    for entry in entries if isinstance(entries, list) else []:
        if (isinstance(entry, dict) and re.fullmatch(r'[a-z0-9-]{1,32}', str(entry.get('name', '')))
                and all(isinstance(entry.get(k), str) and entry[k] for k in ('target', 'known_hosts', 'key'))):
            valid.append(entry)
    return valid


def payload():
    with (paths.DATA/'job.lock').open('a') as lock:
        fcntl.flock(lock, fcntl.LOCK_SH)
        data = read('daily.json', {})
        if not data.get('picks'):
            return None
        if (paths.DATA/'extras.enabled').is_file():
            data = supplement(data, now(), read, save, refresh=False)
        return render(data)


def deliver(entry, raw):
    receipt = 'delivered-%s.json' % entry['name']
    digest = hashlib.sha256(raw).hexdigest()
    if read(receipt, '') == digest:
        return True
    result = subprocess.run(
        ['/usr/bin/ssh', '-F', '/dev/null', '-4',
         '-o', 'UserKnownHostsFile=' + entry['known_hosts'], '-o', 'StrictHostKeyChecking=yes',
         '-o', 'IdentitiesOnly=yes', '-o', 'BatchMode=yes', '-o', 'ConnectTimeout=5',
         '-i', entry['key'], '--', entry['target'], 'letto-feed'],
        cwd=paths.DATA, input=raw, capture_output=True, timeout=35)
    if result.returncode or result.stdout.strip() != digest.encode():
        print('%s feed delivery pending' % entry['name'].capitalize(), file=sys.stderr, flush=True)
        return False
    save(receipt, digest)
    print('%s feed acknowledged' % entry['name'].capitalize(), flush=True)
    return True


def main():
    entries = copies()
    raw = payload() if entries else None
    if raw is None:
        return 0
    return 0 if all([deliver(entry, raw) for entry in entries]) else 1


if __name__ == '__main__':
    sys.exit(main())
