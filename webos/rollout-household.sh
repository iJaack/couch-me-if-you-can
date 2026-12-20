#!/bin/bash
set -euo pipefail

if (( $# < 3 )); then
  echo "Usage: $0 TV_SSH_ALIAS CANDIDATE_APPINFO GUARDED_INSTALLER [ARGS...]" >&2
  exit 2
fi
target=$1
manifest=$2
shift 2
receiver_update="$(dirname "$0")/register-feed-version.js"

# Use the manifest extracted from the same verified IPK the installer will use.
candidate=$(node - "$manifest" <<'JS'
const fs = require('fs');
const crypto = require('crypto');
const raw = fs.readFileSync(process.argv[2]);
const manifest = JSON.parse(raw);
if (manifest.id !== 'com.gathin.tvhome' || typeof manifest.version !== 'string' ||
    !/^\d+\.\d+\.\d+$/.test(manifest.version)) {
  throw new Error('Expected a household launcher manifest with a release version');
}
console.log(manifest.version + ' ' + crypto.createHash('sha256').update(raw).digest('hex'));
JS
)
read -r version digest <<< "$candidate"

register() {
  ssh -o BatchMode=yes -o StrictHostKeyChecking=yes -- "$target" \
    "node - '$1' '$version' '$digest'" < "$receiver_update"
}

register check
"$@"
register apply
