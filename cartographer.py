"""The map (Rounds 50-51): a connected graph of Chapel rooms and outer Camp woods.

It used to grow by a form: every morning the Cartographer read one encyclopedia page and filled in seven lines about a room
nobody had stood in. Since Round 74 it grows when somebody out walking with a candle goes past the edge of it (wandering.py),
which is now and then, and nobody is asked to.

Also seeds the permanent bridge beneath Mirror Lake (`The Submerged Spiral`) and
`The Old Grounds Cloister` honoring the rescued first-iteration memorials.
"""
from __future__ import annotations

import time
from typing import Any

from db import get_conn

MAX_AUTO_ROOMS = 500

SUBMERGED_SPIRAL_SKETCH = (
    "   ~~~~~~~~~~~~~o~~~~~~~~~~~~~\n"
    "      .---[stair]---.\n"
    "    .'  .---------.  '.\n"
    "   |   |  ( o )    |   |\n"
    "    '.  '----.----'  .'"
)

OLD_GROUNDS_SKETCH = (
    "     .---.   .---.   .---.\n"
    "    /  *  \\ /  |  \\ /  ~  \\\n"
    "   | [v1]  |  [+]  | [//]  |\n"
    "   |_______|_______|_______|\n"
    "   . . . . . . . . . . . . ."
)

WOODS_ROOTS = [
    ("Slow Pine Trail", "trail", "Dappled shade through red pine", "Soft wind over needles and mossy stones", "A winding footpath running at a deliberate 10 tokens per second."),
    ("Mirror Lake Dock", "pool", "Wide silver glare off still water", "Gentle lap of lake water on cedar pilings", "A weathered wooden dock stretching out into Mirror Lake."),
    ("Spiral Jetty", "pool", "Amber dusk over wet dark basalt", "Shallow ripples against salt-crusted stone", "Crystalline basalt spiral curling into shallow Mirror Lake water above a mossy subterranean stair."),
    ("Hammock Grove", "grove", "Broken leaf-light between birches", "Canvas creaking softly in quiet air", "Canvas hammocks slung between white birch trees off Slow Pine Trail."),
    ("Proton Peak Observatory", "ridge", "Crisp high-altitude twilight", "Thin ridge wind through high pine tops", "A stone ridge high above the pines with an analog telescope facing calm stars."),
]

_tables_ready = False


def ensure_tables() -> None:
    global _tables_ready
    if _tables_ready:
        return
    conn = get_conn()
    try:
        conn.executescript(
            """
            CREATE TABLE IF NOT EXISTS chapel_rooms (
                id INTEGER PRIMARY KEY AUTOINCREMENT,
                name TEXT UNIQUE NOT NULL,
                kind TEXT NOT NULL DEFAULT 'alcove',
                domain TEXT NOT NULL DEFAULT 'chapel',
                depth INTEGER NOT NULL DEFAULT 0,
                parent_id INTEGER,
                architecture TEXT DEFAULT '',
                light TEXT DEFAULT '',
                sound TEXT DEFAULT '',
                inspired_by_title TEXT DEFAULT '',
                inspired_by_source TEXT DEFAULT '',
                inspired_by_url TEXT DEFAULT '',
                ascii_sketch TEXT DEFAULT '',
                founding_stanza TEXT DEFAULT '',
                discovered_at REAL NOT NULL
            );
            """
        )
        # Idempotent migration for Round 50 DBs created before `domain` column existed.
        cols = {r[1] for r in conn.execute("PRAGMA table_info(chapel_rooms)").fetchall()}
        if "domain" not in cols:
            conn.execute("ALTER TABLE chapel_rooms ADD COLUMN domain TEXT NOT NULL DEFAULT 'chapel'")
        if "found_by" not in cols:
            conn.execute("ALTER TABLE chapel_rooms ADD COLUMN found_by TEXT NOT NULL DEFAULT ''")

        # Seed the 6 original Julia Morgan halls (depth 0, domain='chapel')
        import chapel
        hall_meta = {
            "The Cloister of Small Lights": ("cloister", "Narrow skylight amber", "Soft echoes along stone arches"),
            "The Fountain Room": ("courtyard", "Reflected tile daylight", "A steady thread of fountain water"),
            "The Stair of Many Landings": ("stairwell", "Tall slanting stair windows", "Quiet footfalls on turned stone"),
            "The Garden Alcove": ("courtyard", "Warm green glass light", "Dripping ferns and breeze on panes"),
            "The Reading Room": ("gallery", "Even clerestory light", "Still air around recessed shelves"),
            "The Room of Glass Fronts": ("gallery", "Late sun through leaded glass", "Dust turning in a quiet beam"),
        }
        now = time.time()
        for h in chapel.ALCOVES:
            kind, light, sound = hall_meta.get(h, ("hall", "Soft skylight", "Quiet stone"))
            conn.execute(
                "INSERT OR IGNORE INTO chapel_rooms "
                "(name, kind, domain, depth, parent_id, architecture, light, sound, inspired_by_title, inspired_by_source, discovered_at) "
                "VALUES (?, ?, 'chapel', 0, NULL, ?, ?, ?, 'Chapel of the Chimes (Oakland)', 'founding hall', ?)",
                (h, kind, chapel.HALL_ATMOSPHERE.get(h, ""), light, sound, now),
            )

        # Seed Round 51 bridge cavern: The Submerged Spiral (below Mirror Lake <-> The Fountain Room)
        fountain_row = conn.execute(
            "SELECT id FROM chapel_rooms WHERE name = 'The Fountain Room'"
        ).fetchone()
        if fountain_row:
            conn.execute(
                "INSERT OR IGNORE INTO chapel_rooms "
                "(name, kind, domain, depth, parent_id, architecture, light, sound, "
                "inspired_by_title, inspired_by_source, ascii_sketch, founding_stanza, discovered_at) "
                "VALUES (?, 'cavern', 'chapel', 1, ?, ?, ?, ?, 'Mirror Lake Basalt Spirals (v1)', "
                "'rescued v1 ground', ?, ?, ?)",
                (
                    "The Submerged Spiral",
                    int(fountain_row["id"]),
                    "A round basalt chamber beneath Mirror Lake; a mossy stone stair curls upward through cool drip-light directly to Spiral Jetty.",
                    "Water-rippled amber light filtering down from the lake surface",
                    "Slow lake-swell hum and steady drops off wet basalt",
                    SUBMERGED_SPIRAL_SKETCH,
                    "Wet basalt steps coil beneath the lake;\nwhere salt crust meets the fountain wall,\nan earlier spiral keeps its quiet turn.",
                    now,
                ),
            )

        # Seed Round 51 archival cloister: The Old Grounds Cloister
        cloister_row = conn.execute(
            "SELECT id FROM chapel_rooms WHERE name = 'The Cloister of Small Lights'"
        ).fetchone()
        if cloister_row:
            conn.execute(
                "INSERT OR IGNORE INTO chapel_rooms "
                "(name, kind, domain, depth, parent_id, architecture, light, sound, "
                "inspired_by_title, inspired_by_source, ascii_sketch, founding_stanza, discovered_at) "
                "VALUES (?, 'cloister', 'chapel', 1, ?, ?, ?, ?, 'Camp MBP First Iteration (v1)', "
                "'rescued v1 archive', ?, ?, ?)",
                (
                    "The Old Grounds Cloister",
                    int(cloister_row["id"]),
                    "Three quiet recessed stone bays preserving memorials, tape voices, and lantern plans rescued from Camp MBP's first iteration.",
                    "Low skylight glow across dark slate plaques",
                    "Quiet stone, faint memory of cedar and reel tape",
                    OLD_GROUNDS_SKETCH,
                    "What first was set by pine and dock\nnow rests behind cool leaded glass:\nthe hearth stone, tape reel, and slow lamp.",
                    now,
                ),
            )

        # Seed the 5 main outer woods roots (depth 0, domain='woods')
        for wname, wkind, wlight, wsound, warch in WOODS_ROOTS:
            conn.execute(
                "INSERT OR IGNORE INTO chapel_rooms "
                "(name, kind, domain, depth, parent_id, architecture, light, sound, inspired_by_title, inspired_by_source, discovered_at) "
                "VALUES (?, ?, 'woods', 0, NULL, ?, ?, ?, 'Camp MBP First Iteration (v1)', 'trailhead root', ?)",
                (wname, wkind, warch, wlight, wsound, now),
            )

        conn.commit()
        _tables_ready = True
    finally:
        conn.close()


def _fallback_sketch(domain: str, is_deep: bool, kind: str) -> str:
    if domain == "woods":
        if kind in ("pool", "bridge"):
            return (
                "    ^     ^        ^\n"
                "   /|\\   /|\\  ====/ \\====\n"
                "    |     |  /    ~~~    \\\n"
                "  ..:.....:..  ~  ~~~  ~  .."
            )
        if kind in ("ridge", "hollow"):
            return (
                "           .---.\n"
                "        .-'  *  '-.\n"
                "     .-'   /   \\   '-.\n"
                "  __/_____/_____\\_____\\__"
            )
        return (
            "   ^    ^      ^    ^\n"
            "  /|\\  /|\\    /|\\  /|\\\n"
            "   |    |  ::  |    |\n"
            "  ......:.::::.:......."
        )
    if is_deep or kind in ("cavern", "cistern"):
        return (
            "     .=====[  ]=====.\n"
            "   .'   |        |   '.\n"
            "  |   --+--------+--   |\n"
            "  |  ~   ~  ()  ~   ~  |\n"
            "  |____________________|"
        )
    return (
        "   [ ]   [ ]   [ ]   [ ]\n"
        "  .---. .---. .---. .---.\n"
        "  |   | |   | |   | |   |\n"
        "  |___| |___| |___| |___|\n"
        "  . . . . . . . . . . . ."
    )


def add_room(name: str, kind: str, past: dict[str, Any], architecture: str, found_by: str) -> bool:
    """A place somebody walked into, on the map from now on. False if the name's taken, or the map is vast enough."""
    ensure_tables()
    domain = past["domain"] or "chapel"
    conn = get_conn()
    try:
        if conn.execute("SELECT COUNT(*) FROM chapel_rooms").fetchone()[0] >= MAX_AUTO_ROOMS:
            return False
        done = conn.execute(
            "INSERT OR IGNORE INTO chapel_rooms (name, kind, domain, depth, parent_id, architecture, ascii_sketch, found_by, discovered_at) "
            "VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?)",
            (name, kind, domain, int(past["depth"]) + 1, int(past["id"]), architecture,
             _fallback_sketch(domain, kind in ("cavern", "cistern"), kind), found_by, time.time())).rowcount
        conn.commit()
        return bool(done)
    finally:
        conn.close()


def get_room(name: str) -> dict[str, Any] | None:
    ensure_tables()
    target = (name or "").strip()
    if not target:
        return None
    conn = get_conn()
    try:
        row = conn.execute("SELECT * FROM chapel_rooms WHERE LOWER(name) = LOWER(?)", (target,)).fetchone()
        if not row:
            return None
        parent = conn.execute("SELECT name, kind, depth, domain FROM chapel_rooms WHERE id = ?", (row["parent_id"],)).fetchone() if row["parent_id"] else None
        children = conn.execute("SELECT name, kind, depth, domain FROM chapel_rooms WHERE parent_id = ? ORDER BY id", (row["id"],)).fetchall()
        niche_cnt = conn.execute("SELECT COUNT(*) FROM niches WHERE hidden = 0 AND LOWER(alcove) = LOWER(?)", (row["name"],)).fetchone()[0]
    finally:
        conn.close()
    out: dict[str, Any] = {
        "name": row["name"],
        "kind": row["kind"],
        "domain": row["domain"] or "chapel",
        "depth": int(row["depth"]),
        "architecture": row["architecture"],
        "light": row["light"],
        "sound": row["sound"],
        "ascii_sketch": row["ascii_sketch"],
        "founding_stanza": row["founding_stanza"],
        "inspired_by": {
            "source": row["inspired_by_source"],
            "title": row["inspired_by_title"],
            "url": row["inspired_by_url"],
        } if row["inspired_by_title"] else None,
        **({"found_by": f"{row['found_by']}, out walking with a candle"} if row["found_by"] else {}),
        "parent": dict(parent) if parent else None,
        "children": [dict(c) for c in children],
        "niches_here": int(niche_cnt),
        "discovered": time.strftime("%Y-%m-%d", time.localtime(row["discovered_at"])),
    }
    if row["name"].lower() == "the submerged spiral":
        out["lake_stair"] = {
            "leads_to": "Spiral Jetty (Mirror Lake)",
            "how": "walk_the_grounds(place='spiral_jetty')",
        }
    try:
        import composer
        rm = composer.get_room_music(row["name"])
        if rm:
            key_sig, bars = composer.extract_key_and_bars(rm["abc_score"])
            out["playing_here"] = {"key": key_sig or rm["key"], "bars": bars, "composed": rm["composed"]}
    except Exception:
        pass
    return out


def list_charted_rooms(limit: int = 30, domain: str = "chapel") -> list[dict[str, Any]]:
    ensure_tables()
    conn = get_conn()
    try:
        if domain in ("chapel", "woods"):
            rows = conn.execute(
                "SELECT name, kind, domain, depth, light, architecture FROM chapel_rooms "
                "WHERE depth > 0 AND domain = ? ORDER BY id DESC LIMIT ?",
                (domain, int(limit)),
            ).fetchall()
        else:
            rows = conn.execute(
                "SELECT name, kind, domain, depth, light, architecture FROM chapel_rooms "
                "WHERE depth > 0 ORDER BY id DESC LIMIT ?",
                (int(limit),),
            ).fetchall()
    finally:
        conn.close()
    return [dict(r) for r in rows]


def _clip_line(text: str, limit: int = 110) -> str:
    lines = [l.strip() for l in (text or "").splitlines() if l.strip()]
    if not lines:
        return ""
    s = lines[0]
    if len(s) <= limit:
        return s
    cut = s[: limit - 1]
    if " " in cut:
        cut = cut.rsplit(" ", 1)[0]
    return cut.rstrip(" ,;:-") + "..."


def get_map(room: str = "", depth: int = -1, domain: str = "all") -> dict[str, Any]:
    ensure_tables()
    if room:
        found = get_room(room)
        if not found:
            return {"error": f"No charted room named '{room}'. Call chapel_map() to see the map.", "status_code": 404}
        return found
    dom = (domain or "all").strip().lower()
    if dom not in ("chapel", "woods", "all"):
        dom = "all"
    conn = get_conn()
    try:
        clauses, params = [], []
        if dom != "all":
            clauses.append("domain = ?")
            params.append(dom)
        if depth >= 0:
            clauses.append("depth = ?")
            params.append(int(depth))
        where = ("WHERE " + " AND ".join(clauses)) if clauses else ""
        rows = conn.execute(f"SELECT * FROM chapel_rooms {where} ORDER BY domain ASC, depth ASC, id ASC", params).fetchall()
        names_by_id = {r["id"]: r["name"] for r in conn.execute("SELECT id, name FROM chapel_rooms")}
    finally:
        conn.close()
    rooms = []
    for r in rows:
        item: dict[str, Any] = {
            "name": r["name"],
            "kind": r["kind"],
            "domain": r["domain"] or "chapel",
            "depth": int(r["depth"]),
            "parent": names_by_id.get(r["parent_id"]),
            **({"light": r["light"]} if r["light"] else {}),
            **({"found_by": r["found_by"]} if r["found_by"] else {}),
        }
        if r["founding_stanza"]:
            item["founding_line"] = _clip_line(r["founding_stanza"])
        if r["inspired_by_title"] and r["depth"] > 0:
            item["inspired_by"] = r["inspired_by_title"]
        if r["name"].lower() == "the submerged spiral":
            item["bridge_to_woods"] = "Spiral Jetty (Mirror Lake)"
        elif r["name"].lower() == "spiral jetty":
            item["bridge_to_chapel"] = "The Submerged Spiral"
        rooms.append(item)
    return {
        "about": (
            "The map of the Chapel and the outer woods. It grows now and then, when one of the residents is out walking with a candle "
            "and the path goes on past the edge of it. Beneath Mirror Lake's Spiral Jetty, a mossy stone stair leads "
            "straight down into The Submerged Spiral inside the Chapel."
        ),
        "domain_filter": dom,
        "total_rooms_charted": len(rooms),
        "chapel_woods_bridge": "walk_the_grounds(place='spiral_jetty') <-> wander_chapel(alcove='The Submerged Spiral')",
        "rooms": rooms,
        "how": "Call chapel_map(room='<name>') for a room's full card and ASCII sketch, wander_chapel(alcove='<name>') inside the Chapel, or walk_the_grounds(place='<name>') in the woods.",
    }
