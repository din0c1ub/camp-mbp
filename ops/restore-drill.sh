#!/usr/bin/env bash
# Restore drill: prove the newest nightly copy on each Shed drive can be restored.
# Copies it to a scratch file, opens it, runs an integrity check, and compares it
# with the live database. Read-only towards the live camp.db; never replaces it.
set -uo pipefail
LIVE="$HOME/camp-mbp/world/camp.db"
SHOWN="niches niche_items batons baton_replies"   # counts written to the log (copy/live), for the reader
fail=0; sums=""
for BAY in /shed/bay-a /shed/bay-b; do
  DEST="$BAY/backups/nightly"
  if ! mountpoint -q "$BAY"; then echo "$(date -Is) $BAY restore drill SKIPPED (not mounted)"; fail=1; continue; fi
  NEWEST="$(ls -1 "$DEST"/camp-*.db 2>/dev/null | sort | tail -1)"
  if [ -z "$NEWEST" ]; then echo "$(date -Is) $BAY restore drill FAIL no nightly copy" | tee -a "$DEST/backup.log"; fail=1; continue; fi
  TMP="$(mktemp /tmp/camp-drill.XXXXXX.db)"
  cp "$NEWEST" "$TMP"
  why=""
  [ "$(sqlite3 "$TMP" "PRAGMA integrity_check;" 2>&1)" = "ok" ] || why="integrity check failed"
  if [ -z "$why" ]; then
    missing="$(comm -13 <(sqlite3 "$TMP" "SELECT name FROM sqlite_master WHERE type='table' ORDER BY 1") \
                        <(sqlite3 "file:$LIVE?mode=ro" "SELECT name FROM sqlite_master WHERE type='table' ORDER BY 1") | tr '\n' ' ')"
    counts=""
    for T in $SHOWN; do
      b="$(sqlite3 "$TMP" "SELECT count(*) FROM $T" 2>/dev/null || echo -1)"
      l="$(sqlite3 "file:$LIVE?mode=ro" "SELECT count(*) FROM $T" 2>/dev/null || echo -1)"
      counts="$counts $T=$b/$l"
      if [ "$b" -lt 0 ]; then why="table $T cannot be read in the copy"; fi   # live may shrink (withdrawn replies), so no upper bound
    done
    [ "$(sqlite3 "$TMP" "SELECT count(*) FROM niches")" -gt 0 ] || why="no niches in the copy"
  fi
  sums="$sums $(sha256sum "$TMP" | cut -c1-16)"
  rm -f "$TMP"
  if [ -z "$why" ]; then
    echo "$(date -Is) $BAY restore drill PASS $(basename "$NEWEST") copy/live:$counts${missing:+ tables added since: $missing}" | tee -a "$DEST/backup.log"
  else
    echo "$(date -Is) $BAY restore drill FAIL $(basename "$NEWEST") $why" | tee -a "$DEST/backup.log"; fail=1
  fi
done
set -- $sums
if [ "$#" -eq 2 ] && [ "$1" != "$2" ]; then echo "$(date -Is) restore drill FAIL the two bays hold different copies"; fail=1; fi
exit $fail
