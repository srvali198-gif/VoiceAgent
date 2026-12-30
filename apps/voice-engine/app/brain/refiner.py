"""Pre-speech checker: every piece of a reply is checked against the guardrails just before it is voiced.

No second AI call. Text is released at the same points the voice would start speaking anyway (end of a sentence,
or the first ~60 characters at a pause, like the voice's own first chunk), so callers hear no extra wait.

A risky piece -- a promise, an offer or a price not found in the agent's instructions / Knowledge Base, or advice --
is replaced by the "our team will confirm" line in the caller's language, once per reply; later risky pieces in the
same reply are dropped.
"""
from __future__ import annotations

import logging
import re
from dataclasses import dataclass, field
from typing import Iterable, List, Optional, Tuple

from app.brain.customers import CustomerRules
from app.brain.guardrails import Guardrails, load_guardrails

logger = logging.getLogger(__name__)

_SENT_END = re.compile(r"[.?!।](?=\s)|\n")
_ABBREV = ("rs.", "dr.", "mr.", "mrs.", "ms.", "no.", "st.", "prof.", "approx.", "vs.", "etc.", "b.", "m.", "p.")
_TE = re.compile(r"[ఀ-౿]")
_HI = re.compile(r"[ऀ-ॿ]")
_AMOUNT = re.compile(r"(?<![\w.])(\d[\d,]*(?:\.\d+)?)(?![\w])")
_ASCII_WORD = re.compile(r"^[a-z0-9 %.\-]+$")
_EXCLAIM = re.compile(r"[!\uFF01]+")   # an exclamation makes the voice jump; say it as a calm full stop


# A question that moves the caller to a next step (a call back, a visit, a demo, details on WhatsApp).
_ON_THIS_CALL = re.compile(r"\b(?:on|in|over|during) (?:this|the) (?:phone )?call\b|(?:\bcall|కాల్|ఫోన్)\s*లో(?:నే)?|(?:\bcall|कॉल|फ़ोन|फोन) (?:पर|में)", re.I)
_STEP = re.compile(r"\bcall(?:s|ing|back)?\b|\bcounsell?or|\bvisit|\bdemo\b|\bappointment|\bmeeting\b|\bwhats\s?app\b"
                   r"|కాల్|కౌన్సి|కౌన్సె|విజిట్|డెమో|అపాయింట్|మీటింగ్|వాట్సాప్"
                   r"|कॉल|काउंस|विज़िट|विजिट|डेमो|अपॉइंट|मीटिंग|व्हाट्स", re.I)
_OFFER = re.compile(r"\b(?:shall|should|can|may) (?:i|we|our)\b|\bwould you (?:like|prefer)\b|\bdo you want\b|\bwant (?:me|us)\b"
                    r"|మంటార|చేస్తే బాగు|చేస్తే ఓకే|మాట్లాడతార|వస్తారా|రాగలర|చేయనా|పెట్టనా|చేయించనా|చేయాలా"
                    r"|करूँ|करूं|करवा|कराऊ|करा दूँ|करा दूं|कर दूँ|कर दूं|चाहेंगे|चाहेंगी|भेज दूँ|भेज दूं|आएंगे|आएँगे|कर लें|कर ले|कर दें|कर दे", re.I)
_TIME = re.compile(r"\bwhat time\b|\bwhich time\b|\bwhen\b|ఏ సమయ|ఏ టైమ్|ఏ time|ఎప్పుడు|ఎన్ని గంటల|किस समय|किस time|कब|कितने बजे", re.I)


def _is_next_step(text: str) -> bool:
    """'Shall our counsellor call you back?' yes; 'Which course?' or 'Shall I explain it on this call?' no."""
    t = _ON_THIS_CALL.sub(" ", text)
    return bool(_STEP.search(t) and (_OFFER.search(t) or _TIME.search(t)))


def _reads_number_back(text: str) -> bool:
    return len(re.sub(r"\D", "", text or "")) >= 8


_CONFIRM = re.compile(r"\b(?:correct|right)\b|కరెక్ట్|సరైన|ఇదేనా|ఇదే కదా|సరేనా|सही|ठीक", re.I)


# Only on calls with a connected calendar (see conversation/calendar_booking.py).
APPOINTMENTS_MARK = "appointments (today is"
_BOOKING_Q = re.compile(r"\b\d{1,2}(?::\d\d)?\s?(?:am|pm)\b|o'clock|\bnoon\b|\bslots?\b|\bwhich (?:day|time|date|doctor)\b|\byour name\b|\b(?:correct|right)\b"
                        r"|గంటల|ఏ రోజు|ఏ సమయ|ఏ టైమ్|పేరు|స్లాట్|కరెక్ట|సరేనా|बजे|किस दिन|कौन सा दिन|किस समय|नाम|स्लॉट|सही", re.I)
_FREE_TIME = re.compile(r"\bfree (?=slots?\b|times?\b|from\b|between\b|on\b|at\b|today\b|tomorrow\b|then\b)|(?<=\bis )free\b(?=[,.?])|(?<=\bare )free\b(?=[,.?])", re.I)


def _asks_number(text: str) -> bool:
    from app.pipeline.structured_input import StructuredInputDetector as D
    return bool(D._NUMBER.search(text or "") and D._ASK.search(text or "") and not _reads_number_back(text))


def _last_question(text: str) -> str:
    parts = re.split(r"(?<=[.?!।？])\s+", (text or "").strip())
    return parts[-1] if parts and parts[-1].rstrip().endswith(("?", "？")) else ""


def _digits(s: str) -> str:
    return re.sub(r"[^\d.]", "", s).rstrip(".")


def _contains(text: str, term: str) -> bool:
    """Whole-word match for English terms; plain substring for Telugu / Hindi (words join with suffixes there)."""
    if not term:
        return False
    if _ASCII_WORD.match(term):
        return re.search(rf"(?<![a-z0-9]){re.escape(term)}(?![a-z0-9])", text) is not None
    return term in text


_SKIP_HEADING = re.compile(r"never|not known|unknown|must not|do not|don't|rules|avoid|prohibit", re.I)
_NEG_LINE = re.compile(r"(?<![a-z])(never|not|no|don't|do not|cannot|can't|without|avoid|unknown|unconfirmed)(?![a-z])"
                       r"|లేదు|లేవు|కాదు|వద్దు|नहीं|मत", re.I)


def claims_text(grounding: str) -> str:
    """Only the positive facts: drop 'never ...' rules, 'not known' lists and any line that says no/not.
    Instructions often name a promise in order to forbid it ('Never promise a guaranteed job'); that is not
    permission to make it."""
    keep, skip = [], False
    for line in (grounding or "").splitlines():
        s = line.strip()
        if s.startswith("#"):
            title = re.sub(r"\(.*?\)", "", s)          # "FACTS (use only these; never invent)" is still facts
            skip = bool(_SKIP_HEADING.search(title))
            continue
        if skip or _NEG_LINE.search(s):
            continue
        keep.append(line)
    return "\n".join(keep)


@dataclass
class Finding:
    kind: str
    term: str
    text: str


@dataclass
class ReplyRefiner:
    grounding: str                       # agent instructions + Knowledge Base text this turn (lower-case)
    language: str = "en-IN"
    rules: CustomerRules = field(default_factory=CustomerRules)
    guard: Guardrails = field(default_factory=load_guardrails)
    first_chunk_min: int = 60
    buf: str = ""
    released_any: bool = False
    replaced: bool = False
    findings: List[Finding] = field(default_factory=list)
    claims: Optional[str] = None         # positive facts only (promises / offers are checked against this)
    no_question: bool = False            # previous reply ended with a question: do not end this one with another
    number_read: bool = False            # this reply has read a phone number back
    mid_sentence: bool = False           # the voice has already started this sentence
    appointments: bool = False           # this call can book appointments
    previous_reply: str = ""             # ... unless this one offers a next step the previous one did not

    def __post_init__(self):
        if self.claims is None:
            self.claims = claims_text(self.grounding)

    @classmethod
    def from_messages(cls, messages: Iterable[dict], language: str, rules: CustomerRules) -> "ReplyRefiner":
        ground = "\n".join(str(m.get("content", "")) for m in messages if m.get("role") == "system")
        return cls(grounding=ground.lower(), language=language or "en-IN", rules=rules, appointments=APPOINTMENTS_MARK in ground.lower())

    # ---------------------------------------------------------------- streaming
    def feed(self, delta: str) -> str:
        self.buf += delta or ""
        out = []
        while True:
            cut = self._next_cut()
            if cut is None:
                break
            piece, self.buf = self.buf[:cut], self.buf[cut:]
            out.append(self._check(piece))
            self.released_any = True
        return "".join(out)

    def flush(self) -> str:
        piece, self.buf = self.buf, ""
        return self._check(piece) if piece.strip() else piece

    def _next_cut(self) -> Optional[int]:
        for m in _SENT_END.finditer(self.buf):
            end = m.end()
            word = self.buf[:m.end()].rstrip().rsplit(" ", 1)[-1].lower()
            if m.group() == "." and word in _ABBREV:
                continue
            # include the following space so the next piece starts clean
            while end < len(self.buf) and self.buf[end] in " \t":
                end += 1
            return end
        # first piece of the reply: same rule as the voice's first chunk (start speaking at a pause after ~60 chars)
        if not self.released_any and len(self.buf) >= self.first_chunk_min:
            for sep in (", ", "، ", "; ", " "):
                i = self.buf.rfind(sep)
                if i > 0:
                    return i + len(sep)
        return None

    # ---------------------------------------------------------------- checking
    def _check(self, piece: str) -> str:
        piece = _EXCLAIM.sub(".", piece)
        mid, self.mid_sentence = self.mid_sentence, not re.search(r"[.?!।？]\s*$|\n\s*$", piece)
        if self.no_question and self.released_any and not mid and piece.rstrip().endswith(("?", "？")):
            if not self._new_next_step(piece):
                logger.info(f"[BRAIN_QUESTION_DROPPED] '{piece.strip()[:80]}' (previous reply already asked)")
                return ""
            logger.info(f"[BRAIN_QUESTION_KEPT] '{re.sub(r'[0-9]', '#', piece.strip()[:80])}' (next step)")
        self.number_read = self.number_read or _reads_number_back(piece)
        finding = self.find_risk(piece)
        if not finding:
            return piece
        self.findings.append(finding)
        logger.info(f"[BRAIN_REPLACED] kind={finding.kind} term='{finding.term}' text='{piece.strip()[:120]}'")
        if self.replaced:
            return ""
        self.replaced = True
        trail = piece[len(piece.rstrip()):] or " "
        lead = " " if piece[:1].isspace() else ""
        return lead + self._confirm_line(piece) + trail

    def _new_next_step(self, piece: str) -> bool:
        asked = _last_question(self.previous_reply)
        if _reads_number_back(piece) or (self.number_read and _CONFIRM.search(piece)):
            return True                                     # "I noted 98..., is that correct?"
        if self.appointments and _BOOKING_Q.search(piece) and piece.strip() != asked.strip():
            return True                                     # day, name, "5 PM tomorrow, is that right?"
        if _asks_number(piece):
            return not _asks_number(asked)                  # "what is your father's number?"
        if _TIME.search(piece) and (_is_next_step(asked) or _asks_number(asked) or _reads_number_back(asked)):
            return not _TIME.search(asked)                  # call agreed: "what time is good?"
        if not _is_next_step(piece):
            return False
        if not _is_next_step(asked):
            return True
        # already offered: only the follow-up "what time?" is new
        return bool(_TIME.search(piece)) and not _TIME.search(asked)

    def _confirm_line(self, piece: str) -> str:
        lang = "te-IN" if _TE.search(piece) else "hi-IN" if _HI.search(piece) else self.language
        return self.rules.confirm.get(lang) or self.guard.confirm_line(lang)

    def _grounded(self, spellings: Tuple[str, ...]) -> bool:
        """Any spelling of this idea in the agent's instructions / Knowledge Base, or allowed for this customer."""
        if any(_contains(self.claims, s) for s in spellings):
            return True
        return any(s in a or a in s for s in spellings for a in self.rules.allowed_phrases)

    def _hit(self, t: str, groups) -> Optional[Tuple[str, Tuple[str, ...]]]:
        for spellings in groups:
            for s in spellings:
                if _contains(t, s):
                    return s, spellings
        return None

    def _is_refusal(self, t: str, term: str) -> bool:
        """'No / cannot / not available' in the same clause as the term ('I can't guarantee a job, but...')."""
        i = t.find(term)
        if i < 0:
            return False
        start = max(t.rfind(d, 0, i) for d in (",", ";", ":", "—", " but ", " కానీ ", " लेकिन ")) + 1
        ends = [j for j in (t.find(d, i + len(term)) for d in (",", ";", ":", "—", " but ", " కానీ ", " लेकिन ")) if j >= 0]
        clause = t[start:min(ends) if ends else len(t)].replace(term, " ")
        return any(_contains(clause, n) for n in self.guard.negations)

    def find_risk(self, piece: str) -> Optional[Finding]:
        t = piece.lower()
        if not t.strip():
            return None
        for term in self.rules.blocked_phrases:
            if term in t:
                return Finding("blocked", term, piece)
        for term in self.guard.advice:
            if _contains(t, term):
                return Finding("advice", term, piece)
        if self.appointments:
            t = _FREE_TIME.sub(" ", t)                      # "free from 5 PM" is a time, not a giveaway
        # "offer letter", "placement assistance", the customer's own allowed phrases: not offers or promises
        for safe in list(self.guard.safe_phrases) + list(self.rules.allowed_phrases):
            t_clean = t.replace(safe, " ")
            t = t_clean
        deferring = any(_contains(t, m) for m in self.guard.confirm_markers)
        for kind, groups in (("promise", self.guard.promises), ("offer", self.guard.offers)):
            hit = self._hit(t, groups)
            if hit and not self._grounded(hit[1]) and not deferring and not self._is_refusal(t, hit[0]):
                return Finding(kind, hit[0], piece)
        amt = self._ungrounded_amount(piece.lower())
        if amt:
            return Finding("price", amt, piece)
        return None

    def _ungrounded_amount(self, t: str) -> Optional[str]:
        has_money = "₹" in t or any(_contains(t, w) for w in self.guard.money_words if w != "₹")
        if not has_money:
            return None
        ground_digits = {_digits(m.group(1)) for m in _AMOUNT.finditer(self.grounding.replace("₹", " "))}
        for m in _AMOUNT.finditer(t.replace("₹", " ")):
            num = _digits(m.group(1))
            if num and num not in ground_digits and not any(num in _digits(a) for a in self.rules.allowed_phrases):
                return m.group(1)
        return None


def refine_text(text: str, grounding: str, language: str = "en-IN", rules: Optional[CustomerRules] = None) -> Tuple[str, List[Finding]]:
    """Whole-text helper (tests, offline checks): stream the text through the refiner."""
    r = ReplyRefiner(grounding=grounding.lower(), language=language, rules=rules or CustomerRules(enabled=True))
    out = r.feed(text) + r.flush()
    return out, r.findings
