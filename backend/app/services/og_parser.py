"""Open Graph URL parser with layered SSRF defense (Stage 06 brief).

Defense layers, in order:
1. Scheme: only http/https (enforced at the API schema with AnyHttpUrl -> 422,
   and re-checked here for direct service use).
2. DNS: ALL A/AAAA records from socket.getaddrinfo are validated; if ANY
   address is private/loopback/link-local/multicast/reserved/metadata
   (RFC1918, 127/8, 169.254/16 incl. 169.254.169.254, 0.0.0.0, ::, ::1,
   fc00::/7, fe80::/10, 100.64/10, IPv4-mapped v6) the fetch is refused with
   {"parsed": false, "reason": "blocked_host"} — a soft 200, never an error
   surface for attackers.
3. Redirects: followed manually (follow_redirects=False), max 3 hops, every
   hop re-validated for scheme + host.
4. DNS-rebinding hardening (chosen approach, documented): the validated check
   is re-run inside a client `request` event hook immediately before the
   connection is established (fresh resolution at send time). This narrows the
   classic resolve-then-connect TOCTOU window to the sub-interval between the
   hook's getaddrinfo and the transport's own resolution; full pinning (URL
   rewritten to the validated IP) is not used because it breaks TLS SNI and
   certificate verification for https targets.

Any failure (timeout, >=400, non-HTML, SSRF block, DNS failure, parse error)
returns 200 {"parsed": false, "reason": <short str>} — never a 500.
"""

import asyncio
import ipaddress
import json
import re
import socket
from urllib.parse import urljoin, urlparse

import httpx
from bs4 import BeautifulSoup

USER_AGENT = (
    "Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 "
    "(KHTML, like Gecko) Chrome/131.0.0.0 Safari/537.36"
)
TIMEOUT_SECONDS = 3.0
MAX_REDIRECTS = 3

_PRICE_RE = re.compile(r"\d+(?:[.,]\d+)?")

# 100.64/10 (shared address space) is not flagged by ipaddress.is_private on
# Python 3.12, so it is listed explicitly; the rest rely on stdlib properties.
def _is_blocked_ip(ip: ipaddress.IPv4Address | ipaddress.IPv6Address) -> bool:
    if isinstance(ip, ipaddress.IPv6Address) and ip.ipv4_mapped is not None:
        ip = ip.ipv4_mapped
    if ip.is_multicast or ip.is_unspecified:
        return True
    if isinstance(ip, ipaddress.IPv4Address):
        if ip.is_private or ip.is_reserved or ip.is_loopback or ip.is_link_local:
            return True
        if ipaddress.ip_address("100.64.0.0") <= ip <= ipaddress.ip_address(
            "100.127.255.255"
        ):
            return True
        return False
    # IPv6: fc00::/7 (unique local, is_private), fe80::/10 (link-local),
    # ::1 (loopback), :: (unspecified), plus documentation/reserved ranges.
    return ip.is_private or ip.is_reserved or ip.is_loopback or ip.is_link_local


class BlockedHost(Exception):
    """Target host resolves to a forbidden IP."""


def _host_of(url: str) -> str:
    host = urlparse(url).hostname or ""
    return host


async def _resolve_all(host: str) -> list[ipaddress.IPv4Address | ipaddress.IPv6Address]:
    """All A/AAAA records, off the event loop thread (blocking getaddrinfo)."""
    infos = await asyncio.to_thread(socket.getaddrinfo, host, None)
    out: list[ipaddress.IPv4Address | ipaddress.IPv6Address] = []
    for info in infos:
        addr = info[4][0]
        out.append(ipaddress.ip_address(addr))
    return out


async def check_host(host: str) -> None:
    """Raise BlockedHost if the host is a literal forbidden IP or resolves to one."""
    if not host:
        raise BlockedHost("empty_host")
    try:
        candidate = ipaddress.ip_address(host.strip("[]"))
    except ValueError:
        pass
    else:
        if _is_blocked_ip(candidate):
            raise BlockedHost(host)
        return
    try:
        addresses = await _resolve_all(host)
    except (OSError, UnicodeError) as exc:
        raise BlockedHost(f"dns_failure:{exc.__class__.__name__}") from exc
    if not addresses:
        raise BlockedHost("no_records")
    if any(_is_blocked_ip(addr) for addr in addresses):
        raise BlockedHost(host)


def _request_hook_factory():
    async def _revalidate(request: httpx.Request) -> None:
        # Rebinding hardening: fresh resolution right before the send.
        await check_host(_host_of(str(request.url)))

    return _revalidate


def extract(html: str) -> dict:
    """og:title / og:image / og:description + price heuristics from raw HTML."""
    soup = BeautifulSoup(html, "html.parser")

    def meta(prop: str) -> str | None:
        tag = soup.find("meta", attrs={"property": prop})
        if tag is None:
            tag = soup.find("meta", attrs={"name": prop})
        if tag is None:
            return None
        content = tag.get("content")
        return content.strip() if isinstance(content, str) and content.strip() else None

    price_rub: int | None = None
    for prop in ("og:price:amount", "product:price:amount"):
        raw = meta(prop)
        if raw:
            match = _PRICE_RE.search(raw.replace("\u00a0", " ").replace(" ", ""))
            if match:
                price_rub = round(float(match.group(0).replace(",", ".")))
                break
    if price_rub is None:
        price_rub = _price_from_json_ld(soup)

    return {
        "title": meta("og:title"),
        "image_url": meta("og:image"),
        "description": meta("og:description"),
        "price_rub": price_rub,
    }


def _price_from_json_ld(soup: BeautifulSoup) -> int | None:
    for script in soup.find_all("script", type="application/ld+json"):
        try:
            data = json.loads(script.string or script.get_text() or "")
        except (ValueError, TypeError):
            continue
        candidates: list = data if isinstance(data, list) else [data]
        for node in candidates:
            if isinstance(node, dict) and isinstance(node.get("@graph"), list):
                candidates.extend(node["@graph"])
            offers = node.get("offers") if isinstance(node, dict) else None
            offers_list = offers if isinstance(offers, list) else [offers]
            for offer in offers_list:
                if isinstance(offer, dict) and "price" in offer:
                    match = _PRICE_RE.search(str(offer["price"]))
                    if match:
                        return round(float(match.group(0).replace(",", ".")))
    return None


async def parse_url(
    url: str, *, transport: httpx.AsyncBaseTransport | None = None
) -> dict:
    """Fetch and parse the URL; never raises — returns parsed true/false."""
    parsed = urlparse(url)
    if parsed.scheme not in ("http", "https"):
        return {"parsed": False, "reason": "bad_scheme"}
    try:
        await check_host(parsed.hostname or "")
    except BlockedHost as exc:
        reason = "blocked_host" if not str(exc).startswith("dns_failure") else str(exc)
        return {"parsed": False, "reason": reason}

    hooks = {"request": [_request_hook_factory()]}
    async with httpx.AsyncClient(
        transport=transport,
        timeout=TIMEOUT_SECONDS,
        headers={"User-Agent": USER_AGENT, "Accept": "text/html,*/*"},
        follow_redirects=False,
        event_hooks=hooks,
    ) as client:
        try:
            response = await client.get(url)
            followed = 0
            while response.is_redirect and followed < MAX_REDIRECTS:
                followed += 1
                location = response.headers.get("location", "")
                next_url = urljoin(str(response.url), location)
                hop = urlparse(next_url)
                if hop.scheme not in ("http", "https"):
                    return {"parsed": False, "reason": "bad_redirect_scheme"}
                await check_host(hop.hostname or "")
                response = await client.get(next_url)
            # Up to MAX_REDIRECTS redirects followed; a chain ending in a
            # normal response is parsed here. A redirect that would be hop
            # MAX_REDIRECTS+1 is refused (not silently dropped).
            if response.is_redirect:
                return {"parsed": False, "reason": "too_many_redirects"}
        except BlockedHost:
            return {"parsed": False, "reason": "blocked_host"}
        except httpx.TimeoutException:
            return {"parsed": False, "reason": "timeout"}
        except httpx.HTTPError:
            return {"parsed": False, "reason": "network_error"}

    if response.status_code >= 400:
        return {"parsed": False, "reason": f"http_{response.status_code}"}
    content_type = response.headers.get("content-type", "")
    if "html" not in content_type.lower():
        return {"parsed": False, "reason": "not_html"}
    try:
        fields = extract(response.text)
    except Exception:  # bs4 on pathological input must not 500
        return {"parsed": False, "reason": "parse_error"}
    return {"parsed": True, **fields}
