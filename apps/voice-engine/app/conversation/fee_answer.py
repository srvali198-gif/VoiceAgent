"""Deterministic fee answers for agents with their own prompt (Ria / Sana, TechPark).

On 11 Dec the LLM answered "Python course fee?" with the whole fee range in 4-6 of 12
replies and, earlier, added "including taxes". A fee is a fact, so it no longer goes
through the LLM when the caller names a course:

1. parse_fee_table() reads the fee list from the agent's own prompt, e.g.
   "Fees (one-time, including taxes): Python Programming 15,000 rupees. SOC Analyst
   and SIEM Fundamentals 35,000 rupees."
2. match_course() finds the course the caller named (English, Telugu, Hindi and
   common STT spellings), or the course named in the caller's previous turn.
3. fee_answer() returns one fixed sentence in the call language with exactly that
   amount, and nothing else: no taxes, "approximately", "starting from", discounts.

Anything else (no course named, two courses, instalments, registration, refunds,
discounts) is left to the LLM with the grounding rules.
"""
from __future__ import annotations

import re
from dataclasses import dataclass
from typing import Dict, List, Optional, Sequence, Set

# ── fee table ────────────────────────────────────────────────────────────────

_FEE_LINE = re.compile(r"^\s*(?:[-*•]\s*)?fees?\b[^:\n]*:\s*(?P<body>.+)$", re.IGNORECASE | re.MULTILINE)
_FEE_ITEM = re.compile(
    r"(?P<name>[A-Za-z][A-Za-z0-9&+/' -]*?)\s*(?:[:\-–=]\s*)?"
    r"(?:₹|rs\.?|inr)?\s*(?P<amount>\d{1,3}(?:,\d{2,3})+|\d{3,})\s*(?:/-|rupees|rs\.?|inr)?",
    re.IGNORECASE,
)


@dataclass(frozen=True)
class CourseFee:
    name: str
    amount: int
    # True when the prompt's fee line says the amounts include GST ("Fees (including 18% GST): ...").
    includes_gst: bool = False


def parse_fee_table(prompt: str) -> List[CourseFee]:
    """Course fees listed in an agent prompt, in the order written."""
    fees: List[CourseFee] = []
    seen: Set[str] = set()
    for line in _FEE_LINE.finditer(prompt or ""):
        header = line.group(0)[: line.start("body") - line.start(0)]
        gst = bool(re.search(r"\bgst\b", header, re.IGNORECASE))
        for part in re.split(r"[.;\n]\s+|[.;]$", line.group("body")):
            m = _FEE_ITEM.search(part.strip())
            if not m:
                continue
            name = re.sub(r"\s+", " ", m.group("name")).strip(" -:")
            if not name or name.lower() in seen:
                continue
            seen.add(name.lower())
            fees.append(CourseFee(name=name, amount=int(m.group("amount").replace(",", "")), includes_gst=gst))
    return fees


# ── course matching ──────────────────────────────────────────────────────────

# Words that say nothing about which course it is.
_GENERIC = {"and", "for", "of", "the", "course", "courses", "fundamentals", "basics", "training", "program", "programme", "with", "in", "to", "&"}

# Spoken / transliterated forms -> the English word used in course names.
_ALIASES: Dict[str, Sequence[str]] = {
    "python": ["python", "paiton", "pyton", "phython", "pythan", "పైథాన్", "పైతాన్", "పైథన్", "पाइथन", "पायथन", "पाईथन"],
    "programming": ["programming", "ప్రోగ్రామింగ్", "प्रोग्रामिंग"],
    "cybersecurity": ["cybersecurity", "cyber", "సైబర్", "साइबर"],
    "security": ["security", "సెక్యూరిటీ", "सिक्योरिटी", "सिक्यूरिटी"],
    "ethical": ["ethical", "ఎథికల్", "एथिकल"],
    "hacking": ["hacking", "hacker", "హ్యాకింగ్", "హాకింగ్", "हैकिंग"],
    "penetration": ["penetration", "pentest", "pentesting"],
    "soc": ["soc", "ఎస్ఓసీ", "ఎస్ ఓ సి", "एसओसी", "एस ओ सी", "s o c"],
    "siem": ["siem", "సీమ్", "सीम"],
    "analyst": ["analyst", "అనలిస్ట్", "एनालिस्ट"],
    "network": ["network", "networking", "నెట్వర్క్", "నెట్‌వర్క్", "नेटवर्क"],
    "linux": ["linux", "లినక్స్", "లైనక్స్", "लिनक्स"],
    "full": ["full", "fullstack", "ఫుల్", "फुल"],
    "stack": ["stack", "fullstack", "స్టాక్", "स्टैक", "स्टेक"],
    "data": ["data", "డేటా", "డాటా", "डेटा", "डाटा"],
    "science": ["science", "సైన్స్", "साइंस"],
    "cloud": ["cloud", "క్లౌడ్", "क्लाउड"],
}


def _tokens(text: str) -> Set[str]:
    return set(re.findall(r"[\wऀ-ॿఀ-౿]+", (text or "").lower()))


def _course_words(name: str) -> Set[str]:
    return {w for w in _tokens(name) if w not in _GENERIC}


def _query_words(text: str) -> Set[str]:
    """English course words present in the caller's text (aliases resolved)."""
    low = (text or "").lower()
    toks = _tokens(low)
    found: Set[str] = set(toks)
    for word, forms in _ALIASES.items():
        for f in forms:
            # Indic forms may carry a suffix ("పైథాన్‌కి"), so match them inside words.
            if (" " in f or not f.isascii()) and f in low or f in toks:
                found.add(word)
                break
    # "cyber security" spoken as two words is the one word in course names.
    if "cyber" in toks or "cybersecurity" in found:
        found.add("cybersecurity")
    return found


def names_any_course(text: str, fees: Sequence[CourseFee]) -> bool:
    """True when the text says at least one word of some course name."""
    words = _query_words(text)
    return any(_course_words(f.name) & words for f in fees)


def match_course(text: str, fees: Sequence[CourseFee]) -> Optional[CourseFee]:
    """The course the text names, or None when it names none or it is ambiguous.

    The course with the most matching name words wins. On a tie:
    - a course whose every name word was said wins ("cyber security" -> Cybersecurity
      Fundamentals over Python for Cybersecurity);
    - if all tied courses start with the same word, the first-listed (basic) one wins
      ("Python" -> Python Programming over Python for Cybersecurity);
    - otherwise it is ambiguous ("Python" with Python Full-Stack Development and Data
      Science with Python) and the LLM asks which course the caller means.
    """
    words = _query_words(text)
    scored = []
    for fee in fees:
        cw = _course_words(fee.name)
        if not cw:
            continue
        hit = len(cw & words)
        if hit:
            scored.append((fee, hit, hit / len(cw)))
    if not scored:
        return None
    top_hit = max(h for _, h, _ in scored)
    top = [(f, r) for f, h, r in scored if h == top_hit]
    if len(top) == 1:
        return top[0][0]
    full = [f for f, r in top if r == 1.0]
    if len(full) == 1:
        return full[0]
    first_words = {(_tokens(f.name.split()[0]) or {""}).pop() for f, _ in top}
    if len(first_words) == 1:
        return top[0][0]
    return None


# ── when to answer deterministically ─────────────────────────────────────────

_FEE_WORDS = {
    "fee", "fees", "cost", "costs", "price", "charge", "charges", "tuition", "amount",
    "ఫీజు", "ఫీజులు", "ఫీజ్", "ఫీ", "ఖర్చు", "ఖర్చెంత", "ఫీజెంత",
    "फीस", "फी", "शुल्क", "खर्च", "खर्चा", "कीमत",
    "fizu", "feezu", "karchu", "kharchu", "feesentha", "feeentha",
}
_FEE_PHRASES = ["how much", "kitna lagega", "kitni fees", "entha avutundi", "ఎంత అవుతుంది", "कितना लगेगा", "कितनी है"]
# Questions about these are not "what is the fee" and stay with the LLM + prompt.
_OTHER_TOPICS = re.compile(
    r"instal|\bemi\b|registration|refund|discount|scholarship|tax|gst|exam|voucher|"
    r"duration|how long|month|time|timing|batch|"
    r"ఇన్స్టాల్|వాయిదా|రిజిస్ట్రేషన్|రీఫండ్|డిస్కౌంట్|ఎన్ని నెలలు|టైమింగ్|బ్యాచ్|"
    r"किस्त|रजिस्ट्रेशन|रिफंड|डिस्काउंट|छूट|कितने महीने|टाइमिंग|बैच",
    re.IGNORECASE,
)
# Comparing or listing several courses is not a single fee answer.
_MULTI = re.compile(r"\ball\b|\bevery\b|\beach\b|\bcompare\b|\bboth\b|అన్ని|రెండు|सभी|दोनों", re.IGNORECASE)


def is_plain_fee_question(text: str) -> bool:
    low = (text or "").lower()
    toks = _tokens(low)
    asks_fee = (
        bool(toks & _FEE_WORDS)
        or any(w in low for w in _FEE_WORDS if not w.isascii())
        or any(p in low for p in _FEE_PHRASES)
    )
    return asks_fee and not _OTHER_TOPICS.search(low) and not _MULTI.search(low)


# ── spoken amounts ───────────────────────────────────────────────────────────

_EN_ONES = ["", "one", "two", "three", "four", "five", "six", "seven", "eight", "nine", "ten",
            "eleven", "twelve", "thirteen", "fourteen", "fifteen", "sixteen", "seventeen", "eighteen", "nineteen"]
_EN_TENS = ["", "", "twenty", "thirty", "forty", "fifty", "sixty", "seventy", "eighty", "ninety"]

_TE_ONES = ["", "ఒక", "రెండు", "మూడు", "నాలుగు", "ఐదు", "ఆరు", "ఏడు", "ఎనిమిది", "తొమ్మిది", "పది",
            "పదకొండు", "పన్నెండు", "పదమూడు", "పద్నాలుగు", "పదిహేను", "పదహారు", "పదిహేడు", "పద్దెనిమిది", "పందొమ్మిది"]
_TE_TENS = ["", "", "ఇరవై", "ముప్పై", "నలభై", "యాభై", "అరవై", "డెబ్బై", "ఎనభై", "తొంభై"]

_HI_1_99 = (
    "एक दो तीन चार पाँच छह सात आठ नौ दस ग्यारह बारह तेरह चौदह पंद्रह सोलह सत्रह अठारह उन्नीस बीस "
    "इक्कीस बाईस तेईस चौबीस पच्चीस छब्बीस सत्ताईस अट्ठाईस उनतीस तीस इकतीस बत्तीस तैंतीस चौंतीस पैंतीस "
    "छत्तीस सैंतीस अड़तीस उनतालीस चालीस इकतालीस बयालीस तैंतालीस चवालीस पैंतालीस छियालीस सैंतालीस अड़तालीस "
    "उनचास पचास इक्यावन बावन तिरेपन चौवन पचपन छप्पन सत्तावन अट्ठावन उनसठ साठ इकसठ बासठ तिरेसठ चौंसठ "
    "पैंसठ छियासठ सड़सठ अड़सठ उनहत्तर सत्तर इकहत्तर बहत्तर तिहत्तर चौहत्तर पचहत्तर छिहत्तर सतहत्तर "
    "अठहत्तर उन्यासी अस्सी इक्यासी बयासी तिरासी चौरासी पचासी छियासी सत्तासी अट्ठासी नवासी नब्बे इक्यानवे "
    "बानवे तिरानवे चौरानवे पचानवे छियानवे सत्तानवे अट्ठानवे निन्यानवे"
).split()


def _en_99(n: int) -> str:
    if n < 20:
        return _EN_ONES[n]
    return _EN_TENS[n // 10] + ("-" + _EN_ONES[n % 10] if n % 10 else "")


def _te_99(n: int) -> str:
    if n < 20:
        return _TE_ONES[n]
    return _TE_TENS[n // 10] + (" " + _TE_ONES[n % 10] if n % 10 else "")


def _hi_99(n: int) -> str:
    return _HI_1_99[n - 1] if n else ""


def spoken_amount(amount: int, lang: str) -> Optional[str]:
    """Indian-system words for an amount in rupees (up to 99,99,999), or None.

    en: 15000 -> "fifteen thousand", 125000 -> "one lakh twenty-five thousand"
    te: 15000 -> "పదిహేను వేల", hi: 15000 -> "पंद्रह हज़ार"
    """
    if amount <= 0 or amount > 9_999_999:
        return None
    lakh, rest = divmod(amount, 100_000)
    thousand, rest = divmod(rest, 1000)
    hundred, ones = divmod(rest, 100)
    lang = (lang or "en").split("-")[0]
    parts: List[str] = []
    if lang == "te":
        f = _te_99
        if lakh:
            parts.append(f"{f(lakh)} లక్షల" if (thousand or hundred or ones) else f"{f(lakh)} లక్షలు")
        if thousand:
            parts.append("వెయ్యి" if thousand == 1 and not parts else f"{f(thousand)} వేల")
        if hundred:
            parts.append("వంద" if hundred == 1 else f"{f(hundred)} వందల")
        if ones:
            parts.append(f(ones))
        if lakh and not (thousand or hundred or ones):
            return parts[0]
        return " ".join(parts)
    if lang == "hi":
        f = _hi_99
        if lakh:
            parts.append(f"{f(lakh)} लाख")
        if thousand:
            parts.append(f"{f(thousand)} हज़ार")
        if hundred:
            parts.append(f"{f(hundred)} सौ")
        if ones:
            parts.append(f(ones))
        return " ".join(parts)
    f = _en_99
    if lakh:
        parts.append(f"{f(lakh)} lakh")
    if thousand:
        parts.append(f"{f(thousand)} thousand")
    if hundred:
        parts.append(f"{f(hundred)} hundred")
    if ones:
        parts.append(("and " if parts else "") + f(ones))
    return " ".join(parts)


def fee_answer(fee: CourseFee, lang: str) -> str:
    """One fixed sentence with exactly the listed amount, in the call language."""
    code = (lang or "en-IN").split("-")[0]
    words = spoken_amount(fee.amount, code)
    if code == "te":
        amount = f"{words} రూపాయలు" if words else f"{fee.amount:,} రూపాయలు"
        gst = "GST తో కలిపి " if fee.includes_gst else ""
        return f"{fee.name} కోర్సు ఫీజు {gst}{amount} అండి."
    if code == "hi":
        amount = f"{words} रुपये" if words else f"{fee.amount:,} रुपये"
        gst = "GST मिलाकर " if fee.includes_gst else ""
        return f"{fee.name} कोर्स की फीस {gst}{amount} है।"
    amount = f"{words} rupees" if words else f"{fee.amount:,} rupees"
    gst = ", including GST" if fee.includes_gst else ""
    return f"The {fee.name} course fee is {amount}{gst}."


def resolve_fee_answer(
    user_text: str,
    prompt: str,
    lang: str,
    recent_user_texts: Sequence[str] = (),
) -> Optional[str]:
    """The deterministic answer for a plain fee question, or None to use the LLM."""
    if not is_plain_fee_question(user_text):
        return None
    fees = parse_fee_table(prompt)
    if not fees:
        return None
    course = match_course(user_text, fees)
    if course is None and not names_any_course(user_text, fees):
        # "How much is the fee?" right after "Tell me about Python" means Python.
        # Only when this question names no course at all: "Python course fee" is
        # ambiguous (Full-Stack or Data Science), and an earlier question about some
        # other course must not answer it.
        for prev in reversed(list(recent_user_texts)[-2:]):
            course = match_course(prev, fees)
            if course:
                break
    if course is None:
        return None
    return fee_answer(course, lang)
