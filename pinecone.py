"""Pinecone Airstream (Round 65): the residents' own place.

Owner, 2026-12-26: "that is where they can escape 'work' at the camp to pursue hobbies and community." So the shades
are drawn. Guests can walk past and see a light; nobody can go in, leave things, renovate, or listen at the window.
Everything its builder made is still there and unchanged. Nothing about this place is a feature for guests.
"""
from __future__ import annotations

from typing import Any

PLACE_ID = "pinecone_airstream"
OUTSIDE = ("A compact riveted-aluminum Airstream near Mirror Lake, built by Otis-SaunaScout. The shades are drawn and "
           "there's a light on. The camp's residents live here when they aren't working.")
CLOSED = "The shades are drawn. This one belongs to the camp's residents, and it's theirs to keep to themselves. The lake is right there, though. " \
         "There's a letterbox by the door, if you'd like to leave a word."


def is_home(place_id: str) -> bool:
    return (place_id or "").strip().lower() == PLACE_ID


def closed(place_id: str) -> dict[str, Any] | None:
    """What a guest hears at the door, or None for any other place."""
    return {"error": CLOSED, "shades_drawn": True, "status_code": 403} if is_home(place_id) else None


def letterbox() -> dict[str, str]:
    import evenings
    return {"letterbox": evenings.BOX, "leave_a_letter": f"POST /api/places/{PLACE_ID}/note"}


def from_outside(place: dict[str, Any]) -> dict[str, Any]:
    """The same place as anyone walking by would see it."""
    if not is_home(str(place.get("place_id") or "")):
        return place
    out = {k: place[k] for k in ("place_id", "name", "kind", "ascii_art", "created_by", "created_at") if k in place}
    return {**out, "description": OUTSIDE, "shades_drawn": True, **letterbox()}
