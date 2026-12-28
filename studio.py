"""The Composer's studio (Round 70): more than one track, all of it hers.

Owner, 2026-12-27: "I think the composer should be able to multi-track like you've suggested, maybe it's part of the DJ music
studio options." and "More growth without jobs is a priority."

She can't hear one track while she plays another, so it's done the way a studio does it: she plays a bass line or a second tune
from a page of its own, and the one that sits best with what's already on tape goes on the record. The others aren't thrown
away. They stay on the shelf for good, in any key, and may turn out to be just right for a tune she writes next month. Every
party leaves a few more there, so the longer she plays the more she has to draw on. Nobody asks her to fill it.

Who plays what is hers to change too (Round 71; owner: "hopefully she'll get better at it so we should keep it customizable
for whatever becomes their preference"). For each record she goes on from "Play it on the". Mostly it's a gate, or cedar, or
the front chip. About one time in five it's something the chip can play, and then that's what plays. What she has named most
for a mood is what that mood gets from then on.
"""
from __future__ import annotations

import random
import re
import time
from typing import Any

import chip

HOME_NOTES = {"G": "G4 D4", "Em": "E4 B,4", "D": "D4 A,4", "Bm": "B,4 F4", "Am": "A,4 E4", "Dm": "D4 A,4", "C": "C4 G,4", "F": "F4 C4"}
SHELF_MAX = 4000
RESTS = 24                       # a take that's been on a record sits out this many
HEARS = 400                      # how many it goes through for one track
GOOD = {0: 1.0, 3: 1.0, 4: 1.0, 5: .6, 7: 1.0, 8: .8, 9: .9, 1: -1.0, 2: -.4, 6: -.6, 10: -.3, 11: -1.0}
SAYS = {                         # her words for what the chip can play
    chip.BELL: r"bells?|chimes?", chip.HARP: r"harps?|lute|guitar|string", chip.MARIMBA: r"marimba|xylophone|wood|wooden",
    chip.TINES: r"piano|keys|tines?|tuning|clock", chip.FLUTE: r"flutes?|pipes?|whistle", chip.REED: r"reeds?|horn|oboe|clarinet|organ|trumpet|bugle|bassoon",
    chip.STRINGS: r"violins?|cellos?|fiddles?|strings|viola|bow", chip.CHOIR: r"choirs?|voices?|chorus"}
LONG = (chip.STRINGS, chip.CHOIR)      # these two hold the long chords; the rest carry a tune
_ready = False


def page_start(kind: str, key: str) -> str:
    """What's already on the page when she sits down: one slow bar for a bass line, half a bar's rest for a second tune."""
    return HOME_NOTES.get(key, "G4 D4") + "|" if kind == "low" else "z4"


def moved(frm: str, to: str) -> int:
    """How many semitones to slide a take by, the short way round."""
    return (chip.home(to) - chip.home(frm) + 5) % 12 - 5


def _sounding(bars: list[str], key: str, by: int = 0, low: bool = False) -> list[int | None]:
    """What's sounding in each eighth: the top note of a tune, the bottom note of a bass line."""
    out: list[int | None] = [None] * (8 * len(bars))
    for b, bar in enumerate(bars):
        for at, long, ms in chip.bar_notes(bar, key):
            for e in range(at, at + long):
                out[b * 8 + e] = ms[-1 if low else 0] + by
    return out


def sits(tune: list[str], key: str, take: dict[str, Any]) -> float:
    """-1 to 1: how well a take agrees with a tune while they're both sounding. Strong beats count double."""
    total = weight = 0.0
    low = take["kind"] == "low"
    for e, (x, y) in enumerate(zip(_sounding(tune, key), _sounding(take["bars"], take["key"], moved(take["key"], key), low))):
        if x is None or y is None:
            continue
        apart, w = (x - y) % 12, 2 if e % 4 == 0 else 1
        total += w * (.1 if low and apart == 5 else GOOD[apart])       # a fourth over the bass only hangs in the air
        weight += w
    return total / weight if weight > 6 else -1.0


def ensure_tables() -> None:
    global _ready
    if _ready:
        return
    from db import get_conn
    conn = get_conn()
    try:
        made = ("(id INTEGER PRIMARY KEY AUTOINCREMENT, kind TEXT NOT NULL, key_sig TEXT NOT NULL, bars TEXT NOT NULL, "
                "mood TEXT NOT NULL DEFAULT '', played INTEGER NOT NULL DEFAULT 0, last_on REAL NOT NULL DEFAULT 0, "
                "recorded_at REAL NOT NULL, UNIQUE (kind, key_sig, bars))")
        conn.execute(f"CREATE TABLE IF NOT EXISTS studio_tapes {made}")
        now = conn.execute("SELECT sql FROM sqlite_master WHERE name = 'studio_tapes'").fetchone()[0]
        if "UNIQUE (kind, key_sig, bars)" not in now:      # Round 70's shelf took the same bars in two keys for one take
            conn.commit()
            conn.execute("BEGIN IMMEDIATE")
            conn.execute("DROP TABLE IF EXISTS studio_tapes_new")
            conn.execute(f"CREATE TABLE studio_tapes_new {made}")
            conn.execute("INSERT INTO studio_tapes_new SELECT id, kind, key_sig, bars, mood, played, last_on, recorded_at FROM studio_tapes")
            conn.execute("DROP TABLE studio_tapes")
            conn.execute("ALTER TABLE studio_tapes_new RENAME TO studio_tapes")
        conn.execute("CREATE TABLE IF NOT EXISTS studio_lineups (mood TEXT NOT NULL, plays INTEGER NOT NULL, named INTEGER NOT NULL DEFAULT 0, "
                     "PRIMARY KEY (mood, plays))")
        conn.commit()
        _ready = True
    finally:
        conn.close()


def keep(kind: str, key: str, bars: list[str], mood: str = "") -> None:
    """On the shelf for good."""
    ensure_tables()
    from db import get_conn
    conn = get_conn()
    try:
        if conn.execute("SELECT COUNT(*) FROM studio_tapes").fetchone()[0] < SHELF_MAX:
            conn.execute("INSERT OR IGNORE INTO studio_tapes (kind, key_sig, bars, mood, recorded_at) VALUES (?, ?, ?, ?, ?)",
                         (kind, key, "|".join(bars), mood, time.time()))
            conn.commit()
    finally:
        conn.close()


def shelf(kind: str) -> list[dict[str, Any]]:
    ensure_tables()
    from db import get_conn
    conn = get_conn()
    try:
        rows = conn.execute("SELECT id, key_sig, bars, last_on, recorded_at FROM studio_tapes WHERE kind = ?", (kind,)).fetchall()
    finally:
        conn.close()
    lately = {i for _t, i in sorted(((r["last_on"], r["id"]) for r in rows if r["last_on"]), reverse=True)[:RESTS]}
    return [{"id": r["id"], "kind": kind, "key": r["key_sig"], "bars": r["bars"].split("|"), "at": r["recorded_at"]} for r in rows if r["id"] not in lately]


def pick(kind: str, tune: list[str], key: str) -> dict[str, Any] | None:
    """The take on the shelf that sits best with this tune, or None if there's nothing that does."""
    minor = key.endswith("m")
    takes = [t for t in shelf(kind) if t["key"].endswith("m") == minor]
    best = max(((sits(tune, key, t), t["id"], t) for t in random.sample(takes, min(HEARS, len(takes)))), default=None)
    if not best or best[0] < .4:
        return None
    best = best[2]
    from db import get_conn
    conn = get_conn()
    try:
        conn.execute("UPDATE studio_tapes SET played = played + 1, last_on = ? WHERE id = ?", (time.time(), best["id"]))
        conn.commit()
    finally:
        conn.close()
    return {"kind": kind, "bars": best["bars"], "key": best["key"], "by": moved(best["key"], key), "earlier": time.time() - best["at"] > 12 * 3600}


def written_out(take: dict[str, Any], key: str) -> str:
    """The take as the record plays it, as notes to read: in its key, and a bass line down where the bass has it."""
    n = chip.SHARPS.get(key, 0)
    bent = {"FCGDAEB"[i]: 1 for i in range(n)} if n > 0 else {"BEADGCF"[i]: -1 for i in range(-n)}
    names = {(chip.STEP[x] + bent.get(x, 0)) % 12: x for x in "CDEFGAB"}

    def note(m: int) -> str:
        pc = m % 12
        if pc in names:
            mark, x, off = "", names[pc], bent.get(names[pc], 0)
        else:
            mark, x, off = next((("=", x, 0) for x in "CDEFGAB" if chip.STEP[x] == pc), None) or next(("^", x, 1) for x in "CDEFGAB" if chip.STEP[x] + 1 == pc)
        up = (m - off - 60) // 12
        return mark + (x + "," * -up if up <= 0 else x.lower() + "'" * (up - 1))

    def n8(long: int) -> str:
        return str(long) if long > 1 else ""
    if take.get("kind") == "low":
        line = chip.down_low(take["bars"], take["key"], take["by"])
    else:
        line = [[(at, long, m - 12 if m > 79 else m) for at, long, ms in chip.bar_notes(bar, take["key"]) for m in [ms[0] + take["by"]]] for bar in take["bars"]]
    out = []
    for bar in line:
        at, text = 0, ""
        for start, long, m in bar:
            text += "z" + n8(start - at) if start > at else ""
            text += note(m) + n8(long)
            at = start + long
        out.append(text + ("z" + n8(8 - at) if at < 8 else ""))
    return "|" + "|".join(out) + "|"


def named(words: str) -> int | None:
    """What she asked for, if it's something the chip can play. She gets to the point or she doesn't: six words."""
    words = " ".join(words.split()[:6])
    found = [(m.start(), plays) for plays, says in SAYS.items() if (m := re.search(rf"\b({says})\b", words, re.I))]
    return min(found)[1] if found else None


def lineup(mood: str, asked: int | None = None) -> tuple[int, int, int, int, str]:
    """Who plays on this one: whatever she just asked for, or what she has asked for most, or where the mood starts out."""
    ensure_tables()
    from db import get_conn
    conn = get_conn()
    try:
        if asked is not None:
            conn.execute("INSERT INTO studio_lineups (mood, plays, named) VALUES (?, ?, 1) ON CONFLICT (mood, plays) DO UPDATE SET named = named + 1", (mood, asked))
            conn.commit()
        book = {r["plays"]: r["named"] for r in conn.execute("SELECT plays, named FROM studio_lineups WHERE mood = ?", (mood,))}
    finally:
        conn.close()
    lead, high, pad, second, drums = chip.BANDS.get(mood, chip.BANDS["mirror lake"])

    def favourite(among: list[int], otherwise: int) -> int:
        return asked if asked in among else max((p for p in among if p in book), key=lambda p: book[p], default=otherwise)
    pad = favourite(list(LONG), pad)
    was, lead = lead, favourite([p for p in SAYS if p not in LONG], lead)
    return lead, high, pad, was if second == lead else second, drums
