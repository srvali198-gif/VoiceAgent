"""Speech text normalizer to ensure natural pronunciation of numeric descriptors, acronyms, and names."""
import re
from typing import Dict, Optional, Tuple

DIGIT_DESCRIPTOR_MAP: Dict[str, str] = {
    "2": "two",
    "3": "three",
    "4": "four",
    "5": "five",
    "6": "six",
    "7": "seven",
    "8": "eight",
    "9": "nine",
    "10": "ten",
    "11": "eleven",
    "12": "twelve"
}

# Matches explicit descriptors like "10-digit", "10 digit", "10 digits", "10-Digit"
DESCRIPTOR_PATTERN = re.compile(
    r'\b(2|3|4|5|6|7|8|9|10|11|12)([ -]?)(digits?)\b',
    re.IGNORECASE
)


# Customer-specific names and how to say them now live in each agent's settings
# (custom_settings["pronunciations"]); nothing customer-specific belongs in code.
PRONUNCIATIONS: list = []

# Telugu names of English letters, used when a short form is spelled out ("ISC" -> "ఐ ఎస్ సి").
_TE_LETTERS = {
    "A": "ఏ", "B": "బి", "C": "సి", "D": "డి", "E": "ఈ", "F": "ఎఫ్", "G": "జి", "H": "హెచ్", "I": "ఐ",
    "J": "జె", "K": "కె", "L": "ఎల్", "M": "ఎం", "N": "ఎన్", "O": "ఓ", "P": "పి", "Q": "క్యూ", "R": "ఆర్",
    "S": "ఎస్", "T": "టి", "U": "యు", "V": "వి", "W": "డబ్ల్యూ", "X": "ఎక్స్", "Y": "వై", "Z": "జెడ్",
}
# Ordinary words that are sometimes written in capitals; never spell these out.
_PLAIN_CAPS = {
    "NOT", "YES", "NO", "AND", "THE", "FOR", "ALL", "NEW", "NOW", "OK", "OKAY", "ARE", "YOU", "CAN", "HOW",
    "WHY", "WHO", "OUR", "BUT", "ONE", "TWO", "SIX", "TEN", "FREE", "ONLY", "VERY", "HOME", "HELLO", "SIR",
}
_PLUS = {"te": " ప్లస్ ", "hi": " प्लस ", "en": " plus "}


def _lang_family(language_code, is_telugu):
    if is_telugu:
        return "te"
    lc = str(language_code or "").lower()
    return "hi" if lc.startswith("hi") else "en"


_DIGIT_WORDS = {"0": "zero", "1": "one", "2": "two", "3": "three", "4": "four", "5": "five", "6": "six",
                "7": "seven", "8": "eight", "9": "nine"}
_PHONE = re.compile(r"(?<![\d.,])(?:\+?91[\s-]?)?(?:\d[\s-]?){9,10}\d(?![\d,])")


def group_phone_numbers(text):
    """'9876543210' -> 'nine eight seven, six five four, three two one zero' (digit by digit, in groups), so callers
    can write it down. Measured: plain digits made the voice skip the following words, and '987, 654' was read as
    'nine hundred eighty-seven'.
    Amounts (with commas or a rupee sign) are never touched."""
    def repl(m):
        start = m.start()
        before = m.string[max(0, start - 4):start].lower()
        if "₹" in before or "rs" in before or "inr" in before:
            return m.group(0)
        d = re.sub(r"\D", "", m.group(0))
        if len(d) == 12 and d.startswith("91"):
            d = d[2:]
        if len(d) == 10:
            groups = [d[:3], d[3:6], d[6:]]
        elif len(d) == 11 and d.startswith("0"):
            groups = [d[:3], d[3:7], d[7:]]
        else:
            return m.group(0)
        return ", ".join(" ".join(_DIGIT_WORDS[c] for c in g) for g in groups)
    return _PHONE.sub(repl, text)


def apply_pronunciation_overrides(text, language_code, overrides):
    """Agent-specific spoken forms, e.g. {"word": "Kotak", "te-IN": "కోటక్", "en-IN": "Ko tuck"}.
    Longest words first; whole-word, case-insensitive; never inserts punctuation."""
    if not text or not overrides:
        return text
    lc = str(language_code or "")
    fam = lc.split("-")[0]
    items = [o for o in overrides if isinstance(o, dict) and str(o.get("word") or "").strip()]
    for o in sorted(items, key=lambda o: -len(str(o["word"]))):
        say = o.get(lc) or o.get(fam) or o.get("say") or o.get("default")
        if not say:
            continue
        word = str(o["word"]).strip()
        pat = r"(?<![A-Za-z0-9])" + r"\s*".join(re.escape(w) for w in word.split()) + r"(?![A-Za-z0-9])"
        text = re.sub(pat, lambda _m: str(say), text, flags=re.IGNORECASE)
    return text


def split_joined_words(text):
    """'BajajFinserv' -> 'Bajaj Finserv', 'eKYC' -> 'e KYC' (a lower-case letter followed by a capital)."""
    return re.sub(r"(?<=[a-z])(?=[A-Z])", " ", text)


def spell_short_forms(text, fam):
    """Spell letter by letter only the short forms people say as letters: 3 letters or fewer (ISC, CSE, AI)
    or no vowel at all (HDFC). Words people say as words (NEET, AIIMS, NASA, SEBI) are left alone."""
    if fam != "te":
        # English and Hindi voices read short forms correctly as written; Telugu needs the letter names.
        return text

    def repl(m):
        tok = m.group(0)
        if tok in _PLAIN_CAPS:
            return tok
        if len(tok) <= 3 or not any(v in tok for v in "AEIOU"):
            if fam == "te":
                # Joined (ఎస్ఓసీ) reads as one fluent word; spaced (ఎస్ ఓ సీ) makes the voice stop after every letter.
                sep = "" if __import__("os").getenv("TTS_TE_ACRONYM_JOINED", "false").lower() == "true" else " "
                return sep.join(_TE_LETTERS.get(c, c) for c in tok)
            return " ".join(tok)
        return tok
    return re.sub(r"(?<![A-Za-z0-9])[A-Z]{2,6}(?![A-Za-z0-9])", repl, text)


class SpeechTextNormalizer:
    """Normalizes written text for natural TTS pronunciation while preserving data integrity."""

    @classmethod
    def normalize_for_speech(cls, text: str, language_code: Optional[str] = None, overrides: Optional[list] = None) -> str:
        """
        Normalizes descriptors ('10-digit' -> 'ten-digit'), standardizes acronyms for fluent TTS,
        expands currency symbols without double-normalization, normalizes Telugu brand phonetics (WhatsApp -> వాట్సాప్),
        and cleans whitespace while keeping names, numbers, and English speech intact.
        """
        if not text:
            return text

        # 0. Strip internal reasoning tags and markdown formatting
        text = re.sub(r'<think>.*?</think>', '', text, flags=re.DOTALL)
        # 0b. The agent's own pronunciation list (from its settings) wins over every general rule.
        text = apply_pronunciation_overrides(text, language_code, overrides)
        # Treat service availability as a phrase before digit or slash expansion.
        # Exclude dates, longer identifiers, fractions and URL paths.
        spoken_hours = {"te": "రోజంతా, వారంలో ఏడు రోజులూ",
                        "hi": "चौबीसों घंटे, हफ्ते के सातों दिन"}.get(
                            str(language_code or "").split("-")[0], "twenty four seven")
        text = re.sub(r"(?<![\w/])24\s*[/xX×]\s*7(?![\w/]|[.]\d)", spoken_hours, text)
        text = re.sub(r'[*_~`#>]', '', text)
        text = re.sub(r'^\s*[-*•]\s+', '', text, flags=re.MULTILINE)

        # 1. Normalize numeric descriptors
        def _replace_descriptor(match: re.Match) -> str:
            num = match.group(1)
            sep = match.group(2)
            word = match.group(3)
            word_equiv = DIGIT_DESCRIPTOR_MAP.get(num, num)
            return f"{word_equiv}{sep}{word}"

        normalized = DESCRIPTOR_PATTERN.sub(_replace_descriptor, text)

        # 2. Normalize currency symbols in Telugu / Indic contexts or when ledger notations (/-) are present
        has_te = any(0x0C00 <= ord(c) <= 0x0C7F for c in text)
        is_telugu = bool(has_te or (language_code and (str(language_code).startswith("te") or str(language_code) in ("te-IN", "telugu"))))

        if has_te:
            def _normalize_telugu_currency(match: re.Match) -> str:
                amount = match.group(1)
                existing_unit = match.group(2)
                if existing_unit and existing_unit.lower() in ("rupees", "రూపాయలు"):
                    return f"{amount} {existing_unit.lower()}"
                return f"{amount} రూపాయలు"

            normalized = re.sub(
                r'(?:₹|Rs\.?|INR)\s*([\d,]+(?:\.\d+)?)(?:\s*/-)?(?:\s*(rupees|రూపాయలు))?',
                _normalize_telugu_currency,
                normalized,
                flags=re.IGNORECASE
            )
        else:
            # For non-Telugu (e.g. English), strip ledger slash-dash and clean duplicate currency units while preserving ₹ symbol
            normalized = re.sub(r'([₹$€£])\s*([\d,]+(?:\.\d+)?)\s*/-', r'\1\2', normalized)
            normalized = re.sub(r'(?:₹|Rs\.?|INR)\s*([\d,]+(?:\.\d+)?)\s+rupees\b', r'\1 rupees', normalized, flags=re.IGNORECASE)

        # 3. Telugu brand pronunciation normalization (e.g. WhatsApp -> వాట్సాప్)
        # Strictly scoped to Telugu speech so English speech remains pristine and transcripts stay intact.
        if is_telugu:
            # 3a. WhatsApp + attached or spaced Telugu postpositions
            normalized = re.sub(r'(?i)\bwhatsapp\s*(లో|ద్వారా|కి|కు|ను|తో)\b', r'వాట్సాప్ \1', normalized)
            normalized = re.sub(r'(?i)\bwhatsapp(లో|ద్వారా|కి|కు|ను|తో)', r'వాట్సాప్ \1', normalized)

            # 3b. Suffixes attached directly to Telugu phonetic (e.g. వాట్సాప్లో -> వాట్సాప్ లో)
            normalized = re.sub(r'వాట్సాప్\s*(లో|ద్వారా|కి|కు|ను|తో)\b', r'వాట్సాప్ \1', normalized)
            normalized = re.sub(r'వాట్సాప్(లో|ద్వారా|కి|కు|ను|తో)', r'వాట్సాప్ \1', normalized)

            # 3c. Standalone English brand spelling in Telugu context
            normalized = re.sub(r'(?i)\bwhatsapp\b', 'వాట్సాప్', normalized)

        # 4. Normalize acronym punctuation for fluid TTS without awkward letter-pauses
        normalized = re.sub(r'\bB\.Tech\b', 'BTech', normalized, flags=re.IGNORECASE)
        normalized = re.sub(r'\bM\.Tech\b', 'MTech', normalized, flags=re.IGNORECASE)
        normalized = re.sub(r'\bPh\.D\b', 'PhD', normalized, flags=re.IGNORECASE)
        normalized = re.sub(r'\bE\.A\.M\.C\.E\.T\.(?!\w)', 'EAMCET', normalized, flags=re.IGNORECASE)
        normalized = re.sub(r'\bE\.A\.M\.C\.E\.T\b', 'EAMCET', normalized, flags=re.IGNORECASE)
        normalized = re.sub(r'\bA\.?I\.?\s*(?:&|and)\s*M\.?L\.?\b', 'AI and ML', normalized, flags=re.IGNORECASE)
        normalized = re.sub(r'\b([A-Za-z])\.([A-Za-z])\.([A-Za-z])\.', r'\1\2\3.', normalized)
        normalized = re.sub(r'\b([A-Za-z])\.([A-Za-z])\.', r'\1\2', normalized)
        normalized = re.sub(r'\b([A-Za-z])\.([A-Za-z])\b', r'\1\2', normalized)

        # 4b. Pronunciation list: short forms are spelled letter by letter, course names said clearly.
        #     Only the spoken text changes; transcripts keep the normal spelling.
        for pattern, te_say, en_say in PRONUNCIATIONS:
            normalized = re.sub(pattern, te_say if is_telugu else en_say, normalized)
        # 4c. General rules for every customer: split joined words, say "+" between words, spell short forms.
        #     These never add commas, so a name is always said in one smooth piece.
        fam = _lang_family(language_code, is_telugu)
        if fam in ("te", "hi"):
            normalized = split_joined_words(normalized)
        normalized = re.sub(r"(?<=[A-Za-z])\s*\+\s*(?=[A-Za-z])", _PLUS[fam], normalized)
        normalized = spell_short_forms(normalized, fam)
        normalized = group_phone_numbers(normalized)

        # 5. Clean up any weird double spaces or orphan punctuation around honorifics
        normalized = re.sub(r'\s+([,!?।])', r'\1', normalized)
        normalized = re.sub(r'\s+', ' ', normalized).strip()

        return normalized

    @classmethod
    def is_safe_chunk_boundary(cls, text: str) -> bool:
        """
        Checks if the end of text is a safe chunk boundary that won't split:
        - Multi-word capitalized names (e.g. 'Sandeep Kumar', 'Ravi Reddy')
        - Name + honorific combinations (e.g. 'Sandeep garu', 'సందీప్ గారు')
        - Multi-word course names (e.g. 'Computer Science', 'BTech CSE')
        - Business / institution names (e.g. 'Apex University')
        - Brand names before postpositions (e.g. 'WhatsApp', 'వాట్సాప్')
        - Prepositions and conjunctions (e.g. 'in', 'and', 'from', 'at', 'of')
        """
        stripped = text.strip()
        if not stripped:
            return True

        tokens = stripped.split()
        if not tokens:
            return True

        last_word = tokens[-1].strip(".,!?:;\"'()[]")
        last_word_lower = last_word.lower()

        # 1. Trailing prepositions and conjunctions must NEVER end a spoken chunk
        dangling_connectors = {
            "in", "and", "or", "of", "for", "at", "to", "from", "with", "by", "on", "into", "onto",
            "as", "the", "a", "an", "is", "are", "was", "were", "and/or",
            "మరియు", "లేదా", "యొక్క", "లో", "నుండి", "తో", "గా", "కోసం", "గురించి", "కంటే", "వరకు", "లాంటి", "ద్వారా"
        }
        if last_word_lower in dangling_connectors:
            return False

        # 2. Honorifics and titles
        honorifics = {"mr", "ms", "mrs", "dr", "sri", "prof", "shri", "smt", "గౌరవనీయ", "డాక్టర్", "శ్రీ", "శ్రీమతి"}
        if last_word_lower in honorifics:
            return False

        # 3. Institution / organization prefix words (e.g. 'Apex' before 'University')
        org_prefixes = {"apex", "saint", "st", "mount"}
        if last_word_lower in org_prefixes:
            return False

        # 4. Degree / branch / entrance exam abbreviations
        degree_words = {"btech", "mtech", "bba", "mba", "bsc", "msc", "phd", "b.tech", "m.tech", "eamcet"}
        if last_word_lower in degree_words and stripped[-1] not in [".", "!", "?", "।"]:
            return False

        # 5. Course / department prefix words
        course_prefixes = {"computer", "electronics", "data", "mechanical", "electrical", "civil"}
        if last_word_lower in course_prefixes:
            return False

        # 6. Brand names before postpositions or verbs
        brand_words = {"whatsapp", "వాట్సాప్"}
        if last_word_lower in brand_words and stripped[-1] not in [".", "!", "?", "।"]:
            return False

        if len(tokens) == 1:
            # If single word has clause/sentence punctuation (e.g. 'Sure,', 'Hello!', 'Yes.'), it's safe
            if stripped[-1] in [",", ".", "!", "?", "।", ":", ";"]:
                return True
            # Unpunctuated single title word (e.g. 'Sandeep') should wait for last name
            if last_word.istitle() and len(last_word) > 1:
                return False

        return True

    @classmethod
    def extract_safe_chunk(
        cls,
        buffer: str,
        min_chars: int = 35,
        max_chars: int = 250,
        is_eof: bool = False,
        is_first_chunk: bool = False,
        language_code: Optional[str] = None,
        overrides: Optional[list] = None
    ) -> tuple[str | None, str]:
        """
        Extracts a safe linguistic chunk from the text buffer.
        NEVER splits inside a word, acronym, name, course title, or between prepositions and nouns.

        Rules:
          - Does NOT dispatch standalone tiny fragments ("Hello!", "Sure!") when more text is available.
          - Prefers complete sentences.
          - When is_eof is True (entire response or stream ended), flushes the full remaining text as a clean unit.
          - Never splits unpunctuated text at arbitrary character boundaries.
        
        Returns:
            (extracted_chunk, remaining_buffer)
            extracted_chunk is None if buffer should continue accumulating.
        """
        if not buffer:
            return None, ""

        if is_eof:
            clean = cls.normalize_for_speech(buffer.strip(), language_code=language_code, overrides=overrides)
            return (clean if clean else None), ""

        # Normalize abbreviations like B.Tech -> BTech before splitting on periods
        working_buffer = re.sub(r'\bB\.Tech\b', 'BTech', buffer, flags=re.IGNORECASE)
        working_buffer = re.sub(r'\bM\.Tech\b', 'MTech', working_buffer, flags=re.IGNORECASE)
        working_buffer = re.sub(r'\bPh\.D\b', 'PhD', working_buffer, flags=re.IGNORECASE)
        working_buffer = re.sub(r'\b([A-Za-z])\.([A-Za-z])\b', r'\1\2', working_buffer)

        # 1. Prefer complete sentence-terminal punctuation: (. ! ? । \n)
        # We do NOT treat comma, semicolon, or Indic conjunctions as normal chunk boundaries.
        # This keeps natural sentences intact (up to ~180 chars) and prevents acoustic/prosody discontinuities.
        for m in re.finditer(r'([.!?।\n])(?:\s+|$)', working_buffer):
            end_pos = m.end()
            candidate = cls.normalize_for_speech(working_buffer[:end_pos].strip(), language_code=language_code, overrides=overrides)
            if not candidate:
                continue

            # Verify that the punctuation mark is not part of a protected abbreviation or title
            if not cls.is_safe_chunk_boundary(candidate):
                continue

            # When streaming, avoid dispatching tiny fragments (< 20 chars, e.g. "Sure!", "Yes.")
            # early if more text is being generated.
            if is_first_chunk and len(candidate) < 20:
                continue

            remaining = working_buffer[end_pos:].lstrip()
            return candidate, remaining

        # 2. Oversized Fallback: If buffer exceeds max_chars without sentence-terminal punctuation,
        # find safe clause boundary (, ; : -) or whitespace BEFORE max_chars to avoid buffer overflow.
        if len(working_buffer) >= max_chars:
            # 2a. Clause delimiters (, ; : -) followed by whitespace, not preceded by digits
            clause_matches = list(re.finditer(r'(?<!\d)([,;:\-])\s+', working_buffer[:max_chars]))
            if clause_matches:
                for cm in reversed(clause_matches):
                    end_pos = cm.end()
                    candidate = cls.normalize_for_speech(working_buffer[:end_pos].strip(), language_code=language_code, overrides=overrides)
                    if len(candidate) >= min_chars and cls.is_safe_chunk_boundary(candidate):
                        remaining = working_buffer[end_pos:].lstrip()
                        return candidate, remaining

            # 2b. Word boundary (whitespace)
            space_matches = list(re.finditer(r'\s+', working_buffer[:max_chars]))
            if space_matches:
                for sm in reversed(space_matches):
                    end_pos = sm.end()
                    candidate = cls.normalize_for_speech(working_buffer[:end_pos].strip(), language_code=language_code, overrides=overrides)
                    if len(candidate) >= min_chars and cls.is_safe_chunk_boundary(candidate):
                        remaining = working_buffer[end_pos:].lstrip()
                        return candidate, remaining

        return None, buffer
