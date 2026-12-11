#!/usr/bin/env bash
# Round 7 (Round 36, owner 2026-12-11 "yes, go for all in your recommended order. Just queue up the MBP-Server with
# interesting throttle tests to give Qwen 4 a fighting chance"). Qwen4-35B-A3B UD-IQ3_XXS on the 2015 MBP.
# Order: library entry 1 (saved 32k + notes) -> entry 2 (read Memoirs, 32k + notes) -> switching routed by notes ->
# harder questions three ways -> 10-turn conversation -> 64k reuse -> speculative decoding (ngram, MTP) -> threads 2/3/4.
# Pacing: before every step, wait for the SNL job, load < 1.5 and CPU package < 50 C (max 20 min); thermal log all run.
# Resumable: ~/moe-exp/.done7/<step>. Progress: ~/moe-exp/STATUS. Step code: ~/moe-exp/steps7.py
#   systemd-run --user --unit=moe-exp7 --collect -p Nice=19 -p IOSchedulingClass=idle bash ~/moe-exp/run7.sh
set -uo pipefail
EXP="$HOME/moe-exp"
SERVER="$HOME/llama.cpp-qwen4/build/bin/llama-server"
MODEL="$EXP/models/qwen4/Qwen4-35B-A3B-UD-IQ3_XXS-00001-of-00002.gguf"
PORT=8099; MIN_AVAIL_MB=500; MAX_SWAP_GROWTH_MB=1536; QUIET_PATTERN="b223_heads.py|snl-pilot"
cd "$EXP"; mkdir -p .done7 logs7
LOG="$EXP/logs7/run.log"
status() { echo "$(date -Is) $*" | tee -a "$LOG"; echo "$(date -Is) [round 7] $*" > "$EXP/STATUS"; }
is_done() { [ -e "$EXP/.done7/$1" ]; }
avail_mb() { awk '/MemAvailable/ {print int($2/1024)}' /proc/meminfo; }
swap_mb() { awk '/SwapTotal/ {t=$2} /SwapFree/ {f=$2} END {print int((t-f)/1024)}' /proc/meminfo; }
pkg_temp() { for d in /sys/class/hwmon/hwmon*; do for f in "$d"/temp*_label; do grep -q Package "$f" 2>/dev/null && { echo $(( $(cat "${f%_label}_input") / 1000 )); return; }; done; done; echo 0; }
SRV_PID=""; GUARD_PID=""; THERM_PID=""
cleanup() { kill $GUARD_PID 2>/dev/null; [ -n "$SRV_PID" ] && kill -9 "$SRV_PID" 2>/dev/null; true; }
trap 'cleanup; kill $THERM_PID 2>/dev/null' EXIT
# thermal log for the whole run: time, package C, mean MHz, load, swap MB
( while true; do echo "$(date -Is),$(pkg_temp),$(awk '/MHz/ {s+=$4; n++} END {printf "%d", s/n}' /proc/cpuinfo),$(cut -d' ' -f1 /proc/loadavg),$(swap_mb)" >> logs7/thermal.csv; sleep 30; done ) & THERM_PID=$!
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
  rm -f logs7/GUARD_TRIPPED; local swap0; swap0=$(swap_mb)
  "$SERVER" -m "$MODEL" --host 127.0.0.1 --port $PORT -t "$thr" -c "$ctx" -np 1 -b 512 -ub 512 -fa on \
      -ctk q8_0 -ctv q8_0 --no-webui --slot-save-path "$EXP/kv5/" "${EXTRA[@]}" "$@" > "logs7/${label}_server.log" 2>&1 &
  SRV_PID=$!
  ( while kill -0 "$SRV_PID" 2>/dev/null; do
      if [ "$(avail_mb)" -lt $MIN_AVAIL_MB ] || [ $(( $(swap_mb) - swap0 )) -gt $MAX_SWAP_GROWTH_MB ]; then
        echo "$(date -Is) guard: MemAvailable $(avail_mb) MB, swap +$(( $(swap_mb) - swap0 )) MB, killing the model" >> "$LOG"
        kill -9 "$SRV_PID"; touch logs7/GUARD_TRIPPED; break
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
    cleanup; echo "{\"failed\": \"model did not load with: $*\"}" > "logs7/${name}_result.json"
    tail -5 "logs7/${name}_server.log" >> "$LOG"; status "$name: model did not load"
    [ "$req" = 1 ] && exit 1; touch ".done7/$name"; return 0
  fi
  python3 -I "$EXP/steps7.py" "$name" >> "$LOG" 2>&1; local rc=$?
  stop_server
  if [ -e logs7/GUARD_TRIPPED ] || [ $rc -ne 0 ]; then
    status "$name: FAILED (guard=$([ -e logs7/GUARD_TRIPPED ] && echo yes || echo no), rc=$rc)"
    [ "$req" = 1 ] && exit 1
  fi
  touch ".done7/$name"; status "$name: done (end $(pkg_temp) C)"
}

[ -s models/memoirs-834.txt ] || curl -sSf -m 120 -o models/memoirs-834.txt https://www.gutenberg.org/cache/epub/834/pg834.txt \
  || { status "FAILED: could not fetch the Memoirs text"; exit 1; }

step L1  36864 4 1 "library entry 1: restore the saved 32k reading, write notes, save lib1.bin"
step L2  36864 4 1 "library entry 2: read 32k of The Memoirs of Sherlock Holmes (~80 min), write notes, save lib2.bin"
step S1  36864 4 0 "switching: 6 questions routed by the notes, alternating lib1/lib2"
step H1  36864 4 0 "harder questions on text 1: saved reading vs retrieval (titles on chunks) vs notes only"
step C1  36864 4 0 "10-turn conversation on lib1, saved after every turn"
step X64 65536 4 0 "reuse the saved 64k reading (1.1 GB) with new questions"
step P_none   36864 4 0 "writing speed baseline: quoting question, no speculative decoding"
step P_ngram  36864 4 0 "writing speed: ngram-simple speculative decoding" --spec-type ngram-simple
step P_mtp    36864 4 0 "writing speed: MTP speculative decoding (if the model has MTP heads)" --spec-type draft-mtp
step T_t2 36864 2 0 "threads: 2"
step T_t3 36864 3 0 "threads: 3"
step T_t4 36864 4 0 "threads: 4"

status "summary: writing RESULT7.md"
python3 -I - <<'PY'
import json, pathlib, csv
L = pathlib.Path.home() / "moe-exp" / "logs7"
def j(n):
    try: return json.loads((L / f"{n}_result.json").read_text())
    except Exception as ex: return {"missing": str(ex)}
o = ["# Result, round 7: library, harder questions, long conversation, 64k reuse, writing speed, threads", ""]
for n in ("L1", "L2"):
    r = j(n); o += [f"## {n}", "```", json.dumps({k: v for k, v in r.items()}, indent=1)[:1500], "```", ""]
    p = L / f"lib{n[1]}_notes.md"
    if p.exists(): o += [f"Notes written ({n}):", "", "> " + p.read_text().strip().replace("\n", "\n> "), ""]
o += ["## S1 switching (routed by notes)", "", "| Question | Wanted | Routed | Restore s | New tokens | Wall s | Swap MB | Temp C | Correct |", "|---|---|---|---|---|---|---|---|---|"]
for r in (j("S1") if isinstance(j("S1"), list) else []):
    o.append(f"| {r['q']} | {r['wanted']} | {r['routed']} | {r['restore'][0]} | {r.get('new_tokens_read')} | {r.get('wall_s')} | {r.get('swap_mb')} | {r.get('temp_c')} | {r['correct']} |")
h = j("H1"); o += ["", "## H1 harder questions", "", "| Method | Read tokens | Wall | Correct | Missed |", "|---|---|---|---|---|"]
for k in ("saved_reading", "retrieval", "notes_only"):
    r = h.get(k, {})
    if "score" in r: o.append(f"| {k} | {r.get('new_tokens_read')} | {r.get('wall_s')} s | {r['correct']}/5 | {', '.join(a for a, v in r['score'].items() if not v) or '-'} |")
for k in ("saved_reading", "retrieval", "notes_only"):
    if "answer" in h.get(k, {}): o += ["", f"### {k}", "", "> " + h[k]["answer"].replace("\n", "\n> ")]
o += ["", "## C1 10-turn conversation", "", "| Turn | New tokens | Wall s | Save s | Swap MB | Temp C | Correct |", "|---|---|---|---|---|---|---|"]
for r in (j("C1") if isinstance(j("C1"), list) else []):
    o.append(f"| {r['turn']} | {r.get('new_tokens_read')} | {r.get('wall_s')} | {r['save'][0]} | {r.get('swap_mb')} | {r.get('temp_c')} | {r['correct']} |")
o += ["", "## X64 / writing speed / threads", "", "| Run | Restore s | New tokens | Write tok/s | Drafted / accepted | Wall s | Temp C | Notes |", "|---|---|---|---|---|---|---|---|"]
for n in ("X64", "P_none", "P_ngram", "P_mtp", "T_t2", "T_t3", "T_t4"):
    r = j(n)
    if "failed" in r or "missing" in r or r.get("timed_out"): o.append(f"| {n} | {r} | | | | | | |"); continue
    extra = f"{r.get('correct')}/4" if n == "X64" else ""
    o.append(f"| {n} | {r['restore'][0]} | {r.get('new_tokens_read')} | {r.get('gen_tok_s') and round(r['gen_tok_s'], 2)} | {r.get('draft_n')} / {r.get('draft_accepted')} | {r.get('wall_s')} | {r.get('temp_c')} | {extra} |")
try:
    rows = list(csv.reader(open(L / "thermal.csv"))); t = [int(r[1]) for r in rows if r[1].isdigit()]; mhz = [int(r[2]) for r in rows]
    o += ["", f"Thermal over the run: {len(rows)} samples, package {min(t)}-{max(t)} C, mean clock {min(mhz)}-{max(mhz)} MHz (log: logs7/thermal.csv)"]
except Exception as ex: o.append(f"Thermal: {ex}")
(L.parent / "RESULT7.md").write_text("\n".join(o) + "\n"); print("\n".join(o)[:3000])
PY
touch .done7/summary
status "DONE: see ~/moe-exp/RESULT7.md (score it against prediction7.md)"
