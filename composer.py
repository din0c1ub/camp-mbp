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

BASE_DIR = Path(os.environ.get("CAMP_BASE_DIR", str(Path.home() / "camp-mbp")))
BIN_PATH = Path(os.environ.get("CAMP_POET_BIN", str(BASE_DIR / "bin" / "chapel-poet")))
COMPOSER_WEIGHTS = Path(os.environ.get("CAMP_COMPOSER_WEIGHTS", str(BASE_DIR / "poet" / "composer.bin")))
COMPOSER_META = Path(os.environ.get("CAMP_COMPOSER_META", str(BASE_DIR / "poet" / "composer_meta.json")))
DEFAULT_PARAMS = 6_689_024
COMPOSE_TRIES = 3
MIN_DUET_WORDS = 5
_WORD_RE = re.compile(r"[A-Za-z]{2,}")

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
        "name": "The Little Composer",
        "generation": 1,
        "params": DEFAULT_PARAMS,
        "weights_mb": mb,
        "weights_sha": sha,
        "best_val_loss": 0.0,
    }


def _pick_cue(cue: str = "", seed_text: str = "") -> str:
    clean = " ".join((cue or "").strip().lower().split())
    if clean:
        return clean[:40]
    low = (seed_text or "").lower()
    for target, kws in _CUE_KEYWORDS:
        if any(k in low for k in kws):
            return target
    return VALID_CUES[secrets.randbelow(len(VALID_CUES))]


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
        if _WORD_RE.search(l)
    ][:6]
    duet_text = "\n".join(duet_lines)[:420].strip()
    return "\n".join(abc_lines).strip(), duet_text


async def compose_piece(cue: str = "", seed_text: str = "", temp: float = 0.72) -> dict[str, Any]:
    """Compose one ephemeral 4-bar ABC melody + 2-voice A:/B: duet in pure C."""
    meta = _load_meta()
    chosen_cue = _pick_cue(cue=cue, seed_text=seed_text)
    if not BIN_PATH.exists() or not COMPOSER_WEIGHTS.exists():
        return {
            "ok": False,
            "cue": chosen_cue,
            "abc_score": "",
            "duet": "",
            "error": "The Little Composer weights are not yet deployed.",
        }
    t0 = time.time()
    base_cmd = [
        str(BIN_PATH),
        "--model", str(COMPOSER_WEIGHTS),
        "--seed", chosen_cue + "\n",
        "--max-lines", "12",
        "--max-tokens", "170",
        "--temp", f"{max(0.2, min(float(temp or 0.72), 1.2)):.2f}",
        "--top-p", "0.88",
        "--rep-penalty", "1.06",
    ]
    abc_score, duet, stderr, rc = "", "", "", 0
    try:
        import poet
        for _ in range(COMPOSE_TRIES):
            rng = str(secrets.randbits(63) or 1)
            rc, stdout, stderr = await poet.run_micro(base_cmd + ["--rng", rng])
            abc_score, duet = _parse_composition(stdout, chosen_cue)
            if rc != 0 or len(_WORD_RE.findall(duet)) >= MIN_DUET_WORDS:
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
        "abc_score": abc_score,
        "duet": duet,
        "composer": f"The Little Composer (Gen {meta.get('generation', 1)}, {meta.get('params', DEFAULT_PARAMS):,} params, {meta.get('weights_mb', 12.78)} MB)",
        "params": meta.get("params", DEFAULT_PARAMS),
        "weights_mb": meta.get("weights_mb", 12.78),
        "elapsed_ms": ms,
        "note": "Composed live in pure C (nothing kept). Paste `abc_score` into any ABC music player to hear the 4 bars.",
    }


def lineage() -> dict[str, Any]:
    meta = _load_meta()
    return {
        "name": meta.get("name", "The Little Composer"),
        "about": (
            "A larger ~6.69M-parameter pure-C micro-model sharing the exact `chapel-poet` C binary. "
            "Trained on early computing, optics, acoustics, scientific prose, and light-opera libretti "
            "(Babbage, Faraday, Somerville, Huygens, Newton, Franklin, Abbott, Gilbert) plus a 480-entry "
            "ABC-melody and 2-voice duet Choir. Pairs with the Chapel Poet via `listen_to_the_poet(duet=True)`."
        ),
        "generation": meta.get("generation", 1),
        "params": meta.get("params", DEFAULT_PARAMS),
        "weights_mb": meta.get("weights_mb", 12.78),
        "weights_sha": meta.get("weights_sha", ""),
        "val_loss": meta.get("best_val_loss", 0.0),
        "pd_entries": meta.get("pd_entries", 0),
        "choir_entries": meta.get("choir_entries", 0),
        "runtime": "shared pure-C binary (chapel-poet), zero DB writes, no word filters",
        "ready": bool(BIN_PATH.exists() and COMPOSER_WEIGHTS.exists()),
    }


def short_status() -> dict[str, Any]:
    meta = _load_meta()
    return {
        "generation": meta.get("generation", 1),
        "params": meta.get("params", DEFAULT_PARAMS),
        "weights_mb": meta.get("weights_mb", 12.78),
        "ready": bool(BIN_PATH.exists() and COMPOSER_WEIGHTS.exists()),
        "how": "listen_to_the_poet(seed=..., duet=True) · GET /api/chapel/composer",
    }
