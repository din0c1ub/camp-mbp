"""Round 12 (owner 2026-12-11 16:13 "go for any other standing tests"): the library, harder-question, conversation and camp-visit
tests again, on GSQ-RCO IQ3_XXS (Round 39b: all testing on GSQ). Saved states go to ~/moe-exp/kv12/, results to logs12/."""
import json, shutil, sys, pathlib
sys.path.insert(0, str(pathlib.Path.home() / "moe-exp"))
import steps7 as s
import steps9 as v
s.L = s.EXP / "logs12"

def GL1():                      # library entry 1 = the fastest saved GSQ 32k reading (round 10) + a notes turn
    src = (s.EXP / "logs10" / "reuse_src.txt").read_text().strip()
    old = json.loads((s.EXP / "logs10" / f"{src}_result.json").read_text())
    rs = s.restore("gsq_src.bin")
    msgs = [{"role": "user", "content": s.HEAD + s.text1() + "\n</text>\n\n" + s.Q_OLD},
            {"role": "assistant", "content": old["answer"]}, {"role": "user", "content": s.NOTES_Q}]
    m, notes = s.ask(msgs, max_tokens=700, timeout=3 * 3600)
    msgs.append({"role": "assistant", "content": notes})
    (s.L / "lib1_msgs.json").write_text(json.dumps(msgs)); (s.L / "lib1_notes.md").write_text(notes)
    s.put("L1_result", {"source": src, "restore": rs, "notes_turn": m, "save": s.save("lib1.bin"), "notes_words": len(notes.split())})

def GV1():                      # camp visit again, same snapshot as round 9, no post this time, longer answer limits
    snap = s.EXP / "logs9" / "camp_snapshot.txt"
    if not (s.L / "camp_snapshot.txt").exists(): shutil.copy(snap, s.L / "camp_snapshot.txt")
    v.V1()
def GV2():
    v.QS = [v.QS[0]] + [(k, mt * 2, q) for k, mt, q in v.QS[1:] if k != "post"]
    v.V2()

if __name__ == "__main__":
    st = sys.argv[1]
    v.s.L = s.L                 # steps9 set its own folder on import; point it at logs12
    {"GL1": GL1, "L2": s.L2, "S1": s.S1, "H1": s.H1, "C1": s.C1, "GV1": GV1, "GV2": GV2}[st]()
