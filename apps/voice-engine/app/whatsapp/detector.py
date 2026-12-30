"""Topic interest and WhatsApp consent detection supporting English, Telugu, Telugish, Hindi, and Hinglish."""
import re
from typing import List, Optional, Tuple
from app.whatsapp.models import WhatsAppTopic, TopicInterest, ConsentState


class WhatsAppTopicDetector:
    """Detects caller interests across the V1 taxonomy with multilingual support."""

    # Direct WhatsApp delivery phrases in caller speech
    DIRECT_WHATSAPP_PATTERNS = [
        # English
        r"\b(?:send|share|text|forward|ping)\b.*?\b(?:whatsapp|wa)\b",
        r"\b(?:whatsapp|wa)\b.*?\b(?:me|details|brochure|fee|fees|info|it)\b",
        r"\bon\s+whatsapp\b",
        r"\bto\s+whatsapp\b",
        # Telugu / Telugish
        r"\bwhatsapp\s*(?:lo|ki|lo\s*pampandi|ki\s*pampandi|lo\s*pampistara|ki\s*pampistara|lo\s*pettandi)\b",
        r"వాట్సాప్\s*(?:లో|కి|లో\s*పంపండి|కి\s*పంపండి|లో\s*పంపు|లో\s*పంపిస్తారా)",
        r"\bpampistara\b.*?\bwhatsapp\b",
        r"\bwhatsapp\b.*?\bpampandi\b",
        # Hindi / Hinglish
        r"\bwhatsapp\s*(?:pe|par|me|mein)\s*(?:bhej|bhejo|bhejna|bhejenge|bhej\s*do|bhej\s*sakte\s*ho|bhej\s*dijiye)\b",
        r"व्हाट्सएप\s*(?:पर|पे|में)\s*(?:भेज|भेजो|भेज\s*दो|भेज\s*दीजिए|भेज\s*सकते\s*हो)",
        r"\bwhatsapp\b.*?\b(?:bhej\s*do|bhejo|bhej\s*sakte\s*ho)\b",
    ]

    # Topic patterns and keywords
    TOPIC_PATTERNS = {
        WhatsAppTopic.FEES: [
            # English
            r"\b(?:fee|fees|tuition|cost|charges|pricing|annual\s+fee|admission\s+fee|hostel\s+fee|how\s+much\s+is)\b",
            # Telugu & Telugish
            r"\b(?:fee\s+entha|fees\s+entha|entha\s+fee|karchu\s+entha|kharchu\s+entha|fizu|feezu)\b",
            r"ఫీజు|ఫీజులు|ఫీజ్|ఖర్చు|ఖర్చెంత|ఫీజెంత|ఎంతవుతుంది|ఎంతవుద్ది",
            # Hindi & Hinglish
            r"\b(?:kitni\s+fees|kitna\s+fee|kitna\s+kharch|kul\s+fees|shulk)\b",
            r"फीस|फी|शुल्क|लागत|कितनी\s+फीस|कितना\s+खर्च",
        ],
        WhatsAppTopic.COURSES: [
            # English
            r"\b(?:courses?|programs?|degrees?|branches?|streams?|what\s+courses|offering|offer)\b",
            # Telugu & Telugish
            r"\b(?:courses?\s+enti|courses?\s+unnayi|courses?\s+unnaya)\b",
            r"కోర్సులు|కోర్సు|కోర్స్|కోర్సులున్నాయి|కోర్సులున్నాయా|శాఖలు",
            # Hindi & Hinglish
            r"\b(?:courses?\s+hain|konse\s+course|kaunse\s+course)\b",
            r"कोर्स|कोर्सेस|पाठ्यक्रम|शाखाएं|डिग्री",
        ],
        WhatsAppTopic.ELIGIBILITY: [
            # English
            r"\b(?:eligibility|eligible|criteria|qualification|cutoff|requirements|min\s+percentage)\b",
            # Telugu & Telugish
            r"\b(?:eligibility\s+enti|eligible\s+ah|percentage\s+undali)\b",
            r"అర్హత|అర్హతలు|ఎలిజిబిలిటీ|కటాఫ్|శాతం\s+ఉండాలి",
            # Hindi & Hinglish
            r"\b(?:yogyata|patrata|eligibility\s+kya\s+hai)\b",
            r"योग्यता|पात्रता|एलिजिबिलिटी|कटऑफ",
        ],
        WhatsAppTopic.ADMISSION_DATES: [
            # English
            r"\b(?:admission\s+dates?|last\s+date|start\s+date|end\s+date|deadline|schedule|when\s+starts|when\s+open)\b",
            # Telugu & Telugish
            r"\b(?:last\s+date\s+eppudu|dates\s+eppudu|admissions\s+eppudu)\b",
            r"చివరి\s+తేదీ|ఆఖరి\s+తేదీ|ప్రవేశ\s+తేదీలు|తేదీ|ఎప్పుడు\s+ప్రారంభం|లాస్ట్\s+డేట్",
            # Hindi & Hinglish
            r"\b(?:aakhri\s+tarikh|last\s+date\s+kab|admission\s+kab)\b",
            r"अंतिम\s+तारीख|तारीख|तारीखें|शुरू\s+कब|दाखिला\s+तारीख",
        ],
        WhatsAppTopic.APPLICATION_PROCESS: [
            # English
            r"\b(?:application\s+process|how\s+to\s+apply|apply\s+online|registration\s+process|admission\s+process|portal|how\s+can\s+i\s+apply|apply\b)\b",
            # Telugu & Telugish
            r"\b(?:apply\s+ela\s+cheyali|process\s+enti|registration\s+ela)\b",
            r"దరఖాస్తు\s+ఎలా|అప్లై\s+ఎలా|రిజిస్ట్రేషన్|దరఖాస్తు\s+విధానం",
            # Hindi & Hinglish
            r"\b(?:apply\s+kaise\s+kare|aavedan\s+kaise|process\s+kya\s+hai)\b",
            r"आवेदन\s+कैसे|अप्लाई\s+कैसे|दाखिला\s+प्रक्रिया|पंजीकरण",
        ],
        WhatsAppTopic.HOSTEL: [
            # English
            r"\b(?:hostel|hostels|accommodation|room|rooms|mess\s+food|stay|boarding)\b",
            # Telugu & Telugish
            r"\b(?:hostel\s+unda|hostel\s+facilities|rooms\s+unnaya)\b",
            r"హాస్టల్|హాస్టల్స్|వసతి|రూమ్స్|భోజనం",
            # Hindi & Hinglish
            r"\b(?:hostel\s+suvidha|kamra|rehne\s+ki\s+jagah)\b",
            r"हॉस्टल|कमरा|रहने\s+की\s+सुविधा|छात्रावास",
        ],
        WhatsAppTopic.SCHOLARSHIP: [
            # English
            r"\b(?:scholarship|scholarships|fee\s+concession|financial\s+aid|merit\s+scholarship)\b",
            # Telugu & Telugish
            r"\b(?:scholarship\s+unda|fee\s+reimbursement)\b",
            r"స్కాలర్‌షిప్|స్కాలర్షిప్|ఫీజు\s+రాయితీ|రీయింబర్స్‌మెంట్",
            # Hindi & Hinglish
            r"\b(?:chhatravritti|fee\s+chhoot)\b",
            r"छात्रवृत्ति|स्कॉलरशिप|फीस\s+माफी",
        ],
        WhatsAppTopic.PLACEMENT: [
            # English
            r"\b(?:placements?|package|highest\s+package|average\s+package|companies\s+visiting|campus\s+drive|recruitment)\b",
            # Telugu & Telugish
            r"\b(?:placements\s+ela|package\s+entha|companies\s+vastaya)\b",
            r"ప్లేస్‌మెంట్స్|ప్లేస్మెంట్|ప్యాకేజీ|ఉద్యోగ\s+అవకాశాలు|కంపెనీలు",
            # Hindi & Hinglish
            r"\b(?:placement\s+kaisa|package\s+kitna|naukri)\b",
            r"प्लेसमेंट|पैकेज|वेतन|कंपनियां|नौकरी",
        ],
        WhatsAppTopic.DOCUMENTS_REQUIRED: [
            # English
            r"\b(?:documents?\s+(?:are\s+)?required|certificates?\s+(?:are\s+)?needed|which\s+(?:documents?|certificates?)|certificates?\s+and\s+documents|documents?\s+required|certificates?\s+needed|papers\s+needed|docs\s+required|documents?|certificates?)\b",
            # Telugu & Telugish
            r"\b(?:documents\s+enti|certificates\s+em\s+kavali)\b",
            r"ధృవీకరణ\s+పత్రాలు|సర్టిఫికెట్లు|డాక్యుమెంట్లు|కావాల్సిన\s+పత్రాలు",
            # Hindi & Hinglish
            r"\b(?:dastavez|kaunse\s+document|praman\s+patra)\b",
            r"दस्तावेज़|प्रमाण\s+पत्र|कागजात|कौन\s+से\s+दस्तावेज",
        ],
        WhatsAppTopic.CONTACT_COUNSELLOR: [
            # English
            r"\b(?:counsellor|counselor|admission\s+desk|speak\s+to\s+(?:someone|human|person|counsellor)|contact\s+details|phone\s+number)\b",
            # Telugu & Telugish
            r"\b(?:counsellor\s+tho\s+matladali|counsellor\s+number|counsellor\s+matladatara)\b",
            r"కౌన్సిలర్|కౌన్సెలర్|అడ్మిషన్\s+ఆఫీస్|ఫోన్\s+నంబర్|మాట్లాడించాలి",
            # Hindi & Hinglish
            r"\b(?:counsellor\s+se\s+baat|kaunselar|sampark\s+kare)\b",
            r"काउंसलर|सलाहकार|संपर्क\s+विवरण|बात\s+कराएं|फ़ोन\s+नंबर",
        ],
    }

    # Low-confidence markers that negate high-confidence topic detection when alone
    UNCERTAIN_MARKERS = [
        "maybe", "perhaps", "not sure", "don't know", "tell me something", "anything", "nothing",
        "hello", "hi", "hey", "okay", "ok", "fine", "hmm", "tell me", "listening"
    ]

    @classmethod
    def is_direct_whatsapp_request(cls, text: str) -> bool:
        """Check if user explicitly asked for WhatsApp dispatch in the utterance."""
        if not text or not text.strip():
            return False
        clean = text.lower().strip()
        for pat in cls.DIRECT_WHATSAPP_PATTERNS:
            if re.search(pat, clean, re.IGNORECASE):
                return True
        return False

    @classmethod
    def detect_topics(
        cls,
        text: str,
        detected_language: str = "en-IN",
        turn_id: Optional[str] = None
    ) -> List[TopicInterest]:
        """
        Detects all topics mentioned in caller speech with evidence and confidence scores.
        Distinguishes clear interest from weak inference.
        """
        if not text or not text.strip():
            return []

        clean = text.lower().strip()
        is_direct = cls.is_direct_whatsapp_request(clean)
        words = clean.split()

        # If it's a pure greeting or short uncertain phrase with no substantive content, return empty
        if len(words) <= 2 and any(clean == u for u in cls.UNCERTAIN_MARKERS):
            return []

        results: List[TopicInterest] = []

        for topic, patterns in cls.TOPIC_PATTERNS.items():
            matched_evidence = []
            for pat in patterns:
                matches = re.findall(pat, clean, re.IGNORECASE)
                if matches:
                    matched_evidence.extend([str(m) for m in matches if str(m)])

            if matched_evidence:
                evidence_str = matched_evidence[0]
                # Determine confidence:
                # Direct WhatsApp request with topic -> 0.95
                # Direct question or strong keyword match -> 0.85
                # Substantive sentence mentioning topic -> 0.80
                confidence = 0.95 if is_direct else 0.85

                results.append(TopicInterest(
                    topic=topic,
                    confidence=confidence,
                    evidence=evidence_str,
                    detected_language=detected_language,
                    turn_id=turn_id,
                    is_direct_request=is_direct
                ))

        return results

    @classmethod
    def detect_primary_topic(
        cls,
        text: str,
        detected_language: str = "en-IN",
        turn_id: Optional[str] = None
    ) -> Optional[TopicInterest]:
        """Detect the single highest confidence topic in the utterance, if any."""
        topics = cls.detect_topics(text, detected_language=detected_language, turn_id=turn_id)
        if not topics:
            return None
        # Specific domain inquiries take precedence over general fee/course words (e.g. "scholarship or fee concession")
        priority_order = {
            WhatsAppTopic.SCHOLARSHIP: 10,
            WhatsAppTopic.HOSTEL: 9,
            WhatsAppTopic.PLACEMENT: 8,
            WhatsAppTopic.APPLICATION_PROCESS: 7,
            WhatsAppTopic.DOCUMENTS_REQUIRED: 6,
            WhatsAppTopic.CONTACT_COUNSELLOR: 5,
            WhatsAppTopic.ELIGIBILITY: 4,
            WhatsAppTopic.ADMISSION_DATES: 3,
            WhatsAppTopic.FEES: 2,
            WhatsAppTopic.COURSES: 1,
        }
        return max(topics, key=lambda t: (t.confidence, len(t.evidence), priority_order.get(t.topic, 0)))


class WhatsAppConsentDetector:
    """Interprets caller response to WhatsApp consent offers separately from information requests."""

    POSITIVE_MARKERS = {
        # English
        "yes", "yeah", "yep", "sure", "please send", "sure send it", "go ahead",
        "send it", "send", "okay send", "send to whatsapp", "yes please", "yes send",
        "send details", "ok send", "definitely", "please do", "why not",
        # Telugu / Telugish
        "అవును", "అవునండి", "పంపండి", "సరే పంపండి", "వాట్సాప్‌లో పంపండి", "వాట్సాప్ కి పంపండి",
        "వాట్సాప్ లో పంపండి", "హా పంపండి", "సరేనండి పంపండి",
        "avunu", "avunandi", "pampandi", "sare pampandi", "ha pampandi", "sure pampandi",
        "avunu pampandi", "cheppandi pampandi", "sare pampu", "pampistara", "pampandi please",
        # Hindi / Hinglish
        "हाँ", "हां", "भेज दो", "जी हाँ", "भेज दीजिए", "ज़रूर", "भेज देना", "हाँ भेज दो",
        "haan", "ha", "bhej do", "bhej dijiye", "ha bhej do", "sure bhej do", "bhejo",
        "haan bhej dijiye", "bhej do please", "zaroor"
    }

    NEGATIVE_MARKERS = {
        # English
        "no", "no need", "don't send", "dont send", "not now", "no thanks",
        "stop", "cancel", "never", "not required", "no i don't want", "nope",
        "don't", "no dont send", "dont",
        # Telugu / Telugish
        "వద్దు", "వద్దండి", "అవసరం లేదు", "వద్దులే", "వద్దు లెండి",
        "vaddu", "vaddandi", "avasaram ledu", "oddhu", "oddu", "akkarledu", "vaddule",
        # Hindi / Hinglish
        "नहीं", "नहीं चाहिए", "मत भेजो", "रहने दो", "नहीं मत भेजो",
        "nahi", "nahi chahiye", "mat bhejo", "rahne do", "koi zaroorat nahi", "na"
    }

    AMBIGUOUS_MARKERS = {
        "maybe", "later", "not sure", "i don't know", "cant say", "can't say",
        "tarvata", "baad mein", "baad me", "inkemaina", "inka emaina",
        "చూద్దాం", "తర్వాత", "తరవాత", "बाद में", "शायद"
    }

    @classmethod
    def evaluate_consent(cls, user_text: str) -> ConsentState:
        """
        Interprets caller response specifically for consent.
        Ambiguous responses must NEVER be treated as consent.
        """
        if not user_text or not user_text.strip():
            return ConsentState.AMBIGUOUS

        clean = user_text.lower().strip()
        # Remove punctuation for clean matching
        cleaned_words = re.findall(r'[\w\u0900-\u097F\u0C00-\u0C7F]+', clean)
        cleaned_phrase = " ".join(cleaned_words)

        # 1. Negative consent check first (safety priority)
        if any(neg in cleaned_phrase for neg in [
            "no need", "don't send", "dont send", "not now", "no thanks", "not required",
            "avasaram ledu", "nahi chahiye", "mat bhejo", "rahne do", "అవసరం లేదు", "వద్దు"
        ]):
            return ConsentState.EXPLICITLY_DECLINED

        for neg in cls.NEGATIVE_MARKERS:
            # Check exact word match or whole phrase match
            if neg in cleaned_words or clean == neg:
                return ConsentState.EXPLICITLY_DECLINED

        # 2. Check for follow-up domain queries: If caller asked an unrelated domain question,
        # it is an ambiguous/pivot response, NOT consent!
        has_new_domain_query = any(w in cleaned_words for w in [
            "hostel", "placement", "eligibility", "dates", "counselor", "apply", "scholarship",
            "హాస్టల్", "ప్లేస్మెంట్", "అర్హత", "हॉस्टल", "प्लेसमेंट"
        ])
        if has_new_domain_query:
            return ConsentState.AMBIGUOUS

        # 3. Check for explicitly ambiguous words
        for amb in cls.AMBIGUOUS_MARKERS:
            if amb in cleaned_phrase or amb in cleaned_words:
                return ConsentState.AMBIGUOUS

        # 4. Check for positive consent
        if any(pos in cleaned_phrase for pos in [
            "please send", "sure send it", "send it", "okay send", "send to whatsapp", "yes please",
            "yes send", "pampandi", "sare pampandi", "ha pampandi", "bhej do", "bhej dijiye",
            "వాట్సాప్‌లో పంపండి", "వాట్సాప్ కి పంపండి", "भेज दीजिए", "भेज दो"
        ]):
            return ConsentState.EXPLICITLY_ACCEPTED

        for pos in cls.POSITIVE_MARKERS:
            if pos in cleaned_words or clean == pos:
                return ConsentState.EXPLICITLY_ACCEPTED

        # Default fallback: Anything not distinctly affirmative or negative is strictly AMBIGUOUS
        return ConsentState.AMBIGUOUS
