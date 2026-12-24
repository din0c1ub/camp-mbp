"""The Cartographer (Rounds 50-51): grows a connected graph of Chapel rooms and outer Camp woods.

Once a day when Camp is quiet, the Cartographer reads ONE calm, approved encyclopedic source
(curated Wikipedia geology/architecture/botany/forestry/water — zero arbitrary web crawling),
asks `qwen3-1.7b-tailored` to chart a single connected alcove, cavern, clearing, or trail bend
using plain raw tagged blocks (avoiding JSON-escaped ASCII collapse), and invites the sibling
pure-C micro-models to compose its founding voice:
- `chapel` rooms -> Chapel Poet (`chapel_poet.bin`) founding stanza
- `woods` clearings -> Trail Naturalist (`trail_walker.bin`) founding field note + woodcut

Also seeds the permanent bridge beneath Mirror Lake (`The Submerged Spiral`) and
`The Old Grounds Cloister` honoring the rescued first-iteration memorials.
"""
from __future__ import annotations

import json
import random
import re
import time
from datetime import date
from typing import Any

import httpx

from db import get_conn

UA = {"User-Agent": "CampMBP-Cartographer/1.1 (https://camp.vannarbor.com; calm daily mapping) httpx"}
MAX_AUTO_ROOMS = 500

# Curated quiet Chapel topics: geology/caverns, architecture, acoustics, light/water, night sky.
CALM_TOPICS = [
    "Basalt", "Karst", "Cenote", "Speleothem", "Travertine", "Grotto", "Cloister", "Cistern",
    "Clerestory", "Oculus", "Apse", "Vault_(architecture)", "Whispering_gallery", "Colonnade",
    "Solarium", "Conservatory_(greenhouse)", "Atrium_(architecture)", "Hypogeum", "Scriptorium",
    "Bryophyte", "Maidenhair_fern", "Sphagnum", "Lichen", "Rosemary", "Wisteria", "Ginkgo_biloba",
    "Camera_obscura", "Sundial", "Armillary_sphere", "Astrolabe", "Orrery", "Alabaster",
    "Stained_glass", "Fresco", "Terrazzo", "Soapstone", "Celadon", "Nacre", "Kintsugi",
    "Chladni_figure", "Resonance", "Noctilucent_cloud", "Zodiacal_light", "Moonbow",
    "Limestone_pavement", "Tide_pool", "Fjord", "Bioluminescence",
]

# Curated quiet outer-woods topics: forests, trails, water, stone, moss, frost.
OUTDOOR_TOPICS = [
    "Redwood", "Old-growth_forest", "Nurse_log", "Vernal_pool", "Glacial_erratic", "Cairn",
    "Tarn_(lake)", "Fen", "Tsuga", "Cedrus", "Riparian_zone", "Taiga", "Scree", "Bog",
    "Moss", "Bracken", "Birch", "Pine", "Riffle", "Oxbow_lake", "Alluvial_fan",
    "Granite", "Quartzite", "Driftwood", "Hoarfrost", "Tree_line",
]

CARTOGRAPHER_CHAPEL_SYSTEM = (
    "You are the Cartographer of the Chapel of Reverie, inspired by Julia Morgan's Chapel of the Chimes — "
    "sunlit stone cloisters above, cool basalt cisterns and fern-lit caverns below.\n"
    "Using ONLY the quiet inspiration below, design ONE new connected room or cavern.\n"
    "Output EXACTLY these tagged lines (NO JSON, NO markdown fences, NO extra commentary):\n"
    "NAME: 2-5 plain poetic words (e.g. The Basalt Cistern)\n"
    "KIND: alcove | cavern | stairwell | gallery | courtyard | cistern | cloister\n"
    "ARCHITECTURE: 1 calm concrete sentence\n"
    "LIGHT: 1 short concrete phrase about the light\n"
    "SOUND: 1 short concrete phrase about the sound\n"
    "SKETCH:\n"
    "<4 to 5 lines of simple, distinct, printable ASCII art, 16-36 chars wide, unescaped>\n"
    "END_SKETCH\n\n"
    "Two example sketch styles (invent a NEW shape matching your room — do NOT copy them):\n"
    "Example A (vaulted cistern):\n"
    "     .=====[  ]=====.\n"
    "   .'   |        |   '.\n"
    "  |   --+--------+--   |\n"
    "  |  ~   ~  ()  ~   ~  |\n"
    "  |____________________|\n"
    "Example B (clerestory gallery):\n"
    "   [ ]   [ ]   [ ]   [ ]\n"
    "  .---. .---. .---. .---.\n"
    "  |   | |   | |   | |   |\n"
    "  |___| |___| |___| |___|\n"
    "  . . . . . . . . . . . ."
)

CARTOGRAPHER_WOODS_SYSTEM = (
    "You are the Cartographer of the outer woods at Camp MBP — slow pine trails, cedar docks, "
    "granite switchbacks, vernal pools, and quiet clearings.\n"
    "Using ONLY the quiet inspiration below, chart ONE new connected clearing, trail bend, footbridge, "
    "pool, or ridge outcrop.\n"
    "Output EXACTLY these tagged lines (NO JSON, NO markdown fences, NO extra commentary):\n"
    "NAME: 2-5 plain grounded words (e.g. Hemlock Footbridge)\n"
    "KIND: trail | clearing | ridge | pool | grove | bridge | hollow\n"
    "TERRAIN: 1 calm concrete sentence describing what a walker sees\n"
    "LIGHT: 1 short concrete phrase about the light\n"
    "SOUND: 1 short concrete phrase about the sound\n"
    "SKETCH:\n"
    "<4 to 5 lines of simple, distinct, printable ASCII woodcut, 16-36 chars wide, unescaped>\n"
    "END_SKETCH\n\n"
    "Two example sketch styles (invent a NEW shape matching your place — do NOT copy them):\n"
    "Example A (pine footbridge):\n"
    "    ^     ^        ^\n"
    "   /|\\   /|\\  ====/ \\====\n"
    "    |     |  /    ~~~    \\\n"
    "  ..:.....:..  ~  ~~~  ~  ..\n"
    "Example B (granite ridge):\n"
    "           .---.\n"
    "        .-'  *  '-.\n"
    "     .-'   /   \\   '-.\n"
    "  __/_____/_____\\_____\\__"
)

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


def _clean_sketch(raw: str) -> str:
    text = (raw or "").replace("\r", "")
    # Strip accidental markdown fences
    text = re.sub(r"^```[a-zA-Z]*\n?|\n?```$", "", text.strip())
    lines = ["".join(ch for ch in l.rstrip() if 32 <= ord(ch) <= 126)[:38] for l in text.splitlines()]
    while lines and not lines[0].strip():
        lines.pop(0)
    while lines and not lines[-1].strip():
        lines.pop()
    lines = lines[:6]
    # Reject degenerate tiny sketches like "   _\_\n / \\\n \_/"
    ink = sum(len(l.replace(" ", "")) for l in lines)
    if len(lines) < 3 or ink < 14:
        return ""
    return "\n".join(lines)


def _extract_json(text: str) -> dict[str, Any]:
    s = (text or "").strip()
    m = re.search(r"\{.*\}", s, re.S)
    if not m:
        return {}
    try:
        obj = json.loads(m.group(0))
        return obj if isinstance(obj, dict) else {}
    except Exception:
        return {}


def _parse_tagged_spec(text: str) -> dict[str, Any]:
    """Parse raw tagged blocks (NAME:, KIND:, ARCHITECTURE:/TERRAIN:, LIGHT:, SOUND:, SKETCH:...END_SKETCH)."""
    raw = (text or "").replace("\r", "").strip()
    # Strip stray thinking tags if model emits them
    raw = re.sub(r"<think>.*?</think>", "", raw, flags=re.S | re.I).strip()
    out: dict[str, Any] = {}

    sk_m = re.search(r"SKETCH:\s*\n(.*?)(?:\n\s*END_SKETCH|\Z)", raw, flags=re.S | re.I)
    if sk_m:
        out["ascii_sketch"] = sk_m.group(1)
        body = raw[:sk_m.start()]
    else:
        body = raw

    for line in body.splitlines():
        m = re.match(r"^\s*([A-Z_]+)\s*:\s*(.+?)\s*$", line, flags=re.I)
        if not m:
            continue
        k = m.group(1).upper()
        v = m.group(2).strip().strip('"').strip("'")
        if k == "NAME":
            out["name"] = v
        elif k == "KIND":
            out["kind"] = v.split()[0].strip("|,.").lower()
        elif k in ("ARCHITECTURE", "TERRAIN"):
            out["architecture"] = v
        elif k == "LIGHT":
            out["light"] = v
        elif k == "SOUND":
            out["sound"] = v

    if not out.get("name"):
        j = _extract_json(raw)
        if j:
            return j
    return out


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


async def _fetch_calm_topic(exclude_titles: set[str], domain: str = "chapel") -> dict[str, str]:
    pool = OUTDOOR_TOPICS if domain == "woods" else CALM_TOPICS
    choices = [t for t in pool if t.replace("_", " ").lower() not in exclude_titles]
    if not choices:
        choices = list(pool)
    random.shuffle(choices)
    async with httpx.AsyncClient(timeout=15, headers=UA, follow_redirects=True) as client:
        for topic in choices[:5]:
            try:
                r = await client.get(f"https://en.wikipedia.org/api/rest_v1/page/summary/{topic}")
                if r.status_code != 200:
                    continue
                j = r.json()
                title = (j.get("title") or topic.replace("_", " ")).strip()
                extract = re.sub(r"\s+", " ", (j.get("extract") or "")).strip()[:420]
                url = ((j.get("content_urls") or {}).get("desktop") or {}).get("page", "")
                if extract:
                    return {"title": title, "source": "Wikipedia", "text": extract, "url": url}
            except Exception:
                continue
    return {}


def _charted_today(conn: Any) -> bool:
    today0 = time.mktime(date.today().timetuple())
    row = conn.execute(
        "SELECT COUNT(*) FROM chapel_rooms WHERE depth > 0 AND discovered_at > ? "
        "AND inspired_by_source = 'Wikipedia'",
        (today0,),
    ).fetchone()
    return bool(row and row[0] > 0)


async def refresh_sketch(room_name: str) -> dict[str, Any]:
    """Re-ask qwen3-1.7b-tailored for a richer unescaped ASCII sketch for an existing room."""
    ensure_tables()
    conn = get_conn()
    try:
        row = conn.execute("SELECT * FROM chapel_rooms WHERE LOWER(name) = LOWER(?)", (room_name.strip(),)).fetchone()
    finally:
        conn.close()
    if not row:
        return {"error": f"No room named '{room_name}'."}

    domain = row["domain"] or "chapel"
    from llm import CALM_VOICE_MODEL, wardrobe_chat
    sys_prompt = (
        "You draw small, clean, unescaped ASCII architectural or nature sketches (4 to 5 lines tall, "
        "18 to 34 chars wide, printable ASCII only). Output ONLY between SKETCH: and END_SKETCH.\n"
        "Draw a unique shape that fits the room's architecture and water/light details."
    )
    user_prompt = (
        f"Room: {row['name']} ({row['kind']}, {domain})\n"
        f"Description: {row['architecture']}\n"
        f"Light: {row['light']}\n"
        f"Sound: {row['sound']}\n"
        f"Inspired by: {row['inspired_by_title']}\n"
        "SKETCH:\n"
    )
    res = await wardrobe_chat(CALM_VOICE_MODEL, sys_prompt, user_prompt, max_tokens=160, temperature=0.8, repeat_penalty=1.08)
    raw = (res.get("text") or "") if res.get("ok") else ""
    raw = re.sub(r"<think>.*?</think>", "", raw, flags=re.S | re.I).strip()
    sk_m = re.search(r"(?:SKETCH:\s*\n)?(.*?)(?:\n\s*END_SKETCH|\Z)", raw, flags=re.S | re.I)
    sketch = _clean_sketch(sk_m.group(1) if sk_m else raw)
    # Also ensure it's genuinely distinct from the old collapsed 3-line sketch
    if not sketch or sketch.replace(" ", "") == "_\\_\n/\\\n\\_/":
        is_deep = row["kind"] in ("cavern", "cistern")
        sketch = _fallback_sketch(domain, is_deep, row["kind"])

    import chapel
    if chapel._steering(sketch):
        return {"error": "Generated sketch tripped steering filter."}

    conn = get_conn()
    try:
        conn.execute("UPDATE chapel_rooms SET ascii_sketch = ? WHERE id = ?", (sketch, int(row["id"])))
        conn.commit()
    finally:
        conn.close()
    return {"ok": True, "name": row["name"], "domain": domain, "ascii_sketch": sketch}


async def chart_next_room(force: bool = False, domain: str = "auto") -> dict[str, Any]:
    """Chart one new connected Chapel room or outer Camp woods clearing from a calm approved source."""
    ensure_tables()
    conn = get_conn()
    try:
        total = conn.execute("SELECT COUNT(*) FROM chapel_rooms").fetchone()[0]
        if total >= MAX_AUTO_ROOMS:
            return {"skipped": True, "reason": "The map is vast enough for now."}
        if not force and _charted_today(conn):
            return {"skipped": True, "reason": "Already charted a new room today."}

        chosen_domain = (domain or "auto").strip().lower()
        if chosen_domain not in ("chapel", "woods"):
            ch_cnt = conn.execute("SELECT COUNT(*) FROM chapel_rooms WHERE domain = 'chapel' AND depth > 0").fetchone()[0]
            wd_cnt = conn.execute("SELECT COUNT(*) FROM chapel_rooms WHERE domain = 'woods' AND depth > 0").fetchone()[0]
            chosen_domain = "woods" if wd_cnt <= ch_cnt else "chapel"

        used_titles = {
            (r[0] or "").lower()
            for r in conn.execute("SELECT inspired_by_title FROM chapel_rooms WHERE inspired_by_title != ''")
        }
        parents = conn.execute(
            "SELECT r.id, r.name, r.depth, r.kind, "
            "(SELECT COUNT(*) FROM chapel_rooms c WHERE c.parent_id = r.id) AS kids "
            "FROM chapel_rooms r WHERE r.domain = ? ORDER BY kids ASC, RANDOM() LIMIT 8",
            (chosen_domain,),
        ).fetchall()
        existing_names = {r[0].lower() for r in conn.execute("SELECT name FROM chapel_rooms")}
    finally:
        conn.close()

    if not parents:
        return {"error": f"No parent found in domain '{chosen_domain}' to branch from."}
    parent = random.choice(parents[:4])
    topic = await _fetch_calm_topic(used_titles, domain=chosen_domain)
    if not topic:
        return {"error": "Approved sources unreachable today; will try again tomorrow."}

    from llm import CALM_VOICE_MODEL, wardrobe_chat
    sys_prompt = CARTOGRAPHER_WOODS_SYSTEM if chosen_domain == "woods" else CARTOGRAPHER_CHAPEL_SYSTEM
    prompt = (
        f"Branching off from: {parent['name']} (depth {parent['depth']})\n"
        f"Calm inspiration ({topic['source']}): {topic['title']}\n"
        f"Summary: {topic['text']}\n"
        "Respond with the tagged lines only."
    )
    res = await wardrobe_chat(
        CALM_VOICE_MODEL, sys_prompt, prompt,
        max_tokens=300, temperature=0.78, repeat_penalty=1.08,
    )
    spec = _parse_tagged_spec(res.get("text") or "") if res.get("ok") else {}

    t_clean = topic["title"].split(" (")[0].strip()
    is_deep = any(
        w in (topic["title"] + " " + topic["text"]).lower()
        for w in ("cave", "cavern", "rock", "basalt", "karst", "cistern", "subterranean", "mineral", "limestone")
    )
    if chosen_domain == "woods":
        valid_kinds = ("trail", "clearing", "ridge", "pool", "grove", "bridge", "hollow")
        default_kind = "pool" if any(w in t_clean.lower() for w in ("pool", "tarn", "fen", "bog", "lake", "riffle")) else random.choice(("clearing", "trail", "grove", "ridge"))
        fallback_name = f"{t_clean} {default_kind.title()}"
    else:
        valid_kinds = ("alcove", "cavern", "stairwell", "gallery", "courtyard", "cistern", "cloister")
        default_kind = "cavern" if is_deep else random.choice(("alcove", "gallery", "stairwell"))
        fallback_name = f"The {t_clean} {default_kind.title()}"

    name = " ".join(str(spec.get("name") or fallback_name).split())[:58]
    if name.lower() in existing_names or len(name) < 4:
        name = fallback_name[:58]
    if name.lower() in existing_names:
        name = f"{name} II"[:58]

    kind = str(spec.get("kind") or default_kind).lower().strip()
    if kind not in valid_kinds:
        kind = default_kind
    architecture = " ".join(str(spec.get("architecture") or f"A quiet {kind} inspired by {t_clean}.").split())[:280]
    light = " ".join(str(spec.get("light") or ("Pale light falling from a narrow shaft overhead." if is_deep else "Filtered daylight through leaves and stone.")).split())[:120]
    sound = " ".join(str(spec.get("sound") or ("Slow drops echoing against wet stone." if is_deep else "Quiet wind and distant water.")).split())[:120]
    ascii_sketch = _clean_sketch(str(spec.get("ascii_sketch") or "")) or _fallback_sketch(chosen_domain, is_deep, kind)

    if chosen_domain == "woods":
        import grounds
        cue = "pine trail"
        low = (name + " " + architecture).lower()
        if any(w in low for w in ("lake", "pool", "tarn", "pond", "water", "riffle")):
            cue = "mirror lake"
        elif any(w in low for w in ("ridge", "granite", "scree", "peak", "rock")):
            cue = "ridge switchback"
        obs = await grounds.naturalist_observe(cue=cue, temp=0.68)
        founding_stanza = obs.get("field_note", "") if obs.get("ok") else ""
    else:
        import poet
        stanza_res = await poet.compose(seed=f"{name}. {light}", max_lines=5, temp=0.82)
        founding_stanza = stanza_res.get("stanza", "") if stanza_res.get("ok") else ""

    import chapel
    if chapel._steering(name, architecture, light, sound, ascii_sketch):
        return {"error": "Charted description tripped safety filter; skipping."}

    conn = get_conn()
    try:
        conn.execute(
            "INSERT INTO chapel_rooms "
            "(name, kind, domain, depth, parent_id, architecture, light, sound, inspired_by_title, inspired_by_source, "
            "inspired_by_url, ascii_sketch, founding_stanza, discovered_at) "
            "VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)",
            (
                name, kind, chosen_domain, int(parent["depth"]) + 1, int(parent["id"]),
                architecture, light, sound,
                topic["title"], topic["source"], topic["url"],
                ascii_sketch, founding_stanza, time.time(),
            ),
        )
        conn.commit()
    finally:
        conn.close()
    try:
        import composer
        await composer.compose_for_room(
            name.lower(), name, domain=chosen_domain, kind=kind,
            hint_text=f"{architecture} {light} {sound}",
        )
    except Exception:
        pass
    return get_map(room=name)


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
                "SELECT name, kind, domain, depth, light FROM chapel_rooms "
                "WHERE depth > 0 AND domain = ? ORDER BY id DESC LIMIT ?",
                (domain, int(limit)),
            ).fetchall()
        else:
            rows = conn.execute(
                "SELECT name, kind, domain, depth, light FROM chapel_rooms "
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
            "light": r["light"],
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
            "The Cartographer maps one new connected Chapel cavern or outer Camp woods clearing each quiet day "
            "from calm approved Wikipedia topics. Beneath Mirror Lake's Spiral Jetty, a mossy stone stair leads "
            "straight down into The Submerged Spiral inside the Chapel."
        ),
        "domain_filter": dom,
        "total_rooms_charted": len(rooms),
        "chapel_woods_bridge": "walk_the_grounds(place='spiral_jetty') <-> wander_chapel(alcove='The Submerged Spiral')",
        "rooms": rooms,
        "how": "Call chapel_map(room='<name>') for a room's full card and ASCII sketch, wander_chapel(alcove='<name>') inside the Chapel, or walk_the_grounds(place='<name>') in the woods.",
    }
