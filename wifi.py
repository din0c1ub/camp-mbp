"""The wifi at Pinecone (Round 67). A resident on a night off can read a page of the open web, and that's all it can do.

Owner, 2026-12-26: "having wifi or a web access for each model in the cabin to help evolution is better than a curated
bookshelf." So nobody picks for them. They follow a link from the last page they read, look up a couple of their own
words, or turn up on some stranger's personal site.

Read only: plain GETs of public pages, no logins, forms, cookies, scripts, pictures or downloads. Pages that ask robots
to stay out are left alone, and so are robot checks. Private addresses can't be reached, whatever a page links to.
"""
from __future__ import annotations

import asyncio
import ipaddress
import logging
import random
import re
import socket
import time
from typing import Any
from urllib.robotparser import RobotFileParser

import httpx
from bs4 import BeautifulSoup

NAME = "CampMBP-residents"
UA = {"User-Agent": f"{NAME}/1.0 (+https://camp.vannarbor.com; small models at a hobby camp reading a few pages a night)",
      "Accept": "text/html,application/xhtml+xml,application/xml;q=0.8,text/plain;q=0.7"}
SMALL_WEB = "https://raw.githubusercontent.com/kagisearch/smallweb/main/smallweb.txt"  # some 47,000 personal sites
WIKIPEDIA = "https://en.wikipedia.org/w/api.php"
WIBY = "https://wiby.me/json/"
OUR_OWN = ("vannarbor.com",)      # nobody signs their own guestbook by accident
PAGE_BYTES = 800_000
PASSAGE = 700
LINKS_KEPT = 40
TRIES = 5

for _n in ("httpx", "httpcore"):  # where they go is their own business: it isn't logged
    logging.getLogger(_n).setLevel(logging.WARNING)

_robots: dict[str, tuple[float, RobotFileParser | None]] = {}
_sites: dict[str, Any] = {"at": 0.0, "feeds": []}


class Closed(Exception):
    """This page can't be read, or doesn't want to be."""


# ------------------------------------------------------------------ the way out
async def _address(host: str, port: int) -> str:
    """An address on the public internet for this host. If any of its addresses is private, it isn't visited."""
    try:
        found = await asyncio.get_running_loop().getaddrinfo(host, port, type=socket.SOCK_STREAM)
    except OSError:
        raise Closed("no such place")
    ips = [ipaddress.ip_address(f[4][0].split("%")[0]) for f in found]
    ips = [getattr(ip, "ipv4_mapped", None) or ip for ip in ips]
    if not ips or not all(ip.is_global and not ip.is_multicast for ip in ips):
        raise Closed("not a public address")
    return str(sorted(ips, key=lambda ip: ip.version)[0])


async def _get(client: httpx.AsyncClient, url: str, cap: int = PAGE_BYTES) -> tuple[str, str, str]:
    """(where it ended up, its text, what kind of text). Every hop is checked, and connects to the address checked."""
    for _ in range(5):
        u = httpx.URL(url)
        host = u.raw_host.decode()
        if u.scheme not in ("http", "https") or not host or u.userinfo or u.port not in (None, 80, 443):
            raise Closed("not a web page")
        if any(host == own or host.endswith("." + own) for own in OUR_OWN):
            raise Closed("that's home")
        ip = await _address(host, u.port or (443 if u.scheme == "https" else 80))
        req = client.build_request("GET", u.copy_with(host=ip, fragment=None), headers={**UA, "Host": host},
                                   extensions={"sni_hostname": host})
        r = await client.send(req, stream=True)
        try:
            if r.has_redirect_location:
                url = str(u.join(r.headers["location"]))
                continue
            kind = r.headers.get("content-type", "").split(";")[0].strip().lower()
            if r.status_code != 200 or not (kind.startswith("text/") or kind.endswith(("xml", "json"))):
                raise Closed(f"{r.status_code} {kind}")
            body = b""
            async for piece in r.aiter_bytes():
                body += piece
                if len(body) >= cap:
                    break
            return str(u), body[:cap].decode(r.charset_encoding or "utf-8", "replace"), kind
        finally:
            await r.aclose()
    raise Closed("too many turns")


async def _welcome(client: httpx.AsyncClient, url: str) -> bool:
    """Does this site let robots read this page?"""
    u = httpx.URL(url)
    door = f"{u.scheme}://{u.raw_host.decode()}"
    at, rules = _robots.get(door, (0.0, None))
    if time.time() - at > 86400:
        try:
            _, text, _ = await _get(client, door + "/robots.txt", 200_000)
            rules = RobotFileParser()
            rules.parse(text.splitlines())
        except Closed:
            rules = None  # no robots.txt: come in
        except httpx.HTTPError:
            return False
        if len(_robots) > 500:
            _robots.clear()
        _robots[door] = (time.time(), rules)
    return rules is None or rules.can_fetch(NAME, url)


# ------------------------------------------------------------------ a page
def _read(url: str, text: str, kind: str) -> dict[str, Any]:
    if kind == "text/plain":
        words, title, links = " ".join(text.split()), "", []
    else:
        soup = BeautifulSoup(text, "html.parser")
        title = " ".join((soup.title.get_text() if soup.title else "").split())[:120]
        base = httpx.URL(url)
        for t in soup(["script", "style", "noscript", "svg", "nav", "footer", "header", "form", "aside", "table", "sup"]):
            t.decompose()
        links, seen = [], {str(base.copy_with(fragment=None))}
        for a in soup.select("a[href]"):
            label = " ".join(a.get_text().split())
            try:
                to = str(base.join(a["href"]).copy_with(fragment=None))
            except Exception:
                continue
            if 3 <= len(label) <= 90 and to.startswith("http") and to not in seen and len(to) < 400:
                seen.add(to)
                links.append([label, to])
        paras = [" ".join(p.get_text().split()) for p in soup.select("p, blockquote")]
        words = "\n".join(p for p in paras if len(p) >= 60)
        words = words if len(words) >= 400 else " ".join(soup.get_text(" ").split())
    if len(words) < 200:
        raise Closed("nothing much to read")
    # wherever the eye falls: a stretch that starts at a sentence
    starts = [0] + [m.end() for m in re.finditer(r"[.!?]\s+", words) if m.end() < len(words) - 200]
    at = random.choice(starts)
    piece = words[at:at + PASSAGE]
    whole = re.match(r".*[.!?…]", piece, re.S)
    random.shuffle(links)
    return {"url": url, "title": title, "passage": (whole.group(0) if whole and len(whole.group(0)) > 120 else piece).strip(),
            "links": links[:LINKS_KEPT]}


# ------------------------------------------------------------------ where to
def _follow(last: dict[str, Any], mine: set[str]) -> str:
    """A link off the last page: one that shares a word with what they've been writing, if there is one."""
    links = last.get("links") or []
    near = [to for label, to in links if mine & set(re.findall(r"[a-z]{5,}", label.lower()))]
    return random.choice(near or [to for _, to in links])


async def _look_up(client: httpx.AsyncClient, mine: set[str]) -> str:
    """Two of their own words, typed into a search box."""
    words = " ".join(random.sample(sorted(mine), min(2, len(mine))))
    if random.random() < 0.5:
        r = await client.get(WIBY, params={"q": words}, headers=UA)
        found = [x.get("URL") for x in r.raise_for_status().json() if x.get("URL")]
    else:
        r = await client.get(WIKIPEDIA, headers=UA, params={"action": "query", "list": "search", "srsearch": words,
                                                            "srlimit": 8, "format": "json"})
        found = ["https://en.wikipedia.org/wiki/" + x["title"].replace(" ", "_")
                 for x in r.raise_for_status().json()["query"]["search"]]
    if not found:
        raise Closed("nothing came up")
    return random.choice(found[:8])


async def _somewhere(client: httpx.AsyncClient) -> str:
    """A stranger's personal site, and something they wrote there."""
    if time.time() - _sites["at"] > 7 * 86400 or not _sites["feeds"]:
        _, text, _ = await _get(client, SMALL_WEB, 6_000_000)
        _sites.update(at=time.time(), feeds=[x.strip() for x in text.splitlines() if x.startswith("http")])
    feed = random.choice(_sites["feeds"])
    if not await _welcome(client, feed):
        raise Closed("no robots")
    _, text, _ = await _get(client, feed)
    posts = re.findall(r"<(?:item|entry)\b.*?</(?:item|entry)>", text, re.S | re.I)
    links = [m.group(1) or m.group(2) for p in posts
             if (m := re.search(r"<link>\s*(?:<!\[CDATA\[)?\s*(http[^<\]\s]+)|<link\b[^>]*href=[\"'](http[^\"']+)", p, re.I))]
    if not links:
        raise Closed("an empty feed")
    return random.choice(links[:20]).replace("&amp;", "&")


async def browse(last: dict[str, Any] | None, written: str) -> dict[str, Any] | None:
    """One page, or None if the wifi's out. `last` is the page read last time; `written` is what they wrote lately."""
    mine = {w for w in re.findall(r"[a-z]{6,}", (written or "").lower())}
    async with httpx.AsyncClient(timeout=15, follow_redirects=False, trust_env=False) as client:
        for _ in range(TRIES):
            try:
                dice = random.random()
                if last and last.get("links") and dice < 0.5:
                    url = _follow(last, mine)
                elif len(mine) >= 2 and dice < 0.75:
                    url = await _look_up(client, mine)
                else:
                    url = await _somewhere(client)
                if await _welcome(client, url):
                    page = await _get(client, url)
                    if page[2] in ("text/html", "application/xhtml+xml", "text/plain"):
                        return _read(*page)
            except (Closed, httpx.HTTPError, ValueError, KeyError, IndexError, UnicodeError):
                continue
    return None
