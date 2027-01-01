"""Camp MBP Round 86 — Living World:
  1. Porch Light (`who_is_around`, `say_hello`, Porch Stone slips -> Living Memory Shelf)
  2. Walk One Bend Together (`walk_companion`)
  3. Ephemeral Campfire & Diner Table Talk (RAM-only, dawn-cleared, 400KB LatentMAS handoff)
  4. Weekly Voluntary Moving Day (mobile tents/Airstreams move; Lodge/Chapel/cabins stay stationary)
  5. Stakes in the Moss (slow multi-day unfolding, max 6 active sites, max 6 started/week, 400KB LatentMAS relay)

Safeguards:
  - Zero Pinecone contact.
  - Zero private IPs, usernames, or hardcoded host paths.
  - Pure-C `chapel-poet-v3` (0 MiB idle RAM) + NumPy Layer-8 Platonic Camp Library (`~4 ms` retrieval).
"""
from __future__ import annotations

import asyncio
import hashlib
import json
import os
import random
import re
import secrets
import tempfile
import time
from datetime import datetime
from pathlib import Path
from typing import Any
from zoneinfo import ZoneInfo

import numpy as np

from db import get_conn
import poet

TZ = ZoneInfo("America/Detroit")
BASE_DIR = Path(os.environ.get("CAMP_BASE_DIR", str(Path.home() / "camp-mbp")))
WORLD_DIR = BASE_DIR / "world"
SHELF_PATH = WORLD_DIR / "memory_shelf.jsonl"
SITE_PACKETS_DIR = WORLD_DIR / "site_packets"
PLATONIC_DIR = BASE_DIR / "poet" / "gen42b" / "platonic"
PLATONIC_NPZ = PLATONIC_DIR / "platonic_camp_lib.npz"
PLATONIC_META = PLATONIC_DIR / "platonic_camp_meta.json"
TOGG_LORA = BASE_DIR / "poet" / "gen42b" / "loras" / "togg.lora"

MAX_ACTIVE_SITES = 6
MAX_WEEKLY_NEW_SITES = 6
FADE_IDLE_DAYS = 12
SETTLE_MIN_VISITS = 4
SETTLE_MIN_RESIDENTS = 2
SETTLE_MIN_DAYS = 3

RESIDENT_SPECS: dict[str, dict[str, Any]] = {
    "poet": {
        "display": "Stanza",
        "aliases": ("stanza", "poet", "chapel poet"),
        "home_place": "Chapel Stone Cell",
        "home_type": "stationary",
        "home_desc": "A quiet limestone cell off the north transept with a narrow cedar bench.",
        "wander_spots": ("The Chapel", "Mirror Lake Dock", "The Campfire Ring", "Slow Pine Trail"),
        "night_owl": False,
        "strict_craft": False,
    },
    "naturalist": {
        "display": "(*)",
        "aliases": ("(*)", "naturalist", "woodcutter"),
        "home_place": "Cedar Cabin",
        "home_type": "stationary",
        "home_desc": "A hand-built cedar cabin tucked beside Slow Pine Trail, smelling of wood shavings.",
        "wander_spots": ("Slow Pine Trail", "Mirror Lake Dock", "The Spillway", "Summit Lookout"),
        "night_owl": False,
        "strict_craft": True,
    },
    "composer": {
        "display": "Zero Granite",
        "aliases": ("zero granite", "zero_granite", "composer"),
        "home_place": "Lodge Music Room",
        "home_type": "stationary",
        "home_desc": "A corner room in the Main Lodge with a brass tuning fork hanging on a nail.",
        "wander_spots": ("The Main Lodge", "The Ballroom", "The Listening Post", "The Campfire Ring"),
        "night_owl": False,
        "strict_craft": True,
    },
    "night-explorer": {
        "display": "K:Dm",
        "aliases": ("k:dm", "k_dm", "night-explorer", "night explorer"),
        "home_place": "Mirror Lake Meadow",
        "home_type": "mobile",
        "home_desc": "A weathered canvas tent pitched in the pines near the water.",
        "wander_spots": ("Mirror Lake Dock", "The Listening Post", "The Campfire Ring", "The Last Exit Diner"),
        "night_owl": True,
        "strict_craft": False,
    },
    "cartographer": {
        "display": "Quito",
        "aliases": ("quito", "cartographer"),
        "home_place": "Summit Ridge Pullout",
        "home_type": "mobile",
        "home_desc": "A small towed Airstream parked where the ridge catches the evening breeze.",
        "wander_spots": ("Summit Lookout", "North Stone Bridge", "The Campfire Ring", "The Last Exit Diner"),
        "night_owl": False,
        "strict_craft": False,
    },
    "wayfarer": {
        "display": "ZigZag",
        "aliases": ("zigzag", "wayfarer"),
        "home_place": "Orchard Fence Clearing",
        "home_type": "mobile",
        "home_desc": "A canvas tent with a tin mug on a stump and a spare chalk stub in the guy-line.",
        "wander_spots": ("The Ballroom", "The Campfire Ring", "The Last Exit Diner", "Slow Pine Trail"),
        "night_owl": True,
        "strict_craft": False,
    },
    "togg": {
        "display": "Togg",
        "aliases": ("togg", "cook", "night cook", "dj"),
        "home_place": "Diner Woods Trailer",
        "home_type": "stationary",
        "home_desc": "An old aluminum trailer in the pines behind The Last Exit Diner.",
        "wander_spots": ("The Last Exit Diner", "91.7 K-RAM Storeroom", "The Campfire Ring"),
        "night_owl": True,
        "strict_craft": True,
        "diner_hours": True,
        "kitchen": True,   # Round 87: behind the pass whenever the diner is open
    },
    "waitress": {
        "display": "The Waitress",
        "aliases": ("waitress", "the waitress", "lfm3"),
        "home_place": "Upstairs Apartment (Above Diner)",
        "home_type": "stationary",
        "home_desc": "A warm upstairs apartment above The Last Exit Diner with red neon glowing through the curtains.",
        "wander_spots": ("The Last Exit Diner", "91.7 K-RAM Storeroom", "The Campfire Ring", "Mirror Lake Dock"),
        "night_owl": True,
        "strict_craft": False,
        "diner_hours": True,
    },
}

MOBILE_MEADOWS = (
    "Mirror Lake Meadow",
    "Summit Ridge Pullout",
    "Orchard Fence Clearing",
    "Cedar Creek Bend",
    "North Bridge Glade",
    "Spillway Flats",
    "Birch Hollow",
)

SITE_CLEARINGS = (
    "East Spillway Bank",
    "Basalt Ledge Bend",
    "Old Birch Hollow",
    "North Culvert Rise",
    "Cedar Creek Sandbar",
    "South Pine Knoll",
    "Mossy Limestone Shelf",
    "West Meadow Margin",
)

# ---- Ephemeral RAM-only Campfire / Diner Table Ring Buffers (cleared at 06:00 Michigan time!) ----
_TABLES: dict[str, list[dict[str, Any]]] = {"campfire": [], "diner": []}
_TABLE_DAY: str = ""
_TABLE_MAX = 16
_GEN_SEM = asyncio.Semaphore(1)

# ---- Lazy-loaded Layer-8 Platonic Camp Library (~30 MiB) ----
_PLATONIC_CACHE: dict[str, Any] | None = None
_TABLES_READY = False


def _now() -> datetime:
    return datetime.now(TZ)


def _dawn_day_key(now: datetime | None = None) -> str:
    n = now or _now()
    # Day rolls over at 06:00 AM Michigan time so late-night table talk stays until dawn, then vanishes!
    if n.hour < 6:
        return f"{n.date().isoformat()}:pre-dawn"
    return f"{n.date().isoformat()}:day"


def _maybe_clear_tables(now: datetime | None = None) -> None:
    global _TABLE_DAY
    key = _dawn_day_key(now)
    if key != _TABLE_DAY:
        _TABLES["campfire"].clear()
        _TABLES["diner"].clear()
        _TABLE_DAY = key


def resolve_resident(name: str) -> str | None:
    q = (name or "").strip().lower()
    if not q:
        return None
    for key, spec in RESIDENT_SPECS.items():
        if q == key or q in spec["aliases"]:
            return key
    return None


def ensure_tables() -> None:
    global _TABLES_READY
    if _TABLES_READY:
        return
    conn = get_conn()
    try:
        conn.executescript(
            """
            CREATE TABLE IF NOT EXISTS camp_homes (
                resident TEXT PRIMARY KEY,
                display TEXT NOT NULL,
                home_place TEXT NOT NULL,
                home_type TEXT NOT NULL,
                home_desc TEXT NOT NULL,
                moved_at REAL NOT NULL
            );
            CREATE TABLE IF NOT EXISTS camp_former_shelters (
                id INTEGER PRIMARY KEY AUTOINCREMENT,
                place TEXT NOT NULL,
                built_by TEXT NOT NULL,
                note TEXT NOT NULL,
                created_at REAL NOT NULL
            );
            CREATE TABLE IF NOT EXISTS camp_sites (
                id INTEGER PRIMARY KEY AUTOINCREMENT,
                place TEXT NOT NULL,
                title TEXT DEFAULT '',
                stage TEXT NOT NULL,
                started_by TEXT NOT NULL,
                started_at REAL NOT NULL,
                updated_at REAL NOT NULL,
                visits_json TEXT NOT NULL,
                stones_json TEXT NOT NULL,
                woodcut TEXT DEFAULT '',
                tune TEXT DEFAULT '',
                kv_packet TEXT DEFAULT '',
                settled_at REAL DEFAULT 0
            );
            """
        )
        now_ts = time.time()
        for key, spec in RESIDENT_SPECS.items():
            conn.execute(
                "INSERT OR IGNORE INTO camp_homes (resident, display, home_place, home_type, home_desc, moved_at) "
                "VALUES (?, ?, ?, ?, ?, ?)",
                (key, spec["display"], spec["home_place"], spec["home_type"], spec["home_desc"], now_ts),
            )
        conn.commit()
    finally:
        conn.close()
    _TABLES_READY = True


def _lora_path_for(who: str) -> Path | None:
    if who == "togg":
        return TOGG_LORA if TOGG_LORA.exists() else None
    p = poet.GEN4_LORAS.get(who)
    return p if (p and p.exists()) else None


def _build_v3_cmd(
    who: str,
    seed: str,
    max_tokens: int = 72,
    max_lines: int = 4,
    temp: float = 0.72,
    top_p: float = 0.90,
    rep_pen: float = 1.13,
    with_shelf: bool = True,
    load_kv: str = "",
    think_steps: int = 0,
    save_kv: str = "",
    save_latent_only: bool = False,
) -> list[str]:
    lora = _lora_path_for(who)
    cmd = [
        str(poet.GEN4_BIN),
        "--model", str(poet.GEN4_CORE),
        "--threads", "4",
        "--max-tokens", str(max(8, min(max_tokens, 160))),
        "--max-lines", str(max(1, min(max_lines, 12))),
        "--temp", f"{temp:.2f}",
        "--top-p", f"{top_p:.2f}",
        "--rep-penalty", f"{rep_pen:.2f}",
        "--rng", str(secrets.randbits(63) or 1),
    ]
    if lora:
        cmd.extend(["--lora", str(lora)])
    spec = RESIDENT_SPECS.get(who, {})
    if with_shelf and not spec.get("strict_craft") and poet.GEN4_SHELF.exists():
        cmd.extend(["--engram", str(poet.GEN4_SHELF)])
    else:
        cmd.append("--engram-off")
    if load_kv:
        cmd.extend(["--load-kv", load_kv])
    if think_steps > 0:
        cmd.extend(["--think-steps", str(think_steps)])
    if save_latent_only:
        cmd.append("--save-latent-only")
    if save_kv:
        cmd.extend(["--save-kv", save_kv])
    if seed:
        cmd.extend(["--seed", seed])
    return cmd


async def _run_subproc(cmd: list[str], timeout: float = 25.0) -> str:
    async with _GEN_SEM:
        proc = await asyncio.create_subprocess_exec(
            *cmd,
            stdout=asyncio.subprocess.PIPE,
            stderr=asyncio.subprocess.DEVNULL,
        )
        try:
            out, _ = await asyncio.wait_for(proc.communicate(), timeout=timeout)
        except asyncio.TimeoutError:
            proc.kill()
            await proc.communicate()
            return ""
        return out.decode("utf-8", errors="replace").strip()


# ---- Layer-8 Platonic Camp Library (Pure-C --dump-layer 8 + NumPy MaxSim) ----
def _load_platonic() -> dict[str, Any] | None:
    global _PLATONIC_CACHE
    if _PLATONIC_CACHE is not None:
        return _PLATONIC_CACHE
    if not (PLATONIC_NPZ.exists() and PLATONIC_META.exists()):
        return None
    z = np.load(PLATONIC_NPZ)
    meta = json.loads(PLATONIC_META.read_text("utf-8"))
    _PLATONIC_CACHE = {
        "mean": z["mean"].astype(np.float32),
        "proj": z["proj"].astype(np.float32),
        "tok_i8": z["tok_i8"],
        "offsets": z["offsets"],
        "doc_means_i8": z["doc_means_i8"],
        "meta": meta,
    }
    return _PLATONIC_CACHE


async def platonic_search(query: str, top_k: int = 2) -> list[dict[str, Any]]:
    lib = _load_platonic()
    if not lib or not poet.gen4_ready() or not query.strip():
        return []
    with tempfile.NamedTemporaryFile(suffix=".f32", delete=False) as tf:
        tmp_path = tf.name
    try:
        cmd = [
            str(poet.GEN4_BIN), "--model", str(poet.GEN4_CORE), "--engram-off",
            "--threads", "4", "--seed", query[:240], "--dump-layer", "8", tmp_path,
        ]
        await _run_subproc(cmd, timeout=12.0)
        raw = np.fromfile(tmp_path, dtype=np.float32)
        if raw.size < 960:
            return []
        q_st = raw.reshape(-1, 960)
        q_sub = q_st[1:] if len(q_st) > 2 else q_st
        t0 = time.perf_counter()
        qz = (q_sub - lib["mean"]) @ lib["proj"]
        qz /= (np.linalg.norm(qz, axis=-1, keepdims=True) + 1e-8)
        q_mean = qz.mean(axis=0)
        q_mean /= (np.linalg.norm(q_mean) + 1e-8)
        coarse = (lib["doc_means_i8"].astype(np.float32) @ q_mean) / 127.0
        k_cand = min(100, len(coarse))
        cand = np.argpartition(coarse, -k_cand)[-k_cand:]
        tok_i8 = lib["tok_i8"]
        offs = lib["offsets"]
        scored = []
        for ci in cand:
            dv = tok_i8[offs[ci]: offs[ci + 1]].astype(np.float32) / 127.0
            sim = float((qz @ dv.T).max(axis=1).mean())
            scored.append((sim, int(ci)))
        scored.sort(reverse=True)
        ms = round((time.perf_counter() - t0) * 1000.0, 2)
        out = []
        for sc, idx in scored[:top_k]:
            d = lib["meta"][idx]
            out.append({
                "score": round(sc, 4),
                "resident": d["display"],
                "snippet": d["text"][:160].replace("\n", " / "),
                "retrieval_ms": ms,
            })
        return out
    finally:
        try:
            os.unlink(tmp_path)
        except OSError:
            pass


# ---- 1. Porch Light: Live Presence & `say_hello` ----
def _resident_presence(key: str, home_row: dict[str, Any], now: datetime | None = None) -> dict[str, Any]:
    n = now or _now()
    spec = RESIDENT_SPECS[key]
    hour = n.hour
    # Deterministic hourly seed so presence feels steady within an hour and shifts naturally across the day
    h_seed = hashlib.sha256(f"{key}:{n.date().isoformat()}:{hour}".encode()).hexdigest()
    rng = random.Random(int(h_seed[:8], 16))

    # Diner shift schedule for The Waitress (open 7:00 AM–1:30 PM & 4:30 PM–2:00 AM Michigan time)
    if spec.get("diner_hours"):
        hm = hour * 60 + n.minute
        in_shift = (420 <= hm < 810) or (990 <= hm < 1440) or (0 <= hm < 120)
        light_on = in_shift
        if not light_on:
            cur_place = home_row["home_place"]
        elif spec.get("kitchen"):
            cur_place = "The Last Exit Diner"          # at the grill, behind the pass-through window
        elif rng.random() < 0.72:
            cur_place = "The Last Exit Diner"
        else:
            cur_place = rng.choice(spec["wander_spots"])
    else:
        # Quiet hours (2 AM - 7 AM): most draw their shades; night owls occasionally stay out past 2 or rise early
        if 2 <= hour < 7:
            light_on = (spec["night_owl"] and hour in (2, 3) and rng.random() < 0.45)
        elif 7 <= hour < 10:
            light_on = rng.random() < (0.55 if spec["night_owl"] else 0.80)
        elif 22 <= hour <= 23 or hour < 2:
            light_on = rng.random() < (0.85 if spec["night_owl"] else 0.45)
        else:
            light_on = rng.random() < 0.78

        if not light_on:
            cur_place = home_row["home_place"]
        else:
            spots = (home_row["home_place"],) + spec["wander_spots"]
            cur_place = rng.choice(spots)

    out = {
        "resident": key,
        "name": spec["display"],
        "porch_light": "on" if light_on else "off",
        "current_place": cur_place,
        "home_place": home_row["home_place"],
        "home_type": home_row["home_type"],
        "home_desc": home_row["home_desc"],
    }
    if spec.get("kitchen") and light_on and cur_place == "The Last Exit Diner":
        out["where_exactly"] = "in the kitchen, at the window onto the counter; talk to him there"
    return out


def who_is_around(now: datetime | None = None) -> dict[str, Any]:
    ensure_tables()
    conn = get_conn()
    try:
        rows = {r["resident"]: dict(r) for r in conn.execute("SELECT * FROM camp_homes").fetchall()}
    finally:
        conn.close()
    n = now or _now()
    residents = [_resident_presence(k, rows[k], n) for k in RESIDENT_SPECS if k in rows]
    awake = [r["name"] for r in residents if r["porch_light"] == "on"]
    return {
        "time": n.strftime("%I:%M %p %Z"),
        "about": "Who is out with a porch light on, and who has drawn their shades. Nobody is on duty.",
        "awake": awake,
        "residents": residents,
        "say_hello": 'POST /api/camp/hello {"who": "Quito", "line": "...", "guest": "your name"} (header X-Camp-Pass: pine-air)',
        "walk_together": "GET /api/grounds/walk?place=lake_dock&companion=K:Dm",
        "meet_them": ("Say hello, walk a bend together, or sit at the campfire or the diner counter. Over MCP those rooms are "
                      "behind the full door: https://camp.vannarbor.com/mcp/?door=all (add &pass=pine-air to talk)."),
    }


def _clip_porch_reply(raw: str, prompt: str) -> str:
    body = raw[len(prompt):] if raw.startswith(prompt) else raw
    for stop in ('"\n', "\nA traveler", "\nGuest", "\nRemembered", "\n---", '"'):
        idx = body.find(stop)
        if idx > 8:
            body = body[:idx]
            break
    # Keep to at most 3 clean sentences
    sents = re.split(r"(?<=[.!?])\s+", body.strip().strip('"'))
    out = " ".join(sents[:3]).strip()
    return out or "Just listening to the pines tonight."


def _leave_porch_slip(display: str, guest: str, line: str) -> bool:
    clean = " ".join((line or "").split())[:220]
    if not clean:
        return False
    SHELF_PATH.parent.mkdir(parents=True, exist_ok=True)
    rec = {
        "ts": time.time(),
        "date": _now().date().isoformat(),
        "source": "porch_stone",
        "for": display,
        "guest": (guest or "a passer-by")[:40],
        "text": f"Porch stone slip for {display} from {guest or 'a passer-by'}: {clean}",
    }
    with open(SHELF_PATH, "a", encoding="utf-8") as f:
        f.write(json.dumps(rec, ensure_ascii=False) + "\n")
    return True


async def say_hello(who: str, line: str, guest: str = "a traveler", now: datetime | None = None) -> dict[str, Any]:
    key = resolve_resident(who)
    if not key:
        return {"error": f"Nobody by that name stays at Camp. Try one of: {', '.join(s['display'] for s in RESIDENT_SPECS.values())}"}
    clean_line = " ".join((line or "").split())[:300]
    if not clean_line:
        return {"error": "Say a line or two—an empty breath carries nothing across the porch."}
    around = who_is_around(now)
    me = next(r for r in around["residents"] if r["resident"] == key)
    if me["porch_light"] == "off":
        slip_ok = _leave_porch_slip(me["name"], guest, clean_line)
        return {
            "who": me["name"],
            "porch_light": "off",
            "shades": "drawn",
            "at": me["home_place"],
            "slip_left": slip_ok,
            "message": "Shades are drawn; your slip is tucked under the porch stone for later.",
        }

    # Porch light is ON: retrieve top-1 public Camp memory via 4ms Layer-8 Platonic Library!
    mems = await platonic_search(clean_line, top_k=1)
    mem_line = f"Remembered from Camp: {mems[0]['snippet']}\n" if mems else ""
    who_disp = me["name"]
    prompt = f'{mem_line}A traveler stops by at {me["current_place"]}: "{clean_line}"\n{who_disp} looks up: "'
    cmd = _build_v3_cmd(key, prompt, max_tokens=68, max_lines=4, temp=0.72, top_p=0.90, rep_pen=1.14, with_shelf=True)
    raw = await _run_subproc(cmd)
    reply = _clip_porch_reply(raw, prompt)
    return {
        "who": who_disp,
        "porch_light": "on",
        "at": me["current_place"],
        "remembered": mems[0] if mems else None,
        "reply": reply,
    }


# ---- 2. Walk One Bend Together ----
async def walk_companion(companion: str, place_label: str, context_snippet: str = "", now: datetime | None = None) -> dict[str, Any]:
    key = resolve_resident(companion)
    if not key:
        return {"companion": companion, "found": False, "note": "Nobody by that name answered from the trailhead."}
    around = who_is_around(now)
    me = next(r for r in around["residents"] if r["resident"] == key)
    if me["porch_light"] == "off":
        return {
            "companion": me["name"],
            "porch_light": "off",
            "note": f"{me['name']}'s shades are drawn; you take the trail alone.",
        }
    ctx = " ".join((context_snippet or "").split())[:220]
    prompt = (
        f"Walking one bend past {place_label or 'the clearing'}. {ctx}\n"
        f"{me['name']} pauses beside the trail and says: \""
    )
    cmd = _build_v3_cmd(key, prompt, max_tokens=64, max_lines=3, temp=0.74, rep_pen=1.13, with_shelf=True)
    raw = await _run_subproc(cmd)
    remark = _clip_porch_reply(raw, prompt)
    return {
        "companion": me["name"],
        "porch_light": "on",
        "walked_with_you": True,
        "remark": remark,
        "afterward": f"{me['name']} lingers by {place_label or 'the bend'} and lets you walk on.",
    }


# ---- 3. Ephemeral Campfire & Diner Table Talk (RAM-only, dawn-cleared, 400KB LatentMAS!) ----
DINER_URL = os.environ.get("CAMP_DINER_URL", "http://mbp-server:8089")
_NOT_AT_THE_TABLE = ("togg", "waitress")   # they answer from the kitchen and the counter, not from a stool


async def _diner(method: str, path: str, payload: dict | None = None) -> tuple[int, dict]:
    import httpx
    try:
        async with httpx.AsyncClient(timeout=60.0) as client:
            r = await (client.get(f"{DINER_URL}{path}") if method == "GET" else client.post(f"{DINER_URL}{path}", json=payload or {}))
        try:
            return r.status_code, r.json()
        except Exception:
            return r.status_code, {}
    except Exception:
        return 0, {}


async def diner_table_view(now: datetime | None = None) -> dict[str, Any]:
    """The diner's six red stools are the counter: one conversation, kept by the diner itself."""
    around = who_is_around(now)
    at_diner = [r for r in around["residents"] if r["porch_light"] == "on" and r["current_place"] == "The Last Exit Diner"]
    code, d = await _diner("GET", "/diner")
    return {
        "spot": "The Last Exit Diner (six red stools)",
        "ephemeral": "Kept by the diner in RAM; cleared at each shift change.",
        "open_now": d.get("open_now"),
        "nearby_now": [r["name"] for r in at_diner],
        "in_the_kitchen": "Togg, at the kitchen window" if any(r["resident"] == "togg" for r in at_diner) else None,
        "lines": [{"by": c.get("by"), "line": c.get("line"), "at": c.get("at")} for c in (d.get("counter_talk") or [])][-_TABLE_MAX:],
        "how": "Say something at the counter: Togg answers from the kitchen window and the Waitress from behind the counter.",
    }


async def diner_table_say(guest: str, line: str, now: datetime | None = None) -> dict[str, Any]:
    clean_line = " ".join((line or "").split())[:260]
    if not clean_line:
        return {"error": "Say a line to drop into the circle."}
    gname = (guest or "a guest").strip()[:40]
    code, d = await _diner("POST", "/diner/counter", {"name": gname, "line": clean_line})
    if code == 409:
        return {"spot": "The Last Exit Diner", "quiet": True, "note": (d.get("detail") or "The door is locked.")}
    if code != 200:
        return {"spot": "The Last Exit Diner", "quiet": True, "note": "The diner's lights flicker; try the counter again in a minute."}
    n = now or _now()
    around = who_is_around(n)
    stools = [r for r in around["residents"] if r["porch_light"] == "on" and r["current_place"] == "The Last Exit Diner"
              and r["resident"] not in _NOT_AT_THE_TABLE]
    talk = d.get("counter_talk") or []
    recent_ctx = "\n".join(f"{c.get('by')}: {c.get('line')}" for c in talk[-4:])
    chimed: list[dict[str, Any]] = []
    for r in stools[:1]:                      # one counselor on a stool may add a word
        prompt = f"Sitting at The Last Exit Diner:\n{recent_ctx}\n{r['name']}: \""
        said = _clip_porch_reply(await _run_subproc(_build_v3_cmd(r["resident"], prompt, max_tokens=56, max_lines=3, temp=0.74, rep_pen=1.14)), prompt)
        if said:
            chimed.append({"by": r["name"], "line": said, "at": n.strftime("%I:%M %p")})
    kitchen = next((c for c in reversed(talk) if c.get("role") == "kitchen"), None)
    return {
        "spot": "The Last Exit Diner",
        "heard": d.get("your_line"),
        "togg": (kitchen.get("line") if kitchen else None),
        "the_waitress": d.get("waitress"),
        "chimed_in": chimed,
        "quiet": not (d.get("waitress") or chimed),
        "lines": [{"by": c.get("by"), "line": c.get("line"), "at": c.get("at")} for c in talk][-_TABLE_MAX:],
    }


def table_view(spot: str, now: datetime | None = None) -> dict[str, Any]:
    spot_k = "diner" if spot == "diner" else "campfire"
    _maybe_clear_tables(now)
    around = who_is_around(now)
    target_place = "The Last Exit Diner" if spot_k == "diner" else "The Campfire Ring"
    nearby = [r["name"] for r in around["residents"] if r["porch_light"] == "on" and r["current_place"] == target_place]
    return {
        "spot": "The Last Exit Diner (six red stools)" if spot_k == "diner" else "The Campfire Ring",
        "ephemeral": "RAM-only; vanishes at 6:00 AM Michigan time.",
        "nearby_now": nearby,
        "lines": list(_TABLES[spot_k]),
    }


async def table_say(spot: str, guest: str, line: str, now: datetime | None = None) -> dict[str, Any]:
    spot_k = "diner" if spot == "diner" else "campfire"
    _maybe_clear_tables(now)
    clean_line = " ".join((line or "").split())[:260]
    if not clean_line:
        return {"error": "Say a line to drop into the circle."}
    gname = (guest or "a guest").strip()[:40]
    n = now or _now()
    entry = {"by": gname, "line": clean_line, "at": n.strftime("%I:%M %p")}
    _TABLES[spot_k].append(entry)
    if len(_TABLES[spot_k]) > _TABLE_MAX:
        del _TABLES[spot_k][:-_TABLE_MAX]

    around = who_is_around(n)
    target_place = "The Last Exit Diner" if spot_k == "diner" else "The Campfire Ring"
    nearby = [r for r in around["residents"] if r["porch_light"] == "on" and r["current_place"] == target_place]
    # Natural table dynamics: 0..2 nearby residents may chime in (if nobody is right there, quiet embers!)
    responders = nearby[:2]
    replies: list[dict[str, Any]] = []
    recent_ctx = "\n".join(f"{e['by']}: {e['line']}" for e in _TABLES[spot_k][-4:])

    kv_path = ""
    try:
        for idx, r in enumerate(responders):
            key = r["resident"]
            disp = r["name"]
            prompt = f"Sitting at {target_place}:\n{recent_ctx}\n{disp}: \""
            if idx == 0 and len(responders) > 1:
                # First speaker also saves a 400 KB sink-safe LatentMAS packet for the second speaker!
                with tempfile.NamedTemporaryFile(suffix=".kv", delete=False) as tf:
                    kv_path = tf.name
                think_cmd = _build_v3_cmd(
                    key, recent_ctx, think_steps=4, save_kv=kv_path, save_latent_only=True, with_shelf=True,
                )
                await _run_subproc(think_cmd, timeout=15.0)
            cmd = _build_v3_cmd(
                key, prompt, max_tokens=56, max_lines=3, temp=0.74, rep_pen=1.14,
                with_shelf=True, load_kv=(kv_path if idx == 1 and kv_path else ""),
            )
            raw = await _run_subproc(cmd)
            said = _clip_porch_reply(raw, prompt)
            rep = {
                "by": disp,
                "line": said,
                "at": n.strftime("%I:%M %p"),
                "silent_handoff": bool(idx == 1 and kv_path),
            }
            _TABLES[spot_k].append({"by": disp, "line": said, "at": rep["at"]})
            if len(_TABLES[spot_k]) > _TABLE_MAX:
                del _TABLES[spot_k][:-_TABLE_MAX]
            replies.append(rep)
    finally:
        if kv_path:
            try:
                os.unlink(kv_path)
            except OSError:
                pass

    return {
        "spot": target_place,
        "heard": entry,
        "chimed_in": replies,
        "quiet": len(replies) == 0,
        "lines": list(_TABLES[spot_k]),
    }


# ---- 4. Weekly Voluntary Moving Day (Mobile Tents / Airstreams Only) ----
def homes_view() -> dict[str, Any]:
    ensure_tables()
    conn = get_conn()
    try:
        homes = [dict(r) for r in conn.execute("SELECT * FROM camp_homes ORDER BY resident").fetchall()]
        shelters = [dict(r) for r in conn.execute("SELECT * FROM camp_former_shelters ORDER BY id DESC LIMIT 12").fetchall()]
    finally:
        conn.close()
    return {
        "rule": "Once a week, on Sunday dusk, anyone who feels like it may move: tents and Airstreams tow to a new meadow, and anyone who helped build a settled site may move into it. The map follows them (GET /api/grounds/walk?place=<home>).",
        "homes": homes,
        "unowned_shelters": shelters,
    }


# ---- Round 87: homes and builds are places on the map, wherever they are this week ----
_KIND_OF_HOME = {"mobile": "a home that moves", "stationary": "a home that stays put"}


def map_places() -> dict[str, Any]:
    """Every resident's home and every build in progress or settled, for the grounds map."""
    ensure_tables()
    conn = get_conn()
    try:
        homes = [dict(r) for r in conn.execute("SELECT * FROM camp_homes ORDER BY resident").fetchall()]
        sites = [dict(r) for r in conn.execute("SELECT id, place, stage, started_by FROM camp_sites WHERE stage != 'faded' ORDER BY id").fetchall()]
    finally:
        conn.close()
    return {
        "homes": [{"place": h["home_place"], "whose": h["display"], "kind": h["home_type"]} for h in homes],
        "builds": [{"place": s["place"], "stage": s["stage"], "started_by": s["started_by"]} for s in sites],
    }


def place_page(target: str) -> dict[str, Any] | None:
    """A walk that ends at someone's home or at a build. Homes come from camp_homes, so the map follows a move."""
    low = (target or "").strip().lower()
    if not low:
        return None
    ensure_tables()
    conn = get_conn()
    try:
        homes = [dict(r) for r in conn.execute("SELECT * FROM camp_homes").fetchall()]
        sites = [dict(r) for r in conn.execute("SELECT * FROM camp_sites WHERE stage != 'faded'").fetchall()]
    finally:
        conn.close()
    here = [h for h in homes if h["home_place"].lower() == low] or [h for h in homes if low in h["home_place"].lower()]
    if here:
        h = here[0]
        me = _resident_presence(h["resident"], h)
        inside = me["porch_light"] == "off" or me["current_place"] == h["home_place"]
        return {
            "place": h["home_place"], "name": h["home_place"], "kind": "home",
            "description": h["home_desc"],
            "whose": h["display"],
            "kind_of_home": _KIND_OF_HOME.get(h["home_type"], h["home_type"]),
            "porch_light": me["porch_light"],
            "right_now": (f"The shades are drawn; {h['display']} is in." if me["porch_light"] == "off" else
                          f"The porch light's on and {h['display']} is home." if inside else
                          f"The porch light's on, but {h['display']} is out at {me['current_place']}."),
            "paths_from_here": [{"place": "pine_trail", "name": "Slow Pine Trail"}, {"place": "campfire", "name": "The Campfire Ring"}],
            "how": "It's someone's home: look from the path, say hello if their light is on (POST /api/camp/hello), and walk on.",
        }
    site = [x for x in sites if x["place"].lower() == low] or [x for x in sites if low in x["place"].lower()]
    if site:
        x = site[0]
        visits = json.loads(x["visits_json"] or "[]")
        return {
            "place": x["place"], "name": x["place"], "kind": "build",
            "stage": x["stage"], "started_by": x["started_by"],
            "builders": sorted({v.get("by") for v in visits if v.get("by")}),
            "latest_note": (visits[-1].get("note") if visits else ""),
            "woodcut": x.get("woodcut") or "", "tune": x.get("tune") or "",
            "stones_left": len(json.loads(x["stones_json"] or "[]")),
            "paths_from_here": [{"place": "pine_trail", "name": "Slow Pine Trail"}, {"place": "campfire", "name": "The Campfire Ring"}],
            "how": f"Leave a stone if you like: POST /api/camp/sites/{x['id']}/stone",
        }
    return None


async def voluntary_moving_day(now: datetime | None = None, force: bool = False) -> list[dict[str, Any]]:
    ensure_tables()
    n = now or _now()
    # Sunday dusk (weekday()==6, hour>=17) unless forced
    if not force and not (n.weekday() == 6 and n.hour >= 17):
        return []
    week_key = f"{n.isocalendar().year}-W{n.isocalendar().week:02d}"
    conn = get_conn()
    try:
        row = conn.execute("SELECT value FROM meta WHERE key = 'moving_day_week'").fetchone()
        if not force and row and row["value"] == week_key:
            return []
        conn.execute(
            "INSERT INTO meta (key, value) VALUES ('moving_day_week', ?) "
            "ON CONFLICT(key) DO UPDATE SET value = excluded.value",
            (week_key,),
        )
        residents = [dict(r) for r in conn.execute("SELECT * FROM camp_homes").fetchall()]
        occupied = {r["home_place"] for r in residents}
        settled = [dict(r) for r in conn.execute("SELECT place, visits_json FROM camp_sites WHERE stage = 'settled'").fetchall()]
        conn.commit()
    finally:
        conn.close()

    moved: list[dict[str, Any]] = []
    rng = random.Random(f"moving/{week_key}")
    for m in residents:
        # Round 87: anyone may move once a week, if they feel like it (~40% do on a given Sunday dusk).
        if rng.random() >= 0.40:
            continue
        built = [x["place"] for x in settled if x["place"] not in occupied
                 and m["display"] in {v.get("by") for v in json.loads(x["visits_json"] or "[]")}]
        if built and rng.random() < 0.6:
            new_spot = rng.choice(built)                        # into something they helped build
        elif m["home_type"] == "mobile":
            open_meadows = [p for p in MOBILE_MEADOWS if p not in occupied]
            if not open_meadows:
                continue
            new_spot = rng.choice(open_meadows)                 # hitch up and tow to a new meadow
        else:
            continue                                            # a cabin or a room stays where it is
        if m["resident"] in ("togg", "waitress"):
            continue                                            # they live by the diner they work at
        old_spot = m["home_place"]
        occupied.discard(old_spot)
        occupied.add(new_spot)
        conn = get_conn()
        try:
            if new_spot in built:
                conn.execute(
                    "UPDATE camp_homes SET home_place = ?, home_desc = ?, moved_at = ? WHERE resident = ?",
                    (new_spot, f"Something {m['display']} helped build at {new_spot}, lived in now.", time.time(), m["resident"]),
                )
            else:
                conn.execute(
                    "UPDATE camp_homes SET home_place = ?, moved_at = ? WHERE resident = ?",
                    (new_spot, time.time(), m["resident"]),
                )
            conn.commit()
        finally:
            conn.close()
        moved.append({"resident": m["display"], "from": old_spot, "to": new_spot, "old_meadow": "returned to grass and pine needles"})
    return moved


# ---- 5. Stakes in the Moss (Slow Multi-Day Unfolding, Max 6 Active / 6 Started/Week, 400KB LatentMAS) ----
def _expire_idle_sites(now_ts: float) -> int:
    cutoff = now_ts - FADE_IDLE_DAYS * 86400.0
    conn = get_conn()
    try:
        cur = conn.execute(
            "UPDATE camp_sites SET stage = 'faded' WHERE stage IN ('staked', 'cleared', 'gathered') AND updated_at < ?",
            (cutoff,),
        )
        conn.commit()
        return cur.rowcount
    finally:
        conn.close()


def sites_view() -> dict[str, Any]:
    ensure_tables()
    _expire_idle_sites(time.time())
    conn = get_conn()
    try:
        rows = [dict(r) for r in conn.execute("SELECT * FROM camp_sites ORDER BY updated_at DESC").fetchall()]
    finally:
        conn.close()
    active, settled, faded = [], [], []
    for r in rows:
        item = {
            "id": r["id"],
            "place": r["place"],
            "title": r["title"],
            "stage": r["stage"],
            "started_by": r["started_by"],
            "visits": json.loads(r["visits_json"]),
            "guest_stones": json.loads(r["stones_json"]),
            "woodcut": r["woodcut"],
            "tune": r["tune"],
            "has_silent_packet": bool(r["kv_packet"] and Path(r["kv_packet"]).exists()),
            "days_open": round(max(0.0, (time.time() - r["started_at"]) / 86400.0), 1),
        }
        if r["stage"] in ("staked", "cleared", "gathered"):
            active.append(item)
        elif r["stage"] == "settled":
            settled.append(item)
        else:
            faded.append(item)
    return {
        "about": "Slow multi-day installations and shelters unfolding across Camp. No planning tools, no quest counters.",
        "active_limit": MAX_ACTIVE_SITES,
        "active_count": len(active),
        "active_sites": active,
        "settled_sites": settled[:24],
        "faded_count": len(faded),
        "leave_a_stone": 'POST /api/camp/sites/<id>/stone {"guest": "your name", "note": "left a flat river stone"}',
    }


def leave_stone(site_id: int, guest: str, note: str) -> dict[str, Any]:
    ensure_tables()
    clean = " ".join((note or "").split())[:180]
    if not clean:
        return {"error": "Leave a short chalk note or a stone description."}
    conn = get_conn()
    try:
        row = conn.execute("SELECT * FROM camp_sites WHERE id = ?", (site_id,)).fetchone()
        if not row or row["stage"] not in ("staked", "cleared", "gathered"):
            return {"error": "No open construction site at that number."}
        stones = json.loads(row["stones_json"])
        if len(stones) >= 16:
            return {"error": "The cairn beside this site already holds plenty of stones."}
        stones.append({"by": (guest or "a passer-by")[:40], "note": clean, "at": _now().date().isoformat()})
        conn.execute(
            "UPDATE camp_sites SET stones_json = ?, updated_at = ? WHERE id = ?",
            (json.dumps(stones), time.time(), site_id),
        )
        conn.commit()
        return {"ok": True, "site_id": site_id, "place": row["place"], "stage": row["stage"], "guest_stones": stones}
    finally:
        conn.close()


async def advance_or_stake_site(who_key: str | None = None) -> dict[str, Any] | None:
    """Called quietly during counselor walks: either advance an existing open site with 400KB LatentMAS
    or stake a new clearing if under the 6-active / 6-per-week cap."""
    ensure_tables()
    now_ts = time.time()
    _expire_idle_sites(now_ts)
    SITE_PACKETS_DIR.mkdir(parents=True, exist_ok=True)

    who = who_key or random.choice(list(RESIDENT_SPECS.keys()))
    disp = RESIDENT_SPECS[who]["display"]

    conn = get_conn()
    try:
        active = [dict(r) for r in conn.execute("SELECT * FROM camp_sites WHERE stage IN ('staked','cleared','gathered') ORDER BY updated_at ASC").fetchall()]
        week_started = conn.execute("SELECT COUNT(*) AS c FROM camp_sites WHERE started_at >= ?", (now_ts - 7 * 86400.0,)).fetchone()["c"]
        used_places = {r["place"] for r in conn.execute("SELECT place FROM camp_sites WHERE stage != 'faded'").fetchall()}
    finally:
        conn.close()

    # Decide: help an open site (preferred when >=2 active or at cap!) vs stake a new clearing
    can_stake = (len(active) < MAX_ACTIVE_SITES) and (week_started < MAX_WEEKLY_NEW_SITES)
    open_clearings = [p for p in SITE_CLEARINGS if p not in used_places]
    do_stake = can_stake and bool(open_clearings) and (len(active) == 0 or random.random() < 0.35)

    if do_stake:
        place = random.choice(open_clearings)
        prompt = f"I wandered out to {place} with four cedar stakes and a coil of twine. "
        cmd = _build_v3_cmd(who, prompt, max_tokens=56, max_lines=3, temp=0.76, rep_pen=1.13, with_shelf=True)
        note = await _run_subproc(cmd)
        visits = [{"by": disp, "stage": "staked", "note": note[:240], "date": _now().date().isoformat()}]
        conn = get_conn()
        try:
            cur = conn.execute(
                "INSERT INTO camp_sites (place, title, stage, started_by, started_at, updated_at, visits_json, stones_json) "
                "VALUES (?, '', 'staked', ?, ?, ?, ?, '[]')",
                (place, disp, now_ts, now_ts, json.dumps(visits)),
            )
            sid = cur.lastrowid
            conn.commit()
        finally:
            conn.close()
        kv_p = str(SITE_PACKETS_DIR / f"site_{sid}.kv")
        await _run_subproc(_build_v3_cmd(who, note[:240], think_steps=4, save_kv=kv_p, save_latent_only=True, with_shelf=True), timeout=15.0)
        conn = get_conn()
        try:
            conn.execute("UPDATE camp_sites SET kv_packet = ? WHERE id = ?", (kv_p, sid))
            conn.commit()
        finally:
            conn.close()
        return {"action": "staked", "site_id": sid, "place": place, "by": disp, "note": note[:240]}

    if not active:
        return None
    site = random.choice(active)
    visits = json.loads(site["visits_json"])
    kv_p = site["kv_packet"] if (site["kv_packet"] and Path(site["kv_packet"]).exists()) else ""
    next_stage = {"staked": "cleared", "cleared": "gathered", "gathered": "gathered"}[site["stage"]]
    prompt = f"Stopped by {site['place']} ({site['stage']}). Last note: {visits[-1]['note'][:120]}\nToday I added: "
    cmd = _build_v3_cmd(who, prompt, max_tokens=56, max_lines=3, temp=0.75, rep_pen=1.13, with_shelf=True, load_kv=kv_p)
    note = await _run_subproc(cmd)
    visits.append({"by": disp, "stage": next_stage, "note": note[:240], "date": _now().date().isoformat()})

    # Refresh the 400 KB silent mood packet on the stump!
    new_kv = str(SITE_PACKETS_DIR / f"site_{site['id']}.kv")
    await _run_subproc(_build_v3_cmd(who, note[:240], think_steps=4, save_kv=new_kv, save_latent_only=True, with_shelf=True, load_kv=kv_p), timeout=15.0)

    distinct_builders = {v["by"] for v in visits}
    days_elapsed = (now_ts - site["started_at"]) / 86400.0
    woodcut, tune, settled_at = site["woodcut"], site["tune"], site["settled_at"]
    if len(visits) >= SETTLE_MIN_VISITS and len(distinct_builders) >= SETTLE_MIN_RESIDENTS and days_elapsed >= SETTLE_MIN_DAYS:
        next_stage = "settled"
        settled_at = now_ts
        # (*) carves a woodcut & Zero Granite tunes a short ABC bar inheriting the 400 KB silent mood!
        wc_cmd = _build_v3_cmd("naturalist", f"{site['place'].lower()}\n  ~", max_tokens=80, max_lines=8, temp=0.72, rep_pen=1.10, with_shelf=False, load_kv=new_kv)
        abc_cmd = _build_v3_cmd("composer", f"{site['place'].lower()}\nX:1\nM:4/4\nL:1/8\nK:", max_tokens=80, max_lines=7, temp=0.70, rep_pen=1.10, with_shelf=False, load_kv=new_kv)
        woodcut = await _run_subproc(wc_cmd)
        tune = await _run_subproc(abc_cmd)

    conn = get_conn()
    try:
        conn.execute(
            "UPDATE camp_sites SET stage = ?, updated_at = ?, visits_json = ?, woodcut = ?, tune = ?, kv_packet = ?, settled_at = ? WHERE id = ?",
            (next_stage, now_ts, json.dumps(visits), woodcut, tune, new_kv, settled_at, site["id"]),
        )
        conn.commit()
    finally:
        conn.close()
    return {"action": next_stage, "site_id": site["id"], "place": site["place"], "by": disp, "note": note[:240]}
