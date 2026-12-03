#!/usr/bin/env bash
# Nightly copy of camp.db (chapel, dreams, batons...) to both Shed drives.
# Uses SQLite online backup, so it is safe while the camp is running.
set -euo pipefail
SRC="$HOME/camp-mbp/world/camp.db"
STAMP="$(date +%F)"
KEEP_DAYS=60
TMP="$(mktemp /tmp/camp-backup.XXXXXX.db)"
trap "rm -f $TMP" EXIT
sqlite3 "$SRC" ".backup $TMP"
[ "$(sqlite3 "$TMP" "PRAGMA integrity_check;")" = "ok" ] || { echo "integrity check failed"; exit 1; }
NICHES="$(sqlite3 "$TMP" "SELECT count(*) FROM niches;" 2>/dev/null || echo ?)"
ok=0
for BAY in /shed/bay-a /shed/bay-b; do
  if mountpoint -q "$BAY"; then
    DEST="$BAY/backups/nightly"; mkdir -p "$DEST"
    cp "$TMP" "$DEST/camp-$STAMP.db.part" && mv "$DEST/camp-$STAMP.db.part" "$DEST/camp-$STAMP.db"
    find "$DEST" -name "camp-*.db" -mtime +$KEEP_DAYS -delete
    ok=$((ok+1)); echo "$(date -Is) $BAY ok niches=$NICHES" >> "$DEST/backup.log"
  else
    echo "$(date -Is) $BAY not mounted, skipped"
  fi
done
[ "$ok" -gt 0 ] || { echo "no Shed bay mounted"; exit 1; }
echo "backed up to $ok bay(s), niches=$NICHES"
