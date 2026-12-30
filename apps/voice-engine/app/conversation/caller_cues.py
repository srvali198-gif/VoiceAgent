"""Conservative, text-only speech guidance. No voice profiling or raw text in instructions."""
import re

_RULES = (
    ("stop", r"\b(?:stop calling|never call|don't call|do not call|not interested|no thanks|no thank you|unsubscribe)\b|వద్దు|ఆసక్తి లేదు|కాల్ చేయకండి|दिलचस्पी नहीं|कॉल मत",
     "Respect the refusal. Stop pitching. Acknowledge any opt-out without asking for details."),
    ("repair", r"\b(?:say that again|repeat|slower|not clear|didn't understand|can't hear)\b|మళ్ళీ|మళ్లీ|అర్థం కాలేదు|నెమ్మదిగా|दोबारा|धीरे|समझ नहीं",
     "Rephrase the last point in simpler words. Slow down and pause. Do not restart the pitch."),
    ("support", r"\b(?:refund|damaged|late delivery|complaint|missing|not delivered|frustrated|wrong order)\b|రాలేదు|సమస్య|పాడై|शिकायत|नहीं मिला",
     "Acknowledge the concrete issue first. Offer one relevant support step. No sales pitch."),
    ("concise", r"\b(?:busy|hurry|quickly|short answer|just tell me)\b|బిజీ|త్వరగా|जल्दी",
     "Answer in one short sentence. Do not request contact details."),
    ("next_step", r"\b(?:i want to (?:join|buy|book|enroll|register)|sign me up|book (?:a|the) demo|how (?:do|can) i (?:join|enroll|register))\b|చేరాలి|జాయిన్ అవ్వాలి|दाखिला लेना",
     "The caller asked about a next step. Explain just that step and ask permission before acting."),
    ("enquiry", r"\b(?:fees?|price|cost|features|facilities|courses?|timings?|delivery)\b|ఫీజు|ధర|సదుపాయాలు|फीस|सुविधा",
     "Answer the specific enquiry from verified facts. A question does not establish buying intent."),
)


def cue(text):
    for label, pattern, instruction in _RULES:
        if re.search(pattern, text or "", re.I):
            return label, instruction
    return "unknown", "Listen first. Do not infer agreement from a short reply or silence."


def coaching(text):
    return ("\nPhone style: be warm and concrete. Use one or two natural sentences. "
            "Ask at most one question. Never claim to know the caller's feelings. "
            + cue(text)[1])
