#!/usr/bin/env bash
# Round 10 (Round 39, owner 2026-12-11 "yes, go for all in your recommended order. Just queue up the MBP-Server with
# interesting throttle tests to give Qwen 4 a fighting chance"). Qwen4-35B-A3B UD-IQ3_XXS on the 2015 MBP.
# Order: library entry 1 (saved 32k + notes) -> entry 2 (read Memoirs, 32k + notes) -> switching routed by notes ->
# harder questions three ways -> 10-turn conversation -> 64k reuse -> speculative decoding (ngram, MTP) -> threads 2/3/4.
# Pacing: before every step, wait for the SNL job, load < 1.5 and CPU package < 50 C (max 20 min); thermal log all run.
# Resumable: ~/moe-exp/.done12/<step>. Progress: ~/moe-exp/STATUS. Step code: ~/moe-exp/steps11.py
#   systemd-run --user --unit=moe-exp12 --collect -p Nice=19 -p IOSchedulingClass=idle bash ~/moe-exp/run12.sh
set -uo pipefail
EXP="$HOME/moe-exp"
SERVER="$HOME/llama.cpp-qwen4/build/bin/llama-server"
MODEL="$EXP/models/qwen4/Qwen4-35B-A3B-UD-IQ3_XXS-00001-of-00002.gguf"
PORT=8099; MIN_AVAIL_MB=500; MAX_SWAP_GROWTH_MB=1536; QUIET_PATTERN="b223_heads.py|snl-pilot"
cd "$EXP"; mkdir -p .done12 logs12
LOG="$EXP/logs12/run.log"
status() { echo "$(date -Is) $*" | tee -a "$LOG"; echo "$(date -Is) [round 12] $*" > "$EXP/STATUS"; }
is_done() { [ -e "$EXP/.done12/$1" ]; }
avail_mb() { awk '/MemAvailable/ {print int($2/1024)}' /proc/meminfo; }
swap_mb() { awk '/SwapTotal/ {t=$2} /SwapFree/ {f=$2} END {print int((t-f)/1024)}' /proc/meminfo; }
pkg_temp() { for d in /sys/class/hwmon/hwmon*; do for f in "$d"/temp*_label; do grep -q Package "$f" 2>/dev/null && { echo $(( $(cat "${f%_label}_input") / 1000 )); return; }; done; done; echo 0; }
SRV_PID=""; GUARD_PID=""; THERM_PID=""
cleanup() { kill $GUARD_PID 2>/dev/null; [ -n "$SRV_PID" ] && kill -9 "$SRV_PID" 2>/dev/null; true; }
trap 'cleanup; kill $THERM_PID 2>/dev/null' EXIT
# thermal log for the whole run: time, package C, mean MHz, load, swap MB
( while true; do echo "$(date -Is),$(pkg_temp),$(awk '/MHz/ {s+=$4; n++} END {printf "%d", s/n}' /proc/cpuinfo),$(cut -d' ' -f1 /proc/loadavg),$(swap_mb)" >> logs12/thermal.csv; sleep 30; done ) & THERM_PID=$!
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
  rm -f logs12/GUARD_TRIPPED; local swap0; swap0=$(swap_mb)
  "$SERVER" -m "${STEP_MODEL:-$MODEL}" --host 127.0.0.1 --port $PORT -t "$thr" -c "$ctx" -np 1 -b 512 -ub 512 -fa on \
      -ctk q8_0 -ctv q8_0 --no-webui --slot-save-path "$EXP/kv12/" "${EXTRA[@]}" "$@" > "logs12/${label}_server.log" 2>&1 &
  SRV_PID=$!
  ( while kill -0 "$SRV_PID" 2>/dev/null; do
      if [ "$(avail_mb)" -lt $MIN_AVAIL_MB ] || [ $(( $(swap_mb) - swap0 )) -gt $MAX_SWAP_GROWTH_MB ]; then
        echo "$(date -Is) guard: MemAvailable $(avail_mb) MB, swap +$(( $(swap_mb) - swap0 )) MB, killing the model" >> "$LOG"
        kill -9 "$SRV_PID"; touch logs12/GUARD_TRIPPED; break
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
    cleanup; echo "{\"failed\": \"model did not load with: $*\"}" > "logs12/${name}_result.json"
    tail -5 "logs12/${name}_server.log" >> "$LOG"; status "$name: model did not load"
    [ "$req" = 1 ] && exit 1; touch ".done12/$name"; return 0
  fi
  python3 -I "$EXP/steps12.py" "$name" >> "$LOG" 2>&1; local rc=$?
  stop_server
  if [ -e logs12/GUARD_TRIPPED ] || [ $rc -ne 0 ]; then
    status "$name: FAILED (guard=$([ -e logs12/GUARD_TRIPPED ] && echo yes || echo no), rc=$rc)"
    [ "$req" = 1 ] && exit 1
  fi
  touch ".done12/$name"; status "$name: done (end $(pkg_temp) C)"
}

# owner 2026-12-11 16:13 "Okay, go for any other standing tests and I'll check in later tonight": rerun the library, harder-question,
# conversation and camp-visit tests on GSQ-RCO IQ3_XXS (all testing on GSQ since Round 39b). Turbo stays as round 10 left it (on).
while systemctl --user is-active --quiet moe-exp11; do status "waiting for round 11 (coding check) to finish"; sleep 120; done
mkdir -p kv12
SRC=$(cat logs10/reuse_src.txt 2>/dev/null)
[ -n "$SRC" ] && [ -s "kv5/gsq_$SRC.bin" ] || { status "FAILED: no saved GSQ 32k reading from round 10"; exit 1; }
[ -e kv12/gsq_src.bin ] || cp "kv5/gsq_$SRC.bin" kv12/gsq_src.bin
STEP_MODEL="$EXP/models/qwen4gsq/Qwen4-35B-A3B-GSQ-RCO-IQ3_XXS-00001-of-00002.gguf"
step GL1 36864 3 1 "GSQ library entry 1: saved 32k reading + notes" --ctx-checkpoints 3
step L2  36864 4 1 "GSQ library entry 2: read 32k of the Memoirs + notes" --ctx-checkpoints 3
step S1  36864 3 0 "GSQ switching: 6 questions routed by the notes" --ctx-checkpoints 3
step H1  36864 3 0 "GSQ harder questions: saved reading vs retrieval vs notes" --ctx-checkpoints 3
step C1  36864 3 0 "GSQ 10-turn conversation, saved after every turn" --ctx-checkpoints 3
step GV1 24576 4 0 "GSQ camp visit: read the round 9 camp snapshot once" --ctx-checkpoints 3
step GV2 24576 3 0 "GSQ camp visit: four questions, double the answer limits, no post" --ctx-checkpoints 3
status "summary: writing RESULT12.md"
python3 -I - <<'PY'
import json, pathlib
L = pathlib.Path.home() / "moe-exp" / "logs12"
def j(n):
    p = L / f"{n}_result.json"
    return json.loads(p.read_text()) if p.exists() else {"missing": n}
o = ["# Result, round 12: standing tests on GSQ-RCO IQ3_XXS (turbo on)", "",
     "UD (turbo off) results for comparison: notes turn 5.4 min; Memoirs read+notes 84 min; switching 6/6 at 21-36 s; harder questions",
     "saved 5/5 (186 s), notes 5/5 (217 s), retrieval true 4/5 (877 s); 10-turn conversation 9/9, 20-58 s per turn; camp read 35 min.", ""]
for n in ("L1", "L2"):
    o += [f"- {n}: " + json.dumps(j(n))[:600]]
s1 = j("S1")
if isinstance(s1, list):
    o += ["", "| Switching question | Routed | Wanted | Wall s | Correct |", "|---|---|---|---|---|"]
    o += [f"| {r['q']} | {r['routed']} | {r['wanted']} | {r.get('wall_s')} | {r['correct']} |" for r in s1]
h = j("H1")
o += ["", "| Harder questions | Correct | Wall s | Missed |", "|---|---|---|---|"]
for k in ("saved_reading", "retrieval", "notes_only"):
    r = h.get(k, {})
    if "score" in r: o.append(f"| {k} | {r['correct']}/5 | {r.get('wall_s')} | {', '.join(a for a, x in r['score'].items() if not x) or '-'} |")
c = j("C1")
if isinstance(c, list):
    o += ["", f"10-turn conversation: {sum(1 for r in c if r['correct'])}/{sum(1 for r in c if r['correct'] is not None)} correct, "
          f"{min(r.get('wall_s', 0) for r in c)}-{max(r.get('wall_s', 0) for r in c)} s per turn, swap {min(r.get('swap_mb', 0) for r in c)}-{max(r.get('swap_mb', 0) for r in c)} MB"]
v1 = j("V1"); v2 = j("V2")
o += ["", f"Camp read: {v1.get('new_tokens_read')} tokens at {v1.get('read_tok_s')} tok/s, {v1.get('wall_s')} s", ""]
for r in (v2 if isinstance(v2, list) else []):
    o += [f"## camp: {r['q']} ({r.get('wall_s')} s, {r.get('gen_tokens')} tokens)", "", r.get("answer", ""), ""]
(L.parent / "RESULT12.md").write_text("\n".join(o) + "\n"); print("\n".join(o)[:2000])
PY
touch .done12/summary
status "DONE: see ~/moe-exp/RESULT12.md (score it against prediction12.md)"
