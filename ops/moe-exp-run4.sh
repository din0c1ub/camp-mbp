#!/usr/bin/env bash
# Round 4 (Round 32 Q1+Q2, owner 2026-12-10): long context and coherence on Qwen3-30B-A3B Q4_K_M,
# llama.cpp --no-repack, 4 threads. Tests: 8k, 16k, 32k native (q8_0 KV), 64k with YaRN x2 (q4_0 KV).
# Each test hides three camp notes at 10/50/90% of a public-domain text and asks for them plus their order.
# Resumable: finished tests leave ~/moe-exp/.done4/<test>. Progress: ~/moe-exp/STATUS
#   systemd-run --user --unit=moe-exp4 --collect -p Nice=19 -p IOSchedulingClass=idle bash ~/moe-exp/run4.sh
set -uo pipefail

EXP="$HOME/moe-exp"
Q4="$EXP/models/Qwen_Qwen3-30B-A3B-Q4_K_M.gguf"
SERVER="$HOME/camp-mbp/runtime/llama.cpp/build/bin/llama-server"
BOOK_URL="https://www.gutenberg.org/cache/epub/1661/pg1661.txt"
BOOK="$EXP/models/sherlock-1661.txt"
PORT=8099
MIN_AVAIL_MB=500
MAX_SWAP_GROWTH_MB=1536
QUIET_PATTERN="b223_heads.py|snl-pilot"

cd "$EXP"; mkdir -p .done4 logs4 kv
LOG="$EXP/logs4/run.log"
status() { echo "$(date -Is) $*" | tee -a "$LOG"; echo "$(date -Is) [round 4] $*" > "$EXP/STATUS"; }
done_() { touch "$EXP/.done4/$1"; }
is_done() { [ -e "$EXP/.done4/$1" ]; }
avail_mb() { awk '/MemAvailable/ {print int($2/1024)}' /proc/meminfo; }
swap_mb() { awk '/SwapTotal/ {t=$2} /SwapFree/ {f=$2} END {print int((t-f)/1024)}' /proc/meminfo; }
sda_read_mb() { awk '$3=="sda" {print int($6*512/1048576)}' /proc/diskstats; }
SRV_PID=""; GUARD_PID=""; VM_PID=""
cleanup() { kill $VM_PID $GUARD_PID 2>/dev/null; [ -n "$SRV_PID" ] && kill -9 "$SRV_PID" 2>/dev/null; true; }
trap cleanup EXIT

wait_quiet() {
  while pgrep -f "$QUIET_PATTERN" >/dev/null; do status "waiting for the SNL training to finish"; sleep 120; done
  while awk '{exit !($1 > 1.0)}' /proc/loadavg; do status "waiting for load < 1.0 (now $(cut -d' ' -f1 /proc/loadavg))"; sleep 60; done
}

[ -f "$Q4" ] || { status "FAILED: $Q4 missing"; exit 1; }
if [ ! -s "$BOOK" ]; then
  status "fetching the haystack text (Project Gutenberg #1661)"
  curl -L -sS --fail -o "$BOOK.part" "$BOOK_URL" && mv "$BOOK.part" "$BOOK" || { status "FAILED: could not fetch $BOOK_URL"; exit 1; }
fi

# test <name> <ctx> <haystack_tokens> <extra server flags...>
run_test() {
  local name=$1 ctx=$2 hay=$3; shift 3
  is_done "$name" && return 0
  wait_quiet
  status "$name: starting the model (-c $ctx $*)"
  rm -f "logs4/${name}"_* logs4/GUARD_TRIPPED
  vmstat 5 > "logs4/${name}_vmstat.txt" & VM_PID=$!
  local r0; r0=$(sda_read_mb); local swap0; swap0=$(swap_mb)
  "$SERVER" -m "$Q4" --no-repack --host 127.0.0.1 --port $PORT -t 4 -c "$ctx" -np 1 -b 512 -ub 512 \
      -fa on --reasoning-budget 0 --no-webui --cache-ram 0 --slot-save-path "$EXP/kv/" "$@" > "logs4/${name}_server.log" 2>&1 &
  SRV_PID=$!
  ( while kill -0 "$SRV_PID" 2>/dev/null; do
      if [ "$(avail_mb)" -lt $MIN_AVAIL_MB ] || [ $(( $(swap_mb) - swap0 )) -gt $MAX_SWAP_GROWTH_MB ]; then
        echo "$(date -Is) guard: MemAvailable $(avail_mb) MB, swap +$(( $(swap_mb) - swap0 )) MB, killing the model" >> "$LOG"
        kill -9 "$SRV_PID"; touch logs4/GUARD_TRIPPED; break
      fi
      awk '/VmHWM/ {print int($2/1024)}' /proc/$SRV_PID/status > "logs4/${name}_peak_rss.txt" 2>/dev/null
      echo $(( $(swap_mb) - swap0 )) >> "logs4/${name}_swap_growth.txt"
      prog=$(grep -o "progress = [0-9.]*, t = [0-9.]* s / [0-9.]* tokens per second" "logs4/${name}_server.log" 2>/dev/null | tail -1)
      [ -n "$prog" ] && echo "$(date -Is) [round 4] $name: reading the text, $prog" > "$EXP/STATUS"
      sleep 5; done ) & GUARD_PID=$!
  for i in $(seq 1 180); do
    curl -s -m 5 "http://127.0.0.1:$PORT/health" | grep -q '"ok"' && break
    kill -0 "$SRV_PID" 2>/dev/null || break; sleep 10
  done
  if ! curl -s -m 5 "http://127.0.0.1:$PORT/health" | grep -q '"ok"'; then
    cleanup; SRV_PID=""; status "FAILED $name: model did not load (logs4/${name}_server.log)"; exit 1
  fi
  status "$name: reading ~$hay tokens of text, then answering (this is the slow part)"
  local t0; t0=$(date +%s)
  python3 - "$EXP" "$name" "$hay" "$PORT" <<'PY'
import json, sys, time, urllib.request, pathlib
exp, name, hay, port = pathlib.Path(sys.argv[1]), sys.argv[2], int(sys.argv[3]), sys.argv[4]
L = exp / "logs4"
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
for _ in range(4):   # trim the text to the token budget, measured with the model's own tokenizer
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
prompt = "Below is a long text with a few short camp notes hidden in it.\n\n<text>\n" + text + "\n</text>\n\n" + Q + " /no_think"
t0 = time.time()
r = call("/v1/chat/completions", {"messages": [{"role": "user", "content": prompt}], "max_tokens": 200,
                                  "temperature": 0, "cache_prompt": False}, timeout=72 * 3600)  # 32k ~13 h, 64k ~2 days on this CPU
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
  if [ $rc -eq 0 ]; then   # Round 33 Q2: keep the processed context on the SSD so later questions skip the reading
    status "$name: saving the processed context to kv/$name.bin"
    curl -s -m 3600 -X POST "http://127.0.0.1:$PORT/slots/0?action=save" -H 'Content-Type: application/json' \
      -d "{\"filename\": \"$name.bin\"}" > "logs4/${name}_slot_save.json"
    ls -la "$EXP/kv/$name.bin" >> "$LOG" 2>&1
  fi
  local peak swapmax; peak=$(cat "logs4/${name}_peak_rss.txt" 2>/dev/null); swapmax=$(sort -n "logs4/${name}_swap_growth.txt" 2>/dev/null | tail -1)
  echo "{\"ssd_read_mb\": $(( $(sda_read_mb) - r0 )), \"peak_rss_mb\": ${peak:-0}, \"max_swap_growth_mb\": ${swapmax:-0}, \"wall_s\": $(( $(date +%s) - t0 ))}" > "logs4/${name}_sys.json"
  cleanup; wait "$SRV_PID" 2>/dev/null; SRV_PID=""; GUARD_PID=""; VM_PID=""
  [ -e logs4/GUARD_TRIPPED ] && { status "FAILED $name: memory guard stopped the model (later tests not run)"; exit 1; }
  [ $rc -eq 0 ] || { status "FAILED $name: the request failed (see logs4/run.log)"; exit 1; }
  done_ "$name"
}

run_test ctx08k  8192  7500  -ctk q8_0 -ctv q8_0
run_test ctx16k 16384 15500  -ctk q8_0 -ctv q8_0
run_test ctx32k 32768 31500  -ctk q8_0 -ctv q8_0
# ctx64k (YaRN x2, q4_0 KV) dropped by the owner in Round 33: ~2 days of reading on this CPU.

status "summary: writing RESULT4.md"
python3 - "$EXP" <<'PY'
import json, sys, pathlib
e = pathlib.Path(sys.argv[1]); L = e / "logs4"
out = ["# Result, round 4: long context and coherence, Qwen3-30B-A3B Q4_K_M on the 2015 MBP", "",
       "llama.cpp --no-repack, 4 threads, turbo off. Three camp notes hidden at 10/50/90% of The Adventures of Sherlock Holmes; 4 questions; greedy.", "",
       "| Test | Prompt tokens | Read speed | Write speed | Correct | Wall | Peak RSS | Swap growth |", "|---|---|---|---|---|---|---|---|"]
answers = []
for n in ("ctx08k", "ctx16k", "ctx32k", "ctx64k"):
    f = L / f"{n}_result.json"
    if not f.exists(): out.append(f"| {n} | not run | | | | | | |"); continue
    r = json.loads(f.read_text()); s = json.loads((L / f"{n}_sys.json").read_text())
    out.append(f"| {n} | {r['prompt_tokens']} | {r['prompt_tok_s']:.2f} tok/s | {r['gen_tok_s']:.2f} tok/s | {r['correct']}/4 "
               f"| {r['wall_s']//60} min | {s['peak_rss_mb']} MB | {s['max_swap_growth_mb']} MB |")
    answers += [f"## {n}: {', '.join(k for k, v in r['score'].items() if not v) or 'all correct'}", "", "> " + r["answer"].replace("\n", "\n> "), ""]
(e / "RESULT4.md").write_text("\n".join(out + [""] + answers) + "\n"); print("\n".join(out))
PY
done_ summary
status "DONE: see ~/moe-exp/RESULT4.md (score it against prediction4.md)"
