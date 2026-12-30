"""The five speaking skills (skills/*.txt), added once to the agent's instructions when switched on."""
from __future__ import annotations

import os
from functools import lru_cache
from typing import Any, Dict, Optional

from app.brain.customers import rules_for

_DIR = os.path.join(os.path.dirname(__file__), "skills")
_ORDER = ("management_reasoning.txt", "sales_persuasion.txt", "value_positioning.txt", "caller_mood.txt", "pronunciation_spoken.txt")
MARKER = "MANAGEMENT AND REASONING"
# Agents created with the backend's advisor prompt already carry the same guidance.
_ALREADY = (MARKER, "### ADVISOR STYLE")


@lru_cache(maxsize=1)
def skills_block() -> str:
    parts = []
    for name in _ORDER:
        with open(os.path.join(_DIR, name), encoding="utf-8") as f:
            parts.append(f.read().strip())
    return "\n\n".join(parts)


LESSONS_TITLE = "LESSONS FROM PAST CALLS"


def lessons_block(custom_settings: Optional[Dict[str, Any]]) -> str:
    """Short style lessons the call coach learned from this agent's past calls (no facts, no numbers)."""
    import re
    cs = custom_settings if isinstance(custom_settings, dict) else {}
    rb = cs.get("response_brain") if isinstance(cs.get("response_brain"), dict) else {}
    if rb.get("learn") is False:
        return ""
    out = []
    for item in (cs.get("learned_lessons") or [])[:5]:
        text = item.get("text") if isinstance(item, dict) else item
        text = re.sub(r"\d", "", str(text or ""))
        text = re.sub(r"[<>{}\[\]`#*]", "", text)
        text = " ".join(text.split())[:180]
        if len(text) >= 15:
            out.append(f"- {text}")
    if not out:
        return ""
    return (f"{LESSONS_TITLE} (style only; your instructions and verified facts above always win):\n" + "\n".join(out))


def add_skills(system_content: str, custom_settings: Optional[Dict[str, Any]]) -> str:
    lessons = lessons_block(custom_settings)
    if lessons and LESSONS_TITLE not in (system_content or ""):
        system_content = f"{system_content}\n\n{lessons}\n"
    if not rules_for(custom_settings).skills:
        return system_content
    if any(m in (system_content or "") for m in _ALREADY):
        return system_content
    return f"{system_content}\n\n{skills_block()}\n"
