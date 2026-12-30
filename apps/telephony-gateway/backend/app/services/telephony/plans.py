"""Standard and Premium calling plans.

The plan comes from Supabase: resolve-did returns "plan" (agent
custom_settings["plan"] pin, else the organization's credit_wallets.plan).
Only when the backend sends no plan does the dialled number decide: a number
listed in EXOTEL_PREMIUM_EXOPHONES is Premium, every other number is Standard.

- Standard: Sarvam voice, the main Exotel account (EXOTEL_*).
- Premium: ElevenLabs voice (voice_plan="premium" in session.start), its own
  Exotel account (EXOTEL_PREMIUM_*) for transfers and hang-ups.
"""
from __future__ import annotations

import re

from backend.app.services.telephony.config import TelephonySettings

STANDARD = "standard"
PREMIUM = "premium"


def _last10(number: str | None) -> str:
    digits = re.sub(r"\D", "", number or "")
    return digits[-10:]


def premium_numbers(settings: TelephonySettings) -> set[str]:
    return {
        _last10(n)
        for n in (settings.exotel_premium_exophones or "").split(",")
        if _last10(n)
    }


def voice_plan_for_did(settings: TelephonySettings, did: str | None) -> str:
    """Plan for a call that came in on `did` (any format: 0404..., +91404..., 91404...)."""
    key = _last10(did)
    return PREMIUM if key and key in premium_numbers(settings) else STANDARD


def premium_exotel_configured(settings: TelephonySettings) -> bool:
    return bool(
        settings.exotel_premium_account_sid.strip()
        and settings.exotel_premium_api_key.get_secret_value().strip()
        and settings.exotel_premium_api_token.get_secret_value().strip()
    )


def settings_for_plan(settings: TelephonySettings, plan: str) -> TelephonySettings:
    """Telephony settings whose EXOTEL_* fields point at the plan's Exotel account.

    Premium without its own credentials falls back to the standard account, so a
    half-configured server keeps working.
    """
    if plan != PREMIUM or not premium_exotel_configured(settings):
        return settings
    first_number = next(
        (n.strip() for n in (settings.exotel_premium_exophones or "").split(",") if n.strip()),
        settings.exotel_exophone,
    )
    return settings.model_copy(
        update={
            "exotel_account_sid": settings.exotel_premium_account_sid.strip(),
            "exotel_api_key": settings.exotel_premium_api_key,
            "exotel_api_token": settings.exotel_premium_api_token,
            "exotel_exophone": first_number,
            "exotel_base_url": (settings.exotel_premium_base_url or settings.exotel_base_url).rstrip("/"),
        }
    )
