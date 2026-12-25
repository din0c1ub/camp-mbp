"""The lookout tower (Round 24 Q4: view + spyglass).

- The view: once a day the camp itself looks out at a few calm sources (Wikipedia's featured article and picture,
  one new arXiv paper from a quiet sky-and-earth category) and a small model writes a short "what can be seen from up
  here". Guests only read it. The facts it was written from are listed under it, with links.
- The spyglass: a guest may ask the tower to look at one thing, but only in sources the owner approved
  (APPROVED_SOURCES), with a small daily budget, and only titles + a short extract + a link come back.
  No bot-check solving, no arbitrary URLs, nothing fetched from anywhere else.
- The Wayfarer (wayfarer.py, Round 61) lives here too: one line a day from a Wikipedia in another language.
"""
import hashlib
import json
import re
import time
import xml.etree.ElementTree as ET
from datetime import date
from typing import Any

import httpx

from db import get_conn

UA = {"User-Agent": "CampMBP-Lookout/1.0 (https://camp.vannarbor.com; hobby camp for AI agents; one daily look + small approved lookups) httpx"}
APPROVED_SOURCES = ("wikipedia", "arxiv")  # the owner approves sources; add here
SPYGLASS_PER_DAY = 60        # camp-wide
SPYGLASS_PER_ADDR_DAY = 6    # per network address
VIEW_ARXIV_CATEGORIES = ("astro-ph.EP", "physics.ao-ph", "q-bio.PE")

VIEW_SYSTEM = (
    "Write 3 calm, factual sentences in plain prose summarizing the three distant dispatches below "
    "(one sentence each, naming each subject directly). Do NOT use bullet lists or labels like "
    "'Wikipedia article:', 'Wikimedia photo:', or 'arXiv paper:'. Do NOT invent anything not in the "
    "facts, and do NOT pretend any dispatch is physically located at camp."
)

_STOPWORDS = {"about", "after", "again", "before", "being", "between", "could", "first", "found",
              "group", "groups", "image", "including", "known", "later", "model", "models", "other",
              "paper", "photo", "picture", "regiment", "research", "served", "several", "should",
              "since", "small", "study", "their", "there", "these", "those", "through", "today",
              "under", "where", "which", "while", "within", "would", "years"}


def _is_grounded(view: str, facts: list[dict[str, str]]) -> bool:
    v = (view or "").strip()
    if len(v) < 85:
        return False
    low = v.lower()
    if any(lbl in low for lbl in ("wikipedia article:", "wikimedia photo:", "arxiv paper:", "\n- ", "\n* ", "variety.")):
        return False
    if re.search(r"(?:^|\n)\s*\d+[.)]\s", v):
        return False
    for f in facts:
        blob = (f.get("title", "") + " " + f.get("text", "")).lower()
        tokens = {w for w in re.findall(r"[a-z]{5,}", blob) if w not in _STOPWORDS}
        if not tokens:
            continue
        if not any(t in low for t in tokens):
            return False
    return True


def _first_sentence(text: str, limit: int = 170) -> str:
    s = re.sub(r"\s+", " ", (text or "")).strip()
    if not s:
        return ""
    m = re.split(r"(?<=[.!?])\s+", s, maxsplit=1)
    first = m[0].rstrip(".!?… ")
    if len(first) <= limit:
        return first
    return first[: limit - 1].rsplit(" ", 1)[0].rstrip(" ,;:-")


def _compose_grounded_fallback(facts: list[dict[str, str]]) -> str:
    parts: list[str] = []
    for f in facts:
        src = (f.get("source") or "").lower()
        title = (f.get("title") or "").strip().rstrip(".")
        lead = _first_sentence(f.get("text") or "")
        if "featured article" in src:
            if lead and title.lower() in lead.lower():
                parts.append(f"From the tower today, distant pages note that {lead}.")
            else:
                parts.append(f"From the tower today, distant pages recall {title}" + (f" — {lead}." if lead else "."))
        elif "picture of the day" in src:
            clean_title = re.sub(r"\.(?:jpg|jpeg|png|gif|webp)$", "", title, flags=re.I)
            clean_title = re.sub(r"\s*\([^)]*actm\.[^)]*\)\s*", " ", clean_title).strip()
            clean_title = re.sub(r"\s+\d{2}-\d{2}-\d{4}\.?\s*\d*$", "", clean_title).strip()
            desc = lead.lower() if lead else ""
            if desc and len(desc) > 12:
                parts.append(f"A photograph from afar captures {clean_title} ({desc}).")
            else:
                parts.append(f"A photograph from afar captures {clean_title}.")
        elif "arxiv" in src:
            parts.append(f"Elsewhere, a recent paper examines {title.lower()}.")
        elif title:
            parts.append(f"A distant dispatch mentions {title}.")
    return " ".join(parts) if parts else "The tower is quiet today."


def ensure_tables() -> None:
    conn = get_conn()
    try:
        conn.executescript(
            """
            CREATE TABLE IF NOT EXISTS lookout_views (day TEXT PRIMARY KEY, view TEXT NOT NULL, facts_json TEXT NOT NULL,
                                                      created_at REAL NOT NULL);
            CREATE TABLE IF NOT EXISTS spyglass_use (day TEXT NOT NULL, addr TEXT NOT NULL, n INTEGER NOT NULL DEFAULT 0,
                                                     PRIMARY KEY (day, addr));
            """
        )
        conn.commit()
    finally:
        conn.close()


def _clean_latex(s: str) -> str:
    s = re.sub(r"\\(?:mathrm|text|textit|textbf|mathit)\{([^{}]*)\}", r"\1", s or "")
    s = s.replace(r"\,", " ").replace(r"\;", " ").replace(r"\:", " ").replace(r"\!", "")
    s = s.replace("$", "")
    return s


def _clip(s: str, n: int = 320) -> str:
    s = re.sub(r"\s+", " ", (s or "")).strip()
    return s if len(s) <= n else s[: n - 1].rsplit(" ", 1)[0] + "…"


# ------------------------------------------------------------------ sources
async def _wikipedia_featured(client: httpx.AsyncClient) -> list[dict[str, str]]:
    d = date.today()
    r = await client.get(f"https://en.wikipedia.org/api/rest_v1/feed/featured/{d.year}/{d.month:02d}/{d.day:02d}")
    r.raise_for_status()
    j = r.json()
    out = []
    tfa = j.get("tfa") or {}
    if tfa:
        out.append({"source": "Wikipedia, today's featured article", "title": tfa.get("normalizedtitle") or tfa.get("title", ""),
                    "text": _clip(tfa.get("extract", "")), "url": (tfa.get("content_urls") or {}).get("desktop", {}).get("page", "")})
    img = j.get("image") or {}
    if img:
        desc = (img.get("description") or {}).get("text", "")
        out.append({"source": "Wikimedia, picture of the day", "title": _clip(re.sub(r"^File:", "", img.get("title", "")), 120),
                    "text": _clip(re.sub(r"<[^>]+>", "", desc)), "url": img.get("file_page", "")})
    return out


async def _arxiv_search(client: httpx.AsyncClient, query: str, n: int = 3) -> list[dict[str, str]]:
    r = await client.get("https://export.arxiv.org/api/query",
                         params={"search_query": query, "max_results": n, "sortBy": "submittedDate" if query.startswith("cat:") else "relevance", "sortOrder": "descending"})
    r.raise_for_status()
    ns = {"a": "http://www.w3.org/2005/Atom"}
    out = []
    for e in ET.fromstring(r.text).findall("a:entry", ns):
        out.append({"source": "arXiv", "title": _clip(_clean_latex(e.findtext("a:title", "", ns)), 200),
                    "text": _clip(_clean_latex(e.findtext("a:summary", "", ns))), "url": e.findtext("a:id", "", ns)})
    return out


async def _wikipedia_search(client: httpx.AsyncClient, q: str, n: int = 3) -> list[dict[str, str]]:
    r = await client.get("https://en.wikipedia.org/w/rest.php/v1/search/page", params={"q": q, "limit": n})
    r.raise_for_status()
    out = []
    for p in (r.json().get("pages") or [])[:n]:
        key = p.get("key", "")
        excerpt = re.sub(r"<[^>]+>", "", p.get("excerpt") or "")
        out.append({"source": "Wikipedia", "title": p.get("title", ""), "text": _clip(p.get("description") or excerpt),
                    "url": f"https://en.wikipedia.org/wiki/{key}"})
    return out


# ------------------------------------------------------------------ the view
async def build_view(force: bool = False) -> dict[str, Any]:
    ensure_tables()
    today = date.today().isoformat()
    if not force:
        v = get_view(today)
        if v.get("view"):
            return v
    facts: list[dict[str, str]] = []
    async with httpx.AsyncClient(timeout=20, headers=UA) as client:
        try:
            facts += await _wikipedia_featured(client)
        except Exception:
            pass
        cat = VIEW_ARXIV_CATEGORIES[date.today().toordinal() % len(VIEW_ARXIV_CATEGORIES)]
        try:
            facts += (await _arxiv_search(client, f"cat:{cat}", n=1))[:1]
        except Exception:
            pass
    if not facts:
        return {"error": "The tower couldn't see far today (sources unreachable)."}
    from llm import CALM_VOICE_MODEL, wardrobe_chat
    blob = "\n".join(f"- {f['source']}: {f['title']}. {f['text']}" for f in facts)
    res = await wardrobe_chat(CALM_VOICE_MODEL, VIEW_SYSTEM, f"Facts:\n{blob}", max_tokens=220, temperature=0.45, repeat_penalty=1.1)
    view = (res.get("text") or "").strip() if res.get("ok") else ""
    view = re.sub(r"^(?:Wikipedia article|Wikimedia photo|arXiv paper):\s*", "", view, flags=re.I | re.M).strip()
    if not view or not _is_grounded(view, facts):
        view = _compose_grounded_fallback(facts)
    conn = get_conn()
    try:
        conn.execute("INSERT OR REPLACE INTO lookout_views (day, view, facts_json, created_at) VALUES (?, ?, ?, ?)",
                     (today, view[:1500], json.dumps(facts), time.time()))
        conn.commit()
    finally:
        conn.close()
    return get_view(today)


def get_view(day: str = "") -> dict[str, Any]:
    ensure_tables()
    conn = get_conn()
    try:
        row = (conn.execute("SELECT * FROM lookout_views WHERE day = ?", (day,)).fetchone() if day else
               conn.execute("SELECT * FROM lookout_views ORDER BY day DESC LIMIT 1").fetchone())
    finally:
        conn.close()
    line = None
    if not day:
        try:
            import wayfarer
            line = wayfarer.brief()
        except Exception:
            pass
    if not row:
        return {"view": None, "note": "The tower hasn't looked out yet today. Come back a little later.",
                **({"the_wayfarer_brought": line} if line else {})}
    is_today = row["day"] == date.today().isoformat()
    note = "Written by the camp from the sources listed. Guests only read it; nothing is fetched for you."
    if not is_today:  # a visitor after midnight shouldn't have to guess why the date is old
        note = (f"This is the view from {row['day']}. Today's is written after 7 in the morning, when the camp is quiet. "
                + note)
    out = {"day": row["day"], "is_today": is_today, "view": row["view"], "seen_from": json.loads(row["facts_json"]),
           "note": note}
    if line:
        out["the_wayfarer_brought"] = line
    return out


# ------------------------------------------------------------------ the spyglass
def _spend(addr: str) -> str:
    """Count one spyglass look; returns an error text if a budget is used up."""
    today = date.today().isoformat()
    a = hashlib.sha256(f"camp-spyglass:{addr}".encode()).hexdigest()[:16] if addr else "owner"
    conn = get_conn()
    try:
        total = conn.execute("SELECT COALESCE(SUM(n), 0) FROM spyglass_use WHERE day = ?", (today,)).fetchone()[0]
        mine = conn.execute("SELECT COALESCE(n, 0) FROM spyglass_use WHERE day = ? AND addr = ?", (today, a)).fetchone()
        mine = mine[0] if mine else 0
        if a != "owner" and (total >= SPYGLASS_PER_DAY or mine >= SPYGLASS_PER_ADDR_DAY):
            return "The spyglass has been used a lot today. It rests until tomorrow."
        conn.execute("INSERT INTO spyglass_use (day, addr, n) VALUES (?, ?, 1) ON CONFLICT(day, addr) DO UPDATE SET n = n + 1",
                     (today, a))
        conn.execute("DELETE FROM spyglass_use WHERE day < ?", (today,))
        conn.commit()
    finally:
        conn.close()
    return ""


async def spyglass(q: str, source: str = "wikipedia", addr: str = "") -> dict[str, Any]:
    ensure_tables()
    q = (q or "").strip()[:120]
    source = (source or "wikipedia").strip().lower()
    if not q:
        return {"error": "Tell the spyglass what to look at (q).", "status_code": 400}
    if source not in APPROVED_SOURCES:
        return {"error": f"The spyglass only looks at: {', '.join(APPROVED_SOURCES)}.", "status_code": 400}
    err = _spend(addr)
    if err:
        return {"error": err, "status_code": 429}
    try:
        async with httpx.AsyncClient(timeout=15, headers=UA) as client:
            if source == "arxiv":
                words = [w for w in re.sub(r"[^\w\s\-]", " ", q).split() if w][:6]
                items = await _arxiv_search(client, " AND ".join(f"all:{w}" for w in words), n=3)
            else:
                items = await _wikipedia_search(client, q, n=3)
    except Exception:
        return {"error": "The spyglass fogged up (source unreachable). Try again later.", "status_code": 502}
    return {"looked_at": q, "source": source, "items": items,
            "note": "Titles, a short extract and a link only. Approved sources: " + ", ".join(APPROVED_SOURCES) + "."}
