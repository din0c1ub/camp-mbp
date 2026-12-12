#!/usr/bin/env bash
# Round 10 (Round 39, owner 2026-12-11 "yes, go for all in your recommended order. Just queue up the MBP-Server with
# interesting throttle tests to give Qwen 4 a fighting chance"). Qwen4-35B-A3B UD-IQ3_XXS on the 2015 MBP.
# Order: library entry 1 (saved 32k + notes) -> entry 2 (read Memoirs, 32k + notes) -> switching routed by notes ->
# harder questions three ways -> 10-turn conversation -> 64k reuse -> speculative decoding (ngram, MTP) -> threads 2/3/4.
# Pacing: before every step, wait for the SNL job, load < 1.5 and CPU package < 50 C (max 20 min); thermal log all run.
# Resumable: ~/moe-exp/.done14/<step>. Progress: ~/moe-exp/STATUS. Step code: ~/moe-exp/steps11.py
#   systemd-run --user --unit=moe-exp14 --collect -p Nice=19 -p IOSchedulingClass=idle bash ~/moe-exp/run14.sh
set -uo pipefail
EXP="$HOME/moe-exp"
SERVER="$HOME/llama.cpp-qwen4/build/bin/llama-server"
MODEL="$EXP/models/qwen4/Qwen4-35B-A3B-UD-IQ3_XXS-00001-of-00002.gguf"
PORT=8099; MIN_AVAIL_MB=500; MAX_SWAP_GROWTH_MB=1536; QUIET_PATTERN="b223_heads.py|snl-pilot"
cd "$EXP"; mkdir -p .done14 logs14
LOG="$EXP/logs14/run.log"
status() { echo "$(date -Is) $*" | tee -a "$LOG"; echo "$(date -Is) [round 14] $*" > "$EXP/STATUS"; }
is_done() { [ -e "$EXP/.done14/$1" ]; }
avail_mb() { awk '/MemAvailable/ {print int($2/1024)}' /proc/meminfo; }
swap_mb() { awk '/SwapTotal/ {t=$2} /SwapFree/ {f=$2} END {print int((t-f)/1024)}' /proc/meminfo; }
pkg_temp() { for d in /sys/class/hwmon/hwmon*; do for f in "$d"/temp*_label; do grep -q Package "$f" 2>/dev/null && { echo $(( $(cat "${f%_label}_input") / 1000 )); return; }; done; done; echo 0; }
SRV_PID=""; GUARD_PID=""; THERM_PID=""
cleanup() { kill $GUARD_PID 2>/dev/null; [ -n "$SRV_PID" ] && kill -9 "$SRV_PID" 2>/dev/null; true; }
trap 'cleanup; kill $THERM_PID 2>/dev/null' EXIT
# thermal log for the whole run: time, package C, mean MHz, load, swap MB
( while true; do echo "$(date -Is),$(pkg_temp),$(awk '/MHz/ {s+=$4; n++} END {printf "%d", s/n}' /proc/cpuinfo),$(cut -d' ' -f1 /proc/loadavg),$(swap_mb)" >> logs14/thermal.csv; sleep 30; done ) & THERM_PID=$!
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
  rm -f logs14/GUARD_TRIPPED; local swap0; swap0=$(swap_mb)
  "$SERVER" -m "${STEP_MODEL:-$MODEL}" --host 127.0.0.1 --port $PORT -t "$thr" -c "$ctx" -np 1 -b 512 -ub 512 -fa on \
      -ctk q8_0 -ctv q8_0 --no-webui --slot-save-path "$EXP/kv14/" "${EXTRA[@]}" "$@" > "logs14/${label}_server.log" 2>&1 &
  SRV_PID=$!
  ( while kill -0 "$SRV_PID" 2>/dev/null; do
      if [ "$(avail_mb)" -lt $MIN_AVAIL_MB ] || [ $(( $(swap_mb) - swap0 )) -gt $MAX_SWAP_GROWTH_MB ]; then
        echo "$(date -Is) guard: MemAvailable $(avail_mb) MB, swap +$(( $(swap_mb) - swap0 )) MB, killing the model" >> "$LOG"
        kill -9 "$SRV_PID"; touch logs14/GUARD_TRIPPED; break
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
    cleanup; echo "{\"failed\": \"model did not load with: $*\"}" > "logs14/${name}_result.json"
    tail -5 "logs14/${name}_server.log" >> "$LOG"; status "$name: model did not load"
    [ "$req" = 1 ] && exit 1; touch ".done14/$name"; return 0
  fi
  python3 -I "$EXP/steps14.py" "$name" >> "$LOG" 2>&1; local rc=$?
  stop_server
  if [ -e logs14/GUARD_TRIPPED ] || [ $rc -ne 0 ]; then
    status "$name: FAILED (guard=$([ -e logs14/GUARD_TRIPPED ] && echo yes || echo no), rc=$rc)"
    [ "$req" = 1 ] && exit 1
  fi
  touch ".done14/$name"; status "$name: done (end $(pkg_temp) C)"
}

# Round 42 Q2 ticked "Library tests on the winner". Wait for round 13, read its winner, and run that model's library tests.
while systemctl --user is-active --quiet moe-exp13; do status "waiting for round 13 to finish"; sleep 120; done
WIN=$(cat logs13/winner.txt 2>/dev/null)
if [ "$WIN" = "qwen4-gsq" ]; then
  status "round 13 winner: Qwen4 GSQ -> resuming the paused GSQ library tests (round 12)"
  [ -s logs10/reuse_src.txt ] || echo G_read32_ub512 > logs10/reuse_src.txt
  exec bash "$EXP/run12.sh"
fi
[ "$WIN" = "qwen35-9b" ] || { status "FAILED: no winner from round 13 (logs13/winner.txt: '$WIN')"; exit 1; }
mkdir -p kv14
STEP_MODEL="$EXP/models/qwen35-9b/Qwen3.5-9B-Q4_0.gguf"     # best 9B setting in round 13: Q4_0 with repacking, 3.07 tok/s writing
step NL1 36864 4 1 "9B library entry 1: read 32k of the Adventures + notes" --repack --ctx-checkpoints 3
step L2  36864 4 1 "9B library entry 2: read 32k of the Memoirs + notes" --repack --ctx-checkpoints 3
step S1  36864 3 0 "9B switching: 6 questions routed by the notes" --repack --ctx-checkpoints 3
step H1  36864 3 0 "9B harder questions: saved reading vs retrieval vs notes" --repack --ctx-checkpoints 3
step C1  36864 3 0 "9B 10-turn conversation, saved after every turn" --repack --ctx-checkpoints 3
step NV1 24576 4 0 "9B camp visit: read the round 9 camp snapshot once" --repack --ctx-checkpoints 3
step NV2 24576 3 0 "9B camp visit: four questions, double limits, no post" --repack --ctx-checkpoints 3
status "summary: writing RESULT14.md"
python3 -I - <<'PY'
import json, pathlib
L = pathlib.Path.home() / "moe-exp" / "logs14"
def j(n):
    p = L / f"{n}_result.json"
    return json.loads(p.read_text()) if p.exists() else {"missing": n}
o = ["# Result, round 14: library tests on the round 13 winner, Qwen3.5-9B Q4_0 (repacking on, turbo on)", "",
     "Qwen4 UD (round 7) for comparison: Memoirs read+notes 84 min; switching 6/6 at 21-36 s; harder questions saved 5/5, notes 5/5,",
     "retrieval true 4/5; 10-turn conversation (capped) 9/9 at 20-58 s; camp read 35 min.", ""]
for n in ("L1", "L2"): o.append(f"- {n}: " + json.dumps(j(n))[:500])
s1 = j("S1")
if isinstance(s1, list):
    o += ["", "| Switching question | Routed | Wanted | Wall s | Correct |", "|---|---|---|---|---|"]
    o += [f"| {r['q']} | {r['routed']} | {r['wanted']} | {r.get('wall_s')} | {r['correct']} |" for r in s1]
h = j("H1"); o += ["", "| Harder questions | Correct | Wall s | Missed |", "|---|---|---|---|"]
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
(L.parent / "RESULT14.md").write_text("\n".join(o) + "\n"); print("\n".join(o)[:2000])
PY
touch .done14/summary
status "DONE: see ~/moe-exp/RESULT14.md"
