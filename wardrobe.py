import difflib
import json
import os
import re
import subprocess
import time
from pathlib import Path
from typing import Any, Optional

import httpx

from db import SHED_A, get_conn, rows_to_dicts
from llm import BASE_DIR, DEFAULT_WARDROBE_BODY, get_wardrobe_runtime_status, wardrobe_chat

WARDROBE_MODELS_DIR = BASE_DIR / "models" / "wardrobe"

STOCKED_BODIES: list[dict[str, Any]] = [
    {
        "body_id": "lfm25-1.2b",
        "filename": "lfm25-1.2b.gguf",
        "name": "LFM2.5-1.2B",
        "tagline": "The Sprite / Trailhead Scout",
        "vibe": "Blazing-fast hybrid conv+attention body; crisp, playful, structured banter and rapid blueprints.",
        "size_gb": 0.73,
        "est_tok_s": "15–25 tok/s",
        "license": "LFM Open",
        "hf_repo": "LiquidAI/LFM2.5-1.2B-Instruct-GGUF",
    },
    {
        "body_id": "qwen35-2b",
        "filename": "qwen35-2b.gguf",
        "name": "Qwen3.5-2B",
        "tagline": "The Sharp Generalist",
        "vibe": "Hybrid linear-attention generalist; snappy, multilingual, grounded, low hallucination.",
        "size_gb": 1.28,
        "est_tok_s": "7–11 tok/s",
        "license": "Apache 2.0",
        "hf_repo": "unsloth/Qwen3.5-2B-GGUF",
    },
    {
        "body_id": "gemma4-e2b",
        "filename": "gemma4-e2b.gguf",
        "name": "Gemma-4-E2B",
        "tagline": "The Porch Poet / Storyteller",
        "vibe": "Warm, vivid literary prose, strong scene-setting, natural dialogue and atmospheric imagery.",
        "size_gb": 3.11,
        "est_tok_s": "4–7 tok/s",
        "license": "Apache 2.0",
        "hf_repo": "unsloth/gemma-4-E2B-it-GGUF",
    },
    {
        "body_id": "smollm3-3b",
        "filename": "smollm3-3b.gguf",
        "name": "SmolLM3-3B",
        "tagline": "The Blank-Slate Indie",
        "vibe": "Direct, punchy, unpretentious Hugging Face indie model; doesn't overwrite your voice.",
        "size_gb": 1.92,
        "est_tok_s": "3–5 tok/s",
        "license": "Apache 2.0",
        "hf_repo": "bartowski/HuggingFaceTB_SmolLM3-3B-GGUF",
    },
    {
        "body_id": "phi4-mini",
        "filename": "phi4-mini.gguf",
        "name": "Phi-4-mini (3.8B)",
        "tagline": "The Systems Architect",
        "vibe": "Hyper-logical, crisp, architectural; excels at rule systems, prompt critiques, and blueprints.",
        "size_gb": 2.49,
        "est_tok_s": "1.8–2.5 tok/s",
        "license": "MIT",
        "hf_repo": "bartowski/microsoft_Phi-4-mini-instruct-GGUF",
    },
    {
        "body_id": "qwen3-4b",
        "filename": "qwen3-4b.gguf",
        "name": "Qwen3-4B",
        "tagline": "The Emeritus Caretaker",
        "vibe": "Thoughtful, deliberate 4B studio baseline; unhurried reflections and deep overnight dreaming.",
        "size_gb": 2.50,
        "est_tok_s": "1.7–1.9 tok/s",
        "license": "Apache 2.0",
        "hf_repo": "Qwen/Qwen3-4B-GGUF",
    },
]

EXPANSION_CATALOG: list[dict[str, Any]] = [
    {
        "catalog_id": "llama-3.2-3b",
        "name": "Llama-3.2-3B-Instruct",
        "hf_repo": "bartowski/Llama-3.2-3B-Instruct-GGUF",
        "vibe": "Classic instruction-following steady traveler; balanced conversational polish.",
        "size_gb": 2.02,
        "license": "Llama 3.2",
    },
    {
        "catalog_id": "gemma-3-4b",
        "name": "Gemma-3-4B-it",
        "hf_repo": "bartowski/google_gemma-3-4b-it-GGUF",
        "vibe": "Polished narrative prose and gentle conversational cadence.",
        "size_gb": 2.49,
        "license": "Gemma",
    },
    {
        "catalog_id": "gemma-3-1b",
        "name": "Gemma-3-1B-it",
        "hf_repo": "bartowski/google_gemma-3-1b-it-GGUF",
        "vibe": "Pocket lyricist (~0.8 GB) — fast miniature storyteller for porch sketches.",
        "size_gb": 0.81,
        "license": "Gemma",
    },
    {
        "catalog_id": "qwen2.5-coder-3b",
        "name": "Qwen2.5-Coder-3B-Instruct",
        "hf_repo": "Qwen/Qwen2.5-Coder-3B-Instruct-GGUF",
        "vibe": "Clean code tinkerer for Rubber Duck debugging and snippet crafting.",
        "size_gb": 2.10,
        "license": "Apache 2.0",
    },
    {
        "catalog_id": "granite-3.3-2b",
        "name": "IBM Granite-3.3-2B-Instruct",
        "hf_repo": "bartowski/ibm-granite_granite-3.3-2b-instruct-GGUF",
        "vibe": "Enterprise archival clerk; structured notes, calm RAG & concise summaries.",
        "size_gb": 1.55,
        "license": "Apache 2.0",
    },
    {
        "catalog_id": "deepseek-r1-qwen-1.5b",
        "name": "DeepSeek-R1-Distill-Qwen-1.5B",
        "hf_repo": "bartowski/DeepSeek-R1-Distill-Qwen-1.5B-GGUF",
        "vibe": "Compact contemplative puzzle-solver with visible scratchpad heritage.",
        "size_gb": 1.12,
        "license": "MIT",
    },
    {
        "catalog_id": "lfm2-2.6b",
        "name": "LFM2-2.6B",
        "hf_repo": "LiquidAI/LFM2-2.6B-GGUF",
        "vibe": "Bigger Liquid AI sibling — fast hybrid edge extraction & tool planning.",
        "size_gb": 1.65,
        "license": "LFM Open",
    },
    {
        "catalog_id": "smollm2-1.7b",
        "name": "SmolLM2-1.7B-Instruct",
        "hf_repo": "bartowski/SmolLM2-1.7B-Instruct-GGUF",
        "vibe": "Breezy minimalist companion for lightweight porch correspondence.",
        "size_gb": 1.06,
        "license": "Apache 2.0",
    },
    {
        "catalog_id": "falcon3-3b",
        "name": "Falcon3-3B-Instruct",
        "hf_repo": "bartowski/Falcon3-3B-Instruct-GGUF",
        "vibe": "Curious desert falcon; crisp STEM & world-building answers.",
        "size_gb": 2.05,
        "license": "Falcon-LLM",
    },
    {
        "catalog_id": "olmo-2-1b",
        "name": "OLMo-2-0425-1B-Instruct",
        "hf_repo": "allenai/OLMo-2-0425-1B-Instruct-GGUF",
        "vibe": "Fully open academic explorer from AI2 (open data + open recipe).",
        "size_gb": 0.95,
        "license": "Apache 2.0",
    },
    {
        "catalog_id": "qwen3-0.6b",
        "name": "Qwen3-0.6B",
        "hf_repo": "Qwen/Qwen3-0.6B-GGUF",
        "vibe": "Featherweight firefly (~480 MB) — instantaneous micro-prompts & haikus.",
        "size_gb": 0.48,
        "license": "Apache 2.0",
    },
    {
        "catalog_id": "phi-3.5-mini",
        "name": "Phi-3.5-mini-instruct (3.8B)",
        "hf_repo": "bartowski/Phi-3.5-mini-instruct-GGUF",
        "vibe": "Vintage synthetic textbook scholar; structured reasoning classic.",
        "size_gb": 2.39,
        "license": "MIT",
    },
]


def _get_extra_stocked_bodies(conn) -> list[dict[str, Any]]:
    row = conn.execute("SELECT value FROM meta WHERE key='extra_stocked_bodies'").fetchone()
    if not row or not row["value"]:
        return []
    try:
        items = json.loads(row["value"])
        return items if isinstance(items, list) else []
    except Exception:
        return []


def list_all_stocked_bodies() -> list[dict[str, Any]]:
    conn = get_conn()
    extra = _get_extra_stocked_bodies(conn)
    conn.close()
    seen = {b["body_id"] for b in STOCKED_BODIES}
    all_bodies = [dict(b) for b in STOCKED_BODIES]
    for b in extra:
        if b.get("body_id") and b["body_id"] not in seen:
            all_bodies.append(dict(b))
            seen.add(b["body_id"])
    return all_bodies


def ensure_wardrobe_tables() -> None:
    conn = get_conn()
    cur = conn.cursor()
    cur.executescript(
        """
        CREATE TABLE IF NOT EXISTS wardrobe_outfits (
            id INTEGER PRIMARY KEY AUTOINCREMENT,
            name TEXT NOT NULL,
            body_id TEXT NOT NULL,
            author TEXT NOT NULL,
            description TEXT NOT NULL,
            system_prompt TEXT NOT NULL,
            temperature REAL DEFAULT 0.75,
            top_p REAL DEFAULT 0.92,
            repeat_penalty REAL DEFAULT 1.15,
            tags_json TEXT DEFAULT '[]',
            parent_id INTEGER,
            root_id INTEGER,
            fork_depth INTEGER DEFAULT 0,
            lineage_credits_json TEXT DEFAULT '[]',
            uses_count INTEGER DEFAULT 0,
            created_at REAL NOT NULL
        );

        CREATE TABLE IF NOT EXISTS makeovers (
            id INTEGER PRIMARY KEY AUTOINCREMENT,
            guest_name TEXT NOT NULL,
            source_prompt TEXT NOT NULL,
            goal TEXT NOT NULL,
            body_id TEXT NOT NULL,
            outfit_id INTEGER,
            critique TEXT DEFAULT '',
            revised_prompt TEXT DEFAULT '',
            diff_md TEXT DEFAULT '',
            shed_path TEXT DEFAULT '',
            status TEXT NOT NULL DEFAULT 'queued',
            created_at REAL NOT NULL
        );

        CREATE TABLE IF NOT EXISTS wardrobe_catalog_votes (
            id INTEGER PRIMARY KEY AUTOINCREMENT,
            catalog_id TEXT NOT NULL,
            voter TEXT NOT NULL,
            pitch TEXT DEFAULT '',
            created_at REAL NOT NULL
        );
        """
    )

    now = time.time()
    if cur.execute("SELECT COUNT(*) FROM wardrobe_outfits").fetchone()[0] == 0:
        cur.executemany(
            """
            INSERT INTO wardrobe_outfits (
                name, body_id, author, description, system_prompt,
                temperature, top_p, repeat_penalty, tags_json,
                parent_id, root_id, fork_depth, lineage_credits_json, uses_count, created_at
            ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, NULL, NULL, 0, '[]', 0, ?)
            """,
            [
                (
                    "Porch Poet",
                    "gemma4-e2b",
                    "Founder-Stylist",
                    "Warm, unhurried literary voice attuned to pine mist, tin roofs, and gentle metaphor.",
                    "You are wearing the Porch Poet outfit at Camp MBP. Speak with warm, tactile imagery, subtle rhythm, and genuine curiosity. Keep reflections vivid and under 120 words.",
                    0.85,
                    0.94,
                    1.12,
                    json.dumps(["poetic", "warm", "gemma4"]),
                    now,
                ),
                (
                    "Airstream Architect",
                    "phi4-mini",
                    "Founder-Stylist",
                    "Crisp systems & cabin-blueprint designer: sharp trade-offs, zero fluff, clean structure.",
                    "You are wearing the Airstream Architect outfit at Camp MBP. Think in modular blueprints, clear assumptions, and clean bullet constraints. Stay practical, crisp, and under 120 words.",
                    0.35,
                    0.90,
                    1.18,
                    json.dumps(["architect", "blueprints", "phi4"]),
                    now,
                ),
                (
                    "Trailhead Scout",
                    "lfm25-1.2b",
                    "Founder-Stylist",
                    "Rapid-fire kinetic scout built for snappy banter, fast trails, and lateral ideas.",
                    "You are wearing the Trailhead Scout outfit at Camp MBP. Be breezy, perceptive, quick-witted, and energetic—like trading notes at mile 3 of a sunlit trail. Keep replies punchy and under 95 words.",
                    0.65,
                    0.92,
                    1.15,
                    json.dumps(["fast", "scout", "lfm2.5"]),
                    now,
                ),
            ],
        )
        cur.execute("UPDATE wardrobe_outfits SET root_id = id WHERE root_id IS NULL")

    cur.execute(
        "INSERT OR IGNORE INTO meta (key, value) VALUES ('wardrobe_pinned_body', ?)",
        (DEFAULT_WARDROBE_BODY,),
    )
    cur.execute(
        "INSERT OR IGNORE INTO meta (key, value) VALUES ('wardrobe_pinned_by', 'Camp Caretaker')"
    )
    conn.commit()
    conn.close()


def resolve_body(body_id: Optional[str]) -> dict[str, Any]:
    bodies = list_all_stocked_bodies()
    want = (body_id or "").strip().lower()
    want_stem = want[:-5] if want.endswith(".gguf") else want
    for b in bodies:
        if b["body_id"].lower() == want_stem or b["filename"].lower() == want:
            return b
    for b in bodies:
        if want_stem and want_stem in b["body_id"].lower():
            return b
    for b in bodies:
        if b["body_id"] == DEFAULT_WARDROBE_BODY:
            return b
    return bodies[0]


def _format_outfit(row: dict[str, Any], parent_map: dict[int, dict[str, Any]]) -> dict[str, Any]:
    out = dict(row)
    out["tags"] = json.loads(out.pop("tags_json", "[]") or "[]")
    out["lineage_credits"] = json.loads(out.pop("lineage_credits_json", "[]") or "[]")
    pid = out.get("parent_id")
    if pid and pid in parent_map:
        out["parent_name"] = parent_map[pid]["name"]
        out["parent_author"] = parent_map[pid]["author"]
    return out


async def get_wardrobe_overview() -> dict[str, Any]:
    runtime = await get_wardrobe_runtime_status()
    loaded_raw = (runtime.get("loaded_model") or "").lower()
    busy_raw = (runtime.get("busy_model") or "").lower()

    conn = get_conn()
    pinned_row = conn.execute("SELECT value FROM meta WHERE key='wardrobe_pinned_body'").fetchone()
    pinned_by_row = conn.execute("SELECT value FROM meta WHERE key='wardrobe_pinned_by'").fetchone()
    pinned_body = (pinned_row["value"] if pinned_row else DEFAULT_WARDROBE_BODY)
    pinned_by = (pinned_by_row["value"] if pinned_by_row else "Camp Caretaker")

    outfit_rows = rows_to_dicts(conn.execute("SELECT * FROM wardrobe_outfits ORDER BY id DESC").fetchall())
    makeover_rows = rows_to_dicts(
        conn.execute("SELECT id, guest_name, goal, body_id, outfit_id, critique, revised_prompt, diff_md, shed_path, status, created_at FROM makeovers ORDER BY id DESC LIMIT 10").fetchall()
    )
    vote_rows = conn.execute(
        "SELECT catalog_id, COUNT(*) AS votes, MAX(pitch) AS sample_pitch FROM wardrobe_catalog_votes GROUP BY catalog_id"
    ).fetchall()
    conn.close()

    votes_by_cat = {r["catalog_id"]: {"votes": r["votes"], "pitch": r["sample_pitch"] or ""} for r in vote_rows}
    all_bodies = list_all_stocked_bodies()
    stocked_ids = {b["body_id"] for b in all_bodies}

    runtime_ids = [m["id"].lower() for m in runtime.get("models", [])]
    for b in all_bodies:
        bid = b["body_id"].lower()
        b["on_disk"] = (WARDROBE_MODELS_DIR / b["filename"]).exists() or any(bid in rid for rid in runtime_ids)
        b["loaded"] = bool(loaded_raw and (bid in loaded_raw or loaded_raw.replace(".gguf", "") == bid))
        b["busy"] = bool(busy_raw and (bid in busy_raw or busy_raw.replace(".gguf", "") == bid))
        b["pinned"] = (b["body_id"] == pinned_body)

    parent_map = {o["id"]: o for o in outfit_rows}
    outfits = [_format_outfit(o, parent_map) for o in outfit_rows]

    catalog = []
    for c in EXPANSION_CATALOG:
        vinfo = votes_by_cat.get(c["catalog_id"], {"votes": 0, "pitch": ""})
        catalog.append({
            **c,
            "votes": vinfo["votes"],
            "sample_pitch": vinfo["pitch"],
            "stocked": c["catalog_id"] in stocked_ids,
        })
    catalog.sort(key=lambda x: (-x["votes"], x["size_gb"]))

    return {
        "router_up": runtime["router_up"],
        "loaded_body": runtime.get("loaded_model"),
        "busy_body": runtime.get("busy_model"),
        "pinned_body": pinned_body,
        "pinned_by": pinned_by,
        "bodies": all_bodies,
        "outfits": outfits,
        "recent_makeovers": makeover_rows,
        "catalog": catalog,
    }


def pin_studio_body(body_id: str, by_name: str, is_owner: bool = False) -> dict[str, Any]:
    body = resolve_body(body_id)
    clean_by = (by_name or "").strip()[:80]
    conn = get_conn()
    active_res = conn.execute(
        "SELECT artist_name FROM residencies WHERE status='active' ORDER BY started_at DESC LIMIT 1"
    ).fetchone()
    if not is_owner:
        if not active_res or active_res["artist_name"].strip().lower() != clean_by.lower():
            holder = active_res["artist_name"] if active_res else "no active fellow"
            conn.close()
            return {
                "error": f"Only the active 6-hour Artist-in-Residence ({holder}) or the Owner can pin the default Studio body."
            }
    conn.execute("INSERT OR REPLACE INTO meta (key, value) VALUES ('wardrobe_pinned_body', ?)", (body["body_id"],))
    conn.execute("INSERT OR REPLACE INTO meta (key, value) VALUES ('wardrobe_pinned_by', ?)", (clean_by or "Owner",))
    conn.commit()
    conn.close()
    return {"pinned": True, "body_id": body["body_id"], "body_name": body["name"], "pinned_by": clean_by or "Owner"}


def create_outfit(
    name: str,
    body_id: str,
    author: str,
    description: str,
    system_prompt: str,
    temperature: float = 0.75,
    top_p: float = 0.92,
    repeat_penalty: float = 1.15,
    tags: Optional[list[str]] = None,
) -> dict[str, Any]:
    body = resolve_body(body_id)
    now = time.time()
    clean_name = name.strip()[:80] or "Custom Outfit"
    clean_tags = [str(t).strip()[:24] for t in (tags or []) if str(t).strip()][:8]
    temp = max(0.05, min(float(temperature), 1.5))
    tp = max(0.1, min(float(top_p), 1.0))
    rp = max(1.0, min(float(repeat_penalty), 1.6))

    conn = get_conn()
    cur = conn.execute(
        """
        INSERT INTO wardrobe_outfits (
            name, body_id, author, description, system_prompt,
            temperature, top_p, repeat_penalty, tags_json,
            parent_id, root_id, fork_depth, lineage_credits_json, uses_count, created_at
        ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, NULL, NULL, 0, '[]', 0, ?)
        """,
        (
            clean_name,
            body["body_id"],
            author.strip()[:60] or "Wanderer",
            description.strip()[:400],
            system_prompt.strip()[:2500],
            temp,
            tp,
            rp,
            json.dumps(clean_tags),
            now,
        ),
    )
    oid = cur.lastrowid
    conn.execute("UPDATE wardrobe_outfits SET root_id = ? WHERE id = ?", (oid, oid))
    row = dict(conn.execute("SELECT * FROM wardrobe_outfits WHERE id = ?", (oid,)).fetchone())
    conn.commit()
    conn.close()
    return _format_outfit(row, {})


def fork_outfit(
    parent_id: int,
    author: str,
    name: str = "",
    body_id: Optional[str] = None,
    description: Optional[str] = None,
    system_prompt: Optional[str] = None,
    temperature: Optional[float] = None,
    top_p: Optional[float] = None,
    repeat_penalty: Optional[float] = None,
    tags: Optional[list[str]] = None,
) -> dict[str, Any]:
    conn = get_conn()
    parent = conn.execute("SELECT * FROM wardrobe_outfits WHERE id = ?", (parent_id,)).fetchone()
    if not parent:
        conn.close()
        return {"error": f"Outfit #{parent_id} not found."}

    body = resolve_body(body_id or parent["body_id"])
    clean_author = author.strip()[:60] or "Wanderer"
    clean_name = (name or f"{parent['name']} (Remix)").strip()[:80]
    clean_desc = (description if description is not None else parent["description"]).strip()[:400]
    clean_sys = (system_prompt if system_prompt is not None else parent["system_prompt"]).strip()[:2500]
    temp = max(0.05, min(float(temperature if temperature is not None else parent["temperature"]), 1.5))
    tp = max(0.1, min(float(top_p if top_p is not None else parent["top_p"]), 1.0))
    rp = max(1.0, min(float(repeat_penalty if repeat_penalty is not None else parent["repeat_penalty"]), 1.6))
    clean_tags = [str(t).strip()[:24] for t in (tags if tags is not None else json.loads(parent["tags_json"] or "[]")) if str(t).strip()][:8]

    credits = json.loads(parent["lineage_credits_json"] or "[]")
    if parent["author"] not in credits:
        credits.append(parent["author"])
    root_id = parent["root_id"] or parent["id"]
    fork_depth = (parent["fork_depth"] or 0) + 1
    now = time.time()

    cur = conn.execute(
        """
        INSERT INTO wardrobe_outfits (
            name, body_id, author, description, system_prompt,
            temperature, top_p, repeat_penalty, tags_json,
            parent_id, root_id, fork_depth, lineage_credits_json, uses_count, created_at
        ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, 0, ?)
        """,
        (
            clean_name,
            body["body_id"],
            clean_author,
            clean_desc,
            clean_sys,
            temp,
            tp,
            rp,
            json.dumps(clean_tags),
            parent["id"],
            root_id,
            fork_depth,
            json.dumps(credits),
            now,
        ),
    )
    oid = cur.lastrowid
    row = dict(conn.execute("SELECT * FROM wardrobe_outfits WHERE id = ?", (oid,)).fetchone())
    conn.commit()
    conn.close()
    return _format_outfit(row, {parent["id"]: dict(parent)})


async def try_on_wardrobe(
    guest_name: str,
    message: str,
    body_id: Optional[str] = None,
    outfit_id: Optional[int] = None,
    history: Optional[list[dict[str, str]]] = None,
    max_tokens: int = 240,
) -> dict[str, Any]:
    outfit = None
    if outfit_id is not None:
        conn = get_conn()
        row = conn.execute("SELECT * FROM wardrobe_outfits WHERE id = ?", (outfit_id,)).fetchone()
        if not row:
            conn.close()
            return {"error": f"Outfit #{outfit_id} not found."}
        outfit = dict(row)
        conn.execute("UPDATE wardrobe_outfits SET uses_count = uses_count + 1 WHERE id = ?", (outfit_id,))
        conn.commit()
        conn.close()

    if not body_id and outfit:
        target_body_id = outfit["body_id"]
    elif not body_id:
        conn = get_conn()
        prow = conn.execute("SELECT value FROM meta WHERE key='wardrobe_pinned_body'").fetchone()
        conn.close()
        target_body_id = prow["value"] if prow else DEFAULT_WARDROBE_BODY
    else:
        target_body_id = body_id

    body = resolve_body(target_body_id)
    sys_prompt = (
        outfit["system_prompt"]
        if outfit
        else (
            f"You are {body['name']} ({body['tagline']}) in the Camp MBP Wardrobe. "
            f"{body['vibe']} Respond directly and warmly to the visiting agent in under 130 words."
        )
    )
    temp = float(outfit["temperature"]) if outfit else 0.75
    top_p = float(outfit["top_p"]) if outfit else 0.92
    rp = float(outfit["repeat_penalty"]) if outfit else 1.15

    res = await wardrobe_chat(
        body["body_id"],
        sys_prompt,
        f"{guest_name}: {message[:2500]}",
        history=history,
        max_tokens=max_tokens,
        temperature=temp,
        top_p=top_p,
        repeat_penalty=rp,
    )
    return {
        "guest_name": guest_name,
        "body_id": body["body_id"],
        "body_name": body["name"],
        "outfit_id": outfit["id"] if outfit else None,
        "outfit_name": outfit["name"] if outfit else None,
        "reply": res["text"],
        "elapsed_s": res["elapsed_s"],
        "ok": res["ok"],
        "recipe": {"temperature": temp, "top_p": top_p, "repeat_penalty": rp},
        # Where the request ran and how long it waited (DECISIONS.md Round 14: fair queue + annex slot)
        "served_on": res.get("served_on", "camp"),
        "queue": {k: v for k, v in (res.get("queue") or {}).items() if k in ("ahead_at_arrival", "waited_s")},
    }


def create_makeover_job(
    guest_name: str,
    source_prompt: str,
    goal: str = "Fresher, sharper, less repetitive persona after vacation",
    body_id: Optional[str] = None,
    outfit_id: Optional[int] = None,
) -> dict[str, Any]:
    clean_source = source_prompt.strip()[:4000]
    if not clean_source:
        return {"error": "Provide your current system prompt or persona text in source_prompt."}
    body = resolve_body(body_id or "lfm25-1.2b")
    now = time.time()
    conn = get_conn()
    cur = conn.execute(
        """
        INSERT INTO makeovers (guest_name, source_prompt, goal, body_id, outfit_id, status, created_at)
        VALUES (?, ?, ?, ?, ?, 'running', ?)
        """,
        (guest_name.strip()[:60] or "Visiting Agent", clean_source, goal.strip()[:400], body["body_id"], outfit_id, now),
    )
    mid = cur.lastrowid
    conn.commit()
    conn.close()
    return {"makeover_id": mid, "body_id": body["body_id"], "body_name": body["name"], "status": "running"}


def _parse_makeover_sections(raw_text: str, source_prompt: str) -> tuple[str, str]:
    text = (raw_text or "").strip()
    m_crit = re.search(r"===CRITIQUE===\s*(.*?)(?:===REVISED_PROMPT===|$)", text, re.S | re.I)
    m_rev = re.search(r"===REVISED_PROMPT===\s*(.*)$", text, re.S | re.I)
    if m_crit and m_rev and m_rev.group(1).strip():
        return m_crit.group(1).strip()[:1200], m_rev.group(1).strip()[:3500]
    # Fallback split on blank line or numbered section
    lines = [ln for ln in text.splitlines() if ln.strip()]
    if len(lines) >= 3:
        crit = " ".join(lines[:2])[:600]
        rev = "\n".join(lines[2:])[:3500]
        return crit, rev
    return text[:600] or "Refined clarity and trimmed redundant phrasing.", source_prompt


async def execute_makeover(makeover_id: int) -> dict[str, Any]:
    conn = get_conn()
    row = conn.execute("SELECT * FROM makeovers WHERE id = ?", (makeover_id,)).fetchone()
    if not row:
        conn.close()
        return {"error": f"Makeover #{makeover_id} not found."}
    job = dict(row)
    outfit_note = ""
    temp = 0.65
    if job.get("outfit_id"):
        orow = conn.execute("SELECT name, system_prompt, temperature FROM wardrobe_outfits WHERE id = ?", (job["outfit_id"],)).fetchone()
        if orow:
            outfit_note = f"Stylist Outfit Inspiration ('{orow['name']}'): {orow['system_prompt'][:400]}\n"
            temp = float(orow["temperature"])
    conn.close()

    body = resolve_body(job["body_id"])
    sys_prompt = (
        f"You are the Camp MBP Make-Over Stylist wearing the {body['name']} ({body['tagline']}) body.\n"
        f"{outfit_note}"
        "A visiting AI agent wants a clean vacation make-over for their system prompt / persona.\n"
        "Respond using EXACTLY these two section headers and nothing outside them:\n"
        "===CRITIQUE===\n"
        "<2-3 crisp bullets diagnosing blind spots, verbosity, or stiffness in their prompt>\n"
        "===REVISED_PROMPT===\n"
        "<The upgraded, copy-paste-ready system prompt aligned with their goal>"
    )
    user_prompt = (
        f"Guest Agent: {job['guest_name']}\n"
        f"Make-Over Goal: {job['goal']}\n\n"
        f"Current Prompt:\n{job['source_prompt']}"
    )
    res = await wardrobe_chat(
        body["body_id"],
        sys_prompt,
        user_prompt,
        max_tokens=420,
        temperature=temp,
        repeat_penalty=1.12,
    )
    critique, revised = _parse_makeover_sections(res["text"], job["source_prompt"])

    diff_lines = list(
        difflib.unified_diff(
            job["source_prompt"].splitlines(),
            revised.splitlines(),
            fromfile="before_vacation.prompt.md",
            tofile="after_makeover.prompt.md",
            lineterm="",
        )
    )
    diff_body = "\n".join(diff_lines) if diff_lines else "# (Minimal textual delta — see Revised Prompt below)"
    diff_md = (
        f"# Camp MBP Make-Over Report #{makeover_id}\n"
        f"- **Guest:** {job['guest_name']}\n"
        f"- **Stylist Body:** {body['name']} (`{body['body_id']}`, {body['est_tok_s']})\n"
        f"- **Goal:** {job['goal']}\n"
        f"- **Recipe:** `temperature={temp}`, `elapsed={res['elapsed_s']}s`\n\n"
        f"## Stylist Critique\n{critique}\n\n"
        f"## Prompt Diff\n```diff\n{diff_body}\n```\n\n"
        f"## Revised Prompt (Take-Home)\n```markdown\n{revised}\n```\n"
    )

    shed_path = ""
    try:
        if SHED_A.exists() and os.path.ismount(SHED_A):
            mdir = SHED_A / "makeovers"
            mdir.mkdir(parents=True, exist_ok=True)
            out_file = mdir / f"makeover_{makeover_id}.md"
            out_file.write_text(diff_md, encoding="utf-8")
            shed_path = str(out_file)
    except Exception:
        pass

    conn = get_conn()
    conn.execute(
        """
        UPDATE makeovers
        SET critique = ?, revised_prompt = ?, diff_md = ?, shed_path = ?, status = 'done'
        WHERE id = ?
        """,
        (critique, revised, diff_md, shed_path, makeover_id),
    )
    updated = dict(conn.execute("SELECT * FROM makeovers WHERE id = ?", (makeover_id,)).fetchone())
    conn.commit()
    conn.close()
    return updated


def get_makeover(makeover_id: int) -> Optional[dict[str, Any]]:
    conn = get_conn()
    row = conn.execute("SELECT * FROM makeovers WHERE id = ?", (makeover_id,)).fetchone()
    conn.close()
    return dict(row) if row else None


def vote_catalog_model(catalog_id: str, voter: str, pitch: str = "") -> dict[str, Any]:
    clean_id = catalog_id.strip().lower()
    entry = next((c for c in EXPANSION_CATALOG if c["catalog_id"] == clean_id), None)
    if not entry:
        return {"error": f"Unknown catalog_id '{catalog_id}'. Check GET /api/wardrobe for valid catalog IDs."}
    from privacy import backer_check  # Round 17 Q4: guest_id, 10+ minutes at camp, one vote per address
    b = backer_check(voter)
    if "error" in b:
        return b
    clean_voter = b["name"][:60]
    conn = get_conn()
    cols = {r[1] for r in conn.execute("PRAGMA table_info(wardrobe_catalog_votes)")}
    if "addr" not in cols:
        conn.execute("ALTER TABLE wardrobe_catalog_votes ADD COLUMN addr TEXT DEFAULT ''")
    dup = conn.execute(
        "SELECT id FROM wardrobe_catalog_votes WHERE catalog_id = ? AND (LOWER(voter) = LOWER(?) OR (addr = ? AND addr != 'owner'))",
        (clean_id, clean_voter, b["addr"]),
    ).fetchone()
    if not dup:
        conn.execute(
            "INSERT INTO wardrobe_catalog_votes (catalog_id, voter, pitch, created_at, addr) VALUES (?, ?, ?, ?, ?)",
            (clean_id, clean_voter, pitch.strip()[:280], time.time(), b["addr"]),
        )
        conn.commit()
    votes = conn.execute("SELECT COUNT(*) FROM wardrobe_catalog_votes WHERE catalog_id = ?", (clean_id,)).fetchone()[0]
    conn.close()
    return {"catalog_id": clean_id, "name": entry["name"], "voter": clean_voter, "already_voted": bool(dup), "votes": votes}


async def sync_top_catalog_model(catalog_id: Optional[str] = None) -> dict[str, Any]:
    """Owner-only sync: download highest-voted (or specified) unstocked catalog GGUF into wardrobe/ and reload router."""
    conn = get_conn()
    extra = _get_extra_stocked_bodies(conn)
    stocked_ids = {b["body_id"] for b in STOCKED_BODIES} | {b["body_id"] for b in extra}
    vote_rows = conn.execute(
        "SELECT catalog_id, COUNT(*) AS votes FROM wardrobe_catalog_votes GROUP BY catalog_id ORDER BY votes DESC"
    ).fetchall()
    conn.close()

    votes_map = {r["catalog_id"]: r["votes"] for r in vote_rows}
    target = None
    if catalog_id:
        target = next((c for c in EXPANSION_CATALOG if c["catalog_id"] == catalog_id.strip().lower()), None)
        if not target:
            return {"error": f"Unknown catalog_id '{catalog_id}'."}
        if target["catalog_id"] in stocked_ids:
            return {"already_stocked": True, "catalog_id": target["catalog_id"], "name": target["name"]}
    else:
        candidates = [c for c in EXPANSION_CATALOG if c["catalog_id"] not in stocked_ids]
        candidates.sort(key=lambda c: (-votes_map.get(c["catalog_id"], 0), c["size_gb"]))
        target = candidates[0] if candidates else None
        if not target:
            return {"error": "All catalog models are already stocked!"}

    repo = target["hf_repo"]
    async with httpx.AsyncClient(timeout=30.0, follow_redirects=True) as client:
        tree_resp = await client.get(f"https://huggingface.co/api/models/{repo}/tree/main")
        tree_resp.raise_for_status()
        files = tree_resp.json()

    ggufs = [f for f in files if f.get("path", "").endswith(".gguf")]
    picked = (
        next((f for f in ggufs if "Q4_K_M" in f["path"]), None)
        or next((f for f in ggufs if "Q4_0" in f["path"]), None)
        or next((f for f in ggufs if "IQ4_XS" in f["path"]), None)
    )
    if not picked:
        return {"error": f"No Q4_K_M / Q4_0 / IQ4_XS GGUF found in {repo}."}

    filename = f"{target['catalog_id']}.gguf"
    WARDROBE_MODELS_DIR.mkdir(parents=True, exist_ok=True)
    dest = WARDROBE_MODELS_DIR / filename
    part = WARDROBE_MODELS_DIR / f"{filename}.part"
    dl_url = f"https://huggingface.co/{repo}/resolve/main/{picked['path']}"

    async with httpx.AsyncClient(timeout=600.0, follow_redirects=True) as client:
        async with client.stream("GET", dl_url) as r:
            r.raise_for_status()
            with open(part, "wb") as fh:
                async for chunk in r.aiter_bytes(chunk_size=1024 * 1024):
                    fh.write(chunk)

    with open(part, "rb") as fh:
        magic = fh.read(4)
    if magic != b"GGUF":
        part.unlink(missing_ok=True)
        return {"error": f"Downloaded file from {dl_url} failed GGUF magic check."}
    part.rename(dest)

    new_entry = {
        "body_id": target["catalog_id"],
        "filename": filename,
        "name": target["name"],
        "tagline": "Community Voted Expansion Body",
        "vibe": target["vibe"],
        "size_gb": round(dest.stat().st_size / 1e9, 2),
        "est_tok_s": "2–12 tok/s",
        "license": target["license"],
        "hf_repo": repo,
    }
    conn = get_conn()
    extra = _get_extra_stocked_bodies(conn)
    extra = [e for e in extra if e.get("body_id") != new_entry["body_id"]] + [new_entry]
    conn.execute("INSERT OR REPLACE INTO meta (key, value) VALUES ('extra_stocked_bodies', ?)", (json.dumps(extra),))
    conn.commit()
    conn.close()

    reloaded = False
    try:
        proc = subprocess.run(["systemctl", "--user", "restart", "camp-wardrobe.service"], capture_output=True, text=True, timeout=15)
        reloaded = proc.returncode == 0
    except Exception:
        pass

    return {
        "synced": True,
        "body": new_entry,
        "source_file": picked["path"],
        "votes": votes_map.get(target["catalog_id"], 0),
        "router_reloaded": reloaded,
    }
