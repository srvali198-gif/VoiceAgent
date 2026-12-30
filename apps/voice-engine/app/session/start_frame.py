"""Boundary checks for frames received on the voice WebSocket.

The gateway is trusted (it presents the service key), but frames are still validated so a
bug or a malformed carrier event can never crash the connection or bloat memory:

- identifiers must be short and use a safe character set,
- numbers must be numbers within a sane range,
- free text is bounded,
- audio payloads are bounded.

Invalid ``session.start`` values produce a clear error message (sent back as the existing
``{"event": "error"}`` frame); nothing here changes valid frames.
"""
import json
import re
from typing import Any, Dict, Optional, Tuple

MAX_ID_LENGTH = 128
_ID_PATTERN = re.compile(r"^[A-Za-z0-9_.:@+\-]+$")

ALLOWED_SAMPLE_RATES = frozenset({8000, 16000, 22050, 24000, 32000, 44100, 48000})
DEFAULT_SAMPLE_RATE = 16000
MAX_CALL_DURATION_SECONDS = 4 * 60 * 60

MAX_SHORT_TEXT = 1_000        # names, greetings, goodbye lines
MAX_CODE_TEXT = 64            # language codes, template types
MAX_SYSTEM_PROMPT = 50_000    # full agent instructions
MAX_CONFIG_JSON = 20_000      # speech_config / handoff_config, serialized

# 20 ms of 48 kHz PCM16 is 1,920 bytes; allow generous batching but stop abuse.
MAX_AUDIO_FRAME_BYTES = 64 * 1024
MAX_AUDIO_BASE64_CHARS = (MAX_AUDIO_FRAME_BYTES * 4) // 3 + 4

_ID_FIELDS = ("session_id", "call_id", "organization_id", "agent_id")
_SHORT_TEXT_FIELDS = (
    "business_name", "institution_name", "agent_name",
    "greeting_message", "welcome_message", "goodbye_message", "voice_id",
)
_CODE_FIELDS = ("language", "primary_language", "template_type", "template", "call_direction", "voice_plan")
VOICE_PLANS = ("standard", "premium")


class FrameValidationError(ValueError):
    """A frame value is malformed; the message is safe to send back to the client."""


def _check_id(name: str, value: Any) -> None:
    if value is None or value == "":
        return
    if not isinstance(value, str):
        raise FrameValidationError(f"{name} must be a string")
    if len(value) > MAX_ID_LENGTH or not _ID_PATTERN.match(value):
        raise FrameValidationError(
            f"{name} must be at most {MAX_ID_LENGTH} characters of letters, digits and _ . : @ + -"
        )


def _check_text(name: str, value: Any, limit: int) -> None:
    if value is None:
        return
    if not isinstance(value, str):
        raise FrameValidationError(f"{name} must be a string")
    if len(value) > limit:
        raise FrameValidationError(f"{name} is longer than {limit} characters")


def _check_config(name: str, value: Any) -> None:
    if value is None:
        return
    if not isinstance(value, dict):
        # The handler already ignores non-dict configs; keep that behaviour.
        return
    try:
        size = len(json.dumps(value, ensure_ascii=False))
    except (TypeError, ValueError):
        raise FrameValidationError(f"{name} must be plain JSON")
    if size > MAX_CONFIG_JSON:
        raise FrameValidationError(f"{name} is larger than {MAX_CONFIG_JSON} characters")


def parse_sample_rate(value: Any) -> int:
    """Return a supported sample rate; missing means the 16 kHz default."""
    if value is None or value == "":
        return DEFAULT_SAMPLE_RATE
    if isinstance(value, bool):
        raise FrameValidationError("client_sample_rate must be a number")
    try:
        rate = int(value)
    except (TypeError, ValueError):
        raise FrameValidationError("client_sample_rate must be a number")
    if rate != value and not (isinstance(value, str) and value.strip().isdigit()):
        raise FrameValidationError("client_sample_rate must be a whole number")
    if rate not in ALLOWED_SAMPLE_RATES:
        raise FrameValidationError(
            "client_sample_rate must be one of " + ", ".join(str(r) for r in sorted(ALLOWED_SAMPLE_RATES))
        )
    return rate


def parse_max_call_duration(value: Any) -> Optional[int]:
    """Return a positive duration in seconds (capped), or None when not given."""
    if value is None or value == "" or value == 0:
        return None
    if isinstance(value, bool):
        raise FrameValidationError("max_call_duration_seconds must be a number")
    try:
        seconds = int(float(value))
    except (TypeError, ValueError):
        raise FrameValidationError("max_call_duration_seconds must be a number")
    if seconds <= 0:
        return None
    return min(seconds, MAX_CALL_DURATION_SECONDS)


def validate_session_start(payload: Dict[str, Any]) -> Tuple[int, Optional[int]]:
    """Check a session.start frame; return (sample_rate, max_call_duration_seconds).

    Raises FrameValidationError with a client-safe message when a value is unusable.
    """
    for name in _ID_FIELDS:
        _check_id(name, payload.get(name))
    for name in _SHORT_TEXT_FIELDS:
        _check_text(name, payload.get(name), MAX_SHORT_TEXT)
    for name in _CODE_FIELDS:
        _check_text(name, payload.get(name), MAX_CODE_TEXT)
    _check_text("system_prompt", payload.get("system_prompt"), MAX_SYSTEM_PROMPT)
    _check_config("speech_config", payload.get("speech_config"))
    _check_config("handoff_config", payload.get("handoff_config"))

    speech_cfg = payload.get("speech_config") if isinstance(payload.get("speech_config"), dict) else {}
    for name in ("welcome_message", "goodbye_message", "voice_id"):
        _check_text(f"speech_config.{name}", speech_cfg.get(name), MAX_SHORT_TEXT)
    _check_text("speech_config.primary_language", speech_cfg.get("primary_language"), MAX_CODE_TEXT)
    plan = payload.get("voice_plan")
    if plan is not None and str(plan).strip().lower() not in VOICE_PLANS:
        raise FrameValidationError("voice_plan must be 'standard' or 'premium'")

    sample_rate = parse_sample_rate(payload.get("client_sample_rate"))
    duration = parse_max_call_duration(
        payload.get("max_call_duration_seconds", speech_cfg.get("max_call_duration_seconds"))
    )
    return sample_rate, duration


def bounded_code(value: Any, default: str) -> str:
    """A short status/reason code from the gateway; anything else falls back to the default."""
    if isinstance(value, str) and value.strip():
        return value.strip()[:MAX_CODE_TEXT]
    return default


def bounded_text(value: Any) -> Optional[str]:
    """Optional free text (e.g. a fallback prompt instruction), capped in length."""
    if isinstance(value, str) and value.strip():
        return value[:MAX_SHORT_TEXT]
    return None


def validate_identifier(name: str, value: Any) -> None:
    """Public wrapper for ids that arrive through query parameters or headers."""
    _check_id(name, value)
