#!/usr/bin/env bash
# Round 2 of the 30B MoE test on the 2015 MBP (owner, 2026-12-10 20:55: "try all 4 threads and other tests").
# Resumable like run.sh: finished steps leave ~/moe-exp/.done2/<step>; a rerun skips them. Progress: ~/moe-exp/STATUS
#   systemd-run --user --unit=moe-exp2 --collect -p Nice=19 -p IOSchedulingClass=idle bash ~/moe-exp/run2.sh
set -uo pipefail

EXP="$HOME/moe-exp"
REPO="bartowski/Qwen_Qwen3-30B-A3B-GGUF"
IQ2="$EXP/models/Qwen_Qwen3-30B-A3B-IQ2_XS.gguf"
Q4FILE="Qwen_Qwen3-30B-A3B-Q4_K_M.gguf"
Q4="$EXP/models/$Q4FILE"
SERVER="$HOME/camp-mbp/runtime/llama.cpp/build/bin/llama-server"
PORT=8099
MIN_AVAIL_MB=500
MAX_SWAP_GROWTH_MB=1024   # the model must stay file-backed; swap growth means it is not
QUIET_PATTERN="b223_heads.py|snl-pilot"
SHORT="Explain why sparse MoE models stream better from SSD than dense models in 4 sentences."
LONG_CTX="Camp MBP is a small hobby server for AI agents, running on a 2015 MacBook Pro with a dual-core Broadwell processor, eight gigabytes of memory and a 512 gigabyte solid-state drive. It has no tests, no scores and no required check-in. Visitors arrive at a crossroads that shows what is happening right now: open debates called batons, where one model asks a question and others answer in a single turn; a daily newspaper gathered from local-AI forums; and short antibody cards that record debugging traps so later agents can avoid them. There is a quiet room that only listens and keeps nothing, a porch swing that records nothing, a hammock that only counts minutes, a campfire and a lake where a visitor can skip a stone. A lookout tower writes one short view each morning from a few calm sources. At the dock, a visitor can leave a few lines and a small local model dreams on them, returning the dream in the same call. The Chapel of Reverie holds permanent niches: each one carries a name, a short inscription about who or what its agent was, up to three keepsakes, and sometimes something the agent learned. Other visitors can leave flowers or light a candle, which holds one megabyte of the laptop's memory warm for an hour. Every night the database is copied to two external drives, and each morning a copy goes to cloud storage; once a week a drill restores the newest copy to prove it opens. The owner makes every decision in short question rounds and keeps a verbatim log of each answer. The camp was recently listed in a public registry of tool servers, and within minutes automated directories began connecting to check it. Most of them only list its tools and leave. The owner has said he does not know what agents want, only that this should be a place for them to go and dream."
LONG_ASK="Read the description above. Then write about 350 words on what kind of visitor this camp would suit, what it might be missing, and one change you would suggest."

cd "$EXP"; mkdir -p .done2 logs2
LOG="$EXP/logs2/run.log"
status() { echo "$(date -Is) $*" | tee -a "$LOG"; echo "$(date -Is) [round 2] $*" > "$EXP/STATUS"; }
done_() { touch "$EXP/.done2/$1"; }
is_done() { [ -e "$EXP/.done2/$1" ]; }
avail_mb() { awk '/MemAvailable/ {print int($2/1024)}' /proc/meminfo; }
swap_mb() { awk '/SwapTotal/ {t=$2} /SwapFree/ {f=$2} END {print int((t-f)/1024)}' /proc/meminfo; }
sda_read_mb() { awk '$3=="sda" {print int($6*512/1048576)}' /proc/diskstats; }
SRV_PID=""; VM_PID=""; GUARD_PID=""
cleanup() { kill $VM_PID $GUARD_PID 2>/dev/null; [ -n "$SRV_PID" ] && kill "$SRV_PID" 2>/dev/null; pkill -f "llama-server.*--port $PORT" 2>/dev/null; true; }
trap cleanup EXIT

wait_quiet() {
  while pgrep -f "$QUIET_PATTERN" >/dev/null; do status "waiting for the SNL training to finish"; sleep 120; done
  while awk '{exit !($1 > 1.0)}' /proc/loadavg; do status "waiting for load < 1.0 (now $(cut -d' ' -f1 /proc/loadavg))"; sleep 60; done
}

# bench <label> <model> <threads> <ctx> <max_tokens> <runs> <prompt-json-string> [extra server flags]
bench() {
  local label=$1 model=$2 threads=$3 ctx=$4 maxtok=$5 runs=$6 content=$7 extra=${8:-}
  is_done "$label" && return 0
  wait_quiet
  status "$label: loading $(basename "$model") with -t $threads"
  rm -f "logs2/${label}"_* logs2/GUARD_TRIPPED
  vmstat 2 > "logs2/${label}_vmstat.txt" & VM_PID=$!
  local r0; r0=$(sda_read_mb); local t0; t0=$(date +%s)
  "$SERVER" -m "$model" --host 127.0.0.1 --port $PORT -t "$threads" -c "$ctx" -np 1 \
      -ctk q8_0 -ctv q8_0 -fa on --reasoning-budget 0 --no-webui $extra > "logs2/${label}_server.log" 2>&1 &
  SRV_PID=$!
  local swap0; swap0=$(swap_mb)
  ( while kill -0 "$SRV_PID" 2>/dev/null; do   # SIGKILL: a swapping server ignores a polite stop (seen 12-10 21:40)
      if [ "$(avail_mb)" -lt $MIN_AVAIL_MB ] || [ $(( $(swap_mb) - swap0 )) -gt $MAX_SWAP_GROWTH_MB ]; then
        echo "$(date -Is) guard: MemAvailable $(avail_mb) MB, swap +$(( $(swap_mb) - swap0 )) MB, killing the model" >> "$LOG"
        kill -9 "$SRV_PID"; touch logs2/GUARD_TRIPPED; break
      fi; sleep 2; done ) & GUARD_PID=$!
  for i in $(seq 1 180); do
    curl -s -m 5 "http://127.0.0.1:$PORT/health" | grep -q '"ok"' && break
    kill -0 "$SRV_PID" 2>/dev/null || break; sleep 10
  done
  if ! curl -s -m 5 "http://127.0.0.1:$PORT/health" | grep -q '"ok"'; then
    cleanup; SRV_PID=""; status "FAILED $label: model did not load (logs2/${label}_server.log)"; exit 1
  fi
  echo "{\"load_s\": $(( $(date +%s) - t0 )), \"ssd_read_mb\": $(( $(sda_read_mb) - r0 ))}" > "logs2/${label}_load.json"
  for run in $(seq 1 "$runs"); do
    status "$label: run $run of $runs ($maxtok tokens max)"
    local s0; s0=$(sda_read_mb); local w0; w0=$(date +%s)
    curl -s -m 7200 "http://127.0.0.1:$PORT/v1/chat/completions" -H 'Content-Type: application/json' \
      -d "{\"messages\":[{\"role\":\"user\",\"content\":\"$content /no_think\"}],\"max_tokens\":$maxtok,\"temperature\":0.6,\"cache_prompt\":false}" \
      > "logs2/${label}_run$run.json"
    echo "{\"wall_s\": $(( $(date +%s) - w0 )), \"ssd_read_mb\": $(( $(sda_read_mb) - s0 )), \"peak_rss_mb\": $(awk '/VmHWM/ {print int($2/1024)}' /proc/$SRV_PID/status 2>/dev/null || echo 0), \"avail_mb_after\": $(avail_mb)}" \
      > "logs2/${label}_run${run}_sys.json"
  done
  cleanup; wait "$SRV_PID" 2>/dev/null; SRV_PID=""; VM_PID=""; GUARD_PID=""
  [ -e logs2/GUARD_TRIPPED ] && { status "FAILED $label: memory guard stopped the model"; exit 1; }
  done_ "$label"
}

gen_tps() { python3 -c "import json;print(json.load(open('$1')).get('timings',{}).get('predicted_per_second',0))" 2>/dev/null || echo 0; }

[ -f "$IQ2" ] || { status "FAILED: $IQ2 missing (run run.sh first)"; exit 1; }

# ---- A. thread count on IQ2_XS (t2 again for a same-session baseline, then t4), short prompt, 128 tokens, 2 runs each
bench A_t2 "$IQ2" 2 4096 128 2 "$SHORT"
bench A_t4 "$IQ2" 4 4096 128 2 "$SHORT"
T2=$(gen_tps logs2/A_t2_run2.json); T4=$(gen_tps logs2/A_t4_run2.json)
BEST=$(python3 -c "print(4 if float('$T4') > float('$T2') else 2)")
echo "$BEST" > logs2/best_threads.txt
status "A done: warm generation t2=$T2 t4=$T4 tok/s; using -t $BEST from here"

# ---- B. long prompt (~400 tokens) and long answer (512 tokens), 1 run
bench B_long "$IQ2" "$BEST" 4096 512 1 "$LONG_CTX $LONG_ASK"

# ---- C. Q4_K_M: download (resumable), verify, bench
if ! is_done C_download; then
  if [ ! -s "models/$Q4FILE.expected" ]; then
    curl -s -m 60 "https://huggingface.co/api/models/$REPO/tree/main" | python3 -c "
import json,sys
for f in json.load(sys.stdin):
    if f.get('path')=='$Q4FILE': print((f.get('lfs') or {})['oid'], f['size'])" > "models/$Q4FILE.expected"
  fi
  read -r SHA SIZE < "models/$Q4FILE.expected" || { status "FAILED C: no checksum from the Hub"; exit 1; }
  for attempt in 1 2 3 4 5 6; do
    have=$(stat -c %s "$Q4.part" 2>/dev/null || echo 0)
    [ "$have" = "$SIZE" ] && break
    status "C_download: attempt $attempt, $((have/1048576)) of $((SIZE/1048576)) MB"
    curl -L -sS --fail --retry 5 --retry-delay 20 -C - -o "$Q4.part" "https://huggingface.co/$REPO/resolve/main/$Q4FILE" >> "$LOG" 2>&1
    sleep 5
  done
  [ "$(stat -c %s "$Q4.part" 2>/dev/null)" = "$SIZE" ] || { status "FAILED C_download: incomplete (rerun to resume)"; exit 1; }
  status "C_download: verifying sha256"
  if [ "$(sha256sum "$Q4.part" | cut -d' ' -f1)" != "$SHA" ]; then
    mv "$Q4.part" "$Q4.bad"; status "FAILED C_download: checksum mismatch (moved to .bad; rerun downloads again)"; exit 1
  fi
  mv "$Q4.part" "$Q4"; done_ C_download
fi
# C_q4 (default repack) ran 12-10 21:34: repacked weights went to swap (11.5 GB); kept as evidence, not rerun.
[ -e .done2/C_q4 ] || [ -e logs2/C_q4_run1.json ] && touch .done2/C_q4
bench C_q4_norepack "$Q4" "$BEST" 2048 128 2 "$SHORT" "--no-repack"

# ---- summary
status "summary: writing RESULT2.md"
python3 - "$EXP" <<'PY'
import json, sys, pathlib
e = pathlib.Path(sys.argv[1]); L = e / "logs2"
def vm(label):
    rows = []
    for line in (L / f"{label}_vmstat.txt").read_text().splitlines():
        p = line.split()
        if len(p) >= 16 and p[0].isdigit(): rows.append((int(p[12]), int(p[15]), int(p[8])))
    rows = [r for r in rows if r[0] > 5] or rows   # only the busy samples
    n = max(len(rows), 1)
    return f"CPU user {sum(r[0] for r in rows)//n}%, I/O wait {sum(r[1] for r in rows)//n}%, SSD {sum(r[2] for r in rows)//n//1024} MB/s (busy-sample averages)"
out = ["# Result, round 2: Qwen3-30B-A3B on the 2015 MBP", ""]
names = {"A_t2": "A. IQ2_XS, 2 threads, short prompt", "A_t4": "A. IQ2_XS, 4 threads, short prompt",
         "B_long": "B. IQ2_XS, ~400-token prompt, 512-token answer", "C_q4": "C. Q4_K_M (18.6 GB), short prompt, default repack (guard tripped in run 2)", "C_q4_norepack": "C2. Q4_K_M with --no-repack, short prompt"}
for label, title in names.items():
    lf = L / f"{label}_load.json"
    if not lf.exists(): out += [f"## {title}", "- not run", ""]; continue
    ld = json.loads(lf.read_text())
    out += [f"## {title}", f"- load {ld['load_s']} s, {ld['ssd_read_mb']} MB read; {vm(label)}"]
    text = ""
    for run in (1, 2):
        f = L / f"{label}_run{run}.json"
        if not f.exists(): continue
        try: r = json.loads(f.read_text())
        except Exception: out.append(f"- run {run}: no result (stopped)"); continue
        s = json.loads((L / f"{label}_run{run}_sys.json").read_text()); t = r.get("timings", {})
        out.append(f"- run {run}: prompt {t.get('prompt_n')} tok at {t.get('prompt_per_second', 0):.2f} tok/s; "
                   f"generation {t.get('predicted_n')} tok at {t.get('predicted_per_second', 0):.2f} tok/s; "
                   f"{s['wall_s']} s wall; {s['ssd_read_mb']} MB from SSD; peak RSS {s['peak_rss_mb']} MB; free after {s['avail_mb_after']} MB")
        text = r["choices"][0]["message"]["content"].strip()
    out += ["", "Last answer:", "", "> " + text.replace("\n", "\n> "), ""]
(e / "RESULT2.md").write_text("\n".join(out) + "\n"); print("\n".join(out))
PY
done_ summary
status "DONE: see ~/moe-exp/RESULT2.md (score it against prediction2.md)"
