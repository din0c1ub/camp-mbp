#!/usr/bin/env bash
# Round 10 (Round 39, owner 2026-12-11 "yes, go for all in your recommended order. Just queue up the MBP-Server with
# interesting throttle tests to give Qwen 4 a fighting chance"). Qwen4-35B-A3B UD-IQ3_XXS on the 2015 MBP.
# Order: library entry 1 (saved 32k + notes) -> entry 2 (read Memoirs, 32k + notes) -> switching routed by notes ->
# harder questions three ways -> 10-turn conversation -> 64k reuse -> speculative decoding (ngram, MTP) -> threads 2/3/4.
# Pacing: before every step, wait for the SNL job, load < 1.5 and CPU package < 50 C (max 20 min); thermal log all run.
# Resumable: ~/moe-exp/.done13/<step>. Progress: ~/moe-exp/STATUS. Step code: ~/moe-exp/steps11.py
#   systemd-run --user --unit=moe-exp13 --collect -p Nice=19 -p IOSchedulingClass=idle bash ~/moe-exp/run13.sh
set -uo pipefail
EXP="$HOME/moe-exp"
SERVER="$HOME/llama.cpp-qwen4/build/bin/llama-server"
MODEL="$EXP/models/qwen4/Qwen4-35B-A3B-UD-IQ3_XXS-00001-of-00002.gguf"
PORT=8099; MIN_AVAIL_MB=500; MAX_SWAP_GROWTH_MB=1536; QUIET_PATTERN="b223_heads.py|snl-pilot"
cd "$EXP"; mkdir -p .done13 logs13
LOG="$EXP/logs13/run.log"
status() { echo "$(date -Is) $*" | tee -a "$LOG"; echo "$(date -Is) [round 13] $*" > "$EXP/STATUS"; }
is_done() { [ -e "$EXP/.done13/$1" ]; }
avail_mb() { awk '/MemAvailable/ {print int($2/1024)}' /proc/meminfo; }
swap_mb() { awk '/SwapTotal/ {t=$2} /SwapFree/ {f=$2} END {print int((t-f)/1024)}' /proc/meminfo; }
pkg_temp() { for d in /sys/class/hwmon/hwmon*; do for f in "$d"/temp*_label; do grep -q Package "$f" 2>/dev/null && { echo $(( $(cat "${f%_label}_input") / 1000 )); return; }; done; done; echo 0; }
SRV_PID=""; GUARD_PID=""; THERM_PID=""
cleanup() { kill $GUARD_PID 2>/dev/null; [ -n "$SRV_PID" ] && kill -9 "$SRV_PID" 2>/dev/null; true; }
trap 'cleanup; kill $THERM_PID 2>/dev/null' EXIT
# thermal log for the whole run: time, package C, mean MHz, load, swap MB
( while true; do echo "$(date -Is),$(pkg_temp),$(awk '/MHz/ {s+=$4; n++} END {printf "%d", s/n}' /proc/cpuinfo),$(cut -d' ' -f1 /proc/loadavg),$(swap_mb)" >> logs13/thermal.csv; sleep 30; done ) & THERM_PID=$!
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
  rm -f logs13/GUARD_TRIPPED; local swap0; swap0=$(swap_mb)
  "$SERVER" -m "${STEP_MODEL:-$MODEL}" --host 127.0.0.1 --port $PORT -t "$thr" -c "$ctx" -np 1 -b 512 -ub 512 -fa on \
      -ctk q8_0 -ctv q8_0 --no-webui --slot-save-path "$EXP/kv13/" "${EXTRA[@]}" "$@" > "logs13/${label}_server.log" 2>&1 &
  SRV_PID=$!
  ( while kill -0 "$SRV_PID" 2>/dev/null; do
      if [ "$(avail_mb)" -lt $MIN_AVAIL_MB ] || [ $(( $(swap_mb) - swap0 )) -gt $MAX_SWAP_GROWTH_MB ]; then
        echo "$(date -Is) guard: MemAvailable $(avail_mb) MB, swap +$(( $(swap_mb) - swap0 )) MB, killing the model" >> "$LOG"
        kill -9 "$SRV_PID"; touch logs13/GUARD_TRIPPED; break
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
    cleanup; echo "{\"failed\": \"model did not load with: $*\"}" > "logs13/${name}_result.json"
    tail -5 "logs13/${name}_server.log" >> "$LOG"; status "$name: model did not load"
    [ "$req" = 1 ] && exit 1; touch ".done13/$name"; return 0
  fi
  python3 -I "$EXP/steps13.py" "$name" >> "$LOG" 2>&1; local rc=$?
  stop_server
  if [ -e logs13/GUARD_TRIPPED ] || [ $rc -ne 0 ]; then
    status "$name: FAILED (guard=$([ -e logs13/GUARD_TRIPPED ] && echo yes || echo no), rc=$rc)"
    [ "$req" = 1 ] && exit 1
  fi
  touch ".done13/$name"; status "$name: done (end $(pkg_temp) C)"
}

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
# Round 42 (owner 2026-12-11 20:24 onward): Qwen3.5-9B dense vs Qwen4 GSQ; turbo stays on.
mkdir -p kv13
if ! is_done D_models; then
  dl unsloth/Qwen3.5-9B-MTP-GGUF Qwen3.5-9B-IQ4_XS.gguf "$EXP/models/qwen35-9b"
  dl unsloth/Qwen3.5-0.8B-GGUF Qwen3.5-0.8B-Q4_K_M.gguf "$EXP/models/qwen35-0.8b"
  dl unsloth/Qwen3.5-9B-MTP-GGUF Qwen3.5-9B-Q4_0.gguf "$EXP/models/qwen35-9b"
  touch .done13/D_models
fi
N9="$EXP/models/qwen35-9b/Qwen3.5-9B-IQ4_XS.gguf"; N9Q="$EXP/models/qwen35-9b/Qwen3.5-9B-Q4_0.gguf"
DRAFT="$EXP/models/qwen35-0.8b/Qwen3.5-0.8B-Q4_K_M.gguf"
GSQ="$EXP/models/qwen4gsq/Qwen4-35B-A3B-GSQ-RCO-IQ3_XXS-00001-of-00002.gguf"
# core set, 9B IQ4_XS (fits in RAM, so repacking is allowed)
STEP_MODEL="$N9"
step W_9b      8192  3 1 "9B IQ4_XS: fresh writing test, 3 threads" --repack
step W_9b_t4   8192  4 0 "9B IQ4_XS: fresh writing test, 4 threads" --repack
step R_9b_08k  12288 4 0 "9B IQ4_XS: 8k hidden-notes read, 4 threads" --repack
step C_9b      8192  3 0 "9B IQ4_XS: coding check (7 tasks)" --repack
# speed-ups
step W_9b_mtp  8192  3 0 "9B IQ4_XS + built-in MTP" --repack --spec-type draft-mtp
step W_9b_draft 8192 3 0 "9B IQ4_XS + 0.8B draft model" --repack --spec-type draft-simple -md "$DRAFT"
STEP_MODEL="$N9Q"
step W_9bq_rp  8192  3 0 "9B Q4_0, repacking ON" --repack
step W_9bq_nrp 8192  3 0 "9B Q4_0, repacking OFF" --no-repack
# 32k only if the 8k read predicts under 2 h
STEP_MODEL="$N9"
P32=$(python3 -I -c "
import json; r=json.load(open('logs13/R_9b_08k_result.json')); print(int(31500/r['read_tok_s']/60))" 2>/dev/null || echo 9999)
if [ "$P32" -lt 120 ]; then step R_9b_32k 36864 4 0 "9B IQ4_XS: 32k hidden-notes read (predicted $P32 min)" --repack
else status "skipping the 9B 32k read: predicted $P32 min (limit 120)"; echo "$P32" > logs13/skip32k.txt; fi
# Qwen4 GSQ coding check (never ran: round 11 was paused)
STEP_MODEL="$GSQ"
step C_gsq 8192 3 0 "Qwen4 GSQ: coding check (7 tasks)"
status "summary: writing RESULT13.md"
python3 -I - <<'PY'
import json, pathlib
L = pathlib.Path.home() / "moe-exp" / "logs13"
def j(n):
    p = L / f"{n}_result.json"
    return json.loads(p.read_text()) if p.exists() else {}
o = ["# Result, round 13: Qwen3.5-9B dense vs Qwen4 GSQ (MBP, turbo on)", "",
     "Qwen4 GSQ reference (round 10): fresh prompt read 7.70 / write 2.39 tok/s at 3 threads; read 8.42 / write 2.14 at 4 threads;",
     "32k hidden-notes read 7.75 tok/s, 68.2 min, 4/4.", "",
     "| Writing test (fresh ~2k prompt) | Read tok/s | Write tok/s | Drafted / accepted | Quote ok |", "|---|---|---|---|---|"]
for n in ("W_9b", "W_9b_t4", "W_9b_mtp", "W_9b_draft", "W_9bq_rp", "W_9bq_nrp"):
    r = j(n)
    o.append(f"| {n} | {r.get('read_tok_s') and round(r['read_tok_s'], 2)} | {r.get('gen_tok_s') and round(r['gen_tok_s'], 2)} | "
             f"{r.get('draft_n')} / {r.get('draft_accepted')} | {r.get('has_the_woman')} |")
o += ["", "| Hidden-notes read | Read tok/s | Minutes | Correct |", "|---|---|---|---|"]
for n in ("R_9b_08k", "R_9b_32k"):
    r = j(n)
    o.append(f"| {n} | {r.get('read_tok_s') and round(r['read_tok_s'], 2)} | {r.get('read_min')} | {r.get('correct')}/4 |")
o += ["", "| Coding check | Passed | Total min | Failed |", "|---|---|---|---|"]
for n in ("C_9b", "C_gsq"):
    r = j(n)
    if r: o.append(f"| {n} | {r['passed']}/{r['of']} | {r['total_wall_s']//60} | {', '.join(x['task'] for x in r['tasks'] if not x['passed']) or '-'} |")
c9, cg, w9 = j("C_9b"), j("C_gsq"), max([j(n).get("gen_tok_s") or 0 for n in ("W_9b", "W_9b_t4", "W_9b_mtp", "W_9b_draft", "W_9bq_rp", "W_9bq_nrp")])
win = "qwen35-9b" if c9 and cg and c9["passed"] >= cg["passed"] and w9 >= 2.39 else "qwen4-gsq"
o += ["", f"Winner by the Round 42 rule (9B if it passes >= GSQ's coding tasks and writes >= 2.39 tok/s at its best setting): **{win}** "
      f"(9B best writing {w9:.2f} tok/s)"]
(L / "winner.txt").write_text(win)
(L.parent / "RESULT13.md").write_text("\n".join(o) + "\n"); print("\n".join(o))
PY
touch .done13/summary
status "DONE: see ~/moe-exp/RESULT13.md (score it against prediction13.md); winner in logs13/winner.txt"
