"""Where the Mini server keeps its code, household data and compiled helpers.

The Mac app runs this code from its bundle and sets TVHUB_DATA to the household
data folder. A checkout without that variable keeps code and data together.
"""
import os
from pathlib import Path

CODE = Path(__file__).resolve().parent
DATA = Path(os.environ.get('TVHUB_DATA') or CODE)


def helper(name, legacy):
    """Return a helper bundled with the Mac app, else its older standalone app."""
    folder = os.environ.get('TVHUB_HELPERS')
    if folder and (Path(folder)/name).is_file():
        return Path(folder)/name
    return Path(legacy)


def _export_profiles():
    # Bundled screen readers take the household profile names from the environment.
    import json
    try:
        settings = json.loads((DATA/'settings.local.json').read_text())
    except (OSError, ValueError):
        return
    for key, name in (('streaming_profile', 'TVHUB_VIEWER'), ('blocked_streaming_profile', 'TVHUB_BLOCKED_VIEWER')):
        value = settings.get(key) if isinstance(settings, dict) else None
        if isinstance(value, str) and value.strip():
            os.environ.setdefault(name, value.strip())


_export_profiles()
