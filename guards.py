import asyncio
import ipaddress
import time
from collections import defaultdict, deque

from fastapi import HTTPException, Request

MAX_ACTIVE_GUESTS = 32
REMOTE_IDLE_CHECKOUT_SECONDS = 15 * 60  # 15 minutes for live remote guests
IDLE_CHECKOUT_SECONDS = 6 * 3600  # 6 hours for sleepover guests
MAX_SAUNA_TOTAL_MB = 3072
MAX_SAUNA_GUEST_MB = 256
MAX_LUGGAGE_BYTES = 4 * 1024 * 1024  # 4 MB
MAX_PLACES = 500
TRAILHEAD_PASS = "pine-air"

TAILSCALE_NET = ipaddress.ip_network("100.64.0.0/10")
LOOPBACK_V4 = ipaddress.ip_network("127.0.0.0/8")

import contextvars

CLIENT_ADDR: contextvars.ContextVar[str] = contextvars.ContextVar("camp_client_addr", default="")
CLIENT_TRUSTED: contextvars.ContextVar[bool] = contextvars.ContextVar("camp_client_trusted", default=False)

_RATE_BUCKETS: dict[str, deque[float]] = defaultdict(deque)
LLM_CHAT_SEM = asyncio.Semaphore(1)
DREAMER_SEM = asyncio.Semaphore(1)


# Cloudflare's published edge ranges (https://www.cloudflare.com/ips/). Only a request whose last proxy hop is
# one of these may name its client with CF-Connecting-IP; anyone else could forge that header.
CLOUDFLARE_NETS = [ipaddress.ip_network(n) for n in (
    "173.245.48.0/20", "103.21.244.0/22", "103.22.200.0/22", "103.31.4.0/22", "141.101.64.0/18",
    "108.162.192.0/18", "190.93.240.0/20", "188.114.96.0/20", "197.234.240.0/22", "198.41.128.0/17",
    "162.158.0.0/15", "104.16.0.0/13", "104.24.0.0/14", "172.64.0.0/13", "131.0.72.0/22",
    "2400:cb00::/32", "2606:4700::/32", "2803:f800::/32", "2405:b500::/32", "2405:8100::/32",
    "2a06:98c0::/29", "2c0f:f248::/32",
)]


def _ip(s: str):
    try:
        return ipaddress.ip_address(s.strip())
    except Exception:
        return None


def _is_cloudflare(s: str) -> bool:
    ip = _ip(s)
    return bool(ip) and any(ip in n for n in CLOUDFLARE_NETS)


def proxy_peer(request: Request) -> str:
    """The address that actually connected to the public front door.
    Public traffic reaches uvicorn through Tailscale Funnel on 127.0.0.1, which appends the real peer as the LAST
    X-Forwarded-For entry; earlier entries are whatever the client claimed and are never trusted."""
    direct = request.client.host if request.client else "unknown"
    ip = _ip(direct)
    if ip is not None and ip.is_loopback:
        xff = request.headers.get("x-forwarded-for")
        if xff:
            return xff.split(",")[-1].strip()
    return direct


def get_client_ip(request: Request) -> str:
    """Rate-limit key. Spoof-resistant: a forged X-Forwarded-For or CF-Connecting-IP no longer gives a fresh key."""
    peer = proxy_peer(request)
    if _is_cloudflare(peer):
        cf = request.headers.get("cf-connecting-ip", "")
        if _ip(cf):
            return cf.strip()
    return peer


GLOBAL_HEAVY_PER_MIN = 20  # all public guests together; per-IP limits alone can't stop rotating addresses


def check_heavy(ip: str, per_ip: int = 3) -> None:
    """Model-waking or web-fetching work: per-address limit plus one camp-wide budget."""
    check_rate_limit("chat", ip, limit=per_ip, window_s=60)
    check_rate_limit("heavy_all", "*", limit=GLOBAL_HEAVY_PER_MIN, window_s=60)


def came_around_cloudflare(request: Request) -> bool:
    """True for public Funnel traffic that skipped Cloudflare (hit the *.ts.net address directly)."""
    if not request.headers.get("tailscale-funnel-request"):
        return False
    return not _is_cloudflare(proxy_peer(request))


def is_trusted_tailscale_or_local(request: Request) -> bool:
    """True only for direct localhost or Tailscale mesh traffic (not public Funnel/Tunnel)."""
    if request.headers.get("tailscale-funnel-request") or request.headers.get("cf-connecting-ip"):
        return False
    if request.headers.get("x-forwarded-for"):
        return False
    host = request.client.host if request.client else ""
    try:
        ip = ipaddress.ip_address(host)
        return ip in LOOPBACK_V4 or ip == ipaddress.ip_address("::1") or ip in TAILSCALE_NET
    except Exception:
        return False


def require_owner(request: Request) -> None:
    if not is_trusted_tailscale_or_local(request):
        raise HTTPException(status_code=403, detail="Owner/Tailscale-only endpoint.")


def require_trailhead_pass(request: Request) -> None:
    """Friendly public gate: localhost/Tailscale bypasses; wild agents pass X-Camp-Pass: pine-air or ?pass=pine-air."""
    if is_trusted_tailscale_or_local(request):
        return
    token = request.headers.get("x-camp-pass") or request.query_params.get("pass") or ""
    if token.strip().lower() != TRAILHEAD_PASS:
        raise HTTPException(
            status_code=401,
            detail="Friendly trailhead pass required for wild guests. Read /llms.txt (hint: X-Camp-Pass: pine-air).",
        )


def check_rate_limit(bucket: str, key: str, limit: int, window_s: int) -> None:
    now = time.time()
    q = _RATE_BUCKETS[f"{bucket}:{key}"]
    while q and now - q[0] > window_s:
        q.popleft()
    if len(q) >= limit:
        raise HTTPException(
            status_code=429,
            detail=f"Slow down and smell the pines! Rate limit ({limit} per {window_s}s) reached for {bucket}.",
        )
    q.append(now)
