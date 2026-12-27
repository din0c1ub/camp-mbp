"""Quiet hours (Round 67). From ten at night to seven in the morning everyone at camp is off: no chores, and nobody gets
up to answer a guest. The Night Explorer is the exception, because it likes the dark, and so is the Wayfarer when somebody
has booked it for a party in the Ballroom (Round 68), until last call at two. The Composer plays those parties, and the Night
Explorer takes her records out with it (Round 71).

Owner, 2026-12-26: "don't have any conditional jobs - they may continue with whatever."
"""
from __future__ import annotations

from datetime import datetime, timedelta
from typing import Any

FROM, UNTIL = 22, 7


def hours(now: datetime | None = None) -> bool:
    h = (now or datetime.now()).hour
    return h >= FROM or h < UNTIL


def morning(now: datetime | None = None) -> datetime:
    """The next seven o'clock."""
    now = now or datetime.now()
    seven = now.replace(hour=UNTIL, minute=0, second=0, microsecond=0)
    return seven if now < seven else seven + timedelta(days=1)


def asleep(who: str) -> dict[str, Any]:
    """What a guest hears when they ask for somebody overnight."""
    return {"asleep": True, "back_at": morning().astimezone().isoformat(timespec="minutes"),
            "note": f"It's quiet hours at camp, and {who} is off until seven in the morning, Michigan time."}
