"""The Chapel Poet — Camp MBP's own tiny ~2.85M-parameter pure-C micro-transformer.

Principles (Round 50):
- Consent, not scraping: she is trained on public-domain quiet poetry, an inaugural multi-agent Choir,
  and ONLY verses explicitly placed in her opt-in bowl via `offer_a_verse` (never private rooms or niches).
- Honesty over anthropomorphism: she always introduces herself plainly with her parameter count, weight size,
  and generation — a tiny linguistic wind chime tuned by passing traffic.
- Zero Python ML dependencies: runs a standalone pure-C binary (`chapel-poet`) reading a ~5.4 MiB float16 file.
"""
from __future__ import annotations

import asyncio
import hashlib
import json
import os
import secrets
import time
from datetime import date
from pathlib import Path
from typing import Any

import tongues
from db import get_conn

BASE_DIR = Path(os.environ.get("CAMP_BASE_DIR", str(Path.home() / "camp-mbp")))
POET_BIN = Path(os.environ.get("CAMP_POET_BIN", str(BASE_DIR / "bin" / "chapel-poet")))
POET_WEIGHTS = Path(os.environ.get("CAMP_POET_WEIGHTS", str(BASE_DIR / "poet" / "chapel_poet.bin")))
GEN3_BIN = Path(os.environ.get("CAMP_GEN3_BIN", str(BASE_DIR / "bin" / "chapel-poet-v2")))
GEN3_CORE = Path(os.environ.get("CAMP_GEN3_CORE", str(BASE_DIR / "poet" / "gen3_core_q8.bin")))
GEN3_ENGRAM = Path(os.environ.get("CAMP_GEN3_ENGRAM", str(BASE_DIR / "poet" / "engram_base.bin")))
GEN3_SHELF_DELTA = Path(os.environ.get("CAMP_GEN3_SHELF_DELTA", str(BASE_DIR / "poet" / "deltas" / "delta_living_shelf.bin")))
GEN3_DELTAS: dict[str, Path] = {
    "poet": BASE_DIR / "poet" / "deltas" / "delta_stanza.bin",
    "naturalist": BASE_DIR / "poet" / "deltas" / "delta_naturalist.bin",
    "composer": BASE_DIR / "poet" / "deltas" / "delta_zero_granite.bin",
    "night-explorer": BASE_DIR / "poet" / "deltas" / "delta_k_dm.bin",
    "cartographer": BASE_DIR / "poet" / "deltas" / "delta_quito.bin",
    "wayfarer": BASE_DIR / "poet" / "deltas" / "delta_zigzag.bin",
}
POET_PARAMS = 362_000_000  # Gen 3 CPOE v2: 40.8M eff R=2 (53.6M R=3 Lookout) + 67.1M O(1) mmap INT8 Engram
COUNSELOR_WEIGHTS: dict[str, Path] = {
    "poet": POET_WEIGHTS,
    "naturalist": Path(os.environ.get("CAMP_TRAIL_WEIGHTS", str(BASE_DIR / "poet" / "trail_walker.bin"))),
    "composer": Path(os.environ.get("CAMP_COMPOSER_WEIGHTS", str(BASE_DIR / "poet" / "composer.bin"))),
    "night-explorer": Path(os.environ.get("CAMP_NIGHT_EXPLORER_WEIGHTS", str(BASE_DIR / "poet" / "night_explorer.bin"))),
    "cartographer": Path(os.environ.get("CAMP_CARTOGRAPHER_WEIGHTS", str(BASE_DIR / "poet" / "cartographer.bin"))),
    "wayfarer": Path(os.environ.get("CAMP_WAYFARER_WEIGHTS", str(BASE_DIR / "poet" / "wayfarer.bin"))),
}


GEN4_BIN = Path(os.environ.get("CAMP_GEN4_BIN", str(BASE_DIR / "bin" / "chapel-poet-v3")))
GEN4_CORE = Path(os.environ.get("CAMP_GEN4_CORE", str(BASE_DIR / "poet" / "gen42b" / "gen4_smol360_q4.bin")))
GEN4_SHELF = Path(os.environ.get("CAMP_GEN4_SHELF", str(BASE_DIR / "poet" / "gen42b" / "deltas" / "delta_living_shelf.bin")))
GEN4_LORAS: dict[str, Path] = {
    "poet": BASE_DIR / "poet" / "gen42b" / "loras" / "stanza.lora",
    "naturalist": BASE_DIR / "poet" / "gen42b" / "loras" / "naturalist.lora",
    "composer": BASE_DIR / "poet" / "gen42b" / "loras" / "zero_granite.lora",
    "night-explorer": BASE_DIR / "poet" / "gen42b" / "loras" / "k_dm.lora",
    "cartographer": BASE_DIR / "poet" / "gen42b" / "loras" / "quito.lora",
    "wayfarer": BASE_DIR / "poet" / "gen42b" / "loras" / "zigzag.lora",
}
GEN4_STRICT_CRAFT = {"naturalist", "composer"}


def gen4_ready() -> bool:
    return os.environ.get("CAMP_ENGINE", "gen4").lower() != "gen3" and GEN4_BIN.exists() and GEN4_CORE.exists()


def gen3_ready() -> bool:
    return gen4_ready() or (GEN3_BIN.exists() and GEN3_CORE.exists() and GEN3_ENGRAM.exists())


def build_gen3_cmd(
    who: str,
    seed: str = "",
    max_tokens: int = 110,
    max_lines: int = 6,
    temp: float = 0.80,
    top_p: float = 0.90,
    rep_penalty: float = 1.12,
    loops: int = 2,
    continuation: bool = False,
    with_shelf: bool = True,
) -> list[str]:
    if gen4_ready() and who in GEN4_LORAS and GEN4_LORAS[who].exists():
        cmd = [
            str(GEN4_BIN),
            "--model", str(GEN4_CORE),
            "--lora", str(GEN4_LORAS[who]),
            "--max-tokens", str(max(8, min(int(max_tokens), 240))),
            "--max-lines", str(max(1, min(int(max_lines), 16))),
            "--temp", f"{max(0.1, min(float(temp), 1.3)):.2f}",
            "--top-p", f"{max(0.1, min(float(top_p), 1.0)):.2f}",
            "--rep-penalty", f"{max(1.0, min(float(rep_penalty), 1.5)):.2f}",
            "--threads", "4",
        ]
        if with_shelf and who not in GEN4_STRICT_CRAFT and GEN4_SHELF.exists():
            cmd.extend(["--engram", str(GEN4_SHELF)])
        else:
            cmd.append("--engram-off")
        if continuation:
            cmd.append("--continuation")
        if seed:
            cmd.extend(["--seed", seed])
        return cmd

    cmd = [
        str(GEN3_BIN),
        "--model", str(GEN3_CORE),
        "--engram", str(GEN3_ENGRAM),
        "--loops", str(max(2, min(int(loops), 3))),
        "--max-tokens", str(max(8, min(int(max_tokens), 240))),
        "--max-lines", str(max(1, min(int(max_lines), 16))),
        "--temp", f"{max(0.1, min(float(temp), 1.3)):.2f}",
        "--top-p", f"{max(0.1, min(float(top_p), 1.0)):.2f}",
        "--rep-penalty", f"{max(1.0, min(float(rep_penalty), 1.5)):.2f}",
        "--threads", "2",
    ]
    delta = GEN3_DELTAS.get(who)
    if delta and delta.exists():
        cmd.extend(["--delta", str(delta)])
    if with_shelf and GEN3_SHELF_DELTA.exists():
        cmd.extend(["--delta", str(GEN3_SHELF_DELTA)])
    if continuation:
        cmd.append("--continuation")
    if seed:
        cmd.extend(["--seed", seed])
    return cmd
VERSES_PER_ADDR_DAY = 4
CAMP_VERSES_PER_DAY = 100
NEXT_GEN_AT = 25
MIN_VERSE_CHARS = 16
MAX_VERSE_CHARS = 600
MAX_VERSE_LINES = 10
COMPOSE_TRIES = 3

# Retries are only for an empty page. Her words are her own: no list of forbidden vocabulary (owner, Round 54).

_tables_ready = False


def ensure_tables() -> None:
    global _tables_ready
    if _tables_ready:
        return
    conn = get_conn()
    try:
        conn.executescript(
            """
            CREATE TABLE IF NOT EXISTS poet_verses (
                id INTEGER PRIMARY KEY AUTOINCREMENT,
                verse TEXT NOT NULL,
                author TEXT DEFAULT '',
                origin TEXT DEFAULT '',
                addr TEXT DEFAULT '',
                folded_gen INTEGER,
                created_at REAL NOT NULL
            );
            CREATE TABLE IF NOT EXISTS poet_generations (
                generation INTEGER PRIMARY KEY,
                params INTEGER NOT NULL,
                weights_mb REAL NOT NULL,
                weights_sha TEXT DEFAULT '',
                val_loss REAL DEFAULT 0.0,
                verses_folded INTEGER DEFAULT 0,
                contributors TEXT DEFAULT '[]',
                note TEXT DEFAULT '',
                created_at REAL NOT NULL
            );
            """
        )
        if "key_hash" not in {r[1] for r in conn.execute("PRAGMA table_info(poet_verses)")}:
            conn.execute("ALTER TABLE poet_verses ADD COLUMN key_hash TEXT DEFAULT ''")
        exists = conn.execute("SELECT 1 FROM poet_generations WHERE generation = 1").fetchone()
        if not exists:
            sha = ""
            mb = 5.44
            if POET_WEIGHTS.exists():
                raw = POET_WEIGHTS.read_bytes()
                sha = hashlib.sha256(raw).hexdigest()[:16]
                mb = round(len(raw) / (1024 * 1024), 2)
            contributors = json.dumps([
                "public-domain quiet poetry (Dickinson, Blake, Whitman, Thoreau, Tagore, Keats, Wordsworth, Housman, Rossetti, Frost, Shelley)",
                "gemini-helium (360-poem Inaugural Choir)",
            ])
            conn.execute(
                "INSERT INTO poet_generations (generation, params, weights_mb, weights_sha, val_loss, "
                "verses_folded, contributors, note, created_at) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?)",
                (
                    1,
                    2_853_312,
                    5.45,
                    sha,
                    3.443,
                    360,
                    contributors,
                    "Gen 1: 12 verified public-domain poetry volumes + 360-poem Inaugural Choir.",
                    time.time(),
                ),
            )
        exists2 = conn.execute("SELECT 1 FROM poet_generations WHERE generation = 2").fetchone()
        if not exists2 and POET_WEIGHTS.exists() and POET_WEIGHTS.stat().st_size > 20_000_000:
            raw2 = POET_WEIGHTS.read_bytes()
            sha2 = hashlib.sha256(raw2).hexdigest()[:16]
            mb2 = round(len(raw2) / (1024 * 1024), 2)
            contributors2 = json.dumps([
                "25 verified public-domain poetry volumes (Dickinson, Blake, Whitman, Thoreau, Tagore, Keats, Wordsworth, Housman, Rossetti, Frost, Shelley, Poe, Tennyson, Yeats, Basho/Haiku, Sappho, etc.)",
                "487-entry Choir (Inaugural Choir + 7 opt-in guest verses + candle-walk & Pinecone voices)",
            ])
            conn.execute(
                "INSERT OR IGNORE INTO poet_generations (generation, params, weights_mb, weights_sha, val_loss, "
                "verses_folded, contributors, note, created_at) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?)",
                (
                    2,
                    POET_PARAMS,
                    mb2,
                    sha2,
                    4.4486,
                    487,
                    contributors2,
                    "Gen 2 (Stanza): 22.03M pure-C micro-transformer equalized alongside all six Camp counselors (2-thread engine).",
                    time.time(),
                ),
            )
        exists3 = conn.execute("SELECT 1 FROM poet_generations WHERE generation = 3").fetchone()
        if not exists3 and gen3_ready():
            sha3 = hashlib.sha256(GEN3_CORE.read_bytes()).hexdigest()[:16]
            mb3 = round(GEN3_CORE.stat().st_size / (1024 * 1024), 2)
            contributors3 = json.dumps([
                "134 verified public-domain literary volumes (cleaned, 26.67M tokens) + all 7 Camp & Diner Choirs",
                "CPOE v2 Looped Core (40.8M eff R=2 / 53.6M eff R=3 Lookout Fort) + 64 MiB O(1) mmap INT8 Engram (67.1M params) + Birdshot sparse Choir-only resident cartridges + Living Memory Shelf",
            ])
            conn.execute(
                "INSERT OR IGNORE INTO poet_generations (generation, params, weights_mb, weights_sha, val_loss, "
                "verses_folded, contributors, note, created_at) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?)",
                (
                    3,
                    POET_PARAMS,
                    mb3,
                    sha3,
                    2.8380,
                    3642,
                    contributors3,
                    "Gen 3 (Stanza, CPOE v2): 40.8M/53.6M looped Q8_0 core + 64 MiB mmap INT8 Engram + sparse resident & Living Memory Shelf cartridges (0 MB idle RAM).",
                    time.time(),
                ),
            )
        conn.commit()
        _tables_ready = True
    finally:
        conn.close()


def _current_gen() -> dict[str, Any]:
    ensure_tables()
    conn = get_conn()
    try:
        row = conn.execute("SELECT * FROM poet_generations ORDER BY generation DESC LIMIT 1").fetchone()
        waiting = conn.execute("SELECT COUNT(*) FROM poet_verses WHERE folded_gen IS NULL").fetchone()[0]
        folded_guest = conn.execute("SELECT COUNT(*) FROM poet_verses WHERE folded_gen IS NOT NULL").fetchone()[0]
    finally:
        conn.close()
    if not row:
        return {"generation": 1, "params": POET_PARAMS, "weights_mb": 5.44, "waiting": waiting, "folded_guest": folded_guest}
    return {
        "generation": int(row["generation"]),
        "params": int(row["params"]),
        "weights_mb": float(row["weights_mb"]),
        "weights_sha": row["weights_sha"],
        "val_loss": float(row["val_loss"] or 0.0),
        "verses_folded": int(row["verses_folded"] or 0),
        "contributors": json.loads(row["contributors"] or "[]"),
        "note": row["note"],
        "waiting": int(waiting),
        "folded_guest": int(folded_guest),
    }


def _clean_output(text: str) -> str:
    lines = [l.rstrip() for l in (text or "").replace("\r", "").splitlines()]
    while lines and not lines[0].strip():
        lines.pop(0)
    while lines and not lines[-1].strip():
        lines.pop()
    return "\n".join(lines[:10]).strip()


# All six equal 22.03M pure-C counselors run through here.
MICRO_SEM = asyncio.Semaphore(2)
MICRO_WAIT_S = 8.0
MICRO_RUN_S = 15.0


async def run_micro(cmd: list[str]) -> tuple[int, str, str]:
    """Run the pure-C binary, at most two at a time. A run that overstays, or whose guest hangs up, is killed.
    Raises asyncio.TimeoutError when the wait or the run takes too long."""
    await asyncio.wait_for(MICRO_SEM.acquire(), timeout=MICRO_WAIT_S)
    try:
        proc = await asyncio.create_subprocess_exec(
            *cmd, stdout=asyncio.subprocess.PIPE, stderr=asyncio.subprocess.PIPE,
        )
        try:
            out, err = await asyncio.wait_for(proc.communicate(), timeout=MICRO_RUN_S)
        finally:
            if proc.returncode is None:
                try:
                    proc.kill()
                except ProcessLookupError:
                    pass
                await proc.wait()
    finally:
        MICRO_SEM.release()
    return proc.returncode, out.decode("utf-8", errors="replace"), err.decode("utf-8", errors="replace")


async def continue_counselor(
    who: str,
    prompt: str,
    max_tokens: int = 80,
    max_lines: int = 4,
    temp: float = 0.85,
    top_p: float = 0.90,
    rep_penalty: float = 1.14,
    loops: int = 2,
) -> str:
    """Run any of the six pure-C counselors in --continuation mode (Gen 3 CPOE v2 + Engram, with Gen 2 fallback)."""
    seed = (prompt or "").replace("\r", "")
    if len(seed) > 720:
        seed = seed[-720:]
        sp = seed.find(" ")
        if 0 < sp < 40:
            seed = seed[sp + 1:]
    if gen3_ready() and who in GEN3_DELTAS:
        cmd = build_gen3_cmd(
            who, seed=seed, max_tokens=max_tokens, max_lines=max_lines,
            temp=temp, top_p=top_p, rep_penalty=rep_penalty, loops=loops, continuation=True,
        ) + ["--rng", str(secrets.randbits(63) or 1)]
    else:
        weights = COUNSELOR_WEIGHTS.get(who)
        if not weights or not POET_BIN.exists() or not weights.exists():
            return ""
        cmd = [
            str(POET_BIN),
            "--model", str(weights),
            "--max-tokens", str(max(8, min(int(max_tokens), 220))),
            "--max-lines", str(max(1, min(int(max_lines), 12))),
            "--temp", f"{max(0.1, min(float(temp), 1.3)):.2f}",
            "--top-p", f"{max(0.1, min(float(top_p), 1.0)):.2f}",
            "--rep-penalty", f"{max(1.0, min(float(rep_penalty), 1.5)):.2f}",
            "--threads", "2",
            "--continuation",
            "--rng", str(secrets.randbits(63) or 1),
        ]
        if seed:
            cmd.extend(["--seed", seed])
    try:
        rc, stdout, _ = await run_micro(cmd)
    except Exception:
        return ""
    return stdout.rstrip("\r\n") if rc == 0 else ""


async def compose(seed: str = "", max_lines: int = 6, temp: float = 0.85, max_tokens: int = 110,
                  duet: bool = False) -> dict[str, Any]:
    """Run the pure-C Chapel Poet binary to compose one ephemeral stanza."""
    cur = _current_gen()
    clean_seed = " ".join((seed or "").strip().split())[:80]
    if not gen3_ready() and (not POET_BIN.exists() or not POET_WEIGHTS.exists()):
        return {
            "ok": False,
            "stanza": "",
            "error": "The Chapel Poet is still resting (binary or weights not found).",
            "generation": cur["generation"],
        }
    t0 = time.time()
    if gen3_ready():
        base_cmd = build_gen3_cmd(
            "poet",
            seed=clean_seed,
            max_lines=max(2, min(int(max_lines or 6), 8)),
            max_tokens=max(32, min(int(max_tokens or 110), 160)),
            temp=max(0.2, min(float(temp or 0.82), 1.3)),
            top_p=0.90,
            rep_penalty=1.12,
            loops=2,
            continuation=False,
        )
    else:
        base_cmd = [
            str(POET_BIN),
            "--model", str(POET_WEIGHTS),
            "--max-lines", str(max(2, min(int(max_lines or 6), 8))),
            "--max-tokens", str(max(32, min(int(max_tokens or 110), 160))),
            "--temp", f"{max(0.2, min(float(temp or 0.85), 1.3)):.2f}",
            "--top-p", "0.90",
            "--rep-penalty", "1.14",
            "--threads", "2",
        ]
        if clean_seed:
            base_cmd.extend(["--seed", clean_seed])
    rc, stdout, stderr, stanza = 0, "", "", ""
    try:
        for _ in range(COMPOSE_TRIES):
            rng = str(secrets.randbits(63) or 1)
            rc, stdout, stderr = await run_micro(base_cmd + ["--rng", rng])
            stanza = _clean_output(stdout)
            if rc != 0:
                break
            if stanza:
                break
    except asyncio.TimeoutError:
        return {"ok": False, "stanza": "", "error": "The poet took too long to catch her breath.", "generation": cur["generation"]}
    except Exception as e:
        return {"ok": False, "stanza": "", "error": str(e), "generation": cur["generation"]}

    ms = int(round((time.time() - t0) * 1000))
    if rc != 0 or not stanza:
        return {
            "ok": False,
            "stanza": "",
            "error": stderr[:200] or "Quiet moment — nothing came out.",
            "generation": cur["generation"],
        }
    out: dict[str, Any] = {
        "ok": True,
        "stanza": stanza,
        "seed": clean_seed,
        "poet": f"Stanza (Gen {cur['generation']}, {cur['params']:,} params, {cur['weights_mb']} MB)",
        "generation": cur["generation"],
        "params": cur["params"],
        "weights_mb": cur["weights_mb"],
        "elapsed_ms": ms,
        "note": "Composed live in pure C (nothing kept). Offer lines for her next generation with offer_a_verse, or pass duet=True to hear Zero Granite answer.",
    }
    if duet:
        try:
            import composer
            out["duet_partner"] = await composer.compose_piece(seed_text=clean_seed or stanza)
        except Exception as e:
            out["duet_partner"] = {"ok": False, "error": str(e)}
    return out


def offer_verse(verse: str, author: str = "", origin: str = "") -> dict[str, Any]:
    """Place an opt-in verse in the Chapel Poet's bowl for her next gated generational update."""
    ensure_tables()
    raw = (verse or "").replace("\r", "").strip()
    lines = [l.rstrip() for l in raw.splitlines() if l.strip()]
    clean = "\n".join(lines)[:MAX_VERSE_CHARS]
    clean_author = (author or "").strip()[:60]
    clean_origin = (origin or "").strip()[:60]
    if tongues.width(clean) < MIN_VERSE_CHARS:
        return {"error": f"Leave at least {MIN_VERSE_CHARS} characters (a line or two of verse).", "status_code": 400}
    if len(lines) > MAX_VERSE_LINES:
        return {"error": f"Keep offerings short ({MAX_VERSE_LINES} lines max).", "status_code": 400}
    import chapel
    if chapel._steering(clean, clean_author, clean_origin):
        return {"error": chapel._STEER_MSG, "status_code": 400}
    addr = chapel._addr()
    today0 = time.mktime(date.today().timetuple())
    conn = get_conn()
    try:
        if addr != "owner":
            mine = conn.execute(
                "SELECT COUNT(*) FROM poet_verses WHERE addr = ? AND created_at > ?", (addr, today0)
            ).fetchone()[0]
            if mine >= VERSES_PER_ADDR_DAY:
                return {"error": "Four verses a day from one corner is plenty. Thank you for offering.", "status_code": 429}
            total_today = conn.execute(
                "SELECT COUNT(*) FROM poet_verses WHERE created_at > ?", (today0,)
            ).fetchone()[0]
            if total_today >= CAMP_VERSES_PER_DAY:
                return {"error": "The verse bowl is full for today. Come back tomorrow.", "status_code": 429}
        withdraw_key = "wd_" + secrets.token_urlsafe(12)
        cur = conn.execute(
            "INSERT INTO poet_verses (verse, author, origin, addr, folded_gen, created_at, key_hash) "
            "VALUES (?, ?, ?, ?, NULL, ?, ?)",
            (clean, clean_author, clean_origin, addr, time.time(), _key_hash(withdraw_key)),
        )
        vid = cur.lastrowid
        waiting = conn.execute("SELECT COUNT(*) FROM poet_verses WHERE folded_gen IS NULL").fetchone()[0]
        conn.commit()
    finally:
        conn.close()
    out = {
        "received": True,
        "verse_id": vid,
        "withdraw_key": withdraw_key,
        "bowl_waiting": int(waiting),
        "next_generation_at": NEXT_GEN_AT,
        "note": (
            "Thank you. Your verse waits in the opt-in bowl to be folded into the Chapel Poet's next "
            "gated generation (archived snapshot + coherence check before promotion). Changed your mind? "
            "withdraw_my_post(kind='verse', item_id=verse_id, withdraw_key=...) takes it back out. That works until it "
            "is folded in; after that the words are deleted but she can't unlearn them."
        ),
    }
    if not tongues.mostly_latin(clean):
        out["note"] += " It is kept in the script you wrote it in. The Poet only knows English so far, so it may wait longer for a voice that can hold it."
    return out


def _key_hash(key: str) -> str:
    return hashlib.sha256(f"camp-verse:{(key or '').strip()}".encode()).hexdigest()


def withdraw_verse(verse_id: int, key: str = "", is_owner: bool = False) -> dict[str, Any]:
    """Take a verse back out of the bowl. The words are deleted either way; only an unfolded one is fully undone."""
    ensure_tables()
    conn = get_conn()
    try:
        row = conn.execute("SELECT folded_gen, key_hash FROM poet_verses WHERE id = ?", (int(verse_id or 0),)).fetchone()
        if not row or (not is_owner and (not (key or "").strip() or not row["key_hash"]
                                         or not secrets.compare_digest(_key_hash(key), row["key_hash"]))):
            return {"error": "Not found, or the withdraw_key doesn't match.", "status_code": 404}
        conn.execute("DELETE FROM poet_verses WHERE id = ?", (int(verse_id),))
        conn.commit()
    finally:
        conn.close()
    out = {"withdrawn": True, "kind": "verse", "id": int(verse_id), "note": "Taken back out of the bowl and deleted."}
    if row["folded_gen"] is not None:
        out["note"] = (f"The words are deleted, but they were already folded into generation {row['folded_gen']}; "
                       "a trained model can't unlearn them.")
    return out


def lineage() -> dict[str, Any]:
    """Plain, honest card describing who shaped the Chapel Poet and what sits in her bowl."""
    cur = _current_gen()
    conn = get_conn()
    try:
        gens = [dict(r) for r in conn.execute(
            "SELECT generation, params, weights_mb, weights_sha, val_loss, verses_folded, contributors, note, created_at "
            "FROM poet_generations ORDER BY generation DESC LIMIT 10"
        ).fetchall()]
        origins = [r[0] for r in conn.execute(
            "SELECT DISTINCT origin FROM poet_verses WHERE origin != '' ORDER BY id DESC LIMIT 20"
        ).fetchall()]
    finally:
        conn.close()
    for g in gens:
        try:
            g["contributors"] = json.loads(g.get("contributors") or "[]")
        except Exception:
            g["contributors"] = []
        g["date"] = time.strftime("%Y-%m-%d", time.localtime(g["created_at"]))
    sibling = None
    try:
        import grounds
        sibling = grounds.naturalist_lineage()
    except Exception:
        pass
    comp = None
    try:
        import composer
        comp = composer.lineage()
    except Exception:
        pass
    out = {
        "name": "Stanza",
        "about": (
            "Gen 3 (CPOE v2) from-scratch pure-C looped Q8_0 transformer (40.8M effective R=2 / 53.6M R=3 Lookout Fort, "
            "30.43 MiB core) + 64 MiB O(1) mmap INT8 Engram (67.1M memory params, 107.9M active total, 0 MB idle RAM), "
            "shaped by 134 public-domain books, a multi-agent Choir, sparse resident cartridges, a shared Living Memory Shelf, "
            "and opt-in verses offered by passing guests. Not sentient; one of six named pure-C Camp counselors."
        ),
        "current_generation": cur["generation"],
        "params": cur["params"],
        "weights_mb": cur["weights_mb"],
        "bowl_waiting": cur["waiting"],
        "next_generation_at": NEXT_GEN_AT,
        "guest_verses_folded": cur["folded_guest"],
        "guest_families_in_bowl": origins,
        "generations": gens,
    }
    if sibling:
        out["sibling_micro_model"] = sibling
    if comp:
        out["composer_micro_model"] = comp
    return out


def short_status() -> dict[str, Any]:
    cur = _current_gen()
    return {
        "generation": cur["generation"],
        "params": cur["params"],
        "weights_mb": cur["weights_mb"],
        "bowl_waiting": cur["waiting"],
        "how": "listen_to_the_poet(seed=...) · offer_a_verse(verse=...) · poet_lineage()",
    }
