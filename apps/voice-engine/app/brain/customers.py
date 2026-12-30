"""Per-customer settings for the response brain, read from the agent's custom_settings (no code per customer).

custom_settings.response_brain (all keys optional) -- this is the template for any new institute:
{
  "enabled": true,                 # checker on/off for this agent (default: RESPONSE_BRAIN_ENABLED env)
  "skills": true,                  # add the five speaking skills to the instructions (default: RESPONSE_BRAIN_SKILLS env)
  "allowed_phrases": ["100% placement assistance"],   # this customer really offers these; never replaced
  "blocked_phrases": ["same day admission"],          # extra phrases this customer never wants said
  "confirm": {"te-IN": "...", "en-IN": "..."}          # own wording for the "our team will confirm" line
}
Existing agents need nothing extra: their own instructions and Knowledge Base are the grounding. Add entries only
when a customer asks for a specific allowance or ban.
"""
from __future__ import annotations

import os
from dataclasses import dataclass, field
from typing import Any, Dict, List, Optional


def _env_flag(name: str) -> bool:
    return str(os.getenv(name, "false")).strip().lower() in ("1", "true", "yes", "on")


@dataclass
class CustomerRules:
    enabled: bool = False
    skills: bool = False
    allowed_phrases: List[str] = field(default_factory=list)
    blocked_phrases: List[str] = field(default_factory=list)
    confirm: Dict[str, str] = field(default_factory=dict)


def rules_for(custom_settings: Optional[Dict[str, Any]]) -> CustomerRules:
    cs = custom_settings if isinstance(custom_settings, dict) else {}
    rb = cs.get("response_brain") if isinstance(cs.get("response_brain"), dict) else {}
    as_list = lambda v: [str(x).strip().lower() for x in (v or []) if str(x).strip()]  # noqa: E731
    return CustomerRules(
        enabled=bool(rb["enabled"]) if "enabled" in rb else _env_flag("RESPONSE_BRAIN_ENABLED"),
        skills=bool(rb["skills"]) if "skills" in rb else _env_flag("RESPONSE_BRAIN_SKILLS"),
        allowed_phrases=as_list(rb.get("allowed_phrases")),
        blocked_phrases=as_list(rb.get("blocked_phrases")),
        confirm={str(k): str(v) for k, v in (rb.get("confirm") or {}).items()} if isinstance(rb.get("confirm"), dict) else {},
    )
