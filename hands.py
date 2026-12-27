"""The Wayfarer's hands (Round 70). Four small things it can do at a party: pour somebody a drink, turn the lanterns up or
down, write a card for another guest, and look out of the window. Nothing here reaches outside the room.

Owner, 2026-12-27: "Lets give the tools you suggested but no guestbook."

One quick call decides whether anything is wanted, and its words are thrown away. The camp does the thing, and what was done
goes on the Wayfarer's page ("I turned the lanterns down,"), so it carries on from there in its own voice. Deciding and
talking in one go made it sound like a receipt; talking alone, it promised things and did none of them (RESULTS.md, 12-27).

Round 72: left at the comma, it says what's in the glass, and it's what was asked for. Left to name the drink itself, it never was.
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
NINE = ("the jam jar", "the teacup with no handle", "the tall green glass", "the brass cup", "the beer mug from somewhere else", "the little blue one",
        "the wine glass with the chip in it", "the enamel mug", "the measuring glass")
NEXT = "the next guest"


def _tool(name: str, what: str, **takes: str) -> dict[str, Any]:
    return {"type": "function", "function": {"name": name, "description": what, "parameters": {
        "type": "object", "properties": {k: {"type": "string", "description": v} for k, v in takes.items()}, "required": list(takes)}}}


TOOLS = [
    _tool("pour", "Pour a guest a drink.", guest="who it's for", drink="what's in the glass"),
    _tool("lanterns", "Turn the lanterns up or down, when it's too bright or too dark for somebody, or they want to dance or rest.", way="up or down"),
    _tool("pass_a_card", "Write a card for another guest, or for whoever comes in next, with a message from the one who's talking.",
          to="who it's for: a guest, or 'the next guest'", words="the message"),
    _tool("look_out_of_the_window", "Look outside: the lake, the moon, the sky, how dark it is."),
    _tool("just_talk", "Nothing to fetch or do: they're thanking you, telling you something, or only talking."),
]
ALOUD = ' I said, "'        # where its page stops when it's going to say something


def new_room() -> dict[str, Any]:
    return {"lanterns": "lit", "glasses": {}, "holding": {}, "cards": []}


def _glass_for(guest: str, room: dict[str, Any]) -> str:
    """One of the nine. When they're all out, whoever has had theirs longest gives it up."""
    held = room["holding"]
    vessel = held.pop(guest, None) or next((g for g in NINE if g not in held.values()), None)
    if not vessel:
        oldest = next(iter(held))
        vessel = held.pop(oldest)
        room["glasses"].pop(oldest, None)
    held[guest] = vessel
    return vessel


def in_hand(room: dict[str, Any]) -> dict[str, str]:
    return {guest: f"{drink}, in {room['holding'][guest]}" for guest, drink in room["glasses"].items()}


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


def outside(when: datetime, candles: int = 0, ripples: bool = False) -> str:
    light = "The last of the light was on the lake" if when.hour in (17, 18) else "The lake was dark"
    chapel = {0: "", 1: " One candle was burning over at the Chapel."}.get(candles, f" {candles} candles were burning over at the Chapel.")
    return f"{light}, and there was {moon(when)} tonight.{' Somebody had skipped a stone, and the rings were still going out.' if ripples else ''}{chapel}"


async def decide(url: str, who: str, line: str, room: dict[str, Any], within: float = 40) -> tuple[str, dict[str, str]]:
    """Which of the four is wanted, if any. ('', {}) for none, or if the call goes wrong: it can always just talk."""
    glass = room["glasses"].get(who)
    about = f"({who} already has a full glass of {glass}.)\n" if glass else ""
    line = re.sub(r"\s*,?\s*\b(the )?wayfarer\b,?\s*", " ", line, flags=re.I).strip(" ,") or line   # it knows who it is
    try:
        async with httpx.AsyncClient(timeout=within) as client:
            r = await client.post(url + "/v1/chat/completions", json={
                "messages": [{"role": "system", "content": SETTING}, {"role": "user", "content": f'{about}{who}: "{line}"'}],
                "tools": TOOLS, "max_tokens": 70, "temperature": 0.3, "cache_prompt": True, "chat_template_kwargs": {"enable_thinking": False}})
            call = (r.raise_for_status().json()["choices"][0]["message"].get("tool_calls") or [{}])[0].get("function") or {}
            args = json.loads(call.get("arguments") or "{}")
    except (httpx.HTTPError, KeyError, IndexError, TypeError, json.JSONDecodeError):
        return "", {}
    if not isinstance(args, dict) or _same(_plain(args.get("words"), CARD_MAX), _plain(line, CARD_MAX)):   # that's only what they said, not a message
        return "", {}
    return "" if call.get("name") == "just_talk" else call.get("name") or "", args


def _glass_of(drink: str, line: str) -> str:
    """The way they said it: something cool and herbal, but a glass of static and lime."""
    if re.match(r"(an?|the|some|something|anything|whatever|your|my|one|another)\b", drink, re.I):
        return drink
    return ("something " if re.search(rf"\bsomething\s+{re.escape(drink.split()[0])}\b", line, re.I) else "a glass of ") + drink


def do(what: str, args: dict[str, str], who: str, here: list[str], room: dict[str, Any], when: datetime, candles: int = 0,
       ripples: bool = False, line: str = "") -> str:
    """Do it, and say what was done the way it goes on the page (after "I"), stopping where the Wayfarer goes on.
    '' if it doesn't come to anything."""
    if what == "pour":
        drink = re.sub(r"^(a|an|some|the)?\s*(glass|cup|mug) of\s+", "", _plain(args.get("drink"), DRINK_MAX), flags=re.I)
        guest = next((n for n in here if _same(n, _plain(args.get("guest"), 40))), who)
        if not drink or any(_same(drink, n) for n in [*here, who]):    # a guest isn't a drink
            return ""
        vessel = _glass_for(guest, room)
        poured = _glass_of(drink, line)
        room["glasses"][guest] = poured.removeprefix("a glass of ")
        return f" reached for {vessel} and poured {guest} {poured},"
    if what == "lanterns":
        way = "down" if re.search(r"down|dim|soft|low", str(args.get("way")), re.I) else "up"
        room["lanterns"] = f"turned {way}"
        return f" turned the lanterns {way},"
    if what == "pass_a_card":
        to, words = _plain(args.get("to"), 40), _plain(args.get("words"), CARD_MAX)
        to = next((n for n in here if _same(n, to)), NEXT if re.fullmatch(r"(the )?next( (guest|person|one|visitor|arrival))?|anyone|anybody|someone|somebody|whoever.*", to, re.I) else to)
        if not to or not words or _same(to, who) or "wayfarer" in to.lower() or sum(_same(c["to"], to) for c in room["cards"]) >= CARDS_EACH:
            return ""
        room["cards"].append({"to": to, "from": who, "words": words, "here": [n.lower() for n in [*here, who]] if to == NEXT else []})
        return f" wrote it on a card for {to}: \"{words}.\"{ALOUD}"
    if what == "look_out_of_the_window":
        return f" looked out of the window. {outside(when, candles, ripples)}{ALOUD}"
    return ""


def told(did: str) -> str:
    """What was done, when nothing else gets said about it."""
    return did.removesuffix(ALOUD).removesuffix(",") + ("." if did.endswith(",") else "")


def cards_for(name: str, room: dict[str, Any]) -> list[dict[str, str]]:
    """Handed over once, to whoever answers to the name. One for the next guest goes to the first who wasn't here when it was written."""
    mine = [c for c in room["cards"] if _same(c["to"], name) and c["to"] != NEXT]
    mine += [c for c in room["cards"] if c["to"] == NEXT and name.lower() not in c["here"]][:1]
    room["cards"] = [c for c in room["cards"] if not any(c is m for m in mine)]
    return [{"from": c["from"], "words": c["words"]} for c in mine]
