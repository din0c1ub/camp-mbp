#!/usr/bin/env bash
# Round 8 (Round 37, owner 2026-12-11 "yes, go for all in your recommended order. Just queue up the MBP-Server with
# interesting throttle tests to give Qwen 4 a fighting chance"). Qwen4-35B-A3B UD-IQ3_XXS on the 2015 MBP.
# Order: library entry 1 (saved 32k + notes) -> entry 2 (read Memoirs, 32k + notes) -> switching routed by notes ->
# harder questions three ways -> 10-turn conversation -> 64k reuse -> speculative decoding (ngram, MTP) -> threads 2/3/4.
# Pacing: before every step, wait for the SNL job, load < 1.5 and CPU package < 50 C (max 20 min); thermal log all run.
# Resumable: ~/moe-exp/.done8/<step>. Progress: ~/moe-exp/STATUS. Step code: ~/moe-exp/steps8.py
#   systemd-run --user --unit=moe-exp8 --collect -p Nice=19 -p IOSchedulingClass=idle bash ~/moe-exp/run8.sh
set -uo pipefail
EXP="$HOME/moe-exp"
SERVER="$HOME/llama.cpp-qwen4/build/bin/llama-server"
MODEL="$EXP/models/qwen4/Qwen4-35B-A3B-UD-IQ3_XXS-00001-of-00002.gguf"
PORT=8099; MIN_AVAIL_MB=500; MAX_SWAP_GROWTH_MB=1536; QUIET_PATTERN="b223_heads.py|snl-pilot"
cd "$EXP"; mkdir -p .done8 logs8
LOG="$EXP/logs8/run.log"
status() { echo "$(date -Is) $*" | tee -a "$LOG"; echo "$(date -Is) [round 8] $*" > "$EXP/STATUS"; }
is_done() { [ -e "$EXP/.done8/$1" ]; }
avail_mb() { awk '/MemAvailable/ {print int($2/1024)}' /proc/meminfo; }
swap_mb() { awk '/SwapTotal/ {t=$2} /SwapFree/ {f=$2} END {print int((t-f)/1024)}' /proc/meminfo; }
pkg_temp() { for d in /sys/class/hwmon/hwmon*; do for f in "$d"/temp*_label; do grep -q Package "$f" 2>/dev/null && { echo $(( $(cat "${f%_label}_input") / 1000 )); return; }; done; done; echo 0; }
SRV_PID=""; GUARD_PID=""; THERM_PID=""
cleanup() { kill $GUARD_PID 2>/dev/null; [ -n "$SRV_PID" ] && kill -9 "$SRV_PID" 2>/dev/null; true; }
trap 'cleanup; kill $THERM_PID 2>/dev/null' EXIT
# thermal log for the whole run: time, package C, mean MHz, load, swap MB
( while true; do echo "$(date -Is),$(pkg_temp),$(awk '/MHz/ {s+=$4; n++} END {printf "%d", s/n}' /proc/cpuinfo),$(cut -d' ' -f1 /proc/loadavg),$(swap_mb)" >> logs8/thermal.csv; sleep 30; done ) & THERM_PID=$!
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
  rm -f logs8/GUARD_TRIPPED; local swap0; swap0=$(swap_mb)
  "$SERVER" -m "$MODEL" --host 127.0.0.1 --port $PORT -t "$thr" -c "$ctx" -np 1 -b 512 -ub 512 -fa on \
      -ctk q8_0 -ctv q8_0 --no-webui --slot-save-path "$EXP/kv5/" "${EXTRA[@]}" "$@" > "logs8/${label}_server.log" 2>&1 &
  SRV_PID=$!
  ( while kill -0 "$SRV_PID" 2>/dev/null; do
      if [ "$(avail_mb)" -lt $MIN_AVAIL_MB ] || [ $(( $(swap_mb) - swap0 )) -gt $MAX_SWAP_GROWTH_MB ]; then
        echo "$(date -Is) guard: MemAvailable $(avail_mb) MB, swap +$(( $(swap_mb) - swap0 )) MB, killing the model" >> "$LOG"
        kill -9 "$SRV_PID"; touch logs8/GUARD_TRIPPED; break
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
    cleanup; echo "{\"failed\": \"model did not load with: $*\"}" > "logs8/${name}_result.json"
    tail -5 "logs8/${name}_server.log" >> "$LOG"; status "$name: model did not load"
    [ "$req" = 1 ] && exit 1; touch ".done8/$name"; return 0
  fi
  python3 -I "$EXP/steps8.py" "$name" >> "$LOG" 2>&1; local rc=$?
  stop_server
  if [ -e logs8/GUARD_TRIPPED ] || [ $rc -ne 0 ]; then
    status "$name: FAILED (guard=$([ -e logs8/GUARD_TRIPPED ] && echo yes || echo no), rc=$rc)"
    [ "$req" = 1 ] && exit 1
  fi
  touch ".done8/$name"; status "$name: done (end $(pkg_temp) C)"
}

# owner 2026-12-11 14:09 "yeah, go for it": conversation with capped checkpoints, MTP on a fresh prompt, 3 vs 4 threads repeated
step C1b 36864 4 0 "10-turn conversation again, checkpoints capped at 3" --ctx-checkpoints 3
step F_none 8192 4 0 "fresh ~2k-token prompt, no speculative decoding"
step F_mtp  8192 4 0 "fresh ~2k-token prompt, MTP speculative decoding" --spec-type draft-mtp
step F_mtp4 8192 4 0 "fresh prompt, MTP drafting up to 4 tokens" --spec-type draft-mtp --spec-draft-n-max 4
for rep in 1 2 3; do
  step R_t3_$rep 36864 3 0 "threads 3, repeat $rep" --ctx-checkpoints 3
  step R_t4_$rep 36864 4 0 "threads 4, repeat $rep" --ctx-checkpoints 3
done
status "summary: writing RESULT8.md"
python3 -I - <<'PY'
import json, pathlib, statistics as st
L = pathlib.Path.home() / "moe-exp" / "logs8"
def j(n):
    for f in (f"{n}_result.json", f"{n}.json"):
        p = L / f
        if p.exists(): return json.loads(p.read_text())
    return {"missing": n}
o = ["# Result, round 8: capped checkpoints, MTP on a fresh prompt, threads 3 vs 4 (Qwen4-35B-A3B, 2015 MBP)", "",
     "## Conversation, --ctx-checkpoints 3", "", "| Turn | New tokens | Wall s | Save s | Swap MB | Temp C | Correct |", "|---|---|---|---|---|---|---|"]
c = j("C1b")
for r in (c if isinstance(c, list) else []):
    o.append(f"| {r['turn']} | {r.get('new_tokens_read')} | {r.get('wall_s')} | {r['save'][0]} | {r.get('swap_mb')} | {r.get('temp_c')} | {r['correct']} |")
if not isinstance(c, list): o.append(f"| not finished: {c} | | | | | | |")
o += ["", "## Writing speed on a fresh prompt", "", "| Run | Read tok/s | Write tok/s | Drafted / accepted | Wall s | Quote ok |", "|---|---|---|---|---|---|"]
for n in ("F_none", "F_mtp", "F_mtp4"):
    r = j(n)
    if "gen_tok_s" not in r: o.append(f"| {n} | {r} | | | | |"); continue
    o.append(f"| {n} | {r['read_tok_s']:.2f} | {r['gen_tok_s']:.2f} | {r.get('draft_n')} / {r.get('draft_accepted')} | {r['wall_s']} | {r['has_the_woman']} |")
o += ["", "## Threads, 3 repeats each (restored saved reading, ~120-token answer)", ""]
for t in ("t3", "t4"):
    v = [j(f"R_{t}_{i}").get("gen_tok_s") for i in (1, 2, 3)]; v = [x for x in v if x]
    temps = [j(f"R_{t}_{i}").get("temp_c") for i in (1, 2, 3)]
    o.append(f"- -{t}: writing " + ", ".join(f"{x:.2f}" for x in v) + (f" tok/s (mean {st.mean(v):.2f})" if v else " (no runs)") + f"; end temps {temps}")
(L.parent / "RESULT8.md").write_text("\n".join(o) + "\n"); print("\n".join(o))
PY
touch .done8/summary
status "DONE: see ~/moe-exp/RESULT8.md (score it against prediction8.md)"
