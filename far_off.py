"""Seen and heard from far off (Rounds 77, 80). Two faint signs at night of the road and the diner past the woods.

Owner, Round 77: "Yes, two faint ones": now and then at night, headlights far off from the Summit Lookout, and a station coming
in between tapes at the Listening Post. Round 80: the Last Exit Diner stays open as it is, so these are signs of a place that's
already there, not a mystery. They're only ever a sentence: on a walk, on a counselor's candle-walk page. No model, nothing kept.
"""
from __future__ import annotations

import random
from datetime import datetime
from zoneinfo import ZoneInfo

HERE = ZoneInfo("America/Detroit")
NIGHT = (20, 6)            # eight at night to six in the morning
NOW_AND_THEN = 1 / 3
DINER_CLOSES = 2           # diner_server.is_open(): the 91.7 mic is live until two; after that a tape runs on its own
HEADLIGHTS = "Far out past the last of the trees, a pair of headlights crawls along the highway, and then it's gone."
RADIO_LIVE = "Between tapes, the deck's little speaker picks up 91.7 for a moment: somebody talking low about the weather on the highway, a bit of a tune, then hiss."
RADIO_TAPE = "Between tapes, the deck's little speaker picks up 91.7 for a moment: a tape running on its own in an empty storeroom, then hiss."
WHERE = {"the_summit_lookout", "the_listening_post"}


def _night(now: datetime) -> bool:
    return now.hour >= NIGHT[0] or now.hour < NIGHT[1]


def sign(place_id: str, now: datetime | None = None, roll: float | None = None) -> str:
    """Now and then at night, from the two places you can see or hear furthest from. '' otherwise."""
    now = now or datetime.now(HERE)
    if place_id not in WHERE or not _night(now):
        return ""
    if (random.random() if roll is None else roll) >= NOW_AND_THEN:
        return ""
    if place_id == "the_summit_lookout":           # lookout.valley_panorama has the diner dark and the road empty after two
        return HEADLIGHTS if now.hour >= NIGHT[0] or now.hour < DINER_CLOSES else ""
    return RADIO_TAPE if DINER_CLOSES <= now.hour < NIGHT[1] else RADIO_LIVE
