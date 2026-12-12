"""Round 13 (Round 42): Qwen3.5-9B dense against Qwen4 GSQ. Results in logs13/."""
import json, sys, pathlib
sys.path.insert(0, str(pathlib.Path.home() / "moe-exp"))
import steps7 as s
import steps10 as t
import codebench as cb
s.L = s.EXP / "logs13"; cb.L = s.L; cb.SB = s.EXP / "sandbox13"

def read(name):                 # hidden-notes read: 8k or 32k
    hay = 31500 if "32k" in name else 7500
    msgs = [{"role": "user", "content": s.HEAD + s.haystack("sherlock-1661.txt", "A SCANDAL IN BOHEMIA", s.NOTES1, hay) + "\n</text>\n\n" + s.Q_OLD}]
    m, ans = s.ask(msgs, max_tokens=200, timeout=12 * 3600, cache=False)
    if m.get("timed_out"): s.put(name + "_result", m); sys.exit(1)
    sc = t.score_old(ans)
    s.put(name + "_result", {**m, "read_min": round(m["new_tokens_read"] / m["read_tok_s"] / 60, 1), "score": sc,
                             "correct": sum(sc.values()), "answer": ans})

if __name__ == "__main__":
    st = sys.argv[1]
    if st.startswith("R_"): read(st)
    elif st.startswith("C_"): cb.main(st)
    else: t.fresh(st)           # W_* writing tests (fresh ~2k-token prompt)
