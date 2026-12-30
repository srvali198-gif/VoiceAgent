"""Per-agent voice picked in the dashboard (agent config custom_settings.agent_voice).

    {"provider": "sarvam", "speaker": "neha", "pace": 1.0}            # named library voice
    {"provider": "sarvam", "cloned_voice_id": "<id>", "pace": 1.0}    # "Clone a New Voice"
    {"provider": "elevenlabs", "voice_id": "<id>"}                     # ElevenLabs voice

Order: agent voice > plan x language routing table > default Sarvam voice.
An agent with no (or an invalid) selection keeps the routing table exactly as before.
"""
from __future__ import annotations

import re
from dataclasses import dataclass
from typing import Any, Optional

# Sarvam bulbul:v3 named speakers (multilingual: en/hi/te). "anushka"/"arya" are not v3 speakers.
SARVAM_V3_SPEAKERS = frozenset({  # same list as shield-backend app/services/voice_catalog.py
    "aayan", "aditya", "advait", "amit", "anand", "ashutosh", "dev", "gokul", "ishita",
    "kabir", "kavitha", "kavya", "manan", "mani", "mohit", "neha", "pooja", "priya",
    "rahul", "ratan", "rehan", "ritu", "rohan", "roopa", "rupali", "shreya", "shruti",
    "shubh", "simran", "soham", "suhani", "sumit", "sunny", "tanya", "tarun", "varun", "vijay",
})
SARVAM_VOICE_MODEL = "bulbul:v3"
PACE_MIN, PACE_MAX = 0.5, 2.0
# bulbul:v3 ranges (docs.sarvam.ai bulbul-v3-best-practices): pitch -0.5..0.5 (0 default),
# loudness 0.1..2.5 (1 default), temperature 0.01..1.0 (0.6 default = expressiveness).
PITCH_MIN, PITCH_MAX = -0.5, 0.5
LOUDNESS_MIN, LOUDNESS_MAX = 0.3, 2.0
TEMPERATURE_MIN, TEMPERATURE_MAX = 0.1, 1.0
_DEFAULTS = {"pitch": 0.0, "loudness": 1.0, "temperature": 0.6}


@dataclass(frozen=True)
class AgentVoice:
    provider: str                      # "sarvam" | "elevenlabs"
    speaker: Optional[str] = None      # Sarvam named speaker
    cloned_voice_id: Optional[str] = None
    elevenlabs_voice_id: Optional[str] = None
    pace: Optional[float] = None
    persona_name: Optional[str] = None  # the name the agent says ("Mohit"); see apply_spoken_name()
    persona_gender: Optional[str] = None  # "male" | "female": grammar of self-reference in hi/te
    pitch: Optional[float] = None
    loudness: Optional[float] = None
    temperature: Optional[float] = None  # "expressiveness" in the dashboard

    @property
    def voice_params(self) -> dict:
        """Non-default bulbul:v3 adjustments to send with each Sarvam request."""
        out = {}
        # temperature is parsed but not sent: measured 16 Dec, it made no repeatable
        # difference on bulbul:v3, so the dashboard has no slider for it.
        for key in ("pitch", "loudness"):
            val = getattr(self, key)
            if val is not None and abs(val - _DEFAULTS[key]) > 1e-6:
                out[key] = round(val, 2)
        return out

    @property
    def cache_tag(self) -> str:
        """Added to TTS cache keys so a pace/pitch/... change is not served from old audio."""
        tag = f"@pace{self.pace:.2f}" if self.pace is not None and abs(self.pace - 1.0) > 1e-6 else ""
        for key, val in self.voice_params.items():
            tag += f"@{key}{val:.2f}"
        return tag


def _clamp(raw: Any, lo: float, hi: float) -> Optional[float]:
    try:
        v = float(raw)
    except (TypeError, ValueError):
        return None
    if v != v:  # NaN
        return None
    return max(lo, min(hi, v))


def _pace(raw: Any) -> Optional[float]:
    try:
        v = float(raw)
    except (TypeError, ValueError):
        return None
    return max(PACE_MIN, min(PACE_MAX, v))


_NAME_OK = re.compile(r"^[^\W\d_][\w .'-]{0,39}$", re.UNICODE)


def _persona(raw: Any) -> Optional[str]:
    name = " ".join(str(raw or "").split())
    return name if name and _NAME_OK.match(name) else None


# Male bulbul:v3 speakers (same genders as shield-backend voice_catalog). Used when the
# stored agent_voice has no persona_gender (voices picked before 16 Dec).
SARVAM_V3_MALE_SPEAKERS = frozenset({
    "aayan", "aditya", "advait", "amit", "anand", "ashutosh", "dev", "gokul", "kabir",
    "manan", "mani", "mohit", "rahul", "ratan", "rehan", "rohan", "shubh", "soham",
    "sumit", "sunny", "tarun", "varun", "vijay",
})


def speaker_gender(speaker: Optional[str]) -> Optional[str]:
    s = (speaker or "").strip().lower()
    if not s or s not in SARVAM_V3_SPEAKERS:
        return None
    return "male" if s in SARVAM_V3_MALE_SPEAKERS else "female"


def parse_agent_voice(raw: Any) -> Optional[AgentVoice]:
    """Return the agent's selected voice, or None when nothing usable is selected."""
    if not isinstance(raw, dict):
        return None
    provider = str(raw.get("provider") or "sarvam").strip().lower()
    pace = _pace(raw.get("pace"))
    persona = _persona(raw.get("persona_name"))
    g = str(raw.get("persona_gender") or "").strip().lower()
    gender = g if g in ("male", "female") else None
    if provider == "sarvam":
        cloned = str(raw.get("cloned_voice_id") or "").strip()
        if cloned:
            return AgentVoice(provider="sarvam", cloned_voice_id=cloned, pace=pace, persona_gender=gender, persona_name=persona)
        speaker = str(raw.get("speaker") or "").strip().lower()
        if speaker in SARVAM_V3_SPEAKERS:
            return AgentVoice(
                provider="sarvam", speaker=speaker, pace=pace,
                persona_gender=gender or speaker_gender(speaker), persona_name=persona or speaker.title(),
                pitch=_clamp(raw.get("pitch"), PITCH_MIN, PITCH_MAX),
                loudness=_clamp(raw.get("loudness"), LOUDNESS_MIN, LOUDNESS_MAX),
                temperature=_clamp(raw.get("temperature"), TEMPERATURE_MIN, TEMPERATURE_MAX),
            )
        return None
    if provider == "elevenlabs":
        vid = str(raw.get("voice_id") or raw.get("elevenlabs_voice_id") or "").strip()
        return AgentVoice(provider="elevenlabs", elevenlabs_voice_id=vid, persona_gender=gender, persona_name=persona) if vid else None
    return None


# ---------------------------------------------------------------------------
# Spoken name follows the picked voice ("mohit" -> the agent calls itself "Mohit")
# ---------------------------------------------------------------------------

def identity_directive(name: str, gender: Optional[str] = None) -> str:
    text = (
        f"IDENTITY (highest priority, overrides any other name below): Your name is {name}. "
        f"Always introduce yourself and refer to yourself ONLY as {name}. Never use any other name for yourself."
    )
    if gender == "male":
        text += (" You are a man: in Hindi always use masculine forms for yourself ('कर सकता हूँ', 'बता रहा हूँ', "
                 "'करूँगा', 'का AI assistant'), never feminine ones ('सकती हूँ', 'रही हूँ', 'की AI assistant').")
    elif gender == "female":
        text += " You are a woman: in Hindi and Telugu use feminine forms for yourself (for example 'सकती हूँ')."
    return text


def _first_name(agent_label: Optional[str]) -> str:
    parts = re.split(r"\s+[-\u2013|]\s+", (agent_label or "").strip(), maxsplit=1)
    return parts[0].strip() if parts and parts[0].strip() else ""


def _swap_name(text: Optional[str], old: str, new: str) -> Optional[str]:
    if not text or not old or old.lower() == new.lower():
        return text
    return re.sub(rf"(?<![\w]){re.escape(old)}(?![\w])", new, text, flags=re.IGNORECASE)


_NAME_VAR = re.compile(r"\{\{?\s*agent_name\s*\}?\}")


def _fill_name(text: Optional[str], name: Optional[str]) -> Optional[str]:
    """Fills the {agent_name} / {{agent_name}} placeholder in a prompt or greeting."""
    if not text or not name:
        return text
    return _NAME_VAR.sub(name, text)


def apply_spoken_name(
    voice: Optional[AgentVoice],
    agent_label: Optional[str],
    system_prompt: Optional[str],
    greeting: Optional[str],
):
    """Rename the agent after its picked voice.

    Returns (agent_label, system_prompt, greeting, spoken_name). With no picked voice or
    no persona name, everything comes back unchanged and spoken_name is the old first name.
    "Sana - Sunrise Hospital" + mohit -> "Mohit - Sunrise Hospital"; the old first name
    in the prompt/greeting is replaced and an identity directive is put first in the prompt.
    """
    old = _first_name(agent_label)
    name = voice.persona_name if voice is not None else None
    if not name:
        return agent_label, _fill_name(system_prompt, old), _fill_name(greeting, old), old
    system_prompt, greeting = _fill_name(system_prompt, name), _fill_name(greeting, name)
    rest = re.split(r"\s+[-\u2013|]\s+", (agent_label or "").strip(), maxsplit=1)
    new_label = f"{name} - {rest[1].strip()}" if len(rest) > 1 and rest[1].strip() else name
    prompt = _swap_name(system_prompt, old, name)
    if prompt is not None:
        prompt = f"{identity_directive(name, voice.persona_gender)}\n\n{prompt}"
    return new_label, prompt, _swap_name(greeting, old, name), name
