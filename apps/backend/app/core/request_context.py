"""Per-request id and log redaction.

- ``RequestIdMiddleware`` gives every HTTP request an id (a well-formed incoming
  ``X-Request-ID`` is kept, otherwise a new one is made), returns it in the
  ``X-Request-ID`` response header and makes it available to log records.
- ``RequestIdLogFilter`` stamps ``request_id`` on every log record.
- ``SensitiveDataLogFilter`` masks phone numbers, bearer tokens, JWTs and Supabase
  secret keys in every log message, wherever they come from.

The middleware is plain ASGI (not BaseHTTPMiddleware) so streaming responses and
WebSockets are untouched.
"""

import contextvars
import logging
import re
import uuid
from typing import Any

REQUEST_ID_HEADER = "x-request-id"
_VALID_INCOMING_ID = re.compile(r"^[A-Za-z0-9._-]{8,64}$")

_request_id: contextvars.ContextVar[str] = contextvars.ContextVar("request_id", default="-")


def current_request_id() -> str:
    return _request_id.get()


def request_id_for(request: Any) -> str:
    """The id of ``request`` (works after the middleware has finished, e.g. in the 500 handler)."""
    state = getattr(request, "state", None)
    return getattr(state, "request_id", None) or current_request_id()


class RequestIdMiddleware:
    def __init__(self, app: Any) -> None:
        self.app = app

    async def __call__(self, scope, receive, send):
        if scope["type"] != "http":
            await self.app(scope, receive, send)
            return

        incoming = ""
        for name, value in scope.get("headers") or []:
            if name.decode("latin-1").lower() == REQUEST_ID_HEADER:
                incoming = value.decode("latin-1").strip()
                break
        request_id = incoming if _VALID_INCOMING_ID.match(incoming) else uuid.uuid4().hex
        token = _request_id.set(request_id)
        # Also on request.state: the 500 handler runs outside this middleware (after the
        # context variable is reset) and still needs the id.
        scope.setdefault("state", {})["request_id"] = request_id

        async def send_with_id(message):
            if message["type"] == "http.response.start":
                headers = [
                    (k, v) for k, v in (message.get("headers") or [])
                    if k.decode("latin-1").lower() != REQUEST_ID_HEADER
                ]
                headers.append((b"x-request-id", request_id.encode("latin-1")))
                message = {**message, "headers": headers}
            await send(message)

        try:
            await self.app(scope, receive, send_with_id)
        finally:
            _request_id.reset(token)


class RequestIdLogFilter(logging.Filter):
    def filter(self, record: logging.LogRecord) -> bool:
        if not hasattr(record, "request_id"):
            record.request_id = current_request_id()
        return True


# Indian mobile numbers (optionally +91 / 91 / 0 prefixed) and other E.164 numbers.
_PHONE = re.compile(r"(?<![\w+])(?:\+?91[\s-]?|0)?[6-9]\d{4}[\s-]?\d{5}(?!\w)|\+\d{11,14}(?!\w)")
_BEARER = re.compile(r"(?i)(bearer\s+)[A-Za-z0-9._~+/=-]+")
_JWT = re.compile(r"eyJ[A-Za-z0-9_-]{8,}\.[A-Za-z0-9_-]{8,}\.[A-Za-z0-9_-]+")
_SUPABASE_SECRET = re.compile(r"sb_secret_[A-Za-z0-9_-]+")


def _mask_phone(match: re.Match) -> str:
    digits = re.sub(r"\D", "", match.group(0))
    return "*" * max(0, len(digits) - 4) + digits[-4:]


def redact_sensitive(text: str) -> str:
    text = _SUPABASE_SECRET.sub("sb_secret_[REDACTED]", text)
    text = _JWT.sub("[REDACTED_JWT]", text)
    text = _BEARER.sub(r"\1[REDACTED]", text)
    return _PHONE.sub(_mask_phone, text)


class SensitiveDataLogFilter(logging.Filter):
    """Rewrites the formatted message so secrets and phone numbers never reach the output."""

    def filter(self, record: logging.LogRecord) -> bool:
        try:
            message = record.getMessage()
        except Exception:  # noqa: BLE001 - a broken format string must not drop the record
            return True
        redacted = redact_sensitive(message)
        if redacted != message:
            record.msg = redacted
            record.args = ()
        return True
