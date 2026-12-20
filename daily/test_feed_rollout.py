"""Exercise the household rollout wrapper with a fake SSH transport."""
import json
import os
from pathlib import Path
import subprocess
import tempfile
import unittest

ROOT = Path(__file__).resolve().parents[1]
WRAPPER = ROOT / 'webos/rollout-household.sh'
RECEIVER = ROOT / 'daily/receive.js'


class FeedRolloutTests(unittest.TestCase):
    def setUp(self):
        temporary = tempfile.TemporaryDirectory()
        self.addCleanup(temporary.cleanup)
        self.root = Path(temporary.name)
        self.receiver = self.root / 'letto-feed.js'
        self.original = RECEIVER.read_text()
        self.receiver.write_text(self.original)
        self.receiver.chmod(0o600)
        self.candidate = self.root / 'candidate.json'
        self.candidate.write_text(json.dumps({'id': 'com.gathin.tvhome', 'version': '2.0.7'}))
        self.installed = self.root / 'appinfo.json'
        self.installer = self.root / 'install.sh'
        self.installer.write_text('#!/bin/sh\ncp "$1" "$2"\n')
        ssh = self.root / 'ssh'
        ssh.write_text('''#!/usr/bin/env python3
import os
import shlex
import subprocess
import sys

root = os.environ['FIXTURE_ROOT']
source = (sys.stdin.read()
    .replace('/var/lib/webosbrew', root)
    .replace('/media/developer/apps/usr/palm/applications/com.gathin.tvhome', root)
    .replace('stat.uid !== 0', f'stat.uid !== {os.getuid()}'))
assert sys.argv[1:-1] == [
    '-o', 'BatchMode=yes', '-o', 'StrictHostKeyChecking=yes', '--', 'fixture-tv'
]
sys.exit(subprocess.run(shlex.split(sys.argv[-1]), input=source, text=True).returncode)
''')
        ssh.chmod(0o700)

    def rollout(self, *installer):
        return subprocess.run(
            [str(WRAPPER), 'fixture-tv', str(self.candidate), *installer],
            env={**os.environ, 'PATH': f'{self.root}:{os.environ["PATH"]}',
                 'FIXTURE_ROOT': str(self.root)},
            text=True, capture_output=True, timeout=15,
        )

    def install(self):
        return self.rollout('sh', str(self.installer), str(self.candidate), str(self.installed))

    def test_registers_only_the_verified_version_and_can_retry(self):
        result = self.install()
        self.assertEqual(result.returncode, 0, result.stderr)
        updated = self.receiver.read_text()
        self.assertEqual(updated.count(",'2.0.7'].includes(version)"), 2)
        self.assertEqual(updated.replace(",'2.0.7'].includes(version)", "].includes(version)"),
                         self.original)
        backups = list(self.root.glob('before-feed-rollout-*/letto-feed.js'))
        self.assertEqual(len(backups), 1)
        self.assertEqual(backups[0].read_text(), self.original)

        retry = self.install()
        self.assertEqual(retry.returncode, 0, retry.stderr)
        self.assertEqual(list(self.root.glob('before-feed-rollout-*/letto-feed.js')), backups)

    def test_does_not_change_receiver_after_failed_install(self):
        result = self.rollout('sh', '-c', 'exit 9')
        self.assertEqual(result.returncode, 9)
        self.assertEqual(self.receiver.read_text(), self.original)

    def test_rejects_mismatched_installed_manifest(self):
        self.installer.write_text('#!/bin/sh\ncat "$1" > "$2"\necho >> "$2"\n')
        result = self.install()
        self.assertNotEqual(result.returncode, 0)
        self.assertIn('manifest differs', result.stderr)
        self.assertEqual(self.receiver.read_text(), self.original)

    def test_unknown_receiver_blocks_before_installer_runs(self):
        self.receiver.write_text("'use strict';\n")
        result = self.install()
        self.assertNotEqual(result.returncode, 0)
        self.assertIn('Unexpected receiver version checks', result.stderr)
        self.assertFalse(self.installed.exists())
