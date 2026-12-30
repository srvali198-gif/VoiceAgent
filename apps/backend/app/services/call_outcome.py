"""
Call outcome analytics (what happened on each call), worked out from the saved transcript.

Why: a hang-up is not the same as "not interested" (it can be a dropped signal), so reports must not
guess. Each call gets one clear label plus the reason it was chosen:

  no_answer / busy / failed   phone side: the call never became a conversation
  opted_out                   caller asked not to be called again -> number goes on the do-not-call list
  not_interested              caller clearly said so
  callback_requested          caller asked to be called later / at a time
  interested                  caller asked about joining / fees / visiting, or agreed to a callback
  dropped_early               call ended within seconds, without a clear answer (often signal) -> safe to retry once
  no_conversation             the caller never spoke
  needs_review                talked, but nothing clear either way

Rules only (no AI call): fast, free, explainable, and the same answer every time.
"""
from __future__ import annotations

import re
from typing import Any, Dict, Iterable, Optional, Tuple

from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from app.core.logging import logger

_OPT_OUT = re.compile(
    r"(don'?t|do not|never|stop) (call|calling|ring)|remove my (number|name)|take me off|not call me again"
    r"|unsubscribe|\bstop calling\b|dnd"
    r"|కాల్ చేయ(కండి|వద్దు|ొద్దు)|ఫోన్ చేయ(కండి|వద్దు|ొద్దు)|మళ్ళీ కాల్ (చేయ(కండి|వద్దు)|వద్దు)|నా నంబర్ (తీసేయండి|తొలగించండి)"
    r"|call mat (karo|kijiye|karna)|फ़?फोन मत (करो|कीजिए|करना)|कॉल मत (करो|कीजिए|करना)|दोबारा (कॉल|फोन) मत|मेरा नंबर हटा",
    re.I,
)
_NOT_INTERESTED = re.compile(
    r"not interested|no interest|no thanks|no thank you|not now,? (thanks|sorry)|i'?m not looking|don'?t need"
    r"|ఇంట్రెస్ట్ లేదు|ఆసక్తి లేదు|అవసరం లేదు|వద్దు అండి|వద్దండి|interest ledu|avasaram ledu|vaddu"
    r"|दिलचस्पी नहीं|इंटरेस्ट नहीं|ज़रूरत नहीं|जरूरत नहीं|नहीं चाहिए|interest nahi",
    re.I,
)
_CALLBACK = re.compile(
    r"\bcall (me )?(back|later|tomorrow|in the evening|after)\b"
    r"|తర్వాత (కాల్|ఫోన్)|రేపు కాల్|సాయంత్రం కాల్|tarvata call"
    r"|बाद में (कॉल|फोन)|कल (कॉल|फोन)", re.I,
)
_INTERESTED = re.compile(
    r"\b(i(?:'m| am) interested|i (?:want|would like) to (?:join|buy|book|enroll?|register)|sign me up|book (?:a|the) demo|how (?:do|can) i (?:join|enroll?|register))\b"
    r"|చేరాలి|జాయిన్ అవ్వాలి|ఇంట్రెస్ట్ ఉంది|ఆసక్తి ఉంది|join avvali|दाखिला लेना|दिलचस्पी है", re.I,
)
_ENQUIRY = re.compile(
    r"\b(fees?|prices?|cost|facilities|features|courses?|batch|address|timings?)\b|ఫీజు|ధర|సదుపాయాలు|బ్యాచ్|फीस|सुविधा|पता", re.I,
)
_SUPPORT = re.compile(
    r"\b(refund|damaged|wrong order|not delivered|complaint|missing order)\b|రాలేదు|సమస్య|పాడై|शिकायत|नहीं मिला", re.I,
)
_CONNECTED_STATUSES = {"completed", "in_progress", "answered", "bridged", "transferred"}


def classify_call_outcome(
    turns: Iterable[Tuple[str, str]],
    duration_seconds: Optional[int],
    status: Optional[str],
    disconnect_reason: Optional[str] = None,
) -> Dict[str, Any]:
    """turns: (speaker, message) in order. Returns {'label', 'reason', 'caller_turns'}."""
    st = (status or "").lower()
    if st in ("no_answer", "busy", "failed", "canceled"):
        label = {"canceled": "failed"}.get(st, st)
        return {"label": label, "reason": f"Phone status: {st.replace('_', ' ')}", "caller_turns": 0}

    caller_lines = [m.strip() for s, m in turns if (s or "").lower() in ("caller", "user", "customer") and (m or "").strip()]
    caller_text = " \n ".join(caller_lines)
    dur = int(duration_seconds or 0)

    if _OPT_OUT.search(caller_text):
        return {"label": "opted_out", "reason": "Caller asked not to be called again", "caller_turns": len(caller_lines)}
    if _NOT_INTERESTED.search(caller_text):
        return {"label": "not_interested", "reason": "Caller said they are not interested", "caller_turns": len(caller_lines)}
    if re.search(r"\b(no call ?back|not asking for a call|do not need a call)\b",caller_text,re.I):
        return {"label": "needs_review", "reason": "Caller declined a callback.", "caller_turns": len(caller_lines)}
    if _CALLBACK.search(caller_text):
        return {"label": "callback_requested", "reason": "Caller asked to talk at another time", "caller_turns": len(caller_lines)}
    if not caller_lines:
        return {"label": "no_conversation", "reason": "The caller did not speak", "caller_turns": 0}
    if _SUPPORT.search(caller_text):
        return {"label": "needs_review", "reason": "Caller reported a support issue. Review resolution before follow-up.", "caller_turns": len(caller_lines)}
    if _INTERESTED.search(caller_text):
        return {"label": "interested", "reason": "Caller expressed interest or requested a next step", "caller_turns": len(caller_lines)}
    if _ENQUIRY.search(caller_text):
        return {"label": "needs_review", "reason": "Caller requested information without confirming interest.", "caller_turns": len(caller_lines)}
    if dur and dur < 20 and len(caller_lines) <= 1:
        return {"label": "dropped_early", "reason": "Call ended within seconds without a clear answer (may be signal); retry once",
                "caller_turns": len(caller_lines)}
    return {"label": "needs_review", "reason": "Conversation happened but no clear interest or refusal", "caller_turns": len(caller_lines)}


def customer_number_for(call) -> Optional[str]:
    """The outside person's number: caller on inbound calls, receiver on outbound calls."""
    num = call.receiver_number if (call.direction or "").lower() == "outbound" else call.caller_number
    return num if num and num != "unknown" else None


async def add_to_do_not_call(db: AsyncSession, organization_id, phone: str, why: str) -> bool:
    """Put a number on both do-not-call lists (campaigns and callbacks). Idempotent."""
    from app.db.models.callback import CallbackSuppression
    from app.db.models.campaign import SuppressionRecord
    from app.services.campaign_eligibility import normalize_indian_phone

    norm = normalize_indian_phone(phone) or phone
    added = False
    if not (await db.execute(select(SuppressionRecord).where(
            SuppressionRecord.organization_id == organization_id, SuppressionRecord.phone_number == norm))).scalar_one_or_none():
        db.add(SuppressionRecord(organization_id=organization_id, phone_number=norm, source="recipient_opt_out", reason=why))
        added = True
    if not (await db.execute(select(CallbackSuppression).where(
            CallbackSuppression.organization_id == organization_id, CallbackSuppression.phone_number == norm))).scalar_one_or_none():
        db.add(CallbackSuppression(organization_id=organization_id, phone_number=norm, reason="caller_opt_out"))
        added = True
    return added


async def apply_call_outcome(db: AsyncSession, call) -> Optional[Dict[str, Any]]:
    """Work out the outcome from the saved transcript, store it on the call, and honour opt-outs."""
    from app.db.models.call import CallTranscript

    rows = (await db.execute(
        select(CallTranscript.speaker, CallTranscript.message)
        .where(CallTranscript.call_id == call.id)
        .order_by(CallTranscript.turn_index)
    )).all()
    outcome = classify_call_outcome([(r[0], r[1]) for r in rows], call.duration_seconds, call.status, call.disconnect_reason)
    meta = dict(call.metadata_ or {})
    if meta.get("outcome", {}).get("label") == outcome["label"]:
        return outcome
    meta["outcome"] = outcome
    call.metadata_ = meta
    if outcome["label"] == "opted_out":
        phone = customer_number_for(call)
        if phone and await add_to_do_not_call(db, call.organization_id, phone, f"Asked not to be called on call {call.id}"):
            outcome["do_not_call_added"] = True
            meta["outcome"] = outcome
            call.metadata_ = meta
    await db.commit()
    return outcome


async def apply_call_outcome_safely(db: AsyncSession, call) -> None:
    """Never let analytics break call saving."""
    try:
        await apply_call_outcome(db, call)
    except Exception as exc:  # noqa: BLE001
        logger.warning(f"[CALL_OUTCOME] skipped for call {getattr(call, 'id', '?')}: {exc}")
        try:
            await db.rollback()
        except Exception:  # noqa: BLE001
            pass
