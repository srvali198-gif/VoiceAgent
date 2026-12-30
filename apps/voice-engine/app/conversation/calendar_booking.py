"""Appointment times for this call. The backend sends them when the call starts (custom_settings.calendar).

Businesses without a connected calendar get no extra text, so their calls stay exactly as before."""
from datetime import datetime, timedelta, timezone
from typing import Any

from app.conversation.slot_check import check_line

IST = timezone(timedelta(hours=5, minutes=30))


def _caller_turns(session: Any, latest: str) -> list:
    turns = [str(m.get("content") or "") for m in getattr(session, "messages", None) or [] if m.get("role") == "user"]
    return turns if not latest or (turns and turns[-1] == latest) else [*turns, latest]


def calendar_directive(session: Any, latest: str = "") -> str:
    cfg = getattr(session, "speech_config", None)
    custom = cfg.get("custom_settings") if isinstance(cfg, dict) else None
    cal = custom.get("calendar") if isinstance(custom, dict) else None
    if not isinstance(cal, dict):
        return ""
    today = datetime.now(IST).strftime("%A %d %B %Y")
    if cal.get("ready") is not True or not cal.get("free"):
        return (
            f"\n\nAPPOINTMENTS (today is {today}; this overrides every instruction above):\n"
            "You cannot see the appointment calendar right now. If the caller wants an appointment or visit, ask which day and time "
            "they prefer and their name, then say our team will confirm the time. Never say a time is free or booked."
        )
    many = len([p for p in cal.get("people") or [] if p]) > 1
    return (
        f"\n\nAPPOINTMENTS (today is {today}; this overrides every instruction above):\n"
        f"Available start times, India time ({int(cal.get('minutes') or 30)} minutes each):\n{cal['free']}\n"
        "- Any start time between the two times of a period is available, for example 12 noon inside 11 AM to 1 PM.\n"
        "- Use this only when the caller wants an appointment, visit, demo or meeting.\n"
        + ("- First find out which person or service above they need.\n" if many else "")
        + "- Offer only these start times, at most two at once. Never read the whole list.\n"
        "- If they ask for a time outside them, say it is not available and offer the nearest available time.\n"
        "- Ask one thing at a time: the day, one exact start time, then the name. A period like 11 to 1 is not a time: ask which time.\n"
        "- Before you finish, say the day, the date, the time with morning, afternoon or evening, and ask if that is right.\n"
        "- Do not end the call or say it is noted before they agree to that.\n"
        "- After they agree, say you have noted the appointment and our team will call if anything changes. "
        "Do not promise a message or a reminder. To move or cancel an old appointment, say our team will help.\n"
        "- Never tell anyone about other people's appointments."
        + check_line(cal.get("starts"), _caller_turns(session, latest))
    )
