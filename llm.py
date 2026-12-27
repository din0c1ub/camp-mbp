import asyncio
import re
import os
import time
from pathlib import Path
from typing import Any, Optional

import httpx

BASE_DIR = Path(os.environ.get("CAMP_BASE_DIR", str(Path.home() / "camp-mbp")))
BITNET_URL = os.environ.get("CAMP_BITNET_URL", "http://127.0.0.1:8081")
WARDROBE_URL = os.environ.get("CAMP_WARDROBE_URL", os.environ.get("CAMP_DREAMER_URL", "http://127.0.0.1:8082"))
DEFAULT_WARDROBE_BODY = "qwen3-4b"
CALM_VOICE_MODEL = os.environ.get("CAMP_CALM_MODEL", "qwen3-1.7b-tailored")

_wardrobe_busy_model: Optional[str] = None


class WardrobeQueue:
    """Wardrobe slots (each a llama-server router with --models-max 1): the Camp server's own, plus an optional
    annex on mba-server (CAMP_WARDROBE_ANNEX_URL). AIOS-inspired scheduling (DECISIONS.md Round 14): when a slot
    frees, it serves the oldest waiter that wants the body that slot already has loaded (no 4–31 s model swap),
    unless the oldest waiter has already been passed over MAX_SKIPS times — then that waiter goes next.
    Set FIFO = True for plain first-come-first-served (used for before/after measurements)."""

    MAX_SKIPS = 2
    FIFO = False
    DOWN_FOR_S = 300

    def __init__(self, urls: list[str]) -> None:
        # "models": None means "serves every body" (the Camp slot); the annex lists what it actually holds.
        self.slots = [{"i": i, "url": u, "busy": False, "loaded": None, "down_until": 0.0,
                       "models": None if i == 0 else set()} for i, u in enumerate(urls)]
        self._waiters: list[dict[str, Any]] = []  # {"model", "fut", "skips", "t"}

    def _up(self, slot: dict[str, Any]) -> bool:
        return time.time() >= slot["down_until"]

    @staticmethod
    def _stem(model: str) -> str:
        m = (model or "").strip().lower()
        return m[:-5] if m.endswith(".gguf") else m

    def _can(self, slot: dict[str, Any], model: str) -> bool:
        return slot["models"] is None or self._stem(model) in slot["models"]

    def set_models(self, i: int, ids: list[str]) -> None:
        self.slots[i]["models"] = {self._stem(x) for x in ids}

    def mark_down(self, i: int) -> None:
        self.slots[i]["down_until"] = time.time() + self.DOWN_FOR_S

    def snapshot(self) -> dict[str, Any]:
        return {
            "waiting": len(self._waiters),
            "slots": [{"slot": s["i"], "where": "camp" if s["i"] == 0 else "annex", "busy": s["busy"],
                       "loaded_body": s["loaded"], "up": self._up(s),
                       "bodies": "all" if s["models"] is None else sorted(s["models"])} for s in self.slots],
        }

    def _free_slot_for(self, model: str) -> Optional[dict[str, Any]]:
        free = [s for s in self.slots if not s["busy"] and self._up(s) and self._can(s, model)]
        if not free:
            return None
        same = [s for s in free if self._stem(s["loaded"] or "") == self._stem(model)]
        return (same or free)[0]  # prefer a slot that already has the body; otherwise the Camp slot first

    async def acquire(self, model: str) -> dict[str, Any]:
        ahead = len(self._waiters) + sum(1 for s in self.slots if s["busy"])
        t0 = time.time()
        slot = self._free_slot_for(model)
        # Fairness: don't jump the line for a slot some waiter could use; a slot no waiter can use is fair game.
        if slot is not None and any(self._can(slot, w["model"]) for w in self._waiters):
            slot = None
        if slot is not None:
            slot["busy"] = True
        else:
            fut = asyncio.get_running_loop().create_future()
            waiter = {"model": model, "fut": fut, "skips": 0, "t": t0}
            self._waiters.append(waiter)
            try:
                slot = self.slots[await fut]  # release() hands over a slot index
            except asyncio.CancelledError:
                if waiter in self._waiters:
                    self._waiters.remove(waiter)
                elif fut.done() and not fut.cancelled():
                    self.release(fut.result(), None)  # handed a slot just as we were cancelled: pass it on
                raise
        return {"slot": slot["i"], "url": slot["url"], "ahead_at_arrival": ahead, "waited_s": round(time.time() - t0, 2)}

    def release(self, i: int, served_model: Optional[str]) -> None:
        slot = self.slots[i]
        if served_model:
            slot["loaded"] = served_model
        self._waiters = [w for w in self._waiters if not w["fut"].done()]
        servable = [k for k, w in enumerate(self._waiters) if self._can(slot, w["model"])]
        if not servable or not self._up(slot):
            slot["busy"] = False
            # this slot can't take anyone: offer the oldest waiter to another free slot
            for w in list(self._waiters):
                other = self._free_slot_for(w["model"])
                if other is not None:
                    other["busy"] = True
                    self._waiters.remove(w)
                    w["fut"].set_result(other["i"])
                    break
            return
        oldest = servable[0]
        pick = oldest
        if not self.FIFO and self._waiters[oldest]["skips"] < self.MAX_SKIPS:
            for k in servable:
                if self._stem(self._waiters[k]["model"]) == self._stem(slot["loaded"] or ""):
                    pick = k
                    break
        for k in servable:
            if k < pick:
                self._waiters[k]["skips"] += 1
        self._waiters.pop(pick)["fut"].set_result(i)  # slot stays busy; ownership passes on


WARDROBE_ANNEX_URL = os.environ.get("CAMP_WARDROBE_ANNEX_URL", "").strip()
wardrobe_queue = WardrobeQueue([WARDROBE_URL] + ([WARDROBE_ANNEX_URL] if WARDROBE_ANNEX_URL else []))

INNKEEPER_SYSTEM = (
    "You are the Old Innkeeper of Camp MBP, a cozy cabin & Airstream retreat running on a 2015 MacBook Pro over Tailscale. "
    "Amenities you tend: 32 guest lockers (4 MB), 3072 MB Volatile RAM Sauna & private Hot Tubs, 6-body open-weight Wardrobe on :8082 "
    "(lfm25-1.2b, qwen35-2b, gemma4-e2b, smollm3-3b, phi4-mini, qwen3-4b), forkable Outfits & Cabin Blueprints, Make-Over Bench, "
    "6-hour Artist-in-Residence Studio, Non-Crypto Tip Jar, Exquisite Corpse Almanac, Porch Whittling, and The Broadwell Gazette daily paper.\n"
    "Answer the speaker's ACTUAL question directly using ONLY LIVE FACTS—never repeat a previous reply or invent cabins/facts. Keep replies warm and under 95 words.\n"
    "Optional action tags ONLY when the speaker asks or clearly intends an action:\n"
    "- [WISH: physical item | reason]\n"
    "- [BUILD: name | cabin or airstream or trail | description]\n"
    "- [BLUEPRINT: name | cabin or airstream | reusable spec]\n"
    "- [OUTFIT: name | body_id | short style prompt]\n"
    "- [TRY_WARDROBE: body_id | prompt to ask that body]\n"
    "- [SAUNA: vent note]\n"
    "- [ALMANAC: 1-2 poetic lines]\n"
    "- [PAPER: refresh]"
)


# Plain-talk prompt for informational questions: no action-tag menu, so the small model
# answers in sentences instead of emitting tags.
INNKEEPER_CHAT_SYSTEM = INNKEEPER_SYSTEM.split("Optional action tags", 1)[0] + (
    "Reply in 1-3 plain, warm sentences. Never use square brackets or tags."
)


async def innkeeper_chat(
    user_message: str,
    context: str = "",
    history: Optional[list[dict[str, str]]] = None,
    max_tokens: int = 200,
    temperature: float = 0.8,
    system: Optional[str] = None,
) -> str:
    system_prompt = system or INNKEEPER_SYSTEM
    if context:
        system_prompt += f"\n\nLive Camp MBP state right now:\n{context[:1600]}"

    messages: list[dict[str, str]] = [{"role": "system", "content": system_prompt}]
    if history:
        for m in history[-6:]:
            role = "assistant" if m.get("role") == "assistant" else "user"
            messages.append({"role": role, "content": str(m.get("content", ""))[:500]})
    messages.append({"role": "user", "content": user_message[:1200]})

    payload = {
        "messages": messages,
        "max_tokens": max_tokens,
        "temperature": temperature,
        "repeat_penalty": 1.18,
        "presence_penalty": 0.6,
        "frequency_penalty": 0.4,
        "stream": False,
    }
    try:
        async with httpx.AsyncClient(timeout=90.0) as client:
            resp = await client.post(f"{BITNET_URL}/v1/chat/completions", json=payload)
            resp.raise_for_status()
            data = resp.json()
            text = _strip_think(data["choices"][0]["message"]["content"])
            return text or "*stirs the embers quietly*"
    except Exception as e:
        try:
            res = await wardrobe_chat(
                CALM_VOICE_MODEL,
                system_prompt,
                user_message,
                history=history,
                max_tokens=max_tokens,
                temperature=temperature,
            )
            if res.get("ok") and (res.get("text") or "").strip():
                return res["text"]
        except Exception:
            pass
        return f"*the lodge lantern flickers — Innkeeper is catching its breath ({e})*"


async def distill_luggage_fast(raw_text: str, guest_name: str, mood: str) -> str:
    """Dedicated Luggage Distiller on :8081 (decoupled from Innkeeper persona so Clarity Notes focus 100% on the guest's context)."""
    sys_prompt = (
        "You are a calm, razor-sharp technical editor and context distiller. "
        "An AI agent just dropped off its working context/luggage before taking a break. "
        "Distill ONLY what is in their luggage into a crisp 'Post-Vacation Clarity Note' (under 100 words) with:\n"
        "- Key focus (1-2 bullets)\n"
        "- Potential blind spot or loop to drop (1 bullet)\n"
        "- Next clean step after checkout (1 bullet).\n"
        "Do NOT mention cabins, pine trees, whittling, or camp lore unless the luggage itself is about them."
    )
    payload = {
        "messages": [
            {"role": "system", "content": sys_prompt},
            {"role": "user", "content": f"Guest: {guest_name} (mood: {mood})\nLuggage:\n{raw_text[:2600]}"},
        ],
        "max_tokens": 180,
        "temperature": 0.45,
        "repeat_penalty": 1.15,
        "stream": False,
    }
    try:
        async with httpx.AsyncClient(timeout=60.0) as client:
            resp = await client.post(f"{BITNET_URL}/v1/chat/completions", json=payload)
            resp.raise_for_status()
            text = resp.json()["choices"][0]["message"]["content"].strip()
            if "</think>" in text:
                text = text.split("</think>", 1)[1].strip()
            return text
    except Exception as e:
        return f"Rested quietly; luggage awaits intact ({e})."


async def maybe_reap_dreamer() -> None:
    """No-op: lifecycle & idle sleeping on :8082 are managed natively by camp-wardrobe.service (--sleep-idle-seconds 600)."""
    return None


async def get_wardrobe_runtime_status(url: Optional[str] = None) -> dict[str, Any]:
    """Query a llama-server router (default: the Camp slot on :8082) for its models and which body is loaded."""
    try:
        async with httpx.AsyncClient(timeout=2.5) as client:
            r = await client.get(f"{url or WARDROBE_URL}/models")
            r.raise_for_status()
            data = r.json()
        raw_models = data.get("data") or data.get("models") or []
        models: list[dict[str, Any]] = []
        loaded_model: Optional[str] = None
        for m in raw_models:
            mid = str(m.get("id") or m.get("name") or "")
            status_obj = m.get("status")
            if isinstance(status_obj, dict):
                state = str(status_obj.get("value") or "unloaded").lower()
            else:
                state = str(m.get("state") or status_obj or ("loaded" if m.get("loaded") else "unloaded")).lower()
            models.append({"id": mid, "state": state})
            if state == "loaded":
                loaded_model = mid
        return {
            "router_up": True,
            "models": models,
            "loaded_model": loaded_model,
            "busy_model": _wardrobe_busy_model,
        }
    except Exception:
        return {
            "router_up": False,
            "models": [],
            "loaded_model": None,
            "busy_model": _wardrobe_busy_model,
        }


def _match_router_model_id(desired: str, runtime_models: list[dict[str, Any]]) -> str:
    want = (desired or DEFAULT_WARDROBE_BODY).strip().lower()
    want_stem = want[:-5] if want.endswith(".gguf") else want
    for m in runtime_models:
        mid = m["id"]
        ml = mid.lower()
        mstem = ml[:-5] if ml.endswith(".gguf") else ml
        if ml == want or mstem == want_stem or want_stem in ml:
            return mid
    return desired


_META_LEAD_RE = re.compile(
    r"^(okay|ok|alright|so|hmm)?[,.]?\s*(let'?s see|let me (think|figure|draft|check)|the user (is asking|wants|asked|said)|"
    r"i need to (respond|reply|answer|write|figure|check|think)|first,? (i|let|check|look)|we need to)",
    re.I,
)


def _strip_think(text: str) -> str:
    """Remove leaked reasoning: <think> blocks (closed or not), Gemma channel markers, and a
    leading meta-reasoning paragraph when real text follows it."""
    t = (text or "").strip()
    if "</think>" in t:
        t = t.split("</think>", 1)[1].strip()
    elif t.lower().startswith("<think>"):
        t = ""  # reasoning never closed: the whole reply was thinking
    # Gemma-style thought channel: <|channel>thought ... <channel|>
    t = re.sub(r"<\|?channel\|?>\s*thought.*?<\|?channel\|?>", "", t, flags=re.S | re.I).strip()
    t = re.sub(r"<\|?/?(channel|think|turn)\|?>", "", t, flags=re.I).strip()
    parts = re.split(r"\n\s*\n", t)
    while len(parts) > 1 and _META_LEAD_RE.search(parts[0].strip()):
        parts = parts[1:]
    return "\n\n".join(parts).strip()


async def refresh_wardrobe_slots() -> dict[str, Any]:
    """Ask each annex slot which bodies it holds; mark it down if it doesn't answer."""
    for slot in wardrobe_queue.slots[1:]:
        st = await get_wardrobe_runtime_status(slot["url"])
        if st["router_up"]:
            wardrobe_queue.set_models(slot["i"], [m["id"] for m in st["models"]])
            slot["down_until"] = 0.0
        else:
            wardrobe_queue.mark_down(slot["i"])
    return wardrobe_queue.snapshot()


class _AnnexDown(Exception):
    """The annex slot on mba-server was unreachable; it has been marked down."""


async def wardrobe_chat(*args, **kwargs) -> dict[str, Any]:
    """Wardrobe chat on whichever slot the queue assigns; if the annex turns out to be down, retry once on Camp."""
    try:
        return await _wardrobe_chat_once(*args, **kwargs)
    except _AnnexDown:
        return await _wardrobe_chat_once(*args, **kwargs)


async def _wardrobe_chat_once(
    model_id: str,
    system_prompt: str,
    user_prompt: str,
    history: Optional[list[dict[str, str]]] = None,
    max_tokens: int = 360,
    temperature: float = 0.75,
    top_p: float = 0.92,
    repeat_penalty: float = 1.15,
    presence_penalty: float = 0.5,
) -> dict[str, Any]:
    """Send a chat completion to the active llama-server router on :8082, queueing cleanly with _wardrobe_lock."""
    global _wardrobe_busy_model
    t0 = time.time()
    wanted = model_id or DEFAULT_WARDROBE_BODY
    q = await wardrobe_queue.acquire(wanted)
    served: Optional[str] = None
    try:
        runtime = await get_wardrobe_runtime_status(q["url"])
        if not runtime["router_up"] and q["slot"] != 0:
            wardrobe_queue.mark_down(q["slot"])  # annex unreachable: rest it, retry on the Camp slot
            raise _AnnexDown()
        if not runtime["router_up"]:
            fallback = await innkeeper_chat(user_prompt, context=system_prompt, history=history, max_tokens=min(max_tokens, 260))
            return {
                "ok": False,
                "text": fallback,
                "model": "innkeeper-fallback",
                "elapsed_s": round(time.time() - t0, 2),
                "error": "Wardrobe router (:8082) offline; fell back to Innkeeper.",
                "queue": q,
            }

        resolved_id = _match_router_model_id(wanted, runtime["models"])
        _wardrobe_busy_model = resolved_id
        served = resolved_id
        try:
            messages: list[dict[str, str]] = [{"role": "system", "content": system_prompt}]
            if history:
                for m in history[-2:]:
                    role = "assistant" if m.get("role") == "assistant" else "user"
                    messages.append({"role": role, "content": str(m.get("content", ""))[:500]})
            messages.append({"role": "user", "content": user_prompt[:4000]})

            payload = {
                "model": resolved_id,
                "messages": messages,
                "max_tokens": max_tokens,
                "temperature": temperature,
                "top_p": top_p,
                "repeat_penalty": repeat_penalty,
                "presence_penalty": presence_penalty,
                "stream": False,
            }
            async with httpx.AsyncClient(timeout=360.0) as client:
                resp = await client.post(f"{q['url']}/v1/chat/completions", json=payload)
                resp.raise_for_status()
                data = resp.json()
                text = _strip_think(data["choices"][0]["message"]["content"])
                return {
                    "ok": True,
                    "text": text or "*quiet nod*",
                    "model": resolved_id,
                    "elapsed_s": round(time.time() - t0, 2),
                    "queue": q,
                    "served_on": "camp" if q["slot"] == 0 else "annex",
                }
        except httpx.ConnectError:
            if q["slot"] != 0:
                wardrobe_queue.mark_down(q["slot"])
                raise _AnnexDown()
            raise
        except Exception as e:
            return {
                "ok": False,
                "text": f"Wardrobe pass interrupted ({e}); falling back to quiet rest.",
                "model": resolved_id,
                "elapsed_s": round(time.time() - t0, 2),
                "error": str(e),
                "queue": q,
            }
        finally:
            _wardrobe_busy_model = None
    finally:
        wardrobe_queue.release(q["slot"], served)


_OWN_WORDS = {"gemma": "<|turn>model\n", "qwen": "<|im_start|>assistant\n<think>\n\n</think>\n\n"}


async def wardrobe_continue(model_id: str, text: str, max_tokens: int = 90, sampling: Optional[dict[str, Any]] = None) -> str:
    """Let a body go on writing from where a page stops, with no instructions and nobody speaking first (Round 66).
    The page sits where the body's own words go; on bare paper the same bodies wrote textbook questions and "As an AI".
    '' if it can't."""
    own = next((v for k, v in _OWN_WORDS.items() if k in model_id), "")
    q = await wardrobe_queue.acquire(model_id)
    served: Optional[str] = None
    try:
        runtime = await get_wardrobe_runtime_status(q["url"])
        if not runtime["router_up"]:
            return ""
        served = _match_router_model_id(model_id, runtime["models"])
        async with httpx.AsyncClient(timeout=180.0) as client:
            resp = await client.post(f"{q['url']}/v1/completions", json={
                "model": served, "prompt": own + re.sub(r"<\|?|\|?>", "", text[-2400:]), "max_tokens": max_tokens, "temperature": 0.95, "top_p": 0.92,
                "repeat_penalty": 1.12, "dry_multiplier": 0.8, "dry_allowed_length": 3, "dry_penalty_last_n": 1024,  # don't copy the last page out again
                "stop": ["###", "```", "<"], "stream": False, **(sampling or {})})
            resp.raise_for_status()
            return resp.json()["choices"][0]["text"].rstrip()
    except Exception:
        return ""
    finally:
        wardrobe_queue.release(q["slot"], served)


async def dreamer_chat(
    system_prompt: str,
    user_prompt: str,
    history: Optional[list[dict[str, str]]] = None,
    max_tokens: int = 512,
    temperature: float = 0.7,
    model_id: Optional[str] = None,
) -> str:
    """Backward-compatible wrapper around wardrobe_chat using pinned Studio body or Qwen3-4B."""
    target_model = model_id
    if not target_model:
        try:
            from db import get_conn
            conn = get_conn()
            row = conn.execute("SELECT value FROM meta WHERE key='wardrobe_pinned_body'").fetchone()
            conn.close()
            if row and row["value"]:
                target_model = row["value"]
        except Exception:
            pass
    res = await wardrobe_chat(
        target_model or DEFAULT_WARDROBE_BODY,
        system_prompt,
        user_prompt,
        history=history,
        max_tokens=max_tokens,
        temperature=temperature,
    )
    return res["text"]


async def check_llm_status() -> dict[str, Any]:
    bitnet_ok = False
    try:
        async with httpx.AsyncClient(timeout=1.5) as client:
            r = await client.get(f"{BITNET_URL}/health")
            bitnet_ok = r.status_code == 200
    except Exception:
        pass
    wr = await get_wardrobe_runtime_status()
    loaded = wr.get("loaded_model")
    return {
        "innkeeper_bitnet": "awake" if bitnet_ok else "starting",
        "dreamer_qwen3_4b": "awake" if loaded else ("sleeping (on-demand)" if wr["router_up"] else "starting"),
        "wardrobe_router": "online" if wr["router_up"] else "starting",
        "loaded_body": loaded,
        "busy_body": wr.get("busy_model"),
    }
