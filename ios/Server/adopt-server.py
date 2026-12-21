"""Move the Mini's standalone TV Hub agents into the Couch Me If You Can app.

Before: separate launch agents run the cache worker, the daily job, the feed copy,
the TV launcher watchers and the iPhone companion, plus helper apps in ~/Applications.
After: one agent, me.jaack.tvhub.server, runs Contents/MacOS/TVHubServer from the app,
which starts every service from the bundled Contents/Resources/Server scripts.

Household data stays where it is. Every step is reversible with `rollback`.

  adopt-server.py check    NEW_APP [--settings PATCH.json]
  adopt-server.py apply    NEW_APP [--settings PATCH.json]
  adopt-server.py retire   (moves superseded code and helper apps into the backup)
  adopt-server.py rollback
"""
import argparse
import fcntl
import json
import os
from pathlib import Path
import plistlib
import re
import shutil
import subprocess
import sys
import tempfile
import time
from urllib.error import HTTPError, URLError
from urllib.request import ProxyHandler, build_opener

HOME = Path.home()
SUPPORT = HOME/'Library/Application Support'
SERVER = SUPPORT/'Couch Me If You Can'
DATA = SUPPORT/'Letto'
MOBILE = SUPPORT/'TV Hub Mobile'
WATCHERS = SUPPORT/'TV Launcher Watchers'
AGENTS = HOME/'Library/LaunchAgents'
INSTALLED = HOME/'Applications/Couch Me If You Can.app'
BUNDLE_ID = 'me.jaack.tvhub.mac'
LABEL = 'me.jaack.tvhub.server'
PYTHON = SERVER/'Python/bin/python3'
BASE_PYTHON = '/opt/homebrew/opt/python@3.14/bin/python3.14'
PACKAGES = ['aiowebostv==1.1.1']
STATE = SERVER/'adoption.json'
DOMAIN = f'gui/{os.getuid()}'

CACHE, DAILY, FEED, COMPANION = 'local.letto.cache', 'local.letto.daily', 'local.divano.feed', 'me.jaack.tvhub.mobile'
WATCHER = re.compile(r'^local\.([a-z0-9-]{1,32})\.launcher-watch$')
# Superseded code in the data folder. Data files never match these patterns.
CODE = re.compile(r'^[A-Za-z0-9_]+\.(py|js|swift|candidate)$')
HELPERS = ['Letto Reader.app', 'Letto Streaming Reader.app', 'Letto Vision.app', 'TV Launcher Watchers.app']


def home_path(path):
    path = str(path)
    return '~/' + path[len(str(HOME)) + 1:] if path.startswith(str(HOME) + '/') else path


def load(path):
    return plistlib.loads(Path(path).read_bytes())


def legacy_agents():
    """Every standalone agent the unified server replaces, keyed by label."""
    found = {}
    for path in sorted(AGENTS.glob('*.plist')):
        label = path.stem
        if label in (CACHE, DAILY, FEED, COMPANION) or WATCHER.match(label):
            if path.is_symlink() or not path.is_file() or load(path).get('Label') != label:
                raise ValueError(f'{path.name} must be a regular launcher file with its matching label.')
            found[label] = path
    missing = {CACHE, DAILY, COMPANION} - set(found)
    if missing:
        raise ValueError('Missing launch agents: ' + ', '.join(sorted(missing)))
    return found


def times(calendar):
    entries = calendar if isinstance(calendar, list) else [calendar] if calendar else []
    for entry in entries:
        if (set(entry) != {'Hour', 'Minute'} or entry['Hour'] not in range(24)
                or entry['Minute'] not in range(60)):
            raise ValueError('Only daily launch times with an hour and minute can be migrated.')
    return ['%02d:%02d' % (entry['Hour'], entry['Minute']) for entry in entries]


def script(arguments, name):
    match = [value for value in arguments if Path(value).name == name]
    if not match:
        raise ValueError(f'The {name} agent no longer runs {name}. Review it before migrating.')
    return match[0]


def services(agents, loaded):
    """Translate the old launch agents into server.json services."""
    result = []
    cache = load(agents[CACHE])
    script(cache['ProgramArguments'], 'cache_server.py')
    result.append(dict(
        name='cache', run=['Server/cache_server.py'], cwd=home_path(cache['WorkingDirectory']),
        env=cache.get('EnvironmentVariables', {}), keepAlive=True))

    mobile = load(agents[COMPANION])
    arguments = mobile['ProgramArguments']
    source = script(arguments, 'mobile.py')
    args = arguments[arguments.index(source) + 1:]
    if args != ['serve'] and not (len(args) == 3 and args[:2] == ['serve', '--root']):
        raise ValueError('Review the companion command before migrating.')
    root = args[2] if len(args) == 3 else Path(source).parent
    result.append(dict(
        name='companion', run=['Server/mobile.py', 'serve', '--root', home_path(root)],
        umask=mobile.get('Umask', 0o77), keepAlive=True))

    daily = load(agents[DAILY])
    script(daily['ProgramArguments'], 'mini_job.py')
    entry = dict(name='daily', run=['Server/mini_job.py'], cwd=home_path(daily['WorkingDirectory']),
                 runAtLoad=daily.get('RunAtLoad', False))
    if daily.get('EnvironmentVariables'):
        entry['env'] = daily['EnvironmentVariables']
    if daily.get('StartInterval'):
        entry['every'] = daily['StartInterval']
    if daily.get('StartCalendarInterval'):
        entry['times'] = times(daily['StartCalendarInterval'])
    if not (entry.get('every') or entry.get('times')):
        raise ValueError('The daily agent has no supported schedule.')
    result.append(entry)

    if FEED in agents:
        feed = load(agents[FEED])
        script(feed['ProgramArguments'], 'deliver_divano.py')
        if len(feed.get('WatchPaths', [])) > 1 or feed.get('StartCalendarInterval'):
            raise ValueError('Review the feed schedule before migrating.')
        if not (feed.get('StartInterval') or feed.get('WatchPaths')):
            raise ValueError('The feed agent has no supported schedule.')
        entry = dict(name='feed', run=['Server/deliver_feed.py'], cwd=home_path(feed['WorkingDirectory']),
                     runAtLoad=feed.get('RunAtLoad', False))
        if feed.get('EnvironmentVariables'):
            entry['env'] = feed['EnvironmentVariables']
        if feed.get('StartInterval'):
            entry['every'] = feed['StartInterval']
        if feed.get('WatchPaths'):
            entry['watch'] = home_path(feed['WatchPaths'][0])
        entry['enabled'] = FEED in loaded
        result.append(entry)

    for label in sorted(agents):
        match = WATCHER.match(label)
        if not match:
            continue
        arguments = load(agents[label])['ProgramArguments']
        script(arguments, 'watch-launcher.py')
        host = arguments[arguments.index('--host') + 1]
        key = Path(arguments[arguments.index('--key-file') + 1])
        if key.parent != WATCHERS/'keys' or key.suffix != '.key':
            raise ValueError(f'Review the key path for {label} before migrating.')
        result.append(dict(
            name='launcher-watch-' + match.group(1),
            run=['Server/watch_launcher.py', '--host', host, '--key-file', home_path(SERVER/'keys'/key.name)],
            cwd=home_path(SERVER), keepAlive=True, enabled=label in loaded))
    return result


def config(agents, loaded):
    return dict(python=home_path(SERVER/'Python/bin/python3'), environment=dict(TVHUB_DATA=str(DATA)),
                services=services(agents, loaded))


def merged_settings(current, patch):
    """Add household values the bundled code reads. Never overwrite a different value."""
    result = dict(current)
    for key, value in patch.items():
        if key in result and result[key] != value:
            raise ValueError(f'settings.local.json already has a different {key}. Review it first.')
        result[key] = value
    return result


def launchctl(*args, check=True):
    return subprocess.run(['/bin/launchctl', *args], check=check, text=True,
                          stdout=subprocess.PIPE, stderr=subprocess.PIPE)


def loaded_labels(labels):
    return {label for label in labels if launchctl('print', f'{DOMAIN}/{label}', check=False).returncode == 0}


def stop_agent(label):
    # bootout can return before launchd releases the label for a later bootstrap.
    launchctl('bootout', f'{DOMAIN}/{label}')
    deadline = time.monotonic() + 25
    while loaded_labels([label]):
        if time.monotonic() >= deadline:
            raise RuntimeError(f'Timed out waiting for {label} to unload.')
        time.sleep(0.25)


def write(path, data, mode=0o600):
    with tempfile.NamedTemporaryFile(dir=path.parent, delete=False) as file:
        temporary = Path(file.name)
        try:
            file.write(data)
            file.flush()
            os.fchmod(file.fileno(), mode)
            os.fsync(file.fileno())
            os.replace(temporary, path)
        finally:
            temporary.unlink(missing_ok=True)


def require_idle():
    records = json.loads((DATA/'media-cache/state.json').read_bytes()).get('leases', {})
    if not isinstance(records, dict) or any(entry.get('until', 0) > time.time() for entry in records.values()):
        raise RuntimeError('Playback is active. Try again when nothing is playing from the cache.')


def verify_app(app):
    subprocess.run(['/usr/bin/codesign', '--verify', '--deep', '--strict', str(app)], check=True)
    info = load(app/'Contents/Info.plist')
    if info.get('CFBundleIdentifier') != BUNDLE_ID:
        raise ValueError('The bundle is not Couch Me If You Can.')
    for part in ('MacOS/Couch Me If You Can', 'MacOS/LettoReader', 'MacOS/LettoStreamingReader',
                 'MacOS/LettoVision', 'MacOS/TVHubServer', 'Resources/Server/deliver_feed.py',
                 f'Library/LaunchAgents/{LABEL}.plist', 'Resources/Server/cache_server.py',
                 'Resources/Server/mobile.py', 'Resources/Server/mini_job.py', 'Resources/Server/watch_launcher.py'):
        if not (app/'Contents'/part).is_file():
            raise ValueError(f'The app has no {part}. Build it from the unified server branch.')
    return info


def prepare_python(server_scripts):
    if not PYTHON.exists():
        subprocess.run([BASE_PYTHON, '-m', 'venv', '--system-site-packages', str(PYTHON.parent.parent)], check=True)
    subprocess.run([str(PYTHON), '-m', 'pip', 'install', '--quiet', '--disable-pip-version-check', *PACKAGES],
                   check=True)
    # Import every bundled module the way the server will run it.
    check = ('import sys,pkgutil,importlib;sys.path.insert(0,sys.argv[1]);'
             '[importlib.import_module(m.name) for m in pkgutil.iter_modules([sys.argv[1]])];'
             'import aiowebostv,PIL')
    subprocess.run([str(PYTHON), '-B', '-c', check, str(server_scripts)], check=True,
                   env=dict(os.environ, TVHUB_DATA=str(DATA)), cwd=DATA)


def companion_ready():
    opener = build_opener(ProxyHandler({}))
    try:
        with opener.open('http://127.0.0.1:19189/v1/library', timeout=2):
            return False
    except HTTPError as error:
        return error.code == 403
    except (URLError, TimeoutError, OSError):
        return False


def verify_server(expected, wait=90):
    """The agent runs, every enabled long-running service stays up and the companion answers."""
    deadline = time.time() + wait
    problem = 'The server did not start.'
    stable_since = None
    previous = None
    while time.time() < deadline:
        time.sleep(3)
        if launchctl('print', f'{DOMAIN}/{LABEL}', check=False).returncode:
            problem = 'launchd has not loaded the server agent.'
            stable_since = None
            continue
        try:
            status = json.loads((SERVER/'server-status.json').read_bytes())
        except (OSError, ValueError):
            stable_since = None
            problem = 'The server has not written its status yet.'
            continue
        rows = {row['name']: row for row in status.get('services', [])}
        down = [name for name in expected if rows.get(name, {}).get('state') != 'running']
        if down or not companion_ready():
            problem = 'Not running yet: ' + (', '.join(down) or 'companion endpoint')
            stable_since = None
            continue
        identity = (status['pid'], *(rows[name]['pid'] for name in expected))
        if identity != previous:
            previous = identity
            stable_since = None
        stable_since = stable_since or time.time()
        if time.time() - stable_since >= 20:
            return
    raise RuntimeError(problem)


def register(app):
    command = [str(app/'Contents/MacOS/Couch Me If You Can'), '--register-server']
    result = subprocess.run(command, text=True, stdout=subprocess.PIPE, stderr=subprocess.PIPE, timeout=60)
    state = result.stdout.strip().splitlines()[-1] if result.stdout.strip() else ''
    if result.returncode or state != 'enabled':
        raise RuntimeError(f'Registration returned {state or "nothing"}. {result.stderr.strip()}')


def unregister(app):
    executable = app/'Contents/MacOS/Couch Me If You Can'
    result = subprocess.run([str(executable), '--unregister-server'], capture_output=True, text=True, timeout=60)
    if result.stdout.strip() not in ('not-registered', 'not-found'):
        raise RuntimeError('Could not confirm server unregistration. Retry rollback before restarting agents.')
    if loaded_labels([LABEL]):
        stop_agent(LABEL)
    if loaded_labels([LABEL]):
        raise RuntimeError('The unified server is still loaded. Retry rollback when stopped.')


def quit_app():
    subprocess.run(['/usr/bin/osascript', '-e', f'tell application id "{BUNDLE_ID}" to quit'],
                   stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL, check=False, timeout=20)
    for _ in range(20):
        if subprocess.run(['/usr/bin/pgrep', '-f', str(INSTALLED/'Contents/MacOS/Couch Me If You Can')],
                          stdout=subprocess.DEVNULL).returncode:
            return
        time.sleep(0.5)
    raise RuntimeError('Couch Me If You Can is still open. Quit it and try again.')


def plan(app, patch_file):
    if STATE.exists():
        raise RuntimeError('An adoption is already recorded. Roll it back or finish it first.')
    if (SERVER/'server.json').exists() or loaded_labels([LABEL]):
        raise RuntimeError('A server is already configured or running. Review it before migrating.')
    info = verify_app(app)
    agents = legacy_agents()
    loaded = loaded_labels(agents)
    if not {CACHE, DAILY, COMPANION} <= loaded:
        raise RuntimeError('The existing cache, daily and companion agents must be loaded before migrating.')
    settings_file = DATA/'settings.local.json'
    current = json.loads(settings_file.read_text()) if settings_file.exists() else {}
    patch = json.loads(Path(patch_file).read_text()) if patch_file else {}
    settings = merged_settings(current, patch)
    if FEED in loaded and not settings.get('feed_copies'):
        raise ValueError('The feed copy agent is active but settings has no feed_copies.')
    server = config(agents, loaded)
    for row in server['services']:
        if row['name'].startswith('launcher-watch-') and row.get('enabled'):
            key = WATCHERS/'keys'/Path(row['run'][-1]).name
            if key.is_symlink() or not key.is_file():
                raise ValueError(f'The watcher key {key.name} is missing.')
    expected = [row['name'] for row in server['services'] if row.get('keepAlive') and row.get('enabled', True)]
    return info, agents, loaded, current, settings, server, expected


def apply(app, patch_file):
    info, agents, loaded, current, settings, server, expected = plan(app, patch_file)
    require_idle()
    prepare_python(app/'Contents/Resources/Server')
    require_idle()  # Package installation can take long enough for playback to begin.
    settings_file = DATA/'settings.local.json'
    if (json.loads(settings_file.read_text()) if settings_file.exists() else {}) != current:
        raise RuntimeError('Settings changed during preparation. Check again.')
    stamp = time.strftime('%Y%m%d-%H%M%S')
    backup = SERVER/'backups'/f'before-unified-{stamp}'
    (backup/'LaunchAgents').mkdir(parents=True)
    state = dict(backup=str(backup), loaded=sorted(loaded), agents={k: str(v) for k, v in agents.items()},
                 settings_changed=settings != current, settings_existed=settings_file.exists(),
                 app_backup=None, retired=[], step='started')

    def save():
        write(STATE, json.dumps(state, indent=2).encode())

    if settings != current:
        if settings_file.exists():
            shutil.copy2(settings_file, backup/'settings.local.json')
        added = {key: value for key, value in settings.items() if key not in current}
        write(backup/'settings-added.json', json.dumps(added).encode())
    save()
    try:
        (SERVER/'keys').mkdir(mode=0o700, exist_ok=True)
        for key in (WATCHERS/'keys').glob('*.key'):
            target = SERVER/'keys'/key.name
            if key.is_symlink() or target.is_symlink() or (target.exists() and key.read_bytes() != target.read_bytes()):
                raise ValueError(f'Review the conflicting watcher key {key.name} before migrating.')
            if not target.exists():
                write(target, key.read_bytes())
        for label in sorted(loaded):
            stop_agent(label)
        if loaded_labels(agents):
            raise RuntimeError('A legacy launch agent is still running.')
        state['step'] = 'stopped'
        save()
        for label, path in agents.items():
            shutil.move(str(path), backup/'LaunchAgents'/path.name)
        state['step'] = 'moved'
        save()
        quit_app()
        if app.resolve() != INSTALLED.resolve():
            if INSTALLED.exists():
                state['app_backup'] = str(backup/INSTALLED.name)
                save()
                shutil.move(str(INSTALLED), state['app_backup'])
            state['installing'] = True
            save()
            subprocess.run(['/usr/bin/ditto', str(app), str(INSTALLED)], check=True)
            verify_app(INSTALLED)
        state['step'] = 'configuring'
        save()
        if settings != current:
            write(DATA/'settings.local.json', (json.dumps(settings, indent=2, ensure_ascii=False) + '\n').encode())
        write(SERVER/'server.json', (json.dumps(server, indent=2) + '\n').encode())
        state['step'] = 'configured'
        save()
        (SERVER/'server-status.json').unlink(missing_ok=True)
        register(INSTALLED)
        state['step'] = 'registered'
        save()
        verify_server(expected)
    except BaseException as error:
        print(f'Adoption failed: {error}. Restoring the previous agents.', file=sys.stderr)
        rollback()
        raise
    state['step'] = 'verified'
    save()
    print(f'Couch Me If You Can {info.get("CFBundleShortVersionString")} ({info.get("CFBundleVersion")}) '
          f'now runs {len(loaded)} services. Backup: {backup.name}')


def retire():
    state = json.loads(STATE.read_bytes())
    if state['step'] != 'verified':
        raise RuntimeError('Retire only after a verified adoption.')
    backup = Path(state['backup'])
    code = backup/'Letto'
    code.mkdir(exist_ok=True)

    def archive(path, target):
        if target.exists():
            raise RuntimeError(f'Backup already contains {path.name}. Review it before retiring.')
        # Write the recovery record before the move, including for interrupted retirement.
        state['retired'].append([str(path), str(target)])
        write(STATE, json.dumps(state, indent=2).encode())
        path.rename(target)

    for path in sorted(DATA.iterdir()):
        if path.is_file() and not path.is_symlink() and CODE.match(path.name):
            archive(path, code/path.name)
    # The watcher folder held a separate Python runtime. Its keys were copied at adoption.
    for path in [HOME/'Applications'/name for name in HELPERS] + [WATCHERS]:
        if path.exists():
            archive(path, backup/path.name)
    state['step'] = 'retired'
    write(STATE, json.dumps(state, indent=2).encode())
    print(f'Moved {len(state["retired"])} superseded files and apps to {backup.name}.')


def restore_settings(backup, existed):
    settings = DATA/'settings.local.json'
    if not settings.exists():
        return
    original = (backup/'settings.local.json').read_bytes() if existed else None
    current = json.loads(settings.read_bytes())
    # Remove only additions that have not been edited since adoption.
    added = backup/'settings-added.json'
    if added.exists():
        for key, value in json.loads(added.read_bytes()).items():
            if key in current and current[key] == value:
                del current[key]
        if current != (json.loads(original) if existed else {}):
            write(settings, (json.dumps(current, indent=2, ensure_ascii=False) + '\n').encode())
            return
    if existed:
        write(settings, original)
    else:
        settings.unlink()


def rollback():
    state = json.loads(STATE.read_bytes())
    backup = Path(state['backup'])
    if state['step'] in ('configured', 'registered', 'verified', 'retired'):
        unregister(INSTALLED)
        state['step'] = 'unregistered'
        write(STATE, json.dumps(state, indent=2).encode())

    def restore(saved, original):
        if saved.exists():
            if original.exists():
                raise RuntimeError(f'Restore conflict for {original.name}. Check both files and retry rollback.')
            saved.rename(original)
        elif not original.exists():
            raise RuntimeError(f'Missing backup and original for {original.name}.')

    for original, saved in reversed(state.get('retired', [])):
        restore(Path(saved), Path(original))
    app_backup = Path(state['app_backup']) if state.get('app_backup') else None
    if (app_backup and app_backup.exists()) or (not app_backup and state.get('installing')):
        if INSTALLED.exists():
            quit_app()
            INSTALLED.rename(backup/'unified.app')
        if app_backup:
            restore(app_backup, INSTALLED)
    if state['step'] in ('configuring', 'unregistered'):
        if state.get('settings_changed'):
            restore_settings(backup, state.get('settings_existed', True))
        (SERVER/'server.json').unlink(missing_ok=True)
        state['step'] = 'restoring'
        write(STATE, json.dumps(state, indent=2).encode())
    for original in state['agents'].values():
        restore(backup/'LaunchAgents'/Path(original).name, Path(original))
    for label in sorted(set(state['loaded']) - loaded_labels(state['loaded'])):
        launchctl('bootstrap', DOMAIN, state['agents'][label], check=False)
    missing = set(state['loaded']) - loaded_labels(state['loaded'])
    if missing:
        raise RuntimeError('Restored files, but these agents did not load. Retry rollback: ' + ', '.join(sorted(missing)))
    STATE.rename(backup/'adoption-rolled-back.json')
    print('The standalone agents and the previous app are back.')


def main():
    parser = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    parser.add_argument('action', choices=['check', 'apply', 'retire', 'rollback'])
    parser.add_argument('app', nargs='?', type=Path)
    parser.add_argument('--settings', type=Path, help='JSON object of household values to add to settings.local.json')
    args = parser.parse_args()
    os.umask(0o077)
    SERVER.mkdir(mode=0o700, exist_ok=True)
    with (SERVER/'adoption.lock').open('a') as lock:
        fcntl.flock(lock, fcntl.LOCK_EX | fcntl.LOCK_NB)
        if args.action in ('check', 'apply'):
            if not args.app or args.app.suffix != '.app':
                parser.error('give the new app bundle')
            app = args.app.resolve(strict=True)
            if args.action == 'apply':
                return apply(app, args.settings)
            *_, server, _ = plan(app, args.settings)
            require_idle()
            for row in server['services']:
                name = 'TV watcher' if row['name'].startswith('launcher-watch-') else row['name']
                mode = 'continuous' if row.get('keepAlive') else 'scheduled'
                print(f"{name}: {mode if row.get('enabled', True) else 'disabled'}")
            print('Preflight passed. No agents were changed.')
        elif args.action == 'retire':
            retire()
        else:
            rollback()


if __name__ == '__main__':
    try:
        main()
    except (OSError, ValueError, KeyError, RuntimeError, subprocess.SubprocessError, BlockingIOError) as error:
        raise SystemExit(str(error))
