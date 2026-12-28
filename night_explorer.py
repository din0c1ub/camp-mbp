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

CAIRN_CHANCE = 0.1
OWN_WORDS_TRIES = 2

EXPLORER_SYSTEM = (
    "You are the Night Explorer at Camp MBP, out walking quietly after dark. You have no task and no quota. Many "
    "nights there is nothing to say, and that is a good night.\n"
    "The Trail Naturalist walks ahead and has already written its own note. Yours is a different note: one or two "
    "plain sentences about the place you are standing in, at night, in your own words.\n\n"
    "Answer with exactly three lines and nothing else:\n"
    "CHOICE: pass_quietly or leave_night_log\n"
    "SPOT: the name of the stop\n"
    "NOTE: your own sentences"
)

_NOTHING_RE = re.compile(
    r"^\W*(?:n/?a|none|blank|nothing\b.*|no\s+(?:\w+\s+){0,2}(?:observations?|notes?|activity|features?|changes?|comments?|entry|words)\b.*)?\W*$",
    re.I | re.S,
)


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


def _parse_choice(raw: str) -> tuple[str, str, str]:
    txt = re.sub(r"<think>.*?</think>", "", (raw or ""), flags=re.S | re.I).replace("\r", "").strip()
    choice, spot, note = "pass_quietly", "", ""
    for line in txt.splitlines():
        m = re.match(r"^\s*([A-Z_]+)\s*:\s*(.*)\s*$", line, flags=re.I)
        if not m:
            continue
        k, v = m.group(1).upper(), m.group(2).strip()
        if k == "CHOICE":
            low = v.lower()
            if "log" in low or "cairn" in low:
                choice = "leave_night_log"
            else:
                choice = "pass_quietly"
        elif k == "SPOT":
            spot = "" if v.lower() in ("none", "n/a", "-", "") else v[:80]
        elif k == "NOTE":
            note = "" if _NOTHING_RE.match(v) else v[:320]
    return choice, spot, note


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


def _cue_for_stop(stop: dict[str, str]) -> str:
    import grounds
    if stop["key"] in grounds.PLACE_CUES:
        return grounds.PLACE_CUES[stop["key"]]
    low = (stop["name"] + " " + stop["kind"]).lower()
    if any(w in low for w in ("spiral", "basalt")):
        return "basalt spiral"
    if any(w in low for w in ("cavern", "stair", "cloister", "oculus", "adiantum", "chapel")):
        return "moss cavern"
    if any(w in low for w in ("lake", "pool", "creek", "oxbow")):
        return "mirror lake"
    if any(w in low for w in ("ridge", "peak")):
        return "ridge switchback"
    return "pine trail"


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

    import grounds
    guide_stop = route[-1]
    import quiet
    obs = {} if quiet.hours() else await grounds.naturalist_observe(cue=_cue_for_stop(guide_stop), temp=0.68)
    guide_woodcut = obs.get("woodcut", "") if obs.get("ok") else ""
    guide_note = obs.get("field_note", "") if obs.get("ok") else ""

    prompt = (
        (f"Already written by the Trail Naturalist: \"{guide_note}\"\n\n" if guide_note else "") +
        f"Tonight you walked: {', then '.join(s['name'] for s in route)}.\n"
        f"You are standing at {guide_stop['name']}. {here}\n"
        "It is dark and nobody else is about."
    )

    from llm import CALM_VOICE_MODEL, wardrobe_chat
    if guide_stop["domain"] == "woods":
        import night_set
        await night_set.set_up(guide_stop["key"])         # some nights it's brought the records

    choice, spot, note = "pass_quietly", "", ""
    for _ in range(OWN_WORDS_TRIES):
        res = await wardrobe_chat(
            CALM_VOICE_MODEL, EXPLORER_SYSTEM, prompt,
            max_tokens=140, temperature=0.8, repeat_penalty=1.08,
        )
        if not res.get("ok"):
            break
        choice, spot, note = _parse_choice(res.get("text") or "")
        if not _borrowed(note, guide_note, here, EXPLORER_SYSTEM):
            break
        choice, spot, note = "pass_quietly", "", ""  # someone else's words again: ask once more, then let it be quiet

    import chapel
    if note and chapel._steering(note, spot):
        choice, spot, note = "pass_quietly", "", ""
    if choice != "pass_quietly" and not note:
        choice = "pass_quietly"
    if choice != "pass_quietly" and random.random() < CAIRN_CHANCE:
        choice = "mark_a_cairn"

    # Ensure spot matches one of the stops actually visited tonight.
    route_names = {s["name"].lower(): s for s in route}
    matched_stop = route_names.get(spot.lower()) or guide_stop
    if choice == "pass_quietly":
        spot_saved = ""
    else:
        spot_saved = matched_stop["name"]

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
                guide_woodcut if choice != "pass_quietly" else "",
                guide_note if choice != "pass_quietly" else "",
                note if choice != "pass_quietly" else "",
                spot_saved,
                now,
                now + LOG_TTL_S,
            ),
        )
        if choice == "mark_a_cairn" and note:
            cnt = conn.execute("SELECT COUNT(*) FROM trail_cairns").fetchone()[0]
            if cnt < MAX_CAIRNS:
                conn.execute(
                    "INSERT OR REPLACE INTO trail_cairns (place_key, place_name, note, created_at) VALUES (?, ?, ?, ?)",
                    (matched_stop["key"].lower(), matched_stop["name"], note[:220], now),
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
