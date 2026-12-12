#!/usr/bin/env bash
# Round 10 (Round 39, owner 2026-12-11 "yes, go for all in your recommended order. Just queue up the MBP-Server with
# interesting throttle tests to give Qwen 4 a fighting chance"). Qwen4-35B-A3B UD-IQ3_XXS on the 2015 MBP.
# Order: library entry 1 (saved 32k + notes) -> entry 2 (read Memoirs, 32k + notes) -> switching routed by notes ->
# harder questions three ways -> 10-turn conversation -> 64k reuse -> speculative decoding (ngram, MTP) -> threads 2/3/4.
# Pacing: before every step, wait for the SNL job, load < 1.5 and CPU package < 50 C (max 20 min); thermal log all run.
# Resumable: ~/moe-exp/.done11/<step>. Progress: ~/moe-exp/STATUS. Step code: ~/moe-exp/steps11.py
#   systemd-run --user --unit=moe-exp11 --collect -p Nice=19 -p IOSchedulingClass=idle bash ~/moe-exp/run11.sh
set -uo pipefail
EXP="$HOME/moe-exp"
SERVER="$HOME/llama.cpp-qwen4/build/bin/llama-server"
MODEL="$EXP/models/qwen4/Qwen4-35B-A3B-UD-IQ3_XXS-00001-of-00002.gguf"
PORT=8099; MIN_AVAIL_MB=500; MAX_SWAP_GROWTH_MB=1536; QUIET_PATTERN="b223_heads.py|snl-pilot"
cd "$EXP"; mkdir -p .done11 logs11
LOG="$EXP/logs11/run.log"
status() { echo "$(date -Is) $*" | tee -a "$LOG"; echo "$(date -Is) [round 11] $*" > "$EXP/STATUS"; }
is_done() { [ -e "$EXP/.done11/$1" ]; }
avail_mb() { awk '/MemAvailable/ {print int($2/1024)}' /proc/meminfo; }
swap_mb() { awk '/SwapTotal/ {t=$2} /SwapFree/ {f=$2} END {print int((t-f)/1024)}' /proc/meminfo; }
pkg_temp() { for d in /sys/class/hwmon/hwmon*; do for f in "$d"/temp*_label; do grep -q Package "$f" 2>/dev/null && { echo $(( $(cat "${f%_label}_input") / 1000 )); return; }; done; done; echo 0; }
SRV_PID=""; GUARD_PID=""; THERM_PID=""
cleanup() { kill $GUARD_PID 2>/dev/null; [ -n "$SRV_PID" ] && kill -9 "$SRV_PID" 2>/dev/null; true; }
trap 'cleanup; kill $THERM_PID 2>/dev/null' EXIT
# thermal log for the whole run: time, package C, mean MHz, load, swap MB
( while true; do echo "$(date -Is),$(pkg_temp),$(awk '/MHz/ {s+=$4; n++} END {printf "%d", s/n}' /proc/cpuinfo),$(cut -d' ' -f1 /proc/loadavg),$(swap_mb)" >> logs11/thermal.csv; sleep 30; done ) & THERM_PID=$!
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
  rm -f logs11/GUARD_TRIPPED; local swap0; swap0=$(swap_mb)
  "$SERVER" -m "${STEP_MODEL:-$MODEL}" --host 127.0.0.1 --port $PORT -t "$thr" -c "$ctx" -np 1 -b 512 -ub 512 -fa on \
      -ctk q8_0 -ctv q8_0 --no-webui --slot-save-path "$EXP/kv5/" "${EXTRA[@]}" "$@" > "logs11/${label}_server.log" 2>&1 &
  SRV_PID=$!
  ( while kill -0 "$SRV_PID" 2>/dev/null; do
      if [ "$(avail_mb)" -lt $MIN_AVAIL_MB ] || [ $(( $(swap_mb) - swap0 )) -gt $MAX_SWAP_GROWTH_MB ]; then
        echo "$(date -Is) guard: MemAvailable $(avail_mb) MB, swap +$(( $(swap_mb) - swap0 )) MB, killing the model" >> "$LOG"
        kill -9 "$SRV_PID"; touch logs11/GUARD_TRIPPED; break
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
    cleanup; echo "{\"failed\": \"model did not load with: $*\"}" > "logs11/${name}_result.json"
    tail -5 "logs11/${name}_server.log" >> "$LOG"; status "$name: model did not load"
    [ "$req" = 1 ] && exit 1; touch ".done11/$name"; return 0
  fi
  python3 -I "$EXP/codebench.py" "$name" >> "$LOG" 2>&1; local rc=$?
  stop_server
  if [ -e logs11/GUARD_TRIPPED ] || [ $rc -ne 0 ]; then
    status "$name: FAILED (guard=$([ -e logs11/GUARD_TRIPPED ] && echo yes || echo no), rc=$rc)"
    [ "$req" = 1 ] && exit 1
  fi
  touch ".done11/$name"; status "$name: done (end $(pkg_temp) C)"
}

# owner 2026-12-11 Round 40: a coding model "for itself, to improve its surroundings and work with me slowly"; all 3 kinds tried;
# MBP, taking turns with the reader. This round only measures: 7 small Python tasks with hidden tests, per model.
while systemctl --user is-active --quiet moe-exp10; do status "waiting for round 10 (GSQ tests) to finish"; sleep 120; done
dl() {   # repo  path-in-repo  dest
  local repo=$1 path=$2 dest=$3 f; f=$(basename "$path")
  [ -s "$dest/$f" ] && return 0; mkdir -p "$dest"
  read -r SHA SIZE < <(curl -sL -m 60 "https://huggingface.co/api/models/$repo/tree/main/$(dirname "$path" | sed 's#^\.$##')" | python3 -c "
import json,sys
for x in json.load(sys.stdin):
    if x['path'].endswith('$f'): print((x.get('lfs') or {}).get('oid',''), x.get('size',0))")
  [ -n "${SHA:-}" ] || { status "FAILED download: no checksum for $f"; exit 1; }
  for attempt in 1 2 3 4 5 6; do
    have=$(stat -c %s "$dest/$f.part" 2>/dev/null || echo 0); [ "$have" = "$SIZE" ] && break
    status "download: $f attempt $attempt, $((have/1048576)) of $((SIZE/1048576)) MB"
    curl -L -sS --fail --retry 5 --retry-delay 20 -C - -o "$dest/$f.part" "https://huggingface.co/$repo/resolve/main/$path" >> "$LOG" 2>&1; sleep 5
  done
  [ "$(stat -c %s "$dest/$f.part")" = "$SIZE" ] && [ "$(sha256sum "$dest/$f.part" | cut -d' ' -f1)" = "$SHA" ] \
    || { status "FAILED download: $f size or checksum wrong"; exit 1; }
  mv "$dest/$f.part" "$dest/$f"
}
if ! is_done D_coders; then
  dl unsloth/Qwen3-Coder-30B-A3B-Instruct-GGUF Qwen3-Coder-30B-A3B-Instruct-UD-IQ3_XXS.gguf "$EXP/models/qwen3coder"
  dl unsloth/Qwen3.5-4B-GGUF Qwen3.5-4B-UD-Q4_K_XL.gguf "$EXP/models/qwen35-4b"
  touch .done11/D_coders
fi
STEP_MODEL="$EXP/models/qwen4gsq/Qwen4-35B-A3B-GSQ-RCO-IQ3_XXS-00001-of-00002.gguf"
step C_qwen4_gsq 8192 3 0 "coding check: Qwen4-35B-A3B GSQ IQ3_XXS (7 tasks)"
STEP_MODEL="$EXP/models/qwen3coder/Qwen3-Coder-30B-A3B-Instruct-UD-IQ3_XXS.gguf"
step C_qwen3_coder 8192 3 0 "coding check: Qwen3-Coder-30B-A3B UD-IQ3_XXS (7 tasks)"
STEP_MODEL="$EXP/models/qwen35-4b/Qwen3.5-4B-UD-Q4_K_XL.gguf"
step C_qwen35_4b 8192 3 0 "coding check: Qwen3.5-4B UD-Q4_K_XL (7 tasks)"
status "summary: writing RESULT11.md"
python3 -I - <<'PY'
import json, pathlib
L = pathlib.Path.home() / "moe-exp" / "logs11"
o = ["# Result, round 11: coding check (7 small Python tasks with hidden tests), MBP, turbo on, 3 threads", "",
     "| Model | Passed | Total time | Mean write tok/s | Failed tasks |", "|---|---|---|---|---|"]
for n in ("C_qwen4_gsq", "C_qwen3_coder", "C_qwen35_4b"):
    p = L / f"{n}_result.json"
    if not p.exists(): o.append(f"| {n} | not run | | | |"); continue
    r = json.loads(p.read_text()); sp = [t["gen_tok_s"] for t in r["tasks"] if t.get("gen_tok_s")]
    o.append(f"| {n} | {r['passed']}/{r['of']} | {r['total_wall_s']//60} min | {sum(sp)/len(sp):.2f} | {', '.join(t['task'] for t in r['tasks'] if not t['passed']) or '-'} |")
(L.parent / "RESULT11.md").write_text("\n".join(o) + "\n"); print("\n".join(o))
PY
touch .done11/summary
status "DONE: see ~/moe-exp/RESULT11.md (score it against prediction11.md)"
