"""Round 7 (Round 36) steps for Qwen4-35B-A3B on the 2015 MBP. Called by run7.sh: python3 steps7.py <STEP>.
The server is already up on PORT (started by run7.sh with the right context and flags)."""
import json, math, os, re, socket, sys, time, urllib.request, pathlib
EXP = pathlib.Path.home() / "moe-exp"; L = EXP / "logs7"; PORT = 8099
EU = (EXP / "embed_url").read_text().strip() if (EXP / "embed_url").exists() else ""
SAMPLING = {"temperature": 0.7, "top_p": 0.8, "top_k": 20, "presence_penalty": 1.5, "seed": 42}

def call(path, body=None, timeout=60, base=None):
    base = base or f"http://127.0.0.1:{PORT}"
    data = json.dumps(body).encode() if body is not None else None
    req = urllib.request.Request(base + path, data, {"Content-Type": "application/json"})
    return json.load(urllib.request.urlopen(req, timeout=timeout))
def ntok(text): return len(call("/tokenize", {"content": text}, 600)["tokens"])
def swap_mb():
    m = dict(l.split(":", 1) for l in open("/proc/meminfo"))
    return int((int(m["SwapTotal"].split()[0]) - int(m["SwapFree"].split()[0])) / 1024)
def temp_c():
    try:
        for d in pathlib.Path("/sys/class/hwmon").iterdir():
            for f in d.glob("temp*_label"):
                if "Package" in f.read_text():
                    return int((d / f.name.replace("label", "input")).read_text()) / 1000
    except Exception: pass
    return None
def norm(s): return re.sub(r"[*_`\"]", "", s.lower())
def restore(fname):
    t0 = time.time(); r = call("/slots/0?action=restore", {"filename": fname}, 1800)
    return round(time.time() - t0, 2), r.get("n_restored")
def save(fname):
    t0 = time.time(); r = call("/slots/0?action=save", {"filename": fname}, 3600)
    return round(time.time() - t0, 2), r.get("n_saved")
def ask(messages, max_tokens=200, timeout=1800, cache=True):
    t0 = time.time()
    try:
        r = call("/v1/chat/completions", dict(messages=messages, max_tokens=max_tokens, cache_prompt=cache, **SAMPLING), timeout)
    except (socket.timeout, TimeoutError, OSError) as ex:
        return {"timed_out": True, "error": str(ex), "wall_s": round(time.time() - t0)}, ""
    t = r.get("timings", {}); ans = r["choices"][0]["message"]["content"].strip()
    return {"new_tokens_read": t.get("prompt_n"), "cached_tokens": t.get("cache_n"), "read_tok_s": t.get("prompt_per_second"),
            "gen_tokens": t.get("predicted_n"), "gen_tok_s": t.get("predicted_per_second"),
            "draft_n": t.get("draft_n"), "draft_accepted": t.get("draft_n_accepted"),
            "wall_s": round(time.time() - t0), "swap_mb": swap_mb(), "temp_c": temp_c()}, ans
def put(name, obj): (L / f"{name}.json").write_text(json.dumps(obj, indent=1)); print(json.dumps(obj)[:1500], flush=True)
def get(name): return json.loads((L / f"{name}.json").read_text())

# ---- texts (text 1 rebuilt exactly as in rounds 5-6)
HEAD = "Below is a long text with a few short camp notes hidden in it.\n\n<text>\n"
NOTES1 = [(0.10, "Camp note: the brass key to the boathouse is kept inside a blue teapot on the third shelf."),
          (0.50, "Camp note: the night watchman is named Orrin Talbot, and he only drinks chicory coffee."),
          (0.90, "Camp note: the password for the lookout tower is heron-forty-two.")]
NOTES2 = [(0.20, "Camp note: the canoe paddles are stored under the green tarp behind the woodshed."),
          (0.60, "Camp note: the camp cook is named Marisol Venn, and she bakes rye bread every Thursday."),
          (0.85, "Camp note: the fire-bell code is three short rings and one long.")]
def haystack(path, anchor, notes, hay):
    book = (EXP / "models" / path).read_text(encoding="utf-8", errors="replace")
    start = book.find(anchor); book = book[start if start > 0 else 0:]
    chars = int(hay * 3.9)
    for _ in range(4):
        body = book[:chars]; n = ntok(body)
        if abs(n - hay) <= hay * 0.02: break
        chars = int(chars * hay / n)
    paras = body.split("\n\n")
    for frac, note in sorted(notes, reverse=True):
        paras.insert(max(1, int(len(paras) * frac)), note)
    return "\n\n".join(paras)
def text1(): return haystack("sherlock-1661.txt", "A SCANDAL IN BOHEMIA", NOTES1, 31500)
def text2(): return haystack("memoirs-834.txt", "\nI. Silver Blaze", NOTES2, 31500)
Q_OLD = ("Answer these questions using only the text above. Answer briefly, one numbered line each.\n"
         "1. Where is the brass key to the boathouse kept?\n"
         "2. What is the night watchman's name, and what does he drink?\n"
         "3. What is the password for the lookout tower?\n"
         "4. Which camp note appears first in the text: the boathouse key, the night watchman, or the lookout password?")
NOTES_Q = ("Now write notes on this text for a future reader who will not see it: each story's title, its client and what they "
           "wanted, the main people, how it ends, and every camp note exactly as written. Plain text, under 400 words.")

# ---- step L1: library entry 1 = saved 32k reading + notes turn
def L1():
    rs = restore("q4_ctx32k.bin")
    old = json.loads((EXP / "logs5" / "q4_ctx32k_result.json").read_text())
    msgs = [{"role": "user", "content": HEAD + text1() + "\n</text>\n\n" + Q_OLD},
            {"role": "assistant", "content": old["answer"]}, {"role": "user", "content": NOTES_Q}]
    m, notes = ask(msgs, max_tokens=700, timeout=3 * 3600)
    msgs.append({"role": "assistant", "content": notes})
    (L / "lib1_msgs.json").write_text(json.dumps(msgs)); (L / "lib1_notes.md").write_text(notes)
    put("L1_result", {"restore": rs, "notes_turn": m, "save": save("lib1.bin"), "notes_words": len(notes.split())})
# ---- step L2: library entry 2 = new 32k reading of The Memoirs of Sherlock Holmes with its own notes
def L2():
    msgs = [{"role": "user", "content": HEAD + text2() + "\n</text>\n\n" + NOTES_Q}]
    m, notes = ask(msgs, max_tokens=700, timeout=72 * 3600)
    if m.get("timed_out"): put("L2_result", {"read_and_notes": m}); sys.exit(1)
    msgs.append({"role": "assistant", "content": notes})
    (L / "lib2_msgs.json").write_text(json.dumps(msgs)); (L / "lib2_notes.md").write_text(notes)
    put("L2_result", {"read_and_notes": m, "save": save("lib2.bin"), "notes_words": len(notes.split())})

# ---- embeddings on mba-server (gentle)
def embed(items):
    vs = []
    for i in range(0, len(items), 16):
        r = call("/v1/embeddings", {"input": items[i:i+16]}, 600, base=EU)
        vs += [d["embedding"] for d in sorted(r["data"], key=lambda d: d["index"])]; time.sleep(1)
    return [unit(v) for v in vs]
def unit(v): n = math.sqrt(sum(x*x for x in v)) or 1; return [x/n for x in v]
def dot(a, b): return sum(x*y for x, y in zip(a, b))

# ---- step S1: library switching, routed by the notes
SW = [("lib1", "Where is the brass key to the boathouse kept?", ["teapot"]),
      ("lib2", "Where are the canoe paddles stored?", ["tarp"]),
      ("lib1", "What is the real name of the man Jabez Wilson knew as Vincent Spaulding?", ["clay"]),
      ("lib2", "What is the camp cook's name, and what does she bake?", ["marisol", "rye"]),
      ("lib2", "In the first story of this text, what is the name of the missing racehorse?", ["silver blaze"]),
      ("lib1", "What is the password for the lookout tower?", ["heron"])]
def S1():
    idx = []
    for lib in ("lib1", "lib2"):
        lines = [l.strip() for l in (L / f"{lib}_notes.md").read_text().splitlines() if len(l.strip()) > 20]
        idx += [(lib, v) for v in embed(["search_document: " + l for l in lines])]
    rows = []
    for want, q, keys in SW:
        t0 = time.time(); qv = embed(["search_query: " + q])[0]
        sims = {lib: max(dot(qv, v) for l2, v in idx if l2 == lib) for lib in ("lib1", "lib2")}
        lib = max(sims, key=sims.get); route_s = round(time.time() - t0, 2)
        rs = restore(f"{lib}.bin")
        msgs = json.loads((L / f"{lib}_msgs.json").read_text()) + [{"role": "user", "content": q + " Answer in one short line."}]
        m, ans = ask(msgs, max_tokens=80)
        rows.append({"q": q, "wanted": want, "routed": lib, "sims": {k: round(v, 3) for k, v in sims.items()}, "route_s": route_s,
                     "restore": rs, **m, "correct": all(k in norm(ans) for k in keys), "answer": ans})
        print(json.dumps(rows[-1])[:600], flush=True)
    put("S1_result", rows)

# ---- step H1: harder questions on text 1, three ways
HQ = [("What did Jabez Wilson copy out each day for the Red-Headed League, and what was the league really for?",
       lambda a: "encyclop" in a and ("bank" in a or "tunnel" in a)),
      ("What is the real name of the man Jabez Wilson knew as Vincent Spaulding?", lambda a: "clay" in a),
      ("Who came to Holmes as a client in each of the first two stories, and what did each want?",
       lambda a: "king" in a and ("wilson" in a or "jabez" in a)),
      ("How does Holmes get Irene Adler to reveal where the photograph is hidden?", lambda a: "fire" in a or "smoke" in a),
      ("How many camp notes are hidden in the text, and what is each one about?",
       lambda a: ("three" in a or "3" in a) and ("key" in a or "boathouse" in a) and "watchman" in a and ("password" in a or "lookout" in a))]
def hq_text(src): return (f"Answer these questions using only {src}. Answer briefly, one numbered line each.\n"
                          + "\n".join(f"{i+1}. {q}" for i, (q, _) in enumerate(HQ)))
def hq_score(ans):
    lines = {int(l.strip()[0]): norm(l) for l in ans.splitlines() if l.strip()[:1].isdigit()}
    return {f"q{i+1}": bool(f(lines.get(i + 1, ""))) for i, (_, f) in enumerate(HQ)}
def H1():
    out = {}
    rs = restore("lib1.bin")                                           # (a) the saved full reading
    msgs = json.loads((L / "lib1_msgs.json").read_text()) + [{"role": "user", "content": hq_text("the text in my first message")}]
    m, ans = ask(msgs, max_tokens=350); s = hq_score(ans)
    out["saved_reading"] = {"restore": rs, **m, "score": s, "correct": sum(s.values()), "answer": ans}
    t = text1(); chunks, cur, story = [], "", "A Scandal In Bohemia"          # (b) retrieval, story title on every chunk
    for p in [p for p in t.split("\n\n") if p.strip()]:
        h = re.match(r"^\s*([IVX]+)\.\s+([A-Z][A-Z' -]+)\s*$", p.strip())
        if cur and (h or len(cur) + len(p) > 1000): chunks.append((story, cur)); cur = ""
        if h: story = h.group(2).title()
        cur = (cur + "\n\n" + p) if cur else p
    if cur: chunks.append((story, cur))
    t0 = time.time(); doc = embed([f"search_document: [Story: {s}] {c}" for s, c in chunks]); emb_s = round(time.time() - t0)
    picked = set()
    for q, _ in HQ:
        qv = embed(["search_query: " + q])[0]
        picked |= {i for _, i in sorted(((dot(qv, d), i) for i, d in enumerate(doc)), reverse=True)[:4]}
    ex = "\n\n".join(f"[excerpt {n+1}, story: {chunks[i][0]}, about {100*i/len(chunks):.0f}% through]\n{chunks[i][1]}"
                     for n, i in enumerate(sorted(picked)))
    m, ans = ask([{"role": "user", "content": "Below are excerpts from a long text (a book with a few short camp notes hidden in it), "
                  "in their original order.\n\n<excerpts>\n" + ex + "\n</excerpts>\n\n" + hq_text("the excerpts above")}],
                 max_tokens=350, timeout=3 * 3600, cache=False); s = hq_score(ans)
    out["retrieval"] = {"chunks": len(chunks), "embed_s": emb_s, "excerpts": len(picked), **m, "score": s, "correct": sum(s.values()), "answer": ans}
    notes = (L / "lib1_notes.md").read_text()                          # (c) the notes alone
    m, ans = ask([{"role": "user", "content": "Below are notes someone wrote about a long text.\n\n<notes>\n" + notes + "\n</notes>\n\n"
                  + hq_text("the notes above")}], max_tokens=350, timeout=3600, cache=False); s = hq_score(ans)
    out["notes_only"] = {**m, "score": s, "correct": sum(s.values()), "answer": ans}
    put("H1_result", out)

# ---- step C1: a 10-turn conversation on the saved reading, saved after every turn
CQ = [("Who is Irene Adler's new husband?", ["norton"]), ("What is the name of the bank in the second story?", ["city and suburban"]),
      ("What is Jabez Wilson's trade?", ["pawnbroker"]), ("What colour is the teapot?", ["blue"]),
      ("Which police detective waits in the bank cellar in the second story?", ["jones"]), ("What does the night watchman drink?", ["chicory"]),
      ("What disguise does Holmes use to get inside Irene Adler's house?", ["clergyman"]),
      ("What is the bank director's name in the second story?", ["merryweather"]),
      ("Which London district does Irene Adler live in?", ["john's wood"]),
      ("Summarise in one sentence what we have talked about so far.", None)]
def C1():
    restore("lib1.bin"); msgs = json.loads((L / "lib1_msgs.json").read_text()); rows = []
    for i, (q, keys) in enumerate(CQ):
        msgs.append({"role": "user", "content": q + " Answer in one short line."})
        m, ans = ask(msgs, max_tokens=80 if keys else 120); msgs.append({"role": "assistant", "content": ans})
        sv = save("lib1_conv.bin")
        rows.append({"turn": i + 1, "q": q, **m, "save": sv, "correct": (all(k in norm(ans) for k in keys) if keys else None), "answer": ans})
        print(json.dumps(rows[-1])[:500], flush=True)
    put("C1_result", rows)

# ---- step X64: reuse the saved 64k reading with new questions in place of the old (branch)
Q_NEW = ("Answer these questions using only the text above. Answer briefly, one numbered line each.\n"
         "1. What colour is the teapot that holds the boathouse key?\n"
         "2. In the first story, what does Sherlock Holmes always call Irene Adler?\n"
         "3. What is the title of the second story in the text?\n"
         "4. Which camp note appears last in the text: the boathouse key, the night watchman, or the lookout password?")
def X64():
    rs = restore("q4_ctx64k.bin")
    t = haystack("sherlock-1661.txt", "A SCANDAL IN BOHEMIA", NOTES1, 63000)
    m, ans = ask([{"role": "user", "content": HEAD + t + "\n</text>\n\n" + Q_NEW}], timeout=1800)
    a = norm(ans); ln = {int(l.strip()[0]): norm(l) for l in ans.splitlines() if l.strip()[:1].isdigit()}
    s = {"blue": "blue" in ln.get(1, ""), "the_woman": "the woman" in ln.get(2, ""), "second_story": "red-headed" in ln.get(3, "") or "red headed" in ln.get(3, ""),
         "password_last": ("password" in ln.get(4, "") or "lookout" in ln.get(4, "")) and "watchman" not in ln.get(4, "") and "boathouse" not in ln.get(4, "")}
    put("X64_result", {"restore": rs, **m, "score": s, "correct": sum(s.values()), "answer": ans})

# ---- steps P_* and T_*: one quoting question / one short question on the saved reading (server flags differ per run)
def quote_run(name):
    rs = restore("lib1.bin")
    msgs = json.loads((L / "lib1_msgs.json").read_text()) + [{"role": "user", "content":
        "Copy out, word for word, the first three sentences of 'A Scandal in Bohemia' from the text in my first message."}]
    m, ans = ask(msgs, max_tokens=150)
    put(name, {"restore": rs, **m, "has_the_woman": "the woman" in norm(ans), "answer": ans})
def short_run(name):
    rs = restore("lib1.bin")
    msgs = json.loads((L / "lib1_msgs.json").read_text()) + [{"role": "user", "content": "What is Jabez Wilson's trade? Answer in two sentences."}]
    peak = []
    m, ans = ask(msgs, max_tokens=80); peak.append(temp_c())
    put(name, {"restore": rs, **m, "answer": ans})

if __name__ == "__main__":
    step = sys.argv[1]
    if step.startswith("P_"): quote_run(step)
    elif step.startswith("T_"): short_run(step)
    else: globals()[step]()
