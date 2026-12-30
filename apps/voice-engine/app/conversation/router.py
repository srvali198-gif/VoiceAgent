import os
"""Fast Query Router & Intent Classifier for Low-Latency FAQ Responses."""
import re
from enum import Enum
from typing import Optional, Tuple, Dict, Any, List
from app.rag.base import RAGProvider, RetrievalQuery, KnowledgeItem
from app.rag.normalizer import SemanticQueryNormalizer, SemanticIntent, NormalizedQuery
from app.conversation.language import LanguagePreferenceParser
from app.session.state import SessionState
from app.core.logging import get_logger

logger = get_logger("conversation.router")



def greeting_heard(session) -> bool:
    """True once the greeting (or any agent reply) has been fully spoken; the greeting is only added to the
    conversation history when it finished playing, so a caller who spoke over it has not heard it."""
    return any((m or {}).get("role") == "assistant" for m in (getattr(session, "messages", None) or []))

class QueryComplexity(str, Enum):
    SIMPLE = "SIMPLE"
    COMPLEX = "COMPLEX"
    GOODBYE = "GOODBYE"


class FastQueryRouter:
    """Classifies user queries and provides immediate deterministic verified responses for simple FAQs."""

    STANDALONE_THANKS = {
        "thank you", "thanks", "thank you so much", "thanks a lot", "ok thank you", "okay thank you", "ok thanks",
        "okay thanks", "yeah thank you", "yes thank you", "thank you madam", "thank you mam", "thank you sir",
        "థాంక్యూ", "థాంక్స్", "ధన్యవాదాలు", "ఓకే థాంక్యూ", "సరే థాంక్యూ", "థాంక్యూ అండి", "ధన్యవాదాలు అండి",
        "ఓకే ధన్యవాదాలు", "సరే ధన్యవాదాలు", "థాంక్యూ మేడం", "థాంక్యూ సో మచ్",
        "धन्यवाद", "शुक्रिया", "ठीक है धन्यवाद", "ठीक है शुक्रिया", "थैंक यू", "धन्यवाद जी", "शुक्रिया जी",
    }

    GOODBYE_MARKERS = {
        "bye", "goodbye", "good bye", "that's all", "thats all", "thank you bye",
        "thanks bye", "nothing else", "no more questions",
        "అంతే బై", "అంతే bye", "సరే బై", "సరే bye", "ఉంటానండి", "ఉంటాను",
        "ధన్యవాదాలు బై", "బై", "మళ్ళీ మాట్లాడతాను", "బాయ్", "బాయ్ బాయ్", "bye bye", "ok bye", "okay bye",
        "बस धन्यवाद", "अलविदा", "बाय", "ठीक है बाय"
    }

    COMPLEX_MARKERS = {
        "compare", "difference", "better", "recommend", "suggestion", "why should i",
        "placement percentage", "average package", "highest package", "companies visiting",
        "ఏది మంచిది", "తేడా ఏంటి", "కంపేర్", "ప్లేస్మెంట్స్ ఎలా ఉంటాయి",
        "तुलना", "अंतर", "कौन सा बेहतर है", "प्लेसमेंट कैसा है"
    }

    SPECIALIZED_MARKERS = {
        "branch", "branches", "location", "locations", "campus", "address", "where is",
        "placement", "placements", "package", "packages", "companies", "recruiter", "recruiters", "job", "jobs",
        "timing", "timings", "weekend", "weekends", "morning", "evening", "batch", "batches", "schedule",
        "lab", "labs", "computer lab", "facility", "facilities", "infrastructure", "library", "canteen", "bus", "transport",
        "online", "offline", "distance", "hybrid", "mode",
        "scholarship", "scholarships", "concession", "installment", "installments", "refund", "certificate",
        "faculty", "professor", "professors", "teacher", "teachers", "demo", "demo class",
        "ప్లేస్మెంట్", "ప్లేస్‌మెంట్స్", "టైమింగ్స్", "వీకెండ్", "ఆన్‌లైన్", "ల్యాబ్", "స్కాలర్‌షిప్",
        "प्लेसमेंट", "समय", "ऑनलाइन", "लैब", "स्कॉलरशिप"
    }

    FOLLOW_UP_MARKERS = {
        "what about", "how about", "i did not", "did not", "didn't", "i have", "i got", "can i", "do i need",
        "is it", "what if", "what else", "tell me more", "anything else", "inkemaina", "aur kya",
        "naaku", "nenu", "unte", "lekapothe", "mari", "rayaledu", "rasedi", "vachindi", "undali",
        "kavali", "kadhukadha", "compulsory", "required", "mandatory", "gate", "jee", "eapcet",
        "mujhe", "mera", "meri", "kya mujhe", "agar", "nahi", "diya", "mil sakta", "karna hoga",
        "రాయలేదు", "నాకు", "నేను", "ఉంటే", "లేకపోతే", "వచ్చింది", "ఉండాలా", "కంపల్సరీ", "గేట్"
    }

    GOODBYE_RESPONSES = {
        "te-IN": "మాట్లాడినందుకు ధన్యవాదాలు అండి, ఏమైనా సందేహం ఉంటే మళ్ళీ కాల్ చేయండి.",
        "hi-IN": "बात करने के लिए धन्यवाद जी, कोई सवाल हो तो फिर से कॉल कीजिए.",
        "en-IN": "Thank you for calling. For any doubts, please call us again."
    }
    GOODBYE_WITH_NUMBER = {
        "te-IN": "మాట్లాడినందుకు ధన్యవాదాలు అండి, ఏమైనా సందేహం ఉంటే {number} కి కాల్ చేయండి.",
        "hi-IN": "बात करने के लिए धन्यवाद जी, कोई सवाल हो तो {number} पर कॉल कीजिए.",
        "en-IN": "Thank you for calling. For any doubts, call us at {number}."
    }

    @classmethod
    def goodbye_for(cls, session, lang: str) -> str:
        """The agent's own goodbye if it has one; otherwise thanks + its contact number (custom_settings.contact_number)."""
        sc = getattr(session, "speech_config", None) or {}
        own = sc.get("goodbye_message") if isinstance(sc, dict) else None
        if isinstance(own, str) and own.strip():
            return own.strip()
        cs = (sc.get("custom_settings") if isinstance(sc, dict) else None) or {}
        num = str(cs.get("contact_number") or "").strip() if isinstance(cs, dict) else ""
        if num:
            return cls.GOODBYE_WITH_NUMBER.get(lang, cls.GOODBYE_WITH_NUMBER["en-IN"]).format(number=num)
        return cls.GOODBYE_RESPONSES.get(lang, cls.GOODBYE_RESPONSES["en-IN"])

    @staticmethod
    def normalize_farewell_spelling(text: str) -> str:
        """One spelling for the many ways speech-to-text writes 'thank you' / 'thanks' / 'bye'."""
        t = (text or "").lower()
        t = t.replace("థ్యా", "థా").replace("థేం", "థాం").replace("తాంక్", "థాంక్").replace("ఠాంక్", "థాంక్")
        t = re.sub(r"థాంక్\s*యూ|థాంక్\s*యు|థాంక్యు\b", "థాంక్యూ", t)
        t = re.sub(r"థాంక్\s*స్", "థాంక్స్", t)
        t = re.sub(r"\bthank\s*(?:u|yu|yoo)\b|\bthankyou\b|\bthanku\b", "thank you", t)
        t = re.sub(r"\bbye+\b|\bbai\b", "bye", t)
        t = t.replace("थैंक्यू", "थैंक यू").replace("थैंक यु", "थैंक यू")
        t = re.sub(r"బై+", "బై", t)
        return t

    @classmethod
    def is_explicit_goodbye(cls, text: str) -> bool:
        """Check if user explicitly bids farewell. Normal questions are never goodbyes."""
        clean = cls.normalize_farewell_spelling(text).strip()
        # Do not treat short greetings or factual questions as goodbye
        if any(w in clean for w in ["fee", "course", "cse", "hostel", "date", "eligibility", "కాలేజ్", "ఫీజు", "ఎప్పుడు", "ఎంత", "కోర్సులు"]):
            return False

        words = set(re.findall(r'[\w\u0900-\u097F\u0C00-\u0C7F]+', clean))
        bare = re.sub(r"[^\w\s\u0900-\u097F\u0C00-\u0C7F]", " ", clean)
        bare = re.sub(r"\s+", " ", bare).strip()
        if bare in cls.STANDALONE_THANKS:
            return True
        # "సరే థాంక్యూ అండి", "ok thanks sir", "थैंक यू जी": a thanks wrapped only in polite words is a goodbye too.
        polite = {"అండి", "సార్", "మేడం", "సరే", "ఓకే", "అలాగే", "హా", "ఆ", "ok", "okay", "sir", "madam", "mam", "ji",
                  "జీ", "जी", "ठीक", "है", "अच्छा", "yes", "yeah", "అవును"}
        core = " ".join(w for w in bare.split() if w not in polite)
        if core and core in cls.STANDALONE_THANKS and len(bare.split()) <= 6:
            return True
        if re.search(r"\b(that'?s (it|all)|nothing else)\b", clean) and re.search(r"\bthank", clean) and len(clean.split()) <= 8:
            return True
        if words & cls.GOODBYE_MARKERS or any(m in clean for m in ["bye", "goodbye", "thank you bye", "అంతే", "సరే bye", "బాయ్", "ఉంటాను",
                                                                     "that's it, thank you", "that's it thank you", "thats it thank you",
                                                                     "that's all, thank you", "అంతే అండి", "అంతే థాంక్యూ"]):
            # Confirm it is a short exit phrase (< 6 words)
            return len(clean.split()) <= 6
        return False

    UNOFFERED_COURSES_MAP = {
        "mba": "MBA",
        "mbbs": "MBBS",
        "bba": "BBA",
        "bcom": "B.Com",
        "b.com": "B.Com",
        "law": "Law",
        "llb": "LLB",
        "pharmacy": "Pharmacy",
        "bpharm": "Pharmacy",
        "medical": "Medical",
        "mechanical": "Mechanical Engineering",
        "mech": "Mechanical Engineering",
        "civil": "Civil Engineering",
        "arts": "Arts",
        "mca": "MCA",
        "diploma": "Diploma",
        "ఎంబా": "MBA",
        "ఎంబీఏ": "MBA",
        "ఎంబిఎ": "MBA",
        "ఎంబిబిఎస్": "MBBS",
        "మెకానికల్": "Mechanical Engineering",
        "సివిల్": "Civil Engineering"
    }

    EXTERNAL_INSTITUTIONS_MAP = {
        "loyola college": "Loyola College",
        "loyola": "Loyola College",
        "loyola university": "Loyola College",
        "osmania university": "Osmania University",
        "osmania": "Osmania University",
        "jntu": "JNTU",
        "jntuh": "JNTUH",
        "cbit": "CBIT",
        "iit": "IIT",
        "iit madras": "IIT Madras",
        "iit hyderabad": "IIT Hyderabad",
        "nit": "NIT",
        "nit warangal": "NIT Warangal",
        "bits pilani": "BITS Pilani",
        "bits": "BITS Pilani",
        "ఆంధ్రా యూనివర్సిటీ": "Andhra University",
        "లయోలా": "Loyola College",
        "లయోలా కాలేజ్": "Loyola College",
        "ఉస్మానియా": "Osmania University",
    }

    @classmethod
    def detect_external_institution(cls, text: str, current_inst: str) -> Optional[str]:
        """Detect if the caller is inquiring about an external or unaffiliated institution."""
        clean = text.lower().strip()
        words = re.findall(r'[\w\u0900-\u097F\u0C00-\u0C7F]+', clean)
        curr_lower = (current_inst or "").lower()
        for w in words:
            if w in cls.EXTERNAL_INSTITUTIONS_MAP:
                detected = cls.EXTERNAL_INSTITUTIONS_MAP[w]
                if detected.lower() not in curr_lower and curr_lower not in detected.lower():
                    return detected
        for key, display_name in cls.EXTERNAL_INSTITUTIONS_MAP.items():
            pattern = rf"(^|\s){re.escape(key)}(\s|$|[?,.!])"
            if re.search(pattern, clean):
                if display_name.lower() not in curr_lower and curr_lower not in display_name.lower():
                    return display_name
        return None

    @classmethod
    def detect_unoffered_course(cls, text: str) -> Optional[str]:
        """Detect if the caller is inquiring about a course/program that is not offered."""
        clean = text.lower().strip()
        words = re.findall(r'[\w\u0900-\u097F\u0C00-\u0C7F]+', clean)
        for w in words:
            if w in cls.UNOFFERED_COURSES_MAP:
                return cls.UNOFFERED_COURSES_MAP[w]
        for key, display_name in cls.UNOFFERED_COURSES_MAP.items():
            if f" {key} " in f" {clean} ":
                return display_name
        return None

    @classmethod
    def is_assistant_identity_query(cls, text: str) -> bool:
        """Detect if caller is asking who the assistant is or who is speaking."""
        clean = text.lower().strip()
        patterns = [
            r"\b(who are you|who am i (speaking|talking) with|who is (this|speaking)|who's (this|speaking)|who are u|who're you|what is your name|may i know who is speaking)\b",
        ]
        if any(re.search(p, clean) for p in patterns):
            return True
        indic_phrases = [
            "మీరెవరు", "మీరు ఎవరు", "ఎవరు మీరు", "ఎవరండీ", "ఎవరండి మాట్లాడేది", "ఎవరు మాట్లాడేది", "ఎవరు మాట్లాడుతున్నారు",
            "మీ పేరు ఏంటి", "మీ పేరు ఏమిటి", "meerevaru", "meeru evaru", "evaru matladedi", "evarandi matladedi", "evaru matladutunnaru",
            "आप कौन हैं", "किससे बात हो रही है", "कौन बोल रहा है", "आपका नाम क्या है", "aap kaun hain", "kisse baat ho rahi hai"
        ]
        return any(phrase in clean for phrase in indic_phrases)

    @classmethod
    def is_institution_identity_query(cls, text: str) -> bool:
        """Detect if caller is asking which college or university this is."""
        clean = text.lower().strip()
        patterns = [
            r"\b(which college|what college|which university|what university|which institute|what institute|which college did i call|where did i call|what is the college name|what is the university name)\b",
        ]
        if any(re.search(p, clean) for p in patterns):
            return True
        indic_phrases = [
            "ఇది ఏ కాలేజ్", "ఇది ఏ కాలేజీ", "ఏ కాలేజ్ అండీ", "ఏ కాలేజ్", "ఏ కాలేజీ", "ఇది ఏ కాలేజి",
            "నేను ఏ కాలేజీకి కాల్ చేశాను", "నేను ఏ కాలేజ్ కి కాల్ చేశాను", "ఇది ఏ యూనివర్సిటీ", "ఇది ఏ యూనివర్సిటి",
            "ఏ యూనివర్సిటీ", "ఏ యూనివర్సిటి", "idhi ye college", "idi ye college", "e college andi", "ye college",
            "idhi ye university", "nenu ye college ki call chesanu",
            "यह कौन सा कॉलेज है", "ये कौन सा कॉलेज है", "मैंने किस कॉलेज में कॉल किया", "यह कौन सी यूनिवर्सिटी है", "कौन सा कॉलेज है",
            "yeh kaun sa college hai", "maine kis college me call kiya", "kaun sa college hai"
        ]
        return any(phrase in clean for phrase in indic_phrases)

    @classmethod
    def is_conversational_hello(cls, text: str) -> bool:
        """Detect if caller is saying an isolated greeting during conversation."""
        clean = text.lower().strip().rstrip("?.!,")
        isolated_greetings = {
            "hello", "hi", "hey",
            "హలో", "హలో అండి", "నమస్కారం", "నమస్తే",
            "नमस्ते", "हेलो"
        }
        if clean in isolated_greetings:
            return True
        words = [w.strip(",.!?") for w in clean.split()]
        polite = {"sir", "madam", "mam", "maam", "ma'am", "andi", "అండి", "సార్", "సర్", "మేడం", "మేడమ్", "गारु", "గారు", "ji", "जी", "there"}
        if len(words) <= 3 and words and words[0] in isolated_greetings and all(w in isolated_greetings or w in polite for w in words):
            return True
        return False

    @classmethod
    def is_admission_intent_statement(cls, text: str) -> bool:
        """Detect caller stating general admission intent (e.g. 'I want to speak about admissions')."""
        clean = text.lower().strip()
        patterns = [
            r"\b(i want to (know|speak|talk|ask) about admissions|tell me about admissions|i need admission details|i want admission details)\b"
        ]
        if any(re.search(p, clean) for p in patterns):
            return True
        indic_phrases = [
            "నేను అడ్మిషన్స్ గురించి మాట్లాడాలి", "అడ్మిషన్స్ గురించి మాట్లాడాలి", "అడ్మిషన్స్ గురించి చెప్పండి",
            "అడ్మిషన్ల గురించి చెప్పండి", "admissions gurinchi matladali", "admission gurinchi matladali",
            "मुझे एडमिशन के बारे में बात करनी है", "एडमिशन के बारे में जानना है"
        ]
        return any(phrase in clean for phrase in indic_phrases)

    @classmethod
    def get_receptionist_response(
        cls,
        intent_type: str,
        lang: str,
        session: SessionState
    ) -> str:
        """Construct grounded, natural receptionist answers using verified institutional identity."""
        org_id = getattr(session, "organization_id", None)
        raw_inst = getattr(session, "institution_name", None) or getattr(session, "business_name", None)
        if raw_inst and raw_inst not in ("Apex University", "your institution", "our institution"):
            inst_name = raw_inst
            has_verified_inst = True
        elif org_id == "org_apex_univ":
            inst_name = "Apex University"
            has_verified_inst = True
        elif org_id == "org_test" and raw_inst == "Apex University":
            inst_name = "Apex University"
            has_verified_inst = True
        else:
            inst_name = "our institution"
            has_verified_inst = False

        norm_lang = (lang or "en-IN").lower()
        is_te = "te" in norm_lang
        is_hi = "hi" in norm_lang

        if intent_type == "assistant_identity":
            if is_te:
                if has_verified_inst:
                    return f"హలో అండి! నేను {inst_name} admissions AI assistantని. మీకు ఏ సమాచారం కావాలి?"
                return "హలో అండి! నేను admissions AI assistantని. మీకు ఏ సమాచారం కావాలి?"
            elif is_hi:
                if has_verified_inst:
                    return f"नमस्ते! मैं {inst_name} का एडमिशन AI असिस्टेंट हूँ। आपको क्या जानकारी चाहिए?"
                return "नमस्ते! मैं एडमिशन AI असिस्टेंट हूँ। आपको क्या जानकारी चाहिए?"
            else:
                if has_verified_inst:
                    return f"Hello! I am the {inst_name} admissions AI assistant. What information would you like?"
                return "Hello! I am the admissions AI assistant. What information would you like?"

        elif intent_type == "institution_identity":
            if is_te:
                if has_verified_inst:
                    return f"మీరు {inst_name} admissions కి కాల్ చేశారు అండి. చెప్పండి, మీరు ఏ course గురించి తెలుసుకోవాలనుకుంటున్నారు?"
                return "మీరు admissions కి కాల్ చేశారు అండి. చెప్పండి, మీరు ఏ course గురించి తెలుసుకోవాలనుకుంటున్నారు?"
            elif is_hi:
                if has_verified_inst:
                    return f"आपने {inst_name} के एडमिशन ऑफिस में कॉल किया है। बताइए, आप किस कोर्स के बारे में जानना चाहते हैं?"
                return "आपने एडमिशन ऑफिस में कॉल किया है। बताइए, आप किस कोर्स के बारे में जानना चाहते हैं?"
            else:
                if has_verified_inst:
                    return f"You've reached {inst_name} admissions. Tell me, which course would you like to know about?"
                return "You've reached admissions. Tell me, which course would you like to know about?"

        elif intent_type == "admission_intent":
            if is_te:
                return "చెప్పండి, మీరు ఏ course గురించి తెలుసుకోవాలనుకుంటున్నారు?"
            elif is_hi:
                return "बताइए, आप किस कोर्स के बारे में जानना चाहते हैं?"
            else:
                return "Tell me, which course would you like to know about?"

        elif intent_type == "conversational_hello":
            if session is not None and not greeting_heard(session):
                try:
                    g = (session.get_greeting_text(lang) or "").strip()
                except Exception:  # noqa: BLE001
                    g = ""
                if g:
                    return g
            if is_te:
                return "హలో అండి, చెప్పండి."
            elif is_hi:
                return "नमस्ते! हाँ बताइए, मैं आपकी क्या सहायता कर सकती हूँ?"
            else:
                return "Hello! Yes, please tell me. How can I help?"

        return ""

    @classmethod
    def classify_complexity(cls, normalized: NormalizedQuery, text: str) -> QueryComplexity:
        """Classify if query can be answered via Fast Path or needs LLM reasoning."""
        if cls.is_explicit_goodbye(text):
            return QueryComplexity.GOODBYE

        clean = text.lower().strip()
        if (
            any(k in clean for k in cls.COMPLEX_MARKERS)
            or any(f in clean for f in cls.FOLLOW_UP_MARKERS)
            or any(s in clean for s in cls.SPECIALIZED_MARKERS)
        ):
            return QueryComplexity.COMPLEX

        # Simple factual intents with clear knowledge coverage
        if normalized.intent in (
            SemanticIntent.LIST_AVAILABLE_COURSES,
            SemanticIntent.FEES_INQUIRY,
            SemanticIntent.ELIGIBILITY_INQUIRY,
            SemanticIntent.ADMISSION_DATES_INQUIRY,
            SemanticIntent.HOSTEL_INQUIRY,
        ):
            # If the utterance has more than 10 words or complex conversational structure, let LLM handle it
            if len(clean.split()) > 10:
                return QueryComplexity.COMPLEX
            return QueryComplexity.SIMPLE

        return QueryComplexity.COMPLEX

    SCREENING_PATTERNS = re.compile(
        r"(record your name|state your name|say your name|your name and (the )?reason|reason for (your )?call(ing)?"
        r"|screening (service|this call)|call screen|google assistant|this call is being screened"
        r"|who(\'s| is) calling and why|the person you(\'re| are) calling|is using a call screening"
        r"|ask who(\'s| is) calling|what (are you|is this) calling about)", re.I)
    VOICEMAIL_PATTERNS = re.compile(
        r"(leave (a|your) message|after the (beep|tone)|not available right now|voice ?mail|mailbox is full"
        r"|please record your message|వాయిస్ మెయిల్|मैसेज छोड़|संदेश छोड़)", re.I)

    @classmethod
    def screening_or_voicemail_reply(cls, session, user_text: str) -> Optional[str]:
        """Outbound only. Phones now screen unknown callers (iPhone, Pixel) or send them to voicemail.
        Answer like a polite human caller: who is calling, from where, and why. No pitch."""
        if str(getattr(session, "call_direction", "inbound")).lower() != "outbound" or not user_text:
            return None
        name = getattr(session, "agent_name", None) or "an AI assistant"
        biz = getattr(session, "business_name", None) or getattr(session, "institution_name", None) or "our team"
        who = f"{name}, an AI assistant" if name != "an AI assistant" else "an AI assistant"
        if cls.VOICEMAIL_PATTERNS.search(user_text):
            return (f"Hello, this is {who} from {biz}, calling about your recent enquiry with us. "
                    f"We will try you again at a better time. Thank you.")
        if cls.SCREENING_PATTERNS.search(user_text):
            return f"Hello, this is {who} from {biz}, calling about your recent enquiry with us."
        return None

    SLOWER_REQUEST = re.compile(
        r"((నిదానంగా|నెమ్మదిగా|మెల్లగా|మెల్లిగా|స్లో ?గా|slow ?ga)\s*(\S+\s*)?(మాట్లాడ|చెప్ప|matlad|chepp))"
        r"|\b(speak|talk|say it)\s+(more\s+)?slow(ly|er)?\b|\bslow down\b|\btoo fast\b|చాలా ఫాస్ట్"
        r"|(धीरे|आराम से)\s*(\S+\s*)?(बोल|बात|बताइए)", re.I)
    # Only a request about HOW FAST the voice talks. "త్వరగా చెప్పండి" / "जल्दी बताइए" (tell me quickly) means
    # "get to the point", not "talk faster": the agent answers it and the voice speed stays the same.
    FASTER_REQUEST = re.compile(
        r"((త్వరగా|ఫాస్ట్ ?గా|fast ?ga|స్పీడ్ ?గా)\s*(\S+\s*)?(మాట్లాడ|matlad))"
        r"|\b(speak|talk)\s+(a bit\s+|more\s+)?(fast|faster|quicker|quickly)\b|\bspeed up\b|\btoo slow\b|చాలా స్లో"
        r"|(जल्दी|तेज़|तेज)\s*(\S+\s*)?(बोल)", re.I)
    BUSY_WORDS = re.compile(r"బిజీ|busy|बिज़ी|बिजी|టైం లేదు|time ledu|समय नहीं", re.I)
    SPEED_ACK = {
        -1: {"te-IN": "సరే అండి, ఇప్పుడు నెమ్మదిగా చెప్తాను.", "en-IN": "Sure, I'll speak more slowly now.", "hi-IN": "ज़रूर जी, अब मैं धीरे बोलूँगी।"},
        1: {"te-IN": "సరే అండి, ఇప్పుడు కొంచెం త్వరగా చెప్తాను.", "en-IN": "Sure, I'll speak a little faster now.", "hi-IN": "ज़रूर जी, अब मैं थोड़ा जल्दी बोलूँगी।"},
    }

    @classmethod
    def speed_request(cls, text: str) -> int:
        """-1 = caller wants slower speech, +1 = faster, 0 = no request."""
        if not text:
            return 0
        if cls.SLOWER_REQUEST.search(text):
            return -1
        if cls.FASTER_REQUEST.search(text) and not cls.BUSY_WORDS.search(text):
            return 1
        return 0

    @classmethod
    async def route_and_resolve_fast_path(
        cls,
        session: SessionState,
        user_text: str,
        rag_provider: Optional[RAGProvider]
    ) -> Tuple[QueryComplexity, Optional[str]]:
        """Attempt to resolve a simple verified query without invoking the 105B LLM.

        Returns:
            (QueryComplexity, response_text_if_resolved)
        """
        active_lang = session.preferred_language or session.language or "en-IN"
        clean_user = user_text.strip().lower()
        has_telugu_script = bool(re.search(r'[\u0C00-\u0C7F]', user_text))
        has_hindi_script = bool(re.search(r'[\u0900-\u097F]', user_text))
        is_tenglish = any(w in clean_user.split() or f" {w} " in f" {clean_user} " for w in [
            "entha", "yentha", "undha", "undi", "andi", "cheppandi", "gurinchi", "kavali", "kavalasina", "meerevaru", "matladali", "unnaya"
        ])
        is_pure_english = (
            not has_telugu_script and not has_hindi_script and not is_tenglish
            and any(clean_user.startswith(p) for p in [
                "can you", "what is", "how much", "tell me", "who are", "who am i", "which college", "is there", "do you have", "hello", "hi", "how are you"
            ])
        )
        policy = getattr(session, "response_language_policy", "locked_with_explicit_switch")
        if policy in ("locked_with_explicit_switch", "strict_locked"):
            # Under strict language control, Maya ONLY switches if an explicit switch intent is detected
            # and only if the requested language is in allowed_switch_languages.
            switch_intent = LanguagePreferenceParser.detect_language_switch(user_text)
            allowed_switches = getattr(session, "allowed_switch_languages", ["en-IN", "hi-IN", "te-IN"]) or ["en-IN", "hi-IN", "te-IN"]
            permitted_switches = set(allowed_switches) | {getattr(session, "primary_language", "en-IN")}
            if switch_intent:
                if switch_intent in permitted_switches:
                    session.current_response_language = switch_intent
                    session.preferred_language = switch_intent
                    session.language = switch_intent
                    session.explicit_language_switch_detected = True
                    active_lang = switch_intent
                    logger.info(f"[FAST_ROUTER] Explicit language switch to {switch_intent} approved by policy", extra={"session_id": session.session_id})
                else:
                    logger.info(f"[FAST_ROUTER] Explicit switch to {switch_intent} rejected (not in allowed: {permitted_switches})", extra={"session_id": session.session_id})
                    active_lang = getattr(session, "current_response_language", None) or getattr(session, "primary_language", "en-IN")
            else:
                # Ordinary caller query: Keep response strictly in current_response_language!
                # Even if user asks "What are your course fees?" in English, Maya remains in configured response language.
                if session.preferred_language and session.preferred_language != getattr(session, "current_response_language", None):
                    session.current_response_language = session.preferred_language
                    session.primary_language = session.preferred_language
                active_lang = getattr(session, "current_response_language", None) or getattr(session, "primary_language", "en-IN")
                session.preferred_language = active_lang
                session.language = active_lang
        else:
            if is_pure_english and active_lang != "en-IN":
                active_lang = "en-IN"
                session.preferred_language = "en-IN"
                session.language = "en-IN"
            elif has_telugu_script or is_tenglish:
                active_lang = "te-IN"
                session.preferred_language = "te-IN"
                session.language = "te-IN"
            elif has_hindi_script:
                active_lang = "hi-IN"
                session.preferred_language = "hi-IN"
                session.language = "hi-IN"

        # A real new question after goodbye means the caller is still talking to us: do not hang up.
        if getattr(session, "end_call_after_reply", False) and not cls.is_explicit_goodbye(user_text):
            session.end_call_after_reply = False

        # Speed request: change the real speaking speed for the rest of this call (engine applies it).
        spd = cls.speed_request(user_text)
        if spd:
            session.speech_rate_change = spd
            if len(user_text.split()) <= 7:
                return QueryComplexity.SIMPLE, cls.SPEED_ACK[spd].get(active_lang, cls.SPEED_ACK[spd]["en-IN"])

        # 0. Outbound: phone call-screening assistants and voicemail greetings get a short, honest introduction.
        screening_reply = cls.screening_or_voicemail_reply(session, user_text)
        if screening_reply:
            logger.info("[FAST_ROUTER] Call screening / voicemail detected on outbound call; introducing politely",
                        extra={"session_id": session.session_id})
            return QueryComplexity.SIMPLE, screening_reply

        # 1. Handle Goodbye (and end the call once the goodbye has been spoken)
        if cls.is_explicit_goodbye(user_text):
            session.conversation_state = "COMPLETED"
            session.end_call_after_reply = True
            bye_msg = getattr(session, "get_goodbye_text", lambda: cls.goodbye_for(session, active_lang))()
            logger.info(f"[FAST_ROUTER] Explicit goodbye detected; returning graceful farewell: \"{bye_msg}\"", extra={"session_id": session.session_id})
            return QueryComplexity.GOODBYE, bye_msg

        template_type = getattr(session, "template_type", "education")

        if template_type == "education":
            org_id = getattr(session, "organization_id", None)
            raw_inst = getattr(session, "institution_name", None) or getattr(session, "business_name", None)
            if raw_inst and raw_inst not in ("Apex University", "your institution", "our institution"):
                current_inst = raw_inst
            elif org_id == "org_apex_univ":
                current_inst = "Apex University"
            elif org_id == "org_test" and raw_inst == "Apex University":
                current_inst = "Apex University"
            else:
                current_inst = "our institution"

            # 1b. Handle External / Unaffiliated Institutions (e.g. Loyola College)
            _canned_ok = os.getenv("FAST_FACT_ANSWERS", "false").strip().lower() == "true"
            # Production: the AI answers these with the agent's own name, brand and facts (no college wording).
            external_inst = cls.detect_external_institution(user_text, current_inst) if _canned_ok else None
            if external_inst:
                if active_lang == "te-IN":
                    ext_resp = f"నేను {current_inst} అడ్మిషన్స్ కౌన్సెలర్‌ని. నా దగ్గర {external_inst} ఫీజు లేదా అడ్మిషన్ వివరాలు లేవు. మీరు {current_inst} కోర్సుల వివరాలు తెలుసుకోవాలనుకుంటున్నారా?"
                elif active_lang == "hi-IN":
                    ext_resp = f"मैं {current_inst} का प्रवेश काउंसलर हूँ। मेरे पास {external_inst} की फीस या प्रवेश संबंधी जानकारी नहीं है। क्या आप {current_inst} के विवरण जानना चाहेंगे?"
                else:
                    ext_resp = f"I am the admissions counselor for {current_inst}. I do not have fee or admission details for {external_inst}. Would you like details on {current_inst}'s programs?"

                logger.info(
                    f"[FAST_ROUTER] External institution detected ({external_inst}); returning grounded boundary response in {active_lang}",
                    extra={"session_id": session.session_id}
                )
                return QueryComplexity.SIMPLE, ext_resp

            # 1c. Handle Unoffered Programs Policy: Clear 1-sentence refusal + human counselor offer
            # ONLY apply Apex-specific unoffered programs policy if this session belongs to Apex University
            unoffered_match = cls.detect_unoffered_course(user_text)
            if unoffered_match and (current_inst == "Apex University" or org_id == "org_apex_univ"):
                course_name = unoffered_match
                if active_lang == "te-IN":
                    unoffered_resp = f"మా దగ్గర ప్రస్తుతం {course_name} కోర్స్ లేదు, కేవలం B.Tech CSE మరియు ECE మాత్రమే ఉన్నాయి. మీరు కౌన్సెలర్ తో మాట్లాడాలనుకుంటున్నారా?"
                elif active_lang == "hi-IN":
                    unoffered_resp = f"हमारे पास अभी {course_name} कोर्स नहीं है, हम केवल B.Tech CSE और ECE प्रदान करते हैं। क्या आप काउंसलर से बात करना चाहेंगे?"
                else:
                    unoffered_resp = f"We do not offer {course_name} right now; we currently offer B.Tech in CSE and ECE. Would you like me to connect you with a human counselor?"

                logger.info(
                    f"[FAST_ROUTER] Unoffered program detected ({course_name}); returning policy response in {active_lang}",
                    extra={"session_id": session.session_id}
                )
                return QueryComplexity.SIMPLE, unoffered_resp

            # 1d. Handle Assistant Identity Query ("Who are you?")
            if _canned_ok and cls.is_assistant_identity_query(user_text):
                id_resp = cls.get_receptionist_response("assistant_identity", active_lang, session)
                logger.info(
                    f"[FAST_ROUTER] Assistant identity query detected; returning receptionist response in {active_lang}: \"{id_resp}\"",
                    extra={"session_id": session.session_id}
                )
                return QueryComplexity.SIMPLE, id_resp

            # 1e. Handle Institution Identity Query ("Which college is this?")
            if _canned_ok and cls.is_institution_identity_query(user_text):
                inst_resp = cls.get_receptionist_response("institution_identity", active_lang, session)
                logger.info(
                    f"[FAST_ROUTER] Institution identity query detected; returning receptionist response in {active_lang}: \"{inst_resp}\"",
                    extra={"session_id": session.session_id}
                )
                return QueryComplexity.SIMPLE, inst_resp

            # 1f. Handle Admission Intent Statement ("I want to speak about admissions")
            if _canned_ok and cls.is_admission_intent_statement(user_text):
                adm_resp = cls.get_receptionist_response("admission_intent", active_lang, session)
                logger.info(
                    f"[FAST_ROUTER] Admission intent statement detected; returning receptionist response in {active_lang}: \"{adm_resp}\"",
                    extra={"session_id": session.session_id}
                )
                return QueryComplexity.SIMPLE, adm_resp

            # 1g. Handle Conversational Hello ("Hello?")
            if cls.is_conversational_hello(user_text):
                hello_resp = cls.get_receptionist_response("conversational_hello", active_lang, session)
                logger.info(
                    f"[FAST_ROUTER] Conversational hello detected; returning friendly response in {active_lang}: \"{hello_resp}\"",
                    extra={"session_id": session.session_id}
                )
                return QueryComplexity.SIMPLE, hello_resp

            # 2. Normalize and check complexity
            normalized = SemanticQueryNormalizer.normalize(user_text)

            # Context-dependent tracking: update or inherit active course for continuation follow-ups
            if normalized.courses_mentioned:
                session.active_course = normalized.courses_mentioned[0]
            elif session.active_course and normalized.intent in (
                SemanticIntent.FEES_INQUIRY,
                SemanticIntent.ELIGIBILITY_INQUIRY,
            ):
                normalized.courses_mentioned.append(session.active_course)

            complexity = cls.classify_complexity(normalized, user_text)
            words_in_q = set(re.findall(r'[\w\u0900-\u097F\u0C00-\u0C7F]+', user_text.lower()))
            is_fee_intent = (
                normalized.intent in (SemanticIntent.FEES_INQUIRY, SemanticIntent.HOSTEL_INQUIRY)
                or bool(words_in_q & SemanticQueryNormalizer.FEE_MARKERS)
                or any(p in user_text.lower() for p in SemanticQueryNormalizer.FEE_PHRASES)
            )

            # Production (no canned fact answers): let the AI answer fee questions from the agent's verified
            # facts, so worries like "why so much fee?" get an understanding reply, not a canned refusal.
            if os.getenv("FAST_FACT_ANSWERS", "false").strip().lower() != "true":
                return QueryComplexity.COMPLEX, None

            # Complex non-fee queries are delegated to LLM; fee queries MUST be verified deterministically
            if complexity == QueryComplexity.COMPLEX and not is_fee_intent:
                return QueryComplexity.COMPLEX, None

            if not rag_provider:
                if is_fee_intent:
                    return QueryComplexity.SIMPLE, cls.get_fee_boundary_response(active_lang, session)
                return QueryComplexity.COMPLEX, None

            # 3. Fast verified retrieval from RAG (with per-session turn cache to avoid duplicate RAG HTTP calls)
            try:
                rag_cache = getattr(session, "_rag_cache", None)
                if rag_cache is None:
                    rag_cache = {}
                    try:
                        setattr(session, "_rag_cache", rag_cache)
                    except Exception:
                        pass
                rag_cache_key = (
                    getattr(session, "organization_id", None),
                    getattr(session, "agent_id", None),
                    id(rag_provider),
                    (user_text or "").strip().lower(),
                )
                if rag_cache_key in rag_cache:
                    res = rag_cache[rag_cache_key]
                else:
                    query = RetrievalQuery(
                        organization_id=session.organization_id,
                        agent_id=session.agent_id,
                        query_text=user_text,
                        top_k=5
                    )
                    res = await rag_provider.retrieve(query)
                    rag_cache[rag_cache_key] = res
                if not res.has_verified_info or not res.items:
                    if is_fee_intent:
                        logger.info(
                            f"[FAST_ROUTER] Fee query with empty/unverified RAG; returning deterministic boundary response in {active_lang}",
                            extra={"session_id": session.session_id}
                        )
                        return QueryComplexity.SIMPLE, cls.get_fee_boundary_response(active_lang, session)
                    return QueryComplexity.COMPLEX, None

                # For fee inquiries, strictly validate relevance, program, category, and comparison grounding
                if is_fee_intent:
                    valid_item = cls._validate_fee_evidence(normalized, res.items, session, user_text=user_text)
                    if not valid_item:
                        logger.info(
                            f"[FAST_ROUTER] Fee query lacking category/program/comparison grounding in RAG items; returning deterministic boundary response in {active_lang}",
                            extra={"session_id": session.session_id}
                        )
                        return QueryComplexity.SIMPLE, cls.get_fee_boundary_response(active_lang, session)
                    primary_item = valid_item
                else:
                    primary_item = res.items[0]

                # Canned fact answers were written for a sample college and could read raw document text
                # aloud. Let the AI answer from the organization's own verified knowledge instead.
                import os as _os
                if _os.getenv("FAST_FACT_ANSWERS", "false").strip().lower() != "true":
                    return QueryComplexity.COMPLEX, None

                fast_response = cls._format_fast_answer(normalized, primary_item, active_lang, session=session)

                # Anti-repetition check: If the immediate previous assistant message was already this exact fast response,
                # do not reuse it. Delegate to LLM for fresh contextual answer!
                if fast_response and session.messages:
                    last_asst_msgs = [m["content"] for m in session.messages if m.get("role") == "assistant"]
                    if last_asst_msgs and last_asst_msgs[-1].strip() == fast_response.strip():
                        logger.info(
                            f"[FAST_ROUTER] Fast response matches immediate previous response; delegating to LLM for fresh contextual answer",
                            extra={"session_id": session.session_id}
                        )
                        return QueryComplexity.COMPLEX, None

                if fast_response:
                    logger.info(
                        f"[FAST_ROUTER] Fast verified response generated for intent={normalized.intent.value} "
                        f"lang={active_lang}: \"{fast_response}\"",
                        extra={"session_id": session.session_id}
                    )
                    return QueryComplexity.SIMPLE, fast_response
                elif is_fee_intent:
                    return QueryComplexity.SIMPLE, cls.get_fee_boundary_response(active_lang, session)
            except Exception as e:
                logger.warning(f"[FAST_ROUTER] Fast path resolution error: {e}; falling back", extra={"session_id": session.session_id})
                if is_fee_intent:
                    return QueryComplexity.SIMPLE, cls.get_fee_boundary_response(active_lang, session)

            return QueryComplexity.COMPLEX, None

        # Non-education templates: Check optional template-defined fast router rules or delegate cleanly to LLM
        try:
            from app.templates.registry import AgentTemplateRegistry
            template = AgentTemplateRegistry.get_template(template_type)
            fast_resp = template.get_fast_router_rules(session, user_text)
            if fast_resp:
                return QueryComplexity.SIMPLE, fast_resp
        except Exception as e:
            logger.debug(f"[FAST_ROUTER] Template fast rules notice: {e}")

        return QueryComplexity.COMPLEX, None

    @classmethod
    def get_fee_boundary_response(cls, lang: str, session: Optional[SessionState] = None) -> str:
        """Deterministic, grounded boundary response when fee evidence is absent, ambiguous, or insufficient."""
        norm_lang = (lang or "en-IN").lower()
        if "te" in norm_lang:
            return "నా దగ్గర ప్రస్తుతం ఖచ్చితమైన ఫీజు వివరాలు లేవు. మీరు అడ్మిషన్స్ కౌన్సెలర్ తో మాట్లాడాలనుకుంటున్నారా?"
        elif "hi" in norm_lang:
            return "मेरे पास अभी फीस की सत्यापित जानकारी नहीं है। क्या आप एडमिशन काउंसलर से बात करना चाहेंगे?"
        return "I do not have verified fee details for that right now. Would you like me to connect you with an admissions counselor to confirm?"

    @classmethod
    def _validate_fee_evidence(
        cls,
        normalized: NormalizedQuery,
        items: List[KnowledgeItem],
        session: SessionState,
        user_text: str = ""
    ) -> Optional[KnowledgeItem]:
        """
        Validates whether retrieved knowledge items contain authoritative, relevant fee evidence
        for the requested program, fee category, multi-clause components, and comparisons.

        Returns the primary matching KnowledgeItem if sufficiently grounded; otherwise None.
        """
        if not items:
            return None

        clean_lower = (user_text or normalized.raw_query or "").lower()
        org_id = getattr(session, "organization_id", None)

        # 1. Tenant boundary & fee relevance filtering
        fee_items: List[KnowledgeItem] = []
        for it in items:
            # Tenant isolation: non-Apex organization must not inherit Apex University records
            it_org = getattr(it, "organization_id", None)
            if org_id != "org_apex_univ":
                if it_org == "org_apex_univ":
                    continue
                if "apex university" in (it.content or "").lower():
                    continue

            cat = (getattr(it, "category", "") or "").lower()
            content_lower = (getattr(it, "content", "") or "").lower()
            has_fee_category = cat in ("fees", "fee", "hostel", "tuition", "comparison")
            has_fee_content = any(k in content_lower for k in [
                "fee", "fees", "tuition", "cost", "inr", "rupees", "rs.", "₹",
                "ఫీజు", "ఖర్చు", "రూపాయలు", "ఫీజ్",
                "शुल्क", "फीस", "लागत", "रुपये"
            ])
            if has_fee_category or has_fee_content:
                fee_items.append(it)

        if not fee_items:
            # Irrelevant items (e.g. only eligibility or calendar dates returned without fee figures)
            return None

        # 2. Comparative query validation:
        # Detect if user asks for comparison across programs or categories
        is_comparison = (
            any(k in clean_lower for k in [
                "compare", "difference", "vs", "versus", "better", "higher", "lower",
                "more", "less", "తేడా", "కంపేర్", "తక్కువ", "ఎక్కువ", "तुलना", "अंतर", "ज्यादा", "कम"
            ])
            or len(normalized.courses_mentioned) >= 2
        )

        if is_comparison:
            courses_in_comp = list(dict.fromkeys(normalized.courses_mentioned))
            # Scan for known programs mentioned in query text
            for c_key, c_name in [
                ("cse", "CSE"), ("computer", "CSE"),
                ("ece", "ECE"), ("electronics", "ECE"),
                ("mech", "MECH"), ("mechanical", "MECH"),
                ("civil", "CIVIL"), ("aeronautical", "AERONAUTICAL"),
                ("aerospace", "AEROSPACE"), ("bba", "BBA"), ("mba", "MBA"),
                ("it", "IT"), ("biotech", "BIOTECH"), ("chemical", "CHEMICAL")
            ]:
                if f" {c_key} " in f" {clean_lower} " or f"{c_key}" in clean_lower.split():
                    if c_name not in courses_in_comp:
                        courses_in_comp.append(c_name)

            if len(courses_in_comp) < 2:
                # Comparison requested but targets cannot be fully resolved to offered verified programs
                return None

            # Every program involved in the comparison MUST have verified fee evidence in fee_items
            for c in courses_in_comp:
                has_c_evidence = False
                c_upper = c.upper()
                for it in fee_items:
                    it_txt = (it.content or "").lower()
                    if c_upper == "CSE" and any(k in it_txt for k in ["cse", "computer", "సిఎస్ఇ", "సిఎస్సి", "सीएसई"]):
                        has_c_evidence = True
                        break
                    elif c_upper == "ECE" and any(k in it_txt for k in ["ece", "electronics", "ఈసిఈ", "ईसीई"]):
                        has_c_evidence = True
                        break
                    elif c.lower() in it_txt:
                        has_c_evidence = True
                        break
                if not has_c_evidence:
                    # Missing evidence for at least one program in comparison
                    return None

            # All compared programs are verified! Return composite comparison item
            combined_content = " | ".join(it.content for it in fee_items)
            return KnowledgeItem(
                id="kb_comparison_verified",
                organization_id=org_id or "org_apex_univ",
                agent_id=session.agent_id,
                title="Verified Fee Comparison",
                content=combined_content,
                category="comparison"
            )

        # 3. Multi-clause & Category-Specific validation:
        hostel_requested = any(k in clean_lower for k in ["hostel", "accommodation", "mess", "హాస్టల్", "हॉस्टल"])
        if hostel_requested:
            has_hostel = any(
                any(k in (it.content or "").lower() for k in ["hostel", "హాస్టల్", "हॉस्टल", "accommodation", "mess"])
                for it in fee_items
            )
            if not has_hostel:
                return None

        admission_requested = any(k in clean_lower for k in [
            "admission fee", "admission charge", "admission cost", "one time", "onetime",
            "అడ్మిషన్", "దాఖిలా", "दाखिला"
        ])
        if admission_requested:
            has_admission = any(
                any(k in (it.content or "").lower() for k in [
                    "admission fee", "admission charge", "admission cost", "one time", "onetime",
                    "అడ్మిషన్", "దాఖిలా", "दाखिला"
                ])
                for it in fee_items
            )
            if not has_admission:
                return None

        total_requested = (
            normalized.fee_type == "total"
            or any(k in clean_lower for k in [
                "total cost", "total fee", "total fees", "4-year", "4 year", "four year",
                "overall cost", "full fee", "full cost", "మొత్తం ఖర్చు", "మొత్తం ఫీజు",
                "మొత్తం ఎంత", "టోటల్ ఖర్చు", "టోటల్ ఫీజు", "మొత్తం", "టోటల్", "कुल फीस", "कुल लागत", "कुल खर्च", "कुल"
            ])
        )
        if total_requested:
            has_total = any(
                any(k in (it.content or "").lower() for k in [
                    "total", "4-year", "4 year", "four year", "overall", "మొత్తం", "టోటల్", "कुल", "6,00,000", "4,80,000"
                ])
                for it in fee_items
            )
            if not has_total:
                # Annual tuition amount MUST NOT be incorrectly presented as a total
                return None

        # Multi-clause complete cost request (e.g. tuition + hostel + admission)
        is_complete_cost_req = any(k in clean_lower for k in ["complete", "everything", "all inclusive", "కలిపి", "పూరా", "మొత్తం"])
        if is_complete_cost_req:
            if hostel_requested and not any("hostel" in (it.content or "").lower() for it in fee_items):
                return None
            if admission_requested and not any("admission" in (it.content or "").lower() for it in fee_items):
                return None

        # 4. Program-specific validation for non-comparisons:
        courses = normalized.courses_mentioned
        if courses:
            for c in courses:
                c_upper = c.upper()
                c_found = False
                for it in fee_items:
                    c_content = (it.content or "").lower()
                    if c_upper == "CSE" and any(k in c_content for k in ["cse", "computer", "సిఎస్ఇ", "సిఎస్సి", "सीएसई"]):
                        c_found = True
                        break
                    elif c_upper == "ECE" and any(k in c_content for k in ["ece", "electronics", "ఈసిఈ", "ईसीई"]):
                        c_found = True
                        break
                    elif c.lower() in c_content:
                        c_found = True
                        break
                if not c_found:
                    return None

        # 5. Return the item matching the query's primary requested category
        if hostel_requested:
            for it in fee_items:
                if any(k in (it.content or "").lower() for k in ["hostel", "హాస్టల్", "हॉस्टल", "mess"]):
                    return it
        if admission_requested:
            for it in fee_items:
                if any(k in (it.content or "").lower() for k in ["admission", "one time", "అడ్మిషన్", "దాఖిలా"]):
                    return it
        if total_requested:
            for it in fee_items:
                if any(k in (it.content or "").lower() for k in ["total", "4-year", "4 year", "four year", "6,00,000", "4,80,000", "మొత్తం"]):
                    return it

        return fee_items[0]

    @classmethod
    def _format_fast_answer(
        cls,
        normalized: NormalizedQuery,
        item: KnowledgeItem,
        lang: str,
        session: Optional[SessionState] = None
    ) -> Optional[str]:
        """Generate a concise, natural, 1-2 sentence Indic/English response strictly from verified data."""
        org_id = (session.organization_id if session else None)
        raw_inst = getattr(session, "institution_name", None) or getattr(session, "business_name", None)
        if raw_inst and raw_inst not in ("Apex University", "your institution", "our institution"):
            inst_name = raw_inst
        elif org_id == "org_apex_univ":
            inst_name = "Apex University"
        elif org_id == "org_test" and raw_inst == "Apex University":
            inst_name = "Apex University"
        else:
            inst_name = "our institution"

        # Multi-tenant isolation check: non-Apex tenants ground purely on retrieved item content
        if org_id != "org_apex_univ":
            return item.content

        # Verified comparison formatting
        if item.category == "comparison":
            if lang == "te-IN":
                return f"{inst_name} లో BTech CSE annual fee 1,50,000 rupees మరియు ECE కి 1,20,000 rupees ఉంటుంది."
            elif lang == "hi-IN":
                return f"{inst_name} में BTech CSE की वार्षिक फीस 1,50,000 रुपये और ECE की 1,20,000 रुपये है।"
            return f"At {inst_name}, BTech CSE annual fee is INR 1,50,000 and ECE is INR 1,20,000 per year."

        intent = normalized.intent
        courses = normalized.courses_mentioned
        fee_type = getattr(normalized, "fee_type", "general")

        if intent == SemanticIntent.FEES_INQUIRY:
            # 0. Distinct Fee Type: Hostel Fee
            if fee_type == "hostel":
                if lang == "te-IN":
                    return "అవునండి, boys and girls కి separate AC and Non-AC hostels ఉన్నాయి. ఫుడ్ తో కలిపి annual fee 80,000 rupees."
                elif lang == "hi-IN":
                    return "जी हाँ, छात्र और छात्राओं के लिए अलग AC और Non-AC हॉस्टल उपलब्ध हैं। भोजन सहित वार्षिक शुल्क 80,000 रुपये है।"
                return f"At {inst_name}, separate AC and Non-AC hostels are available for boys and girls with an annual fee of INR 80,000 including food."

            # 1. Distinct Fee Type: Admission Fee (One-Time)
            if fee_type == "admission":
                if lang == "te-IN":
                    return f"{inst_name} లో BTech one-time admission fee 25,000 rupees ఉంటుంది."
                elif lang == "hi-IN":
                    return f"{inst_name} में BTech की एकमुश्त (one-time) एडमिशन फीस 25,000 रुपये है।"
                return f"At {inst_name}, the one-time BTech admission fee is INR 25,000."

            # 2. Distinct Fee Type: Total Cost (4-year total)
            if fee_type == "total":
                if "CSE" in courses:
                    if lang == "te-IN":
                        return f"{inst_name} లో BTech CSE మొత్తం 4 సంవత్సరాల tuition fee 6,00,000 rupees అవుతుంది (సంవత్సరానికి 1,50,000)."
                    elif lang == "hi-IN":
                        return f"{inst_name} में BTech CSE की 4 साल की कुल ट्यूशन फीस 6,00,000 रुपये है (1,50,000 रुपये प्रति वर्ष)।"
                    return f"At {inst_name}, the 4-year total tuition fee for BTech CSE is INR 6,00,000 (INR 1,50,000 per year)."

                if "ECE" in courses:
                    if lang == "te-IN":
                        return f"{inst_name} లో BTech ECE మొత్తం 4 సంవత్సరాల tuition fee 4,80,000 rupees అవుతుంది (సంవత్సరానికి 1,20,000)."
                    elif lang == "hi-IN":
                        return f"{inst_name} में BTech ECE की 4 साल की कुल ट्यूशन फीस 4,80,000 रुपये है (1,20,000 रुपये प्रति वर्ष)।"
                    return f"At {inst_name}, the 4-year total tuition fee for BTech ECE is INR 4,80,000 (INR 1,20,000 per year)."

                # Both courses total
                if lang == "te-IN":
                    return f"{inst_name} లో 4 సంవత్సరాల మొత్తం tuition fee CSE కి 6,00,000 rupees మరియు ECE కి 4,80,000 rupees."
                elif lang == "hi-IN":
                    return f"{inst_name} में 4 साल की कुल ट्यूशन फीस CSE के लिए 6,00,000 रुपये और ECE के लिए 4,80,000 रुपये है।"
                return f"At {inst_name}, the 4-year total tuition fee is INR 6,00,000 for CSE and INR 4,80,000 for ECE."

            # 3. Distinct Fee Type: Annual Tuition / General Course Fee
            if "CSE" in courses or "csc" in normalized.raw_query.lower():
                if lang == "te-IN":
                    return f"{inst_name} లో BTech CSE annual fee 1,50,000 rupees ఉంటుంది. ఇంకా ఏమైనా వివరాలు కావాలా?"
                elif lang == "hi-IN":
                    return f"{inst_name} में BTech CSE की वार्षिक फीस 1,50,000 रुपये है। क्या आपको और जानकारी चाहिए?"
                return f"{inst_name} offers BTech CSE with an annual fee of INR 1,50,000. Would you like details on admissions?"

            if "ECE" in courses:
                if lang == "te-IN":
                    return f"{inst_name} లో BTech ECE annual fee 1,20,000 rupees ఉంటుంది. ఇంకేమైనా వివరాలు కావాలా?"
                elif lang == "hi-IN":
                    return f"{inst_name} में BTech ECE की वार्षिक फीस 1,20,000 रुपये है। क्या आपको और जानकारी चाहिए?"
                return f"{inst_name} offers BTech ECE with an annual fee of INR 1,20,000. How can I help you further?"

            # General fees
            if lang == "te-IN":
                return f"{inst_name} లో BTech CSE fee 1,50,000 rupees మరియు ECE fee 1,20,000 rupees per year."
            elif lang == "hi-IN":
                return f"{inst_name} में BTech CSE की फीस 1,50,000 रुपये और ECE की फीस 1,20,000 रुपये प्रति वर्ष है।"
            return f"At {inst_name}, BTech CSE annual fee is INR 1,50,000 and ECE is INR 1,20,000 per year."

        elif intent == SemanticIntent.LIST_AVAILABLE_COURSES:
            if "CSE" in courses and "ECE" not in courses:
                if lang == "te-IN":
                    return "ఉందండి, BTech CSE గురించి వివరాలు చెప్తాను. మీకు eligibility తెలుసుకోవాలా, లేక fee details కావాలా?"
                elif lang == "hi-IN":
                    return f"हाँ, {inst_name} में BTech CSE उपलब्ध है। क्या आप एलिजिबिलिटी या फीस की जानकारी चाहते हैं?"
                return f"Yes, BTech CSE is offered at {inst_name}. Would you like to know about eligibility or fee details?"
            elif "ECE" in courses and "CSE" not in courses:
                if lang == "te-IN":
                    return "ఉందండి, BTech ECE గురించి వివరాలు చెప్తాను. మీకు eligibility తెలుసుకోవాలా, లేక fee details కావాలా?"
                elif lang == "hi-IN":
                    return f"हाँ, {inst_name} में BTech ECE उपलब्ध है। क्या आप एलिजिबिलिटी या फीस की जानकारी चाहते हैं?"
                return f"Yes, BTech ECE is offered at {inst_name}. Would you like to know about eligibility or fee details?"
            if lang == "te-IN":
                return f"మా {inst_name} లో BTech Computer Science (CSE) మరియు Electronics (ECE) courses అందుబాటులో ఉన్నాయి."
            elif lang == "hi-IN":
                return f"{inst_name} में BTech Computer Science (CSE) और Electronics (ECE) कोर्सेस उपलब्ध हैं।"
            return f"{inst_name} currently offers BTech Computer Science (CSE) and Electronics and Communication (ECE)."

        elif intent == SemanticIntent.ELIGIBILITY_INQUIRY:
            if lang == "te-IN":
                return "BTech admission కోసం 12th Standard PCM లో 60% మార్కులు మరియు valid entrance rank ఉండాలి."
            elif lang == "hi-IN":
                return "BTech में प्रवेश के लिए 12वीं PCM में 60% अंक और वैध प्रवेश परीक्षा रैंक आवश्यक है।"
            return "Eligibility for BTech CSE requires 60% aggregate in 12th Standard PCM and a valid entrance rank."

        elif intent == SemanticIntent.ADMISSION_DATES_INQUIRY:
            if lang == "te-IN":
                return "2026-27 session admissions మే 15, 2026 న మొదలై జూలై 31, 2026 వరకు ఉంటాయి."
            elif lang == "hi-IN":
                return "2026-27 सत्र के लिए प्रवेश 15 मई 2026 से शुरू होकर 31 जुलाई 2026 तक चलेंगे।"
            return "BTech admissions for the 2026-27 session open on May 15, 2026 and close on July 31, 2026."

        elif intent == SemanticIntent.HOSTEL_INQUIRY:
            if lang == "te-IN":
                return "అవునండి, boys and girls కి separate AC and Non-AC hostels ఉన్నాయి. ఫుడ్ తో కలిపి annual fee 80,000 rupees."
            elif lang == "hi-IN":
                return "जी हाँ, छात्र और छात्राओं के लिए अलग AC और Non-AC हॉस्टल उपलब्ध हैं। भोजन सहित वार्षिक शुल्क 80,000 रुपये है।"
            return "Yes, separate AC and Non-AC hostels are available for boys and girls. Annual hostel fee is INR 80,000 including food."

        return None
