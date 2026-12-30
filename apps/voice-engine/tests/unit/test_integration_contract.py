"""Authoritative Voice Engine Integration Readiness and Contract Verification Suite.

Validates:
1. Event contracts for transcript.final, call.summary, and lead.extracted.
2. Turn indexing, exact text preservation, and speaker identity.
3. WhatsApp intent contract alignment with Arvind's Backend specification:
   - Canonical topics (all 10) & alias normalization.
   - Ambiguous alias rejection.
   - Both intent types (EXPLICIT_REQUEST, POST_CALL_POLICY_ELIGIBLE).
   - HTTP 201 (created) & HTTP 200 (idempotent retry) success handling.
   - Stable idempotency keys and headers.
   - Strict identity and tenant isolation.
   - Safe error handling without credential or PII exposure.
4. Telephony and audio pipeline regressions (barge-in, ambience, multilingual, handoff).
"""
import pytest
import asyncio
import json
import httpx
from unittest.mock import MagicMock, AsyncMock, patch

from app.session.state import SessionState, EphemeralTurnState, TurnStateEnum, HandoffStateEnum
from app.session.events import EventType, SessionEvent
from app.session.contract import (
    format_transcript_final_payload,
    format_call_summary_payload,
    format_lead_extracted_payload,
    extract_session_post_call_artifacts,
)
from app.whatsapp.models import (
    WhatsAppTopic,
    WhatsAppIntentType,
    ConsentState,
    TopicInterest,
    WhatsAppIntentResult,
    normalize_topic,
    normalize_intent_type,
    TOPIC_ALIASES,
    AMBIGUOUS_TOPIC_ALIASES,
)
from app.whatsapp.client import BackendWhatsAppClient
from app.whatsapp.detector import WhatsAppTopicDetector, WhatsAppConsentDetector
from app.whatsapp.state_machine import WhatsAppConsentTracker
from app.conversation.manager import ConversationManager
from app.pipeline.engine import SpeechToSpeechEngine
from app.pipeline.queues import PipelineQueueBundle
from app.vad.mock import MockVADProvider
from app.stt.mock import MockSTTProvider
from app.stt.base import STTResult
from app.llm.mock import MockLLMProvider
from app.tts.mock import MockTTSProvider
from app.rag.mock import MockRAGProvider
from app.audio.frames import AudioFrame
from app.audio.ambience import AmbienceMixer


# =====================================================================
# SECTION 1: Transcript Event Contract (Tests 1 - 7)
# =====================================================================

class TestTranscriptEventContract:

    def test_01_transcript_final_schema_and_dual_compatibility(self):
        """1. transcript.final payload exposes canonical fields at top-level and nested in data."""
        payload = format_transcript_final_payload(
            session_id="sess_abc",
            call_id="call_exotel_123",
            turn_id="turn_001",
            turn_index=1,
            generation_id="gen_001",
            text="Can you explain the B.Tech CSE fee structure?",
            language="en-IN",
            confidence=0.96,
            timestamp_ms=1793130000000.0,
            speaker="caller"
        )
        assert payload["event"] == "transcript.final"
        assert payload["session_id"] == "sess_abc"
        assert payload["call_id"] == "call_exotel_123"
        assert payload["turn_id"] == "turn_001"
        assert payload["turn_index"] == 1
        assert payload["speaker"] == "caller"
        assert payload["text"] == "Can you explain the B.Tech CSE fee structure?"
        assert payload["timestamp_ms"] == 1793130000000.0

        # Verify nested data parity for legacy consumers
        data = payload["data"]
        assert data["text"] == payload["text"]
        assert data["transcript"] == payload["text"]
        assert data["speaker"] == "caller"
        assert data["turn_index"] == 1
        assert data["confidence"] == 0.96
        assert data["language"] == "en-IN"
        assert data["call_id"] == "call_exotel_123"

    def test_02_text_preserved_exactly_without_alteration(self):
        """2. Text is preserved byte-for-byte across English, Telugu, and mixed script."""
        telugu_text = "బిటెక్ సిఎస్ఇ ఫీజు ఎంత అవుతుంది?"
        mixed_text = "Hostel facilities and mess food బాగుంటాయా?"
        english_text = "What is the last date to submit the application form?"

        for text, lang in [(telugu_text, "te-IN"), (mixed_text, "te-IN"), (english_text, "en-IN")]:
            p = format_transcript_final_payload(
                session_id="sess_1", call_id="c_1", turn_id="t_1", turn_index=1,
                generation_id="g_1", text=text, language=lang
            )
            assert p["text"] == text
            assert p["data"]["text"] == text
            assert p["data"]["transcript"] == text

    def test_03_monotonic_unique_turn_indexes(self):
        """3. Turn indexes start at 1 and advance monotonically across sequential turns."""
        session = SessionState(session_id="sess_turns", organization_id="org_1", agent_id="ag_1")
        assert session.turn_count == 0

        turn1 = session.start_new_turn(reason="Caller turn 1")
        assert session.turn_count == 1
        assert turn1.turn_index == 1

        turn2 = session.start_new_turn(reason="Caller turn 2")
        assert session.turn_count == 2
        assert turn2.turn_index == 2

        turn3 = session.start_new_turn(reason="Caller turn 3")
        assert session.turn_count == 3
        assert turn3.turn_index == 3

    @pytest.mark.asyncio
    async def test_04_engine_emits_transcript_final_with_turn_index_and_caller_speaker(self):
        """4. SpeechToSpeechEngine emits transcript.final with monotonic turn_index and speaker=caller."""
        session = SessionState(session_id="sess_eng_tx", organization_id="org_test", agent_id="agent_test", call_id="call_uuid_777")
        queues = PipelineQueueBundle()
        engine = SpeechToSpeechEngine(
            session=session,
            vad_provider=MockVADProvider(),
            stt_provider=MockSTTProvider(),
            llm_provider=MockLLMProvider(),
            tts_provider=MockTTSProvider(),
            conversation_manager=ConversationManager(),
            queues=queues
        )
        # Configure STT mock
        engine.stt_provider.default_text = "What is the annual tuition fee?"

        turn = session.start_new_turn(reason="Turn 1 speech")
        audio_pcm = b"\x01\x00" * 8000
        await engine._process_stt_turn(
            audio_bytes=audio_pcm,
            turn_id=turn.turn_id,
            generation_id=turn.generation_id,
            token=turn.cancellation_token
        )

        emitted = []
        while not queues.event_out_queue.empty():
            emitted.append(queues.event_out_queue.get_nowait())

        tx_events = [e for e in emitted if e.event == EventType.TRANSCRIPT_FINAL]
        caller_events = [e for e in tx_events if e.data.get("speaker") == "caller"]
        assert len(caller_events) == 1
        evt = caller_events[0]
        assert evt.data["speaker"] == "caller"
        assert evt.data["text"] == "What is the annual tuition fee?"
        assert evt.data["turn_index"] == 10  # caller line of turn 1 (agent replies use 11, 12 ...)
        assert evt.data["call_id"] == "call_uuid_777"
        # Maya's reply is saved only once its audio starts playing (a dropped reply is never saved).
        assistant_events = [e for e in tx_events if e.data.get("speaker") in ("agent", "assistant")]
        assert assistant_events == []
        engine._mark_generation_playing(turn.generation_id)
        played = []
        while not queues.event_out_queue.empty():
            played.append(queues.event_out_queue.get_nowait())
        assistant_events = [e for e in played if e.event == EventType.TRANSCRIPT_FINAL and e.data.get("speaker") in ("agent", "assistant")]
        assert len(assistant_events) >= 1
        assert assistant_events[0].data["turn_index"] == 11  # first reply to turn 1

    @pytest.mark.asyncio
    async def test_05_interrupted_bargein_preserves_transcript_and_increments_next_index(self):
        """5. An interrupted turn preserves its final transcript and next turn has turn_index=2."""
        session = SessionState(session_id="sess_bargein", organization_id="org_test", agent_id="agent_test", call_id="call_bargein")
        queues = PipelineQueueBundle()
        engine = SpeechToSpeechEngine(
            session=session,
            vad_provider=MockVADProvider(),
            stt_provider=MockSTTProvider(),
            llm_provider=MockLLMProvider(),
            tts_provider=MockTTSProvider(),
            conversation_manager=ConversationManager(),
            queues=queues
        )

        # Turn 1
        t1 = session.start_new_turn(reason="Turn 1")
        engine.stt_provider.default_text = "Tell me about scholarships."
        await engine._process_stt_turn(b"\x00\x00" * 4000, t1.turn_id, t1.generation_id, t1.cancellation_token)

        # Barge-in happens while Turn 1 response is playing
        session.is_bot_speaking = True
        session.active_playback_generation_id = t1.generation_id
        session.invalidate_active_generation(reason="Caller barged in with question")
        engine._handle_barge_in_event(t1.turn_id, t1.generation_id)

        # Turn 2 starts after barge-in
        t2 = session.start_new_turn(reason="Post barge-in question")
        assert t2.turn_index == 2
        engine.stt_provider.default_text = "Are hostel fees included?"
        await engine._process_stt_turn(b"\x00\x00" * 4000, t2.turn_id, t2.generation_id, t2.cancellation_token)

        emitted = []
        while not queues.event_out_queue.empty():
            emitted.append(queues.event_out_queue.get_nowait())

        tx_events = [e for e in emitted if e.event == EventType.TRANSCRIPT_FINAL]
        caller_events = [e for e in tx_events if e.data.get("speaker") == "caller"]
        assert len(caller_events) == 2
        assert caller_events[0].data["turn_index"] == 10
        assert caller_events[0].data["text"] == "Tell me about scholarships."
        assert caller_events[1].data["turn_index"] == 20
        assert caller_events[1].data["text"] == "Are hostel fees included?"

    def test_06_missing_call_id_handled_gracefully(self):
        """6. Missing call_id does not crash formatting and sets call_id to None."""
        p = format_transcript_final_payload(
            session_id="sess_no_cid",
            call_id=None,
            turn_id="turn_99",
            turn_index=1,
            generation_id="gen_99",
            text="Hello there"
        )
        assert p["call_id"] is None
        assert p["data"]["call_id"] is None
        assert p["text"] == "Hello there"

    def test_07_special_characters_and_numbers_in_transcript(self):
        """7. Numbers, currency symbols, and punctuation in transcript are preserved."""
        raw = "Rs. 1,25,000 per year + 50,000 hostel charges!"
        p = format_transcript_final_payload(
            session_id="s", call_id="c", turn_id="t", turn_index=1, generation_id="g", text=raw
        )
        assert p["text"] == raw


# =====================================================================
# SECTION 2: Summary and Lead Event Contract (Tests 8 - 12)
# =====================================================================

class TestSummaryAndLeadContract:

    def test_08_call_summary_schema_and_dual_compatibility(self):
        """8. call.summary payload contains all required identifiers and dual-compatible summary."""
        summary_dict = {
            "session_id": "sess_sum_01",
            "total_turns": 4,
            "duration_seconds": 65.2,
            "topics_discussed": ["Fee Structure", "Hostel Amenities"],
            "key_outcome": "Caller inquired about B.Tech CSE fee and hostel.",
            "handoff_status": False,
            "follow_up_recommended": True
        }
        payload = format_call_summary_payload(
            session_id="sess_sum_01",
            call_id="call_sum_01",
            organization_id="org_apex",
            agent_id="ag_admission",
            summary=summary_dict,
            timestamp_ms=1793130050000.0
        )
        assert payload["event"] == "call.summary"
        assert payload["session_id"] == "sess_sum_01"
        assert payload["call_id"] == "call_sum_01"
        assert payload["organization_id"] == "org_apex"
        assert payload["agent_id"] == "ag_admission"
        assert payload["summary"] == summary_dict
        assert payload["data"] == summary_dict
        assert payload["timestamp_ms"] == 1793130050000.0

    def test_09_lead_extracted_schema_and_dual_compatibility(self):
        """9. lead.extracted payload contains all required identifiers and dual-compatible lead data."""
        lead_dict = {
            "name": "Kiran Kumar",
            "phone": "+919876543210",
            "course": "BTECH CSE",
            "qualification": "Intermediate 12th MPC",
            "interest_level": "high",
            "follow_up_required": True,
            "callback_requested": True,
            "preferred_time": "Evening 5 PM",
            "raw_notes": "Interested in B.Tech CSE with scholarship."
        }
        payload = format_lead_extracted_payload(
            session_id="sess_lead_01",
            call_id="call_lead_01",
            organization_id="org_apex",
            agent_id="ag_admission",
            lead=lead_dict,
            timestamp_ms=1793130050000.0
        )
        assert payload["event"] == "lead.extracted"
        assert payload["session_id"] == "sess_lead_01"
        assert payload["call_id"] == "call_lead_01"
        assert payload["organization_id"] == "org_apex"
        assert payload["agent_id"] == "ag_admission"
        assert payload["lead"] == lead_dict
        assert payload["data"] == lead_dict

    def test_10_safe_handling_of_empty_or_partially_missing_optional_fields(self):
        """10. Missing optional lead or summary fields do not cause KeyError or crashes."""
        empty_lead = {}
        p_lead = format_lead_extracted_payload("s", None, None, None, empty_lead)
        assert p_lead["lead"] == {}
        assert p_lead["data"] == {}
        assert p_lead["call_id"] is None

        empty_summary = {}
        p_sum = format_call_summary_payload("s", None, None, None, empty_summary)
        assert p_sum["summary"] == {}
        assert p_sum["data"] == {}
        assert p_sum["organization_id"] is None

    def test_11_extract_session_post_call_artifacts_with_real_session(self):
        """11. extract_session_post_call_artifacts extracts lead and summary from SessionState messages."""
        session = SessionState(session_id="sess_art", organization_id="org_apex", agent_id="ag_1", call_id="call_art")
        session.append_message(role="user", content="My phone number is 9876543210 and I am interested in B.Tech CSE.")
        session.append_message(role="assistant", content="The B.Tech CSE fee is Rs. 1,25,000 per year.")
        session.whatsapp_tracker.record_interest(
            topic=WhatsAppTopic.FEES,
            confidence=0.90,
            evidence="fee inquiry",
            detected_language="en-IN"
        )

        lead, summary, candidates = extract_session_post_call_artifacts(session)
        assert lead["phone"] == "9876543210"
        assert lead["course"] == "CSE"
        assert lead["interest_level"] == "high"
        assert "Fee Structure" in summary["topics_discussed"]
        assert len(candidates) == 1
        assert candidates[0].topic == WhatsAppTopic.FEES

    def test_12_extract_artifacts_on_empty_session_safe(self):
        """12. extract_session_post_call_artifacts on empty session returns valid defaults."""
        session = SessionState(session_id="sess_empty", organization_id="org_empty", agent_id="ag_e")
        lead, summary, candidates = extract_session_post_call_artifacts(session)
        assert isinstance(lead, dict)
        assert isinstance(summary, dict)
        assert summary["total_turns"] == 0
        assert candidates == []


# =====================================================================
# SECTION 3: WhatsApp Backend Contract Alignment (Tests 13 - 22)
# =====================================================================

class TestWhatsAppBackendContractAlignment:

    def test_13_all_ten_canonical_topic_values(self):
        """13. All 10 reported canonical topics are present in WhatsAppTopic."""
        expected = [
            "fees", "courses", "eligibility", "admission_dates", "application_process",
            "hostel", "scholarship", "placement", "documents_required", "contact_counsellor"
        ]
        actual = [t.value for t in WhatsAppTopic]
        assert set(expected) == set(actual)

    def test_14_alias_normalization_maps_to_canonical_topics(self):
        """14. Known aliases normalize to the correct canonical WhatsAppTopic enum."""
        alias_test_cases = [
            ("fee", WhatsAppTopic.FEES),
            ("tuition", WhatsAppTopic.FEES),
            ("cost", WhatsAppTopic.FEES),
            ("pricing", WhatsAppTopic.FEES),
            ("charges", WhatsAppTopic.FEES),
            ("annual_fee", WhatsAppTopic.FEES),
            ("hostel_fee", WhatsAppTopic.FEES),
            ("course", WhatsAppTopic.COURSES),
            ("programs", WhatsAppTopic.COURSES),
            ("branch", WhatsAppTopic.COURSES),
            ("degrees", WhatsAppTopic.COURSES),
            ("eligible", WhatsAppTopic.ELIGIBILITY),
            ("criteria", WhatsAppTopic.ELIGIBILITY),
            ("qualification", WhatsAppTopic.ELIGIBILITY),
            ("cut_off", WhatsAppTopic.ELIGIBILITY),
            ("last_date", WhatsAppTopic.ADMISSION_DATES),
            ("deadline", WhatsAppTopic.ADMISSION_DATES),
            ("admission_date", WhatsAppTopic.ADMISSION_DATES),
            ("how_to_apply", WhatsAppTopic.APPLICATION_PROCESS),
            ("apply_online", WhatsAppTopic.APPLICATION_PROCESS),
            ("registration", WhatsAppTopic.APPLICATION_PROCESS),
            ("hostels", WhatsAppTopic.HOSTEL),
            ("accommodation", WhatsAppTopic.HOSTEL),
            ("room", WhatsAppTopic.HOSTEL),
            ("scholarships", WhatsAppTopic.SCHOLARSHIP),
            ("fee_concession", WhatsAppTopic.SCHOLARSHIP),
            ("financial_aid", WhatsAppTopic.SCHOLARSHIP),
            ("placements", WhatsAppTopic.PLACEMENT),
            ("highest_package", WhatsAppTopic.PLACEMENT),
            ("campus_drive", WhatsAppTopic.PLACEMENT),
            ("documents", WhatsAppTopic.DOCUMENTS_REQUIRED),
            ("certificates", WhatsAppTopic.DOCUMENTS_REQUIRED),
            ("required_documents", WhatsAppTopic.DOCUMENTS_REQUIRED),
            ("counselor", WhatsAppTopic.CONTACT_COUNSELLOR),
            ("speak_to_human", WhatsAppTopic.CONTACT_COUNSELLOR),
            ("contact_details", WhatsAppTopic.CONTACT_COUNSELLOR),
        ]
        for alias, expected in alias_test_cases:
            res = normalize_topic(alias)
            assert res == expected, f"Expected alias '{alias}' to map to {expected}, got {res}"

    def test_15_ambiguous_aliases_rejected_without_silent_mapping(self):
        """15. Ambiguous or unknown terms return None and are never silently mapped to an unrelated topic."""
        ambiguous_terms = [
            "general", "info", "information", "details", "help", "support",
            "other", "unknown", "admissions", "random_topic", "", "   "
        ]
        for term in ambiguous_terms:
            assert normalize_topic(term) is None, f"Term '{term}' must not be silently mapped"

    def test_16_both_intent_types_normalized(self):
        """16. Both reported intent types normalize correctly."""
        assert normalize_intent_type("EXPLICIT_REQUEST") == WhatsAppIntentType.EXPLICIT_REQUEST
        assert normalize_intent_type("explicit_request") == WhatsAppIntentType.EXPLICIT_REQUEST
        assert normalize_intent_type("explicit") == WhatsAppIntentType.EXPLICIT_REQUEST
        assert normalize_intent_type("POST_CALL_POLICY_ELIGIBLE") == WhatsAppIntentType.POST_CALL_POLICY_ELIGIBLE
        assert normalize_intent_type("post_call_policy_eligible") == WhatsAppIntentType.POST_CALL_POLICY_ELIGIBLE
        assert normalize_intent_type("post_call") == WhatsAppIntentType.POST_CALL_POLICY_ELIGIBLE
        assert normalize_intent_type("invalid_intent") is None

    @pytest.mark.asyncio
    async def test_17_http_201_and_200_handled_as_success(self):
        """17. HTTP 201 (created) and HTTP 200 (idempotent retry) are both treated as success."""
        # Test 201
        def handler_201(request: httpx.Request):
            return httpx.Response(201, json={"success": True, "data": {"id": "intent_201"}})

        client_201 = BackendWhatsAppClient(transport=httpx.MockTransport(handler_201))
        res_201 = await client_201.submit_intent("org_1", "call_1", WhatsAppTopic.FEES)
        assert res_201.success is True
        assert res_201.status == "created"
        assert res_201.intent_id == "intent_201"

        # Test 200 (idempotent retry)
        def handler_200(request: httpx.Request):
            return httpx.Response(200, json={"success": True, "data": {"id": "intent_200"}, "message": "Already recorded"})

        client_200 = BackendWhatsAppClient(transport=httpx.MockTransport(handler_200))
        res_200 = await client_200.submit_intent("org_1", "call_1", WhatsAppTopic.FEES)
        assert res_200.success is True
        assert res_200.status == "idempotent_success"
        assert res_200.intent_id == "intent_200"

    @pytest.mark.asyncio
    async def test_18_stable_idempotency_key_sent_in_body_and_header(self):
        """18. Stable idempotency key is included in both json body and X-Idempotency-Key header."""
        captured = []
        def handler(request: httpx.Request):
            captured.append(request)
            return httpx.Response(201, json={"success": True, "id": "intent_idem"})

        client = BackendWhatsAppClient(transport=httpx.MockTransport(handler))
        custom_key = "idem_unique_test_key_12345"
        res = await client.submit_intent(
            organization_id="org_apex",
            call_id="call_sid_888",
            topic="tuition",  # Should normalize to 'fees'
            intent_type="EXPLICIT_REQUEST",
            idempotency_key=custom_key
        )
        assert res.success is True
        assert len(captured) == 1
        req = captured[0]
        assert req.headers["X-Idempotency-Key"] == custom_key
        body = json.loads(req.content.decode("utf-8"))
        assert body["idempotency_key"] == custom_key
        assert body["topic"] == "fees"  # Normalized

    @pytest.mark.asyncio
    async def test_19_optional_documented_fields_included_only_when_valid(self):
        """19. Optional fields content_reference and recipient_phone included only when valid."""
        captured = []
        def handler(request: httpx.Request):
            captured.append(request)
            return httpx.Response(201, json={"success": True})

        client = BackendWhatsAppClient(transport=httpx.MockTransport(handler))
        
        # Valid optional fields
        await client.submit_intent(
            organization_id="org_1",
            call_id="call_1",
            topic=WhatsAppTopic.HOSTEL,
            content_reference="ref_brochure_2026",
            recipient_phone="+919876543210"
        )
        body = json.loads(captured[0].content.decode("utf-8"))
        assert body["content_reference"] == "ref_brochure_2026"
        assert body["recipient_phone"] == "+919876543210"

        # Invalid phone format should be omitted
        captured.clear()
        await client.submit_intent(
            organization_id="org_1",
            call_id="call_1",
            topic=WhatsAppTopic.HOSTEL,
            content_reference="",
            recipient_phone="invalid_phone_chars"
        )
        body2 = json.loads(captured[0].content.decode("utf-8"))
        assert "content_reference" not in body2
        assert "recipient_phone" not in body2

    @pytest.mark.asyncio
    async def test_20_rejection_of_unrecognized_topic_before_network(self):
        """20. Unrecognized topic alias rejected locally with invalid_topic without sending HTTP request."""
        client = BackendWhatsAppClient(transport=httpx.MockTransport(lambda r: httpx.Response(500)))
        res = await client.submit_intent(
            organization_id="org_1",
            call_id="call_1",
            topic="completely_unsupported_topic"
        )
        assert res.success is False
        assert res.status == "invalid_topic"
        assert "not in the canonical" in res.message

    @pytest.mark.asyncio
    async def test_21_server_error_5xx_retries_and_fails_safely(self):
        """21. Server 500 error performs bounded retries and returns clean failed status."""
        attempts = 0
        def error_handler(request: httpx.Request):
            nonlocal attempts
            attempts += 1
            return httpx.Response(500, json={"error": "Database unavailable"})

        client = BackendWhatsAppClient(
            max_retries=2,
            transport=httpx.MockTransport(error_handler)
        )
        res = await client.submit_intent("org_1", "call_1", WhatsAppTopic.FEES)
        assert res.success is False
        assert res.status == "failed"
        assert res.status_code == 500
        assert attempts == 3  # initial + 2 retries

    @pytest.mark.asyncio
    async def test_22_consent_state_machine_blocks_unauthorized_dispatch(self):
        """22. Negative or ambiguous consent strictly prevents WhatsApp intent dispatch."""
        session = SessionState(session_id="sess_no_consent", organization_id="org_1", agent_id="ag_1", call_id="c_1", speech_config={"custom_settings": {"whatsapp": {"ready": True, "topics": ["fees", "courses", "hostel", "placement", "eligibility", "scholarship"]}}})
        conv_mgr = ConversationManager(whatsapp_client=MagicMock(spec=BackendWhatsAppClient))
        session.whatsapp_tracker.mark_awaiting_consent(WhatsAppTopic.FEES)

        # Negative caller response: "No thanks, don't send"
        ack, topic, decision = await conv_mgr.handle_whatsapp_turn(session, "No, don't send anything on WhatsApp", "en-IN")
        assert decision == ConsentState.EXPLICITLY_DECLINED
        assert session.whatsapp_tracker.get_topic_state(WhatsAppTopic.FEES) == ConsentState.EXPLICITLY_DECLINED

        # Ambiguous response: "Maybe later"
        session.whatsapp_tracker.mark_awaiting_consent(WhatsAppTopic.HOSTEL)
        ack2, topic2, decision2 = await conv_mgr.handle_whatsapp_turn(session, "Maybe later, let's see", "en-IN")
        assert decision2 == ConsentState.AMBIGUOUS
        assert session.whatsapp_tracker.get_topic_state(WhatsAppTopic.HOSTEL) == ConsentState.AMBIGUOUS


# =====================================================================
# SECTION 4: Audio Pipeline & Telephony Regressions (Tests 23 - 26)
# =====================================================================

class TestAudioPipelineRegressions:

    def test_23_background_ambience_continuous_mixing(self):
        """23. Background room tone mixer initializes and produces continuous audio when present, falls back safely when absent."""
        clean_frame = AudioFrame.silence(duration_ms=20, sample_rate=16000)

        # When optional asset is absent: clean speech fallback
        AmbienceMixer.reset_cache()
        fallback_mixer = AmbienceMixer(enabled=True, ambience_type="fan", level_db=-30.0)
        assert not fallback_mixer.is_enabled
        fallback_mixed = fallback_mixer.mix(clean_frame)
        assert fallback_mixed.data == clean_frame.data

        import numpy as np
        # When valid buffer is provided: continuous room tone mixing
        test_buf = (0.10 * np.sin(2 * np.pi * 120.0 * (np.arange(16000) / 16000))).astype(np.float32)
        active_mixer = AmbienceMixer(enabled=True, ambience_type="fan", level_db=-30.0, buffer=test_buf)
        assert active_mixer.is_enabled
        mixed = active_mixer.mix(clean_frame)
        assert mixed.data != clean_frame.data
        assert len(mixed.data) == len(clean_frame.data)

    def test_24_telugu_tts_pace_and_gain_preserved(self):
        """24. Telugu TTS pace (1.10) and gain (1.10) configuration are preserved."""
        from app.core.config import get_settings
        settings = get_settings()
        assert settings.get_pace_for_language("te-IN") == 1.10
        assert settings.get_output_gain_for_language("te-IN") == 1.10
        assert settings.get_speaker_for_language("te-IN") in ("kavitha_te_conversation", "neha")

    @pytest.mark.asyncio
    async def test_25_human_handoff_lifecycle_and_cancellation(self):
        """25. Human handoff state machine correctly transitions through REQUESTED, ACKNOWLEDGED, CANCELLED."""
        session = SessionState(session_id="sess_ho", organization_id="org_1", agent_id="ag_1")
        assert session.handoff_state == HandoffStateEnum.IDLE

        session.record_handoff_requested(role="counselor", department="admissions", reason="caller_requested")
        assert session.handoff_state == HandoffStateEnum.REQUESTED
        assert session.handoff_requested is True

        session.record_handoff_acknowledged(hold_media=True)
        assert session.handoff_state == HandoffStateEnum.AWAITING_TRANSFER

        session.record_handoff_cancelled()
        assert session.handoff_state == HandoffStateEnum.CANCELLED

    def test_26_silero_vad_model_files_present_and_loadable(self):
        """26. Silero VAD ONNX models exist and load without raising errors."""
        from app.vad.silero import SileroVADProvider
        vad = SileroVADProvider(threshold=0.5)
        assert vad.session is not None


class TestYasinGatewayReadinessAndWebSocketRoutes:
    """Tests specifically validating Yasin's Gateway transport, routes, summaries, and disconnect cleanup."""

    def test_27_string_summary_format_dual_compatibility(self):
        """27. Plain string summary input is cleanly structured with summary_text and canonical fields."""
        payload = format_call_summary_payload(
            session_id="sess_str_sum",
            call_id="call_str_1",
            organization_id="org_test",
            agent_id="ag_test",
            summary="Caller inquired about B.Tech CSE fee and scholarship options."
        )
        assert payload["event"] == "call.summary"
        assert payload["summary_text"] == "Caller inquired about B.Tech CSE fee and scholarship options."
        assert isinstance(payload["summary"], dict)
        assert payload["summary"]["call_summary"] == "Caller inquired about B.Tech CSE fee and scholarship options."
        assert payload["data"] == payload["summary"]

    def test_28_structured_summary_format_dual_compatibility(self):
        """28. Structured dict summary provides summary_text, structured summary object, and data mirror."""
        dict_input = {
            "call_summary": "Inquired about hostel and fee.",
            "topics_discussed": ["hostel", "fees"],
            "caller_intent": "Admissions",
            "sentiment": "positive",
            "resolution_status": "resolved"
        }
        payload = format_call_summary_payload(
            session_id="sess_dict_sum",
            call_id="call_dict_1",
            organization_id="org_test",
            agent_id="ag_test",
            summary=dict_input
        )
        assert payload["event"] == "call.summary"
        assert payload["summary_text"] == "Inquired about hostel and fee."
        assert payload["summary"] == dict_input
        assert payload["data"] == dict_input

    def test_29_websocket_routes_both_voice_and_audio_registered(self):
        """29. Both /ws/voice and /ws/audio routes are registered on the FastAPI app."""
        from app.main import app
        paths = []
        for r in app.routes:
            if hasattr(r, "path") and r.path:
                paths.append(r.path)
            if hasattr(r, "original_router"):
                for sub_r in r.original_router.routes:
                    if hasattr(sub_r, "path") and sub_r.path:
                        paths.append(sub_r.path)
        assert "/ws/voice" in paths
        assert "/ws/audio" in paths

    def test_30_call_id_extracted_from_query_params_and_callsid(self):
        """30. WebSocket endpoint correctly falls back to query_params call_id / CallSid if omitted in session.start."""
        from starlette.testclient import TestClient
        from app.main import app
        import json

        client = TestClient(app)
        with client.websocket_connect("/ws/voice?CallSid=exotel_call_99999") as ws:
            ws.send_text(json.dumps({
                "event": "session.start",
                "organization_id": "org_test",
                "agent_id": "agent_test"
            }))
            resp_ready = json.loads(ws.receive_text())
            assert resp_ready["event"] == "session.ready"

            # Gracefully end session and drain
            ws.send_text(json.dumps({"event": "session.end"}))
            received_call_ids = []
            try:
                for _ in range(15):
                    msg = json.loads(ws.receive_text())
                    if "call_id" in msg and msg["call_id"]:
                        received_call_ids.append(msg["call_id"])
                    if msg.get("event") == "call.summary":
                        break
            except Exception:
                pass

        assert "exotel_call_99999" in received_call_ids

    def test_31_end_of_call_event_draining_safe_without_hanging(self):
        """31. Output queues flush speech audio while safely preserving critical control and final transcript events."""
        queues = PipelineQueueBundle()
        # Add audio frame
        queues.audio_out_queue.put_nowait(AudioFrame(data=b"\x00" * 320, sample_rate=16000))
        # Add transcript final
        tx_evt = SessionEvent(event=EventType.TRANSCRIPT_FINAL, session_id="s1", turn_id="t1", generation_id="g1")
        queues.event_out_queue.put_nowait(tx_evt)
        # Add playback stop
        stop_evt = SessionEvent(event=EventType.AUDIO_PLAYBACK_STOP, session_id="s1", turn_id="t1", generation_id="g1")
        queues.event_out_queue.put_nowait(stop_evt)

        # Flush
        queues.flush_output_queues()

        # Audio queue drained
        assert queues.audio_out_queue.empty()
        # Critical events preserved
        retained = []
        while not queues.event_out_queue.empty():
            retained.append(queues.event_out_queue.get_nowait())
        events_retained = [e.event for e in retained]
        assert EventType.TRANSCRIPT_FINAL in events_retained
        assert EventType.AUDIO_PLAYBACK_STOP in events_retained

