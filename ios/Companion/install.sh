#!/bin/bash
# Run from the companion directory on the Mini, as the owner of the TV cache.
set -euo pipefail
umask 077
cd "$(dirname "$0")"
base="$(pwd -P)"
label=me.jaack.tvhub.mobile
plist="$HOME/Library/LaunchAgents/$label.plist"
domain="gui/$(id -u)"
python=/opt/homebrew/bin/python3
test -x "$python"
test -r catalogue.py
test -r living_room.py
test -r youtube.py
test ! -e "$plist"
test ! -e owner.json
test -f "$HOME/Library/Application Support/Letto/lan-cache.json"
before="$(mktemp)"
trap 'rm -f "$before"' EXIT
tailscale serve status --json > "$before"
"$python" - "$before" <<'PY'
import json,socket,sys
assert "10443" not in json.load(open(sys.argv[1])).get("TCP",{}), "Serve port in use"
with socket.socket() as sock:
    sock.bind(("127.0.0.1",19189))
PY
tailscale status --json | "$python" mobile.py configure
mkdir -p "$HOME/Library/LaunchAgents"
"$python" - "$base" "$label" "$plist" <<'PY'
import plistlib,sys
base,label,path=sys.argv[1:]
with open(path,"xb") as f:
    plistlib.dump(dict(Label=label,ProgramArguments=[sys.executable,base+"/mobile.py","serve"],
                       RunAtLoad=True,KeepAlive=True,ThrottleInterval=20,Umask=63),f)
PY
plutil -lint "$plist" >/dev/null
launchctl bootstrap "$domain" "$plist"
for attempt in {1..15}; do
    status="$(curl -s -o /dev/null -w '%{http_code}' http://127.0.0.1:19189/v1/library || true)"
    [ "$status" = 403 ] && break
    sleep 1
done
test "$status" = 403
tailscale serve --bg --yes --https=10443 http://127.0.0.1:19189 >/dev/null
tailscale serve status --json | "$python" -c '
import json,sys
old=json.load(open(sys.argv[1]))
new=json.load(sys.stdin)
assert new["TCP"].pop("10443")=={"HTTPS":True}
key=next(k for k in new["Web"] if k.endswith(":10443"))
assert new["Web"].pop(key)["Handlers"]["/"]["Proxy"].rstrip("/")== "http://127.0.0.1:19189"
assert not new.get("AllowFunnel",{}).get(key)
assert new==old, "Other Serve settings changed"
print("Mobile HTTPS listener enabled. Existing configuration unchanged.")
' "$before"
