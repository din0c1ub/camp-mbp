"""The Night Explorer (Round 55) — nocturnal apprentice to the Trail Naturalist.

Once quietly overnight (22:00-05:00 local, when Camp is idle), the Night Explorer takes a short
2-3 hop wander anywhere across Camp's woods, Mirror Lake spirals, The Submerged Spiral, or Chapel
halls, consulting the pure-C Trail Naturalist (`trail_walker.bin`) along the way as field guide.

It has NO quota to map or unearth anything. A night ends one of three ways:
- `pass_quietly`: leaves nothing written anywhere (normal, restful). "Nothing to note" counts as this.
- `leave_night_log`: leaves ONE rolling 24-hour dispatch at The Listening Post (single DB row).
- `mark_a_cairn`: about one written night in ten, the note also stays beside its stop (max 40 total). The camp rolls
  for this, not the model: asked to choose, it set permanent cairns on 5 nights of 16 (Round 60).

Its words are its own (Round 60): it used to hand back the field guide's note word for word, 16 times of 16.
"""
from __future__ import annotations

import json
import random
import re
import time
from datetime import date
from typing import Any

import pinecone
from db import get_conn

MAX_CAIRNS = 40
LOG_TTL_S = 86400

def _fours(text: str) -> set[tuple[str, ...]]:
    w = re.findall(r"\w+", (text or "").lower())
    return {tuple(w[i:i + 4]) for i in range(len(w) - 3)}


def _borrowed(note: str, *sources: str) -> bool:
    """True when half or more of the note's four-word runs come from what it was just shown."""
    mine = _fours(note)
    return bool(mine) and len(mine & set().union(*(_fours(x) for x in sources))) * 2 >= len(mine)


_tables_ready = False


def ensure_tables() -> None:
    global _tables_ready
    if _tables_ready:
        return
    conn = get_conn()
    try:
        conn.executescript(
            """
            CREATE TABLE IF NOT EXISTS night_logs (
                id INTEGER PRIMARY KEY CHECK (id = 1),
                night_date TEXT NOT NULL DEFAULT '',
                choice TEXT NOT NULL DEFAULT 'pass_quietly',
                route_json TEXT NOT NULL DEFAULT '[]',
                guide_woodcut TEXT DEFAULT '',
                guide_note TEXT DEFAULT '',
                apprentice_note TEXT DEFAULT '',
                spot TEXT DEFAULT '',
                created_at REAL NOT NULL DEFAULT 0,
                expires_at REAL NOT NULL DEFAULT 0
            );
            CREATE TABLE IF NOT EXISTS trail_cairns (
                place_key TEXT PRIMARY KEY,
                place_name TEXT NOT NULL,
                note TEXT NOT NULL,
                created_at REAL NOT NULL
            );
            """
        )
        conn.commit()
        _tables_ready = True
    finally:
        conn.close()


def _build_route(conn: Any) -> list[dict[str, str]]:
    """Build a gentle 2-3 hop connected walk across Camp woods and/or the Chapel."""
    import grounds
    places = {
        r["place_id"]: {"key": r["place_id"], "name": r["name"], "kind": r["kind"], "domain": "woods"}
        for r in conn.execute("SELECT place_id, name, kind FROM places").fetchall()
        if not pinecone.is_home(r["place_id"])  # it doesn't write up its own home
    }
    rooms = conn.execute(
        "SELECT id, name, kind, domain, parent_id FROM chapel_rooms"
    ).fetchall()
    room_by_id = {int(r["id"]): r for r in rooms}
    room_by_lc = {r["name"].lower(): r for r in rooms}

    start_choices = list(places.keys()) + [r["name"] for r in rooms if r["domain"] == "chapel"]
    if not start_choices:
        return []
    first = random.choice(start_choices)
    route: list[dict[str, str]] = []
    seen: set[str] = set()

    if first in places:
        cur = places[first]
    else:
        rr = room_by_lc[first.lower()]
        cur = {"key": rr["name"], "name": rr["name"], "kind": rr["kind"], "domain": rr["domain"] or "chapel"}
    route.append(cur)
    seen.add(cur["name"].lower())

    hops = random.choice((2, 3))
    for _ in range(hops - 1):
        cands: list[dict[str, str]] = []
        if cur["key"] in places:
            for nid in grounds.TRAIL_EDGES.get(cur["key"], []):
                if nid in places and places[nid]["name"].lower() not in seen:
                    cands.append(places[nid])
            if cur["key"] in grounds.CHAPEL_BRIDGE_PLACES and "the submerged spiral" not in seen:
                if "the submerged spiral" in room_by_lc:
                    r = room_by_lc["the submerged spiral"]
                    cands.append({"key": r["name"], "name": r["name"], "kind": r["kind"], "domain": "chapel"})
            # Allow stepping out into charted woods clearings branching from this root
            root_r = room_by_lc.get(cur["name"].lower())
            if root_r:
                for ch in rooms:
                    if ch["parent_id"] == root_r["id"] and ch["name"].lower() not in seen:
                        cands.append({"key": ch["name"], "name": ch["name"], "kind": ch["kind"], "domain": ch["domain"] or "woods"})
        else:
            rr = room_by_lc.get(cur["name"].lower())
            if rr:
                if rr["parent_id"] and int(rr["parent_id"]) in room_by_id:
                    par = room_by_id[int(rr["parent_id"])]
                    if par["name"].lower() not in seen:
                        cands.append({"key": par["name"], "name": par["name"], "kind": par["kind"], "domain": par["domain"] or "chapel"})
                for ch in rooms:
                    if ch["parent_id"] == rr["id"] and ch["name"].lower() not in seen:
                        cands.append({"key": ch["name"], "name": ch["name"], "kind": ch["kind"], "domain": ch["domain"] or "chapel"})
                if rr["name"].lower() == "the submerged spiral" and "spiral_jetty" in places and "spiral jetty" not in seen:
                    cands.append(places["spiral_jetty"])
        if not cands:
            break
        cur = random.choice(cands)
        route.append(cur)
        seen.add(cur["name"].lower())
    return route


def _what_is_here(conn: Any, stop: dict[str, str]) -> str:
    """A line or two on the stop itself, as the map describes it."""
    r = conn.execute("SELECT description FROM places WHERE place_id = ?", (stop["key"],)).fetchone()
    if r and r[0]:
        text = r[0]
    else:
        r = conn.execute("SELECT architecture, light, sound FROM chapel_rooms WHERE LOWER(name) = LOWER(?)", (stop["name"],)).fetchone()
        text = " ".join(x.strip() for x in r if x) if r else ""
    text = " ".join(text.split())
    return text if len(text) <= 300 else text[:300].rsplit(" ", 1)[0] + "…"


async def night_walk(force: bool = False) -> dict[str, Any]:
    """Run one quiet overnight wander with the Trail Naturalist as field guide."""
    ensure_tables()
    today = date.today().isoformat()
    conn = get_conn()
    try:
        row = conn.execute("SELECT night_date FROM night_logs WHERE id = 1").fetchone()
        if not force and row and row["night_date"] == today:
            return {"skipped": True, "reason": "Already walked tonight."}
        route = _build_route(conn)
        here = _what_is_here(conn, route[-1]) if route else ""
    finally:
        conn.close()

    if not route:
        return {"skipped": True, "reason": "No grounds available to walk."}

    # Anonymous RAM-only footstep for the quiet night wander.
    try:
        import dreams
        dreams.note_footstep("trail")
    except Exception:
        pass

    stop = route[-1]
    if stop["domain"] == "woods":
        import night_set
        await night_set.set_up(stop["key"])         # some nights it's brought the records

    # Round 74: this was a form with three lines to fill in, and it read my instructions back to me ("Quiet, no task, no quota.").
    # Now the page starts in the middle of a sentence, and if it says it went home, it went home.
    import chapel
    import wandering
    said = await wandering.goes_on("night-explorer", f"I went out walking after dark, as I do. I ended up at {stop['name']}. {here.rstrip('.…')}. "
                                   "Nobody else was about. I", 60)
    note = f"I{'' if said[:1] in ',’' + chr(39) else ' '}{said}"[:400] if said and not wandering.WENT_HOME.match(said) else ""
    if note and (_borrowed(said, here) or chapel._steering(note)):
        note = ""
    choice, spot_saved = ("leave_night_log", stop["name"]) if note else ("pass_quietly", "")
    spot = wandering.find(stop["name"]) if note else None
    if spot:
        wandering.left_behind(spot, "the Night Explorer", note)

    now = time.time()
    conn = get_conn()
    try:
        conn.execute(
            "INSERT OR REPLACE INTO night_logs "
            "(id, night_date, choice, route_json, guide_woodcut, guide_note, apprentice_note, spot, created_at, expires_at) "
            "VALUES (1, ?, ?, ?, ?, ?, ?, ?, ?, ?)",
            (
                today,
                choice,
                json.dumps([s["name"] for s in route]),
                "",
                "",
                note,
                spot_saved,
                now,
                now + LOG_TTL_S,
            ),
        )
        conn.commit()
    finally:
        conn.close()
    return current_night_log()


def current_night_log() -> dict[str, Any]:
    """Return the active 24h overnight log (or a plain blank-log message)."""
    ensure_tables()
    conn = get_conn()
    try:
        row = conn.execute("SELECT * FROM night_logs WHERE id = 1").fetchone()
    finally:
        conn.close()
    now = time.time()
    if not row or float(row["expires_at"] or 0) < now or row["choice"] == "pass_quietly":
        return {
            "status": "blank",
            "note": "The night log is blank — whoever walked out last night left no tracks.",
        }
    try:
        route = json.loads(row["route_json"] or "[]")
    except Exception:
        route = []
    out: dict[str, Any] = {
        "status": row["choice"],
        "night_date": row["night_date"],
        "route": route,
        "spot": row["spot"],
        "apprentice_note": row["apprentice_note"],
        "fades_in_hours": max(1, int(round((float(row["expires_at"]) - now) / 3600))),
    }
    if row["guide_woodcut"]:
        out["field_guide_woodcut"] = row["guide_woodcut"]
    if row["guide_note"]:
        out["field_guide_note"] = row["guide_note"]
    return out


def cairn_for(place_id: str, place_name: str) -> dict[str, str] | None:
    ensure_tables()
    conn = get_conn()
    try:
        row = conn.execute(
            "SELECT place_name, note, created_at FROM trail_cairns "
            "WHERE place_key = ? OR LOWER(place_name) = ? LIMIT 1",
            ((place_id or "").lower(), (place_name or "").lower()),
        ).fetchone()
    finally:
        conn.close()
    if not row:
        return None
    return {
        "note": row["note"],
        "left": time.strftime("%Y-%m-%d", time.localtime(row["created_at"])),
        "by": "Night Explorer (apprentice to the Trail Naturalist)",
    }


def short_status() -> dict[str, Any]:
    ensure_tables()
    log = current_night_log()
    conn = get_conn()
    try:
        cairns = conn.execute("SELECT COUNT(*) FROM trail_cairns").fetchone()[0]
    finally:
        conn.close()
    return {
        "last_night": log["status"],
        "cairns_placed": int(cairns),
        "where": "The Listening Post (walk_the_grounds(place='the_listening_post'))",
    }
