#!/usr/bin/env bash
# Daily loot watch (forever-loot.timer): latest WoWSims release, current Armory gear, then sim whatever
# items are new since the last run, post upgrades to the webhook in ~/.config/forever-sim/notify.env if one is set,
# and rebuild the cheat sheet page.
set -euo pipefail
here="$(cd "$(dirname "$0")" && pwd)"
python3 "$here/forever_sim.py" setup
python3 "$here/forever_sim.py" fetch --page || echo "Armory fetch failed; using the last saved gear" >&2
python3 "$here/loot_scan.py" --new --notify
# Rebuild the cheat sheet page with the day's finds. Set FOREVER_PAGE_OUT to write it where a web server serves it.
python3 "$here/../cheatsheet/build_page.py"
if [ -n "${FOREVER_PAGE_OUT:-}" ]; then
  cp "$here/../cheatsheet/sub-cheatsheet.html" "$FOREVER_PAGE_OUT.tmp" && mv "$FOREVER_PAGE_OUT.tmp" "$FOREVER_PAGE_OUT"
fi
