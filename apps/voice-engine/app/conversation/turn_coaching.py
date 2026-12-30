"""Opt-in phone coaching. Acoustic observations never determine intent or permission."""
from contextvars import ContextVar
import json
from pathlib import Path
import re

import numpy as np

_allow = Path(__file__).with_name("coached_routes.json")
ROUTES = json.loads(_allow.read_text(encoding="utf8")) if _allow.is_file() else {}
delivery = ContextVar("callwise_turn_delivery", default=1.0)


def profile(session):
    if not getattr(session, "call_id", None):
        return None
    return ROUTES.get(f"{getattr(session, 'organization_id', '')}/{getattr(session, 'agent_id', '')}")


def hospital_demo(session):
    return profile(session) == "shopping" and "Sunrise Hospital practice line." in (getattr(session, "system_prompt", "") or "")


def acoustic_hint(pcm):
    """16 kHz signed PCM. Detect an internal pause, with voiced frames on both sides."""
    frames = min(len(pcm) // 640, 750)
    if frames < 55:
        return ""
    samples = np.frombuffer(pcm, dtype="<i2", count=frames * 320).reshape(-1, 320).astype(np.float32)
    rms = np.sqrt(np.mean(samples * samples, axis=1))
    level = float(np.percentile(rms, 90))
    if level < 160:
        return ""
    active = rms > max(80, level * .14)
    voiced = np.flatnonzero(active)
    if len(voiced) >= 24 and np.any(np.diff(voiced)[10:-10] >= 21):
        return "pause"
    return ""


STOP = r"\b(?:do not|don't|never|dont) (?:call|contact|message)|stop (?:calling|messaging)|unsubscribe|remove my number|కాల్ చేయక|ఫోన్ చేయక|कॉल मत|फोन मत"
DECLINE = r"\b(?:not interested|no thanks|not really interested|not looking to join|no thank you|don't want to (?:join|buy|enrol)|do not want to (?:join|buy|enrol))\b|ఆసక్తి లేదు|చేరను|నాకు వద్దు|दिलचस्पी नहीं|नहीं चाहिए"
CALLBACK = r"\b(?:call me (?:back|later|tomorrow|at|after)|please call me|can you call me|please call back)\b|కాల్ చేయండి|ఫోన్ చేయండి|फिर कॉल करें"
JOIN = r"\b(?:i (?:want to|would like to|will)|i'd like to|help me) (?:join|enroll?|register|buy|book)\b|\bi(?:'m| am) interested\b|sign me up|చేరాలనుకుంటున్నా|జాయిన్ అవ్వాలి|నాకు ఆసక్తి ఉంది|दाखिला लेना है"
REPAIR = r"repeat|say that again|slow(?:er| down)|not clear|didn't understand|can't hear|మళ్లీ|మళ్ళీ|అర్థం కాలేదు|నెమ్మదిగా|धीरे|समझ नहीं"
HESITATE = r"maybe|might join|just looking|not ready|not sure|need (?:some )?time|think about|too expensive|can't afford|ఖరీదు|ఆలోచించి|ఆలోచించాలి|सोच कर|महंगा"
SUPPORT = r"refund|damaged|broken|complaint|missing|late delivery|not delivered|wrong order|frustrated|రాలేదు|సమస్య|పాడై|రిఫండ్|नहीं मिला|शिकायत"
TOPICS = {
    "fees and payment": r"\b(?:fees?|cost|price|emi|gst|instal+ments?|payment)\b|ఫీజ|ధర|ఈఎంఐ|फीस|कीमत",
    "course selection": r"\b(?:courses?|syllabus|classes|curriculum|training|python|java)\b|కోర్స|క్లాస|कोर्स",
    "schedule": r"\b(?:batch(?:es)?|timings?|weekend|schedule|duration)\b|టైమింగ్|బ్యాచ్|సమయం|समय",
    "eligibility": r"eligibility|eligible|age limit|qualification|అర్హత|వయసు|योग्यता",
    "enrollment": r"\b(?:join|enroll?|admission|register)\b|చేరాలి|జాయిన్|दाखिला",
    "returns and refunds": r"return|refund|damaged|రిఫండ్|వాపసు|रिफंड",
    "order and delivery": r"order|deliver|track|shipping|ఆర్డర్|డెలివరీ|ऑर्डर",
}
ACTIONS = {
    "no_follow_up": "Respect the opt-out. Do not contact.",
    "declined": "End the pitch. Do not pursue a sale.",
    "support": "Resolve the reported problem before discussing offers.",
    "considering": "Address the concern without pressure. No commitment inferred.",
    "interested": "Confirm the requested next step. Do not assume a booking.",
    "information": "Answer the specific question. No purchase intent established.",
    "unclear": "Insufficient evidence. Review the conversation.",
}


def assess(lines):
    intent, callback, topics = "unclear", False, []
    for line in lines:
        text = re.sub(r"\s+", " ", str(line or "").lower().replace("’", "'")).strip()
        for name, pattern in TOPICS.items():
            if re.search(pattern, text) and name not in topics:
                topics.append(name)
        if re.search(STOP, text):
            return "no_follow_up", False, topics
        if re.search(DECLINE, text):
            intent, callback = "declined", False
        elif intent != "declined":
            if re.search(SUPPORT, text) and not re.search(r"refund policy|refund rules", text):
                intent = "support"
            elif re.search(HESITATE, text):
                intent = "considering"
            elif re.search(JOIN, text):
                intent = "interested"
            elif intent == "unclear" and (topics or re.search(r"\?|details|tell me|వివరాలు|చెప్పండి|जानकारी", text)):
                intent = "information"
            callback |= bool(re.search(CALLBACK, text))
    return intent, callback, topics


def observe(session, turn_id, text, pcm):
    turn = session.current_turn
    if not profile(session) or not turn or turn.turn_id != turn_id or getattr(getattr(session, "compliance", None), "data_collection_blocked", False):
        return
    hint = acoustic_hint(pcm)
    session.coach_pauses = getattr(session, "coach_pauses", 0) + int(bool(hint))
    turn.coach_pause = bool(hint)
    turn.coach_gentle = bool(hint or re.search(REPAIR+"|"+SUPPORT+"|"+HESITATE, text, re.I))


def pace_factor(session, turn_id, first_text):
    turn = getattr(session, "current_turn", None)
    if not profile(session) or not turn or turn.turn_id != turn_id or getattr(session, "speech_pace_overridden", False):
        return 1.0
    if getattr(turn, "coach_gentle", False) or re.search(r"sorry|apologi|క్షమించండి|మన్నించండి|माफ़", first_text or "", re.I):
        return .94
    return 1.0


def guidance(session, text):
    kind = profile(session)
    if not kind:
        return ""
    intent, callback, _ = assess([text])
    style = ("Use a calm course adviser tone. Ask what skill or outcome matters before comparing courses."
             if kind == "education" else "Be a patient shopping assistant. Address order and delivery issues before offering products.")
    if getattr(getattr(session, "current_turn", None), "coach_pause", False):
        style += " The caller paused. Leave room to respond. Give just one idea at a time."
    if intent in ("declined","no_follow_up"):
        return "\nEnd the sales discussion politely and briefly. Respect refusals and opt-outs. Do not suggest further contact."
    if re.search(REPAIR, text or "", re.I):
        style += " Rephrase slowly in plain language rather than repeating verbatim."
    if callback:
        style += " Clarify callback timing only if allowed. Never claim it is scheduled without confirmation."
    return ("\nPhone delivery, subject to all safety, language and knowledge rules: "+style+
            " Acknowledge the specific need naturally, then answer briefly. One question at most. "
            "Use only this agent's explicit business facts, retrieved workspace knowledge and successful tool results. "
            "Never use examples, caller guesses or prior assistant claims as evidence. Never guess fees, dates, "
            "course offerings, placement promises, order status, refunds or discounts. If speech is unclear, "
            "ask one short clarifying question instead of assuming. Never claim an action succeeded without confirmation. "
            "Speak calmly, without sales enthusiasm. Pause briefly after acknowledging a concern. "
            "Use short spoken clauses with natural pauses. No stage directions or emotional labels. "
            "Never infer interest or consent from tone. "+ACTIONS[intent]+
            " If a requested detail is missing, apologize gently once, state what is unknown, then offer one available step. "
            "Only in Telugu, for example: క్షమించండి అండి, నా దగ్గర ఆ వివరాలు లేవు. "
            "In English: I'm sorry, I don't have that detail. Do not promise transfers or invent facts.")


def enrich(session, lead, summary):
    if not profile(session) or getattr(getattr(session, "compliance", None), "data_collection_blocked", False):
        return
    lines = [m.get("content") for m in session.messages if m.get("role") in {"user","caller","customer"}]
    intent, callback, topics = assess(lines)
    note = "Caller request: " + (", ".join(topics) or "unspecified") + ". " + ACTIONS[intent]
    if callback:
        note += " Callback requested. Verify timing."
    if getattr(session, "coach_pauses", 0):
        note += " Mid-sentence pauses detected. Allow time for replies."
    prior = summary.get("summary") or summary.get("key_outcome") or ""
    if intent in ("no_follow_up", "declined"):
        prior = ""
    note = "Intent: " + intent.replace("_", " ") + ". " + note
    summary.update(intent=intent, key_topics=topics, follow_up_recommended=callback,
                   action_items=[ACTIONS[intent]] + (["Confirm callback timing."] if callback else []),
                   summary=(note+" "+str(prior)).strip(), key_outcome=(note+" "+str(prior)).strip())
    if lead:
        lead.update(interest_level={"interested":"high","declined":"low"}.get(intent),
                    callback_requested=callback, follow_up_required=callback)

