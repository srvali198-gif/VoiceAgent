"""Source-IP protection for Exotel callbacks that cannot carry a secret.

Exotel applets (VoiceBot dynamic URL, Passthru, Connect "dial whom") and Exotel
status callbacks cannot send custom headers, so the only secret they could carry
was ``?token=`` in the URL. This module lets those URLs work without a token by
checking where the request came from instead:

* ``EXOTEL_ALLOWED_IPS``: comma-separated IPs/CIDRs that Exotel calls us from.
  When set, a request from any other address is refused (unless it carries the
  valid legacy ``?token=``, which keeps already-configured flows working).
* ``EXOTEL_TRUSTED_PROXY_IPS``: peers whose ``CF-Connecting-IP`` header we
  believe (the Cloudflare Tunnel connector). Defaults to loopback + private
  ranges, so a request that reaches the server directly from the internet
  cannot spoof its address with that header.
* ``EXOTEL_CALLBACK_RATE_LIMIT_PER_MINUTE``: per-source-IP cap on these
  endpoints, so even an allowed or open endpoint cannot be hammered.

Every decision logs the resolved source IP, so the addresses Exotel really uses
can be read from the gateway log and copied into ``EXOTEL_ALLOWED_IPS``.
"""

from __future__ import annotations

import ipaddress
import logging
from collections.abc import Iterable
from functools import lru_cache

from backend.app.services.telephony.limiter import GatewayRateLimiter
from fastapi import HTTPException, Request, status

logger = logging.getLogger("telephony.exotel_guard")

IPNetwork = ipaddress.IPv4Network | ipaddress.IPv6Network


@lru_cache(maxsize=32)
def parse_networks(raw: str) -> tuple[IPNetwork, ...]:
    """Parse a comma/space separated list of IPs or CIDRs. Bad entries are logged and skipped."""
    networks: list[IPNetwork] = []
    for item in raw.replace(";", ",").replace(" ", ",").split(","):
        item = item.strip()
        if not item:
            continue
        try:
            networks.append(ipaddress.ip_network(item, strict=False))
        except ValueError:
            logger.error("Ignoring invalid IP/CIDR in Exotel allowlist config: %r", item)
    return tuple(networks)


def ip_in(ip: str, networks: Iterable[IPNetwork]) -> bool:
    try:
        addr = ipaddress.ip_address(ip.strip())
    except ValueError:
        return False
    if isinstance(addr, ipaddress.IPv6Address) and addr.ipv4_mapped is not None:
        addr = addr.ipv4_mapped
    return any(addr.version == net.version and addr in net for net in networks)


def resolve_client_ip(request: Request, trusted_proxies_raw: str) -> str:
    """Return the real caller IP.

    ``CF-Connecting-IP`` is only believed when the TCP peer is a trusted proxy
    (the local cloudflared connector); otherwise the TCP peer address is used.
    """
    peer = request.client.host if request.client else ""
    cf_ip = (request.headers.get("cf-connecting-ip") or "").strip()
    if cf_ip and peer and ip_in(peer, parse_networks(trusted_proxies_raw)):
        try:
            ipaddress.ip_address(cf_ip)
            return cf_ip
        except ValueError:
            logger.warning("Ignoring malformed CF-Connecting-IP header")
    return peer or "unknown"


_rate_limiter: GatewayRateLimiter | None = None


def get_exotel_callback_rate_limiter(per_minute: int) -> GatewayRateLimiter:
    global _rate_limiter
    if _rate_limiter is None or _rate_limiter.max_connections != per_minute:
        _rate_limiter = GatewayRateLimiter(
            max_connections_per_window=per_minute, window_seconds=60
        )
    return _rate_limiter


def reset_exotel_callback_rate_limiter() -> None:
    global _rate_limiter
    _rate_limiter = None


def enforce_rate_limit(client_ip: str, per_minute: int, endpoint: str) -> None:
    if per_minute <= 0:
        return
    if not get_exotel_callback_rate_limiter(per_minute).is_allowed(client_ip):
        logger.warning(
            "Rate-limited Exotel callback endpoint=%s source_ip=%s", endpoint, client_ip
        )
        raise HTTPException(
            status_code=status.HTTP_429_TOO_MANY_REQUESTS, detail="Too many requests"
        )


def source_ip_allowed(client_ip: str, allowed_raw: str) -> bool | None:
    """True/False when an allowlist is configured, None when it is empty."""
    networks = parse_networks(allowed_raw)
    if not networks:
        return None
    return ip_in(client_ip, networks)
