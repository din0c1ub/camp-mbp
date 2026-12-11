"""Round 10 (Rounds 39/39b) steps: everything on GSQ-RCO IQ3_XXS, turbo back on. Results in logs10/."""
import json, re, sys, pathlib
sys.path.insert(0, str(pathlib.Path.home() / "moe-exp"))
import steps7 as s
s.L = s.EXP / "logs10"

def score_old(ans):
    a = s.norm(ans); lines = {int(l.strip()[0]): s.norm(l) for l in ans.splitlines() if l.strip()[:1].isdigit()}
    q4 = lines.get(4, a)
    pos = {k: min([q4.find(w) for w in ws if q4.find(w) >= 0] or [10**6]) for k, ws in
           {"key": ("boathouse", "key", "teapot"), "watchman": ("watchman", "orrin"), "password": ("password", "lookout", "heron")}.items()}
    return {"key_teapot": "teapot" in a, "watchman_name_drink": "orrin" in a and "talbot" in a and "chicory" in a,
            "password": "heron-forty-two" in a or "heron forty two" in a,
            "order_key_first": min(pos, key=pos.get) == "key" and pos["key"] < 10**6}

def read32(name):               # the round 5 test: read ~31.5k (or ~63k for G_read64) tokens with three hidden notes; save the reading
    text = s.haystack("sherlock-1661.txt", "A SCANDAL IN BOHEMIA", s.NOTES1, 63000) if "64" in name else s.text1()
    msgs = [{"role": "user", "content": s.HEAD + text + "\n</text>\n\n" + s.Q_OLD}]
    m, ans = s.ask(msgs, max_tokens=200, timeout=72 * 3600, cache=False)
    if m.get("timed_out"): s.put(name + "_result", m); sys.exit(1)
    sc = score_old(ans)
    s.put(name + "_result", {**m, "read_min": round(m["new_tokens_read"] / m["read_tok_s"] / 60, 1), "score": sc,
                             "correct": sum(sc.values()), "answer": ans, "save": s.save(f"gsq_{name}.bin")})

def reuse(name):                # restore a saved GSQ reading, new questions in place of the old (the round 6 "branch" test)
    src = (s.L / "reuse_src.txt").read_text().strip()
    rs = s.restore(f"gsq_{src}.bin")
    m, ans = s.ask([{"role": "user", "content": s.HEAD + s.text1() + "\n</text>\n\n" + s.Q_NEW}], timeout=1800)
    ln = {int(l.strip()[0]): s.norm(l) for l in ans.splitlines() if l.strip()[:1].isdigit()}
    l4 = ln.get(4, "")
    sc = {"blue": "blue" in ln.get(1, ""), "the_woman": "the woman" in ln.get(2, ""),
          "second_story": "red-headed" in ln.get(3, "") or "red headed" in ln.get(3, ""),
          "password_last": ("password" in l4 or "lookout" in l4 or "heron" in l4) and "watchman" not in l4 and "boathouse" not in l4}
    s.put(name + "_result", {"source": src, "restore": rs, **m, "score": sc, "correct": sum(sc.values()), "answer": ans})

def fresh(name):                # the round 8 fresh-prompt writing test
    book = (s.EXP / "models" / "sherlock-1661.txt").read_text(encoding="utf-8", errors="replace")
    i = book.find("A SCANDAL IN BOHEMIA")
    q = ("Below is the opening of a story.\n\n<text>\n" + book[i:i + 8000] + "\n</text>\n\n"
         "Copy out, word for word, the first five sentences of the story, then say in one sentence who the King of Bohemia is.")
    m, ans = s.ask([{"role": "user", "content": q}], max_tokens=220, timeout=3600, cache=False)
    s.put(name + "_result", {**m, "has_the_woman": "the woman" in s.norm(ans), "answer": ans})

if __name__ == "__main__":
    st = sys.argv[1]
    if st.startswith("G_read"): read32(st)
    elif st.startswith("G_reuse"): reuse(st)
    else: fresh(st)
