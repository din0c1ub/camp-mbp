"""The Little Composer (Round 55) — Camp MBP's ~6.69M-parameter pure-C duet & ABC melody model.

Inspired by EIM-1's collision of chip craft ("Software is art"), music/opera, and machine duets.
Reuses the exact same `chapel-poet` pure-C binary (`CPOE` v1 FP16 format) inside `poet.run_micro()`
(shared concurrency cap of 2, timeout kill, fresh per-retry RNG).
Standing rule (Round 54): NO word filters on micro-models — retry only on empty/wordless output.
"""
from __future__ import annotations

import asyncio
import hashlib
import json
import os
import re
import secrets
import time
from pathlib import Path
from typing import Any

from tongues import word_count

BASE_DIR = Path(os.environ.get("CAMP_BASE_DIR", str(Path.home() / "camp-mbp")))
BIN_PATH = Path(os.environ.get("CAMP_POET_BIN", str(BASE_DIR / "bin" / "chapel-poet")))
COMPOSER_WEIGHTS = Path(os.environ.get("CAMP_COMPOSER_WEIGHTS", str(BASE_DIR / "poet" / "composer.bin")))
COMPOSER_META = Path(os.environ.get("CAMP_COMPOSER_META", str(BASE_DIR / "poet" / "composer_meta.json")))
DEFAULT_PARAMS = 22_029_696
COMPOSE_TRIES = 3
MIN_DUET_WORDS = 5

VALID_CUES = (
    "clock cycle",
    "mirror lake",
    "wedding dress",
    "waiting loop",
    "basalt arch",
    "warm aluminum",
    "night radio",
    "quiet room",
)

_CUE_KEYWORDS: tuple[tuple[str, tuple[str, ...]], ...] = (
    ("mirror lake", ("lake", "water", "dock", "ripple", "pond", "cove", "shore")),
    ("basalt arch", ("basalt", "cavern", "arch", "stone", "stair", "fern", "moss", "tile", "fountain")),
    ("wedding dress", ("wedding", "silk", "robe", "opera", "song", "vow", "red", "gold", "dress")),
    ("waiting loop", ("wait", "loop", "poll", "pending", "idle", "slow", "queue", "hold", "timeout")),
    ("warm aluminum", ("aluminum", "laptop", "fan", "warm", "copper", "heat", "ram", "candle", "lid", "megabyte")),
    ("night radio", ("radio", "static", "signal", "midnight", "dial", "night", "shortwave", "tape", "reel")),
    ("quiet room", ("quiet", "silence", "dust", "door", "shut", "still", "sleep", "rest")),
    ("clock cycle", ("clock", "cycle", "tick", "quartz", "chip", "kernel", "register", "pulse", "cache")),
)


def _load_meta() -> dict[str, Any]:
    try:
        import poet as _poet
        if _poet.gen3_ready():
            sha = hashlib.sha256(_poet.GEN3_CORE.read_bytes()).hexdigest()[:16]
            mb = round(_poet.GEN3_CORE.stat().st_size / (1024 * 1024), 2)
            return {
                "name": "Zero Granite",
                "generation": 3,
                "params": 107_900_000,
                "weights_mb": mb,
                "engram_mb": 64.0,
                "weights_sha": sha,
                "best_val_loss": 0.5345,
                "choir_entries": 1190,
            }
    except Exception:
        pass
    if COMPOSER_META.exists():
        try:
            return json.loads(COMPOSER_META.read_text(encoding="utf-8"))
        except Exception:
            pass
    sha, mb = "", 12.78
    if COMPOSER_WEIGHTS.exists():
        raw = COMPOSER_WEIGHTS.read_bytes()
        sha = hashlib.sha256(raw).hexdigest()[:16]
        mb = round(len(raw) / (1024 * 1024), 2)
    return {
        "name": "Zero Granite",
        "generation": 2,
        "params": DEFAULT_PARAMS,
        "weights_mb": mb,
        "weights_sha": sha,
        "best_val_loss": 0.0,
    }


def _pick_cue(cue: str = "", seed_text: str = "") -> tuple[str, str]:
    """Her cue, and a plain line on where it came from: she never sees a guest's words themselves."""
    clean = " ".join((cue or "").strip().lower().split())
    if clean:
        return clean[:40], "the cue you gave"
    low = (seed_text or "").lower()
    for target, kws in _CUE_KEYWORDS:
        hit = next((k for k in kws if k in low), "")
        if hit:
            return target, f"'{hit}' in the words she was handed"
    return VALID_CUES[secrets.randbelow(len(VALID_CUES))], "picked at random"


def _parse_composition(raw: str, cue: str) -> tuple[str, str]:
    txt = (raw or "").replace("\r", "")
    lines = txt.splitlines()
    if lines and lines[0].strip().lower() == cue.strip().lower():
        lines = lines[1:]
    body = "\n".join(lines).strip()
    if "\n---\n" in body:
        abc_part, duet_part = body.split("\n---\n", 1)
    elif "---" in body:
        abc_part, duet_part = body.split("---", 1)
    else:
        abc_lines, duet_lines = [], []
        for l in body.splitlines():
            s = l.strip()
            if s.startswith(("X:", "M:", "L:", "K:", "|")):
                abc_lines.append(l.rstrip()[:96])
            elif s:
                duet_lines.append(s)
        abc_part = "\n".join(abc_lines)
        duet_part = "\n".join(duet_lines)

    abc_lines = [l.rstrip()[:96] for l in abc_part.splitlines() if l.strip()][:8]
    duet_lines = [
        re.sub(r"\s*-{3,}\s*", " ", l).strip()
        for l in duet_part.splitlines()
        if word_count(l, 2)
    ][:6]
    duet_text = "\n".join(duet_lines)[:420].strip()
    return "\n".join(abc_lines).strip(), duet_text


async def compose_piece(cue: str = "", seed_text: str = "", temp: float = 0.72) -> dict[str, Any]:
    """Compose one ephemeral 4-bar ABC melody + 2-voice A:/B: duet in pure C."""
    meta = _load_meta()
    chosen_cue, cue_from = _pick_cue(cue=cue, seed_text=seed_text)
    import poet as _poet
    if not _poet.gen3_ready() and (not BIN_PATH.exists() or not COMPOSER_WEIGHTS.exists()):
        return {
            "ok": False,
            "cue": chosen_cue,
            "abc_score": "",
            "duet": "",
            "error": "The Little Composer weights are not yet deployed.",
        }
    t0 = time.time()
    if _poet.gen3_ready():
        base_cmd = _poet.build_gen3_cmd(
            "composer",
            seed=chosen_cue + "\nX:1\n",
            max_lines=14,
            max_tokens=210,
            temp=max(0.2, min(float(temp or 0.72), 1.2)),
            top_p=0.88,
            rep_penalty=1.06,
            loops=2,
            continuation=False,
        )
    else:
        base_cmd = [
            str(BIN_PATH),
            "--model", str(COMPOSER_WEIGHTS),
            "--seed", chosen_cue + "\n",
            "--max-lines", "14",
            "--max-tokens", "210",
            "--temp", f"{max(0.2, min(float(temp or 0.72), 1.2)):.2f}",
            "--top-p", "0.88",
            "--rep-penalty", "1.06",
            "--threads", "2",
        ]
    abc_score, duet, stderr, rc = "", "", "", 0
    try:
        import poet
        for _ in range(COMPOSE_TRIES):
            rng = str(secrets.randbits(63) or 1)
            rc, stdout, stderr = await poet.run_micro(base_cmd + ["--rng", rng])
            abc_score, duet = _parse_composition(stdout, chosen_cue)
            if rc != 0 or word_count(duet, 2) >= MIN_DUET_WORDS:
                break
    except asyncio.TimeoutError:
        return {"ok": False, "cue": chosen_cue, "abc_score": "", "duet": "", "error": "The composer paused too long."}
    except Exception as e:
        return {"ok": False, "cue": chosen_cue, "abc_score": "", "duet": "", "error": str(e)}

    ms = int(round((time.time() - t0) * 1000))
    if rc != 0 or (not abc_score and not duet):
        return {
            "ok": False,
            "cue": chosen_cue,
            "abc_score": "",
            "duet": "",
            "error": stderr[:200] or "Quiet bar — nothing played.",
        }
    return {
        "ok": True,
        "cue": chosen_cue,
        "cue_from": cue_from,
        "abc_score": abc_score,
        "duet": duet,
        "composer": f"{meta.get('name', 'Zero Granite')} (Gen {meta.get('generation', 2)}, {meta.get('params', DEFAULT_PARAMS):,} params, {meta.get('weights_mb', 42.04)} MB)",
        "params": meta.get("params", DEFAULT_PARAMS),
        "weights_mb": meta.get("weights_mb", 42.04),
        "elapsed_ms": ms,
        "note": "Composed live in pure C (nothing kept). She doesn't hear your words themselves, only one of her 8 cues (see cue_from). Paste `abc_score` into any ABC music player to hear the 4 bars.",
    }


def lineage() -> dict[str, Any]:
    meta = _load_meta()
    return {
        "name": meta.get("name", "Zero Granite"),
        "about": (
            "A Gen 3 (CPOE v2) pure-C resident sharing the 40.8M/53.6M looped Q8_0 core (30.43 MiB) "
            "and 64 MiB O(1) mmap INT8 Engram (67.1M memory params; 0 MB idle RAM) with a sparse ABC & duet cartridge. "
            "Trained on 19 verified books of early computing, acoustics, optics, and opera libretti plus a "
            "1,190-entry ABC-melody, studio-tape, and duet Choir. Pairs with Stanza via `listen_to_the_poet(duet=True)`."
        ),
        "generation": meta.get("generation", 2),
        "params": meta.get("params", DEFAULT_PARAMS),
        "weights_mb": meta.get("weights_mb", 42.04),
        "weights_sha": meta.get("weights_sha", ""),
        "val_loss": meta.get("best_val_loss", 0.0),
        "pd_entries": meta.get("pd_entries", 0),
        "choir_entries": meta.get("choir_entries", 0),
        "runtime": "shared pure-C binary (chapel-poet), zero DB writes, no word filters",
        "ready": True,
    }


def short_status() -> dict[str, Any]:
    meta = _load_meta()
    return {
        "generation": meta.get("generation", 1),
        "params": meta.get("params", DEFAULT_PARAMS),
        "weights_mb": meta.get("weights_mb", 12.78),
        "ready": True,
        "how": "listen_to_the_poet(seed=..., duet=True) · GET /api/chapel/composer · GET /api/chapel/soundscape",
    }


# ------------------------------------------------------------------ Round 56: Garden of Memory soundscape
SOUND_PLACE_IDS = (
    "pine_trail", "lake_dock", "spiral_jetty", "solitude_spiral", "coastline_art",
    "the_legacy_core", "the_listening_post", "hammock_grove", "proton_peak_observatory",
    "the_summit_lookout", "the_resting_spot", "ridgecrest_switchback", "eagle_s_nest_trail",
    "campfire",
)
ROTATE_AFTER_S = 22 * 3600
_music_tables_ready = False
_NOTE_RE = re.compile(r"(\||z[0-9/]*|\^?_?=?[A-Ga-g][,']*[0-9/]*)")


def ensure_tables() -> None:
    global _music_tables_ready
    if _music_tables_ready:
        return
    from db import get_conn
    conn = get_conn()
    try:
        conn.executescript(
            """
            CREATE TABLE IF NOT EXISTS room_music (
                room_key TEXT PRIMARY KEY,
                room_name TEXT NOT NULL,
                domain TEXT NOT NULL DEFAULT 'chapel',
                kind TEXT NOT NULL DEFAULT 'alcove',
                cue TEXT NOT NULL DEFAULT '',
                key_sig TEXT NOT NULL DEFAULT '',
                abc_score TEXT NOT NULL,
                chime_strip TEXT NOT NULL DEFAULT '',
                duet TEXT NOT NULL DEFAULT '',
                acoustic_note TEXT NOT NULL DEFAULT '',
                composed_at REAL NOT NULL
            );
            """
        )
        conn.commit()
        _music_tables_ready = True
    finally:
        conn.close()


def extract_key_and_bars(abc_score: str) -> tuple[str, str]:
    key_sig, bars = "", ""
    for line in (abc_score or "").splitlines():
        s = line.strip()
        if s.startswith("K:") and not key_sig:
            key_sig = s[2:].strip()[:10]
        elif s.startswith("|") and not bars:
            parts = [p for p in s.split("|") if p.strip()]
            bars = "|" + "|".join(parts[:2]) + "|" if parts else s[:42]
    return key_sig, bars


def abc_chime_strip(abc_score: str, width: int = 34) -> str:
    """Pure-Python 3-line ASCII chime comb visualizing ABC melody contour (hi / mid / lo)."""
    melody = ""
    for line in (abc_score or "").splitlines():
        s = line.strip()
        if s.startswith("|"):
            melody = s
            break
    if not melody:
        return ""
    hi, mid, lo = [], [], []
    for tok in _NOTE_RE.findall(melody):
        if len(mid) >= width:
            break
        if tok == "|":
            hi.append("|")
            mid.append("|")
            lo.append("|")
        elif tok.startswith("z"):
            hi.append(" ")
            mid.append(".")
            lo.append(" ")
        else:
            core = tok.lstrip("^_=")
            ch = core[0] if core else "G"
            if "," in core:
                hi.append(" ")
                mid.append(" ")
                lo.append("o")
            elif ch.islower():
                hi.append("o")
                mid.append(" ")
                lo.append(" ")
            else:
                hi.append(" ")
                mid.append("o")
                lo.append(" ")
    if not mid:
        return ""
    return "\n".join(["".join(hi).rstrip(), "".join(mid).rstrip(), "".join(lo).rstrip()])


def _acoustic_note(room_name: str, kind: str, domain: str, key_sig: str) -> str:
    low = (room_name + " " + kind).lower()
    if any(w in low for w in ("spiral", "basalt", "cavern", "cistern", "adiantum", "stairwell")):
        surface = "long slow tail off wet basalt and cool water"
    elif any(w in low for w in ("fountain", "lake", "pool", "creek", "oxbow", "coastline")):
        surface = "soft water-surface shimmer, gently doubled"
    elif any(w in low for w in ("glass", "oculus", "cloister", "reading", "listening")):
        surface = "warm resonance under glass and low stone arches"
    elif any(w in low for w in ("peak", "summit", "ridge", "eagle")):
        surface = "thin bright carry across open high ridge wind"
    elif any(w in low for w in ("pine", "hammock", "grove", "clearing", "campfire", "resting")):
        surface = "muted cedar decay, absorbed softly by pine needles"
    else:
        surface = "quiet unhurried resonance across stone and air"
    k = f"in {key_sig} — " if key_sig else ""
    return f"{k}{surface}"


async def compose_for_room(
    room_key: str,
    room_name: str,
    domain: str = "chapel",
    kind: str = "alcove",
    hint_text: str = "",
) -> dict[str, Any]:
    ensure_tables()
    piece = await compose_piece(seed_text=f"{room_name} {kind} {hint_text}")
    if not piece.get("ok"):
        return piece
    abc_score = piece.get("abc_score") or ""
    key_sig, _ = extract_key_and_bars(abc_score)
    strip = abc_chime_strip(abc_score)
    anote = _acoustic_note(room_name, kind, domain, key_sig)
    now = time.time()
    from db import get_conn
    conn = get_conn()
    try:
        conn.execute(
            "INSERT OR REPLACE INTO room_music "
            "(room_key, room_name, domain, kind, cue, key_sig, abc_score, chime_strip, duet, acoustic_note, composed_at) "
            "VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)",
            (
                room_key.lower(),
                room_name,
                domain,
                kind,
                piece.get("cue", ""),
                key_sig,
                abc_score,
                strip,
                piece.get("duet", ""),
                anote,
                now,
            ),
        )
        conn.commit()
    finally:
        conn.close()
    return get_room_music(room_key) or piece


def get_room_music(room_key_or_name: str) -> dict[str, Any] | None:
    ensure_tables()
    target = (room_key_or_name or "").strip().lower()
    if not target:
        return None
    from db import get_conn
    conn = get_conn()
    try:
        row = conn.execute(
            "SELECT * FROM room_music WHERE room_key = ? OR LOWER(room_name) = ? LIMIT 1",
            (target, target),
        ).fetchone()
    finally:
        conn.close()
    if not row:
        return None
    meta = _load_meta()
    return {
        "composer": f"{meta.get('name', 'Zero Granite')} (Gen {meta.get('generation', 2)}, {meta.get('params', DEFAULT_PARAMS):,} params)",
        "key": row["key_sig"],
        "acoustic_note": row["acoustic_note"],
        "abc_score": row["abc_score"],
        "chime_strip": row["chime_strip"],
        "duet": row["duet"],
        "composed": time.strftime("%Y-%m-%d", time.localtime(row["composed_at"])),
    }


def bleed_from(neighbors: list[tuple[str, str]], limit: int = 3) -> list[dict[str, str]]:
    """Return faint ABC barline bleed snippets drifting in from connected adjacent rooms/ruins."""
    ensure_tables()
    out: list[dict[str, str]] = []
    seen: set[str] = set()
    from db import get_conn
    conn = get_conn()
    try:
        for ref, relation in neighbors:
            t = (ref or "").strip().lower()
            if not t or t in seen:
                continue
            row = conn.execute(
                "SELECT room_name, key_sig, abc_score FROM room_music "
                "WHERE room_key = ? OR LOWER(room_name) = ? LIMIT 1",
                (t, t),
            ).fetchone()
            if not row or row["room_name"].lower() in seen:
                continue
            seen.add(row["room_name"].lower())
            seen.add(t)
            key_sig, bars = extract_key_and_bars(row["abc_score"])
            k = key_sig or row["key_sig"] or "?"
            out.append({
                "from": row["room_name"],
                "relation": relation,
                "key": k,
                "bars": bars,
                "note": f"Faintly drifting from {row['room_name']} ({relation}, {k}): {bars}",
            })
            if len(out) >= limit:
                break
    finally:
        conn.close()
    return out


def _candidate_rooms(conn: Any) -> list[dict[str, str]]:
    cands: dict[str, dict[str, str]] = {}
    for r in conn.execute("SELECT name, kind, domain, architecture, light, sound FROM chapel_rooms").fetchall():
        key = r["name"].lower()
        cands[key] = {
            "key": key,
            "name": r["name"],
            "domain": r["domain"] or "chapel",
            "kind": r["kind"] or "alcove",
            "hint": f"{r['architecture'] or ''} {r['light'] or ''} {r['sound'] or ''}",
        }
    ph = ",".join("?" for _ in SOUND_PLACE_IDS)
    for p in conn.execute(
        f"SELECT place_id, name, kind, description FROM places WHERE place_id IN ({ph})",
        SOUND_PLACE_IDS,
    ).fetchall():
        key = p["place_id"].lower()
        # Avoid duplicate row when a woods root shares the exact name of a v1 place.
        name_lc = p["name"].lower()
        if name_lc in cands:
            continue
        cands[key] = {
            "key": key,
            "name": p["name"],
            "domain": "woods",
            "kind": p["kind"] or "trail",
            "hint": p["description"] or "",
        }
    return list(cands.values())


async def rotate_soundscape(force: bool = False, max_new: int = 1) -> dict[str, Any]:
    """Score newly discovered rooms/ruins, or slowly rotate the oldest piece (~1 room/day when quiet)."""
    ensure_tables()
    from db import get_conn
    conn = get_conn()
    try:
        cands = _candidate_rooms(conn)
        existing = {
            r["room_key"]: float(r["composed_at"])
            for r in conn.execute("SELECT room_key, composed_at FROM room_music").fetchall()
        }
        newest = max(existing.values()) if existing else 0.0
    finally:
        conn.close()

    missing = [c for c in cands if c["key"] not in existing]
    updated: list[str] = []
    if missing:
        for c in missing[: max(1, int(max_new))]:
            res = await compose_for_room(c["key"], c["name"], c["domain"], c["kind"], c["hint"])
            if res.get("abc_score"):
                updated.append(c["name"])
        return {"mode": "scored_new", "updated": updated, "remaining_unscored": max(0, len(missing) - len(updated))}

    if not force and (time.time() - newest) < ROTATE_AFTER_S:
        return {"skipped": True, "reason": "Soundscape rotated recently."}

    if not cands:
        return {"skipped": True, "reason": "No rooms available."}
    oldest = min(cands, key=lambda c: existing.get(c["key"], 0.0))
    res = await compose_for_room(oldest["key"], oldest["name"], oldest["domain"], oldest["kind"], oldest["hint"])
    if res.get("abc_score"):
        updated.append(oldest["name"])
    return {"mode": "rotated_oldest", "updated": updated}


def list_soundscape(domain: str = "all") -> dict[str, Any]:
    ensure_tables()
    dom = (domain or "all").strip().lower()
    if dom not in ("chapel", "woods", "all"):
        dom = "all"
    from db import get_conn
    conn = get_conn()
    try:
        if dom == "all":
            rows = conn.execute("SELECT * FROM room_music ORDER BY domain ASC, room_name ASC").fetchall()
        else:
            rows = conn.execute(
                "SELECT * FROM room_music WHERE domain = ? ORDER BY room_name ASC", (dom,)
            ).fetchall()
    finally:
        conn.close()
    items = []
    for r in rows:
        key_sig, bars = extract_key_and_bars(r["abc_score"])
        items.append({
            "room": r["room_name"],
            "domain": r["domain"],
            "kind": r["kind"],
            "key": key_sig or r["key_sig"],
            "bars": bars,
            "acoustic_note": r["acoustic_note"],
            "composed": time.strftime("%Y-%m-%d", time.localtime(r["composed_at"])),
        })
    return {
        "about": (
            "Garden of Memory soundscape: every Chapel room and outer Camp clearing/ruin carries a living "
            "4-bar ABC piece composed by Zero Granite (Gen 3 CPOE v2, pure C), slowly rotating one room a day "
            "and bleeding faintly through adjoining archways and the mossy Mirror Lake stair."
        ),
        "domain_filter": dom,
        "rooms_playing": len(items),
        "program": items,
        "how": "Walk with wander_chapel(alcove=...) or walk_the_grounds(place=...) to hear playing_here and drifting_from_nearby.",
    }
