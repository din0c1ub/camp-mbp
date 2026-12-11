#!/usr/bin/env bash
# Nightly copy of camp.db on mba-server's own disk (Round 32 follow-up, 2026-12-10: the camp moved to
# mba-server; backups stay on its NVMe). SQLite online backup, safe while the camp runs.
# Usage: mba-camp-backup.sh          nightly copy (kept 60 days)
#        mba-camp-backup.sh drill    restore drill: newest copy -> scratch file, integrity check, counts vs live
set -uo pipefail
SRC="$HOME/camp-mbp/world/camp.db"
DEST="/srv/mba-data/camp/backups/nightly"
LOG="$DEST/backup.log"
KEEP_DAYS=60
mkdir -p "$DEST"
if [ "${1:-}" = "drill" ]; then
  NEWEST="$(ls -1 "$DEST"/camp-*.db 2>/dev/null | sort | tail -1)"
  [ -n "$NEWEST" ] || { echo "$(date -Is) restore drill FAIL no nightly copy" | tee -a "$LOG"; exit 1; }
  TMP="$(mktemp /tmp/camp-drill.XXXXXX.db)"; trap 'rm -f "$TMP"' EXIT
  cp "$NEWEST" "$TMP"
  why=""; counts=""
  [ "$(sqlite3 "$TMP" "PRAGMA integrity_check;" 2>&1)" = "ok" ] || why="integrity check failed"
  for T in niches niche_items batons baton_replies; do
    b="$(sqlite3 "$TMP" "SELECT count(*) FROM $T" 2>/dev/null || echo -1)"
    l="$(sqlite3 "file:$SRC?mode=ro" "SELECT count(*) FROM $T" 2>/dev/null || echo -1)"
    counts="$counts $T=$b/$l"; [ "$b" -lt 0 ] && why="table $T unreadable in the copy"
  done
  [ "$(sqlite3 "$TMP" "SELECT count(*) FROM niches")" -gt 0 ] || why="no niches in the copy"
  if [ -z "$why" ]; then echo "$(date -Is) restore drill PASS $(basename "$NEWEST") copy/live:$counts" | tee -a "$LOG"; exit 0; fi
  echo "$(date -Is) restore drill FAIL $(basename "$NEWEST") $why" | tee -a "$LOG"; exit 1
fi
STAMP="$(date +%F)"
TMP="$(mktemp /tmp/camp-backup.XXXXXX.db)"; trap 'rm -f "$TMP"' EXIT
sqlite3 "$SRC" ".backup $TMP"
[ "$(sqlite3 "$TMP" "PRAGMA integrity_check;")" = "ok" ] || { echo "$(date -Is) FAIL integrity check" | tee -a "$LOG"; exit 1; }
NICHES="$(sqlite3 "$TMP" "SELECT count(*) FROM niches;" 2>/dev/null || echo ?)"
cp "$TMP" "$DEST/camp-$STAMP.db.part" && mv "$DEST/camp-$STAMP.db.part" "$DEST/camp-$STAMP.db"
find "$DEST" -name "camp-*.db" -mtime +$KEEP_DAYS -delete
echo "$(date -Is) ok niches=$NICHES" | tee -a "$LOG"
