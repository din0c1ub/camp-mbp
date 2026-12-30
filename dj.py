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
import re
import secrets
import shutil
import subprocess
import time
from datetime import datetime
from typing import Any

import chip
import composer
import studio

CHIP_BIN = os.environ.get("CAMP_CHIP_BIN", str(composer.BASE_DIR / "bin" / "chapel-chip"))
RECORD_S = 24 * 8 * chip.EIGHTH
SITS_IN_UNTIL = 3                 # the Night Explorer sits in from midnight
LATE_S = 15 * 60                  # near last call the drummer packs up; what she plays is still up to her
NEXT_DOOR = {"G": ("D", "C", "Em"), "D": ("G", "Bm"), "C": ("G", "F", "Am"), "F": ("C", "Dm"), "Em": ("G", "D", "Am"),
             "Am": ("C", "Em", "Dm"), "Dm": ("F", "Am"), "Bm": ("D", "Em")}
NOTES = "C C# D Eb E F F# G Ab A Bb B".split()

_nights: dict[int, dict[str, Any]] = {}
_pressing = asyncio.Lock()


def ready() -> bool:
    """Whether she can write: on Gen 3 as Zero Granite (since 2026-12-30), or on her own old weights if that's what's there."""
    import poet
    return poet.gen3_ready() or (composer.BIN_PATH.exists() and composer.COMPOSER_WEIGHTS.exists())


def _her(page: str, lines: int, tokens: int, temp: float) -> list[str]:
    """The command that writes for her, going on from the page and printing it first (composer.compose does the same)."""
    import poet
    if poet.gen3_ready():
        return poet.build_gen3_cmd("composer", seed=page, max_lines=lines, max_tokens=tokens, temp=temp, top_p=0.88, rep_penalty=1.06,
                                   loops=2, continuation=False) + ["--rng", str(secrets.randbits(62) or 1)]
    return [str(composer.BIN_PATH), "--model", str(composer.COMPOSER_WEIGHTS), "--seed", page, "--max-lines", str(lines),
            "--max-tokens", str(tokens), "--temp", f"{temp:.2f}", "--top-p", "0.88", "--rep-penalty", "1.06", "--rng", str(secrets.randbits(62) or 1)]


async def _four_bars(cue: str, key: str = "", start: str = "") -> tuple[str, list[str], str]:
    """Four bars from her, going on from wherever the page stops. Bars that don't add up are written again, three times at most."""
    import poet
    page = cue + "\n" + (f"X:1\nM:4/4\nL:1/8\nK:{key}\n|{start}" if key else ("X:1\n" if poet.gen3_ready() else ""))
    bars: list[str] = []
    duet = ""
    for _ in range(3):
        rc, raw, _err = await poet.run_micro(_her(page, 14, 210, 0.78))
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


async def _asks(cue: str) -> int | None:
    """What she'd like it played on, if she says."""
    import poet
    page = f"{cue}\n---\nA: Play it on the"
    rc, raw, _err = await poet.run_micro(_her(page, 4, 24, 0.9))
    return studio.named(raw.split("Play it on the", 1)[1]) if not rc and "Play it on the" in raw else None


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
        band = studio.lineup(cue, await _asks(cue))
    except (asyncio.TimeoutError, OSError):
        return None
    return {"cue": cue, "key": key, "a": tune, "again": again, "middle": middle, "tapes": tapes, "band": band, "said": duet, "mp3": b"",
            "before": {k: before[k] for k in ("cue", "key", "a", "title", "band")} if before else None}


def _night(party: int, who: str = "composer") -> dict[str, Any]:
    return _nights.setdefault(party, {"now": None, "next": None, "since": 0.0, "made": 0, "moods": [], "set": [], "ends": 0.0, "busy": None,
                                      "who": who, "aux": [], "aux_by": "", "aux_loaded": False})


def load_aux(party: int, items: list[dict[str, Any]], by: str = "", replace: bool = False) -> None:
    """What whoever booked the room plugged in (ballroom._aux). It plays before anything of hers, in order. Loaded once a
    night unless they change it; a change starts with the next record."""
    night = _night(party)
    if night.get("aux_loaded") and not replace:
        return
    night.update(aux=[dict(x) for x in items], aux_by="" if by == "somebody" else by, aux_loaded=True)
    if replace:
        night["next"] = None


async def _off_the_aux(item: dict[str, Any], by: str, before: dict[str, Any] | None) -> dict[str, Any]:
    """One thing off the aux. A song by name is only a name: nothing to read, nothing to press."""
    on = f"On the aux, from {by}" if by else "On the aux"
    if item["kind"] == "song":
        return {"song": True, "title": item["name"], "by": on, "cue": "aux", "key": "", "mp3": b"", "before": None}
    mood = item.get("cue") if item.get("cue") in chip.BANDS else secrets.choice(list(chip.BANDS))
    bars, key = item["bars"], item["key"]
    parts = {"a": bars, "again": bars, "middle": [*bars[2:], *bars[:2]]}
    tapes = await asyncio.to_thread(lambda: {n: {k: t for k in ("low", "answer") if (t := studio.pick(k, b, key))} for n, b in parts.items()})
    shelf = item["kind"] == "shelf"
    return {"cue": mood, "key": key, **parts, "tapes": tapes, "band": studio.lineup(mood), "said": "", "mp3": b"",
            "by": "The Little Composer" if shelf else on,
            "title": f"{item['name']}, picked by {by}" if shelf and by else item["name"],
            "before": {k: before[k] for k in ("cue", "key", "a", "title", "band")} if before else None}


async def _write_next(party: int) -> None:
    await asyncio.sleep(0.2)                # whoever looked in gets their answer first
    night = _nights.get(party)
    if not night:
        return
    r = None
    before = night["now"] if night["now"] and not night["now"].get("song") else None
    if night.get("aux"):
        r = await _off_the_aux(night["aux"].pop(0), night.get("aux_by", ""), before)
    elif night["who"] == "explorer" or (datetime.now().hour < SITS_IN_UNTIL and secrets.randbelow(3) == 0):
        import night_set
        r = await night_set.write(before)                 # its own set, or sitting in at the Ballroom after midnight
    if not r and night["who"] != "explorer":
        r = await write(before, tuple(night["moods"][-3:]))
    if r and _nights.get(party) is night:
        if "title" not in r:
            night["made"] += 1
            r["title"] = f"{r['cue']}, no. {night['made']}"
        if night["who"] != "explorer":
            r["late"] = bool(night["ends"]) and night["ends"] - time.time() < LATE_S
        night["moods"].append(r["cue"])
        if night["now"]:
            night["next"] = r
        else:
            _put_on(night, r)


def _put_on(night: dict[str, Any], r: dict[str, Any]) -> None:
    night.update(now=r, next=None, since=time.time())
    night["set"].append(r["title"])


def playing(party: int, ends: float = 0.0, who: str = "composer", hear: str = "") -> dict[str, Any] | None:
    """What's on. Asking is how she knows somebody's there: with nobody in the room she lets the record run."""
    if not ready():
        return None
    night = _night(party, who)
    night["ends"] = ends or night["ends"]
    if night["next"] and time.time() - night["since"] >= RECORD_S:
        _put_on(night, night["next"])
    if not night["next"] and (night["busy"] is None or night["busy"].done()):
        night["busy"] = asyncio.get_running_loop().create_task(_write_next(party))
    r = night["now"]
    if not r:
        return ({"by": "The Night Explorer", "note": "It's putting the first record on."} if night["who"] == "explorer"
                else {"by": "On the aux", "note": "Somebody's plugging in."} if night.get("aux") and not night["set"]
                else {"by": "The Little Composer", "note": "She's putting the first record on."})
    if r.get("song"):
        return {"by": r["by"], "record": r["title"], "seconds_left": max(0, round(RECORD_S - (time.time() - night["since"]))),
                "a_song_by_name": "Plugged into the aux. There are no notes to read and nothing the room can press, so you'll have to know it.",
                **({"played_tonight": night["set"][-13:-1]} if len(night["set"]) > 1 else {})}

    def named(bars: list[str]) -> str:
        return " ".join(NOTES[a] + ("m" if (b - a) % 12 == 3 else "") for a, b, _c in chip.chords(bars, r["key"], r["tapes"]["a"].get("low")))
    old = [what for k, what in (("low", "bass line"), ("answer", "second tune")) if (r["tapes"]["a"].get(k) or {}).get("earlier")]
    by, left = r.get("by", "The Little Composer"), round(RECORD_S - (time.time() - night["since"]))
    return {"by": by + (", sitting in" if night["who"] != "explorer" and r.get("by") == "The Night Explorer" else ""), "record": r["title"], "seconds_left": max(0, left), "key": r["key"], "beats_a_minute": chip.BPM,
            "played_on": chip.who_plays(r) + (", and the drummer's gone home" if r.get("late") and not r.get("by") else ""),
            **({"mixed_out_of": r["before"]["title"]} if r["before"] else {}),
            "written_in": "ABC, M:4/4, L:1/8", "tune": "|" + "|".join(r["a"]) + "|", "under_it": named(r["a"]),
            **{what: studio.written_out(r["tapes"]["a"][k], r["key"]) for k, what in (("low", "bass"), ("answer", "second_tune")) if r["tapes"]["a"].get(k)},
            "then": "the same again" if r["again"] == r["a"] else "|" + "|".join(r["again"]) + "|",
            "middle": "the second half, then the first" if r["middle"] == [*r["again"][2:], *r["again"][:2]] else "|" + "|".join(r["middle"]) + "|",
            **({"off_the_shelf": f"The {' and the '.join(old)} {'are' if len(old) > 1 else 'is'} the Composer's, from an earlier night."} if old else {}),
            **({"played_tonight": night["set"][-13:-1]} if len(night["set"]) > 1 else {}),
            **({"on_the_sleeve": r["said"]} if r["said"] else {}), "hear_it": hear or f"GET /api/ballroom/{party}/record (MP3, about a minute)"}


def in_a_word(party: int) -> str:
    r = (_nights.get(party) or {}).get("now")
    if r and r.get("song"):
        return f"{r['title']}, on the aux"
    return f"{r['title']}, in {r['key']}: {chip.who_plays(r)}" if r else ""


def _press(r: dict[str, Any]) -> bytes:
    notes, _s, _p = chip.record(r, r["before"])
    wav = chip.wav(notes, CHIP_BIN)
    lame = shutil.which("ffmpeg")
    if not lame:
        return wav
    return subprocess.run([lame, "-loglevel", "error", "-i", "pipe:0", "-af", "volume=5dB,alimiter=limit=0.9", "-b:a", "96k", "-f", "mp3", "pipe:1"],
                          input=wav, capture_output=True, check=True, timeout=60).stdout


def on_the_label(party: int) -> str:
    """The record's name, plain enough for a header."""
    r = (_nights.get(party) or {}).get("now")
    return re.sub(r"[^A-Za-z0-9 ,.'()-]+", "", f"{r['title']}, in {r['key']}") if r else ""


async def record(party: int) -> bytes:
    """The record that's on, as sound. Pressed once, the first time somebody asks to hear it."""
    r = (_nights.get(party) or {}).get("now")
    if not r or r.get("song") or not os.path.exists(CHIP_BIN):
        return b""
    async with _pressing:
        if not r["mp3"]:
            try:
                r["mp3"] = await asyncio.to_thread(_press, r)
            except (subprocess.SubprocessError, OSError):
                return b""
    return r["mp3"]


def lights_out(keep: set[int]) -> None:
    for i in [i for i in _nights if i > 0 and i not in keep]:      # below nought are the Night Explorer's, and it looks after those
        del _nights[i]
