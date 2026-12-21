"""Installation-specific settings kept outside source control."""

import json
from pathlib import Path
import paths


LOCAL_SETTINGS = paths.DATA/'settings.local.json'


def setting(name):
    try:
        settings = json.loads(LOCAL_SETTINGS.read_text())
    except FileNotFoundError:
        return ''
    return settings.get(name, '').strip()
