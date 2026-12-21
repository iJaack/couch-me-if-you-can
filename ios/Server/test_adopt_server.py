import importlib.util
import io
import json
from pathlib import Path
import plistlib
import shutil
import subprocess
import sys
import tempfile
from unittest.mock import patch
import unittest

spec = importlib.util.spec_from_file_location('adopt', Path(__file__).with_name('adopt-server.py'))
adopt = importlib.util.module_from_spec(spec)
spec.loader.exec_module(adopt)


class LegacyFixture(unittest.TestCase):
    def setUp(self):
        self.folder = tempfile.TemporaryDirectory()
        root = Path(self.folder.name)
        self.saved = adopt.HOME, adopt.AGENTS, adopt.SERVER, adopt.DATA, adopt.WATCHERS
        adopt.HOME = root
        adopt.AGENTS = root/'Library/LaunchAgents'
        adopt.SERVER = root/'Library/Application Support/Couch Me If You Can'
        adopt.DATA = root/'Library/Application Support/Letto'
        adopt.AGENTS.mkdir(parents=True)
        data = str(root/'Library/Application Support/Letto')
        watchers = root/'Library/Application Support/TV Launcher Watchers'
        adopt.WATCHERS = watchers
        self.agent('local.letto.cache', ProgramArguments=['/py', '-B', data + '/cache_server.py'],
                   WorkingDirectory=data, KeepAlive=True,
                   EnvironmentVariables={'LETTO_CAPTION_MODEL': 'model', 'PATH': '/usr/bin:/bin'})
        self.agent('local.letto.daily', ProgramArguments=['/usr/bin/python3', '-B', data + '/mini_job.py'],
                   WorkingDirectory=data, StartInterval=1800,
                   StartCalendarInterval=[{'Hour': 6, 'Minute': 55}, {'Hour': 7, 'Minute': 0}],
                   EnvironmentVariables={'PATH': '/opt/homebrew/bin:/usr/bin'})
        self.agent('local.den.feed', ProgramArguments=['/py', 'unrelated.py'])
        self.agent('local.divano.feed', ProgramArguments=['/usr/bin/python3', '-B', data + '/deliver_divano.py'],
                   WorkingDirectory=data, StartInterval=300, WatchPaths=[data + '/daily.json'])
        for room, host in (('front', '192.0.2.10'), ('back', '192.0.2.11')):
            self.agent(f'local.{room}.launcher-watch', ProgramArguments=[
                '/app', '/runtime/python3.12', '-u', str(watchers/'watch-launcher.py'),
                '--host', host, '--key-file', str(watchers/'keys'/f'{room}.key')])
        self.agent('me.jaack.tvhub.mobile', ProgramArguments=[
            '/python3.14', '-B', '/Apps/Couch.app/Contents/Resources/mobile.py', 'serve',
            '--root', str(root/'Library/Application Support/TV Hub Mobile')], Umask=63, KeepAlive=True)

    def tearDown(self):
        adopt.HOME, adopt.AGENTS, adopt.SERVER, adopt.DATA, adopt.WATCHERS = self.saved
        self.folder.cleanup()

    def agent(self, label, **values):
        (adopt.AGENTS/f'{label}.plist').write_bytes(plistlib.dumps(dict(Label=label, **values)))


class Translation(LegacyFixture):
    def test_every_standalone_agent_becomes_a_service(self):
        agents = adopt.legacy_agents()
        self.assertNotIn('local.den.feed', agents)
        loaded = {'local.letto.cache', 'local.letto.daily', 'local.divano.feed',
                  'local.front.launcher-watch', 'me.jaack.tvhub.mobile'}
        server = adopt.config(agents, loaded)
        rows = {row['name']: row for row in server['services']}
        self.assertEqual(server['python'], '~/Library/Application Support/Couch Me If You Can/Python/bin/python3')
        self.assertEqual(server['environment'], {'TVHUB_DATA': str(adopt.DATA)})
        self.assertEqual(rows['cache']['env']['LETTO_CAPTION_MODEL'], 'model')
        self.assertEqual(rows['cache']['run'], ['Server/cache_server.py'])
        self.assertEqual(rows['daily']['times'], ['06:55', '07:00'])
        self.assertEqual(rows['daily']['every'], 1800)
        self.assertIs(rows['daily']['runAtLoad'], False)
        self.assertEqual(rows['daily']['env'], {'PATH': '/opt/homebrew/bin:/usr/bin'})
        self.assertEqual(rows['feed']['watch'], '~/Library/Application Support/Letto/daily.json')
        self.assertTrue(rows['feed']['enabled'])
        self.assertEqual(rows['companion']['run'][-1], '~/Library/Application Support/TV Hub Mobile')
        self.assertEqual(rows['companion']['umask'], 63)
        self.assertTrue(rows['launcher-watch-front']['enabled'])
        # A watcher that was installed but not loaded stays off.
        self.assertFalse(rows['launcher-watch-back']['enabled'])
        self.assertEqual(rows['launcher-watch-back']['run'][-1],
                         '~/Library/Application Support/Couch Me If You Can/keys/back.key')
        json.dumps(server)

    def test_startup_is_independent_of_interval(self):
        agents = adopt.legacy_agents()
        for label in (adopt.DAILY, adopt.FEED):
            agent = adopt.load(agents[label])
            del agent['StartInterval']
            agent['RunAtLoad'] = True
            agents[label].write_bytes(plistlib.dumps(agent))
        rows = {row['name']: row for row in adopt.services(agents, set(agents))}
        for name in ('daily', 'feed'):
            self.assertNotIn('every', rows[name])
            self.assertIs(rows[name]['runAtLoad'], True)

    def test_an_agent_running_other_code_stops_the_migration(self):
        self.agent('local.letto.cache', ProgramArguments=['/py', 'something_else.py'], WorkingDirectory='/d')
        with self.assertRaises(ValueError):
            adopt.services(adopt.legacy_agents(), set())

    def test_missing_core_agent_stops_the_migration(self):
        (adopt.AGENTS/'local.letto.daily.plist').unlink()
        with self.assertRaises(ValueError):
            adopt.legacy_agents()


    def test_unknown_feed_job_and_calendar_are_rejected(self):
        with self.assertRaises(ValueError):
            adopt.times([{'Weekday': 1, 'Hour': 6, 'Minute': 55}])
        self.agent(adopt.FEED, ProgramArguments=['/py', 'other.py'], WorkingDirectory='/d')
        with self.assertRaises(ValueError):
            adopt.services(adopt.legacy_agents(), set())


class Migration(LegacyFixture):
    """Use actual fixture files. Only macOS operations and dependency setup are simulated."""

    def setUp(self):
        super().setUp()
        root = adopt.HOME
        self.app = root/'Build/New.app'
        self.app.mkdir(parents=True)
        (self.app/'build').write_text('new')
        installed = root/'Applications/Couch Me If You Can.app'
        installed.mkdir(parents=True)
        (installed/'build').write_text('old')
        watchers = adopt.WATCHERS
        (watchers/'keys').mkdir(parents=True)
        (watchers/'keys/front.key').write_text('test-key')
        (adopt.DATA/'media-cache').mkdir(parents=True)
        (adopt.DATA/'media-cache/state.json').write_text('{"leases": {}}')
        (adopt.DATA/'refresh.py').write_text('# old code')
        (adopt.DATA/'daily.json').write_text('{"picks": [1]}')
        self.settings = adopt.DATA/'settings.local.json'
        self.settings.write_text('{"tv_rooms": 2}')
        self.patch = root/'patch.json'
        self.patch.write_text('{"feed_copies": [{"name": "back", "target": "example", "key": "delivery", "known_hosts": "hosts"}]}')
        self.initial = {adopt.CACHE, adopt.DAILY, adopt.COMPANION, adopt.FEED, 'local.front.launcher-watch'}
        self.loaded = set(self.initial)
        self.block_bootstrap = None
        self.block_bootout = None
        self.paths = patch.multiple(adopt, INSTALLED=installed,
                                    STATE=adopt.SERVER/'adoption.json', MOBILE=root/'Mobile')
        self.paths.start()
        self.addCleanup(self.paths.stop)
        for name, effect in [('verify_app', lambda app: {}), ('prepare_python', lambda scripts: None),
                             ('launchctl', self.launchctl), ('quit_app', lambda: None),
                             ('verify_server', lambda expected: None)]:
            replacement = patch.object(adopt, name, side_effect=effect)
            replacement.start()
            self.addCleanup(replacement.stop)
        commands = patch.object(adopt.subprocess, 'run', side_effect=self.run_command)
        commands.start()
        self.addCleanup(commands.stop)

    def launchctl(self, action, domain, *args, check=True):
        label = domain.split('/')[-1]
        if action == 'print':
            return subprocess.CompletedProcess([], int(label not in self.loaded))
        if action == 'bootout':
            if label == self.block_bootout:
                raise RuntimeError('bootout failed')
            self.loaded.remove(label)
        elif action == 'bootstrap':
            label = Path(args[0]).stem
            self.assertTrue(Path(args[0]).is_file())
            if label != self.block_bootstrap:
                self.loaded.add(label)
        else:
            self.fail(action)

    def run_command(self, cmd, **kwargs):
        if cmd[0] == '/usr/bin/ditto':
            shutil.copytree(cmd[1], cmd[2])
        elif cmd[1] == '--register-server':
            self.assertFalse(self.loaded)
            self.loaded.add(adopt.LABEL)
            return subprocess.CompletedProcess(cmd, 0, 'enabled', '')
        elif cmd[1] == '--unregister-server':
            self.loaded.discard(adopt.LABEL)
            return subprocess.CompletedProcess(cmd, 0, 'not-registered', '')
        else:
            self.fail(cmd)

    def assert_restored(self):
        self.assertEqual(self.loaded, self.initial)
        self.assertEqual((adopt.INSTALLED/'build').read_text(), 'old')
        self.assertEqual((adopt.DATA/'daily.json').read_text(), '{"picks": [1]}')
        self.assertEqual((adopt.DATA/'refresh.py').read_text(), '# old code')
        self.assertEqual((adopt.WATCHERS/'keys/front.key').read_text(), 'test-key')
        self.assertFalse((adopt.SERVER/'server.json').exists())
        self.assertFalse(adopt.STATE.exists())
        self.assertEqual(len(adopt.legacy_agents()), 6)

    def test_check_does_not_print_environment_paths_hosts_or_rooms(self):
        argv = ['adopt-server.py', 'check', str(self.app), '--settings', str(self.patch)]
        with patch.object(sys, 'argv', argv), patch('sys.stdout', new_callable=io.StringIO) as output, \
                patch.object(adopt.os, 'umask'):
            adopt.main()
        summary = output.getvalue()
        self.assertIn('TV watcher: disabled', summary)
        self.assertIn('daily: scheduled', summary)
        for private in ('LETTO_CAPTION_MODEL', 'model', 'PATH', '192.0.2.', 'front', 'back', 'Library', '.key'):
            self.assertNotIn(private, summary)
        self.assert_restored()

    def test_apply_retire_rollback_and_retry_failed_bootstrap(self):
        reader = adopt.HOME/'Applications/Letto Reader.app'
        reader.mkdir()
        (reader/'build').write_text('legacy')
        adopt.apply(self.app, self.patch)
        self.assertEqual(self.loaded, {adopt.LABEL})
        self.assertEqual((adopt.INSTALLED/'build').read_text(), 'new')
        self.assertEqual((adopt.SERVER/'keys/front.key').read_text(), 'test-key')
        self.assertEqual(json.loads(self.settings.read_text())['tv_rooms'], 2)
        with self.assertRaisesRegex(RuntimeError, 'already recorded'):
            adopt.apply(self.app, self.patch)
        adopt.retire()
        self.assertFalse(reader.exists())
        self.assertFalse((adopt.DATA/'refresh.py').exists())
        self.assertTrue((adopt.DATA/'daily.json').exists())
        self.block_bootstrap = adopt.DAILY
        with self.assertRaisesRegex(RuntimeError, 'Retry rollback'):
            adopt.rollback()
        self.assertTrue(adopt.STATE.exists())
        self.assertEqual(self.settings.read_text(), '{"tv_rooms": 2}')
        self.block_bootstrap = None
        adopt.rollback()
        self.assert_restored()
        self.assertEqual((reader/'build').read_text(), 'legacy')
        unregisters = [item for item in adopt.subprocess.run.call_args_list if item.args[0][1] == '--unregister-server']
        self.assertEqual(len(unregisters), 1)

    def test_rollback_preserves_settings_edited_after_adoption(self):
        adopt.apply(self.app, self.patch)
        current = json.loads(self.settings.read_bytes())
        current.update(tv_rooms=3, other='saved')
        self.settings.write_text(json.dumps(current))
        adopt.rollback()
        self.assertEqual(json.loads(self.settings.read_bytes()), {'tv_rooms': 3, 'other': 'saved'})
        self.assert_restored()

    def test_failed_registration_health_restores_absent_settings_and_previous_app(self):
        self.settings.unlink()
        adopt.verify_server.side_effect = RuntimeError('health check failed')
        with self.assertRaisesRegex(RuntimeError, 'health check failed'):
            adopt.apply(self.app, self.patch)
        self.assertFalse(self.settings.exists())
        self.assert_restored()

    def test_waits_for_async_bootout(self):
        with patch.object(adopt, 'loaded_labels', side_effect=[{adopt.DAILY}, set()]), \
                patch.object(adopt.time, 'sleep') as sleep:
            adopt.stop_agent(adopt.DAILY)
        sleep.assert_called_once_with(0.25)

    def test_stuck_bootout_is_bounded(self):
        with patch.object(adopt, 'loaded_labels', return_value={adopt.DAILY}), \
                patch.object(adopt.time, 'monotonic', side_effect=[0, 26]):
            with self.assertRaisesRegex(RuntimeError, 'Timed out'):
                adopt.stop_agent(adopt.DAILY)

    def test_failed_bootout_recovers_without_installing(self):
        self.block_bootout = adopt.DAILY
        with self.assertRaisesRegex(RuntimeError, 'bootout failed'):
            adopt.apply(self.app, self.patch)
        adopt.subprocess.run.assert_not_called()
        self.assert_restored()

    def test_interrupted_retirement_can_be_rolled_back(self):
        adopt.apply(self.app, self.patch)
        rename = Path.rename

        def interrupted(path, target):
            rename(path, target)
            raise KeyboardInterrupt

        with patch.object(Path, 'rename', interrupted), self.assertRaises(KeyboardInterrupt):
            adopt.retire()
        self.assertFalse((adopt.DATA/'refresh.py').exists())
        adopt.rollback()
        self.assert_restored()

    def test_unloaded_core_agent_blocks_before_any_change(self):
        for label in (adopt.CACHE, adopt.COMPANION, adopt.DAILY):
            self.loaded.remove(label)
            with self.assertRaisesRegex(RuntimeError, 'must be loaded'):
                adopt.apply(self.app, self.patch)
            self.loaded.add(label)
        adopt.prepare_python.assert_not_called()
        self.assert_restored()

    def test_playback_during_preparation_keeps_legacy_services(self):
        def start_playback(scripts):
            (adopt.DATA/'media-cache/state.json').write_text('{"leases": {"tv": {"until": 9999999999}}}')
        adopt.prepare_python.side_effect = start_playback
        with self.assertRaisesRegex(RuntimeError, 'Playback is active'):
            adopt.apply(self.app, self.patch)
        self.assert_restored()


class Pairing(unittest.TestCase):
    def test_legacy_and_adopted_companion_routing(self):
        with tempfile.TemporaryDirectory() as folder:
            home = Path(folder)
            support = home/'Library/Application Support'
            legacy = support/'TV Hub Mobile'
            legacy.mkdir(parents=True)
            server = support/'Couch Me If You Can'
            server.mkdir()
            # Run the real command over local pipes. No network, Tailscale, or real invites.
            tools = {
                'ssh': ("test \"$1\" = mac-mini && test \"$2\" = '/opt/homebrew/bin/python3 -IB -' || exit 2\n"
                        'exec "$TEST_PYTHON" -IB -'),
                'tailscale': """echo '{"Self":{"DNSName":"fixture.invalid."}}'""",
                'server-python': 'export TEST_RUNTIME=bundled\nexec "$TEST_PYTHON" "$@"',
            }
            for name, body in tools.items():
                (home/name).write_text('#!/bin/sh\n' + body + '\n')
                (home/name).chmod(0o700)
            env = dict(PATH=folder, HOME=folder, TEST_PYTHON=sys.executable)
            script = Path(__file__).resolve().parents[1]/'pair.command'

            def pair():
                return subprocess.run(['/bin/bash', str(script), '--text'], env=env, text=True, capture_output=True)

            (legacy/'mobile.py').write_text('import sys\nassert sys.argv[1:] == ["issue"]\nprint("legacy")')
            result = pair()
            self.assertEqual(result.returncode, 0, result.stderr)
            self.assertIn('TV Hub address    https://fixture.invalid:10443', result.stdout)
            self.assertIn('One-time code     legacy', result.stdout)

            root = support/'Configured Mobile'
            root.mkdir()
            service = dict(name='companion', run=['Server/mobile.py', 'serve', '--root',
                                                   '~/Library/Application Support/Configured Mobile'])
            (server/'server.json').write_text(json.dumps(dict(python='~/server-python', services=[service])))
            bundled = home/'Applications/Couch Me If You Can.app/Contents/Resources/Server/mobile.py'
            bundled.parent.mkdir(parents=True)
            bundled.write_text('import os, sys\nassert os.environ["TEST_RUNTIME"] == "bundled"\n'
                               'assert sys.argv[1:] == ["issue", "--root", os.path.expanduser("~/Library/Application Support/Configured Mobile")]\n'
                               'print("unified")')
            result = pair()
            self.assertEqual(result.returncode, 0, result.stderr)
            self.assertIn('One-time code     unified', result.stdout)
            bundled.unlink()
            result = pair()
            self.assertNotEqual(result.returncode, 0)
            self.assertNotIn('legacy', result.stdout)


class AppBundle(unittest.TestCase):
    def test_accepts_server_without_readers_but_requires_refresh(self):
        with tempfile.TemporaryDirectory() as folder, patch.object(adopt.subprocess, 'run'):
            contents = Path(folder)/'Contents'
            for part in ('MacOS/Couch Me If You Can', 'MacOS/TVHubServer',
                         f'Library/LaunchAgents/{adopt.LABEL}.plist', 'Resources/Server/refresh.py',
                         'Resources/Server/deliver_feed.py', 'Resources/Server/cache_server.py',
                         'Resources/Server/mobile.py', 'Resources/Server/mini_job.py', 'Resources/Server/watch_launcher.py'):
                path = contents/part
                path.parent.mkdir(parents=True, exist_ok=True)
                path.touch()
            info = {'CFBundleIdentifier': adopt.BUNDLE_ID}
            (contents/'Info.plist').write_bytes(plistlib.dumps(info))
            self.assertEqual(adopt.verify_app(Path(folder)), info)
            (contents/'Resources/Server/refresh.py').unlink()
            with self.assertRaisesRegex(ValueError, 'refresh.py'):
                adopt.verify_app(Path(folder))


class Settings(unittest.TestCase):
    def test_adds_values_and_keeps_existing_ones(self):
        merged = adopt.merged_settings({'tv_rooms': 2}, {'tv_rooms': 2, 'streaming_profile': 'Viewer'})
        self.assertEqual(merged, {'tv_rooms': 2, 'streaming_profile': 'Viewer'})

    def test_refuses_to_overwrite_a_different_value(self):
        with self.assertRaises(ValueError):
            adopt.merged_settings({'streaming_profile': 'A'}, {'streaming_profile': 'B'})

    def test_only_code_files_are_retired(self):
        for name in ('refresh.py', 'rows.js', 'caption_sounds.swift', 'test_visual.candidate'):
            self.assertTrue(adopt.CODE.match(name), name)
        for name in ('daily.json', 'settings.local.json', 'delivery', 'delivery.pub', 'tv_hosts',
                     'enabled', 'ranking-usage.jsonl', 'gilded.jpg', 'cache-worker.log'):
            self.assertFalse(adopt.CODE.match(name), name)


if __name__ == '__main__':
    unittest.main()
