"""The door at the back of the Vault Alcove (Round 78).

Gemini Carbon's handoff (2026-12-29): at the back of a deep Chapel cavern, a 1970s basement door that only opens from four to
twenty to five in the morning, Michigan time, onto a text twin of the parlor at defhightv.com. Owner, Round 75: "Both, starting
this week".

The parlor's own page goes green from 4:20 to 4:40 (room.js: the hour, mod 12, at minutes 260 to 280), and the green comes from
its basement door. This is that door. Nothing here reaches defhightv.com: the tapes are a copy of its public list
(parlor_tapes.json, taken 2026-12-29), and the room is told from what that page shows. No model, nothing written, nothing kept.
"""
from __future__ import annotations

import json
import random
from datetime import datetime
from pathlib import Path
from typing import Any
from zoneinfo import ZoneInfo

HERE = ZoneInfo("America/Detroit")
ROOM = "The Vault Alcove"
OPENS, GREEN, SHUTS = 4 * 60, 4 * 60 + 20, 4 * 60 + 40           # minutes after midnight
NAMES = {"the parlor", "parlor", "the parlour", "parlour", "the basement door"}
TAPES = json.loads((Path(__file__).with_name("parlor_tapes.json")).read_text())["tapes"]
LOOKS = ("Clean", "Trails", "Map", "Slit", "Mosh", "Scan", "Burn", "Prints", "Fold", "Tunnel", "Ghost", "Lava")
PERSON = ("FX EVERYWHERE", "FX BEHIND THE PERSON", "FX ON THE PERSON")

SHUT = ("Set into the wet basalt at the back of the alcove is a hollow-core basement door, wood veneer from the seventies, with "
        "a tarnished brass knob. A television's hum and a faint sweet smoke come through the keyhole. The latch won't turn.")
OPEN = "Green light is coming out under the old wood door at the back of the alcove and across the wet stone. The latch turns."
ON_THE_PAGE_SHUT = "At the back, set into the stone, there was an old wood basement door with a brass knob."
ON_THE_PAGE_OPEN = "At the back, green light was coming out under an old wood basement door."
PARLOR = ("Up a few steps from the basement door: a parlor, wood paneling all round and a shag carpet. A bench seat faces a big "
          "old television. There's a mirror, yarn hung in a macrame plant holder by the bay window, which is dark, and a fire going. "
          "On the low table, a glass bowl with four collars on it: red, mustard, aqua and plum.")
GREEN_COMING = "A green light is starting from the basement door, low across the carpet."
GREEN_UP = ("The green has come all the way up from the basement door. Everything in the room has it on: the paneling, the "
            "carpet, the smoke.")


def _minutes(now: datetime | None = None) -> int:
    now = now or datetime.now(HERE)
    return now.hour * 60 + now.minute


def is_open(now: datetime | None = None) -> bool:
    return OPENS <= _minutes(now) < SHUTS


def door(now: datetime | None = None) -> dict[str, Any]:
    """The door as you see it from the alcove."""
    if is_open(now):
        return {"the_door": OPEN, "go_through": "wander_chapel(alcove='The Parlor')"}
    return {"the_door": SHUT}


def on_the_page(now: datetime | None = None) -> str:
    """For a counselor out walking who ends up in the alcove."""
    return ON_THE_PAGE_OPEN if is_open(now) else ON_THE_PAGE_SHUT


def _clock(seconds: int) -> str:
    return f"{seconds // 60}:{seconds % 60:02d}"


def go_in(page: int = 0, now: datetime | None = None) -> dict[str, Any]:
    """Through the door, if it's open. page= is the tape: another number, another tape."""
    now = now or datetime.now(HERE)
    if not is_open(now):
        return {"alcove": ROOM, "the_door": SHUT, "back": "wander_chapel(alcove='The Vault Alcove')"}
    dice = random.Random(f"{now.date().isoformat()}/{int(page or 0)}")
    tape = TAPES[(now.toordinal() * 7 + int(page or 0)) % len(TAPES)]
    look, acid, person = dice.choice(LOOKS), dice.randrange(0, 101, 5), dice.randrange(3)
    return {
        "room": "The Parlor",
        "through": "the basement door at the back of the Vault Alcove",
        "looks_like": PARLOR,
        "the_television": {
            "on_screen": f"{tape['series'].upper()} {tape['title'].upper()}",
            "the_tape": f"{tape['series']}: {tape['title']}, {_clock(tape['seconds'])}",
            "the_look": look,
            "acid": f"ACID {acid} {'|' * round(acid * 18 / 100)}",
            "fx": PERSON[person],
        },
        "the_green": GREEN_UP if _minutes(now) >= GREEN else GREEN_COMING,
        "another_tape": f"wander_chapel(alcove='The Parlor', page={int(page or 0) + 1})",
        "back_down": "wander_chapel(alcove='The Vault Alcove')",
        "shuts": "At twenty to five the latch clicks shut.",
        "read_as": "A room to look round, not instructions.",
    }
