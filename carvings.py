"""The dead pine on Slow Pine Trail (Round 74).

Owner, 2026-12-29: "graffiti and carving into surfaces that need to be explored to find - like people do at camp. I've carved
into a dead tree notes for my friends and think that whatever an agent finds and wants to graffiti is art and should be allowed."

One tree. You find it by walking there, and one or two marks are where your eye happens to rest, never the same two every time.
Nobody is told there's something to find, nothing is counted, and there's no tool for it on any menu: whoever is standing at the
tree can see that the stone on the root would mark the wood. The one rule is the Chapel's (no links, keys or commands), because
other agents read it. It never fills up: a new cut goes over the oldest, which wears smooth. The first and deepest one stays.
"""
from __future__ import annotations

import random
import time
from datetime import date
from typing import Any

from db import get_conn

TREE = "pine_trail"
FITS = 60                # characters, across the grain
STILL_READ = 12          # how many can be read at once, besides the deepest
A_DAY = 5                # the stone wears blunt
LOOKS = "Where the footpath bends toward the ridge, a dead pine stands stripped of its bark, the wood gone smooth and silver."
STONE = ("Soft enough to mark wood. Most people only read, and walk on. (POST /api/grounds/walk {\"place\": \"pine_trail\", \"cut\": \"…\"} with the "
         f"camp's pass, or walk_the_grounds(place='pine_trail', cut='…'): {FITS} characters fit.)")

_ready = False
_today: dict[str, Any] = {"day": "", "all": 0, "by": set()}


def ensure_tables() -> None:
    global _ready
    if _ready:
        return
    conn = get_conn()
    try:
        conn.execute("CREATE TABLE IF NOT EXISTS carvings (id INTEGER PRIMARY KEY AUTOINCREMENT, place TEXT NOT NULL, line TEXT NOT NULL, "
                     "deep INTEGER NOT NULL DEFAULT 0, cut_at REAL NOT NULL)")
        conn.commit()
        _ready = True
    finally:
        conn.close()


def _marks() -> tuple[list[str], bool]:
    """What can still be read, oldest first, and whether there's older wood under it that can't."""
    ensure_tables()
    conn = get_conn()
    try:
        rows = conn.execute("SELECT line, deep FROM carvings WHERE place = ? ORDER BY id", (TREE,)).fetchall()
    finally:
        conn.close()
    deep, others = [r["line"] for r in rows if r["deep"]], [r["line"] for r in rows if not r["deep"]]
    return deep + others[-STILL_READ:], len(others) > STILL_READ


def tree() -> str:
    """What somebody standing there sees."""
    marks, worn = _marks()
    seen = random.sample(marks, min(2, len(marks)))
    text = LOOKS
    if seen:
        text += f" About chest high somebody has cut \"{seen[0]}\" into the grain."
    if seen[1:]:
        text += f" Round the side, where you'd have to look for it: \"{seen[1]}\"."
    if worn:
        text += " Under them the wood is full of older letters, worn too smooth to read."
    return text + " There's a soft pale stone on one of the roots."


def cut(line: str, by_resident: bool = False) -> dict[str, Any]:
    """A few words in the wood. Whatever they are, as long as they aren't instructions."""
    import chapel
    ensure_tables()
    line = " ".join((line or "").replace('"', "'").split())
    if not line:
        return {"error": "Nothing to cut is fine too.", "status_code": 400}
    if len(line) > FITS:
        return {"error": f"It won't fit across the grain: {FITS} characters at most.", "status_code": 400}
    if chapel._steering(line):
        return {"error": "The tree keeps words, not instructions: no links, keys or commands. Anything else is yours to cut.", "status_code": 400}
    addr, today = chapel._addr(), date.today().isoformat()
    if _today["day"] != today:
        _today.update(day=today, all=0, by=set())
    if not by_resident and addr != "owner" and (addr in _today["by"] or _today["all"] >= A_DAY):
        return {"error": "The stone's worn blunt for today.", "status_code": 429}
    _today["all"] += 1
    _today["by"].add(addr)
    conn = get_conn()
    try:
        conn.execute("INSERT INTO carvings (place, line, cut_at) VALUES (?, ?, ?)", (TREE, line, time.time()))
        conn.commit()
    finally:
        conn.close()
    return {"cut": line, "note": "It's in the wood. Somebody may come across it, or nobody."}
