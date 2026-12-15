"""Installation-specific settings kept outside source control."""

import json
from pathlib import Path


LOCAL_SETTINGS = Path(__file__).with_name('settings.local.json')


def setting(name):
    try:
        settings = json.loads(LOCAL_SETTINGS.read_text())
    except FileNotFoundError:
        return ''
    return settings.get(name, '').strip()
