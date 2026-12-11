#!/usr/bin/env bash
# 30B MoE streamed off the SSD on the 2015 MBP (owner request, 2026-12-10).
# Resumable: every finished step leaves ~/moe-exp/.done/<step>. Run it again and it
# carries on from the first unfinished step. Progress is in ~/moe-exp/STATUS.
#
# Start or resume (survives SSH and the session that started it):
#   systemd-run --user --unit=moe-exp --collect -p Nice=19 -p IOSchedulingClass=idle bash ~/moe-exp/run.sh
# Watch:   cat ~/moe-exp/STATUS; journalctl --user -u moe-exp -f
# Stop:    systemctl --user stop moe-exp   (a rerun resumes; the download continues where it stopped)
set -uo pipefail

EXP="$HOME/moe-exp"
REPO="bartowski/Qwen_Qwen3-30B-A3B-GGUF"
FILE="Qwen_Qwen3-30B-A3B-IQ2_XS.gguf"
MODEL="$EXP/models/$FILE"
SERVER="$HOME/camp-mbp/runtime/llama.cpp/build/bin/llama-server"
PORT=8099
MIN_AVAIL_MB=500          # stop the model if free memory falls below this (the camp must keep running)
QUIET_PATTERN="b223_heads.py|snl-pilot"   # wait for these jobs to finish before benchmarking
PROMPT="Explain why sparse MoE models stream better from SSD than dense models in 4 sentences."

mkdir -p "$EXP/.done" "$EXP/logs" "$EXP/models"
cd "$EXP"
LOG="$EXP/logs/run.log"
status() { echo "$(date -Is) $*" | tee -a "$LOG"; echo "$(date -Is) $*" > "$EXP/STATUS"; }
done_() { touch "$EXP/.done/$1"; }
is_done() { [ -e "$EXP/.done/$1" ]; }
avail_mb() { awk '/MemAvailable/ {print int($2/1024)}' /proc/meminfo; }
sda_read_mb() { awk '$3=="sda" {print int($6*512/1048576)}' /proc/diskstats; }

SRV_PID=""
cleanup() { [ -n "$SRV_PID" ] && kill "$SRV_PID" 2>/dev/null; pkill -f "llama-server.*--port $PORT" 2>/dev/null; true; }
trap cleanup EXIT

# ---------------------------------------------------------------- 10 preflight
if ! is_done 10_preflight; then
  status "10_preflight: recording the starting state"
  { echo "## preflight $(date -Is)"; uname -a; lscpu | grep -E "Model name|^CPU\(s\)"; free -m; df -h /;
    "$SERVER" --version 2>&1 | tail -2; grep -c LLM_ARCH_QWEN3MOE "$HOME/camp-mbp/runtime/llama.cpp/src/llama-arch.h";
  } > logs/preflight.txt 2>&1
  [ -x "$SERVER" ] || { status "FAILED 10_preflight: $SERVER missing"; exit 1; }
  done_ 10_preflight
fi

# ---------------------------------------------------------------- 20 checksum from the Hub
if ! is_done 20_checksum; then
  status "20_checksum: reading the expected sha256 from Hugging Face"
  curl -s -m 60 "https://huggingface.co/api/models/$REPO/tree/main" | python3 -c "
import json,sys
for f in json.load(sys.stdin):
    if f.get('path')=='$FILE': print((f.get('lfs') or {})['oid'], f['size'])" > "models/$FILE.expected"
  read -r SHA SIZE < "models/$FILE.expected" || true
  [ -n "${SHA:-}" ] && [ -n "${SIZE:-}" ] || { status "FAILED 20_checksum: no sha from the Hub (rerun later)"; exit 1; }
  done_ 20_checksum
fi
read -r SHA SIZE < "models/$FILE.expected"

# ---------------------------------------------------------------- 30 download (resumes a partial file)
if ! is_done 30_download; then
  URL="https://huggingface.co/$REPO/resolve/main/$FILE"
  for attempt in 1 2 3 4 5 6; do
    have=$(stat -c %s "$MODEL.part" 2>/dev/null || echo 0)
    status "30_download: attempt $attempt, $((have/1048576)) of $((SIZE/1048576)) MB so far"
    curl -L -sS --fail --retry 5 --retry-delay 20 -C - -o "$MODEL.part" "$URL" >> "$LOG" 2>&1
    have=$(stat -c %s "$MODEL.part" 2>/dev/null || echo 0)
    [ "$have" = "$SIZE" ] && break
    sleep 60
  done
  [ "$(stat -c %s "$MODEL.part" 2>/dev/null)" = "$SIZE" ] || { status "FAILED 30_download: size mismatch (rerun to resume)"; exit 1; }
  done_ 30_download
fi

# ---------------------------------------------------------------- 40 verify
if ! is_done 40_verify; then
  status "40_verify: sha256 of the download"
  got=$(sha256sum "$MODEL.part" | cut -d' ' -f1)
  if [ "$got" != "$SHA" ]; then
    mv "$MODEL.part" "$MODEL.bad"; rm -f "$EXP/.done/30_download"
    status "FAILED 40_verify: checksum mismatch; moved to $FILE.bad, rerun to download again"; exit 1
  fi
  mv "$MODEL.part" "$MODEL"
  done_ 40_verify
fi

# ---------------------------------------------------------------- 50 wait for a quiet machine
if ! is_done 50_quiet; then
  while pgrep -f "$QUIET_PATTERN" >/dev/null; do
    status "50_quiet: waiting for the SNL training ($(pgrep -fc "$QUIET_PATTERN") processes) to finish before benchmarking"
    sleep 120
  done
  while awk '{exit !($1 > 1.0)}' /proc/loadavg; do
    status "50_quiet: waiting for load to fall below 1.0 (now $(cut -d' ' -f1 /proc/loadavg))"
    sleep 60
  done
  { echo "## quiet at $(date -Is)"; uptime; free -m; } >> logs/preflight.txt
  done_ 50_quiet
fi

# ---------------------------------------------------------------- 60 SSD read speed (no sudo: direct reads of the model file)
if ! is_done 60_ssd; then
  status "60_ssd: sequential read speed of the SSD (2 GB direct read of the model file)"
  dd if="$MODEL" of=/dev/null bs=4M count=512 iflag=direct 2>&1 | tail -1 > logs/ssd_read.txt
  cat logs/ssd_read.txt >> "$LOG"
  done_ 60_ssd
fi

# ---------------------------------------------------------------- 70 benchmark
if ! is_done 70_bench; then
  status "70_bench: loading the model with mmap (no mlock)"
  rm -f logs/bench_*.json logs/vmstat.txt
  vmstat 2 > logs/vmstat.txt & VM_PID=$!
  READ0=$(sda_read_mb); T0=$(date +%s)
  "$SERVER" -m "$MODEL" --host 127.0.0.1 --port $PORT -t 2 -c 2048 -np 1 \
      -ctk q8_0 -ctv q8_0 -fa on --reasoning-budget 0 --no-webui > logs/server.log 2>&1 &
  SRV_PID=$!
  guard() {  # stop the model if the machine runs short of memory
    while kill -0 "$SRV_PID" 2>/dev/null; do
      if [ "$(avail_mb)" -lt $MIN_AVAIL_MB ]; then
        echo "$(date -Is) guard: MemAvailable $(avail_mb) MB < $MIN_AVAIL_MB, stopping the model" >> "$LOG"
        kill "$SRV_PID"; touch "$EXP/logs/GUARD_TRIPPED"; break
      fi
      sleep 2
    done
  }
  guard & GUARD_PID=$!
  for i in $(seq 1 180); do   # up to 30 min to map and load
    curl -s -m 5 "http://127.0.0.1:$PORT/health" | grep -q '"ok"' && break
    kill -0 "$SRV_PID" 2>/dev/null || break
    sleep 10
  done
  LOAD_S=$(( $(date +%s) - T0 ))
  if ! curl -s -m 5 "http://127.0.0.1:$PORT/health" | grep -q '"ok"'; then
    kill $VM_PID 2>/dev/null; status "FAILED 70_bench: the model did not load (see logs/server.log; GUARD_TRIPPED means memory ran short)"; exit 1
  fi
  echo "{\"load_s\": $LOAD_S, \"ssd_read_mb_during_load\": $(( $(sda_read_mb) - READ0 ))}" > logs/bench_load.json
  for run in 1 2; do
    status "70_bench: run $run of 2 (128 tokens; run 1 is cold, run 2 warm)"
    R0=$(sda_read_mb)
    curl -s -m 3600 "http://127.0.0.1:$PORT/v1/chat/completions" -H 'Content-Type: application/json' \
      -d "{\"messages\":[{\"role\":\"user\",\"content\":\"$PROMPT /no_think\"}],\"max_tokens\":128,\"temperature\":0.6,\"cache_prompt\":false}" \
      > "logs/bench_run$run.json"
    echo "{\"ssd_read_mb\": $(( $(sda_read_mb) - R0 )), \"peak_rss_mb\": $(awk '/VmHWM/ {print int($2/1024)}' /proc/$SRV_PID/status 2>/dev/null || echo 0), \"avail_mb_after\": $(avail_mb)}" \
      > "logs/bench_run${run}_sys.json"
  done
  kill $VM_PID $GUARD_PID 2>/dev/null; kill "$SRV_PID"; wait "$SRV_PID" 2>/dev/null; SRV_PID=""
  [ -e logs/GUARD_TRIPPED ] && { status "FAILED 70_bench: memory guard stopped the model mid-run"; exit 1; }
  done_ 70_bench
fi

# ---------------------------------------------------------------- 80 summary
status "80_summary: writing RESULT.md"
python3 - "$EXP" <<'PY'
import json, sys, pathlib
e = pathlib.Path(sys.argv[1]); L = e / "logs"
load = json.loads((L / "bench_load.json").read_text())
out = ["# Result: Qwen3-30B-A3B IQ2_XS (9.14 GB) via mmap on the 2015 MBP", "",
       f"- Load (map + first touch): {load['load_s']} s, {load['ssd_read_mb_during_load']} MB read from the SSD",
       f"- SSD direct read: {(L / 'ssd_read.txt').read_text().strip()}", ""]
for run in (1, 2):
    try:
        r = json.loads((L / f"bench_run{run}.json").read_text()); s = json.loads((L / f"bench_run{run}_sys.json").read_text())
    except Exception as ex:
        out.append(f"- Run {run}: no result ({ex})"); continue
    t = r.get("timings", {}); text = r["choices"][0]["message"]["content"].strip()
    out += [f"## Run {run} ({'cold' if run == 1 else 'warm'})",
            f"- prompt: {t.get('prompt_n')} tokens at {t.get('prompt_per_second', 0):.2f} tok/s",
            f"- generation: {t.get('predicted_n')} tokens at {t.get('predicted_per_second', 0):.2f} tok/s",
            f"- SSD read during the run: {s['ssd_read_mb']} MB; peak RSS {s['peak_rss_mb']} MB; free after {s['avail_mb_after']} MB",
            "", "Output:", "", "> " + text.replace("\n", "\n> "), ""]
(e / "RESULT.md").write_text("\n".join(out) + "\n")
print("\n".join(out))
PY
done_ 80_summary
status "DONE: see ~/moe-exp/RESULT.md (score it against prediction.md)"
