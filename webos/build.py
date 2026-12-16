#!/usr/bin/env python3
"""Package the public webOS apps from the source checkout."""

import argparse
import json
import os
from pathlib import Path
import shutil
import subprocess
from tempfile import TemporaryDirectory


ROOT = Path(__file__).resolve().parents[1]
BUILD_INPUTS = ROOT / 'webos'
HOME_ID = 'io.github.ijaack.tvhub'
CORNER_ID = HOME_ID + '.corner'
COMMON = ('index.html', 'appinfo.json')
HOME_FILES = COMMON + (
    'app.js', 'trakt.js', 'cache.js', 'daily.js', 'local_playback.js', 'seamless.js', 'search.js',
    'viewer.js', 'icons.js', 'style.css', 'player.css', 'viewer.css', 'fonts/OFL.txt', 'fonts/outfit.ttf',
    'couch-icon.png', 'couch-large-icon.png',
)
CORNER_FILES = COMMON + ('corner.js', 'corner.css')


def read_json(path):
    return json.loads(path.read_text(encoding='utf-8'))


def write_json(path, data):
    path.write_text(json.dumps(data, ensure_ascii=True, indent=2) + '\n', encoding='utf-8')


def write_js(path, symbol, data):
    path.write_text(f'window.{symbol} = {json.dumps(data, ensure_ascii=True, indent=2)};\n', encoding='utf-8')


def stage_app(source, target, files, app_id, title=None):
    for name in files:
        destination = target / name
        destination.parent.mkdir(parents=True, exist_ok=True)
        shutil.copyfile(ROOT / 'daily' / source / name, destination)
    shutil.copyfile(ROOT / 'LICENSE', target / 'LICENSE')

    manifest = read_json(target / 'appinfo.json')
    manifest.update(id=app_id, vendor='TV Hub')
    if title is not None:
        manifest['title'] = title
    write_json(target / 'appinfo.json', manifest)
    return f"{app_id}_{manifest['version']}_all.ipk"


def stage_home(target):
    apps = read_json(BUILD_INPUTS / 'apps.json')
    catalog = read_json(BUILD_INPUTS / 'catalog.json')
    write_js(target / 'config.js', 'CONFIG', {
        'cornerApp': CORNER_ID,
        'airPlayTarget': 'your LG TV',
        'bundledArtwork': False,
        'profileLabels': ['Library', 'Apps'],
        'columns': 4,
        'dockApps': [app['id'] for app in apps['apps'][:4]],
        'liveTvApp': 'com.webos.app.livetv',
    })
    write_js(target / 'apps.js', 'TV_APPS', apps)
    write_js(target / 'catalog.js', 'lettoCatalog', catalog)
    write_json(target / 'daily.json', {
        'date': '2000-01-01',
        'up': [],
        'picks': [{'name': card['name'], 'fixed': index} for index, card in enumerate(catalog['ranked'])],
    })
    shutil.copytree(BUILD_INPUTS / 'assets' / 'icons', target / 'icons')
    shutil.copyfile(BUILD_INPUTS / 'assets' / 'dawn.png', target / 'dawn.png')


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--output', type=Path, default=ROOT / 'dist', help='directory for the two IPKs')
    args = parser.parse_args()
    packager = shutil.which(os.environ.get('ARES_PACKAGE', 'ares-package'))
    if not packager:
        parser.error('ares-package is required. Install the LG webOS TV CLI and add it to PATH.')
    output = args.output.resolve()
    output.mkdir(parents=True, exist_ok=True)

    with TemporaryDirectory(prefix='.tvhub-build-', dir=output) as temp:
        stage = Path(temp)
        home, corner, packages = stage / 'home', stage / 'corner', stage / 'packages'
        home_ipk = stage_app('app', home, HOME_FILES, HOME_ID)
        corner_ipk = stage_app('corner', corner, CORNER_FILES, CORNER_ID, 'TV Hub Corner')
        shutil.copyfile(BUILD_INPUTS / 'assets' / 'icon.png', corner / 'icon.png')
        stage_home(home)
        packages.mkdir()
        for app in (home, corner):
            subprocess.run([packager, str(app), '-o', str(packages)], check=True)
        for name in (home_ipk, corner_ipk):
            if not (packages / name).is_file():
                raise RuntimeError(f'LG CLI did not produce {name}')
        for name in (home_ipk, corner_ipk):
            artifact = output / name
            (packages / name).replace(artifact)
            print(artifact)


if __name__ == '__main__':
    main()
