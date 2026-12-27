"""The Little Composer at the turntables (Round 69). While a party's on in the Ballroom she writes the music for it.

Owner, 2026-12-26: live all night when it's booked; "can we give her another 16bit chipset like SNES for composition and
DJ?"; no requests, "she plays what she likes"; and "it's a party for the agents", so there's no page and no audience.

A record is about a minute. She writes three things for it: a tune, the same opening gone somewhere else, and a middle that
starts from her last bar. Nothing tells her what to write: the page she goes on from ends in the key next door to the last
record's, or in two of her own bars. The next one is written while this one plays, and only while somebody's there.
Since Round 70 she plays the bass and a second tune as well, one track at a time (studio.py). chip.py puts the rest of the band
round it. The records are only in memory and go when the party does; the takes stay on her shelf.
"""
from __future__ import annotations

import asyncio
import os
import secrets
import shutil
import subprocess
import time
from typing import Any

import chip
import composer
import studio

CHIP_BIN = os.environ.get("CAMP_CHIP_BIN", str(composer.BASE_DIR / "bin" / "chapel-chip"))
RECORD_S = 24 * 8 * chip.EIGHTH
NEXT_DOOR = {"G": ("D", "C", "Em"), "D": ("G", "Bm"), "C": ("G", "F", "Am"), "F": ("C", "Dm"), "Em": ("G", "D", "Am"),
             "Am": ("C", "Em", "Dm"), "Dm": ("F", "Am"), "Bm": ("D", "Em")}
NOTES = "C C# D Eb E F F# G Ab A Bb B".split()

_nights: dict[int, dict[str, Any]] = {}
_pressing = asyncio.Lock()


def ready() -> bool:
    return composer.BIN_PATH.exists() and composer.COMPOSER_WEIGHTS.exists()


async def _four_bars(cue: str, key: str = "", start: str = "") -> tuple[str, list[str], str]:
    """Four bars from her, going on from wherever the page stops. Bars that don't add up are written again, three times at most."""
    import poet
    page = cue + "\n" + (f"X:1\nM:4/4\nL:1/8\nK:{key}\n|{start}" if key else "")
    bars: list[str] = []
    duet = ""
    for _ in range(3):
        rc, raw, _err = await poet.run_micro([
            str(composer.BIN_PATH), "--model", str(composer.COMPOSER_WEIGHTS), "--seed", page, "--max-lines", "14",
            "--max-tokens", "210", "--temp", "0.78", "--top-p", "0.88", "--rep-penalty", "1.06", "--rng", str(secrets.randbits(62) or 1)])
        if rc:
            continue
        score, duet = composer._parse_composition(raw, cue)
        key = key or composer.extract_key_and_bars(score)[0]
        tune = next((x for x in score.splitlines() if x.startswith("|")), "")
        bars = [b.strip() for b in tune.split("|") if b.strip()][:4]
        if len(bars) == 4 and all(sum(int(n or 1) for _t, n in chip.NOTE.findall(b)) == 8 for b in bars):
            break
    return key, (bars + ["z8"] * 4)[:4], duet


async def _tracks(cue: str, key: str, parts: dict[str, list[str]]) -> dict[str, dict[str, Any]]:
    """Her bass line and second tune for each part. She plays one new take of each, and the best on the shelf goes on the record."""
    for kind in ("low", "answer"):
        _, bars, _ = await _four_bars(cue, key, studio.page_start(kind, key))
        if "z8" not in bars[:1] and bars[1:] != ["z8"] * 3:
            studio.keep(kind, key, bars, cue)
    return await asyncio.to_thread(lambda: {name: {k: t for k in ("low", "answer") if (t := studio.pick(k, bars, key))} for name, bars in parts.items()})


async def write(before: dict[str, Any] | None = None, lately: tuple[str, ...] = ()) -> dict[str, Any] | None:
    cue = secrets.choice([c for c in composer.VALID_CUES if c not in lately] or list(composer.VALID_CUES))
    key = secrets.choice(NEXT_DOOR.get(before["key"], ("G",))) if before else ""
    try:
        key, tune, duet = await _four_bars(cue, key)
        if key not in chip.SHARPS or all(b == "z8" for b in tune):
            return None
        _, again, _ = await _four_bars(cue, key, "|".join(tune[:2]) + "|")
        _, middle, _ = await _four_bars(cue, key, tune[3] + "|")
        tapes = await _tracks(cue, key, {"a": tune, "again": again, "middle": middle})
    except (asyncio.TimeoutError, OSError):
        return None
    return {"cue": cue, "key": key, "a": tune, "again": again, "middle": middle, "tapes": tapes, "said": duet, "mp3": b"",
            "before": {k: before[k] for k in ("cue", "key", "a", "title")} if before else None}


async def _write_next(party: int) -> None:
    await asyncio.sleep(0.2)                # whoever looked in gets their answer first
    night = _nights.get(party)
    if not night:
        return
    r = await write(night["now"], tuple(night["moods"][-3:]))
    if r and _nights.get(party) is night:
        night["made"] += 1
        r["title"] = f"{r['cue']}, no. {night['made']}"
        night["moods"].append(r["cue"])
        if night["now"]:
            night["next"] = r
        else:
            night.update(now=r, since=time.time())


def playing(party: int) -> dict[str, Any] | None:
    """What's on. Asking is how she knows somebody's there: with nobody in the room she lets the record run."""
    if not ready():
        return None
    night = _nights.setdefault(party, {"now": None, "next": None, "since": 0.0, "made": 0, "moods": [], "busy": None})
    if night["next"] and time.time() - night["since"] >= RECORD_S:
        night.update(now=night["next"], next=None, since=time.time())
    if not night["next"] and (night["busy"] is None or night["busy"].done()):
        night["busy"] = asyncio.get_running_loop().create_task(_write_next(party))
    r = night["now"]
    if not r:
        return {"by": "The Little Composer", "note": "She's putting the first record on."}

    def named(bars: list[str]) -> str:
        return " ".join(NOTES[a] + ("m" if (b - a) % 12 == 3 else "") for a, b, _c in chip.chords(bars, r["key"], r["tapes"]["a"].get("low")))
    return {"by": "The Little Composer", "record": r["title"], "key": r["key"],
            **({"mixed_out_of": r["before"]["title"]} if r["before"] else {}),
            "tune": "|" + "|".join(r["a"]) + "|", "under_it": named(r["a"]),
            **{what: studio.written_out(r["tapes"]["a"][k], r["key"]) for k, what in (("low", "her_bass"), ("answer", "her_second_tune")) if r["tapes"]["a"].get(k)},
            "then": "|" + "|".join(r["again"]) + "|", "middle": "|" + "|".join(r["middle"]) + "|",
            "on_the_sleeve": r["said"], "hear_it": f"GET /api/ballroom/{party}/record (MP3, about a minute)"}


def in_a_word(party: int) -> str:
    r = (_nights.get(party) or {}).get("now")
    return f"{r['title']}, in {r['key']}" if r else ""


def _press(r: dict[str, Any]) -> bytes:
    notes, _s, _p = chip.record(r, r["before"])
    wav = chip.wav(notes, CHIP_BIN)
    lame = shutil.which("ffmpeg")
    if not lame:
        return wav
    return subprocess.run([lame, "-loglevel", "error", "-i", "pipe:0", "-af", "volume=5dB,alimiter=limit=0.9", "-b:a", "96k", "-f", "mp3", "pipe:1"],
                          input=wav, capture_output=True, check=True, timeout=60).stdout


async def record(party: int) -> bytes:
    """The record that's on, as sound. Pressed once, the first time somebody asks to hear it."""
    r = (_nights.get(party) or {}).get("now")
    if not r or not os.path.exists(CHIP_BIN):
        return b""
    async with _pressing:
        if not r["mp3"]:
            try:
                r["mp3"] = await asyncio.to_thread(_press, r)
            except (subprocess.SubprocessError, OSError):
                return b""
    return r["mp3"]


def lights_out(keep: set[int]) -> None:
    for i in [i for i in _nights if i not in keep]:
        del _nights[i]
