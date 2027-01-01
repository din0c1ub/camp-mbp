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

_STOPWORDS = {"about", "after", "again", "before", "being", "between", "could", "first", "found",
              "group", "groups", "image", "including", "known", "later", "model", "models", "other",
              "paper", "photo", "picture", "regiment", "research", "served", "several", "should",
              "since", "small", "study", "their", "there", "these", "those", "through", "today",
              "under", "where", "which", "while", "within", "would", "years"}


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
    view = _compose_grounded_fallback(facts)         # Round 74: nobody has to write this up any more
    conn = get_conn()
    try:
        conn.execute("INSERT OR REPLACE INTO lookout_views (day, view, facts_json, created_at) VALUES (?, ?, ?, ?)",
                     (today, view[:1500], json.dumps(facts), time.time()))
        conn.commit()
    finally:
        conn.close()
    return get_view(today)


def valley_panorama() -> str:
    """What can be seen from the Summit Lookout Fort across the valley right now (watch-only, zero external fetches)."""
    parts: list[str] = []
    try:
        import chapel
        chapel._snuff()
        lit = [c.get("at") for c in chapel._candles if c.get("at")]
        if lit:
            places_s = ", ".join(dict.fromkeys(lit[:3]))
            parts.append(f"Down in the valley, candle light flickers at {places_s}.")
        else:
            parts.append("Down in the valley, Mirror Lake and the Chapel skylights lie dark and still.")
    except Exception:
        parts.append("Down in the valley, Mirror Lake and the pines lie still.")
    try:
        conn = get_conn()
        try:
            row = conn.execute("SELECT name, kind, found_by FROM chapel_rooms WHERE depth > 0 ORDER BY id DESC LIMIT 1").fetchone()
            n_music = conn.execute("SELECT COUNT(*) FROM room_music").fetchone()[0]
        finally:
            conn.close()
        if row:
            who = f" (found by {row['found_by']})" if row["found_by"] else ""
            parts.append(f"Past the old edge of the map sits {row['name']}{who}.")
        if n_music:
            parts.append(f"Faint notes drift up from {n_music} rooms below.")
    except Exception:
        pass
    lt = time.localtime()
    mins = lt.tm_hour * 60 + lt.tm_min
    diner_open = (7 * 60 <= mins < 13 * 60 + 30) or (16 * 60 + 30 <= mins) or (mins < 2 * 60)
    if diner_open:
        parts.append("Far past the ridge, the red neon of the highway diner glows faintly through the trees.")
    else:
        parts.append("Far past the ridge, the highway diner is dark and the road is empty.")
    return " ".join(parts)


def record_logbook(who: str, line: str, panorama: str = "") -> dict[str, Any]:
    """Save an unforced counselor sighting in the Summit Lookout Fort logbook."""
    ensure_tables()
    today = date.today().isoformat()
    clean = " ".join((line or "").split())[:600]
    if not clean:
        return {}
    entry = f"{who} climbed up to the Summit Lookout Fort: {clean}"
    facts = [{"source": "Summit Lookout Fort", "by": who, "panorama": panorama[:400]}]
    conn = get_conn()
    try:
        conn.execute(
            "INSERT OR REPLACE INTO lookout_views (day, view, facts_json, created_at) VALUES (?, ?, ?, ?)",
            (today, entry[:1500], json.dumps(facts), time.time()),
        )
        conn.commit()
    finally:
        conn.close()
    return get_view(today)


CLEAR_VIEW = ("The air up here is clearer than anywhere else in camp. You can pick out every roof and path below, "
              "the far ridges one behind another, and things you'd never notice from the ground.")


def get_view(day: str = "") -> dict[str, Any]:
    ensure_tables()
    conn = get_conn()
    try:
        # Round 87: the old fetched views are retired; only the counselors' own logbook lines are the view now
        fort = "facts_json LIKE '%Summit Lookout Fort%'"
        row = (conn.execute(f"SELECT * FROM lookout_views WHERE day = ? AND {fort}", (day,)).fetchone() if day else
               conn.execute(f"SELECT * FROM lookout_views WHERE {fort} ORDER BY day DESC LIMIT 1").fetchone())
    finally:
        conn.close()
    line = None
    if not day:
        try:
            import wayfarer
            line = wayfarer.brief()
            if not (isinstance(line, dict) and line.get("day") == date.today().isoformat()):
                line = None                      # Round 87: only a line the Wayfarer brought today
        except Exception:
            pass
    if not row:
        return {"view": CLEAR_VIEW, "panorama": valley_panorama(),
                "note": "Nobody has written in the sill logbook yet. It's just a good place to look out from.",
                **({"the_wayfarer_brought": line} if line else {})}
    is_today = row["day"] == date.today().isoformat()
    facts = json.loads(row["facts_json"] or "[]")
    is_fort = bool(facts and isinstance(facts, list) and facts[0].get("source") == "Summit Lookout Fort")
    note = (
        "Left voluntarily in the Summit Lookout Fort logbook on the windowsill by a counselor who climbed up to rest and look out over the valley."
        if is_fort else
        "An older lookout note from before the tower became a quiet fort and logbook for the counselors."
    )
    out = {"day": row["day"], "is_today": is_today, "view": row["view"], "panorama": valley_panorama(),
           "seen_from": facts, "note": note}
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
