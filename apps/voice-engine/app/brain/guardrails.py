"""Loads config/guardrails.yaml once per process."""
from __future__ import annotations

import os
from dataclasses import dataclass, field
from functools import lru_cache
from typing import Dict, List, Tuple

import yaml

_PATH = os.path.join(os.path.dirname(__file__), "config", "guardrails.yaml")


@dataclass(frozen=True)
class Guardrails:
    promises: List[Tuple[str, ...]] = field(default_factory=list)   # each idea = its spellings (en / te / hi)
    offers: List[Tuple[str, ...]] = field(default_factory=list)
    advice: List[str] = field(default_factory=list)
    safe_phrases: List[str] = field(default_factory=list)
    negations: List[str] = field(default_factory=list)
    confirm_markers: List[str] = field(default_factory=list)
    money_words: List[str] = field(default_factory=list)
    confirm: Dict[str, str] = field(default_factory=dict)

    def confirm_line(self, language_code: str) -> str:
        return self.confirm.get(language_code) or self.confirm.get("en-IN") or "Our team will confirm that for you."


def _groups(xs) -> List[Tuple[str, ...]]:
    out = []
    for x in xs or []:
        parts = tuple(p.strip().lower() for p in str(x).split("|") if p.strip())
        if parts:
            out.append(parts)
    return out


@lru_cache(maxsize=1)
def load_guardrails(path: str = _PATH) -> Guardrails:
    with open(path, encoding="utf-8") as f:
        data = yaml.safe_load(f) or {}
    lower = lambda xs: [str(x).lower() for x in (xs or [])]  # noqa: E731
    return Guardrails(
        promises=_groups(data.get("promises")),
        offers=_groups(data.get("offers")),
        advice=lower(data.get("advice")),
        safe_phrases=sorted(lower(data.get("safe_phrases")), key=len, reverse=True),
        negations=lower(data.get("negations")),
        confirm_markers=lower(data.get("confirm_markers")),
        money_words=lower(data.get("money_words")),
        confirm={str(k): str(v) for k, v in (data.get("confirm") or {}).items()},
    )
