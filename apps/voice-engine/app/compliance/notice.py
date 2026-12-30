"""AI disclosure + recording/data notice spoken at the start of every call.

The notice is added by code, not by the editable agent prompt, so no agent
configuration can remove it. Bump NOTICE_VERSION whenever the wording changes:
the version is logged with every "notice given" audit event, so we can prove
which words a caller heard.

LAWYER: the exact wording (all three languages) needs legal confirmation, and
the Telugu/Hindi text needs a native-speaker check.
"""
import os
import re
from typing import Optional

NOTICE_VERSION = "2026-12-14.short"
FULL_NOTICE_VERSION = "2026-12-11.1"


def notice_style() -> str:
    """"short" (default): AI disclosure + recording in two short sentences, so callers
    can speak after ~5 s. "full": the original longer notice with data-use and opt-out
    lines. Set COMPLIANCE_NOTICE_STYLE=full to go back without a deploy."""
    return "full" if os.getenv("COMPLIANCE_NOTICE_STYLE", "short").strip().lower() == "full" else "short"


def current_notice_version() -> str:
    return NOTICE_VERSION if notice_style() == "short" else FULL_NOTICE_VERSION

_PLACEHOLDER_ORGS = {"", "your institution", "our institution", "admissions", "none"}

# {agent} = assistant name, {org} = organisation name.
_DISCLOSURE = {
    "en-IN": "Hello, I'm {agent}, {org}'s AI assistant, not a human.",
    "te-IN": "నమస్కారం అండి, నేను {agent}, {org} AI assistantని, మనిషిని కాదు.",
    "hi-IN": "नमस्ते, मैं {agent} हूँ, {org} की AI assistant, इंसान नहीं।",
}
_DISCLOSURE_NO_NAME = {
    "en-IN": "Hello, this is an automated AI assistant for {org}, not a human.",
    "te-IN": "నమస్కారం అండి, ఇది {org} కోసం పనిచేసే AI assistant, మనిషి కాదు.",
    "hi-IN": "नमस्ते, यह {org} की AI assistant है, कोई इंसान नहीं।",
}
_RECORDING_NOTICE = {
    "en-IN": "This call is recorded, and your details are stored only for your enquiry. You can say no anytime.",
    "te-IN": "ఈ కాల్ రికార్డ్ అవుతుంది, మీ వివరాలు మీ ప్రశ్న కోసం మాత్రమే సేవ్ చేస్తాం. వద్దనుకుంటే ఎప్పుడైనా చెప్పండి.",
    "hi-IN": "यह कॉल रिकॉर्ड हो रही है, आपकी जानकारी सिर्फ आपके सवाल के लिए रखी जाएगी। आप कभी भी मना कर सकते हैं।",
}
# Short greeting form (default): no "not a human" (redundant with "AI assistant") and
# the data-use/opt-out line is left to SHORT_NOTICE / the data-collection step.
_DISCLOSURE_SHORT = {
    "en-IN": "Hi, I'm {agent}, {org}'s AI assistant.",
    "te-IN": "నమస్కారం, నేను {agent}, {org} AI assistantని.",
    "hi-IN": "नमस्ते, मैं {agent}, {org} की AI assistant हूँ।",
}
_DISCLOSURE_SHORT_NO_NAME = {
    "en-IN": "Hi, this is {org}'s AI assistant.",
    "te-IN": "నమస్కారం, ఇది {org} AI assistant.",
    "hi-IN": "नमस्ते, यह {org} की AI assistant है।",
}
_RECORDING_SHORT = {
    "en-IN": "This call is recorded.",
    "te-IN": "ఈ కాల్ రికార్డ్ అవుతుంది.",
    "hi-IN": "यह कॉल रिकॉर्ड हो रही है।",
}
# Short form, used when the caller interrupted the greeting before the notice finished.
SHORT_NOTICE = {
    "en-IN": "Just so you know, I'm an AI assistant, this call is recorded, and your details are stored only to handle your enquiry, and only if you agree.",
    "te-IN": "ఒక విషయం అండి, నేను AI assistantని, ఈ కాల్ రికార్డ్ అవుతుంది, మీరు ఒప్పుకుంటేనే మీ enquiry కోసం మాత్రమే వివరాలు సేవ్ చేస్తాం.",
    "hi-IN": "एक बात बता दूँ, मैं AI assistant हूँ, यह कॉल रिकॉर्ड होती है, और आपकी details सिर्फ आपकी सहमति से, सिर्फ enquiry के लिए save होती हैं।",
}
_DEFAULT_QUESTION = {
    "en-IN": "How can I help you today?",
    "te-IN": "మీకు ఎలా సహాయం చేయగలను?",
    "hi-IN": "मैं आपकी क्या मदद कर सकती हूँ?",
}
_FALLBACK_ORG = {"en-IN": "the admissions office", "te-IN": "admissions office", "hi-IN": "admissions office"}

# Words that show a greeting already carries both parts (an org that wrote its own compliant greeting).
_AI_MARKERS = ("ai assistant", "automated assistant", "virtual assistant", "ai सहायक", "ai assistant")
_RECORD_MARKERS = ("record", "రికార్డ్", "रिकॉर्ड")


def norm_lang(lang: Optional[str]) -> str:
    lang = str(lang or "en-IN")
    if lang.startswith("te"):
        return "te-IN"
    if lang.startswith("hi"):
        return "hi-IN"
    return "en-IN"


def brand_from_agent_name(agent_name: Optional[str]) -> str:
    """"Ria - TechPark" -> "TechPark"; "" when the name carries no brand."""
    parts = re.split(r"\s+[-–|]\s+", (agent_name or "").strip(), maxsplit=1)
    return parts[1].strip() if len(parts) > 1 else ""


def org_display_name(org: Optional[str], lang: str) -> str:
    org = (org or "").strip()
    if org.lower() in _PLACEHOLDER_ORGS:
        return _FALLBACK_ORG[norm_lang(lang)]
    return org


def has_disclosure_and_notice(text: str) -> bool:
    low = (text or "").lower()
    return any(m in low for m in _AI_MARKERS) and any(m in low for m in _RECORD_MARKERS)


def _script_lang(text: str) -> str:
    if re.search(r"[\u0C00-\u0C7F]", text or ""):
        return "te-IN"
    if re.search(r"[\u0900-\u097F]", text or ""):
        return "hi-IN"
    return "en-IN"


def _closing_question(base: str, lang: str) -> str:
    """The last sentence of the configured greeting if it is a question in the call's
    language, else a default one in that language.

    Ria's configured greeting is English, so Telugu and Hindi calls used to end the
    greeting with an English question in a different voice.
    """
    parts = [p.strip() for p in re.split(r"(?<=[.!?।])\s+", (base or "").strip()) if p.strip()]
    if parts and parts[-1].endswith("?") and _script_lang(parts[-1]) == lang:
        return parts[-1]
    return _DEFAULT_QUESTION[lang]


def build_compliant_greeting(
    base_greeting: Optional[str],
    agent_name: Optional[str],
    org_name: Optional[str],
    lang: Optional[str],
    gender: Optional[str] = None,
) -> str:
    """AI disclosure + recording/data notice + the greeting's own question.

    A greeting that already contains both parts is used unchanged.
    """
    if base_greeting and has_disclosure_and_notice(base_greeting):
        return base_greeting
    lang = norm_lang(lang)
    agent = (agent_name or "").strip()
    # A configured agent name may be a long label like "Ria - TechPark". The part after
    # the dash is the brand callers should hear; the organisation row can still carry a
    # workspace name ("priya's Workspace") that was never meant for callers.
    label = re.split(r"\s+[-–|]\s+", agent, maxsplit=1) if agent else [""]
    agent = label[0].strip()
    brand = label[1].strip() if len(label) > 1 else ""
    org = org_display_name(brand or org_name, lang)
    short = notice_style() == "short"
    if agent:
        disclosure = (_DISCLOSURE_SHORT if short else _DISCLOSURE)[lang].format(agent=agent, org=org)
    else:
        disclosure = (_DISCLOSURE_SHORT_NO_NAME if short else _DISCLOSURE_NO_NAME)[lang].format(org=org)
    recording = (_RECORDING_SHORT if short else _RECORDING_NOTICE)[lang]
    text = f"{disclosure} {recording} {_closing_question(base_greeting or '', lang)}"
    if lang == "hi-IN" and gender:
        from app.conversation.self_gender import apply_self_gender
        text = apply_self_gender(text, gender)
    return text


def short_notice(lang: Optional[str]) -> str:
    return SHORT_NOTICE[norm_lang(lang)]


def mentions_short_notice(text: str) -> bool:
    """True when an agent reply restated the notice (used after an interrupted greeting)."""
    low = (text or "").lower()
    return has_disclosure_and_notice(low) or any(
        s.lower()[:40] in low for s in SHORT_NOTICE.values()
    )
