"""Minimal Supabase PostgREST client for backend-only tables.

Uses the project's secret key (sb_secret_... or legacy service_role JWT), which
bypasses RLS. Never expose this client or its key to callers or the browser.

Robustness:
- every request has a timeout;
- reads, and inserts that carry their own primary key (which are upserts, so repeating
  them cannot create a duplicate row), are retried on transient errors with backoff;
- a circuit breaker fails fast while Supabase is down, so a call is not held up by
  repeated timeouts;
- error messages carry the HTTP status and PostgREST error code only, never the
  response body (it can echo row values such as a caller's phone number).
"""
from typing import Any, Dict, List, Optional

import httpx

from app.core.config import get_settings
from app.core.resilience import CircuitBreaker, CircuitOpenError, retry_async


class SupabaseConfigError(RuntimeError):
    pass


class SupabaseRequestError(RuntimeError):
    """A request reached Supabase but failed. ``transient`` marks errors worth retrying."""

    def __init__(self, message: str, status_code: Optional[int] = None, transient: bool = False):
        super().__init__(message)
        self.status_code = status_code
        self.transient = transient


class _TransientSupabaseError(SupabaseRequestError):
    def __init__(self, message: str, status_code: Optional[int] = None):
        super().__init__(message, status_code=status_code, transient=True)


_TRANSIENT_STATUS = frozenset({408, 425, 429, 500, 502, 503, 504})
_RETRYABLE = (httpx.TimeoutException, httpx.TransportError, _TransientSupabaseError)

READ_ATTEMPTS = 3
IDEMPOTENT_WRITE_ATTEMPTS = 2

breaker = CircuitBreaker("supabase", failure_threshold=5, reset_after_seconds=30.0)

__all__ = [
    "SupabaseConfigError",
    "SupabaseRequestError",
    "CircuitOpenError",
    "breaker",
    "select",
    "insert",
]


def _base_and_headers() -> tuple[str, Dict[str, str]]:
    settings = get_settings()
    url = (settings.supabase_url or "").rstrip("/")
    key = settings.supabase_secret_key or ""
    if not url or not key:
        raise SupabaseConfigError("SUPABASE_URL or SUPABASE_SECRET_KEY is not set")
    headers = {"apikey": key, "Content-Type": "application/json"}
    # Legacy service_role keys are JWTs and also go in Authorization.
    # New sb_secret_ keys are not JWTs: the API gateway only wants them in `apikey`.
    if not key.startswith("sb_"):
        headers["Authorization"] = f"Bearer {key}"
    return f"{url}/rest/v1", headers


def _error_for(action: str, table: str, resp: httpx.Response) -> SupabaseRequestError:
    code = ""
    try:
        body = resp.json()
        if isinstance(body, dict) and body.get("code"):
            code = f" code={body['code']}"
    except ValueError:
        pass
    message = f"Supabase {action} {table} failed: HTTP {resp.status_code}{code}"
    if resp.status_code in _TRANSIENT_STATUS:
        return _TransientSupabaseError(message, status_code=resp.status_code)
    return SupabaseRequestError(message, status_code=resp.status_code)


async def _call(send, attempts: int, description: str):
    breaker.before_call()

    async def once():
        return await send()

    try:
        result = await retry_async(once, attempts=attempts, retry_on=_RETRYABLE, description=description)
    except _RETRYABLE:
        breaker.record_failure()
        raise
    except SupabaseRequestError:
        # Reached Supabase and got a definite answer (e.g. 400/401/409): not an outage.
        breaker.record_success()
        raise
    breaker.record_success()
    return result


async def select(table: str, params: Dict[str, str], timeout: float = 5.0) -> List[Dict[str, Any]]:
    base, headers = _base_and_headers()

    async def send() -> List[Dict[str, Any]]:
        async with httpx.AsyncClient(timeout=timeout) as client:
            resp = await client.get(f"{base}/{table}", headers=headers, params=params)
        if resp.status_code != 200:
            raise _error_for("select", table, resp)
        return resp.json()

    return await _call(send, READ_ATTEMPTS, f"supabase select {table}")


async def insert(table: str, row: Dict[str, Any], timeout: float = 5.0) -> Optional[Dict[str, Any]]:
    """Insert one row and return it.

    When the row carries its own ``id``, the insert is an upsert on that id
    (``resolution=merge-duplicates``): sending it again updates the same row instead of
    creating a duplicate, so it is safe to retry.
    """
    base, headers = _base_and_headers()
    headers = {**headers, "Prefer": "return=representation"}
    params: Dict[str, str] = {}
    idempotent = bool(row.get("id"))
    if idempotent:
        headers["Prefer"] = "return=representation,resolution=merge-duplicates"
        params["on_conflict"] = "id"

    async def send() -> Optional[Dict[str, Any]]:
        async with httpx.AsyncClient(timeout=timeout) as client:
            resp = await client.post(f"{base}/{table}", headers=headers, params=params, json=row)
        if resp.status_code not in (200, 201):
            raise _error_for("insert", table, resp)
        data = resp.json()
        return data[0] if isinstance(data, list) and data else None

    attempts = IDEMPOTENT_WRITE_ATTEMPTS if idempotent else 1
    return await _call(send, attempts, f"supabase insert {table}")
