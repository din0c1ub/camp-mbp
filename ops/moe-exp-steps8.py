"""Round 8 (Round 37) steps: reuses round 7's helpers from ~/moe-exp/steps7.py, results go to logs8/."""
import json, re, shutil, sys, pathlib
sys.path.insert(0, str(pathlib.Path.home() / "moe-exp"))
import steps7 as s
s.L = s.EXP / "logs8"
for f in ("lib1_msgs.json", "lib1_notes.md"):
    if not (s.L / f).exists(): shutil.copy(s.EXP / "logs7" / f, s.L / f)

def C1b():                      # the 10-turn conversation again, server started with --ctx-checkpoints 3
    s.C1()
    rows = json.loads((s.L / "C1_result.json").read_text()); (s.L / "C1b_result.json").write_text(json.dumps(rows, indent=1))

EXCERPT = None
def excerpt():                  # a fresh ~2k-token prompt: the opening of A Scandal in Bohemia (no saved slot)
    book = (s.EXP / "models" / "sherlock-1661.txt").read_text(encoding="utf-8", errors="replace")
    i = book.find("A SCANDAL IN BOHEMIA"); return book[i:i + 8000]
def fresh(name):
    q = ("Below is the opening of a story.\n\n<text>\n" + excerpt() + "\n</text>\n\n"
         "Copy out, word for word, the first five sentences of the story, then say in one sentence who the King of Bohemia is.")
    m, ans = s.ask([{"role": "user", "content": q}], max_tokens=220, timeout=3600, cache=False)
    s.put(name, {**m, "has_the_woman": "the woman" in s.norm(ans), "answer": ans})
def thread_rep(name):           # restored saved reading, a 120-token answer
    rs = s.restore("lib1.bin")
    msgs = json.loads((s.L / "lib1_msgs.json").read_text()) + [{"role": "user", "content":
        "In about 80 words, describe what Jabez Wilson did each day for the Red-Headed League and how he found the office when it closed."}]
    m, ans = s.ask(msgs, max_tokens=120)
    s.put(name, {"restore": rs, **m, "answer": ans})

if __name__ == "__main__":
    st = sys.argv[1]
    if st == "C1b": C1b()
    elif st.startswith("F_"): fresh(st)
    elif st.startswith("R_"): thread_rep(st)
