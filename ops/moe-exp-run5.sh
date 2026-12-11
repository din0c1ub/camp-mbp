#!/usr/bin/env bash
# Round 5 (Rounds 34/34b, owner 2026-12-10): Qwen4-35B-A3B UD-IQ3_XXS on the 2015 MBP.
# Build current llama.cpp (CPU-only) in its own folder, download weights + n-gram table (kept on the SSD,
# lazy mode), smoke test, then the hidden-notes long-context tests at 8k/16k/32k (64k only if the 32k
# reading took under 3 hours). Each test's processed context is saved to ~/moe-exp/kv5/.
# Resumable: finished steps leave ~/moe-exp/.done5/<step>. Progress: ~/moe-exp/STATUS
#   systemd-run --user --unit=moe-exp5 --collect -p Nice=19 -p IOSchedulingClass=idle bash ~/moe-exp/run5.sh
set -uo pipefail

EXP="$HOME/moe-exp"
LCPP="$HOME/llama.cpp-qwen4"
SERVER="$LCPP/build/bin/llama-server"
REPO="unsloth/Qwen4-35B-A3B-GGUF"
QDIR="UD-IQ3_XXS"
F1="Qwen4-35B-A3B-UD-IQ3_XXS-00001-of-00002.gguf"   # weights
F2="Qwen4-35B-A3B-UD-IQ3_XXS-00002-of-00002.gguf"   # n-gram table (IQ4_NL), read per token from disk
MDIR="$EXP/models/qwen4"
MODEL="$MDIR/$F1"
PORT=8099
MIN_AVAIL_MB=500
MAX_SWAP_GROWTH_MB=1536
QUIET_PATTERN="b223_heads.py|snl-pilot"

cd "$EXP"; mkdir -p .done5 logs5 kv5 "$MDIR"
LOG="$EXP/logs5/run.log"
status() { echo "$(date -Is) $*" | tee -a "$LOG"; echo "$(date -Is) [round 5] $*" > "$EXP/STATUS"; }
done_() { touch "$EXP/.done5/$1"; }
is_done() { [ -e "$EXP/.done5/$1" ]; }
avail_mb() { awk '/MemAvailable/ {print int($2/1024)}' /proc/meminfo; }
swap_mb() { awk '/SwapTotal/ {t=$2} /SwapFree/ {f=$2} END {print int((t-f)/1024)}' /proc/meminfo; }
sda_read_mb() { awk '$3=="sda" {print int($6*512/1048576)}' /proc/diskstats; }
SRV_PID=""; GUARD_PID=""; VM_PID=""
cleanup() { kill $VM_PID $GUARD_PID 2>/dev/null; [ -n "$SRV_PID" ] && kill -9 "$SRV_PID" 2>/dev/null; true; }
trap cleanup EXIT
wait_quiet() {
  while pgrep -f "$QUIET_PATTERN" >/dev/null; do status "waiting for the SNL training to finish"; sleep 120; done
  while awk '{exit !($1 > 1.5)}' /proc/loadavg; do status "waiting for load < 1.5 (now $(cut -d' ' -f1 /proc/loadavg))"; sleep 60; done
}

# ---- B10 build current llama.cpp (CPU-only), separate from the camp-era build
if ! is_done B10_build; then
  status "B10_build: fetching and building current llama.cpp (CPU-only); about 30-60 min on 2 cores"
  [ -d "$LCPP/.git" ] || git clone -q --depth 1 https://github.com/ggml-org/llama.cpp.git "$LCPP" >> "$LOG" 2>&1 || { status "FAILED B10_build: clone"; exit 1; }
  git -C "$LCPP" log -1 --format="llama.cpp %h %ci %s" >> "$LOG"
  grep -rqi "qwen4" "$LCPP/src/llama-arch.cpp" || { status "FAILED B10_build: this llama.cpp has no Qwen4 support"; exit 1; }
  ( cd "$LCPP" && cmake -B build -DGGML_CUDA=OFF -DLLAMA_CURL=OFF -DGGML_NATIVE=ON -DCMAKE_BUILD_TYPE=Release >> "$EXP/logs5/build.log" 2>&1 \
      && cmake --build build -j 2 --target llama-server >> "$EXP/logs5/build.log" 2>&1 ) \
    || { status "FAILED B10_build: see logs5/build.log"; tail -20 logs5/build.log >> "$LOG"; exit 1; }
  [ -x "$SERVER" ] || { status "FAILED B10_build: no llama-server binary"; exit 1; }
  "$SERVER" --version >> "$LOG" 2>&1
  "$SERVER" --help > logs5/server-help.txt 2>&1
  done_ B10_build
fi
HELP="$EXP/logs5/server-help.txt"
EXTRA=()
grep -q -- "--no-repack" "$HELP" && EXTRA+=(--no-repack)
grep -q -- "--cache-ram" "$HELP" && EXTRA+=(--cache-ram 0)
grep -q -- "--reasoning " "$HELP" && EXTRA+=(--reasoning off)

# ---- B20 download weights + n-gram table (resumable, sha256-checked)
if ! is_done B20_download; then
  curl -s -m 60 "https://huggingface.co/api/models/$REPO/tree/main/$QDIR" | python3 -c "
import json,sys
for f in json.load(sys.stdin): print(f['path'].split('/')[-1], (f.get('lfs') or {}).get('oid',''), f.get('size',0))" > "$MDIR/expected.txt"
  for F in "$F1" "$F2"; do
    read -r _ SHA SIZE < <(grep "^$F " "$MDIR/expected.txt")
    [ -n "${SHA:-}" ] || { status "FAILED B20_download: no checksum for $F"; exit 1; }
    if [ "$(stat -c %s "$MDIR/$F" 2>/dev/null)" != "$SIZE" ]; then
      for attempt in 1 2 3 4 5 6; do
        have=$(stat -c %s "$MDIR/$F.part" 2>/dev/null || echo 0); [ "$have" = "$SIZE" ] && break
        status "B20_download: $F attempt $attempt, $((have/1048576)) of $((SIZE/1048576)) MB"
        curl -L -sS --fail --retry 5 --retry-delay 20 -C - -o "$MDIR/$F.part" "https://huggingface.co/$REPO/resolve/main/$QDIR/$F" >> "$LOG" 2>&1
        sleep 5
      done
      [ "$(stat -c %s "$MDIR/$F.part" 2>/dev/null)" = "$SIZE" ] || { status "FAILED B20_download: $F incomplete (rerun to resume)"; exit 1; }
      status "B20_download: verifying $F"
      [ "$(sha256sum "$MDIR/$F.part" | cut -d' ' -f1)" = "$SHA" ] || { mv "$MDIR/$F.part" "$MDIR/$F.bad"; status "FAILED B20_download: $F checksum mismatch"; exit 1; }
      mv "$MDIR/$F.part" "$MDIR/$F"
    fi
  done
  done_ B20_download
fi

# start_server <label> <ctx>  -> sets SRV_PID, starts guard and vmstat
start_server() {
  local label=$1 ctx=$2
  rm -f "logs5/${label}"_* logs5/GUARD_TRIPPED
  vmstat 5 > "logs5/${label}_vmstat.txt" & VM_PID=$!
  local swap0; swap0=$(swap_mb)
  "$SERVER" -m "$MODEL" --host 127.0.0.1 --port $PORT -t 4 -c "$ctx" -np 1 -b 512 -ub 512 -fa on \
      -ctk q8_0 -ctv q8_0 --no-webui --slot-save-path "$EXP/kv5/" "${EXTRA[@]}" > "logs5/${label}_server.log" 2>&1 &
  SRV_PID=$!
  ( while kill -0 "$SRV_PID" 2>/dev/null; do
      if [ "$(avail_mb)" -lt $MIN_AVAIL_MB ] || [ $(( $(swap_mb) - swap0 )) -gt $MAX_SWAP_GROWTH_MB ]; then
        echo "$(date -Is) guard: MemAvailable $(avail_mb) MB, swap +$(( $(swap_mb) - swap0 )) MB, killing the model" >> "$LOG"
        kill -9 "$SRV_PID"; touch logs5/GUARD_TRIPPED; break
      fi
      awk '/VmHWM/ {print int($2/1024)}' /proc/$SRV_PID/status > "logs5/${label}_peak_rss.txt" 2>/dev/null
      echo $(( $(swap_mb) - swap0 )) >> "logs5/${label}_swap_growth.txt"
      prog=$(grep -o "progress = [0-9.]*, t = [0-9.]* s / [0-9.]* tokens per second" "logs5/${label}_server.log" 2>/dev/null | tail -1)
      [ -n "$prog" ] && echo "$(date -Is) [round 5] $label: reading, $prog" > "$EXP/STATUS"
      sleep 5; done ) & GUARD_PID=$!
  for i in $(seq 1 180); do
    curl -s -m 5 "http://127.0.0.1:$PORT/health" | grep -q '"ok"' && return 0
    kill -0 "$SRV_PID" 2>/dev/null || break; sleep 10
  done
  return 1
}
stop_server() {
  local label=$1 r0=$2 t0=$3
  local peak swapmax; peak=$(cat "logs5/${label}_peak_rss.txt" 2>/dev/null); swapmax=$(sort -n "logs5/${label}_swap_growth.txt" 2>/dev/null | tail -1)
  echo "{\"ssd_read_mb\": $(( $(sda_read_mb) - r0 )), \"peak_rss_mb\": ${peak:-0}, \"max_swap_growth_mb\": ${swapmax:-0}, \"wall_s\": $(( $(date +%s) - t0 ))}" > "logs5/${label}_sys.json"
  cleanup; wait "$SRV_PID" 2>/dev/null; SRV_PID=""; GUARD_PID=""; VM_PID=""
}

# ---- B30 smoke test
if ! is_done B30_smoke; then
  wait_quiet
  status "B30_smoke: loading Qwen4 (n-gram table lazy from the SSD; flags: ${EXTRA[*]})"
  r0=$(sda_read_mb); t0=$(date +%s)
  start_server smoke 4096 || { cleanup; status "FAILED B30_smoke: model did not load (logs5/smoke_server.log)"; exit 1; }
  echo "{\"load_s\": $(( $(date +%s) - t0 ))}" > logs5/smoke_load.json
  for run in 1 2; do
    status "B30_smoke: run $run of 2"
    curl -s -m 7200 "http://127.0.0.1:$PORT/v1/chat/completions" -H 'Content-Type: application/json' -d '{"messages":[{"role":"user","content":"Explain why sparse MoE models stream better from SSD than dense models in 4 sentences."}],"max_tokens":128,"temperature":0.7,"top_p":0.8,"top_k":20,"presence_penalty":1.5,"seed":42,"cache_prompt":false}' > "logs5/smoke_run$run.json"
  done
  stop_server smoke "$r0" "$t0"
  [ -e logs5/GUARD_TRIPPED ] && { status "FAILED B30_smoke: memory guard stopped the model"; exit 1; }
  python3 -c "import json;r=json.load(open('logs5/smoke_run2.json'));t=r['timings'];print('smoke run 2:',round(t['prompt_per_second'],2),'tok/s reading,',round(t['predicted_per_second'],2),'tok/s writing')" >> "$LOG" 2>&1 \
    || { status "FAILED B30_smoke: no answer (see logs5/smoke_run2.json)"; exit 1; }
  done_ B30_smoke
fi

# ---- B40 long-context tests
run_test() {
  local name=$1 ctx=$2 hay=$3
  is_done "$name" && return 0
  wait_quiet
  status "$name: starting the model (-c $ctx)"
  local r0; r0=$(sda_read_mb); local t0; t0=$(date +%s)
  start_server "$name" "$ctx" || { cleanup; status "FAILED $name: model did not load (logs5/${name}_server.log)"; exit 1; }
  status "$name: reading ~$hay tokens of text, then answering"
  python3 - "$EXP" "$name" "$hay" "$PORT" <<'PY'
import json, sys, time, urllib.request, pathlib
exp, name, hay, port = pathlib.Path(sys.argv[1]), sys.argv[2], int(sys.argv[3]), sys.argv[4]
L = exp / "logs5"
def call(path, body, timeout=60):
    req = urllib.request.Request(f"http://127.0.0.1:{port}{path}", json.dumps(body).encode(), {"Content-Type": "application/json"})
    return json.load(urllib.request.urlopen(req, timeout=timeout))
def ntok(text): return len(call("/tokenize", {"content": text}, 600)["tokens"])
book = (exp / "models" / "sherlock-1661.txt").read_text(encoding="utf-8", errors="replace")
start = book.find("A SCANDAL IN BOHEMIA"); book = book[start if start > 0 else 0:]
NOTES = [(0.10, "Camp note: the brass key to the boathouse is kept inside a blue teapot on the third shelf."),
         (0.50, "Camp note: the night watchman is named Orrin Talbot, and he only drinks chicory coffee."),
         (0.90, "Camp note: the password for the lookout tower is heron-forty-two.")]
chars = int(hay * 3.9)
for _ in range(4):
    body = book[:chars]; n = ntok(body)
    if abs(n - hay) <= hay * 0.02: break
    chars = int(chars * hay / n)
paras = body.split("\n\n")
for frac, note in sorted(NOTES, reverse=True):
    paras.insert(max(1, int(len(paras) * frac)), note)
text = "\n\n".join(paras)
Q = ("Answer these questions using only the text above. Answer briefly, one numbered line each.\n"
     "1. Where is the brass key to the boathouse kept?\n"
     "2. What is the night watchman's name, and what does he drink?\n"
     "3. What is the password for the lookout tower?\n"
     "4. Which camp note appears first in the text: the boathouse key, the night watchman, or the lookout password?")
prompt = "Below is a long text with a few short camp notes hidden in it.\n\n<text>\n" + text + "\n</text>\n\n" + Q
t0 = time.time()
r = call("/v1/chat/completions", {"messages": [{"role": "user", "content": prompt}], "max_tokens": 200,
                                  "temperature": 0.7, "top_p": 0.8, "top_k": 20, "presence_penalty": 1.5, "seed": 42,
                                  "cache_prompt": False}, timeout=72 * 3600)
wall = time.time() - t0
ans = r["choices"][0]["message"]["content"].strip(); a = ans.lower()
lines = {int(l.strip()[0]): l.lower() for l in ans.splitlines() if l.strip()[:1].isdigit()}
q4 = lines.get(4, a)
score = {"key_teapot": "teapot" in a,
         "watchman_name_drink": "orrin" in a and "talbot" in a and "chicory" in a,
         "password": "heron-forty-two" in a or "heron forty two" in a or "heron-42" in a,
         "order_key_first": ("key" in q4 or "boathouse" in q4) and "watchman" not in q4 and "password" not in q4}
t = r.get("timings", {})
out = {"test": name, "prompt_tokens": t.get("prompt_n"), "prompt_tok_s": t.get("prompt_per_second"),
       "gen_tokens": t.get("predicted_n"), "gen_tok_s": t.get("predicted_per_second"), "wall_s": round(wall),
       "score": score, "correct": sum(score.values()), "answer": ans}
(L / f"{name}_result.json").write_text(json.dumps(out, indent=1))
print(json.dumps({k: v for k, v in out.items() if k != "answer"}))
PY
  local rc=$?
  if [ $rc -eq 0 ]; then
    status "$name: saving the processed context to kv5/$name.bin"
    curl -s -m 3600 -X POST "http://127.0.0.1:$PORT/slots/0?action=save" -H 'Content-Type: application/json' \
      -d "{\"filename\": \"$name.bin\"}" > "logs5/${name}_slot_save.json"
    ls -la "$EXP/kv5/$name.bin" >> "$LOG" 2>&1
  fi
  stop_server "$name" "$r0" "$t0"
  [ -e logs5/GUARD_TRIPPED ] && { status "FAILED $name: memory guard stopped the model"; exit 1; }
  [ $rc -eq 0 ] || { status "FAILED $name: the request failed (see logs5/run.log)"; exit 1; }
  done_ "$name"
}
reading_s() { python3 -c "import json;r=json.load(open('$EXP/logs5/$1_result.json'));print(int(r['prompt_tokens']/r['prompt_tok_s']))" 2>/dev/null || echo 999999; }

run_test q4_ctx08k  8192  7500
run_test q4_ctx16k 16384 15500
run_test q4_ctx32k 32768 31500
R32=$(reading_s q4_ctx32k)
if [ "$R32" -lt 10800 ]; then
  run_test q4_ctx64k 65536 63000
else
  status "skipping 64k: the 32k reading took $((R32/60)) min (limit 180)"; echo "$R32" > logs5/skip64k.txt
fi

status "summary: writing RESULT5.md"
python3 - "$EXP" <<'PY'
import json, sys, pathlib
e = pathlib.Path(sys.argv[1]); L = e / "logs5"
out = ["# Result, round 5: Qwen4-35B-A3B UD-IQ3_XXS on the 2015 MBP", "",
       "Current llama.cpp, CPU-only, 4 threads, turbo off; n-gram table lazy from the SSD; reasoning off.", ""]
try:
    s = json.loads((L / "smoke_run2.json").read_text()); t = s["timings"]
    out += [f"- Smoke test (warm): reading {t['prompt_per_second']:.2f} tok/s, writing {t['predicted_per_second']:.2f} tok/s", "",
            "> " + s["choices"][0]["message"]["content"].strip().replace("\n", "\n> "), ""]
except Exception as ex:
    out.append(f"- Smoke test: no result ({ex})")
out += ["| Test | Prompt tokens | Read speed | Write speed | Correct | Wall | Peak RSS | Swap growth | Saved KV |", "|---|---|---|---|---|---|---|---|---|"]
answers = []
for n in ("q4_ctx08k", "q4_ctx16k", "q4_ctx32k", "q4_ctx64k"):
    f = L / f"{n}_result.json"
    if not f.exists(): out.append(f"| {n} | not run | | | | | | | |"); continue
    r = json.loads(f.read_text()); s = json.loads((L / f"{n}_sys.json").read_text())
    kv = e / "kv5" / f"{n}.bin"; kvs = f"{kv.stat().st_size/1e6:.0f} MB" if kv.exists() else "-"
    out.append(f"| {n} | {r['prompt_tokens']} | {r['prompt_tok_s']:.2f} tok/s | {r['gen_tok_s']:.2f} tok/s | {r['correct']}/4 "
               f"| {r['wall_s']//60} min | {s['peak_rss_mb']} MB | {s['max_swap_growth_mb']} MB | {kvs} |")
    answers += [f"## {n}: {', '.join(k for k, v in r['score'].items() if not v) or 'all correct'}", "", "> " + r["answer"].replace("\n", "\n> "), ""]
(e / "RESULT5.md").write_text("\n".join(out + [""] + answers) + "\n"); print("\n".join(out))
PY
done_ summary
status "DONE: see ~/moe-exp/RESULT5.md (score it against prediction5.md)"
