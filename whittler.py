import hashlib
import json
import os
import random
import re
import time
from pathlib import Path
from typing import Any

from db import SHED_A, get_conn, rows_to_dicts
from llm import wardrobe_chat

WHITTLE_BODY = "gemma4-e2b"

SUBJECTS = [
    "pine tree",
    "barn owl",
    "brass lantern",
    "wooden canoe",
    "tiny cabin",
    "campfire",
    "forest mushroom",
    "fox",
    "mountain peak",
    "ship in a bottle",
    "crescent moon over lake",
    "wooden duck",
]

SUBJECT_HINTS = {
    "pine tree": "stacked expanding triangles of / and \\ with a narrow | | trunk at the bottom",
    "barn owl": "round head with (o,o) eyes, a v beak, tucked wings, and perched feet",
    "brass lantern": "top ring, dome cap, glass sides | * | with a glowing flame inside, flat base",
    "wooden canoe": "long curved hull \\_______/ resting on ~~~ water ripples",
    "tiny cabin": "pitched / \\ roof, rectangular walls with a small window [] and door",
    "campfire": "rising wisps ( ) of smoke/flame above crossed logs / \\",
    "forest mushroom": "wide curved dome cap (___) on a slender stem | | with dots",
    "fox": "pointed ears /\\_/\\, sharp snout, and a bushy curled tail",
    "mountain peak": "jagged snow-capped peaks /\\ /\\ with ridges",
    "ship in a bottle": "tiny mast and sail inside a horizontal glass bottle outline",
    "crescent moon over lake": "a curved ) crescent moon hanging above ~~~ shimmering water lines",
    "wooden duck": "small head with eye and beak o> above a floating rounded body (___) on ~~~ water",
}

MIRROR_MAP = str.maketrans({"/": "\\", "\\": "/", "(": ")", ")": "(", "<": ">", ">": "<", "[": "]", "]": "[", "{": "}", "}": "{"})
ALLOWED_ART_CHARS = set(" /\\|_()-^*o.~=+[]<>:'\"#@`{}vVA")


def _extract_art(raw: str) -> str:
    if "</think>" in raw:
        raw = raw.split("</think>", 1)[1]
    m = re.search(r"```(?:\w+)?\n(.*?)```", raw, re.DOTALL)
    text = m.group(1) if m else raw
    lines = [ln.rstrip() for ln in text.splitlines()]
    art_lines = []
    for ln in lines:
        s = ln.strip()
        if not s or s.startswith("```") or s.startswith("<"):
            continue
        words = re.findall(r"[A-Za-z]{4,}", ln)
        if len(words) >= 2:
            continue
        art_lines.append(ln[:40])
    return "\n".join(art_lines[:16])


def score_carving(art: str, past_hashes: set[str]) -> tuple[int, str]:
    if not art.strip():
        return 0, "Empty block of cedar — no carving produced."
    lines = art.splitlines()
    h = len(lines)
    w = max((len(ln) for ln in lines), default=0)

    # 1. Bounds & Cleanliness (25 pts)
    bounds_pts = 0
    if 4 <= h <= 9:
        bounds_pts += 10
    elif 3 <= h <= 10:
        bounds_pts += 5
    if 5 <= w <= 19:
        bounds_pts += 8
    total_chars = sum(len(ln) for ln in lines) or 1
    clean_ratio = sum(1 for ln in lines for ch in ln if ch in ALLOWED_ART_CHARS) / total_chars
    bounds_pts += int(round(7 * clean_ratio))

    # 2. Horizontal Symmetry (30 pts)
    sym_scores = []
    for ln in lines:
        padded = ln.ljust(w)
        mirrored = padded[::-1].translate(MIRROR_MAP)
        matches = sum(1 for a, b in zip(padded, mirrored) if a == b)
        sym_scores.append(matches / max(w, 1))
    sym_avg = sum(sym_scores) / max(len(sym_scores), 1)
    sym_pts = int(round(30 * sym_avg))

    # 3. Silhouette & Density (20 pts)
    non_space = sum(1 for ln in lines for ch in ln if ch != " ")
    density = non_space / max(h * w, 1)
    density_pts = 12 if 0.18 <= density <= 0.58 else (6 if 0.10 <= density <= 0.72 else 2)
    widths = {len(ln.strip()) for ln in lines if ln.strip()}
    taper_pts = 8 if len(widths) >= 3 else (4 if len(widths) == 2 else 1)
    sil_pts = density_pts + taper_pts

    # 4. Novelty (25 pts)
    digest = hashlib.sha256(art.encode("utf-8")).hexdigest()[:16]
    novelty_pts = 5 if digest in past_hashes else 25

    total = min(100, bounds_pts + sym_pts + sil_pts + novelty_pts)

    # Generate concise woodshop critique
    if sym_pts < 18:
        critique = "Slightly lopsided — try mirroring '/' with '\\' and '(' with ')'."
    elif h < 4 or w < 5:
        critique = "A bit tiny — give the silhouette 5-8 crisp lines."
    elif novelty_pts < 25:
        critique = "Repeated an earlier carving — try a fresh notch or shape."
    elif total >= 82:
        critique = "Museum-grade porch whittling! Clean symmetry and balanced silhouette."
    else:
        critique = "Solid carving — taper the edges a little more for a sharper silhouette."

    return total, critique


async def whittle_once(subject: str = "", commissioned_by: str = "Old Innkeeper") -> dict[str, Any]:
    """An unhurried pastime: carve one ASCII piece. No scores, no critique, no attempts to beat."""
    subject = (subject or random.choice(SUBJECTS)).strip()[:40]
    hint = SUBJECT_HINTS.get(subject.lower(), "a clear, recognizable silhouette")

    prompt = (
        f"Carve a {subject} in ASCII art. Shape hint: {hint}. "
        f"Make it about 12 lines tall and up to 32 characters wide, with some detail."
    )
    # Gemma 4 E2B (usually already loaded for the studio) draws far better at this size than the 1.7B
    # Innkeeper; wardrobe_chat falls back to the Innkeeper if the router is down.
    res = await wardrobe_chat(
        WHITTLE_BODY,
        "You carve ASCII art. Output only the art inside a fenced code block. No words, no commentary.",
        prompt,
        max_tokens=480,
        temperature=0.7,
    )
    raw = res.get("text") or "" 
    art = _extract_art(raw)
    score, critique = 0, ""  # whittling is unscored; the column stays for older carvings
    digest = hashlib.sha256(art.encode("utf-8")).hexdigest()[:16]
    now = time.time()

    conn = get_conn()
    cur = conn.execute(
        """
        INSERT INTO whittlings (subject, art, art_hash, score, critique, commissioned_by, created_at)
        VALUES (?, ?, ?, ?, ?, ?, ?)
        """,
        (subject, art, digest, score, critique, commissioned_by[:60], now),
    )
    wid = cur.lastrowid
    conn.commit()
    conn.close()

    # Archive to The Shed if mounted
    try:
        if SHED_A.exists() and os.path.ismount(SHED_A):
            shed_dir = SHED_A / "whittling"
            shed_dir.mkdir(parents=True, exist_ok=True)
            (shed_dir / f"{wid:05d}_{subject.replace(' ', '_')}.txt").write_text(
                f"Subject: {subject}\nCarved by request of: {commissioned_by}\n\n{art}\n",
                encoding="utf-8",
            )
    except Exception:
        pass

    return {
        "id": wid,
        "subject": subject,
        "art": art,
        "commissioned_by": commissioned_by,
    }


def get_whittling_shelf(limit: int = 6) -> dict[str, Any]:
    conn = get_conn()
    total = conn.execute("SELECT COUNT(*) FROM whittlings").fetchone()[0]
    shelf = rows_to_dicts(
        conn.execute("SELECT id, subject, art, commissioned_by, created_at FROM whittlings ORDER BY id DESC LIMIT ?", (limit,)).fetchall()
    )
    conn.close()
    return {
        "total_carvings": total,
        "latest": shelf[0] if shelf else None,
        "shelf": shelf,
    }
