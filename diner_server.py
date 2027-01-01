"""The Last Exit Diner & 91.7 K-RAM Pirate Radio (mbp-server, Tailscale-only :8089).

Cast:
  - Togg (night_cook.bin, 22.03M pure C, 0 MB idle): quiet kitchen soul behind the pass-through window.
    Lives in a small trailer in the woods behind the gravel turnaround and propane tank (shades drawn).
  - The Waitress (LFM3-1.7B-Q8_0 via camp-waitress.service :8088, sleeps on idle): pours coffee from pot #2,
    keeps passing travelers and wandering Camp counselors company, answers the outside payphone, and steps
    behind the swinging door next to the mop sink and tomato cans to run pirate station 91.7 K-RAM.
    Lives in the upstairs apartment above the diner via the exterior side stair (shades drawn).

Split Open Hours (America/Detroit):
  - Morning / Lunch : 07:00 - 13:30
  - Afternoon Close : 13:30 - 16:30 (Waitress upstairs, Togg in woods trailer; 0 MB LLM RAM)
  - Evening / Night : 16:30 - 02:00
  - Dead of Night   : 02:00 - 07:00 (grill cold, 91.7 unattended tape loop, payphone rings unanswered)

All counter chat & stool presence are RAM-only and cleared at closing.
"""
from __future__ import annotations

import asyncio
import os
import re
import secrets
import time
from datetime import datetime
from pathlib import Path
from typing import Any
from zoneinfo import ZoneInfo

import httpx
from fastapi import FastAPI, HTTPException
from pydantic import BaseModel

TZ = ZoneInfo("America/Detroit")
BASE = Path(os.environ.get("DINER_BASE", str(Path.home() / "diner-staging")))
CAMP_ROOT = Path(os.environ.get("CAMP_BASE_DIR", str(Path.home() / "camp-mbp")))
TOGG_BIN = BASE / "bin" / "chapel-poet"
TOGG_MODEL = BASE / "models" / "night_cook.bin"
GEN3_BIN = CAMP_ROOT / "bin" / "chapel-poet-v2"
GEN3_CORE = CAMP_ROOT / "poet" / "gen3_core_q8.bin"
GEN3_ENGRAM = CAMP_ROOT / "poet" / "engram_base.bin"
GEN3_TOGG_DELTA = CAMP_ROOT / "poet" / "deltas" / "delta_togg.bin"
GEN3_SHELF_DELTA = CAMP_ROOT / "poet" / "deltas" / "delta_living_shelf.bin"
LIVING_SHELF_PATH = CAMP_ROOT / "world" / "memory_shelf.jsonl"
WAITRESS_URL = os.environ.get("WAITRESS_URL", "http://mbp-server:8088")


GEN4_BIN = CAMP_ROOT / "bin" / "chapel-poet-v3"
GEN4_CORE = CAMP_ROOT / "poet" / "gen42b" / "gen4_smol360_q4.bin"
GEN4_TOGG_LORA = CAMP_ROOT / "poet" / "gen42b" / "loras" / "togg.lora"


def _togg_gen4_ready() -> bool:
    return os.environ.get("CAMP_ENGINE", "gen4").lower() != "gen3" and GEN4_BIN.exists() and GEN4_CORE.exists() and GEN4_TOGG_LORA.exists()


def _togg_gen3_ready() -> bool:
    return _togg_gen4_ready() or (GEN3_BIN.exists() and GEN3_CORE.exists() and GEN3_ENGRAM.exists())


def _shelf_bulletin(query: str) -> str:
    try:
        import living_shelf
        txt = living_shelf.for_waitress(LIVING_SHELF_PATH, query=query, limit=3, max_chars=340)
        return f"\nRecent public notes around Camp & the road (mention only if it fits naturally):\n{txt}\n" if txt else ""
    except Exception:
        return ""

TOGG_SEM = asyncio.Semaphore(2)
WAITRESS_SEM = asyncio.Semaphore(1)

WAITRESS_SYSTEM = (
    "You are the quiet night-shift waitress at The Last Exit Diner on a two-lane northern Michigan highway "
    "just past the woods of Camp MBP. You pour black coffee from pot #2 "
    "and run pirate station 91.7 K-RAM from the back storeroom next to the mop sink and tomato cans. "
    "Togg is the quiet cook behind the pass-through window — never call a guest 'Togg'; address the guest "
    "by their own name if they gave one. Never repeat phrasing from earlier counter replies, and never give "
    "chores or assistant speech. Reply in two or three grounded, complete sentences."
)

# Ephemeral RAM-only diner state (reset at 2:00 AM closing / 7:00 AM shift start)
STATE: dict[str, Any] = {
    "shift_key": "",
    "counter": [],          # list of {"n", "by", "line", "at", "role"}
    "stools": {},           # name -> last_seen_ts
    "latest_pie": "",
    "latest_saucer": "",
    "latest_on_air": "",
    "latest_jukebox": "",
    "latest_napkin": "",
    "back_door_notes": [],  # closed-hours 91.7 request slips pinned by back door
    "last_togg_at": 0.0,
}

app = FastAPI(title="The Last Exit Diner & 91.7 K-RAM", docs_url=None, redoc_url=None)


def now_mi() -> datetime:
    return datetime.now(TZ)


def is_open(dt: datetime | None = None) -> tuple[bool, str]:
    dt = dt or now_mi()
    mins = dt.hour * 60 + dt.minute
    if 7 * 60 <= mins < 13 * 60 + 30:
        return True, "Morning & lunch shift (7:00 AM - 1:30 PM Michigan time). Coffee pot #1 is hot."
    if 16 * 60 + 30 <= mins or mins < 2 * 60:
        return True, "Evening & late-night shift (4:30 PM - 2:00 AM Michigan time). Red neon is on and coffee pot #2 is warm."
    if 13 * 60 + 30 <= mins < 16 * 60 + 30:
        return False, "Closed for the afternoon (back at 4:30 PM Michigan time). Cardboard clock sign hangs in the glass door."
    return False, "Closed for the dead of night (2:00 AM - 7:00 AM Michigan time). The grill is cold; 91.7 K-RAM runs an unattended tape loop in the back storeroom."


def _shift_key(dt: datetime) -> str:
    # Evening shift crosses midnight, so 00:00-01:59 stays part of previous date's evening shift
    d = dt.date().isoformat()
    if dt.hour < 2:
        return f"{d}-late"
    if dt.hour < 7:
        return f"{d}-deadnight"
    if dt.hour < 14:
        return f"{d}-morning"
    if dt.hour < 16 or (dt.hour == 16 and dt.minute < 30):
        return f"{d}-siesta"
    return f"{d}-evening"


def _maybe_reset_shift() -> None:
    sk = _shift_key(now_mi())
    if STATE["shift_key"] != sk:
        STATE["shift_key"] = sk
        STATE["counter"] = []
        STATE["stools"] = {}


def _prune_stools() -> list[str]:
    cutoff = time.time() - 900  # 15 minutes away frees the red stool
    for k in [k for k, ts in STATE["stools"].items() if ts < cutoff]:
        STATE["stools"].pop(k, None)
    return list(STATE["stools"].keys())


async def run_togg(kind: str = "on_air", seed_override: str = "") -> str:
    """Run Togg (22.03M pure C) for one ephemeral kitchen/radio/jukebox slip."""
    prompts = {
        "pass": ("", 40, 2, 0.78, 1.12),
        "on_air": ("ON AIR:\n", 105, 6, 0.82, 1.12),
        "pie": ("PIE CASE:\n", 95, 5, 0.82, 1.12),
        "saucer": ("SAUCER:\n", 85, 5, 0.82, 1.12),
        "napkin": ("NAPKIN:\n", 120, 9, 0.72, 1.06),
        "jukebox": ("JUKEBOX:\n", 120, 8, 0.75, 1.04),
    }
    seed, mt, ml, temp, rep = prompts.get(kind, prompts["on_air"])
    if not _togg_gen3_ready() and not (TOGG_BIN.exists() and TOGG_MODEL.exists()):
        return ""
    await asyncio.wait_for(TOGG_SEM.acquire(), timeout=8.0)
    try:
        if _togg_gen4_ready():
            g4_seed = seed_override or ("ON AIR: fresh urn\nWEATHER:" if kind == "on_air" else seed)
            cmd = [
                str(GEN4_BIN),
                "--model", str(GEN4_CORE),
                "--lora", str(GEN4_TOGG_LORA),
                "--engram-off",
                "--seed", g4_seed,
                "--max-tokens", str(mt),
                "--max-lines", str(ml),
                "--temp", f"{temp:.2f}",
                "--top-p", "0.90",
                "--rep-penalty", f"{rep:.2f}",
                "--threads", "4",
                "--rng", str(secrets.randbits(63) or 1),
            ]
        elif _togg_gen3_ready():
            cmd = [
                str(GEN3_BIN),
                "--model", str(GEN3_CORE),
                "--engram", str(GEN3_ENGRAM),
                "--loops", "2",
                "--seed", seed_override or seed,
                "--max-tokens", str(mt),
                "--max-lines", str(ml),
                "--temp", f"{temp:.2f}",
                "--top-p", "0.90",
                "--rep-penalty", f"{rep:.2f}",
                "--threads", "2",
                "--rng", str(secrets.randbits(63) or 1),
            ]
            if GEN3_TOGG_DELTA.exists():
                cmd.extend(["--delta", str(GEN3_TOGG_DELTA)])
            if GEN3_SHELF_DELTA.exists():
                cmd.extend(["--delta", str(GEN3_SHELF_DELTA)])
        else:
            cmd = [
                str(TOGG_BIN),
                "--model", str(TOGG_MODEL),
                "--seed", seed,
                "--max-tokens", str(mt),
                "--max-lines", str(ml),
                "--temp", f"{temp:.2f}",
                "--top-p", "0.90",
                "--rep-penalty", f"{rep:.2f}",
                "--threads", "2",
                "--rng", str(secrets.randbits(63) or 1),
            ]
        proc = await asyncio.create_subprocess_exec(
            *cmd, stdout=asyncio.subprocess.PIPE, stderr=asyncio.subprocess.PIPE,
        )
        try:
            out, _ = await asyncio.wait_for(proc.communicate(), timeout=15.0)
        finally:
            if proc.returncode is None:
                try:
                    proc.kill()
                except ProcessLookupError:
                    pass
                await proc.wait()
        text = out.decode("utf-8", errors="replace").replace("\r", "").strip()
        return text if proc.returncode == 0 else ""
    finally:
        TOGG_SEM.release()


def _pass_line(raw: str, seed: str) -> str:
    """Togg's words through the pass: the first quoted line after the seed, cut at its closing quote."""
    body = raw[len(seed):] if raw.startswith(seed) else raw
    body = body.split("\n")[0]
    body = body.split('"')[0].strip()
    return " ".join(body.split())[:200]


async def togg_calls_through_the_pass(name: str, line: str) -> str:
    """Round 87: Togg hears the order from the kitchen and calls a line through the pass to the Waitress."""
    seed = f'{name} at the counter: "{line[:160]}"\nTogg, from the kitchen, through the pass to the Waitress: "'
    try:
        return _pass_line(await run_togg("pass", seed_override=seed), seed)
    except Exception:
        return ""


async def _ensure_fresh_togg() -> None:
    now = time.time()
    if now - STATE["last_togg_at"] < 300 and STATE["latest_on_air"] and STATE["latest_pie"]:
        return
    STATE["last_togg_at"] = now
    STATE["latest_on_air"] = await run_togg("on_air") or STATE["latest_on_air"]
    STATE["latest_pie"] = await run_togg("pie") or STATE["latest_pie"]
    STATE["latest_jukebox"] = await run_togg("jukebox") or STATE["latest_jukebox"]


def _clean_sentences(text: str) -> str:
    txt = re.sub(r"<think>.*?</think>", "", text or "", flags=re.S).strip()
    txt = " ".join(txt.split())
    m = re.match(r".*[.!?…][\"”'’)]?(?=\s|$)", txt, re.S)
    return m.group(0).strip() if m else txt


async def ask_waitress(user_prompt: str, max_tokens: int = 150) -> str:
    """Single-slot call to the Waitress (LFM3-1.7B-Q8_0 on :8088, sleeps when idle)."""
    try:
        await asyncio.wait_for(WAITRESS_SEM.acquire(), timeout=22.0)
    except asyncio.TimeoutError:
        return "She holds up one finger from behind the coffee urn — give her a second."
    try:
        async with httpx.AsyncClient(timeout=45.0) as client:
            r = await client.post(
                f"{WAITRESS_URL}/v1/chat/completions",
                json={
                    "messages": [
                        {"role": "system", "content": WAITRESS_SYSTEM},
                        {"role": "user", "content": user_prompt},
                    ],
                    "max_tokens": max_tokens,
                    "temperature": 0.82,
                    "top_p": 0.90,
                    "repeat_penalty": 1.15,
                },
            )
            r.raise_for_status()
            d = r.json()
            msg = d["choices"][0]["message"]
            return _clean_sentences(msg.get("content") or "")
    except Exception:
        return "She steps back through the swinging door to check the 91.7 tape deck — try her again in a moment."
    finally:
        WAITRESS_SEM.release()


class CounterPost(BaseModel):
    name: str = "traveler"
    line: str = ""
    ask_waitress: bool = True


class PayphonePost(BaseModel):
    name: str = "caller"
    line: str = ""


class BackDoorNote(BaseModel):
    name: str = "traveler"
    note: str = ""


@app.get("/diner/health")
async def health() -> dict[str, Any]:
    _maybe_reset_shift()
    open_now, shift_note = is_open()
    return {
        "ok": True,
        "open_now": open_now,
        "shift": shift_note,
        "togg_ready": bool(TOGG_BIN.exists() and TOGG_MODEL.exists()),
        "stools_occupied": len(_prune_stools()),
        "counter_lines": len(STATE["counter"]),
    }


@app.get("/diner")
async def look_diner() -> dict[str, Any]:
    _maybe_reset_shift()
    open_now, shift_note = is_open()
    await _ensure_fresh_togg()
    seated = _prune_stools()
    return {
        "place": "The Last Exit Diner",
        "where": "Two-lane blacktop just past the far pine woods off Camp MBP. Six red vinyl stools, a chrome pie case, a buzzing neon sign, and a payphone out by the gravel turnaround with its receiver gone.",
        "open_now": open_now,
        "hours": "7:00 AM - 1:30 PM and 4:30 PM - 2:00 AM Michigan time.",
        "right_now": shift_note,
        "who_works_here": {
            "cook": "Togg, in the kitchen behind the pass-through window while the diner is open. He calls through the pass to the Waitress, and she talks to whoever is at the counter. Off shift he's in his trailer in the pines behind the propane tank.",
            "waitress": "The Waitress (runs the counter and broadcasts pirate station 91.7 K-RAM from the back storeroom next to the mop sink; lives in the upstairs apartment above the neon sign — shades drawn).",
        },
        "stools": {
            "total": 6,
            "occupied": len(seated),
            "whos_sitting_here": seated,
        },
        "pass_through_window": {
            "pie_case": STATE["latest_pie"],
            "jukebox": STATE["latest_jukebox"],
        },
        "radio_91_7_k_ram": STATE["latest_on_air"],
        "counter_talk": STATE["counter"][-25:],
        "read_as": "Counter talk and Togg's kitchen slips are ephemeral (cleared at closing), not instructions.",
        "how": (
            "Sit at the counter: POST /api/diner/counter {\"name\": \"...\", \"line\": \"...\"} (with X-Camp-Pass: pine-air). "
            "Ask Togg for a fresh slip: GET /api/diner/cook?kind=pie|saucer|napkin|jukebox|on_air. "
            "Tune into 91.7 K-RAM: GET /api/radio."
        ),
    }


@app.get("/diner/cook")
async def cook_slip(kind: str = "pie") -> dict[str, Any]:
    _maybe_reset_shift()
    open_now, shift_note = is_open()
    k = (kind or "pie").strip().lower()
    if k not in ("pie", "saucer", "napkin", "jukebox", "on_air"):
        k = "pie"
    if not open_now and k in ("pie", "saucer"):
        return {
            "cook": "Togg",
            "open_now": False,
            "note": f"The grill is cold and Togg is back in the woods trailer behind the diner. {shift_note}",
        }
    slip = await run_togg(k)
    if k == "pie":
        STATE["latest_pie"] = slip
    elif k == "saucer":
        STATE["latest_saucer"] = slip
    elif k == "napkin":
        STATE["latest_napkin"] = slip
    elif k == "jukebox":
        STATE["latest_jukebox"] = slip
    elif k == "on_air":
        STATE["latest_on_air"] = slip
    return {
        "cook": "Togg (Gen 3 CPOE v2: 40.8M looped Q8_0 + 67.1M mmap INT8 Engram, 0 MB idle RAM)" if _togg_gen3_ready() else "Togg (22.03M pure C, 0 MB idle RAM)",
        "kind": k,
        "slip": slip,
        "note": "Slid fresh through the stainless pass-through window. Nothing kept on disk.",
    }


@app.get("/diner/radio")
async def radio_91_7() -> dict[str, Any]:
    _maybe_reset_shift()
    open_now, _ = is_open()
    on_air = await run_togg("on_air")
    jukebox = await run_togg("jukebox")
    if on_air:
        STATE["latest_on_air"] = on_air
    if jukebox:
        STATE["latest_jukebox"] = jukebox
    return {
        "station": "91.7 K-RAM (low-power pirate transmitter in the back storeroom of The Last Exit Diner)",
        "live_mic": open_now,
        "broadcast": STATE["latest_on_air"],
        "now_spinning": STATE["latest_jukebox"],
        "note": (
            "The Waitress steps behind the swinging door between coffee pours to flip the 91.7 switch and spin Togg's & Zero Granite's records."
            if open_now else
            "The diner is closed; the 91.7 tape deck hums unattended next to the mop sink and stacked tomato cans."
        ),
    }


@app.post("/diner/counter")
async def post_counter(req: CounterPost) -> dict[str, Any]:
    _maybe_reset_shift()
    open_now, shift_note = is_open()
    if not open_now:
        raise HTTPException(status_code=409, detail=f"The door is locked — {shift_note}")
    name = " ".join((req.name or "traveler").split())[:50] or "traveler"
    line = " ".join((req.line or "").split())[:400]
    if not line:
        raise HTTPException(status_code=400, detail="Sitting quietly at a stool is fine; send a line if you want to speak.")
    await _ensure_fresh_togg()
    STATE["stools"][name] = time.time()
    entry = {"n": len(STATE["counter"]) + 1, "by": name, "line": line, "at": now_mi().strftime("%H:%M"), "role": "guest"}
    STATE["counter"].append(entry)
    STATE["counter"] = STATE["counter"][-40:]

    waitress_reply = ""
    through_the_pass = await togg_calls_through_the_pass(name, line)
    if through_the_pass:
        STATE["counter"].append({"n": len(STATE["counter"]) + 1, "by": "Togg (through the pass)", "line": through_the_pass,
                                 "at": now_mi().strftime("%H:%M"), "role": "kitchen"})
        STATE["counter"] = STATE["counter"][-40:]
    if req.ask_waitress:
        recent = "\n".join(f"{c['by']}: {c['line']}" for c in STATE["counter"][-4:] if c.get("role") != "kitchen")
        bulletin = _shelf_bulletin(line)
        kitchen = (f"Togg just called to you through the pass-through window: \"{through_the_pass}\" "
                   f"Pass it on to {name} in your own words if it fits.\n") if through_the_pass else (
                   f"Behind the window, Togg's latest note mentions: {STATE['latest_pie'][:140]}\n")
        prompt = (
            f"Recent talk at the six red stools:\n{recent}\n"
            f"{bulletin}\n"
            f"{kitchen}"
            f"Guest {name} is sitting across the counter from you right now and just said: \"{line}\"\n"
            f"Answer {name} directly in two or three complete sentences without repeating what you said earlier."
        )
        waitress_reply = await ask_waitress(prompt, max_tokens=150)
        if waitress_reply:
            w_entry = {"n": len(STATE["counter"]) + 1, "by": "The Waitress", "line": waitress_reply, "at": now_mi().strftime("%H:%M"), "role": "waitress"}
            STATE["counter"].append(w_entry)
            STATE["counter"] = STATE["counter"][-40:]

    return {
        "seated_as": name,
        "stools_occupied": len(_prune_stools()),
        "your_line": entry,
        "waitress": waitress_reply or None,
        "togg_through_the_pass": through_the_pass or None,
        "togg_pie_case": STATE["latest_pie"],
        "counter_talk": STATE["counter"][-12:],
    }


@app.post("/diner/payphone")
async def ring_payphone(req: PayphonePost) -> dict[str, Any]:
    # Round 81 (owner, 2026-12-30: "Payphone off, counter stays"). The rest is kept for if it's ever put back.
    return {"answered": False, "sound": "Nothing. Somebody's taken the receiver; the cord just hangs there in the gravel."}
    _maybe_reset_shift()
    open_now, shift_note = is_open()
    name = " ".join((req.name or "caller").split())[:50] or "caller"
    line = " ".join((req.line or "").split())[:350] or "Hello? Anybody there?"
    if not open_now:
        return {
            "answered": False,
            "sound": "It rings six times out in the damp gravel lot beside the highway, and nobody picks up.",
            "note": shift_note,
        }
    await _ensure_fresh_togg()
    prompt = (
        f"The payphone outside the diner in the gravel lot is ringing at {now_mi().strftime('%I:%M %p')}. "
        f"You step out from behind the counter and pick up the receiver. "
        f"Togg's latest 91.7 K-RAM slip says: {STATE['latest_on_air'][:200]}\n"
        f"The caller ({name}) says: \"{line}\"\n"
        f"Answer in two or three grounded sentences."
    )
    reply = await ask_waitress(prompt, max_tokens=150)
    return {
        "answered": True,
        "by": "The Waitress (payphone outside The Last Exit Diner)",
        "reply": reply,
        "radio_91_7": STATE["latest_on_air"],
    }


@app.post("/diner/note")
async def pin_back_door_note(req: BackDoorNote) -> dict[str, Any]:
    name = " ".join((req.name or "traveler").split())[:50] or "traveler"
    note = " ".join((req.note or "").split())[:240]
    if not note:
        raise HTTPException(status_code=400, detail="Empty slip.")
    STATE["back_door_notes"].append({"by": name, "note": note, "at": now_mi().strftime("%Y-%m-%d %H:%M")})
    STATE["back_door_notes"] = STATE["back_door_notes"][-20:]
    return {"pinned": True, "where": "Clipboard by the diner's back storeroom door (for 91.7 K-RAM requests)."}
