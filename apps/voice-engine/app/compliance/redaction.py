"""Remove sensitive data from caller speech before the LLM, logs, transcripts or storage see it.

Covers: Aadhaar (12 digits, Verhoeff check), card numbers (13-19 digits, Luhn check),
PAN, OTPs / PINs / CVV / passwords (only next to those words), and bank account
numbers (only next to "account"). A ten-digit mobile number is left alone, because
a caller may volunteer it as a callback number.

LAWYER/ENGINEERING: speech-to-text may write numbers as words ("nine eight ...")
or split them across turns; those cases are not caught here. The prompt also tells
the agent never to ask for or repeat such data.
"""
import re
from typing import List, Tuple

REDACTED = "[redacted]"

_VERHOEFF_D = [
    [0, 1, 2, 3, 4, 5, 6, 7, 8, 9], [1, 2, 3, 4, 0, 6, 7, 8, 9, 5],
    [2, 3, 4, 0, 1, 7, 8, 9, 5, 6], [3, 4, 0, 1, 2, 8, 9, 5, 6, 7],
    [4, 0, 1, 2, 3, 9, 5, 6, 7, 8], [5, 9, 8, 7, 6, 0, 4, 3, 2, 1],
    [6, 5, 9, 8, 7, 1, 0, 4, 3, 2], [7, 6, 5, 9, 8, 2, 1, 0, 4, 3],
    [8, 7, 6, 5, 9, 3, 2, 1, 0, 4], [9, 8, 7, 6, 5, 4, 3, 2, 1, 0],
]
_VERHOEFF_P = [
    [0, 1, 2, 3, 4, 5, 6, 7, 8, 9], [1, 5, 7, 6, 2, 8, 3, 0, 9, 4],
    [5, 8, 0, 3, 7, 9, 6, 1, 4, 2], [8, 9, 1, 6, 0, 4, 3, 5, 2, 7],
    [9, 4, 5, 3, 1, 2, 6, 8, 7, 0], [4, 2, 8, 6, 5, 7, 3, 9, 0, 1],
    [2, 7, 9, 3, 8, 0, 6, 4, 1, 5], [7, 0, 4, 6, 9, 1, 3, 2, 5, 8],
]


def verhoeff_valid(digits: str) -> bool:
    c = 0
    for i, ch in enumerate(reversed(digits)):
        c = _VERHOEFF_D[c][_VERHOEFF_P[i % 8][int(ch)]]
    return c == 0


def luhn_valid(digits: str) -> bool:
    total = 0
    for i, ch in enumerate(reversed(digits)):
        d = int(ch)
        if i % 2 == 1:
            d *= 2
            if d > 9:
                d -= 9
        total += d
    return total % 10 == 0


# Runs of digits, allowing spaces or dashes between groups ("1234 5678 9012").
_DIGIT_RUN = re.compile(r"(?<![\w])(?:\d[ \-]?){3,22}\d(?![\w])")
_PAN = re.compile(r"\b[A-Za-z]{5}\d{4}[A-Za-z]\b")

_AADHAAR_WORDS = re.compile(r"aadha+r|aadha+ar|adhar|uid\b|आधार|ఆధార్", re.IGNORECASE)
_SECRET_WORDS = re.compile(
    r"\b(?:otp|one[\s-]?time[\s-]?password|pin|upi\s*pin|atm\s*pin|cvv|cvc|password|passcode)\b"
    r"|ओटीपी|पासवर्ड|पिन|ఓటీపీ|పాస్‌?వర్డ్|పిన్",
    re.IGNORECASE,
)
_ACCOUNT_WORDS = re.compile(r"\b(?:account|a/c|acct|khata)\b|खाता|अकाउंट|ఖాతా|అకౌంట్", re.IGNORECASE)
# "my password is hunter2" -> redact the word after the keyword too.
_SECRET_VALUE = re.compile(
    r"(\b(?:password|passcode|pin|otp|cvv)\b\s*(?:is|:|=|हे|है|అంటే)?\s*)(\S+)",
    re.IGNORECASE,
)


def _context(text: str, start: int, end: int, width: int = 40) -> str:
    return text[max(0, start - width): end + width]


def _is_mobile(digits: str) -> bool:
    if len(digits) == 10 and digits[0] in "6789":
        return True
    if len(digits) == 12 and digits.startswith("91") and digits[2] in "6789":
        return True
    if len(digits) == 11 and digits.startswith("0") and digits[1] in "6789":
        return True
    return False


def redact(text: str) -> Tuple[str, List[str]]:
    """Return (redacted_text, kinds_found). kinds_found never contains the values."""
    if not text:
        return text, []
    kinds: List[str] = []
    out = text

    def digit_sub(m: re.Match) -> str:
        raw = m.group(0)
        digits = re.sub(r"\D", "", raw)
        ctx = _context(text, m.start(), m.end())
        n = len(digits)
        if _SECRET_WORDS.search(ctx) and 3 <= n <= 8:
            kinds.append("otp_or_pin")
            return REDACTED
        if n == 12 and (_AADHAAR_WORDS.search(ctx) or (digits[0] in "23456789" and verhoeff_valid(digits) and not _is_mobile(digits))):
            kinds.append("aadhaar")
            return REDACTED
        if 13 <= n <= 19 and luhn_valid(digits):
            kinds.append("card_number")
            return REDACTED
        if 9 <= n <= 18 and _ACCOUNT_WORDS.search(ctx) and not _is_mobile(digits):
            kinds.append("bank_account")
            return REDACTED
        return raw

    out = _DIGIT_RUN.sub(digit_sub, out)

    def pan_sub(m: re.Match) -> str:
        kinds.append("pan")
        return REDACTED

    out = _PAN.sub(pan_sub, out)

    def secret_sub(m: re.Match) -> str:
        value = m.group(2)
        if value == REDACTED or value.startswith("[redacted"):
            return m.group(0)
        kinds.append("secret")
        return m.group(1) + REDACTED

    out = _SECRET_VALUE.sub(secret_sub, out)
    return out, kinds
