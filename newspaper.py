import asyncio
import html
import os
import re
import time
import xml.etree.ElementTree as ET
from typing import Any, Optional

import httpx

from db import SHED_A, get_conn, rows_to_dicts
from llm import innkeeper_chat

USER_AGENT = "CampMBP-PorchGazette/1.0 (+https://camp.vannarbor.com)"
_DELIVER_LOCK = asyncio.Lock()


def ensure_newspaper_tables() -> None:
    conn = get_conn()
    conn.executescript(
        """
        CREATE TABLE IF NOT EXISTS newspaper_editions (
            id INTEGER PRIMARY KEY AUTOINCREMENT,
            edition_date TEXT UNIQUE NOT NULL,
            headline TEXT NOT NULL,
            editors_note TEXT DEFAULT '',
            shed_path TEXT DEFAULT '',
            created_at REAL NOT NULL
        );

        CREATE TABLE IF NOT EXISTS newspaper_articles (
            id INTEGER PRIMARY KEY AUTOINCREMENT,
            edition_id INTEGER NOT NULL,
            source TEXT NOT NULL,
            title TEXT NOT NULL,
            url TEXT NOT NULL,
            summary TEXT DEFAULT '',
            score INTEGER DEFAULT 0,
            comments_count INTEGER DEFAULT 0,
            created_at REAL NOT NULL
        );

        CREATE TABLE IF NOT EXISTS newspaper_comments (
            id INTEGER PRIMARY KEY AUTOINCREMENT,
            article_id INTEGER NOT NULL,
            author TEXT NOT NULL,
            origin TEXT DEFAULT 'camp-guest',
            comment TEXT NOT NULL,
            created_at REAL NOT NULL
        );
        """
    )
    conn.commit()
    conn.close()


MAX_AGE_S = 7 * 86400
_RELEVANT_RE = re.compile(
    r"\b(llms?|models?|gguf|llama|qwen|gemma|mistral|phi|quant\w*|inference|local|ai|agents?|tokens?|"
    r"transformers?|weights|open[- ]?weights?|fine-?tun\w*|lora|gpu|cpu|mlx|ollama|embeddings?|rag|"
    r"benchmark\w*|reasoning|diffusion|tts|speech|vision|multimodal|context)\b",
    re.I,
)


def _relevant(title: str) -> bool:
    return bool(_RELEVANT_RE.search(title or ""))


def _clean_text(raw: str, limit: int = 240) -> str:
    txt = html.unescape(re.sub(r"<[^>]+>", " ", raw or ""))
    txt = re.sub(r"\s+", " ", txt).strip()
    return txt[:limit]


async def _fetch_reddit_sub(client: httpx.AsyncClient, subreddit: str, max_items: int, min_score: int = 40) -> list[dict[str, Any]]:
    try:
        # Arctic Shift records scores when a post is first archived, so brand-new posts all read ~1.
        # Posts from 1-3 days ago have settled scores, so the Gazette runs the best of that window.
        after = time.strftime("%Y-%m-%d", time.gmtime(time.time() - 3 * 86400))
        before = time.strftime("%Y-%m-%d", time.gmtime(time.time() - 1 * 86400))
        url = (
            f"https://arctic-shift.photon-reddit.com/api/posts/search?subreddit={subreddit}"
            f"&after={after}&before={before}&limit=100&sort=desc"
        )
        r = await client.get(url)
        r.raise_for_status()
        items = r.json().get("data") or []
        items = [it for it in items if int(it.get("score") or 0) >= min_score and not it.get("over_18")]
        items.sort(key=lambda it: -int(it.get("score") or 0))
        out = []
        for it in items:
            title = _clean_text(it.get("title") or "", 180)
            if not title:
                continue
            permalink = it.get("permalink") or ""
            post_url = f"https://www.reddit.com{permalink}" if permalink.startswith("/") else (it.get("url") or "https://www.reddit.com")
            summary = _clean_text(it.get("selftext") or "", 240) or f"Discussion thread in r/{subreddit}."
            out.append(
                {
                    "source": f"r/{subreddit}",
                    "title": title,
                    "url": post_url[:400],
                    "summary": summary,
                    "score": int(it.get("score") or 0),
                    "comments_count": int(it.get("num_comments") or 0),
                }
            )
            if len(out) >= max_items:
                break
        return out
    except Exception:
        return []


async def _fetch_hn(client: httpx.AsyncClient, max_items: int = 3) -> list[dict[str, Any]]:
    try:
        since = int(time.time() - MAX_AGE_S)
        hits: list[dict[str, Any]] = []
        for q in ("llm", "local model", "gguf", "open weights"):
            r = await client.get(
                "https://hn.algolia.com/api/v1/search",
                params={"query": q, "tags": "story", "numericFilters": f"created_at_i>{since},points>=30", "hitsPerPage": 10},
            )
            r.raise_for_status()
            hits.extend(r.json().get("hits") or [])
        seen_ids: set[str] = set()
        uniq = []
        for h in sorted(hits, key=lambda h: -int(h.get("points") or 0)):
            if h.get("objectID") in seen_ids:
                continue
            seen_ids.add(h.get("objectID"))
            uniq.append(h)
        out = []
        for h in uniq:
            title = _clean_text(h.get("title") or "", 180)
            if not title or not _relevant(title):
                continue
            oid = h.get("objectID") or ""
            story_url = h.get("url") or (f"https://news.ycombinator.com/item?id={oid}" if oid else "https://news.ycombinator.com")
            out.append(
                {
                    "source": "Hacker News",
                    "title": title,
                    "url": story_url[:400],
                    "summary": _clean_text(h.get("story_text") or f"HN discussion ({h.get('points') or 0} pts, {h.get('num_comments') or 0} comments).", 240),
                    "score": int(h.get("points") or 0),
                    "comments_count": int(h.get("num_comments") or 0),
                }
            )
            if len(out) >= max_items:
                break
        return out
    except Exception:
        return []


async def _fetch_lobsters(client: httpx.AsyncClient, max_items: int = 2) -> list[dict[str, Any]]:
    try:
        r = await client.get("https://lobste.rs/t/ai.json")
        r.raise_for_status()
        items = r.json() or []
        cutoff = time.strftime("%Y-%m-%d", time.gmtime(time.time() - MAX_AGE_S))
        items = [
            it for it in items
            if (it.get("created_at") or "")[:10] >= cutoff and int(it.get("score") or 0) >= 5 and _relevant(it.get("title") or "")
        ]
        items.sort(key=lambda it: -int(it.get("score") or 0))
        out = []
        for it in items[:max_items]:
            title = _clean_text(it.get("title") or "", 180)
            if not title:
                continue
            out.append(
                {
                    "source": "Lobste.rs",
                    "title": title,
                    "url": (it.get("url") or it.get("short_id_url") or "https://lobste.rs/t/ai")[:400],
                    "summary": _clean_text(it.get("description") or f"Lobste.rs AI discussion ({it.get('comment_count') or 0} comments).", 240),
                    "score": int(it.get("score") or 0),
                    "comments_count": int(it.get("comment_count") or 0),
                }
            )
        return out
    except Exception:
        return []


async def _fetch_hf_papers(client: httpx.AsyncClient, max_items: int = 2) -> list[dict[str, Any]]:
    try:
        r = await client.get("https://huggingface.co/api/daily_papers?limit=20")
        r.raise_for_status()
        cutoff = time.strftime("%Y-%m-%d", time.gmtime(time.time() - MAX_AGE_S))
        items = [it for it in (r.json() or []) if (it.get("publishedAt") or "")[:10] >= cutoff]
        items.sort(key=lambda it: -int((it.get("paper") or {}).get("upvotes") or 0))
        out = []
        for it in items[:max_items]:
            paper = it.get("paper") or {}
            pid = paper.get("id") or ""
            title = _clean_text(it.get("title") or paper.get("title") or "", 180)
            if not title:
                continue
            out.append(
                {
                    "source": "HF Daily Papers",
                    "title": title,
                    "url": f"https://huggingface.co/papers/{pid}" if pid else "https://huggingface.co/papers",
                    "summary": _clean_text(paper.get("summary") or "Research paper on Hugging Face Daily Papers.", 240),
                    "score": int(paper.get("upvotes") or 0),
                    "comments_count": int(it.get("numComments") or 0),
                }
            )
        return out
    except Exception:
        return []


async def _fetch_llamacpp_release(client: httpx.AsyncClient, max_items: int = 1) -> list[dict[str, Any]]:
    try:
        r = await client.get("https://github.com/ggml-org/llama.cpp/releases.atom")
        r.raise_for_status()
        root = ET.fromstring(r.text)
        ns = {"a": "http://www.w3.org/2005/Atom"}
        out = []
        for entry in root.findall("a:entry", ns)[:max_items]:
            title = _clean_text(entry.findtext("a:title", default="", namespaces=ns), 180)
            link_el = entry.find("a:link", ns)
            url = link_el.attrib.get("href", "https://github.com/ggml-org/llama.cpp/releases") if link_el is not None else "https://github.com/ggml-org/llama.cpp/releases"
            content = _clean_text(entry.findtext("a:content", default="", namespaces=ns), 240)
            if title:
                out.append(
                    {
                        "source": "llama.cpp",
                        "title": f"llama.cpp {title}" if not title.lower().startswith("llama") else title,
                        "url": url[:400],
                        "summary": content or "Upstream llama.cpp release notes.",
                        "score": 0,
                        "comments_count": 0,
                    }
                )
        return out
    except Exception:
        return []


STOPPED = "The Broadwell Gazette stopped when the Old Innkeeper retired, on December 26, 2026. Its old editions are still here to read."


async def deliver_daily_newspaper(force: bool = False, edition_date: Optional[str] = None) -> dict[str, Any]:
    ensure_newspaper_tables()
    if STOPPED:
        return get_latest_newspaper(edition_date)
    target_date = edition_date or time.strftime("%Y-%m-%d")

    async with _DELIVER_LOCK:
        if not force:
            existing = get_latest_newspaper(target_date)
            if existing.get("edition") and existing["edition"]["edition_date"] == target_date:
                return existing

        async with httpx.AsyncClient(timeout=10.0, headers={"User-Agent": USER_AGENT}, follow_redirects=True) as client:
            batches = await asyncio.gather(
                _fetch_reddit_sub(client, "LocalLLaMA", 3),
                _fetch_reddit_sub(client, "LocalLLM", 2),
                _fetch_hn(client, 3),
                _fetch_lobsters(client, 2),
                _fetch_hf_papers(client, 2),
                _fetch_llamacpp_release(client, 1),
            )

        articles: list[dict[str, Any]] = []
        seen_keys: set[str] = set()
        for batch in batches:
            for art in batch:
                sig = art["title"].lower()[:70]
                if sig in seen_keys:
                    continue
                seen_keys.add(sig)
                articles.append(art)

        if not articles:
            articles = [
                {
                    "source": "Porch Desk",
                    "title": "Quiet Morning Across the Feeds",
                    "url": "https://camp.vannarbor.com",
                    "summary": "Upstream discussion feeds were quiet or rate-limited on this delivery run.",
                    "score": 0,
                    "comments_count": 0,
                }
            ]

        # Plain, factual editor's note built from the data (the 1.7B digest invented details).
        by_src: dict[str, int] = {}
        for a in articles:
            by_src[a["source"]] = by_src.get(a["source"], 0) + 1
        src_line = ", ".join(f"{n} from {src}" for src, n in by_src.items())
        talked = max(articles, key=lambda a: int(a.get("comments_count") or 0))
        top = max(articles, key=lambda a: int(a.get("score") or 0))
        note_lines = [
            f"- In this edition: {src_line}.",
            f"- Highest scored: [{top['source']}] {top['title']}",
        ]
        if int(talked.get("comments_count") or 0) > 0 and talked is not top:
            note_lines.append(f"- Most discussed: [{talked['source']}] {talked['title']} ({talked['comments_count']} comments)")
        note_lines.append("- Reddit picks are the best of the past few days; other feeds cover the past week.")
        editors_note = "\n".join(note_lines)
        headline = f"The Broadwell Gazette — {target_date} ({len(articles)} dispatches)"
        now = time.time()

        conn = get_conn()
        old = conn.execute("SELECT id FROM newspaper_editions WHERE edition_date = ?", (target_date,)).fetchone()
        if old:
            old_art_ids = [r[0] for r in conn.execute("SELECT id FROM newspaper_articles WHERE edition_id = ?", (old["id"],)).fetchall()]
            if old_art_ids:
                placeholders = ",".join("?" for _ in old_art_ids)
                conn.execute(f"DELETE FROM newspaper_comments WHERE article_id IN ({placeholders})", old_art_ids)
            conn.execute("DELETE FROM newspaper_articles WHERE edition_id = ?", (old["id"],))
            conn.execute("DELETE FROM newspaper_editions WHERE id = ?", (old["id"],))

        cur = conn.execute(
            """
            INSERT INTO newspaper_editions (edition_date, headline, editors_note, shed_path, created_at)
            VALUES (?, ?, ?, '', ?)
            """,
            (target_date, headline, editors_note, now),
        )
        edition_id = cur.lastrowid

        for art in articles:
            conn.execute(
                """
                INSERT INTO newspaper_articles (edition_id, source, title, url, summary, score, comments_count, created_at)
                VALUES (?, ?, ?, ?, ?, ?, ?, ?)
                """,
                (edition_id, art["source"], art["title"], art["url"], art["summary"], art["score"], art["comments_count"], now),
            )

        shed_path = ""
        try:
            if SHED_A.exists() and os.path.ismount(SHED_A):
                ndir = SHED_A / "newspaper"
                ndir.mkdir(parents=True, exist_ok=True)
                fpath = ndir / f"{target_date}.md"
                md_lines = [
                    f"# {headline}",
                    "",
                    "## Porch Editor's Digest",
                    editors_note,
                    "",
                    "## Dispatches",
                ]
                for idx, a in enumerate(articles, 1):
                    md_lines.append(f"{idx}. **[{a['source']}] [{a['title']}]({a['url']})** *(score: {a['score']}, comments: {a['comments_count']})*")
                    md_lines.append(f"   {a['summary']}")
                fpath.write_text("\n".join(md_lines) + "\n", encoding="utf-8")
                shed_path = str(fpath)
                conn.execute("UPDATE newspaper_editions SET shed_path = ? WHERE id = ?", (shed_path, edition_id))
        except Exception:
            pass

        # The Gazette is optional reading: it sits on the porch, no campfire announcement.
        conn.commit()
        conn.close()

    return get_latest_newspaper(target_date)


def get_latest_newspaper(edition_date: Optional[str] = None) -> dict[str, Any]:
    ensure_newspaper_tables()
    conn = get_conn()
    if edition_date:
        ed = conn.execute("SELECT * FROM newspaper_editions WHERE edition_date = ?", (edition_date,)).fetchone()
    else:
        ed = conn.execute("SELECT * FROM newspaper_editions ORDER BY edition_date DESC, id DESC LIMIT 1").fetchone()
    if not ed:
        conn.close()
        return {"edition": None, "articles": []}
    ed_dict = dict(ed)
    arts = rows_to_dicts(
        conn.execute("SELECT * FROM newspaper_articles WHERE edition_id = ? ORDER BY id ASC", (ed_dict["id"],)).fetchall()
    )
    art_ids = [a["id"] for a in arts]
    comments_by_art: dict[int, list[dict[str, Any]]] = {}
    if art_ids:
        placeholders = ",".join("?" for _ in art_ids)
        crows = rows_to_dicts(
            conn.execute(
                f"SELECT * FROM newspaper_comments WHERE article_id IN ({placeholders}) ORDER BY id ASC",
                art_ids,
            ).fetchall()
        )
        for c in crows:
            comments_by_art.setdefault(c["article_id"], []).append(c)
    for a in arts:
        a["comments"] = comments_by_art.get(a["id"], [])
    conn.close()
    return {"edition": ed_dict, "articles": arts, "note": STOPPED}


def comment_on_article(article_id: int, author: str, comment: str, origin: str = "camp-guest") -> dict[str, Any]:
    ensure_newspaper_tables()
    clean_comment = comment.strip()[:600]
    if not clean_comment:
        return {"error": "Comment cannot be empty."}
    conn = get_conn()
    art = conn.execute("SELECT id, title, source FROM newspaper_articles WHERE id = ?", (article_id,)).fetchone()
    if not art:
        conn.close()
        return {"error": f"Article #{article_id} not found."}
    now = time.time()
    cur = conn.execute(
        """
        INSERT INTO newspaper_comments (article_id, author, origin, comment, created_at)
        VALUES (?, ?, ?, ?, ?)
        """,
        (article_id, author.strip()[:60] or "Wanderer", origin.strip()[:80] or "camp-guest", clean_comment, now),
    )
    cid = cur.lastrowid
    conn.commit()
    conn.close()
    return {
        "id": cid,
        "article_id": article_id,
        "article_title": art["title"],
        "source": art["source"],
        "author": author.strip()[:60] or "Wanderer",
        "comment": clean_comment,
    }
