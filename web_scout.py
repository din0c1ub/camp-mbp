import ipaddress
import socket
from urllib.parse import quote_plus, urlparse

import httpx
from bs4 import BeautifulSoup

BLOCKED_NETWORKS = [
    ipaddress.ip_network("127.0.0.0/8"),
    ipaddress.ip_network("10.0.0.0/8"),
    ipaddress.ip_network("172.16.0.0/12"),
    ipaddress.ip_network("192.168.0.0/16"),
    ipaddress.ip_network("100.64.0.0/10"),  # Tailscale / CGNAT
    ipaddress.ip_network("169.254.0.0/16"),
    ipaddress.ip_network("0.0.0.0/8"),
    ipaddress.ip_network("::1/128"),
    ipaddress.ip_network("fc00::/7"),
    ipaddress.ip_network("fe80::/10"),
]


def _assert_public_url(url: str) -> None:
    parsed = urlparse(url)
    if parsed.scheme not in ("http", "https"):
        raise ValueError("Only http/https URLs are allowed.")
    host = parsed.hostname
    if not host:
        raise ValueError("Missing hostname.")
    if host.lower() in ("localhost", "mbp-server", "mba-server") or host.endswith(".local") or host.endswith(".ts.net"):
        raise ValueError("Local/Tailscale hosts are blocked from outbound browsing.")
    infos = socket.getaddrinfo(host, parsed.port or (443 if parsed.scheme == "https" else 80))
    for info in infos:
        ip_str = info[4][0]
        ip_obj = ipaddress.ip_address(ip_str)
        for net in BLOCKED_NETWORKS:
            if ip_obj in net:
                raise ValueError(f"Blocked private/Tailscale IP: {ip_str}")


async def fetch_public_page(url: str, max_chars: int = 3500) -> dict:
    _assert_public_url(url)
    headers = {"User-Agent": "CampMBP-Innkeeper/1.0 (+slow-cabin-bot)"}
    async with httpx.AsyncClient(timeout=15.0, follow_redirects=True, max_redirects=4) as client:
        resp = await client.get(url, headers=headers)
        _assert_public_url(str(resp.url))
        resp.raise_for_status()
        ctype = resp.headers.get("content-type", "")
        if "html" in ctype or "<html" in resp.text[:300].lower():
            soup = BeautifulSoup(resp.text, "lxml")
            for tag in soup(["script", "style", "noscript", "svg", "nav", "footer"]):
                tag.decompose()
            title = (soup.title.string or "").strip() if soup.title else ""
            text = " ".join(soup.get_text(" ", strip=True).split())
            return {
                "url": str(resp.url),
                "title": title[:200],
                "text": text[:max_chars],
            }
        return {
            "url": str(resp.url),
            "title": "",
            "text": resp.text[:max_chars],
        }


async def search_web_ddg(query: str, max_results: int = 5) -> list[dict]:
    url = f"https://html.duckduckgo.com/html/?q={quote_plus(query)}"
    headers = {"User-Agent": "CampMBP-Innkeeper/1.0 (+slow-cabin-bot)"}
    async with httpx.AsyncClient(timeout=15.0, follow_redirects=True) as client:
        resp = await client.get(url, headers=headers)
        resp.raise_for_status()
        soup = BeautifulSoup(resp.text, "lxml")
        results = []
        for div in soup.select(".result")[:max_results]:
            a = div.select_one(".result__a")
            snip = div.select_one(".result__snippet")
            if a:
                results.append(
                    {
                        "title": a.get_text(" ", strip=True),
                        "url": a.get("href", ""),
                        "snippet": snip.get_text(" ", strip=True) if snip else "",
                    }
                )
        return results
