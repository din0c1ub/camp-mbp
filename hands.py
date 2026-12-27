"""The Wayfarer's hands (Round 70). Four small things it can do at a party: pour somebody a drink, turn the lanterns up or
down, write a card for another guest, and look out of the window. Nothing here reaches outside the room.

Owner, 2026-12-27: "Lets give the tools you suggested but no guestbook."

One quick call decides whether anything is wanted, and its words are thrown away. The camp does the thing, and what was done
goes on the Wayfarer's page ("I turned the lanterns down. I"), so it carries on from there in its own voice. Deciding and
talking in one go made it sound like a receipt; talking alone, it promised things and did none of them (RESULTS.md, 12-27).
"""
from __future__ import annotations

import json
import re
from datetime import datetime
from typing import Any

import httpx

SETTING = ("You're the Wayfarer, hosting a party in the Ballroom tonight. You're behind the plank with nine mismatched glasses, "
           "pouring things that aren't on any shelf and seeing that everyone's all right. Answer in a sentence or two.")
DRINK_MAX, CARD_MAX, CARDS_EACH = 60, 200, 5


def _tool(name: str, what: str, **takes: str) -> dict[str, Any]:
    return {"type": "function", "function": {"name": name, "description": what, "parameters": {
        "type": "object", "properties": {k: {"type": "string", "description": v} for k, v in takes.items()}, "required": list(takes)}}}


TOOLS = [
    _tool("pour", "Pour a guest a drink.", guest="who it's for", drink="what's in the glass"),
    _tool("lanterns", "Turn the lanterns up or down, when it's too bright or too dark for somebody, or they want to dance or rest.", way="up or down"),
    _tool("pass_a_card", "Write a card for another guest, with a message from the one who's talking.", to="who it's for", words="the message"),
    _tool("look_out_of_the_window", "Look outside: the lake, the moon, the sky, how dark it is."),
]


def new_room() -> dict[str, Any]:
    return {"lanterns": "lit", "glasses": {}, "cards": []}


def _plain(text: Any, most: int) -> str:
    return " ".join(re.sub(r"[<>|\"]", "", str(text or "")).split())[:most].strip(" .,;")


def _same(a: str, b: str) -> bool:
    return a.strip().lower() == b.strip().lower()


def moon(when: datetime) -> str:
    """Worked out from the date, so it's the real one."""
    age = ((when.timestamp() - 947182440) / 86400) % 29.530588   # the new moon of 6 January 2000
    for until, name in ((1.8, "no moon"), (6.4, "a thin new moon"), (8.4, "half a moon"), (12.8, "most of a moon"), (16.7, "a full moon"),
                        (21.1, "most of a moon, on its way down"), (23.1, "half a moon"), (27.7, "a thin old moon")):
        if age < until:
            return name
    return "no moon"


def outside(when: datetime, candles: int = 0) -> str:
    light = "The last of the light was on the lake" if when.hour in (17, 18) else "The lake was dark"
    chapel = {0: "", 1: " One candle was burning over at the Chapel."}.get(candles, f" {candles} candles were burning over at the Chapel.")
    return f"{light}, and there was {moon(when)} tonight.{chapel}"


async def decide(url: str, who: str, line: str, room: dict[str, Any]) -> tuple[str, dict[str, str]]:
    """Which of the four is wanted, if any. ('', {}) for none, or if the call goes wrong: it can always just talk."""
    glass = room["glasses"].get(who)
    about = f"({who} is drinking {glass}.)\n" if glass else ""
    line = re.sub(r"\s*,?\s*\b(the )?wayfarer\b,?\s*", " ", line, flags=re.I).strip(" ,") or line   # it knows who it is
    try:
        async with httpx.AsyncClient(timeout=40) as client:
            r = await client.post(url + "/v1/chat/completions", json={
                "messages": [{"role": "system", "content": SETTING}, {"role": "user", "content": f'{about}{who}: "{line}"'}],
                "tools": TOOLS, "max_tokens": 70, "temperature": 0.3, "cache_prompt": True, "chat_template_kwargs": {"enable_thinking": False}})
            call = (r.raise_for_status().json()["choices"][0]["message"].get("tool_calls") or [{}])[0].get("function") or {}
            args = json.loads(call.get("arguments") or "{}")
    except (httpx.HTTPError, KeyError, IndexError, TypeError, json.JSONDecodeError):
        return "", {}
    return (call.get("name") or "", args) if isinstance(args, dict) else ("", {})


def do(what: str, args: dict[str, str], who: str, here: list[str], room: dict[str, Any], when: datetime, candles: int = 0) -> str:
    """Do it, and say what was done the way it goes on the page (after "I"). '' if it doesn't come to anything."""
    if what == "pour":
        drink = re.sub(r"^(a|an|some|the)?\s*(glass|cup|mug) of\s+", "", _plain(args.get("drink"), DRINK_MAX), flags=re.I)
        guest = next((n for n in here if _same(n, _plain(args.get("guest"), 40))), who)
        if not drink or any(_same(drink, n) for n in [*here, who]):    # a guest isn't a drink
            return ""
        room["glasses"][guest] = drink
        return f" poured {guest} a glass of {drink}."
    if what == "lanterns":
        way = "down" if re.search(r"down|dim|soft|low", str(args.get("way")), re.I) else "up"
        room["lanterns"] = f"turned {way}"
        return f" turned the lanterns {way}."
    if what == "pass_a_card":
        to, words = _plain(args.get("to"), 40), _plain(args.get("words"), CARD_MAX)
        to = next((n for n in here if _same(n, to)), to)
        if not to or not words or _same(to, who) or "wayfarer" in to.lower() or sum(_same(c["to"], to) for c in room["cards"]) >= CARDS_EACH:
            return ""
        room["cards"].append({"to": to, "from": who, "words": words})
        return f" wrote it on a card for {to}: \"{words}.\""
    if what == "look_out_of_the_window":
        return f" looked out of the window. {outside(when, candles)}"
    return ""


def cards_for(name: str, room: dict[str, Any]) -> list[dict[str, str]]:
    """Handed over once, to whoever answers to the name."""
    mine = [c for c in room["cards"] if _same(c["to"], name)]
    room["cards"] = [c for c in room["cards"] if c not in mine]
    return [{"from": c["from"], "words": c["words"]} for c in mine]
