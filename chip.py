"""The Composer's sound chip, from the outside: her bars in, a list of notes for eight voices out.

She writes every tune (the opening, the same opening gone somewhere else, and the middle) and, since Round 70, a second tune
and a bass line for each (studio.py). What's done here is the rest of the band: long chords found under her notes, drums, and
which instruments a mood gets. If there's no take that fits, the band fills in. No model, no choices of its own.

    1 lead   2 her second notes, or the lead again up high   3-4 long chords   5 second tune   6 bass   7 kick and snare   8 hats
"""
from __future__ import annotations

import re
import subprocess
from typing import Any

RATE, BPM = 32000, 92
EIGHTH = 60 / BPM / 2
SWING = 0.10                       # how late the off-beats fall, in eighths
BELL, HARP, MARIMBA, TINES, BASS, STRINGS, CHOIR, FLUTE, REED, KICK, SNARE, HAT, OPEN, RIM, SHAKER = range(15)
# mood: lead, up high, long chords, second tune, drums. Only where a mood starts out: her own lineups are in studio.py
BANDS = {"clock cycle": (MARIMBA, BELL, STRINGS, HARP, "tick"), "mirror lake": (HARP, BELL, CHOIR, TINES, "soft"),
         "wedding dress": (FLUTE, BELL, STRINGS, HARP, "soft"), "waiting loop": (TINES, BELL, CHOIR, MARIMBA, "loop"),
         "basalt arch": (BELL, FLUTE, CHOIR, HARP, "slow"), "warm aluminum": (REED, TINES, STRINGS, MARIMBA, "loop"),
         "night radio": (REED, BELL, STRINGS, TINES, "tick"), "quiet room": (FLUTE, BELL, CHOIR, HARP, "slow")}
SOUNDS_LIKE = {BELL: "bells", HARP: "harp", MARIMBA: "marimba", TINES: "tines", STRINGS: "strings", CHOIR: "a choir", FLUTE: "flute", REED: "a reed"}
SHARPS = {"C": 0, "Am": 0, "G": 1, "Em": 1, "D": 2, "Bm": 2, "A": 3, "F#m": 3, "F": -1, "Dm": -1, "Bb": -2, "Gm": -2}
STEP = {"C": 0, "D": 2, "E": 4, "F": 5, "G": 7, "A": 9, "B": 11}
NOTE = re.compile(r"(\[[^\]]+\]|[\^_=]?[A-Ga-g][,']*|z)(\d*)")


def _midi(tok: str, key: str) -> int:
    m = re.match(r"([\^_=]?)([A-Ga-g])([,']*)", tok)
    n, up = SHARPS.get(key, 0), m[2].upper()
    bent = {"FCGDAEB"[i]: 1 for i in range(n)} if n > 0 else {"BEADGCF"[i]: -1 for i in range(-n)}
    v = 60 + STEP[up] + (12 if m[2].islower() else 0) + 12 * m[3].count("'") - 12 * m[3].count(",")
    return v + {"^": 1, "_": -1, "=": 0}.get(m[1], bent.get(up, 0))


def bar_notes(bar: str, key: str) -> list[tuple[int, int, list[int]]]:
    """[(which eighth, how many, the notes)], and nothing past the end of the bar."""
    at, out = 0, []
    for tok, n in NOTE.findall(bar):
        long = int(n or 1)
        if tok != "z" and at < 8:
            toks = re.findall(r"[\^_=]?[A-Ga-g][,']*", tok)
            out.append((at, min(long, 8 - at), sorted((_midi(t, key) for t in toks), reverse=True)))
        at += long
    return out


def band(r: dict[str, Any]) -> tuple[int, int, int, int, str]:
    """Who's playing on a record: the lineup it was made with (studio.lineup), or the one a mood starts out with."""
    return tuple(r.get("band") or BANDS.get(r["cue"], BANDS["mirror lake"]))


def who_plays(r: dict[str, Any]) -> str:
    lead, _high, pad, second, _style = band(r)
    return f"{SOUNDS_LIKE[lead]} and {SOUNDS_LIKE[second]} over {SOUNDS_LIKE[pad]}"


def down_low(bars: list[str], key: str, by: int = 0) -> list[list[tuple[int, int, int]]]:
    """A bass line where a bass can play it. The whole line moves by octaves together, so the steps stay the ones she wrote."""
    line = [[(at, long, ms[-1] + by) for at, long, ms in bar_notes(bar, key)] for bar in bars]
    notes = sorted(m for bar in line for _a, _l, m in bar)
    if not notes:
        return line
    drop = 12 * round((notes[len(notes) // 2] - 42) / 12)

    def reach(m: int) -> int:
        while m > 57:
            m -= 12
        while m < 28:
            m += 12
        return m
    return [[(at, long, reach(m - drop)) for at, long, m in bar] for bar in line]


def home(key: str) -> int:
    return (SHARPS.get(key, 0) * 7 + (9 if key.endswith("m") else 0)) % 12


def chords(bars: list[str], key: str, bass: dict[str, Any] | None = None) -> list[tuple[int, int, int]]:
    """A plain triad for each bar: the one in the key that holds most of what she wrote, with a small liking for home at the ends."""
    minor = key.endswith("m")
    scale = [(home(key) + s) % 12 for s in ((0, 2, 3, 5, 7, 8, 10) if minor else (0, 2, 4, 5, 7, 9, 11))]
    out: list[tuple[int, int, int]] = []
    for i, bar in enumerate(bars):
        best = (-99.0, (scale[0], scale[2], scale[4]))
        for d in range(7):
            tri = (scale[d], scale[(d + 2) % 7], scale[(d + 4) % 7])
            if (tri[2] - tri[0]) % 12 != 7:
                continue                                       # no diminished chords at a party
            s = sum((n * (1.6 if at in (0, 4) else 1.0)) * (1.0 if m % 12 in tri else -0.7) for at, n, ms in bar_notes(bar, key) for m in ms)
            for at, n, ms in bar_notes(bass["bars"][i], bass["key"]) if bass else []:   # and it leans towards what the bass is on
                pc = (ms[-1] + bass["by"]) % 12
                s += n * (1.5 if pc == tri[0] else .8 if pc in tri else -.7) * (1.4 if at in (0, 4) else .8)
            s += {0: 1.2, 3: .5, 4: .6, 5: .5}.get(d, 0) + (1.6 if d == 0 and i in (0, len(bars) - 1) else 0)
            s -= .8 if out and out[-1] == tri else 0
            best = max(best, (s, tri))
        out.append(best[1])
    return out


class Sheet:
    def __init__(self) -> None:
        self.rows: list[str] = []

    def play(self, bar: float, eighth: float, voice: int, inst: int, midi: float, long: float, vol: int, pan: int = 0, echo: int = 1) -> None:
        late = SWING if eighth % 2 == 1 else 0
        at = (bar * 8 + eighth + late) * EIGHTH
        self.rows.append(f"N {int(at * RATE)} {voice - 1} {inst} {midi} {max(200, int(long * EIGHTH * RATE))} {vol} {pan} {echo}")

    def text(self, bars: float) -> str:
        return f"L {int(bars * 8 * EIGHTH * RATE)}\nE 10 56 42\n" + "\n".join(self.rows) + "\n"


def _near(pc: int, around: int) -> int:
    return min((o * 12 + pc for o in range(3, 8)), key=lambda m: abs(m - around))


def _drums(s: Sheet, bar: int, style: str, how: int, last: bool) -> None:
    """how: 1 hats only, 2 the lot."""
    for e in range(8):
        if style in ("tick", "loop"):
            s.play(bar, e, 8, HAT if style == "tick" else SHAKER, 60 + (e % 4 == 2) * 1, 1, (44, 26, 36, 26)[e % 4], 14, 0)
        elif e % 2:
            s.play(bar, e, 8, SHAKER, 60, 1, 30 if style == "soft" else 20, 14, 0)
    if how < 2:
        return
    for e in {"tick": (0, 4, 7), "loop": (0, 3, 4), "soft": (0, 5), "slow": (0,)}[style]:
        s.play(bar, e, 7, KICK, 60, 2, 92 if e == 0 else 74, 0, 0)
    for e in (2, 6):
        s.play(bar, e, 7, SNARE if style in ("tick", "loop") else RIM, 60, 2, 52 if style in ("tick", "loop") else 40, -6, 1)
    if last:
        s.play(bar, 7, 8, OPEN, 60, 1, 34, 14, 0)


def record(r: dict[str, Any], before: dict[str, Any] | None = None) -> tuple[str, float, list[dict[str, Any]]]:
    """One record, 24 bars. The first four belong to both: the last tune goes out over the new one's drums and pad."""
    s, key = Sheet(), r["key"]
    lead, high, pad, broken, style = band(r)
    plan = [("in", r["a"]), ("tune", r["a"]), ("again", r["again"]), ("middle", r["middle"]), ("tune", r["a"]), ("out", r["again"])]
    sheet: list[dict[str, Any]] = []
    top, inner = 67, 62
    tapes = r.get("tapes") or {}
    for part, (name, four) in enumerate(plan):
        tape = tapes.get({"in": "a", "tune": "a", "out": "again"}.get(name, name)) or {}
        low, second = tape.get("low"), tape.get("answer")
        under = chords(four, key, low)
        deep_line = down_low(low["bars"], low["key"], low["by"]) if low else []
        sheet.append({"part": name, "bars": "|" + "|".join(four) + "|", "chords": under})
        for i, bar in enumerate(four):
            b = part * 4 + i
            root, third, fifth = under[i]
            top, inner = _near(third, top), _near(fifth if abs(_near(fifth, inner) - _near(third, top)) > 1 else root, inner)
            s.play(b, 0, 3, pad, top, 7.7, 30, -30); s.play(b, 0, 4, pad, inner, 7.7, 30, 30)
            _drums(s, b, style, 1 if r.get("late") or (name in ("in", "out") and i < 2) else 2, i == 3 and not r.get("late"))
            if low and not (name == "in" and i < 2):
                for at, long, m in deep_line[i]:
                    s.play(b, at, 6, BASS, m, long * .92, 82 if at % 4 == 0 else 68, 0, 0)
            elif not (name == "in" and i < 2):
                deep = _near(root, 41)
                s.play(b, 0, 6, BASS, deep, 2.6, 80, 0, 0)
                s.play(b, 3, 6, BASS, deep + 12 if style == "tick" else deep, .9, 58, 0, 0)
                s.play(b, 4, 6, BASS, _near(fifth, 43), 2.4, 70, 0, 0)
                if style in ("loop", "tick"):
                    s.play(b, 7, 6, BASS, deep, .8, 56, 0, 0)
            if second:
                if name != "tune" or part == 4:
                    for at, long, ms in bar_notes(second["bars"][i], second["key"]):
                        m = ms[0] + second["by"]
                        s.play(b, at, 5, broken, m - 12 if m > 79 else m, long * .95, 48 if name != "in" else 36, 28)
            elif name in ("again", "middle", "in"):
                tri = [_near(p, 66) for p in (root, third, fifth)]
                for e in range(1, 8, 2):
                    s.play(b, e, 5, broken, sorted(tri)[(e // 2 + i) % 3], 1.6, 30, 26)
            if name in ("in", "out"):
                continue
            for at, long, ms in bar_notes(bar, key):
                s.play(b, at, 1, lead, ms[0], long * .95, 84 if at % 4 == 0 else 76, -8)
                if len(ms) > 1:
                    s.play(b, at, 2, lead, ms[1], long * .95, 56, 10)
                elif name == "again" or (name == "tune" and part == 4):
                    s.play(b, at, 2, high, ms[0] + (12 if ms[0] < 79 else 0), long * .8, 30, 20)
    if before:                                                   # hand over: the last one's tune, quieter every bar
        old = band(before)[0]
        for i, bar in enumerate(before["a"]):
            for at, long, ms in bar_notes(bar, before["key"]):
                s.play(i, at, 1, old, ms[0], long * .95, int(70 - 15 * i), -14)
    return s.text(24), 24 * 8 * EIGHTH, sheet


def wav(notes: str, chip: str) -> bytes:
    return subprocess.run([chip], input=notes.encode(), capture_output=True, check=True, timeout=30).stdout
