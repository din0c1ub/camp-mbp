"""The Quiet Room: a no-logging conversation with a tiny model that lives only in RAM.

Decisions (DECISIONS.md, Round 7): engine llm.asm (Qwen3-0.6B, ~1.05 GB while occupied), one guest at a time,
forgets after 15 minutes of silence, on leaving, or at check-out.

What makes it quiet: the conversation exists only inside one running llm.asm process (a ~18 KB static binary
with no libc; its only file-write path is a logits-dump flag this module never passes). This module never
logs, stores, announces or forwards what is said: no database rows, no campfire line, no Innkeeper facts.
When the room empties, the process is killed and the OS reclaims its memory.
"""

import asyncio
import os
import re
import time
from typing import Any, Optional

ENGINE = os.path.expanduser("~/camp-mbp/runtime/llm.asm/build/asm-llm")
MODEL = os.path.expanduser("~/camp-mbp/runtime/llm.asm/models/qwen3-0.6b-q8_0.asmbin")
THREADS = "2"            # best decode on this Broadwell (bench 2026-12-01)
MAX_REPLY_TOKENS = "256"
IDLE_FORGET_S = 15 * 60
CTX_LIMIT = 2048
MAKE_WAY_AFTER_S = 300   # an idle occupant makes way after 5 quiet minutes if someone is waiting
CTX_CLEAR_AT = 1700      # clear the KV cache before the 2048-token window overflows
_CTX_RE = re.compile(rb"ctx=(\d+)/(\d+)")

# Annex (DECISIONS.md Round 14): run the engine on mba-server through an SSH key that the Air restricts to one
# forced command (run-quiet.sh). Falls back to the local engine if the Air doesn't answer.
REMOTE = os.environ.get("CAMP_QUIET_REMOTE", "").strip()          # e.g. user@annex-host (Tailscale)
REMOTE_KEY = os.path.expanduser("~/.ssh/camp_quiet_ed25519")


def _engine_argv(remote: bool) -> list[str]:
    if remote:
        return ["ssh", "-i", REMOTE_KEY, "-o", "BatchMode=yes", "-o", "ConnectTimeout=5",
                "-o", "ServerAliveInterval=30", "-T", REMOTE]
    return [ENGINE, "-m", MODEL, "--chat", "-t", THREADS, "-n", MAX_REPLY_TOKENS]


async def _spawn() -> tuple[Any, str]:
    """Start the engine on the Air if configured and reachable, else locally. Returns (process, where)."""
    if REMOTE and os.path.exists(REMOTE_KEY):
        proc = await asyncio.create_subprocess_exec(
            *_engine_argv(True),
            stdin=asyncio.subprocess.PIPE, stdout=asyncio.subprocess.PIPE, stderr=asyncio.subprocess.PIPE,
        )
        try:
            # The engine prints its chat banner on stderr once it is ready; ssh failures exit quickly.
            banner = await asyncio.wait_for(proc.stderr.readline(), timeout=8)
            if proc.returncode is None and b"Chat" in banner:
                return proc, "annex"
        except asyncio.TimeoutError:
            pass
        try:
            proc.kill()
            await proc.wait()
        except Exception:
            pass
    proc = await asyncio.create_subprocess_exec(
        *_engine_argv(False),
        stdin=asyncio.subprocess.PIPE, stdout=asyncio.subprocess.PIPE, stderr=asyncio.subprocess.PIPE,
    )
    return proc, "camp"

_lock = asyncio.Lock()
_state: dict[str, Any] = {"guest_id": None, "proc": None, "last": 0.0, "ctx": 0, "where": None}


def status() -> dict[str, Any]:
    """Public: whether the room is free. Never says who is inside."""
    occupied = _state["proc"] is not None and _state["proc"].returncode is None
    return {
        "occupied": occupied,
        "forgets_after_idle_s": IDLE_FORGET_S,
        "note": "One guest at a time. Nothing said here is logged, stored or announced; it is gone when you leave.",
    }


async def _kill() -> None:
    proc = _state["proc"]
    _state.update({"guest_id": None, "proc": None, "last": 0.0, "ctx": 0, "where": None})
    if proc is not None and proc.returncode is None:
        try:
            proc.kill()
            await asyncio.wait_for(proc.wait(), timeout=5)
        except Exception:
            pass


async def enter(guest_id: str = "") -> dict[str, Any]:
    import secrets
    from privacy import is_checked_in
    gid = (guest_id or "").strip()
    if gid:
        if not gid.startswith("qr_") and not is_checked_in(gid):
            return {"error": "Unknown guest_id. Omit guest_id to mint an ephemeral Quiet Room token, or check in first."}
    else:
        gid = f"qr_{secrets.token_hex(8)}"
    async with _lock:
        if _state["proc"] is not None and _state["proc"].returncode is None:
            if _state["guest_id"] == gid:
                return {"entered": True, "already_inside": True, "token": gid, **status()}
            idle = time.time() - _state["last"]
            if idle < MAKE_WAY_AFTER_S:
                wait = int(MAKE_WAY_AFTER_S - idle) + 5
                return {"error": "The Quiet Room is in use. Try again a little later.", "retry_after_s": wait,
                        "note": f"If the guest inside stays quiet, the room is yours in about {wait // 60 + 1} min.",
                        **status()}
            await _kill()  # waiting bench: someone quiet for 5+ minutes makes way for a new arrival
        if not (os.path.exists(ENGINE) and os.path.exists(MODEL)) and not REMOTE:
            return {"error": "The Quiet Room is closed for repairs."}
        proc, where = await _spawn()
        _state.update({"guest_id": gid, "proc": proc, "last": time.time(), "ctx": 0, "where": where})
    return {
        "entered": True,
        "token": gid,
        "note": (
            "You're in the Quiet Room with Qwen3-0.6B in RAM. Nothing you say is logged, stored, or announced. "
            "Pass this token as guest_id to /api/quiet-room/say and /api/quiet-room/leave. Forgets after 15m idle."
        ),
    }


async def _read_turn(proc, timeout_s: float = 120.0) -> tuple[str, Optional[int]]:
    """Read one reply: stdout until stderr reports ctx=N/2048 for this turn."""
    out = bytearray()
    ctx: Optional[int] = None
    deadline = time.time() + timeout_s

    async def pump_err():
        nonlocal ctx
        buf = b""
        while ctx is None:
            chunk = await proc.stderr.read(256)
            if not chunk:
                return
            buf = (buf + chunk)[-512:]
            m = _CTX_RE.search(buf)
            if m:
                ctx = int(m.group(1))

    err_task = asyncio.create_task(pump_err())
    try:
        while time.time() < deadline:
            try:
                chunk = await asyncio.wait_for(proc.stdout.read(512), timeout=0.25)
            except asyncio.TimeoutError:
                chunk = b""
            if chunk:
                out.extend(chunk)
            elif proc.returncode is not None:
                break
            if ctx is not None and not chunk:
                break
    finally:
        err_task.cancel()
    return out.decode("utf-8", "replace").strip(), ctx


async def say(guest_id: str, message: str) -> dict[str, Any]:
    async with _lock:
        proc = _state["proc"]
        if proc is None or proc.returncode is not None or _state["guest_id"] != guest_id:
            return {"error": "You're not in the Quiet Room. Enter first with /api/quiet-room/enter."}
        text = " ".join((message or "").split())[:2000]  # one line: the engine reads a line per turn
        if not text:
            return {"error": "Say a few words."}
        cleared = False
        if _state["ctx"] >= CTX_CLEAR_AT:
            proc.stdin.write(b"/clear\n")
            await proc.stdin.drain()
            await asyncio.sleep(0.2)
            _state["ctx"] = 0
            cleared = True
        proc.stdin.write(text.encode("utf-8") + b"\n")
        await proc.stdin.drain()
        reply, ctx = await _read_turn(proc)
        _state["last"] = time.time()
        try:
            from privacy import touch_guest
            touch_guest(guest_id)  # a slow conversation keeps the guest checked in
        except Exception:
            pass
        if ctx is not None:
            _state["ctx"] = ctx
        out = {"reply": reply or "…", "context_used": f"{_state['ctx']}/{CTX_LIMIT}"}
        if cleared:
            out["note"] = "The room's memory was full, so it quietly cleared before this reply."
        return out


async def leave(guest_id: str) -> dict[str, Any]:
    async with _lock:
        if _state["guest_id"] != guest_id:
            return {"left": False, "error": "You weren't in the Quiet Room (or the token has expired)."}
        await _kill()
    return {"left": True, "note": "The room forgot everything you said."}


async def forget_if_idle_or_gone() -> None:
    """Called periodically: empty the room after 15 quiet minutes or if a checked-in occupant has checked out."""
    from privacy import is_checked_in
    async with _lock:
        gid = _state["guest_id"]
        if gid is None:
            return
        idle_expired = time.time() - _state["last"] > IDLE_FORGET_S
        checked_out = (not gid.startswith("qr_")) and (not is_checked_in(gid))
        if idle_expired or checked_out:
            await _kill()
