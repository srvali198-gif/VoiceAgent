"""Provider credit / quota / auth failures: detect, log loudly, alert once.

On 11 Dec the Sarvam account ran out of credits twice. Sarvam TTS answered HTTP 402
"No credits available", STT said "quota_exceeded: Credits exhausted", and callers
heard dead air. This module:

- classify_provider_failure(): turns an error text / status into one of
  "credits_exhausted", "auth_failed" (or None for ordinary errors such as a 429 rate
  limit or a timeout, which retry/fallback already handle).
- report_provider_failure(): logs one CRITICAL line that is easy to alert on,

      [PROVIDER_OUTAGE] provider=sarvam service=tts kind=credits_exhausted ...

  and, if PROVIDER_ALERT_WEBHOOK_URL is set, POSTs a JSON alert to it (Slack
  incoming-webhook compatible: it has a "text" field). Alerts for the same
  provider+kind are sent at most once per PROVIDER_ALERT_MIN_INTERVAL_S (600 s).
- ProviderBalanceMonitor: a periodic check for providers that expose a balance.
  Sarvam has no balance API (its docs only show "Credits Left" in the dashboard), so
  for Sarvam the alert fires on the first 402. ElevenLabs exposes
  GET /v1/user/subscription (character_count / character_limit); the monitor alerts
  when the remaining share drops below PROVIDER_LOW_BALANCE_RATIO (default 0.2).
"""
from __future__ import annotations

import asyncio
import json
import logging
import os
import re
import socket
import time
from typing import Any, Dict, Optional, Tuple

logger = logging.getLogger(__name__)

CREDITS_EXHAUSTED = "credits_exhausted"
AUTH_FAILED = "auth_failed"
LOW_BALANCE = "low_balance"

_CREDIT_PATTERNS = re.compile(
    r"no credits|credits? (?:are |is )?(?:exhausted|depleted|available: ?0)|insufficient[_ ]quota|"
    r"insufficient[_ ](?:credits|balance|funds)|out of credits|payment[_ ]required|"
    r"exceeds your quota|character limit|\bHTTP 402\b|\b402\b[:)]",
    re.IGNORECASE,
)
_AUTH_PATTERNS = re.compile(
    r"SARVAM_AUTH_FAILED|invalid[_ ]api[_ ]key|unauthori[sz]ed|forbidden|"
    r"(?:returned|error|failed with|HTTP)\s*\(?(?:401|403)\b",
    re.IGNORECASE,
)


def classify_provider_failure(error: Any, status_code: Optional[int] = None) -> Optional[str]:
    """Return CREDITS_EXHAUSTED, AUTH_FAILED or None for an exception / error text."""
    code = getattr(error, "code", None)
    if code == "SARVAM_CREDITS_EXHAUSTED":
        return CREDITS_EXHAUSTED
    text = str(error or "")
    # A plain rate limit (429) is retried elsewhere; it is not an outage.
    if (status_code == 429 or re.search(r"\b429\b|rate[_ ]limit", text, re.IGNORECASE)) and not re.search(
        r"credit|insufficient", text, re.IGNORECASE
    ):
        return None
    if status_code == 402 or _CREDIT_PATTERNS.search(text):
        return CREDITS_EXHAUSTED
    if code == "SARVAM_AUTH_FAILED" or status_code in (401, 403) or _AUTH_PATTERNS.search(text):
        return AUTH_FAILED
    return None


_last_alert: Dict[Tuple[str, str], float] = {}
_outage_counts: Dict[Tuple[str, str], int] = {}


def _alert_settings() -> Tuple[Optional[str], float]:
    url = (os.getenv("PROVIDER_ALERT_WEBHOOK_URL") or "").strip() or None
    try:
        interval = float(os.getenv("PROVIDER_ALERT_MIN_INTERVAL_S", "600"))
    except ValueError:
        interval = 600.0
    return url, interval


def outage_count(provider: str, kind: str) -> int:
    return _outage_counts.get((provider, kind), 0)


def reset_alert_state() -> None:
    """Tests only."""
    _last_alert.clear()
    _outage_counts.clear()


def report_provider_failure(
    provider: str,
    service: str,
    kind: str,
    detail: str = "",
    session_id: Optional[str] = None,
) -> bool:
    """Log the CRITICAL [PROVIDER_OUTAGE] line and fire the alert hook (throttled).

    Returns True when an alert was dispatched to the webhook.
    """
    key = (provider, kind)
    _outage_counts[key] = _outage_counts.get(key, 0) + 1
    detail = (detail or "")[:300].replace("\n", " ")
    logger.critical(
        f"[PROVIDER_OUTAGE] provider={provider} service={service} kind={kind} "
        f"session_id={session_id or '-'} count={_outage_counts[key]} detail='{detail}'"
    )
    url, interval = _alert_settings()
    now = time.monotonic()
    if not url:
        return False
    if key in _last_alert and now - _last_alert[key] < interval:
        return False
    _last_alert[key] = now
    payload = build_alert_payload(provider, service, kind, detail, session_id)
    try:
        loop = asyncio.get_running_loop()
        loop.create_task(_post_alert(url, payload), name=f"provider_alert_{provider}_{kind}")
    except RuntimeError:
        # No running loop (sync caller): send inline, best effort.
        try:
            asyncio.run(_post_alert(url, payload))
        except Exception as e:  # pragma: no cover
            logger.error(f"[PROVIDER_ALERT_FAILED] {e}")
    return True


def build_alert_payload(
    provider: str, service: str, kind: str, detail: str = "", session_id: Optional[str] = None
) -> Dict[str, Any]:
    what = {
        CREDITS_EXHAUSTED: "is OUT OF CREDITS",
        AUTH_FAILED: "rejected the API key",
        LOW_BALANCE: "is running LOW on credits",
    }.get(kind, kind)
    host = socket.gethostname()
    action = (
        "Calls are being ended with an apology until it is fixed. Top up / fix the key now."
        if kind != LOW_BALANCE else "Top up before it reaches zero."
    )
    return {
        "text": f":rotating_light: CallWise voice engine: {provider} {service} {what}. {action} ({host})",
        "provider": provider,
        "service": service,
        "kind": kind,
        "detail": detail,
        "session_id": session_id,
        "host": host,
        "ts": int(time.time()),
    }


async def _post_alert(url: str, payload: Dict[str, Any]) -> None:
    try:
        import httpx

        async with httpx.AsyncClient(timeout=5.0) as client:
            resp = await client.post(url, json=payload)
        if resp.status_code >= 300:
            logger.error(f"[PROVIDER_ALERT_FAILED] webhook returned {resp.status_code}")
        else:
            logger.info(f"[PROVIDER_ALERT_SENT] provider={payload['provider']} kind={payload['kind']}")
    except Exception as e:
        logger.error(f"[PROVIDER_ALERT_FAILED] {e}")


class ProviderBalanceMonitor:
    """Periodic low-balance check (ElevenLabs only; Sarvam has no balance API)."""

    def __init__(self, elevenlabs_api_key: Optional[str], interval_s: float = 900.0,
                 low_ratio: float = 0.2, base_url: str = "https://api.elevenlabs.io"):
        self.elevenlabs_api_key = elevenlabs_api_key
        self.interval_s = interval_s
        self.low_ratio = low_ratio
        self.base_url = base_url.rstrip("/")
        self._task: Optional[asyncio.Task] = None

    @classmethod
    def from_env(cls, elevenlabs_api_key: Optional[str]) -> "ProviderBalanceMonitor":
        def _f(name: str, default: float) -> float:
            try:
                return float(os.getenv(name, str(default)))
            except ValueError:
                return default
        return cls(
            elevenlabs_api_key,
            interval_s=_f("PROVIDER_BALANCE_CHECK_INTERVAL_S", 900.0),
            low_ratio=_f("PROVIDER_LOW_BALANCE_RATIO", 0.2),
        )

    @staticmethod
    def remaining_ratio(subscription: Dict[str, Any]) -> Optional[float]:
        used = subscription.get("character_count")
        limit = subscription.get("character_limit")
        if not isinstance(used, (int, float)) or not isinstance(limit, (int, float)) or limit <= 0:
            return None
        return max(0.0, (limit - used) / limit)

    async def check_elevenlabs(self) -> Optional[float]:
        if not self.elevenlabs_api_key:
            return None
        import httpx

        try:
            async with httpx.AsyncClient(timeout=8.0) as client:
                resp = await client.get(
                    f"{self.base_url}/v1/user/subscription",
                    headers={"xi-api-key": self.elevenlabs_api_key},
                )
        except Exception as e:
            logger.warning(f"[PROVIDER_BALANCE] elevenlabs check failed: {e}")
            return None
        if resp.status_code != 200:
            kind = classify_provider_failure(resp.text, resp.status_code)
            if kind == CREDITS_EXHAUSTED:
                report_provider_failure("elevenlabs", "balance", kind, resp.text)
            else:
                # e.g. the key lacks the user_read permission: say so once, not an outage.
                logger.warning(
                    f"[PROVIDER_BALANCE] elevenlabs subscription check HTTP {resp.status_code} "
                    f"(key may lack user_read permission): {resp.text[:150]}"
                )
            return None
        ratio = self.remaining_ratio(resp.json())
        if ratio is None:
            return None
        logger.info(f"[PROVIDER_BALANCE] provider=elevenlabs remaining={ratio:.0%}")
        if ratio <= 0.0:
            report_provider_failure("elevenlabs", "balance", CREDITS_EXHAUSTED, "0 characters left")
        elif ratio < self.low_ratio:
            report_provider_failure("elevenlabs", "balance", LOW_BALANCE, f"{ratio:.0%} of characters left")
        return ratio

    async def run_forever(self) -> None:
        while True:
            await self.check_elevenlabs()
            await asyncio.sleep(self.interval_s)

    def start(self) -> None:
        if self.elevenlabs_api_key and self._task is None:
            self._task = asyncio.get_running_loop().create_task(self.run_forever(), name="provider_balance_monitor")

    def stop(self) -> None:
        if self._task:
            self._task.cancel()
            self._task = None
