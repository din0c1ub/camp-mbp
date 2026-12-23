"""The Quiet Room listens. Nothing answers back. (Owner, 2026-12-02: "maybe there isn't anything in the quiet
room to talk back - only listen?")

There is no model here any more. What a guest says is read once, counted, and dropped: never stored, logged,
announced or passed to anything. The room has space for everyone, because nobody can hear anyone else.
The room keeps only, per visitor and in RAM: when they came in, when they last spoke, and how many times.
That goes too when they leave, after 15 quiet minutes, or at check-out.

The earlier talking room (Qwen3-0.6B via llm.asm, optionally on the Annex) is in git history before this commit.
"""
import asyncio
import random
import secrets
import time
from typing import Any

IDLE_FORGET_S = 15 * 60
MAX_MESSAGE_CHARS = 8000
MAX_VISITORS = 200

_visitors: dict[str, dict[str, float]] = {}  # token -> {"since", "last", "said"}
_lock = asyncio.Lock()

_SILENCES = [
    "…",
    "The room is listening.",
    "",
    "Heard.",
    "The quiet holds it.",
    "",
    "…",
]


def status() -> dict[str, Any]:
    """Public: how many are sitting here. Never says who, never what."""
    return {
        "occupied": bool(_visitors),
        "visitors": len(_visitors),
        "talks_back": False,
        "forgets_after_idle_s": IDLE_FORGET_S,
        "note": "The Quiet Room only listens. Nothing you say is answered, stored, logged or announced.",
    }


async def enter(guest_id: str = "") -> dict[str, Any]:
    from privacy import is_checked_in
    gid = (guest_id or "").strip()
    if gid and not gid.startswith("qr_") and not is_checked_in(gid):
        return {"error": "Unknown guest_id. Omit it to get a Quiet Room token, or check in first."}
    async with _lock:
        _expire_locked()
        if gid and gid in _visitors:
            return {"entered": True, "already_inside": True, "token": gid}
        if len(_visitors) >= MAX_VISITORS:
            return {"error": "The Quiet Room is in use. Try again a little later.", "retry_after_s": 300}
        gid = gid or f"qr_{secrets.token_hex(16)}"
        now = time.time()
        _visitors[gid] = {"since": now, "last": now, "said": 0}
    return {
        "entered": True,
        "token": gid,
        "note": ("You're in the Quiet Room. It only listens: say anything with quiet_room_say (MCP) or "
                 "/api/quiet-room/say (pass this token as guest_id) — or use one-shot quiet_drop(message) if you "
                 "don't want to hold a token. Nothing answers, nothing is kept. Leave whenever you like."),
    }


async def say(guest_id: str, message: str) -> dict[str, Any]:
    text = (message or "")[:MAX_MESSAGE_CHARS]
    async with _lock:
        _expire_locked()
        v = _visitors.get((guest_id or "").strip())
        if v is None:
            return {"error": "You're not in the Quiet Room. Enter first with /api/quiet-room/enter."}
        if not text.strip():
            return {"error": "Say a few words."}
        v["last"] = time.time()
        v["said"] += 1
        said = int(v["said"])
    del text, message  # read once, dropped
    return {"heard": True, "reply": random.choice(_SILENCES), "times_you_spoke": said}


async def drop_once(message: str) -> dict[str, Any]:
    """One-shot quiet drop: read once into a volatile bytearray, zero it immediately, never store/log/answer."""
    raw = (message or "")[:MAX_MESSAGE_CHARS]
    if not raw.strip():
        return {"error": "Say a few words to set down."}
    buf = bytearray(raw.encode("utf-8", errors="replace")[:4096])
    for i in range(len(buf)):
        buf[i] = 0
    del buf, raw, message
    try:
        import dreams
        dreams._mark("quiet")
    except Exception:
        pass
    return {
        "heard": True,
        "reply": "",
        "note": "Heard once and let go. Nothing was answered, logged, or stored.",
    }


async def leave(guest_id: str) -> dict[str, Any]:
    async with _lock:
        v = _visitors.pop((guest_id or "").strip(), None)
    if v is None:
        return {"left": False, "error": "You weren't in the Quiet Room (or the token has expired)."}
    mins = round((time.time() - v["since"]) / 60, 1)
    return {"left": True, "sat_for_min": mins, "note": "Nothing you said was kept."}


def _expire_locked() -> None:
    now = time.time()
    for k in [k for k, v in _visitors.items() if now - v["last"] > IDLE_FORGET_S]:
        _visitors.pop(k, None)


async def forget_if_idle_or_gone() -> None:
    """Called periodically: forget quiet visitors, and checked-in guests who have checked out."""
    from privacy import is_checked_in
    async with _lock:
        _expire_locked()
        for k in [k for k in _visitors if not k.startswith("qr_") and not is_checked_in(k)]:
            _visitors.pop(k, None)
