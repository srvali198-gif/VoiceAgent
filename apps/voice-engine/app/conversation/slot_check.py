"""Works out whether the day and time a caller asked for is available, so the AI does not have to (it gets this wrong).

Reads English, Telugu and Hindi. Anything it cannot read clearly gives no answer, and the AI uses the list of times."""
import re
from datetime import date, datetime, timedelta, timezone
from typing import Any, Dict, List, Optional, Tuple

IST = timezone(timedelta(hours=5, minutes=30))

_EN = "one two three four five six seven eight nine ten eleven twelve".split()
_WORDS = {w: i + 1 for i, w in enumerate(_EN)}
_WORDS.update({"ఒంటి": 1, "ఒకటి": 1, "రెండు": 2, "మూడు": 3, "నాలుగు": 4, "ఐదు": 5, "అయిదు": 5, "ఆరు": 6, "ఏడు": 7, "ఎనిమిది": 8,
               "తొమ్మిది": 9, "పది": 10, "పదకొండు": 11, "పన్నెండు": 12,
               "एक": 1, "दो": 2, "तीन": 3, "चार": 4, "पाँच": 5, "पांच": 5, "छह": 6, "छे": 6, "छः": 6, "सात": 7, "आठ": 8, "नौ": 9,
               "दस": 10, "ग्यारह": 11, "बारह": 12})
_N = r"(\d{1,2}|" + "|".join(sorted(map(re.escape, _WORDS), key=len, reverse=True)) + r")"
_TIMES = [re.compile(p, re.I) for p in (
    rf"(?<![\d:.\w]){_N}(?:\s?[:.]\s?(\d\d))?\s?(?:a\.?m\b|p\.?m\b|o'?\s?clock|గంట|बजे|बजकर)",
    rf"\bat (?:about |around )?{_N}(?:[:. ](\d\d))?\b(?! ?(?:lakh|thousand|rupee|minute|day))",
    rf"(?<![\d:.\w]){_N}:(\d\d)(?!\d)",
    rf"(?<![\d:.\w]){_N}() in the (?:morning|afternoon|evening)",
)]
_HALF = re.compile(rf"\bhalf past {_N}|साढ़े\s?{_N}|{_N}\s?న్నర", re.I)
_NOON = re.compile(r"\b(?:12 )?noon\b|\bmidday\b", re.I)
_NOT_EXACT = re.compile(r"\b(?:after|before|between)\b|తర్వాత|లోపు|ముందు|के बाद|से पहले", re.I)
_AM = re.compile(r"\ba\.?m\b|morning|ఉదయం|పొద్దున|सुबह", re.I)
_PM = re.compile(r"\bp\.?m\b|afternoon|evening|night|మధ్యాహ్నం|సాయంత్రం|రాత్రి|दोपहर|शाम|रात", re.I)
_DAYS = [(re.compile(r"day after tomorrow|ఎల్లుండి|परसों", re.I), 2), (re.compile(r"\btomorrow\b|రేపు|कल", re.I), 1),
         (re.compile(r"\btoday\b|ఈ ?రోజు|ఇవాళ|ఇవ్వాళ|आज", re.I), 0)]
_WEEK = [re.compile(p, re.I) for p in (r"\bmonday|సోమవారం|सोमवार", r"\btuesday|మంగళవారం|मंगलवार", r"\bwednesday|బుధవారం|बुधवार",
         r"\bthursday|గురువారం|गुरुवार", r"\bfriday|శుక్రవారం|शुक्रवार", r"\bsaturday|శనివారం|शनिवार", r"\bsunday|ఆదివారం|रविवार")]


def _num(s: str) -> int:
    return int(s) if s.isdigit() else _WORDS[s.lower()]


def asked_time(text: str) -> Optional[Tuple[int, int]]:
    """(hour 0-23, minute), or None when there is no single clear time."""
    if _NOT_EXACT.search(text):
        return None
    found = set()
    half = [next(g for g in m.groups() if g) for m in _HALF.finditer(text)]
    if half:
        found = {(_num(h), 30) for h in half}
    else:
        if _NOON.search(text):
            return (12, 0)
        for p in _TIMES:
            found |= {(_num(m.group(1)), int(m.group(2) or 0)) for m in p.finditer(text)}
    if len(found) > 1:
        found = {f for f in found if f[1]} if len({f[0] for f in found}) == 1 else found
    if len(found) != 1:
        return None
    h, mi = found.pop()
    if h > 23 or mi > 59:
        return None
    if h <= 12:
        am, pm = bool(_AM.search(text)), bool(_PM.search(text))
        if am and pm:
            return None
        h = h if h == 12 else h + 12 if pm or (not am and h <= 7) else h
    return h, mi


def asked_day(text: str, today: date) -> Optional[date]:
    for p, add in _DAYS:
        if p.search(text):
            return today + timedelta(days=add)
    hits = [i for i, p in enumerate(_WEEK) if p.search(text)]
    return today + timedelta(days=(hits[0] - today.weekday()) % 7) if len(hits) == 1 else None


def _clock(t: datetime) -> str:
    return t.astimezone(IST).strftime("%I:%M %p").lstrip("0").replace(":00", "")


def check_line(starts: Any, caller_turns: List[str], now: Optional[datetime] = None) -> str:
    """starts: {name: [[first start, last start], ...]} in ISO time. '' when nothing clear was asked."""
    if not isinstance(starts, dict) or not starts or not caller_turns:
        return ""
    today = (now or datetime.now(IST)).astimezone(IST).date()
    last = caller_turns[-1]
    t, d = asked_time(last), asked_day(last, today)
    if t is None and d is None:
        return ""
    for older in reversed(caller_turns[-6:-1]):       # "tomorrow" ... then "at 3"
        t, d = t or asked_time(older), d or asked_day(older, today)
    if t is None or d is None:
        return ""
    when = datetime(d.year, d.month, d.day, t[0], t[1], tzinfo=IST)
    parts = []
    for name, ranges in starts.items():
        rs = [(datetime.fromisoformat(a), datetime.fromisoformat(b)) for a, b in ranges]
        rs = [r for r in rs if r[0].astimezone(IST).date() == d]
        if any(a <= when <= b for a, b in rs):
            parts.append(f"{name} IS available")
            continue
        near = [b for a, b in rs if b < when][-1:] + [a for a, b in rs if a > when][:1]
        parts.append(f"{name} is NOT available" + (f" (nearest that day: {' or '.join(_clock(x) for x in near)})" if near else " (nothing that day)"))
    return (f"\nCHECKED BY THE SYSTEM for the time the caller asked, {when.strftime('%a %d %b')} at {_clock(when)}: " + "; ".join(parts)
            + ". This is certain: follow it, not your own reading of the list.")
