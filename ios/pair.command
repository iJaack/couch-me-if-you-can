#!/bin/bash
set -euo pipefail
umask 077

issue() {
  ssh mac-mini '/opt/homebrew/bin/python3 -IB -' <<'PY'
import json
from pathlib import Path
import subprocess
import sys

home = Path.home()
support = home / "Library/Application Support"
config = support / "Couch Me If You Can/server.json"
root = support / "TV Hub Mobile"
if config.exists():
    server = json.loads(config.read_text())
    companion, = [s for s in server["services"] if s["name"] == "companion" and s.get("enabled", True)]
    run = companion["run"]
    if len(run) != 4 or run[:3] != ["Server/mobile.py", "serve", "--root"]:
        raise SystemExit("Check the Mini companion configuration.")
    root = Path(run[3]).expanduser()
    python = Path(server["python"]).expanduser()
    script = home / "Applications/Couch Me If You Can.app/Contents/Resources/Server/mobile.py"
    command = [python, "-B", script, "issue", "--root", root]
else:
    command = [sys.executable, "-B", "mobile.py", "issue"]

status = json.loads(subprocess.check_output(["tailscale", "status", "--json"]))
host = status["Self"]["DNSName"].rstrip(".")
print(f"TV Hub address    https://{host}:10443")
print("One-time code     ", end="", flush=True)
subprocess.run(command, cwd=root, check=True)
print("Open TV Hub with Tailscale connected. Enter this code within 10 minutes.")
PY
}

case "$*" in
  --text) issue; exit 0 ;;
  --check) ;;
  '') if [[ ! -t 1 ]]; then issue; exit 0; fi ;;
  *) printf 'Usage: pair.command [--check | --text]\n' >&2; exit 2 ;;
esac

here="$(cd "$(dirname "$0")" && pwd -P)"
scratch="$(mktemp -d "${TMPDIR:-/tmp}/tvhub-qr.XXXXXXXX")"
tidy() {
  /bin/rm -f "$scratch/show"
  /bin/rmdir "$scratch"
}
trap tidy EXIT
trap 'exit 1' HUP INT TERM
/usr/bin/swiftc -o "$scratch/show" "$here/Companion/PairQR.swift"
if [[ "$*" == --check ]]; then
  "$scratch/show" --check
else
  printf 'Opening a private TV Hub QR. This replaces any unused code and closes in ten minutes.\n'
  if ! issue | "$scratch/show"; then
    printf 'Could not open the QR. Check Tailscale and the Mini. For manual pairing run pair.command --text.\n' >&2
    exit 1
  fi
fi
