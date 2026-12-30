"""Phone Number Extraction and E.164 Normalization Utilities for Telephony Gateway.

Provides robust, provider-agnostic extraction and canonical E.164 normalization
for Indian (+91) and international telephone numbers, handling withheld, anonymous,
malformed, or unparseable caller numbers safely without exceptions.
"""

from __future__ import annotations

import re
from typing import Any

# Withheld / anonymous caller ID indicators
ANONYMOUS_CALLER_IDENTIFIERS = {
    "",
    "anonymous",
    "unknown",
    "withheld",
    "private",
    "restricted",
    "unavailable",
    "none",
    "null",
}


def normalize_phone_number_e164(
    raw: str | None,
    default_country_code: str = "+91",
) -> str | None:
    """Normalize a phone number string into canonical E.164 format (+<country><national>).

    Supported Indian Formats:
      - 10-digit mobile/landline: "9876543210" -> "+919876543210"
      - 11-digit STD with leading 0: "09876543210" -> "+919876543210"
      - 12-digit with 91 prefix: "919876543210" -> "+919876543210"
      - 13-char canonical E.164: "+919876543210" -> "+919876543210"
      - Formatted strings with spaces, hyphens, brackets, dots:
        "+91 98765-43210", "(040) 41893634" -> normalized "+91..."

    Supported International Formats:
      - Canonical international with '+': "+14155552671", "+442071838750" (7 to 15 digits)
      - International exit prefix '00': "0014155552671" -> "+14155552671"

    Withheld / Missing / Malformed Handling:
      - None, empty string, whitespace -> None
      - "anonymous", "unknown", "withheld", "private", "restricted" -> None
      - Unparseable strings, non-numeric strings, invalid lengths -> None

    Returns:
      Canonical E.164 string (e.g. "+919876543210") if valid, else None.
    """
    if raw is None:
        return None

    cleaned_raw = str(raw).strip()
    if not cleaned_raw:
        return None

    lower_raw = cleaned_raw.lower()
    if lower_raw in ANONYMOUS_CALLER_IDENTIFIERS:
        return None

    # Strip formatting characters: spaces, hyphens, parentheses, dots
    stripped = re.sub(r"[\s\-\(\)\.]", "", cleaned_raw)
    if not stripped:
        return None

    # Check for international exit prefix '00' (e.g. 0014155552671 -> +14155552671)
    if stripped.startswith("00") and len(stripped) >= 9 and stripped[2:].isdigit():
        stripped = f"+{stripped[2:]}"

    candidate: str | None = None
    # Handle Indian numbers (+91, 91, 0, or 10 digits)
    if stripped.startswith("+91"):
        digits_after_cc = stripped[3:]
        if digits_after_cc.isdigit() and len(digits_after_cc) == 10:
            candidate = f"+91{digits_after_cc}"
    elif stripped.startswith("91") and len(stripped) == 12 and stripped.isdigit():
        candidate = f"+{stripped}"
    elif stripped.startswith("0") and len(stripped) == 11 and stripped[1:].isdigit():
        candidate = f"+91{stripped[1:]}"
    elif len(stripped) == 10 and stripped.isdigit():
        candidate = f"+91{stripped}"
    elif stripped.startswith("+"):
        digits_only = stripped[1:]
        # ITU-T E.164: max 15 digits, min 7 digits for international numbers
        if digits_only.isdigit() and 7 <= len(digits_only) <= 15:
            candidate = stripped

    if candidate and is_valid_e164(candidate) and set(candidate[1:]) != {"0"}:
        return candidate
    return None


def is_valid_e164(phone: str | None) -> bool:
    """Validate whether a phone number string is in valid canonical E.164 format."""
    if not phone or not isinstance(phone, str):
        return False
    # E.164: '+' followed by 7 to 15 digits, no leading zero after '+'
    return bool(re.fullmatch(r"^\+[1-9]\d{6,14}$", phone.strip()))


def extract_caller_number(data: dict[str, Any]) -> str | None:
    """Extract raw caller phone number from telephony provider webhook/event dictionary.

    Checks standard carrier keys in priority order:
      1. CallFrom
      2. from_number
      3. From
      4. from
      5. Caller
      6. caller
      7. callFrom
    """
    for key in (
        "CallFrom",
        "from_number",
        "From",
        "from",
        "Caller",
        "caller",
        "callFrom",
    ):
        val = data.get(key)
        if val is not None:
            s_val = str(val).strip()
            if s_val and s_val.lower() not in ANONYMOUS_CALLER_IDENTIFIERS:
                return s_val
    return None


def extract_called_did(data: dict[str, Any]) -> str | None:
    """Extract destination called DID from telephony provider webhook/event dictionary.

    Checks standard carrier keys in priority order:
      1. To
      2. CallTo
      3. Called
      4. called
      5. to_number
      6. ExoPhone
      7. exophone
      8. DialWhomNumber
      9. dial_whom_number
      10. to
      11. callTo
    """
    for key in (
        "To",
        "CallTo",
        "Called",
        "called",
        "to_number",
        "ExoPhone",
        "exophone",
        "DialWhomNumber",
        "dial_whom_number",
        "to",
        "callTo",
    ):
        val = data.get(key)
        if val is not None:
            s_val = str(val).strip()
            if s_val:
                return s_val
    return None
