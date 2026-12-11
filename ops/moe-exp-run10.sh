#!/usr/bin/env bash
# Round 10 (Round 39, owner 2026-12-11 "yes, go for all in your recommended order. Just queue up the MBP-Server with
# interesting throttle tests to give Qwen 4 a fighting chance"). Qwen4-35B-A3B UD-IQ3_XXS on the 2015 MBP.
# Order: library entry 1 (saved 32k + notes) -> entry 2 (read Memoirs, 32k + notes) -> switching routed by notes ->
# harder questions three ways -> 10-turn conversation -> 64k reuse -> speculative decoding (ngram, MTP) -> threads 2/3/4.
# Pacing: before every step, wait for the SNL job, load < 1.5 and CPU package < 50 C (max 20 min); thermal log all run.
# Resumable: ~/moe-exp/.done10/<step>. Progress: ~/moe-exp/STATUS. Step code: ~/moe-exp/steps10.py
#   systemd-run --user --unit=moe-exp10 --collect -p Nice=19 -p IOSchedulingClass=idle bash ~/moe-exp/run10.sh
set -uo pipefail
EXP="$HOME/moe-exp"
SERVER="$HOME/llama.cpp-qwen4/build/bin/llama-server"
MODEL="$EXP/models/qwen4/Qwen4-35B-A3B-UD-IQ3_XXS-00001-of-00002.gguf"
PORT=8099; MIN_AVAIL_MB=500; MAX_SWAP_GROWTH_MB=1536; QUIET_PATTERN="b223_heads.py|snl-pilot"
cd "$EXP"; mkdir -p .done10 logs10
LOG="$EXP/logs10/run.log"
status() { echo "$(date -Is) $*" | tee -a "$LOG"; echo "$(date -Is) [round 10] $*" > "$EXP/STATUS"; }
is_done() { [ -e "$EXP/.done10/$1" ]; }
avail_mb() { awk '/MemAvailable/ {print int($2/1024)}' /proc/meminfo; }
swap_mb() { awk '/SwapTotal/ {t=$2} /SwapFree/ {f=$2} END {print int((t-f)/1024)}' /proc/meminfo; }
pkg_temp() { for d in /sys/class/hwmon/hwmon*; do for f in "$d"/temp*_label; do grep -q Package "$f" 2>/dev/null && { echo $(( $(cat "${f%_label}_input") / 1000 )); return; }; done; done; echo 0; }
SRV_PID=""; GUARD_PID=""; THERM_PID=""
cleanup() { kill $GUARD_PID 2>/dev/null; [ -n "$SRV_PID" ] && kill -9 "$SRV_PID" 2>/dev/null; true; }
trap 'cleanup; kill $THERM_PID 2>/dev/null' EXIT
# thermal log for the whole run: time, package C, mean MHz, load, swap MB
( while true; do echo "$(date -Is),$(pkg_temp),$(awk '/MHz/ {s+=$4; n++} END {printf "%d", s/n}' /proc/cpuinfo),$(cut -d' ' -f1 /proc/loadavg),$(swap_mb)" >> logs10/thermal.csv; sleep 30; done ) & THERM_PID=$!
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
  rm -f logs10/GUARD_TRIPPED; local swap0; swap0=$(swap_mb)
  "$SERVER" -m "${STEP_MODEL:-$MODEL}" --host 127.0.0.1 --port $PORT -t "$thr" -c "$ctx" -np 1 -b 512 -ub 512 -fa on \
      -ctk q8_0 -ctv q8_0 --no-webui --slot-save-path "$EXP/kv5/" "${EXTRA[@]}" "$@" > "logs10/${label}_server.log" 2>&1 &
  SRV_PID=$!
  ( while kill -0 "$SRV_PID" 2>/dev/null; do
      if [ "$(avail_mb)" -lt $MIN_AVAIL_MB ] || [ $(( $(swap_mb) - swap0 )) -gt $MAX_SWAP_GROWTH_MB ]; then
        echo "$(date -Is) guard: MemAvailable $(avail_mb) MB, swap +$(( $(swap_mb) - swap0 )) MB, killing the model" >> "$LOG"
        kill -9 "$SRV_PID"; touch logs10/GUARD_TRIPPED; break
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
    cleanup; echo "{\"failed\": \"model did not load with: $*\"}" > "logs10/${name}_result.json"
    tail -5 "logs10/${name}_server.log" >> "$LOG"; status "$name: model did not load"
    [ "$req" = 1 ] && exit 1; touch ".done10/$name"; return 0
  fi
  python3 -I "$EXP/steps10.py" "$name" >> "$LOG" 2>&1; local rc=$?
  stop_server
  if [ -e logs10/GUARD_TRIPPED ] || [ $rc -ne 0 ]; then
    status "$name: FAILED (guard=$([ -e logs10/GUARD_TRIPPED ] && echo yes || echo no), rc=$rc)"
    [ "$req" = 1 ] && exit 1
  fi
  touch ".done10/$name"; status "$name: done (end $(pkg_temp) C)"
}

# owner 2026-12-11 15:45 Round 39 "yes, download it and queue it up": bigger reading batches + GSQ-RCO IQ3_XXS
while systemctl --user is-active --quiet moe-exp9; do status "waiting for the camp visit (moe-exp9) to finish"; sleep 60; done
GDIR="$EXP/models/qwen4gsq"; GREPO="ISTA-DASLab/Qwen4-35B-A3B-GSQ-RCO-GGUF"
G1="Qwen4-35B-A3B-GSQ-RCO-IQ3_XXS-00001-of-00002.gguf"; G2="Qwen4-35B-A3B-GSQ-RCO-IQ3_XXS-00002-of-00002.gguf"
GSQ="$GDIR/$G1"
if ! is_done D_download; then
  mkdir -p "$GDIR"
  curl -s -m 60 "https://huggingface.co/api/models/$GREPO/tree/main" | python3 -c "
import json,sys
for f in json.load(sys.stdin): print(f['path'], (f.get('lfs') or {}).get('oid',''), f.get('size',0))" > "$GDIR/expected.txt"
  read -r _ SHA SIZE < <(grep "^$G1 " "$GDIR/expected.txt")
  [ -n "${SHA:-}" ] || { status "FAILED D_download: no checksum for $G1"; exit 1; }
  for attempt in 1 2 3 4 5 6; do
    have=$(stat -c %s "$GSQ.part" 2>/dev/null || echo 0); [ "$have" = "$SIZE" ] && break
    status "D_download: GSQ IQ3_XXS attempt $attempt, $((have/1048576)) of $((SIZE/1048576)) MB"
    curl -L -sS --fail --retry 5 --retry-delay 20 -C - -o "$GSQ.part" "https://huggingface.co/$GREPO/resolve/main/$G1" >> "$LOG" 2>&1
    sleep 5
  done
  [ "$(stat -c %s "$GSQ.part" 2>/dev/null)" = "$SIZE" ] || { status "FAILED D_download: incomplete (rerun to resume)"; exit 1; }
  status "D_download: verifying"
  [ "$(sha256sum "$GSQ.part" | cut -d' ' -f1)" = "$SHA" ] || { mv "$GSQ.part" "$GSQ.bad"; status "FAILED D_download: checksum mismatch"; exit 1; }
  mv "$GSQ.part" "$GSQ"
  ln -sf "$EXP/models/qwen4/Qwen4-35B-A3B-UD-IQ3_XXS-00002-of-00002.gguf" "$GDIR/$G2"   # reuse Unsloth's n-gram shard, as the post did
  touch .done10/D_download
fi
best_ub() {   # the batch size with the fastest 32k read so far (512 = round 5's 6.60 tok/s)
  python3 - <<'PY'
import json, pathlib
L = pathlib.Path.home() / "moe-exp" / "logs10"; best = (6.60, 512)
for ub in (1024, 2048):
    p = L / f"B_ub{ub}_result.json"
    if p.exists():
        r = json.loads(p.read_text())
        if r.get("read_tok_s") and r.get("correct", 0) >= 3: best = max(best, (r["read_tok_s"], ub))
print(best[1])
PY
}
step B_ub1024 36864 4 0 "UD IQ3_XXS: 32k read with 1024-token batches (round 5 with 512: 81 min)" -b 1024 -ub 1024
step B_ub2048 36864 4 0 "UD IQ3_XXS: 32k read with 2048-token batches" -b 2048 -ub 2048
UB=$(best_ub); echo "$UB" > logs10/best_ub.txt
STEP_MODEL="$GSQ"
step G_load 4096 3 1 "GSQ IQ3_XXS: does it load with Unsloth's n-gram shard? (short test)"
step G_read32 36864 4 0 "GSQ IQ3_XXS: 32k read with $UB-token batches" -b "$UB" -ub "$UB"
step F_gsq 8192 3 0 "GSQ IQ3_XXS: fresh-prompt writing test, 3 threads"
STEP_MODEL=""
step F_ud 8192 3 0 "UD IQ3_XXS: fresh-prompt writing test, 3 threads"
status "summary: writing RESULT10.md"
python3 -I - <<'PY'
import json, pathlib
L = pathlib.Path.home() / "moe-exp" / "logs10"
def j(n):
    p = L / f"{n}_result.json"
    return json.loads(p.read_text()) if p.exists() else {"missing": n}
o = ["# Result, round 10: bigger reading batches, and the GSQ-RCO IQ3_XXS quant (Qwen4-35B-A3B, 2015 MBP)", "",
     "Baseline (round 5, UD IQ3_XXS, 512-token batches): 32k read 6.60 tok/s, 81 min, 4/4.", "",
     "| Run | Read tok/s | Read min | Write tok/s | Correct | Swap MB | Temp C |", "|---|---|---|---|---|---|---|"]
for n in ("B_ub1024", "B_ub2048", "G_read32"):
    r = j(n)
    if "read_tok_s" not in r: o.append(f"| {n} | {r} | | | | | |"); continue
    o.append(f"| {n} | {r['read_tok_s']:.2f} | {r['read_min']} | {r['gen_tok_s']:.2f} | {r['correct']}/4 | {r.get('swap_mb')} | {r.get('temp_c')} |")
o += ["", f"Batch size used for GSQ: {(L / 'best_ub.txt').read_text().strip() if (L / 'best_ub.txt').exists() else '?'}", "",
      "| Writing test (fresh prompt, 3 threads) | Read tok/s | Write tok/s | Quote ok |", "|---|---|---|---|"]
for n in ("F_ud", "F_gsq"):
    r = j(n)
    o.append(f"| {n} | {r.get('read_tok_s') and round(r['read_tok_s'], 2)} | {r.get('gen_tok_s') and round(r['gen_tok_s'], 2)} | {r.get('has_the_woman')} |")
for n in ("B_ub1024", "B_ub2048", "G_read32", "F_ud", "F_gsq"):
    r = j(n)
    if "answer" in r: o += ["", f"### {n}", "", "> " + r["answer"].replace("\n", "\n> ")]
(L.parent / "RESULT10.md").write_text("\n".join(o) + "\n"); print("\n".join(o)[:2500])
PY
touch .done10/summary
status "DONE: see ~/moe-exp/RESULT10.md (score it against prediction10.md)"
