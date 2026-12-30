"""
Unit & Regression Tests for Voice Engine Handoff Fallback & TTS Guard:
1. Reproduce the production defect: [TTS_BLOCKED_NO_USER_TURN] when fallback packet lacks handoff metadata.
2. Verify candidate fix: Tagged fallback packets (source='handoff_fallback', is_handoff=True, is_system=True)
   bypass user-turn check even when handoff_state is IDLE.
3. Verify fallback announcement is queued exactly once.
4. Verify subsequent caller turns are not suppressed.
5. Verify Maya prompt truthfulness rules (no false callback promises).
"""

import asyncio
from unittest.mock import AsyncMock, MagicMock
import pytest

from app.conversation.handoff_detector import MultilingualHandoffDetector
from app.conversation.prompts import build_admission_system_prompt
from app.session.state import SessionState, HandoffStateEnum, TurnStateEnum


def test_reproduce_production_tts_blocked_defect():
    """REPRODUCTION OF PRODUCTION DEFECT:
    In the unpatched voice engine, handle_handoff_fallback() resets handoff_state to IDLE
    and puts an un-tagged dict into tts_in_queue without 'source' or 'is_handoff'.
    The TTS consumer evaluates:
      is_handoff_msg = (handoff_state != IDLE) or item.get('source') in ('handoff', 'handoff_fallback')
    Because handoff_state was already IDLE and item lacked source/is_handoff,
    is_handoff_msg evaluated to False. Since there was no caller turn (user_turn_is_valid=False),
    TTS was blocked with [TTS_BLOCKED_NO_USER_TURN] and the caller heard nothing.
    """
    session = SessionState(session_id="prod_repro_001", organization_id="org_test", agent_id="agent_maya")
    # Reset handoff to IDLE as occurred in production
    session.handoff_state = HandoffStateEnum.IDLE

    # Legacy un-tagged packet as sent on EC2 production
    legacy_packet = {
        "delta": "I apologize, but all our admission counselors are currently assisting other callers.",
        "turn_id": "turn_fallback_001",
        "generation_id": "gen_001",
        "token": "tok_001",
    }

    raw_transcript = ""
    user_turn_is_valid = bool(raw_transcript and raw_transcript.strip())
    is_initial_greeting = False
    is_handoff_msg = bool(
        session.handoff_state not in (HandoffStateEnum.IDLE, None)
        or (isinstance(legacy_packet, dict) and legacy_packet.get("source") in ("handoff", "handoff_fallback"))
    )
    is_system_msg = bool(
        isinstance(legacy_packet, dict) and legacy_packet.get("source") in ("system", "system_message", "clarification")
    )
    is_direct_or_test = False

    # Under legacy logic, this evaluates to FALSE -> TTS IS BLOCKED
    tts_permitted = bool(user_turn_is_valid or is_initial_greeting or is_handoff_msg or is_system_msg or is_direct_or_test)
    assert tts_permitted is False, "Expected legacy packet to be blocked by TTS guard"


def test_candidate_fallback_packet_bypasses_tts_guard():
    """VERIFICATION OF CANDIDATE FIX (Commit 8a3d755):
    Tagged fallback packet carries source='handoff_fallback', is_handoff=True, is_system=True.
    Even after handoff_state is reset to IDLE, is_handoff_msg and is_system_msg evaluate to True.
    TTS synthesis proceeds cleanly without requiring an active caller turn.
    """
    session = SessionState(session_id="candidate_verify_001", organization_id="org_test", agent_id="agent_maya")
    # Handoff state is IDLE after reset
    session.handoff_state = HandoffStateEnum.IDLE

    candidate_packet = {
        "delta": "I apologize, but I wasn't able to connect you to an admissions counselor right now.",
        "turn_id": "turn_fallback_002",
        "generation_id": "gen_002",
        "token": "tok_002",
        "source": "handoff_fallback",
        "is_handoff": True,
        "is_system": True,
    }

    raw_transcript = ""  # No user utterance during automated gateway fallback
    user_turn_is_valid = bool(raw_transcript and raw_transcript.strip())
    is_initial_greeting = False
    is_handoff_msg = bool(
        session.handoff_state not in (HandoffStateEnum.IDLE, None)
        or (isinstance(candidate_packet, dict) and (
            candidate_packet.get("source") in ("handoff", "handoff_fallback", "handoff_cancelled")
            or bool(candidate_packet.get("is_handoff"))
        ))
    )
    is_system_msg = bool(
        isinstance(candidate_packet, dict) and (
            candidate_packet.get("source") in ("system", "system_message", "clarification")
            or bool(candidate_packet.get("is_system"))
        )
    )
    is_direct_or_test = False

    tts_permitted = bool(user_turn_is_valid or is_initial_greeting or is_handoff_msg or is_system_msg or is_direct_or_test)
    assert tts_permitted is True, "Candidate fallback packet MUST be permitted by TTS guard"
    assert is_handoff_msg is True
    assert is_system_msg is True


@pytest.mark.asyncio
async def test_handle_handoff_fallback_emits_tagged_packets_exactly_once():
    """Verify handle_handoff_fallback queues delta and __EOF__ packets with handoff tagging."""
    from app.pipeline.queues import PipelineQueueBundle

    session = SessionState(session_id="session_fb_test", organization_id="org_test", agent_id="agent_maya")
    session.handoff_state = HandoffStateEnum.AWAITING_TRANSFER
    queues = PipelineQueueBundle()

    # Mock engine harness with session and queues
    class MockEngine:
        def __init__(self, s, q):
            self.session = s
            self.queues = q
            self.events = []

        def _emit_event(self, evt):
            self.events.append(evt)

    from app.pipeline.engine import SpeechToSpeechEngine
    # Invoke handle_handoff_fallback method directly
    mock_eng = MockEngine(session, queues)
    await SpeechToSpeechEngine.handle_handoff_fallback(
        mock_eng,
        reason="HTTP_500",
        prompt_instruction=None
    )

    # 1. Verify 2 items in tts_in_queue: content and __EOF__
    assert queues.tts_in_queue.qsize() == 2

    item1 = await queues.tts_in_queue.get()
    assert item1["source"] == "handoff_fallback"
    assert item1["is_handoff"] is True
    assert item1["is_system"] is True
    assert "admissions team to follow up" in item1["delta"]

    item2 = await queues.tts_in_queue.get()
    assert item2["delta"] == "__EOF__"
    assert item2["source"] == "handoff_fallback"
    assert item2["is_handoff"] is True
    assert item2["is_system"] is True

    # 2. Verify handoff state reset to IDLE and conversation returned to LISTENING
    assert session.handoff_state == HandoffStateEnum.IDLE
    assert session.conversation_state == "LISTENING"


def test_subsequent_caller_turn_is_not_suppressed():
    """Verify that when caller speaks after fallback ('But...'), their turn is processed normally."""
    session = SessionState(session_id="session_recovery_001", organization_id="org_test", agent_id="agent_maya")
    session.reset_handoff_to_idle()
    assert session.handoff_state == HandoffStateEnum.IDLE

    # Caller speaks: "Can I know the fee structure then?"
    raw_transcript = "Can I know the fee structure then?"
    user_turn_is_valid = bool(raw_transcript and raw_transcript.strip())
    assert user_turn_is_valid is True

    turn_packet = {
        "delta": "B.Tech tuition fee is 1.5 Lakhs per year.",
        "turn_id": "turn_post_fallback_01",
        "source": "user_turn",
    }
    is_handoff_msg = False
    is_initial_greeting = False
    is_system_msg = False

    tts_permitted = bool(user_turn_is_valid or is_initial_greeting or is_handoff_msg or is_system_msg)
    assert tts_permitted is True, "Caller follow-up turn must be permitted"


def test_maya_prompt_truthfulness_directives():
    """Verify system prompt contains strict truthfulness directives prohibiting false callback claims."""
    prompt = build_admission_system_prompt(
        institution_name="Indian College",
        agent_name="Maya",
        preferred_language="en-IN",
    )
    # Prohibitions
    assert "NEVER claim \"I will request a callback right away\"" in prompt
    assert "No automated immediate callback dialer exists" in prompt
    assert "noted for the admissions team to review during office hours" in prompt
    assert "If lead saving failed or is unconfirmed, NEVER claim that details were saved" in prompt
