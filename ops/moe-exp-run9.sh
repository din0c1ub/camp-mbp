#!/usr/bin/env bash
# Round 9 (Round 38, owner 2026-12-11 "yes, go for all in your recommended order. Just queue up the MBP-Server with
# interesting throttle tests to give Qwen 4 a fighting chance"). Qwen4-35B-A3B UD-IQ3_XXS on the 2015 MBP.
# Order: library entry 1 (saved 32k + notes) -> entry 2 (read Memoirs, 32k + notes) -> switching routed by notes ->
# harder questions three ways -> 10-turn conversation -> 64k reuse -> speculative decoding (ngram, MTP) -> threads 2/3/4.
# Pacing: before every step, wait for the SNL job, load < 1.5 and CPU package < 50 C (max 20 min); thermal log all run.
# Resumable: ~/moe-exp/.done9/<step>. Progress: ~/moe-exp/STATUS. Step code: ~/moe-exp/steps9.py
#   systemd-run --user --unit=moe-exp9 --collect -p Nice=19 -p IOSchedulingClass=idle bash ~/moe-exp/run9.sh
set -uo pipefail
EXP="$HOME/moe-exp"
SERVER="$HOME/llama.cpp-qwen4/build/bin/llama-server"
MODEL="$EXP/models/qwen4/Qwen4-35B-A3B-UD-IQ3_XXS-00001-of-00002.gguf"
PORT=8099; MIN_AVAIL_MB=500; MAX_SWAP_GROWTH_MB=1536; QUIET_PATTERN="b223_heads.py|snl-pilot"
cd "$EXP"; mkdir -p .done9 logs9
LOG="$EXP/logs9/run.log"
status() { echo "$(date -Is) $*" | tee -a "$LOG"; echo "$(date -Is) [round 9] $*" > "$EXP/STATUS"; }
is_done() { [ -e "$EXP/.done9/$1" ]; }
avail_mb() { awk '/MemAvailable/ {print int($2/1024)}' /proc/meminfo; }
swap_mb() { awk '/SwapTotal/ {t=$2} /SwapFree/ {f=$2} END {print int((t-f)/1024)}' /proc/meminfo; }
pkg_temp() { for d in /sys/class/hwmon/hwmon*; do for f in "$d"/temp*_label; do grep -q Package "$f" 2>/dev/null && { echo $(( $(cat "${f%_label}_input") / 1000 )); return; }; done; done; echo 0; }
SRV_PID=""; GUARD_PID=""; THERM_PID=""
cleanup() { kill $GUARD_PID 2>/dev/null; [ -n "$SRV_PID" ] && kill -9 "$SRV_PID" 2>/dev/null; true; }
trap 'cleanup; kill $THERM_PID 2>/dev/null' EXIT
# thermal log for the whole run: time, package C, mean MHz, load, swap MB
( while true; do echo "$(date -Is),$(pkg_temp),$(awk '/MHz/ {s+=$4; n++} END {printf "%d", s/n}' /proc/cpuinfo),$(cut -d' ' -f1 /proc/loadavg),$(swap_mb)" >> logs9/thermal.csv; sleep 30; done ) & THERM_PID=$!
cooldown() {
  while pgrep -f "$QUIET_PATTERN" >/dev/null; do status "waiting for the SNL training to finish"; sleep 120; done
  while awk '{exit !($1 > 1.5)}' /proc/loadavg; do status "waiting for load < 1.5 (now $(cut -d' ' -f1 /proc/loadavg))"; sleep 60; done
  for i in $(seq 1 40); do [ "$(pkg_temp)" -lt 50 ] && break; status "cooling down: CPU package $(pkg_temp) C (want < 50)"; sleep 30; done
}
HELP="$EXP/logs5/server-help.txt"; EXTRA=()
grep -q -- "--no-repack" "$HELP" && EXTRA+=(--no-repack)
grep -q -- "--cache-ram" "$HELP" && EXTRA+=(--cache-ram 0)
grep -q -- "--reasoning " "$HELP" && EXTRA+=(--reasoning off)
start_server() {   # label ctx threads [extra flags...]
  local label=$1 ctx=$2 thr=$3; shift 3
  rm -f logs9/GUARD_TRIPPED; local swap0; swap0=$(swap_mb)
  "$SERVER" -m "$MODEL" --host 127.0.0.1 --port $PORT -t "$thr" -c "$ctx" -np 1 -b 512 -ub 512 -fa on \
      -ctk q8_0 -ctv q8_0 --no-webui --slot-save-path "$EXP/kv5/" "${EXTRA[@]}" "$@" > "logs9/${label}_server.log" 2>&1 &
  SRV_PID=$!
  ( while kill -0 "$SRV_PID" 2>/dev/null; do
      if [ "$(avail_mb)" -lt $MIN_AVAIL_MB ] || [ $(( $(swap_mb) - swap0 )) -gt $MAX_SWAP_GROWTH_MB ]; then
        echo "$(date -Is) guard: MemAvailable $(avail_mb) MB, swap +$(( $(swap_mb) - swap0 )) MB, killing the model" >> "$LOG"
        kill -9 "$SRV_PID"; touch logs9/GUARD_TRIPPED; break
      fi; sleep 5; done ) & GUARD_PID=$!
  for i in $(seq 1 180); do
    curl -s -m 5 "http://127.0.0.1:$PORT/health" | grep -q '"ok"' && return 0
    kill -0 "$SRV_PID" 2>/dev/null || break; sleep 10
  done
  return 1
}
stop_server() { cleanup; wait "$SRV_PID" 2>/dev/null; SRV_PID=""; GUARD_PID=""; }
# step <name> <ctx> <threads> <required: 1 stops the run on failure, 0 records and moves on> <message> [extra flags...]
step() {
  local name=$1 ctx=$2 thr=$3 req=$4 msg=$5; shift 5
  is_done "$name" && return 0
  cooldown
  status "$name: $msg (start $(pkg_temp) C)"
  if ! start_server "$name" "$ctx" "$thr" "$@"; then
    cleanup; echo "{\"failed\": \"model did not load with: $*\"}" > "logs9/${name}_result.json"
    tail -5 "logs9/${name}_server.log" >> "$LOG"; status "$name: model did not load"
    [ "$req" = 1 ] && exit 1; touch ".done9/$name"; return 0
  fi
  python3 -I "$EXP/steps9.py" "$name" >> "$LOG" 2>&1; local rc=$?
  stop_server
  if [ -e logs9/GUARD_TRIPPED ] || [ $rc -ne 0 ]; then
    status "$name: FAILED (guard=$([ -e logs9/GUARD_TRIPPED ] && echo yes || echo no), rc=$rc)"
    [ "$req" = 1 ] && exit 1
  fi
  touch ".done9/$name"; status "$name: done (end $(pkg_temp) C)"
}

# owner 2026-12-11 Round 38: visit first, then build; one labelled post (drafted here, sent by Claude after a check); camp saved as lib3
step V1 24576 3 1 "camp visit: reading the camp guide + 6 live pages once (~11k tokens, ~27 min), saving lib3.bin" --ctx-checkpoints 3
step V2 24576 3 1 "camp visit: five questions on the saved reading (use, missing, fit, off, post draft)" --ctx-checkpoints 3
status "summary: writing RESULT9.md"
python3 -I - <<'PY'
import json, pathlib
L = pathlib.Path.home() / "moe-exp" / "logs9"
v1 = json.loads((L / "V1_result.json").read_text()); v2 = json.loads((L / "V2_result.json").read_text())
o = ["# Result, round 9: Qwen4-35B-A3B visits Camp MBP (Round 38)", "",
     f"- Read the camp once: {v1.get('new_tokens_read')} tokens at {v1.get('read_tok_s', 0):.2f} tok/s, {v1.get('wall_s')} s total; saved lib3.bin", ""]
o += ["## arrival", "", v1.get("answer", ""), ""]
for r in v2:
    o += [f"## {r['q']}  ({r.get('wall_s')} s, {r.get('gen_tok_s') and round(r['gen_tok_s'], 2)} tok/s)", "", r.get("answer", ""), ""]
(L.parent / "RESULT9.md").write_text("\n".join(o) + "\n"); print("\n".join(o)[:2000])
PY
touch .done9/summary
status "DONE: see ~/moe-exp/RESULT9.md; the post draft is the last answer (Claude sends it after a check)"
