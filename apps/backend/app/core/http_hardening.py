"""HTTP hardening middleware: security headers, request body limits, rate limits.

All three are plain ASGI middleware (no BaseHTTPMiddleware), so streaming responses,
file downloads and WebSockets pass through untouched.
"""

import json
import re
import time
from collections import deque
from typing import Any, Deque, Dict, Iterable, List, Optional, Pattern, Tuple

# ---------------------------------------------------------------------------- helpers


def _json_error(status: int, code: str, message: str, extra_headers: Iterable[Tuple[bytes, bytes]] = ()):
    body = json.dumps({
        "success": False,
        "detail": message,
        "error": {"code": code, "message": message, "details": {}},
    }).encode("utf-8")
    headers = [(b"content-type", b"application/json"), (b"content-length", str(len(body)).encode())]
    headers.extend(extra_headers)
    return [
        {"type": "http.response.start", "status": status, "headers": headers},
        {"type": "http.response.body", "body": body},
    ]


async def _send_all(send, messages) -> None:
    for message in messages:
        await send(message)


def client_ip(scope: Dict[str, Any]) -> str:
    """Best-effort client address behind one trusted reverse proxy (nginx).

    nginx appends the address it saw to X-Forwarded-For, so the *last* entry is the one a
    client cannot forge; earlier entries are whatever the client sent.
    """
    for name, value in scope.get("headers") or []:
        if name == b"x-forwarded-for":
            parts = [p.strip() for p in value.decode("latin-1").split(",") if p.strip()]
            if parts:
                return parts[-1]
    client = scope.get("client")
    return client[0] if client else "unknown"


# ---------------------------------------------------------------------------- security headers

_DOCS_PATH = re.compile(r"/(docs|redoc|openapi\.json)$")

API_SECURITY_HEADERS: List[Tuple[bytes, bytes]] = [
    (b"x-content-type-options", b"nosniff"),
    (b"x-frame-options", b"DENY"),
    (b"referrer-policy", b"no-referrer"),
    (b"cross-origin-opener-policy", b"same-origin"),
    (b"cross-origin-resource-policy", b"same-site"),
    (b"permissions-policy", b"camera=(), microphone=(), geolocation=(), payment=()"),
]
# The API only returns JSON and audio; nothing it serves should run scripts or be framed.
API_CSP = (b"content-security-policy", b"default-src 'none'; frame-ancestors 'none'; base-uri 'none'")
HSTS = (b"strict-transport-security", b"max-age=31536000; includeSubDomains")


class SecurityHeadersMiddleware:
    def __init__(self, app: Any, enable_hsts: bool = False) -> None:
        self.app = app
        self.enable_hsts = enable_hsts

    async def __call__(self, scope, receive, send):
        if scope["type"] != "http":
            await self.app(scope, receive, send)
            return
        is_docs = bool(_DOCS_PATH.search(scope.get("path", "")))

        async def send_with_headers(message):
            if message["type"] == "http.response.start":
                headers = list(message.get("headers") or [])
                present = {k.lower() for k, _ in headers}
                extra = list(API_SECURITY_HEADERS)
                if not is_docs:  # Swagger UI loads scripts from a CDN
                    extra.append(API_CSP)
                if self.enable_hsts:
                    extra.append(HSTS)
                headers.extend((k, v) for k, v in extra if k not in present)
                message = {**message, "headers": headers}
            await send(message)

        await self.app(scope, receive, send_with_headers)


# ---------------------------------------------------------------------------- body size limit


class BodySizeLimitMiddleware:
    """Reject request bodies over a limit with 413, by Content-Length or while streaming."""

    def __init__(self, app: Any, default_limit: int, large_limit: int, large_paths: Pattern[str]) -> None:
        self.app = app
        self.default_limit = default_limit
        self.large_limit = large_limit
        self.large_paths = large_paths

    def limit_for(self, path: str) -> int:
        return self.large_limit if self.large_paths.search(path) else self.default_limit

    async def __call__(self, scope, receive, send):
        if scope["type"] != "http":
            await self.app(scope, receive, send)
            return
        limit = self.limit_for(scope.get("path", ""))
        too_large = _json_error(413, "PAYLOAD_TOO_LARGE", f"Request body is larger than {limit} bytes.")

        for name, value in scope.get("headers") or []:
            if name == b"content-length":
                try:
                    if int(value) > limit:
                        await _send_all(send, too_large)
                        return
                except ValueError:
                    await _send_all(send, _json_error(400, "BAD_REQUEST", "Invalid Content-Length header."))
                    return

        received = 0
        exceeded = False
        response_started = False

        async def limited_receive():
            nonlocal received, exceeded
            if exceeded:
                return {"type": "http.disconnect"}
            message = await receive()
            if message["type"] == "http.request":
                received += len(message.get("body", b""))
                if received > limit:
                    # Stop reading; the app sees a disconnect and its response is dropped below.
                    exceeded = True
                    return {"type": "http.disconnect"}
            return message

        async def guarded_send(message):
            nonlocal response_started
            if exceeded:
                return
            if message["type"] == "http.response.start":
                response_started = True
            await send(message)

        try:
            await self.app(scope, limited_receive, guarded_send)
        except Exception:
            if not exceeded:
                raise
        if exceeded and not response_started:
            await _send_all(send, too_large)


# ---------------------------------------------------------------------------- rate limit


class RateLimitRule:
    def __init__(self, name: str, path: Pattern[str], limit: int, window_seconds: float) -> None:
        self.name = name
        self.path = path
        self.limit = limit
        self.window_seconds = window_seconds


class RateLimitMiddleware:
    """Sliding-window limit per client IP for the public, unauthenticated paths.

    In-memory, so it is per process: fine for the single backend container; use a shared
    store (e.g. Redis) if the backend is ever scaled to several replicas.
    """

    MAX_TRACKED_CLIENTS = 50_000

    def __init__(self, app: Any, rules: List[RateLimitRule], clock=time.monotonic) -> None:
        self.app = app
        self.rules = rules
        self.clock = clock
        self._hits: Dict[Tuple[str, str], Deque[float]] = {}

    def _rule_for(self, path: str) -> Optional[RateLimitRule]:
        for rule in self.rules:
            if rule.path.search(path):
                return rule
        return None

    def _allow(self, rule: RateLimitRule, ip: str) -> Tuple[bool, int]:
        now = self.clock()
        key = (rule.name, ip)
        hits = self._hits.get(key)
        if hits is None:
            if len(self._hits) >= self.MAX_TRACKED_CLIENTS:
                self._prune(now)
            hits = self._hits[key] = deque()
        while hits and now - hits[0] >= rule.window_seconds:
            hits.popleft()
        if len(hits) >= rule.limit:
            retry_after = int(rule.window_seconds - (now - hits[0])) + 1
            return False, max(1, retry_after)
        hits.append(now)
        return True, 0

    def _prune(self, now: float) -> None:
        longest = max((r.window_seconds for r in self.rules), default=60.0)
        for key in [k for k, v in self._hits.items() if not v or now - v[-1] >= longest]:
            del self._hits[key]

    async def __call__(self, scope, receive, send):
        if scope["type"] != "http":
            await self.app(scope, receive, send)
            return
        rule = self._rule_for(scope.get("path", ""))
        if rule is not None:
            allowed, retry_after = self._allow(rule, client_ip(scope))
            if not allowed:
                await _send_all(send, _json_error(
                    429, "RATE_LIMITED", "Too many requests. Please slow down and try again shortly.",
                    extra_headers=[(b"retry-after", str(retry_after).encode())],
                ))
                return
        await self.app(scope, receive, send)
