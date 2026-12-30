#!/usr/bin/env bash
set -euo pipefail
STAMP=$(date +%Y%m%d-%H%M)
DEST="$HOME/camp-mbp/app-backups/nightly-$STAMP"
mkdir -p "$DEST"
python3 -c "
import sqlite3
src = sqlite3.connect(\"$HOME/camp-mbp/world/camp.db\")
dst = sqlite3.connect(\"$DEST/camp.db\")
src.backup(dst)
dst.close(); src.close()
"
cp -a "$HOME/camp-mbp/world/memory_shelf.jsonl" "$DEST/" 2>/dev/null || true
# Prune local nightlies older than 14 days
find "$HOME/camp-mbp/app-backups" -maxdepth 1 -name "nightly-*" -mtime +14 -exec rm -rf {} +
# Also mirror to mba-server over Tailscale if key auth is configured
scp -q -o BatchMode=yes -o ConnectTimeout=5 -r "$DEST" mba-server:/srv/mba-data/camp/backups/mbp-nightly/ 2>/dev/null || true
