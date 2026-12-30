"""Detect live opt-out and data-refusal requests in caller speech (English, Hindi, Telugu).

Deterministic on purpose: an opt-out must be honoured even if the LLM misses it.

Kinds:
- ERASE          "delete my data", "remove my details"       -> do-not-contact + erasure request
- DO_NOT_CONTACT "don't call me", "remove my number"          -> do-not-contact
- STOP           a bare "stop" / "stop it" / "stop this"      -> stop collection + do-not-contact
- DECLINE_RECORDING "don't record"                            -> recording consent withdrawn
- DECLINE_DATA   "I don't want to share my details"           -> stop collection only
"""
import re
from dataclasses import dataclass
from typing import Optional

ERASE = "erase"
DO_NOT_CONTACT = "do_not_contact"
STOP = "stop"
DECLINE_RECORDING = "decline_recording"
DECLINE_DATA = "decline_data"

# Kinds that go into the do-not-contact / erasure workflow.
SUPPRESSING_KINDS = frozenset({ERASE, DO_NOT_CONTACT, STOP})


@dataclass(frozen=True)
class OptOutIntent:
    kind: str
    matched: str


def _rx(*patterns: str) -> re.Pattern:
    return re.compile("|".join(f"(?:{p})" for p in patterns), re.IGNORECASE)


_DATA = r"(?:data|details|detail|information|info|number|record|records|records?)"

_ERASE = _rx(
    rf"\b(?:delete|erase|remove|wipe|clear)\b[\w\s']{{0,20}}\b(?:my|our|all)\b[\w\s']{{0,12}}\b{_DATA}\b",
    rf"\b(?:delete|erase|wipe)\b[\w\s']{{0,10}}\b{_DATA}\b",
    r"\bforget (?:me|about me|my)\b",
    r"\bright to (?:erasure|be forgotten)\b",
    # Hindi / Hinglish
    r"(?:मेरा|मेरी|मेरे)\s*(?:डेटा|data|डिटेल्स?|details|जानकारी|नंबर|number)\s*(?:डिलीट|delete|हटा|मिटा)",
    r"\b(?:mera|meri|mere)\s+(?:data|details?|jaankari|jankari|number)\s+(?:delete|hata|mita)",
    # Telugu
    r"(?:నా|మా)\s*(?:డేటా|data|వివరాలు|details|నంబర్|number)\s*(?:డిలీట్|delete|తొలగించ|తీసేయ|తీసివేయ)",
)
_DO_NOT_CONTACT = _rx(
    r"\b(?:don'?t|do not|never|stop)\b[\w\s']{0,12}\b(?:call|calling|ring|contact|contacting|message|messaging|phone|phoning)\b[\w\s']{0,8}\b(?:me|us|again|this number|my number)\b",
    r"\bstop (?:calling|contacting|messaging)\b",
    r"\b(?:remove|take)\b[\w\s']{0,10}\bmy number\b",
    r"\b(?:unsubscribe|opt[\s-]?out|do not disturb|dnd)\b",
    r"\bno more calls\b",
    # Hindi / Hinglish
    r"(?:मुझे|हमें)?\s*(?:कॉल|फ़ोन|फोन|call|phone)\s*(?:मत|न)\s*(?:करो|करें|करना|कीजिए|करिए)",
    r"\b(?:mujhe|humein|hume)?\s*(?:call|phone)\s+(?:mat|na)\s+(?:karo|karna|karein|kijiye|kariye)\b",
    r"दोबारा\s*(?:कॉल|फोन|फ़ोन)\s*(?:मत|न)",
    # Telugu
    r"(?:నాకు|మాకు)?\s*(?:కాల్|ఫోన్|call|phone)\s*(?:చేయకండి|చేయొద్దు|చేయవద్దు|చెయ్యొద్దు|చేయకు)",
    r"మళ్ళీ\s*(?:కాల్|ఫోన్)\s*(?:చేయకండి|చేయొద్దు|చేయవద్దు)",
)
_STOP_ONLY = _rx(
    r"^\s*(?:please\s+)?stop(?:\s+(?:it|this|now|please|that))?\s*[.!]*\s*$",
    r"^\s*(?:बंद करो|बस करो|रुको बस)\s*[।.!]*\s*$",
    r"^\s*(?:ఆపండి|ఆపేయండి|ఆపు)\s*[.!]*\s*$",
)
_DECLINE_RECORDING = _rx(
    r"\b(?:don'?t|do not|stop|please don'?t)\b[\w\s']{0,8}\brecord",
    r"\bi (?:do not|don'?t) (?:want|agree to) (?:this call |the call |to be )?(?:being )?record",
    r"\bno recording\b",
    r"(?:रिकॉर्ड|record)\s*(?:मत|न)\s*(?:करो|करें|करना)",
    r"\brecord\s+(?:mat|na)\s+(?:karo|karna|karein)\b",
    r"(?:రికార్డ్|record)\s*(?:చేయకండి|చేయొద్దు|చేయవద్దు)",
)
_DECLINE_DATA = _rx(
    r"\b(?:don'?t|do not) (?:want to )?(?:share|give|save|store|keep)\b[\w\s']{0,12}\b(?:my )?(?:details|data|information|number|name)\b",
    r"\bi'?d rather not (?:share|give)\b",
    r"\bdon'?t save (?:anything|my)\b",
    r"(?:details|डिटेल्स|जानकारी)\s*(?:नहीं|nahi)\s*(?:दूँगा|दूंगा|दूँगी|दूंगी|देना|dunga|dungi|dena)",
    r"(?:వివరాలు|details)\s*(?:ఇవ్వను|ఇవ్వడం ఇష్టం లేదు|చెప్పను)",
)


def detect(text: str) -> Optional[OptOutIntent]:
    """Strongest opt-out intent in one caller utterance, or None."""
    t = (text or "").strip()
    if not t:
        return None
    for kind, rx in (
        (ERASE, _ERASE),
        (DO_NOT_CONTACT, _DO_NOT_CONTACT),
        (DECLINE_RECORDING, _DECLINE_RECORDING),
        (DECLINE_DATA, _DECLINE_DATA),
        (STOP, _STOP_ONLY),
    ):
        m = rx.search(t)
        if m:
            return OptOutIntent(kind=kind, matched=m.group(0).strip()[:80])
    return None


# Fixed confirmations, spoken by code so the caller always hears one.
_CONFIRM = {
    ERASE: {
        "en-IN": "Understood. I won't take any more details, I've noted that you don't want to be contacted, and I've raised a request to delete your details. {grievance}",
        "te-IN": "సరే అండి. ఇక మీ వివరాలు తీసుకోను, మిమ్మల్ని మళ్ళీ contact చేయకూడదని నోట్ చేశాను, మీ వివరాలు delete చేయమని request పెట్టాను. {grievance}",
        "hi-IN": "ठीक है। मैं अब कोई details नहीं लूँगी, आपको दोबारा contact न करने का note कर लिया है, और आपकी details delete करने की request दर्ज कर दी है। {grievance}",
    },
    DO_NOT_CONTACT: {
        "en-IN": "Understood. I won't take any more details, and I've noted that you don't want to be contacted again. If you'd also like your details deleted, just say so.",
        "te-IN": "సరే అండి. ఇక మీ వివరాలు తీసుకోను, మిమ్మల్ని మళ్ళీ contact చేయకూడదని నోట్ చేశాను. మీ వివరాలు delete చేయాలంటే చెప్పండి.",
        "hi-IN": "ठीक है। मैं अब कोई details नहीं लूँगी, और आपको दोबारा contact न करने का note कर लिया है। अगर details delete करवानी हों तो बता दीजिए।",
    },
    STOP: {
        "en-IN": "Okay, I've stopped. I won't take any details, and I've noted that you don't want to be contacted. If you'd also like your details deleted, just say so.",
        "te-IN": "సరే అండి, ఆపేశాను. మీ వివరాలు ఏమీ తీసుకోను, మిమ్మల్ని contact చేయకూడదని నోట్ చేశాను. వివరాలు delete చేయాలంటే చెప్పండి.",
        "hi-IN": "ठीक है, मैंने रोक दिया है। मैं कोई details नहीं लूँगी, और contact न करने का note कर लिया है। details delete करवानी हों तो बता दीजिए।",
    },
    DECLINE_RECORDING: {
        # LAWYER/OPS: Exotel keeps recording until the call ends; we mark the recording for deletion and block playback.
        "en-IN": "Understood, I've noted that you don't agree to the recording. It will be marked for deletion and won't be used. Would you like to continue, or speak to a person?",
        "te-IN": "సరే అండి, రికార్డింగ్ కి మీరు ఒప్పుకోలేదని నోట్ చేశాను. అది delete కోసం mark అవుతుంది, ఉపయోగించబడదు. కొనసాగించాలా, లేక ఒక వ్యక్తితో మాట్లాడతారా?",
        "hi-IN": "ठीक है, मैंने note कर लिया है कि आप recording के लिए सहमत नहीं हैं। उसे delete के लिए mark किया जाएगा और इस्तेमाल नहीं होगा। आगे बात करें, या किसी व्यक्ति से बात करेंगे?",
    },
}
_GRIEVANCE_LINE = {
    "en-IN": "For privacy questions or complaints, you can contact {contact}.",
    "te-IN": "privacy ప్రశ్నలు లేదా ఫిర్యాదుల కోసం {contact} ని సంప్రదించవచ్చు.",
    "hi-IN": "privacy से जुड़े सवाल या शिकायत के लिए आप {contact} से संपर्क कर सकते हैं।",
}


def confirmation_text(kind: str, lang: str, grievance_contact: Optional[str] = None) -> Optional[str]:
    """Spoken confirmation for a kind, or None for kinds the LLM answers (DECLINE_DATA)."""
    from app.compliance.notice import norm_lang

    table = _CONFIRM.get(kind)
    if not table:
        return None
    lang = norm_lang(lang)
    grievance = _GRIEVANCE_LINE[lang].format(contact=grievance_contact) if grievance_contact else ""
    return table[lang].format(grievance=grievance).strip()
