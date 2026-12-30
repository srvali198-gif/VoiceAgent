"""Grammatical gender of the agent's own speech in Hindi.

Hindi verbs agree with the speaker ("मैं मदद कर सकता हूँ" for a man, "सकती हूँ" for a
woman). Fixed lines and LLM replies are written feminine by default, so an agent with a
male voice (mohit, aditya, ...) sounded like a woman talking about herself. Only first
person forms are touched: "हूँ" is used only with "मैं", and the future "-ूँगा/-ूँगी" is
first person singular too. Telugu first-person verbs carry no gender, so nothing changes.
"""
from __future__ import annotations

import re
from typing import Optional

_HU = r"(हूँ|हूं)"

_TO_MALE = [
    (re.compile(r"(\S+)ती(\s+)" + _HU), r"\1ता\2\3"),
    (re.compile(r"रही(\s+)" + _HU), r"रहा\1\2"),
    (re.compile(r"गई(\s+)" + _HU), r"गया\1\2"),
    (re.compile(r"(ूँ|ूं)गी(?![\u0900-\u0963\u0966-\u097F])"), r"\1गा"),
    (re.compile(r"(?<![\u0900-\u0963\u0966-\u097F])की(\s+)(AI\s+assistant|एआई\s+असिस्टेंट)", re.I), r"का\1\2"),
]
_TO_FEMALE = [
    (re.compile(r"(\S+)ता(\s+)" + _HU), r"\1ती\2\3"),
    (re.compile(r"रहा(\s+)" + _HU), r"रही\1\2"),
    (re.compile(r"गया(\s+)" + _HU), r"गई\1\2"),
    (re.compile(r"(ूँ|ूं)गा(?![\u0900-\u0963\u0966-\u097F])"), r"\1गी"),
    (re.compile(r"(?<![\u0900-\u0963\u0966-\u097F])का(\s+)(AI\s+assistant|एआई\s+असिस्टेंट)", re.I), r"की\1\2"),
]


def apply_self_gender(text: Optional[str], gender: Optional[str]) -> Optional[str]:
    """Rewrites the agent's first-person Hindi forms to match its voice's gender."""
    if not text or gender not in ("male", "female"):
        return text
    if not re.search(r"[ऀ-ॿ]", text):
        return text
    rules = _TO_MALE if gender == "male" else _TO_FEMALE
    for pat, rep in rules:
        text = pat.sub(rep, text)
    return text
