"""Spoken-text preparation for the Premium (ElevenLabs) voice.

The Sarvam path already runs SpeechTextNormalizer; ElevenLabs got the LLM text raw, so
"₹45,000", "SOC & SIEM", "KPHB" or "040 6789 4321" were read the way they are written.
This turns them into what a counsellor would say, per language (en / hi). Telugu stays
on Sarvam for Premium, so it is not handled here.

Only the text sent to ElevenLabs changes; the transcript keeps the original wording.
"""
from __future__ import annotations

import re
from typing import Dict, List, Tuple

from app.conversation.fee_answer import spoken_amount
from app.tts.text_normalizer import SpeechTextNormalizer

# Letters read one by one. Hyphens make ElevenLabs spell them ("S-O-C") without long pauses.
_SPELL = ["SOC", "KPHB", "AWS", "GST", "EMI", "API", "APIs", "PDF", "SQL", "AI",
          # hospital
          "OPD", "ICU", "ENT", "ECG", "MRI", "CT", "TPA", "TPAs", "CBC", "BMI", "TMT", "DLF", "GVK", "BP"]
# Acronyms said as a word.
_WORDS: Dict[str, str] = {"SIEM": "seem", "NumPy": "Num Pie", "pandas": "pandas", "Django": "Jango"}

_EN_DIGITS = ["zero", "one", "two", "three", "four", "five", "six", "seven", "eight", "nine"]
_HI_DIGITS = ["शून्य", "एक", "दो", "तीन", "चार", "पाँच", "छह", "सात", "आठ", "नौ"]

# A phone-like run: 10+ digits, optionally grouped by spaces/hyphens, optional +91.
_PHONE = re.compile(r"(?<![\d,])(\+?91[\s-]?)?((?:\d[\s-]?){9,12}\d)(?!\d|,\d)")
# Hyderabad PIN codes (5xxxxx) are read digit by digit.
_PIN = re.compile(r"(?<![\d,])(5\d{5})(?!\d|,\d)")
# Money: ₹ / Rs / INR before, or rupees/रुपये after, Indian or western grouping.
_MONEY_BEFORE = re.compile(r"(?:₹|\bRs\.?|\bINR)\s*(\d{1,3}(?:,\d{2,3})+|\d+)(?:\s*/-)?(?:\s*(?:rupees|रुपये|रुपए))?", re.IGNORECASE)
_MONEY_AFTER = re.compile(r"(?<![\d.])(\d{1,3}(?:,\d{2,3})+|\d{4,})\s*(rupees|रुपये|रुपए|रुपयों)", re.IGNORECASE)
_PERCENT = re.compile(r"(\d+)\s*%")


def _lang(language_code: str) -> str:
    return (language_code or "en").split("-")[0].lower()


def _digits_spoken(digits: str, lang: str) -> str:
    names = _HI_DIGITS if lang == "hi" else _EN_DIGITS
    groups = [g for g in re.split(r"[\s-]+", digits.strip()) if g]
    return ", ".join(" ".join(names[int(d)] for d in g) for g in groups)


def _amount_words(raw: str, lang: str) -> str:
    n = int(raw.replace(",", ""))
    words = spoken_amount(n, lang)
    return words or raw


def premium_speech_text(text: str, language_code: str = "en-IN") -> str:
    if not text:
        return text
    lang = _lang(language_code)
    if lang not in ("en", "hi"):
        return text
    out = SpeechTextNormalizer.normalize_for_speech(text, language_code)
    rupees = "रुपये" if lang == "hi" else "rupees"

    # Phone numbers first, so their digit groups are not read as amounts.
    def _phone(m: re.Match) -> str:
        prefix = "plus nine one, " if (m.group(1) and lang == "en") else ("प्लस नौ एक, " if m.group(1) else "")
        return prefix + _digits_spoken(m.group(2), lang)

    out = _PHONE.sub(_phone, out)
    out = _PIN.sub(lambda m: _digits_spoken(m.group(1), lang), out)
    out = _MONEY_BEFORE.sub(lambda m: f"{_amount_words(m.group(1), lang)} {rupees}", out)
    out = _MONEY_AFTER.sub(lambda m: f"{_amount_words(m.group(1), lang)} {m.group(2)}", out)
    # Any other grouped number ("28,000 to ...", "1,25,000") in words, so Indian lakh grouping
    # and Hindi sentences are read correctly.
    out = re.sub(r"(?<![\d.])(\d{1,3}(?:,\d{2,3})+)(?![\d])", lambda m: _amount_words(m.group(1), lang), out)
    out = _PERCENT.sub(lambda m: f"{m.group(1)} {'प्रतिशत' if lang == 'hi' else 'percent'}", out)

    out = re.sub(r"\s*&\s*", " और " if lang == "hi" else " and ", out)
    for word, said in _WORDS.items():
        out = re.sub(rf"\b{re.escape(word)}\b", said, out)
    for acr in _SPELL:
        spelled = "-".join(acr.rstrip("s")) + ("s" if acr.endswith("s") and acr != "AWS" else "")
        out = re.sub(rf"(?<![\w-]){re.escape(acr)}(?![\w-])", spelled, out)
    out = re.sub(r"\bFull-Stack\b", "Full Stack", out)
    return re.sub(r"\s+", " ", out).strip()
