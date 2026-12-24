#!/bin/sh
# Local.xcconfig is ignored by git, so a fresh checkout has no Mini address. The app
# then falls back to ordinary DNS and reports "Mini unavailable" on phones that cannot
# resolve the Tailscale name. Stop the archive instead of shipping that build.
[ "${ACTION:-}" = install ] || exit 0
[ "${TVHUB_ORDINARY_DNS:-}" = YES ] && exit 0
if [ -z "${TVHUB_DIRECT_HOST:-}" ] || [ -z "${TVHUB_DIRECT_ADDRESS:-}" ]; then
  echo "error: TVHUB_DIRECT_HOST and TVHUB_DIRECT_ADDRESS are empty. Add ios/Config/Local.xcconfig, or set TVHUB_ORDINARY_DNS = YES there to archive without a direct route."
  exit 1
fi
