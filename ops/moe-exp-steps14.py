"""Round 14 (Round 42, "library tests on the winner"), used only if Qwen3.5-9B wins round 13. Saved states in ~/moe-exp/kv14/,
results in logs14/. Same tests as rounds 7 and 12: library (two books with notes), switching, harder questions, 10-turn
conversation, camp visit (no post)."""
import json, shutil, sys, pathlib
sys.path.insert(0, str(pathlib.Path.home() / "moe-exp"))
import steps7 as s
import steps9 as v
s.L = s.EXP / "logs14"; v.s.L = s.L

def NL1():                      # library entry 1: read 32k of the Adventures (hidden notes) and write notes in the same turn
    msgs = [{"role": "user", "content": s.HEAD + s.text1() + "\n</text>\n\n" + s.NOTES_Q}]
    m, notes = s.ask(msgs, max_tokens=700, timeout=12 * 3600)
    if m.get("timed_out"): s.put("L1_result", {"read_and_notes": m}); sys.exit(1)
    msgs.append({"role": "assistant", "content": notes})
    (s.L / "lib1_msgs.json").write_text(json.dumps(msgs)); (s.L / "lib1_notes.md").write_text(notes)
    s.put("L1_result", {"read_and_notes": m, "save": s.save("lib1.bin"), "notes_words": len(notes.split())})

def NV1():
    if not (s.L / "camp_snapshot.txt").exists(): shutil.copy(s.EXP / "logs9" / "camp_snapshot.txt", s.L / "camp_snapshot.txt")
    v.V1()
def NV2():
    v.QS = [v.QS[0]] + [(k, mt * 2, q) for k, mt, q in v.QS[1:] if k != "post"]
    v.V2()

if __name__ == "__main__":
    {"NL1": NL1, "L2": s.L2, "S1": s.S1, "H1": s.H1, "C1": s.C1, "NV1": NV1, "NV2": NV2}[sys.argv[1]]()
