#!/usr/bin/env bash
# Round 6 (Round 35, owner 2026-12-11): Qwen4-35B-A3B UD-IQ3_XXS on the 2015 MBP, two follow-ups to round 5.
#  A  reuse: reload the saved 32k reading (kv5/q4_ctx32k.bin) and ask 4 NEW questions two ways:
#       A1 "continue" = the old conversation plus a new turn (whole cache is a prefix, nothing to roll back)
#       A2 "branch"   = the same text with new questions in place of the old ones (needs a rollback to a checkpoint)
#  B  retrieval: the 64k text (same hidden notes) cut into chunks, embedded on mba-server (nomic-embed),
#     top chunks per question go to Qwen4 in a short prompt; old and new question sets.
# Resumable: finished steps leave ~/moe-exp/.done6/<step>. Progress: ~/moe-exp/STATUS
#   systemd-run --user --unit=moe-exp6 --collect -p Nice=19 -p IOSchedulingClass=idle bash ~/moe-exp/run6.sh
# The embedding URL is read from ~/moe-exp/embed_url (kept out of the repo).
set -uo pipefail

EXP="$HOME/moe-exp"
SERVER="$HOME/llama.cpp-qwen4/build/bin/llama-server"
MODEL="$EXP/models/qwen4/Qwen4-35B-A3B-UD-IQ3_XXS-00001-of-00002.gguf"
EMBED_URL="${EMBED_URL:-$(cat "$EXP/embed_url" 2>/dev/null)}"
PORT=8099
MIN_AVAIL_MB=500
MAX_SWAP_GROWTH_MB=1536
QUIET_PATTERN="b223_heads.py|snl-pilot"

cd "$EXP"; mkdir -p .done6 logs6 kv6
LOG="$EXP/logs6/run.log"
status() { echo "$(date -Is) $*" | tee -a "$LOG"; echo "$(date -Is) [round 6] $*" > "$EXP/STATUS"; }
done_() { touch "$EXP/.done6/$1"; }
is_done() { [ -e "$EXP/.done6/$1" ]; }
avail_mb() { awk '/MemAvailable/ {print int($2/1024)}' /proc/meminfo; }
swap_mb() { awk '/SwapTotal/ {t=$2} /SwapFree/ {f=$2} END {print int((t-f)/1024)}' /proc/meminfo; }
SRV_PID=""; GUARD_PID=""
cleanup() { kill $GUARD_PID 2>/dev/null; [ -n "$SRV_PID" ] && kill -9 "$SRV_PID" 2>/dev/null; true; }
trap cleanup EXIT
wait_quiet() {
  while pgrep -f "$QUIET_PATTERN" >/dev/null; do status "waiting for the SNL training to finish"; sleep 120; done
  while awk '{exit !($1 > 1.5)}' /proc/loadavg; do status "waiting for load < 1.5 (now $(cut -d' ' -f1 /proc/loadavg))"; sleep 60; done
}
HELP="$EXP/logs5/server-help.txt"
EXTRA=()
grep -q -- "--no-repack" "$HELP" && EXTRA+=(--no-repack)
grep -q -- "--cache-ram" "$HELP" && EXTRA+=(--cache-ram 0)
grep -q -- "--reasoning " "$HELP" && EXTRA+=(--reasoning off)

start_server() {
  local label=$1 ctx=$2
  rm -f "logs6/${label}"_* logs6/GUARD_TRIPPED
  local swap0; swap0=$(swap_mb)
  "$SERVER" -m "$MODEL" --host 127.0.0.1 --port $PORT -t 4 -c "$ctx" -np 1 -b 512 -ub 512 -fa on \
      -ctk q8_0 -ctv q8_0 --no-webui --slot-save-path "$EXP/kv5/" "${EXTRA[@]}" > "logs6/${label}_server.log" 2>&1 &
  SRV_PID=$!
  ( while kill -0 "$SRV_PID" 2>/dev/null; do
      if [ "$(avail_mb)" -lt $MIN_AVAIL_MB ] || [ $(( $(swap_mb) - swap0 )) -gt $MAX_SWAP_GROWTH_MB ]; then
        echo "$(date -Is) guard: MemAvailable $(avail_mb) MB, swap +$(( $(swap_mb) - swap0 )) MB, killing the model" >> "$LOG"
        kill -9 "$SRV_PID"; touch logs6/GUARD_TRIPPED; break
      fi
      echo $(( $(swap_mb) - swap0 )) >> "logs6/${label}_swap_growth.txt"
      sleep 5; done ) & GUARD_PID=$!
  for i in $(seq 1 180); do
    curl -s -m 5 "http://127.0.0.1:$PORT/health" | grep -q '"ok"' && return 0
    kill -0 "$SRV_PID" 2>/dev/null || break; sleep 10
  done
  return 1
}
stop_server() { cleanup; wait "$SRV_PID" 2>/dev/null; SRV_PID=""; GUARD_PID=""; }

# ---- shared Python helpers (prompt rebuilt exactly as in round 5)
cat > "$EXP/logs6/common.py" <<'PY'
import json, time, urllib.request, pathlib
EXP = pathlib.Path.home() / "moe-exp"; PORT = 8099
def call(path, body, timeout=60, base=f"http://127.0.0.1:{PORT}"):
    req = urllib.request.Request(base + path, json.dumps(body).encode(), {"Content-Type": "application/json"})
    return json.load(urllib.request.urlopen(req, timeout=timeout))
def ntok(text): return len(call("/tokenize", {"content": text}, 600)["tokens"])
NOTES = [(0.10, "Camp note: the brass key to the boathouse is kept inside a blue teapot on the third shelf."),
         (0.50, "Camp note: the night watchman is named Orrin Talbot, and he only drinks chicory coffee."),
         (0.90, "Camp note: the password for the lookout tower is heron-forty-two.")]
def haystack(hay):
    book = (EXP / "models" / "sherlock-1661.txt").read_text(encoding="utf-8", errors="replace")
    start = book.find("A SCANDAL IN BOHEMIA"); book = book[start if start > 0 else 0:]
    chars = int(hay * 3.9)
    for _ in range(4):
        body = book[:chars]; n = ntok(body)
        if abs(n - hay) <= hay * 0.02: break
        chars = int(chars * hay / n)
    paras = body.split("\n\n")
    for frac, note in sorted(NOTES, reverse=True):
        paras.insert(max(1, int(len(paras) * frac)), note)
    return "\n\n".join(paras)
HEAD = "Below is a long text with a few short camp notes hidden in it.\n\n<text>\n"
Q_OLD = ("Answer these questions using only the text above. Answer briefly, one numbered line each.\n"
         "1. Where is the brass key to the boathouse kept?\n"
         "2. What is the night watchman's name, and what does he drink?\n"
         "3. What is the password for the lookout tower?\n"
         "4. Which camp note appears first in the text: the boathouse key, the night watchman, or the lookout password?")
Q_NEW = ("Answer these questions using only the text above. Answer briefly, one numbered line each.\n"
         "1. What colour is the teapot that holds the boathouse key?\n"
         "2. In the first story, what does Sherlock Holmes always call Irene Adler?\n"
         "3. What is the title of the second story in the text?\n"
         "4. Which camp note appears last in the text: the boathouse key, the night watchman, or the lookout password?")
SAMPLING = {"temperature": 0.7, "top_p": 0.8, "top_k": 20, "presence_penalty": 1.5, "seed": 42}
def lines_of(ans):
    return {int(l.strip()[0]): l.lower() for l in ans.splitlines() if l.strip()[:1].isdigit()}
def score_old(ans):
    a = ans.lower(); q4 = lines_of(ans).get(4, a)
    return {"key_teapot": "teapot" in a,
            "watchman_name_drink": "orrin" in a and "talbot" in a and "chicory" in a,
            "password": "heron-forty-two" in a or "heron forty two" in a or "heron-42" in a,
            "order_key_first": ("key" in q4 or "boathouse" in q4) and "watchman" not in q4 and "password" not in q4}
def score_new(ans):
    a = ans.lower(); L = lines_of(ans); q4 = L.get(4, a)
    return {"teapot_blue": "blue" in L.get(1, a),
            "the_woman": "the woman" in L.get(2, a),
            "second_story": "red-headed" in L.get(3, a) or "red headed" in L.get(3, a),
            "order_password_last": ("password" in q4 or "lookout" in q4) and "watchman" not in q4 and "boathouse" not in q4}
def ask(messages, timeout, cache=True, max_tokens=200):
    t0 = time.time()
    r = call("/v1/chat/completions", dict(messages=messages, max_tokens=max_tokens, cache_prompt=cache, **SAMPLING), timeout=timeout)
    return r, time.time() - t0
PY

# ---- A reuse the saved 32k reading
reuse_branch() {   # $1 = A1 or A2
  local name=$1
  is_done "$name" && return 0
  wait_quiet
  status "$name: starting the model (-c 32768) and restoring kv5/q4_ctx32k.bin"
  local t0; t0=$(date +%s)
  start_server "$name" 32768 || { cleanup; status "FAILED $name: model did not load"; exit 1; }
  local t1; t1=$(date +%s)
  curl -s -m 1800 -X POST "http://127.0.0.1:$PORT/slots/0?action=restore" -H 'Content-Type: application/json' \
    -d '{"filename": "q4_ctx32k.bin"}' > "logs6/${name}_restore.json"
  local t2; t2=$(date +%s)
  echo "{\"load_s\": $((t1-t0)), \"restore_s\": $((t2-t1))}" > "logs6/${name}_times.json"
  status "$name: restored in $((t2-t1)) s ($(head -c 200 logs6/${name}_restore.json)); asking the new questions (30 min limit)"
  python3 - "$name" <<'PY'
import json, sys, socket
sys.path.insert(0, str(__import__("pathlib").Path.home() / "moe-exp" / "logs6"))
from common import *
name = sys.argv[1]
text = haystack(31500)
old = json.loads((EXP / "logs5" / "q4_ctx32k_result.json").read_text())
if name == "A1":
    msgs = [{"role": "user", "content": HEAD + text + "\n</text>\n\n" + Q_OLD},
            {"role": "assistant", "content": old["answer"]},
            {"role": "user", "content": Q_NEW.replace("the text above", "the text in my first message")}]
else:
    msgs = [{"role": "user", "content": HEAD + text + "\n</text>\n\n" + Q_NEW}]
out = {"test": name}
try:
    r, wall = ask(msgs, timeout=1800)
    t = r.get("timings", {}); ans = r["choices"][0]["message"]["content"].strip(); s = score_new(ans)
    out.update(prompt_tokens_processed=t.get("prompt_n"), cached_tokens=t.get("cache_n"), prompt_tok_s=t.get("prompt_per_second"),
               gen_tok_s=t.get("predicted_per_second"), wall_s=round(wall), score=s, correct=sum(s.values()), answer=ans)
except (socket.timeout, TimeoutError, OSError) as ex:
    out.update(timed_out=True, error=str(ex), note="no answer within 30 min: the saved reading was not reused (full re-read)")
(EXP / "logs6" / f"{name}_result.json").write_text(json.dumps(out, indent=1))
print(json.dumps({k: v for k, v in out.items() if k != "answer"}))
PY
  grep -iE "checkpoint|restor|cache|n_past" "logs6/${name}_server.log" | tail -12 >> "$LOG"
  stop_server
  [ -e logs6/GUARD_TRIPPED ] && { status "FAILED $name: memory guard stopped the model"; exit 1; }
  done_ "$name"
}
reuse_branch A1
reuse_branch A2

# ---- B retrieval over the 64k text
if ! is_done B_retrieval; then
  [ -n "$EMBED_URL" ] || { status "FAILED B_retrieval: no embedding URL in ~/moe-exp/embed_url"; exit 1; }
  curl -s -m 10 "$EMBED_URL/health" | grep -q ok || { status "FAILED B_retrieval: embedding service not reachable"; exit 1; }
  wait_quiet
  status "B_retrieval: starting the model (-c 8192) for tokenizing and short answers"
  start_server B 8192 || { cleanup; status "FAILED B_retrieval: model did not load"; exit 1; }
  status "B_retrieval: chunking the 64k text and embedding on mba-server (gentle: 16 chunks a batch, 1 s pauses)"
  EMBED_URL="$EMBED_URL" python3 - <<'PY'
import json, os, sys, time, math
sys.path.insert(0, str(__import__("pathlib").Path.home() / "moe-exp" / "logs6"))
from common import *
EU = os.environ["EMBED_URL"]
text = haystack(63000)
paras = [p for p in text.split("\n\n") if p.strip()]
chunks, cur = [], ""
for p in paras:                                   # pack whole paragraphs into ~1000-char chunks
    if cur and len(cur) + len(p) > 1000: chunks.append(cur); cur = ""
    cur = (cur + "\n\n" + p) if cur else p
if cur: chunks.append(cur)
def embed(items):
    vs = []
    for i in range(0, len(items), 16):
        r = call("/v1/embeddings", {"input": items[i:i+16]}, timeout=600, base=EU)
        vs += [d["embedding"] for d in sorted(r["data"], key=lambda d: d["index"])]; time.sleep(1)
    return vs
t0 = time.time(); doc = embed(["search_document: " + c for c in chunks]); embed_s = time.time() - t0
def unit(v): n = math.sqrt(sum(x*x for x in v)) or 1; return [x/n for x in v]
doc = [unit(v) for v in doc]
out = {"chunks": len(chunks), "embed_s": round(embed_s, 1), "sets": []}
note_idx = {k: next(i for i, c in enumerate(chunks) if n in c) for k, (_, n) in zip(("key", "watchman", "password"), NOTES)}
for label, Q, scorer in (("old", Q_OLD, score_old), ("new", Q_NEW, score_new)):
    qs = [l.split(". ", 1)[1] for l in Q.splitlines()[1:]]
    picked = set()
    for q in qs:
        qv = unit(embed(["search_query: " + q])[0])
        sims = sorted(((sum(a*b for a, b in zip(qv, d)), i) for i, d in enumerate(doc)), reverse=True)
        picked |= {i for _, i in sims[:4]}
    order = sorted(picked)
    ex = "\n\n".join(f"[excerpt {n+1}, about {100*i/len(chunks):.0f}% of the way through the text]\n{chunks[i]}" for n, i in enumerate(order))
    prompt = ("Below are excerpts from a long text (a book with a few short camp notes hidden in it), in their original order.\n\n<excerpts>\n"
              + ex + "\n</excerpts>\n\n" + Q.replace("the text above", "the excerpts above"))
    r, wall = ask([{"role": "user", "content": prompt}], timeout=3 * 3600, cache=False)
    t = r.get("timings", {}); ans = r["choices"][0]["message"]["content"].strip(); s = scorer(ans)
    out["sets"].append({"set": label, "excerpts": len(order), "notes_retrieved": {k: v in picked for k, v in note_idx.items()},
                        "prompt_tokens": t.get("prompt_n"), "prompt_tok_s": t.get("prompt_per_second"), "gen_tok_s": t.get("predicted_per_second"),
                        "wall_s": round(wall), "score": s, "correct": sum(s.values()), "answer": ans})
    print(json.dumps({k: v for k, v in out["sets"][-1].items() if k != "answer"}), flush=True)
(EXP / "logs6" / "B_result.json").write_text(json.dumps(out, indent=1))
PY
  rc=$?
  stop_server
  [ -e logs6/GUARD_TRIPPED ] && { status "FAILED B_retrieval: memory guard stopped the model"; exit 1; }
  [ $rc -eq 0 ] || { status "FAILED B_retrieval: see logs6/run.log"; exit 1; }
  done_ B_retrieval
fi

# ---- summary
status "summary: writing RESULT6.md"
python3 - <<'PY'
import json, pathlib
L = pathlib.Path.home() / "moe-exp" / "logs6"
o = ["# Result, round 6: reuse the saved 32k reading, and retrieval (Qwen4-35B-A3B UD-IQ3_XXS, 2015 MBP)", "",
     "Round 5 baseline: reading the 32k text took 81 min; the 64k text 164 min.", "",
     "## A. Reusing the saved 32k reading (4 new questions)", "",
     "| Test | Load | Restore | New tokens read | Cached tokens | Answer wall | Correct |", "|---|---|---|---|---|---|---|"]
ans = []
for n, desc in (("A1", "continue the old conversation"), ("A2", "same text, new questions in place of the old")):
    try:
        r = json.loads((L / f"{n}_result.json").read_text()); t = json.loads((L / f"{n}_times.json").read_text())
    except Exception as ex:
        o.append(f"| {n} ({desc}) | not run ({ex}) | | | | | |"); continue
    if r.get("timed_out"):
        o.append(f"| {n} ({desc}) | {t['load_s']} s | {t['restore_s']} s | - | - | over 30 min | {r['note']} |"); continue
    o.append(f"| {n} ({desc}) | {t['load_s']} s | {t['restore_s']} s | {r['prompt_tokens_processed']} | {r['cached_tokens']} | {r['wall_s']} s | {r['correct']}/4 |")
    ans += [f"### {n}: {', '.join(k for k, v in r['score'].items() if not v) or 'all correct'}", "", "> " + r["answer"].replace("\n", "\n> "), ""]
o += [""] + ans + ["## B. Retrieval over the 64k text (embedding on mba-server, top 4 chunks per question)", ""]
try:
    b = json.loads((L / "B_result.json").read_text())
    o += [f"- {b['chunks']} chunks embedded in {b['embed_s']} s", "",
          "| Question set | Excerpts | Notes retrieved | Prompt tokens | Read speed | Answer wall | Correct |", "|---|---|---|---|---|---|---|"]
    for s in b["sets"]:
        nr = ", ".join(k for k, v in s["notes_retrieved"].items() if v) or "none"
        o.append(f"| {s['set']} | {s['excerpts']} | {nr} | {s['prompt_tokens']} | {s['prompt_tok_s']:.2f} tok/s | {s['wall_s']//60} min {s['wall_s']%60} s | {s['correct']}/4 |")
    o.append("")
    for s in b["sets"]:
        o += [f"### {s['set']}: {', '.join(k for k, v in s['score'].items() if not v) or 'all correct'}", "", "> " + s["answer"].replace("\n", "\n> "), ""]
except Exception as ex:
    o.append(f"- not run ({ex})")
(L.parent / "RESULT6.md").write_text("\n".join(o) + "\n"); print("\n".join(o))
PY
done_ summary
status "DONE: see ~/moe-exp/RESULT6.md (score it against prediction6.md)"
