#!/bin/zsh
# Round 28 Q3: off-site copy of the camp. Pulls the newest nightly camp.db copy (since Round 32, 2026-12-10, from
# mba-server disk, where the camp now runs) and uploads it to Google Drive. Missed runs (Mac asleep) run on wake.
set -euo pipefail
DIR="$HOME/camp-mac/offsite"; COPIES="$DIR/copies"; LOG="$DIR/offsite.log"
REMOTE="gdrive:03 AI & Code/Camp MBP backups"
mkdir -p "$COPIES"
log() { print -r -- "$(date '+%F %T') $*" >> "$LOG"; }
LATEST=$(/usr/bin/ssh -o BatchMode=yes -o ConnectTimeout=20 mba-server 'ls -1 /srv/mba-data/camp/backups/nightly/camp-*.db 2>/dev/null | tail -1') || { log "mba-server unreachable"; exit 1; }
[[ -n "$LATEST" ]] || { log "no nightly copy found"; exit 1; }
NAME="${LATEST:t}"
if [[ ! -f "$COPIES/$NAME" ]]; then
  /usr/bin/scp -q -o BatchMode=yes "mba-server:$LATEST" "$COPIES/$NAME.part"
  [[ "$(/usr/bin/sqlite3 "$COPIES/$NAME.part" 'PRAGMA integrity_check;')" == "ok" ]] || { log "$NAME failed integrity check"; exit 1; }
  mv "$COPIES/$NAME.part" "$COPIES/$NAME"
fi
/opt/homebrew/bin/rclone copy "$COPIES" "$REMOTE" --include "camp-*.db" --log-level ERROR
log "ok $NAME -> Drive ($(/usr/bin/sqlite3 "$COPIES/$NAME" 'SELECT COUNT(*) FROM niches;') niches)"
