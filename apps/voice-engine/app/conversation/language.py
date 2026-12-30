"""Multilingual detection, script recognition, and language preference parsing."""
import re
from typing import Optional, Tuple, Dict

SUPPORTED_LANGUAGES = {
    "en-IN": "English",
    "hi-IN": "Hindi",
    "te-IN": "Telugu"
}

LANGUAGE_NAMES = {
    "en-IN": "English",
    "hi-IN": "Hindi (हिन्दी)",
    "te-IN": "Telugu (తెలుగు)"
}

INITIAL_GREETING_TEMPLATE = (
    "Hello! You've reached {institution_name} admissions. How can I help you today?"
)
INITIAL_GREETING_TELUGU = (
    "హలో అండి! మీరు {institution_name} admissions కి కాల్ చేశారు. చెప్పండి, మీకు ఎలా సహాయం చేయగలను?"
)
INITIAL_GREETING_HINDI = (
    "नमस्ते! आपने {institution_name} के एडमिशन ऑफिस में कॉल किया है। बताइए, मैं आपकी क्या सहायता कर सकता हूँ?"
)

LANGUAGE_STYLE_MAPPING = {
    "te-IN": "telugish",
    "hi-IN": "hinglish",
    "en-IN": "indian_english"
}

# Conversational Greeting Responses (when caller says hello/hi, avoiding duplicate intro restarts)
GREETING_RESPONSES = {
    "te-IN": "హలో అండి, చెప్పండి.",
    "hi-IN": "नमस्ते! हाँ बताइए, मैं आपकी क्या सहायता कर सकता हूँ?",
    "en-IN": "Hello! Yes, please tell me. How can I help?"
}

# Direct Language Selection Acknowledgments (when caller explicitly selects language)
LANGUAGE_SELECTION_ACKNOWLEDGMENT = {
    "te-IN": "ఖచ్చితంగా అండి, ఇకపై తెలుగులో మాట్లాడుకుందాం. చెప్పండి, మీకు ఏ సమాచారం కావాలి?",
    "hi-IN": "ज़रूर, हिंदी में बात करते हैं। बताइए, आपको क्या जानकारी चाहिए?",
    "en-IN": "Sure, continuing in English. How can I help you today?"
}

INITIAL_ACKNOWLEDGMENT = LANGUAGE_SELECTION_ACKNOWLEDGMENT

CONSENT_YES_RESPONSE = {
    "te-IN": "ధన్యవాదాలు. మీకు ఏ course గురించి తెలుసుకోవాలి?",
    "hi-IN": "धन्यवाद। आप किस कोर्स के बारे में जानना चाहते हैं?",
    "en-IN": "Thank you. Which course would you like to know about?"
}

CONSENT_NO_RESPONSE = {
    "te-IN": "పరవాలేదు. మీ సమయం ఇచ్చినందుకు ధన్యవాదాలు. మీ రోజు శుభంగా ఉండాలి.",
    "hi-IN": "कोई बात नहीं। आपका समय देने के लिए धन्यवाद। आपका दिन शुभ हो।",
    "en-IN": "No problem. Thank you for your time. Have a great day."
}

CONSENT_AMBIGUOUS_CLARIFICATION = {
    "te-IN": "మనం కొనసాగించాలనుకుంటున్నారా?",
    "hi-IN": "क्या आप आगे बात करना चाहेंगे?",
    "en-IN": "Would you like to continue?"
}

SWITCH_ACKNOWLEDGMENT = {
    "en-IN": "Sure, I will speak with you in English. How can I help you today?",
    "hi-IN": "ज़रूर, अब से हम हिंदी में बात करेंगे। बताइए, आपको क्या जानकारी चाहिए?",
    "te-IN": "ఖచ్చితంగా అండి, ఇకపై తెలుగులో మాట్లాడుకుందాం. చెప్పండి, మీకు ఏ సమాచారం కావాలి?"
}

UNSUPPORTED_LANGUAGE_SWITCH_RESPONSE = {
    "te-IN": "క్షమించండి, నేను ప్రస్తుతం తెలుగు, ఇంగ్లీష్ లేదా హిందీలో మాత్రమే మాట్లాడగలను. మీకు ఏ భాషలో సహాయం కావాలి?",
    "hi-IN": "माफ़ कीजिए, मैं वर्तमान में केवल हिंदी, अंग्रेज़ी या तेलुगु में बात कर सकती हूँ। आप किस भाषा में बात करना चाहेंगे?",
    "en-IN": "I apologize, currently I can assist you in English, Telugu, or Hindi. Which language would you prefer?",
}


def get_unsupported_language_switch_response(current_lang: str, allowed_langs: Optional[list] = None) -> str:
    """Polite refusal in caller's current language explaining supported languages."""
    return UNSUPPORTED_LANGUAGE_SWITCH_RESPONSE.get(
        current_lang,
        UNSUPPORTED_LANGUAGE_SWITCH_RESPONSE["en-IN"]
    )

LANGUAGE_CLARIFICATION_PROMPT = {
    "en-IN": "Sure. Which language do you prefer: English, Hindi, or Telugu?",
    "hi-IN": "नमस्ते। आप किस भाषा में बात करना पसंद करेंगे: इंग्लिश, हिंदी, या तेलुगु?",
    "te-IN": "నమస్కారం. మీరు ఏ భాషలో మాట్లాడాలనుకుంటున్నారు: ఇంగ్లీష్, హిందీ, లేదా తెలుగు?"
}

BARGE_IN_ACKNOWLEDGMENT = {
    "te-IN": "అవును, చెప్పండి.",
    "hi-IN": "हाँ, बोलिए.",
    "en-IN": "Sure, go ahead."
}


class ConsentResponseParser:
    """Classifies user response to the two-minute consent question."""

    AMBIGUOUS_MARKERS = {
        # English
        "maybe", "not sure", "not really", "might be", "dont know", "don't know", "can't say", "cant say",
        # Hindi
        "पता नहीं", "शायद", "देखते हैं", "सोचते हैं", "मालूम नहीं",
        # Telugu
        "ఏమో", "చూద్దాం", "తెలీదు", "తెలియదు", "చెప్పలేను", "ఆలోచిస్తా"
    }

    YES_MARKERS = {
        # English
        "yes", "sure", "okay", "ok", "yeah", "yup", "yes you can", "please go ahead", "go ahead", "of course",
        "continue", "talk", "speak", "fine", "alright", "why not", "carry on",
        # Hindi
        "हाँ", "हां", "ठीक है", "जी हाँ", "जी हां", "हां बोलिए", "हाँ बोलिए", "ज़रूर", "जरूर", "बोलिए", "कर सकते हैं", "बात कीजिए",
        "haan", "theek hai", "ji haan", "boliye", "zaroor", "bilkul",
        # Telugu
        "అవును", "సరే", "మాట్లాడండి", "అవునండి", "అవును మాట్లాడండి", "తప్పకుండా", "చెప్పండి", "హా", "మాట్లాడవచ్చు", "సరేనండి", "ఓకే",
        "avunu", "sare", "matladandi", "avunandi", "tappakunda", "cheppandi", "haa", "ha"
    }

    NO_MARKERS = {
        # English
        "no", "not now", "no thank you", "no thanks", "nope", "i am busy", "busy", "don't want", "dont want", "later", "stop", "cancel", "bye",
        # Hindi
        "नहीं", "अभी नहीं", "ना", "नहीं चाहिए", "मत करो", "बाद में", "व्यस्त",
        "nahi", "nahin", "abhi nahi", "na", "baad mein",
        # Telugu
        "వద్దు", "ఇప్పుడు వద్దు", "లేదు", "వద్దండి", "బిజీ", "తర్వాత", "ఆపండి",
        "vaddu", "ippudu vaddu", "ledu", "vaddandi", "tarvata"
    }

    @classmethod
    def parse_consent_response(cls, text: str) -> str:
        """Returns 'YES', 'NO', or 'AMBIGUOUS'."""
        clean = text.lower().strip()
        # Normalize punctuation to spaces so 'yes, you can' -> 'yes you can'
        norm_phrase = " ".join(re.sub(r'[^\w\s]', ' ', clean).split())
        words = set(norm_phrase.split())
        
        # 1. Check Ambiguous markers first
        for amb_word in cls.AMBIGUOUS_MARKERS:
            norm_amb = " ".join(re.sub(r'[^\w\s]', ' ', amb_word).split())
            if norm_amb in norm_phrase or norm_amb in words:
                return "AMBIGUOUS"

        # 2. Check NO
        for no_word in cls.NO_MARKERS:
            norm_no = " ".join(re.sub(r'[^\w\s]', ' ', no_word).split())
            if " " in norm_no:
                if norm_no in norm_phrase:
                    return "NO"
            else:
                if norm_no in words:
                    return "NO"

        # 3. Check YES
        for yes_word in cls.YES_MARKERS:
            norm_yes = " ".join(re.sub(r'[^\w\s]', ' ', yes_word).split())
            if " " in norm_yes:
                if norm_yes in norm_phrase:
                    return "YES"
            else:
                if norm_yes in words:
                    return "YES"

        return "AMBIGUOUS"


class LanguageDetector:
    """Detects and categorizes language scripts for Indian multilingual voice interactions."""

    TELUGU_RANGE = (0x0C00, 0x0C7F)
    DEVANAGARI_RANGE = (0x0900, 0x097F)

    # Common Telugu Roman keywords
    TELUGU_ROMAN_MARKERS = {
        "eppudu", "entha", "ekkada", "ela", "avuthundi", "avutundi", "undha", "undi",
        "cheskovali", "cheppandi", "kavali", "telusukovali", "namaskaram", "namaste",
        "matladandi", "matladu", "lo", "cheppandi", "matladali", "naaku",
        "andi", "meeku", "mana", "daggara", "ememi", "unnayi", "unnaayi", "unnayandi",
        "matladathara", "matladatara", "telustunda", "telusaa", "kavalenu", "unte", "unnara"
    }

    # Common Hindi Roman keywords
    HINDI_ROMAN_MARKERS = {
        "kab", "kitna", "kahan", "kaise", "hoga", "hogi", "hai", "karna", "bataiye",
        "chahiye", "pata", "batao", "namaskar", "namaste", "baat", "kijiye", "boliye", "mein", "karni"
    }

    @classmethod
    def detect_language(cls, text: str) -> str:
        """
        Detect language code from text.
        Returns:
            "te-IN" for Telugu or Roman Telugu
            "hi-IN" for Hindi or Roman Hindi
            "en-IN" for English or default Indian English
        """
        if not text:
            return "en-IN"

        # Check native Unicode scripts
        has_telugu = any(cls.TELUGU_RANGE[0] <= ord(c) <= cls.TELUGU_RANGE[1] for c in text)
        if has_telugu:
            return "te-IN"

        has_devanagari = any(cls.DEVANAGARI_RANGE[0] <= ord(c) <= cls.DEVANAGARI_RANGE[1] for c in text)
        if has_devanagari:
            return "hi-IN"

        # Check Romanized code-mixing markers
        tokens = set(re.findall(r"\b[a-zA-Z]+\b", text.lower()))
        telugu_matches = tokens.intersection(cls.TELUGU_ROMAN_MARKERS)
        hindi_matches = tokens.intersection(cls.HINDI_ROMAN_MARKERS)

        if len(telugu_matches) >= 1 and (len(telugu_matches) >= len(hindi_matches)):
            return "te-IN"
        if len(hindi_matches) >= 1:
            return "hi-IN"

        return "en-IN"


class LanguagePreferenceParser:
    """Parses initial language selections and explicit language switch requests."""

    @classmethod
    def is_ambiguous_greeting(cls, text: str) -> bool:
        """Check if utterance is just an initial greeting with no language preference indicated."""
        if not text:
            return True
        clean = text.lower().strip().strip(".,-?!;:()\"'")
        greetings = {
            "hello", "hi", "hey", "namaste", "namaskar", "namaskaram",
            "హలో", "నమస్కారం", "నమస్తే", "नमस्ते", "नमस्कार", "हेलो", "हाँ", "హా"
        }
        return clean in greetings

    @classmethod
    def parse_language_preference(cls, text: str) -> Optional[str]:
        """
        Parses initial user response to select preferred language.
        Supports natural language, native scripts, and code-mixed answers.
        Returns 'en-IN', 'hi-IN', 'te-IN', or None if completely ambiguous (like just 'hello').
        """
        if not text:
            return None

        if cls.is_ambiguous_greeting(text):
            return None

        # Check native Unicode scripts
        if any(0x0C00 <= ord(c) <= 0x0C7F for c in text):
            return "te-IN"
        if any(0x0900 <= ord(c) <= 0x097F for c in text):
            return "hi-IN"

        normalized = text.lower().strip()

        # 1. Check Telugu patterns
        telugu_patterns = [
            "telugu", "telgu", "telug", "telg", "pelugu", "talugu", "tilugu",
            "payu", "tell you", "tellu", "telu", "మాట్లాడతాను", "మాట్లాడండి",
            "matladandi", "matladu", "తెలుగులో"
        ]
        if any(k in normalized for k in telugu_patterns):
            return "te-IN"

        # 2. Check Hindi patterns
        hindi_patterns = ["hindi", "hind", "hndi", "हिंदी", "हिन्दी", "बात करो", "बात करें", "boliye"]
        if any(k in normalized for k in hindi_patterns):
            return "hi-IN"

        # 3. Check English patterns
        english_patterns = ["english", "inglish", "ఇంగ్లీష్", "इंग्लिश"]
        if any(k in normalized for k in english_patterns) or re.search(r"\beng\b", normalized):
            return "en-IN"

        # 4. If user speaks in sentences or asks admission question, deduce from LanguageDetector
        detected = LanguageDetector.detect_language(text)
        if detected != "en-IN":
            return detected
        # A short English-looking reply ("Hello Amit sir", "Can you", "Okay madam") is usually a
        # greeting, a name or a misheard word, not a choice of English. Keep the call's language.
        if cls.is_short_latin_reply(text):
            return None
        if len(normalized.split()) >= 2:
            return detected

        return None

    @classmethod
    def names_language(cls, text: str) -> bool:
        """True when the caller says a language name (a choice of language), e.g. 'English', 'Hindi lo', 'తెలుగు'."""
        if not text:
            return False
        low = text.lower()
        return bool(re.search(r"\b(english|inglish|hindi|telugu)\b", low)) or any(
            k in text for k in ("ఇంగ్లీష్", "ఇంగ్లిష్", "హిందీ", "తెలుగు", "इंग्लिश", "अंग्रेज़ी", "हिंदी", "हिन्दी", "तेलुगु"))

    @classmethod
    def is_short_latin_reply(cls, text: str) -> bool:
        """True for a short (under 4 words) reply written only in Latin letters."""
        if not text:
            return True
        if any(ord(c) > 0x024F for c in text):
            return False
        words = [w for w in re.split(r"[\s,.!?;:]+", text.strip()) if w]
        return len(words) < 4

    @classmethod
    def detect_language_switch(cls, text: str) -> Optional[str]:
        """
        Detects if the user is explicitly requesting to switch languages during the call.
        Requires explicit language-switch intent (e.g. 'Can you speak in English?', 'Please speak English',
        'English please', 'English lo matladandi', 'ఓకే, ఇంగ్లీష్లో మాట్లాడవచ్చు కదా?', 'తెలుగులో మాట్లాడండి').
        Does NOT trigger on normal domain queries that happen to contain script or domain terms
        like 'Telugu engineering courses', 'What is the CSE fee?', or 'మీ దగ్గర CSE ఉందా?'.
        Returns the new language code ('en-IN', 'hi-IN', 'te-IN') or None.
        """
        if not text:
            return None

        clean = text.lower().strip()

        # 1. Explicit English switch requests
        english_phrases = [
            r"\b(are|can|could|may|shall|will|would|do)\s+(you|we|i)\s+(please\s+)?(speak|speaking|talk|talking)\s+(in\s+)?english\b",
            r"\b(are\s+you|can\s+you|do\s+you)\s+(know\s+)?english\b",
            r"\b(can|could|may|shall)\s+(you|we)\s+switch\s+(to\s+)?english\b",
            r"\bswitch\s*(to\s*)?english\b",
            r"\b(please\s+)?(speak|speaking|talk|talking)\s+(in\s+)?english(\s+please)?\b",
            r"\b(i\s*want|prefer|need)\s*(to\s+speak\s+in\s+)?english\b",
            r"\benglish\s*(please|only)\b",
            r"\b(in\s*)?english\s*please\b",
            r"\bin\s*english\b",
            r"^\s*(english|inglish)\s*[.?!]?$",
            r"\benglish\s*(lo|me|mein)?\s*(matladandi|matladu|matladavacha|matladavachu|cheppandi|boliye|baat\s*kijiye)\b",
            r"\benglish\s*lo\b",
            r"(ఇంగ్లీష్|ఇంగ్లీషు|ఇంగ్లిష్|इंग्लिश)\s*(లో|में)?\s*(చెప్పండి|మాట్లాడండి|మాట్లాడవచ్చు|మాట్లాడగలరా|మాట్లాడదాం|బోలియే|बताइए)?",
            r"^\s*(ఓకే\s*[,.]?\s*)?(ఇంగ్లీష్|ఇంగ్లీషు|ఇంగ్లిష్|इंग्लिश)\s*.*?(మాట్లాడ|చెప్ప|బోలి)?.*?[.?!]?$",
            r".*speaking\s+in\s+english.*"
        ]
        if any(re.search(p, clean, re.IGNORECASE) for p in english_phrases):
            return "en-IN"

        # 2. Explicit Hindi switch requests
        hindi_phrases = [
            r"\b(are|can|could|may|shall|will|would|do)\s+(you|we|i)\s+(please\s+)?(speak|speaking|talk|talking)\s+(in\s+)?hindi\b",
            r"\b(can|could|may|shall)\s+(you|we)\s+switch\s+(to\s+)?hindi\b",
            r"\bswitch\s*to\s*hindi\b",
            r"\b(please\s+)?(speak|speaking|talk|talking)\s*(in\s*)?hindi(\s+please)?\b",
            r"\b(i\s*want|prefer|need)\s*(to\s+speak\s+in\s+)?hindi\b",
            r"\bhindi\s*(me|mein|lo|please)?\s*(baat\s*(kijiye|karo|karna)|boliye|batao|cheppandi)\b",
            r"\bhindi\s*(me|mein)\b",
            r"\b(in\s*)?hindi\s*please\b",
            r"\bhindi\s*(please|only)\b",
            r"^\s*(hindi|hndi|hind)\s*[.?!]?$",
            r"^\s*(हिंदी|हिन्दी)\s*[.?!]?$",
            r"^\s*(హిందీ)\s*[.?!]?$",
            r"(अब\s*)?(हिंदी|हिन्दी)\s*(में)?\s*(बोलिए|बात\s*(करें|करो|कीजिए)|बताइए)",
            r"(ఇక\s*)?(హిందీ|హిందీలో)\s*(లో|మే|మెయిన్)?\s*(మాట్లాడండి|చెప్పండి|బోలియే|బాత్\s*కీజియే)?",
            r".*speaking\s+in\s+hindi.*"
        ]
        if any(re.search(p, clean, re.IGNORECASE) for p in hindi_phrases):
            return "hi-IN"

        # 3. Explicit Telugu switch requests
        telugu_phrases = [
            r"\b(are|can|could|may|shall|will|would|do)\s+(you|we|i)\s+(please\s+)?(speak|speaking|talk|talking)\s+(in\s+)?telugu\b",
            r"\b(are\s+you|can\s+you|do\s+you)\s+(know\s+)?telugu\b",
            r"\b(can|could|may|shall)\s+(you|we)\s+switch\s+(to\s+)?telugu\b",
            r"\bswitch\s*to\s*telugu\b",
            r"\b(please\s+)?(speak|speaking|talk|talking)\s*(in\s+)?telugu(\s+please)?\b",
            r"\b(i\s*want|prefer|need)\s*(to\s+speak\s+in\s+)?telugu\b",
            r"\btelugu\s*(lo|me|mein|please)?\s*(matladandi|matladu|matladavacha|matladavachu|cheppandi|boliye|matladathara|matladatara)\b",
            r"\btelugu\s*lo\b",
            r"\b(in\s*)?telugu\s*please\b",
            r"\btelugu\s*(please|only)\b",
            r"\bin\s+telugu\b",
            r"^\s*(telugu|telgu|telug|telg)\s*[.?!]?$",
            r"^\s*(తెలుగు)\s*[.?!]?$",
            r"^\s*(तेलुगु|तेलगू|तेलुगू)\s*[.?!]?$",
            r"(ఇక|ఇకపై|ఇప్పుడు|సరే)?\s*తెలుగులో\s*(మాట్లాడండి|మాట్లాడతాను|చెప్పండి|మాట్లాడవచ్చు|మాట్లాడగలరా|మాట్లాడదాం)?",
            r"(నాకు\s*)?తెలుగులో\s*మాట్లాడాలి",
            r"(now\s+)?(in\s+)?telugu(\s+please)?",
            r".*speaking\s+in\s+telugu.*"
        ]
        if any(re.search(p, clean, re.IGNORECASE) for p in telugu_phrases):
            return "te-IN"

        # 4. Regional Indian language switch requests (detect intent for policy validation)
        regional_map = [
            ("ta-IN", [r"\b(speak|talk|switch\s+to|in)\s+tamil\b", r"^\s*tamil\s*[.?!]?$", r"தமிழ்"]),
            ("kn-IN", [r"\b(speak|talk|switch\s+to|in)\s+kannada\b", r"^\s*kannada\s*[.?!]?$", r"ಕನ್ನಡ"]),
            ("ml-IN", [r"\b(speak|talk|switch\s+to|in)\s+malayalam\b", r"^\s*malayalam\s*[.?!]?$", r"മലയാളം"]),
            ("mr-IN", [r"\b(speak|talk|switch\s+to|in)\s+marathi\b", r"^\s*marathi\s*[.?!]?$", r"मराठी"]),
            ("bn-IN", [r"\b(speak|talk|switch\s+to|in)\s+bengali\b", r"^\s*bengali\s*[.?!]?$", r"বাংলা"]),
            ("gu-IN", [r"\b(speak|talk|switch\s+to|in)\s+gujarati\b", r"^\s*gujarati\s*[.?!]?$", r"ગુજરાતી"]),
            ("pa-IN", [r"\b(speak|talk|switch\s+to|in)\s+punjabi\b", r"^\s*punjabi\s*[.?!]?$", r"ਪੰਜਾਬੀ"]),
            ("or-IN", [r"\b(speak|talk|switch\s+to|in)\s+odia\b", r"^\s*odia\s*[.?!]?$", r"ଓଡ଼ିଆ"]),
            ("as-IN", [r"\b(speak|talk|switch\s+to|in)\s+assamese\b", r"^\s*assamese\s*[.?!]?$", r"অসমীয়া"]),
            ("ur-IN", [r"\b(speak|talk|switch\s+to|in)\s+urdu\b", r"^\s*urdu\s*[.?!]?$", r"اردو"]),
        ]
        for lang_code, patterns in regional_map:
            if any(re.search(p, clean, re.IGNORECASE) for p in patterns):
                return lang_code

        return None

    @classmethod
    def strip_language_switch_phrases(cls, text: str) -> str:
        """
        Removes language switch command prefixes from the query text.
        Example: 'Switch to Hindi, what is the CSE fee?' -> 'what is the CSE fee?'
        """
        if not text:
            return ""

        patterns = [
            r"^(please\s*)?switch\s*to\s*(hindi|telugu|english)\s*[,.-]?\s*",
            r"^(can|could|may|shall|will|would)\s+(you|we|i)\s+(please\s+)?(speak|talk)\s+(in\s+)?(hindi|telugu|english)\s*[,.-?]?\s*",
            r"^(please\s*)?(speak|talk)\s+(in\s+)?(hindi|telugu|english)(\s+please)?\s*[,.-]?\s*",
            r"^(hindi|telugu|english)\s*(me|mein|lo|please)?\s*(boliye|matladandi|cheppandi|baat\s*kijiye)?\s*[,.-]?\s*",
            r"^(english|telugu|hindi)\s*please\s*[,.-]?\s*",
            r"^(ఓకే\s*[,.]?\s*)?(ఇంగ్లీష్|ఇంగ్లీషు|తెలుగు|హిందీ)\s*(లో)?\s*(మాట్లాడండి|మాట్లాడవచ్చు|మాట్లాడగలరా|చెప్పండి)?(\s*కదా)?\s*[,.-?]?\s*",
            r"^(हिंदी\s*में\s*बोलिए|తెలుగులో\s*మాట్లాడండి|హిందీలో\s*మాట్లాడండి|హిందీ\s*మే\s*బోలియే|तेलुगु\s*में\s*बोलिए|ఇంగ్లీష్\s*లో\s*మాట్లాడండి)\s*[,.-]?\s*",
            r"^(nahi|లేదు|नहीं)\s*[,.-]?\s*"
        ]
        stripped = text.strip()
        for pat in patterns:
            stripped = re.sub(pat, "", stripped, flags=re.IGNORECASE).strip()
        return stripped if stripped else text.strip()


def normalize_multilingual_text(text: str) -> str:
    """Normalize whitespace and remove non-speech artifacts."""
    if not text:
        return ""
    normalized = re.sub(r"\s+", " ", text).strip()
    return normalized
