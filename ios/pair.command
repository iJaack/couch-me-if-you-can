#!/bin/bash
set -euo pipefail
umask 077

issue() {
  ssh mac-mini 'set -e
cd "$HOME/Library/Application Support/TV Hub Mobile"
tailscale status --json | /opt/homebrew/bin/python3 -c "import json,sys; print(\"TV Hub address    https://\"+json.load(sys.stdin)[\"Self\"][\"DNSName\"].rstrip(\".\")+\":10443\")"
printf "One-time code     "
/opt/homebrew/bin/python3 mobile.py issue
echo "Open TV Hub with Tailscale connected. Enter this code within 10 minutes."'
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
