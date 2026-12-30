"""The few calls the voice pipeline makes into the compliance layer.

Kept in one module so the pipeline (engine.py) only needs one-line hooks.
"""
from typing import Any, Dict, Optional, Tuple

from app.compliance import detector, notice, recorder, redaction
from app.compliance.prompt_rules import compliance_system_rules
from app.core.logging import get_logger

logger = get_logger("compliance.hooks")


def grievance_contact(session) -> Optional[str]:
    """Privacy / grievance contact for this agent: agent config first, then server setting."""
    for cfg in (getattr(session, "speech_config", None), getattr(session, "handoff_config", None)):
        if isinstance(cfg, dict):
            value = cfg.get("grievance_contact") or cfg.get("privacy_contact")
            if isinstance(value, str) and value.strip():
                return value.strip()[:200]
    try:
        from app.core.config import get_settings
        value = getattr(get_settings(), "compliance_grievance_contact", None)
        return value.strip() if isinstance(value, str) and value.strip() else None
    except Exception:
        return None


def _lang(session) -> str:
    return notice.norm_lang(getattr(session, "preferred_language", None) or getattr(session, "language", None))


# ---- greeting ------------------------------------------------------------------
def greeting_text(session, base_greeting: Optional[str]) -> str:
    """The configured greeting with the AI disclosure and recording/data notice added."""
    return notice.build_compliant_greeting(
        base_greeting,
        getattr(session, "agent_name", None),
        getattr(session, "institution_name", None) or getattr(session, "business_name", None),
        _lang(session),
        getattr(session, "spoken_gender", None),
    )


def on_greeting_started(session, text: str) -> None:
    state = recorder.compliance_of(session)
    state.notice_version = notice.current_notice_version()
    state.notice_language = _lang(session)
    state.greeting_text = text


def on_greeting_finished(session, completed: bool) -> None:
    """Called once when the greeting has been handed to telephony (or was cut off).

    Handing audio over is not the same as the caller hearing it: the greeting can still
    be cut off by barge-in while it plays out. So the notice is only confirmed (and
    logged) once its estimated playout end has passed without a barge-in, see
    confirm_pending_notice().
    """
    state = recorder.compliance_of(session)
    if state.notice_given:
        return
    if completed and notice.has_disclosure_and_notice(state.greeting_text or ""):
        now_ms = recorder.now() * 1000
        state.notice_started_ms = now_ms - 1  # barge-ins after this point count against the notice
        state.notice_pending_until_ms = max(float(getattr(session, "playback_estimated_end_time_ms", 0.0) or 0.0), now_ms)
        try:
            import asyncio
            delay = max(0.0, (state.notice_pending_until_ms - now_ms) / 1000.0) + 0.3
            asyncio.get_running_loop().call_later(delay, confirm_pending_notice, session)
        except RuntimeError:
            confirm_pending_notice(session)
    else:
        _mark_interrupted(session, state)


def _mark_interrupted(session, state: recorder.CallCompliance) -> None:
    state.notice_pending_until_ms = None
    if not state.notice_interrupted:
        state.notice_interrupted = True
        recorder.record(session, "notice_interrupted", {})


def confirm_pending_notice(session) -> None:
    """Log the notice as given if its playout ended without a barge-in, else as interrupted."""
    state = recorder.compliance_of(session)
    until = state.notice_pending_until_ms
    if state.notice_given or until is None:
        return
    barge = float(getattr(session, "barge_in_timestamp_ms", 0.0) or 0.0)
    # Allow the last 0.5 s to be talked over: the notice has been said by then.
    if barge and state.notice_started_ms <= barge < until - 500:
        _mark_interrupted(session, state)
        return
    if recorder.now() * 1000 < until - 500:
        return  # still playing; a later check confirms it
    state.notice_pending_until_ms = None
    ts = recorder.now()
    state.disclosure_given_at = ts
    state.notice_given_at = ts
    state.notice_method = "greeting"
    recorder.record(session, "ai_disclosure_given", {"method": "greeting"})
    recorder.record(session, "notice_given", {"method": "greeting"})


# ---- caller turns --------------------------------------------------------------
def _check_restated_notice(session, state: recorder.CallCompliance) -> None:
    if state.notice_given or not state.notice_interrupted:
        return
    for msg in reversed(getattr(session, "messages", [])[-4:]):
        if msg.get("role") == "assistant" and notice.mentions_short_notice(msg.get("content") or ""):
            ts = recorder.now()
            state.notice_given_at = ts
            state.disclosure_given_at = state.disclosure_given_at or ts
            state.notice_method = "restated"
            recorder.record(session, "notice_restated", {"method": "agent_reply"})
            return


def process_caller_text(session, text: str) -> Tuple[str, Optional[str]]:
    """Redact sensitive data and handle opt-outs for one final caller transcript.

    Returns (text to use from now on, fixed confirmation to speak instead of an LLM reply or None).
    """
    state = recorder.compliance_of(session)
    confirm_pending_notice(session)
    _check_restated_notice(session, state)

    clean, kinds = redaction.redact(text)
    if kinds:
        state.redaction_count += len(kinds)
        recorder.record(session, "sensitive_data_redacted", {"kinds": sorted(set(kinds))})

    intent = detector.detect(clean)
    if intent is None:
        return clean, None

    ts = recorder.now()
    if intent.kind == detector.DECLINE_RECORDING:
        if state.recording_declined_at is None:
            state.recording_declined_at = ts
            recorder.record(session, "recording_declined", {})
        return clean, detector.confirmation_text(intent.kind, _lang(session), grievance_contact(session))

    if intent.kind == detector.DECLINE_DATA:
        state.data_collection_blocked = True
        if state.data_consent is not False:
            state.data_consent = False
            recorder.record(session, "data_consent_declined", {})
        return clean, None  # the LLM answers, with the "no data collection" directive

    # ERASE / DO_NOT_CONTACT / STOP
    state.data_collection_blocked = True
    state.data_consent = False
    first_opt_out = state.opted_out_at is None
    if first_opt_out:
        state.opted_out_at = ts
        state.opt_out_kind = intent.kind
        recorder.record(session, "opt_out_requested", {"kind": intent.kind})
    if intent.kind == detector.ERASE and not state.erasure_requested:
        state.erasure_requested = True
        recorder.record(session, "erasure_requested", {"kind": intent.kind})
    elif not first_opt_out:
        # A repeated "stop" after the confirmation: let the LLM answer naturally.
        return clean, None
    return clean, detector.confirmation_text(intent.kind, _lang(session), grievance_contact(session))


# ---- tools ---------------------------------------------------------------------
_LEAD_TEXT_FIELDS = ("student_name", "programme_interest", "qualification", "preferred_followup")


def guard_tool_call(session, tool_name: str, args: Dict[str, Any]) -> Tuple[Dict[str, Any], Optional[str]]:
    """(cleaned args, refusal message or None) for a tool call the LLM asked for."""
    if tool_name != "save_lead":
        return args, None
    state = recorder.compliance_of(session)
    confirm_pending_notice(session)
    if state.data_collection_blocked or state.opted_out_at is not None:
        recorder.record(session, "lead_save_blocked", {"reason": "caller_opted_out"})
        return args, ("Not saved: the caller asked not to be contacted or not to share details. "
                      "Do not ask for details again.")
    if not state.notice_given:
        recorder.record(session, "lead_save_blocked", {"reason": "notice_not_given"})
        return args, ("Not saved: the caller has not heard the recording and data notice yet. Say: '"
                      + notice.short_notice(_lang(session)) + "' Then ask again whether they agree.")
    cleaned = dict(args)
    for key in _LEAD_TEXT_FIELDS:
        if isinstance(cleaned.get(key), str):
            value, kinds = redaction.redact(cleaned[key])
            if kinds:
                recorder.record(session, "sensitive_data_redacted", {"kinds": sorted(set(kinds)), "field": key})
            cleaned[key] = value
    return cleaned, None


def on_tool_result(session, tool_name: str, success: bool, args: Dict[str, Any]) -> None:
    if tool_name != "save_lead" or not success:
        return
    state = recorder.compliance_of(session)
    if state.data_consent is not True:
        state.data_consent = True
        fields = sorted(k for k, v in args.items() if k != "consent" and v not in (None, ""))
        recorder.record(session, "data_consent_given", {"fields": fields})


# ---- prompt --------------------------------------------------------------------
def system_rules(session) -> str:
    return compliance_system_rules(session, recorder.compliance_of(session), grievance_contact(session))


# ---- notice replay after an interrupted greeting ---------------------------------
def notice_prefix_needed(session, reply_text: str) -> bool:
    """True when the caller has not yet heard the recording notice and this reply lacks it.

    16 Dec Ria call: the caller said "Hello" over the greeting twice; the LLM's restated
    notice was cut off too, and fast-path answers never carry it, so it was never heard.
    """
    state = recorder.compliance_of(session)
    return bool(
        not state.notice_given
        and state.notice_interrupted
        and not notice.mentions_short_notice(reply_text or "")
    )


def is_notice_fragment(session, text: str) -> bool:
    """True when `text` is (part of) the short notice, e.g. a streamed chunk "ఒక విషయం అండి,"."""
    core = (text or "").strip().strip(",.…।!?-– ").strip()
    if len(core.split()) < 2:  # a lone "అండి" or "AI" is not the notice
        return False
    return core.lower() in short_notice_for(session).lower()


def short_notice_for(session) -> str:
    lang = notice.norm_lang(getattr(session, "preferred_language", None) or getattr(session, "language", None))
    return notice.short_notice(lang)


def mark_notice_restated(session, method: str = "reply_prefix") -> None:
    """Call once a reply that carried the notice has finished playing."""
    state = recorder.compliance_of(session)
    if state.notice_given:
        return
    ts = recorder.now()
    state.notice_given_at = ts
    state.disclosure_given_at = state.disclosure_given_at or ts
    state.notice_method = "restated"
    recorder.record(session, "notice_restated", {"method": method})

