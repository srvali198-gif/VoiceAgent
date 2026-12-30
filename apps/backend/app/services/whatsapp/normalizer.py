"""
Edu-Voice-Ai - WhatsApp Phone Number Normalizer
Validates and normalizes phone numbers to standard E.164 format.
"""

import re
from typing import Optional


def normalize_to_e164(phone: Optional[str], default_country_code: str = "+91") -> str:
    """
    Normalizes a phone number string to compact E.164 (e.g. '+919876543210').
    Removes whitespace, hyphens, parentheses, and leading zeros.
    Raises ValueError if the number cannot be normalized.
    """
    if not phone or not isinstance(phone, str):
        raise ValueError("Phone number must be a non-empty string.")

    # Remove all formatting characters except leading '+'
    cleaned = re.sub(r"[^\d+]", "", phone.strip())

    if not cleaned:
        raise ValueError("Phone number contains no digits.")

    # If already starts with '+', validate length
    if cleaned.startswith("+"):
        digits = cleaned[1:]
        if len(digits) < 10 or len(digits) > 15:
            raise ValueError(f"Invalid E.164 phone number length ({len(digits)} digits): {phone}")
        return cleaned

    # Leading '0' (common Indian STD/mobile dialing format)
    if cleaned.startswith("0"):
        cleaned = cleaned[1:]

    # If starts with '91' and has 12 digits, prepend '+'
    if cleaned.startswith("91") and len(cleaned) == 12:
        return f"+{cleaned}"

    # If exactly 10 digits (standard Indian mobile/landline)
    if len(cleaned) == 10:
        cc = default_country_code if default_country_code.startswith("+") else f"+{default_country_code}"
        return f"{cc}{cleaned}"

    # Fallback: if between 11 and 15 digits, prepend '+'
    if 10 <= len(cleaned) <= 15:
        return f"+{cleaned}"

    raise ValueError(f"Cannot normalize phone number to E.164: {phone}")
