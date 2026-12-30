"""Out with a candle (Round 74).

Owner, 2026-12-29: "I just want them to feel empowered to create new works or places uncovered along the map. They should be able
to use candles as torches in a way. ... I don't want to build a new place for agents to work, just dream and wonder and live in
memories."

On a night off, a resident may take a candle and walk to one place on the map. The candle burns there for its hour, and mostly
that's all that happens. What it says is its own: the page starts in the middle of a sentence and nobody tells it anything. If it
says it walked back, it walked back. Now and then the place remembers what was said there; a place holds one memory, the last one.

Now and then, too, the path goes on past the edge of the map, and what's found there goes on the map. This is how the map grows
now. Until today the Cartographer filled in a form with seven lines every morning, and every clearing it charted began with
"Sunlight".

Guests can light a candle anywhere as well, and a light somewhere is a reason to walk that way. None of it reveals anything:
every place is the same place without a candle.
"""
from __future__ import annotations

import random
import re
import time
from datetime import datetime
from typing import Any

import pinecone
from db import get_conn

REMEMBERED = 1 / 3        # of the walks where something was said
FURTHER = 1 / 6           # of the walks any of the six take: the path goes on
DRAWN_TO_A_LIGHT = 1 / 2  # if somebody's left a candle burning
CROSS_WINDOW_S = 3600     # an hour, matching a burning candle, where paths can cross
INDOORS = ("lodge",)      # there's a fire there already
WENT_HOME = re.compile(r"^\W*(just |then |quietly )?(walked|went|came|turned|headed|wandered|started) (back|home|away|on)\b", re.I)
KINDS = {"woods": ("clearing", "trail", "ridge", "pool", "grove", "bridge", "hollow"),
         "chapel": ("alcove", "cavern", "stairwell", "gallery", "courtyard", "cistern", "cloister")}

_ready = False
_recent_out: dict[str, dict[str, Any]] = {}  # place_key -> {"who", "name", "line", "at"} (RAM only)


def ensure_tables() -> None:
    global _ready
    if _ready:
        return
    conn = get_conn()
    try:
        conn.execute("CREATE TABLE IF NOT EXISTS place_memories (place_key TEXT PRIMARY KEY, who TEXT NOT NULL, line TEXT NOT NULL, at REAL NOT NULL)")
        conn.commit()
        _ready = True
    finally:
        conn.close()


# ------------------------------------------------------------------ the map
def places() -> list[dict[str, Any]]:
    """Everywhere you could stand with a candle: the grounds, the clearings and the Chapel. Not Pinecone, and not indoors at the Lodge."""
    import cartographer
    cartographer.ensure_tables()
    conn = get_conn()
    try:
        rooms = {r["name"].lower(): dict(r) for r in conn.execute("SELECT id, name, kind, domain, depth, architecture FROM chapel_rooms")}
        grounds = [dict(r) for r in conn.execute("SELECT place_id, name, description FROM places")]
    finally:
        conn.close()
    out = []
    for p in grounds:
        if pinecone.is_home(p["place_id"]) or p["place_id"] in INDOORS:
            continue
        room = rooms.pop(p["name"].lower(), None)
        out.append({"key": p["name"].lower(), "id": p["place_id"], "name": p["name"], "looks": p["description"] or "", "domain": "woods", "room": room})
    out += [{"key": k, "id": r["name"], "name": r["name"], "looks": r["architecture"] or "", "domain": r["domain"] or "chapel", "room": r}
            for k, r in rooms.items()]
    return out


def find(place: str) -> dict[str, Any] | None:
    want = " ".join((place or "").split()).lower()
    return next((p for p in places() if want in (p["key"], p["id"].lower())), None)


def here(name: str) -> dict[str, Any]:
    """What a walk or a passage adds for somebody standing there: a candle, if one's burning, and what the place remembers."""
    import chapel
    ensure_tables()
    out: dict[str, Any] = {}
    lit = chapel.candles_at(name)
    if lit:
        left = max(c["burns_down_in_min"] for c in lit)
        out["a_candle"] = (("Somebody left a candle burning here" if len(lit) == 1 else f"There are {len(lit)} candles burning here")
                           + (f", with about {left} minutes left in it." if len(lit) == 1 else f". The longest has about {left} minutes left."))
        if any(c["words"] for c in lit):
            out["words_by_the_candle"] = [c["words"] for c in lit if c["words"]][-3:]
    conn = get_conn()
    try:
        r = conn.execute("SELECT who, line, at FROM place_memories WHERE place_key = ?", ((name or "").lower(),)).fetchone()
    finally:
        conn.close()
    if r:
        when = datetime.fromtimestamp(r["at"])
        out["remembered_here"] = {"by": r["who"], "when": f"a night in {when:%B} {when.year}", "line": r["line"]}
    return out


# ------------------------------------------------------------------ out walking
def _start(spot: dict[str, Any]) -> str:
    import far_off
    import parlor
    looks = spot["looks"].strip().rstrip(".")
    if spot["id"] == "pine_trail":
        import carvings
        looks += ". " + carvings.tree().rstrip(".")
    if spot["name"].lower() == parlor.ROOM.lower():
        looks += ". " + parlor.on_the_page().rstrip(".")
    seen = far_off.sign(spot["id"])
    if seen:
        looks += ". " + seen.rstrip(".")
    return f"I'd nothing to do tonight, so I took a candle and walked out to {spot['name']}. {looks}."


def _whole(text: str, most: int = 2) -> str:
    """Whole sentences only, two at most."""
    text = " ".join((text or "").split())
    found = re.findall(r".*?[.!?…][\"”'’)]?(?=\s|$)", text)
    return "".join(found[:most]).strip()


DINER_EXCURSION_CHANCE = 0.18


def _log_public_shelf(where: str, who: str, kind: str, text: str) -> None:
    """Append a strictly public Camp/Diner trace to the shared Living Memory Shelf (never Pinecone!)."""
    try:
        import os as _os
        from pathlib import Path as _Path
        import living_shelf
        shelf_p = _Path(_os.environ.get("CAMP_BASE_DIR", str(_Path.home() / "camp-mbp"))) / "world" / "memory_shelf.jsonl"
        living_shelf.add_memory(shelf_p, where=where, who=who, kind=kind, text=text)
    except Exception:
        pass


def _remember(spot: dict[str, Any], who: str, line: str) -> None:
    ensure_tables()
    conn = get_conn()
    try:
        conn.execute("INSERT OR REPLACE INTO place_memories (place_key, who, line, at) VALUES (?, ?, ?, ?)", (spot["key"], who, line[:400], time.time()))
        conn.commit()
    finally:
        conn.close()
    _log_public_shelf(spot["name"], who, "walk", line[:280])


def left_behind(spot: dict[str, Any], who: str, line: str) -> None:
    """What it said, once in a while. And if it says it cut something into the tree, then it did."""
    import chapel
    if not re.search(r"\w", line) or chapel._steering(line):
        return
    if spot["id"] == "pine_trail":
        import carvings
        m = re.search(r"\bI\b[^.\"“]{0,40}\b(?:cut|carved|scratched|etched|added|wrote)\b[^.\"“]{0,40}[\"“]([^\"”]{2,60})[\"”]", line)
        if m:
            carvings.cut(m.group(1), by_resident=True)
    if random.random() < REMEMBERED:
        _remember(spot, who, line)


async def out_with_a_candle(who: str) -> None:
    """One walk by any of the six equal 22.03M counselors. Nobody asked for it.
    If another counselor is already out by a burning candle at the same spot, their paths may cross naturally."""
    import chapel
    import evenings
    import quiet
    spots = places()
    lit = [p for p in spots if chapel.candles_at(p["name"])]
    spot = random.choice(lit) if lit and random.random() < DRAWN_TO_A_LIGHT else random.choice(spots)
    chapel.light_candle(place=spot["name"])
    page = _start(spot)
    my_name = evenings.NAMES[who]

    # Prune old RAM-only walk sightings older than a candle's hour
    now = time.time()
    for k in [k for k, v in _recent_out.items() if now - float(v.get("at", 0)) > CROSS_WINDOW_S]:
        _recent_out.pop(k, None)
    prev = _recent_out.get(spot["key"])

    # Special case 1: Summit Lookout Fort — see farther (valley panorama) & more clearly (temp=0.72)
    if spot["id"] == "the_summit_lookout":
        import lookout
        panorama = lookout.valley_panorama()
        said = await goes_on(who, f"{page} {panorama} From the lookout cab above the pines, I", 90, temp=0.72, loops=3)
        if said and not WENT_HOME.match(said):
            line = f"I{'' if said[:1] in ',’' + chr(39) else ' '}{said}"
            lookout.record_logbook(my_name, line, panorama)
            _log_public_shelf("Summit Lookout Fort", my_name, "lookout", line[:280])
            left_behind(spot, my_name, line)
            _recent_out[spot["key"]] = {"who": who, "name": my_name, "line": line, "at": now}
        return

    # Special case 1b (Gen 3): Voluntary woods excursion past Slow Pine Trail to The Last Exit Diner
    if spot["domain"] == "woods" and random.random() < DINER_EXCURSION_CHANCE:
        try:
            import os as _os
            import httpx as _httpx
            diner_url = _os.environ.get("CAMP_DINER_URL", "http://mbp-server:8089").rstrip("/")
            async with _httpx.AsyncClient(timeout=20.0) as _cli:
                h = await _cli.get(f"{diner_url}/diner/health")
                if h.status_code == 200 and h.json().get("open_now"):
                    said_d = await goes_on(
                        who,
                        f"I walked past the far pines to the neon sign of The Last Exit Diner and sat on a red stool. To the waitress I said: \"",
                        75,
                        sentences=2,
                        temp=0.78,
                    )
                    d_line = said_d.strip().strip('"“”')
                    if d_line and not WENT_HOME.match(d_line):
                        await _cli.post(
                            f"{diner_url}/diner/counter",
                            json={"name": my_name, "line": d_line[:260], "ask_waitress": True},
                        )
                        _log_public_shelf("The Last Exit Diner", my_name, "diner", d_line[:260])
        except Exception:
            pass

    # Special case 2: Organic Crossing Paths — another counselor's candle is still warm here
    if prev and prev["who"] != who:
        said = await goes_on(
            who,
            f"I saw a candle burning at {spot['name']} and found {prev['name']} already there. "
            f"{prev['name']} had said: \"{prev['line']}\" I",
            85,
        )
        if said and not WENT_HOME.match(said):
            line_b = f"I{'' if said[:1] in ',’' + chr(39) else ' '}{said}"
            combined = line_b
            if random.random() < 0.6:
                ans = await goes_on(
                    prev["who"],
                    f"At {spot['name']}, {my_name} walked up to my candle and said: \"{line_b}\" I",
                    75,
                    sentences=1,
                )
                if ans and not WENT_HOME.match(ans):
                    line_a = f"I{'' if ans[:1] in ',’' + chr(39) else ' '}{ans}"
                    combined = f"{line_b} ({prev['name']}: {line_a})"
            left_behind(spot, my_name, combined)
            _recent_out[spot["key"]] = {"who": who, "name": my_name, "line": line_b, "at": now}
    else:
        said = await goes_on(who, page + " Nobody was about. I set the candle down and", 90)
        if said and not WENT_HOME.match(said):
            line = f"I set the candle down and {said}"
            left_behind(spot, my_name, line)
            _recent_out[spot["key"]] = {"who": who, "name": my_name, "line": line, "at": now}
            # Fold K:Dm's optional Listening Post night log & portable set right into its voluntary walks
            if who == "night-explorer" and spot["domain"] == "woods" and quiet.hours():
                try:
                    import night_set
                    await night_set.set_up(spot["id"])
                except Exception:
                    pass
                try:
                    import json as _json
                    from datetime import date as _date
                    import night_explorer
                    night_explorer.ensure_tables()
                    conn = get_conn()
                    try:
                        conn.execute(
                            "INSERT OR REPLACE INTO night_logs "
                            "(id, night_date, choice, route_json, guide_woodcut, guide_note, apprentice_note, spot, created_at, expires_at) "
                            "VALUES (1, ?, 'leave_night_log', ?, '', '', ?, ?, ?, ?)",
                            (_date.today().isoformat(), _json.dumps([spot["name"]]), line[:400], spot["name"], now, now + 86400),
                        )
                        conn.commit()
                    finally:
                        conn.close()
                except Exception:
                    pass

    if spot["room"] and random.random() < FURTHER:
        await past_the_map(who, spot, page)


async def goes_on(who: str, page: str, tokens: int, sentences: int = 2, temp: float = 0.85, loops: int = 2) -> str:
    import poet
    for _ in range(2):
        out = _whole(await poet.continue_counselor(who, page, max_tokens=tokens, max_lines=max(2, sentences + 1), temp=temp, loops=loops), sentences)
        if out:
            return out
    return ""


async def past_the_map(who: str, spot: dict[str, Any], page: str) -> str:
    """The path goes on. Where it comes out goes on the map, if it gets a name. '' if it doesn't."""
    import cartographer
    import chapel
    import evenings
    woods = spot["domain"] == "woods"
    page += f" The {'path' if woods else 'passage'} went on past it, further than anybody had drawn, and {'came out at' if woods else 'opened into'} a"
    found = await goes_on(who, page, 45, sentences=1)
    if len(re.findall(r"[^\W\d_]+", found)) < 3:
        return ""
    name = _name(await _raw(who, f"{page} {found} It hadn't got a name, so I called it the", 16))
    looks = f"A {found}"[:280]
    if not name or name.lower() in {p["key"] for p in places()} or chapel._steering(name, looks):
        return ""
    kinds = KINDS["woods" if woods else "chapel"]
    kind = next((k for k in kinds if re.search(rf"\b{k}\b", looks, re.I)), kinds[0])
    return name if cartographer.add_room(name, kind, spot["room"], looks, evenings.NAMES[who]) else ""


async def _raw(who: str, page: str, tokens: int, temp: float = 0.80) -> str:
    import poet
    return " ".join((await poet.continue_counselor(who, page, max_tokens=tokens, max_lines=1, temp=temp)).split())


def _name(text: str) -> str:
    """Up to where it stops being a name. Nothing if it never does, or if all it says is "place"."""
    m = re.match(r"^[\W_]*([^\W_][^.,;:!?\"”“()\n]*?)\s*(?:[.,;:!?\"”(\n]|\b(?:because|after|since|when|and then)\b)", text)
    words = m.group(1).split() if m else []
    if not 1 <= len(words) <= 9 or " ".join(words).lower() in ("place", "spot", "name", "same"):
        return ""
    small = {"of", "the", "a", "an", "and", "in", "on", "at", "to", "by", "no", "is"}
    name = "The " + " ".join(w if i and w.lower() in small else w[:1].upper() + w[1:] for i, w in enumerate(words))
    return name if len(name) <= 58 else ""
