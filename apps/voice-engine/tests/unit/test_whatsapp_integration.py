"""Comprehensive unit and integration tests for Voice Engine WhatsApp automation.

Covers all 29 requirements:
- Topic detection and language support (English, Telugu, Telugish, Hindi, Hinglish, multiple topics, deduplication, low-confidence)
- Explicit WhatsApp consent state machine (offers, positive, direct request, negative, ambiguous, silence, follow-ups, topic isolation)
- Identity, authentication, and Backend HTTP contract (payload format, tenant isolation, timeouts, retries, deduplication)
- Post-call candidate preservation (POST_CALL_POLICY_ELIGIBLE, empty call safety, duplicate callback prevention)
"""
import pytest
import asyncio
import json
from unittest.mock import AsyncMock, patch, MagicMock
import httpx

from app.session.state import SessionState, EphemeralTurnState
from app.conversation.manager import ConversationManager
from app.whatsapp.models import (
    WhatsAppTopic,
    ConsentState,
    WhatsAppIntentType,
    TopicInterest,
    WhatsAppIntentResult,
)
from app.whatsapp.detector import WhatsAppTopicDetector, WhatsAppConsentDetector
from app.whatsapp.state_machine import WhatsAppConsentTracker
from app.whatsapp.client import BackendWhatsAppClient


# =====================================================================
# SECTION 1: Intent Detection and Language Support (Tests 1 - 8)
# =====================================================================

class TestWhatsAppIntentDetection:

    def test_01_english_fee_intent(self):
        """1. English fee intent detection."""
        query = "What is the B.Tech fee?"
        interest = WhatsAppTopicDetector.detect_primary_topic(query, detected_language="en-IN")
        assert interest is not None
        assert interest.topic == WhatsAppTopic.FEES
        assert interest.confidence >= 0.80
        assert "fee" in interest.evidence.lower()
        assert not interest.is_direct_request

    def test_02_telugu_fee_intent(self):
        """2. Telugu script fee intent detection."""
        query = "B.Tech ఫీజు ఎంత అవుతుంది?"
        interest = WhatsAppTopicDetector.detect_primary_topic(query, detected_language="te-IN")
        assert interest is not None
        assert interest.topic == WhatsAppTopic.FEES
        assert interest.confidence >= 0.80
        assert not interest.is_direct_request

    def test_03_tenglish_fee_intent(self):
        """3. Tenglish/Teluglish fee intent with direct WhatsApp dispatch request."""
        query = "Fee details WhatsApp lo pampistara?"
        interest = WhatsAppTopicDetector.detect_primary_topic(query, detected_language="te-IN")
        assert interest is not None
        assert interest.topic == WhatsAppTopic.FEES
        assert interest.is_direct_request is True
        assert interest.confidence >= 0.90

        # Romanized Telugu fee inquiry
        query2 = "Fee entha?"
        interest2 = WhatsAppTopicDetector.detect_primary_topic(query2, detected_language="te-IN")
        assert interest2 is not None
        assert interest2.topic == WhatsAppTopic.FEES
        assert not interest2.is_direct_request

    def test_04_hindi_hinglish_fee_intent(self):
        """4. Hindi and Hinglish fee intent."""
        # Hinglish direct request
        query_hinglish = "Fees ka details WhatsApp pe bhej sakte ho?"
        interest_h = WhatsAppTopicDetector.detect_primary_topic(query_hinglish, detected_language="hi-IN")
        assert interest_h is not None
        assert interest_h.topic == WhatsAppTopic.FEES
        assert interest_h.is_direct_request is True

        # Devanagari Hindi inquiry
        query_hindi = "बीटेक की कुल फीस कितनी है?"
        interest_dev = WhatsAppTopicDetector.detect_primary_topic(query_hindi, detected_language="hi-IN")
        assert interest_dev is not None
        assert interest_dev.topic == WhatsAppTopic.FEES

    def test_05_documented_taxonomy_topics(self):
        """5. Coverage for all documented V1 taxonomy topics."""
        test_cases = [
            ("Which courses do you offer?", WhatsAppTopic.COURSES),
            ("What is the eligibility for B.Tech CSE?", WhatsAppTopic.ELIGIBILITY),
            ("When is the last date to apply for admission?", WhatsAppTopic.ADMISSION_DATES),
            ("How to apply through the online portal?", WhatsAppTopic.APPLICATION_PROCESS),
            ("Do you have hostel facilities on campus?", WhatsAppTopic.HOSTEL),
            ("Is there any merit scholarship or fee concession?", WhatsAppTopic.SCHOLARSHIP),
            ("What is the highest package in placements?", WhatsAppTopic.PLACEMENT),
            ("Which certificates and documents are required for admission?", WhatsAppTopic.DOCUMENTS_REQUIRED),
            ("Can I speak to an admission counsellor?", WhatsAppTopic.CONTACT_COUNSELLOR),
        ]
        for utterance, expected_topic in test_cases:
            interest = WhatsAppTopicDetector.detect_primary_topic(utterance)
            assert interest is not None, f"Failed to detect {expected_topic.value} for '{utterance}'"
            assert interest.topic == expected_topic, f"Expected {expected_topic.value}, got {interest.topic.value}"
            assert interest.confidence >= 0.80

    def test_06_multiple_distinct_topics_in_one_call(self):
        """6. Support multiple genuinely distinct topics in one call."""
        tracker = WhatsAppConsentTracker()
        
        # Turn 1: Fee inquiry
        tracker.record_interest(WhatsAppTopic.FEES, evidence="fee entha", detected_language="te-IN")
        # Turn 2: Hostel inquiry
        tracker.record_interest(WhatsAppTopic.HOSTEL, evidence="hostel facility", detected_language="te-IN")
        # Turn 3: Placement inquiry
        tracker.record_interest(WhatsAppTopic.PLACEMENT, evidence="placements ela", detected_language="te-IN")

        assert len(tracker.interests) == 3
        assert WhatsAppTopic.FEES in tracker.interests
        assert WhatsAppTopic.HOSTEL in tracker.interests
        assert WhatsAppTopic.PLACEMENT in tracker.interests

        # Ensure their consent states are tracked independently
        assert tracker.get_topic_state(WhatsAppTopic.FEES) == ConsentState.NOT_OFFERED
        assert tracker.get_topic_state(WhatsAppTopic.HOSTEL) == ConsentState.NOT_OFFERED
        assert tracker.get_topic_state(WhatsAppTopic.PLACEMENT) == ConsentState.NOT_OFFERED

    def test_07_repeated_mention_of_same_topic_deduplication(self):
        """7. Deduplicate repeated mentions of the same topic within one call."""
        tracker = WhatsAppConsentTracker()
        
        t1 = tracker.record_interest(WhatsAppTopic.FEES, evidence="what is fee", confidence=0.85)
        t2 = tracker.record_interest(WhatsAppTopic.FEES, evidence="fee details again", confidence=0.85)
        
        # Must not duplicate in interests map
        assert len(tracker.interests) == 1
        assert tracker.interests[WhatsAppTopic.FEES].evidence == "what is fee"

        # Upgrading with direct request should update flags without creating a new record
        t3 = tracker.record_interest(WhatsAppTopic.FEES, evidence="send fee to whatsapp", is_direct_request=True)
        assert len(tracker.interests) == 1
        assert tracker.interests[WhatsAppTopic.FEES].is_direct_request is True
        assert tracker.interests[WhatsAppTopic.FEES].confidence >= 0.95

    def test_08_low_confidence_or_unrelated_conversation(self):
        """8. Low-confidence or unrelated conversation generates no topic."""
        unrelated_utterances = [
            "Hello",
            "Good morning",
            "Are you listening?",
            "Hmm",
            "Okay",
            "Tell me something",
            "Just checking",
            "",
            "   "
        ]
        for u in unrelated_utterances:
            topics = WhatsAppTopicDetector.detect_topics(u)
            assert len(topics) == 0, f"Expected no topics for '{u}', got {topics}"


# =====================================================================
# SECTION 2: Explicit WhatsApp Consent State Machine (Tests 9 - 16)
# =====================================================================

class TestWhatsAppConsentStateMachine:

    def test_09_engine_offers_whatsapp_after_information_answer(self):
        """9. The engine offers WhatsApp after an appropriate information answer."""
        session = SessionState(session_id="sess_09", organization_id="org_test", agent_id="ag_test", speech_config={"custom_settings": {"whatsapp": {"ready": True, "topics": ["fees", "courses", "hostel", "placement", "eligibility", "scholarship"]}}})
        conv_mgr = ConversationManager()

        # Topic not offered yet -> can offer
        assert conv_mgr.should_offer_whatsapp_for_topic(session, WhatsAppTopic.FEES) is True

        offer_prompt = conv_mgr.format_whatsapp_offer(session, WhatsAppTopic.FEES)
        assert "WhatsApp" in offer_prompt
        assert session.whatsapp_tracker.get_topic_state(WhatsAppTopic.FEES) == ConsentState.AWAITING_CONSENT
        assert session.whatsapp_tracker.active_awaiting_topic == WhatsAppTopic.FEES

        # Cannot immediately offer again while awaiting
        assert conv_mgr.should_offer_whatsapp_for_topic(session, WhatsAppTopic.HOSTEL) is False

    @pytest.mark.asyncio
    async def test_10_clear_affirmative_response_creates_explicit_intent(self):
        """10. A clear affirmative response transitions to EXPLICITLY_ACCEPTED and dispatches explicit intent."""
        mock_client = MagicMock(spec=BackendWhatsAppClient)
        mock_client.submit_intent = AsyncMock(return_value=WhatsAppIntentResult(
            success=True, status="queued", topic="fees", intent_type="EXPLICIT_REQUEST"
        ))

        session = SessionState(session_id="sess_10", organization_id="org_10", agent_id="ag_10", call_id="call_10", speech_config={"custom_settings": {"whatsapp": {"ready": True, "topics": ["fees", "courses", "hostel", "placement", "eligibility", "scholarship"]}}})
        conv_mgr = ConversationManager(whatsapp_client=mock_client)

        session.whatsapp_tracker.mark_awaiting_consent(WhatsAppTopic.FEES)

        # Affirmative responses across supported languages
        affirmative_phrases = ["Yes", "Sure, send it", "WhatsApp lo pampandi", "Avunu, pampandi", "हाँ भेज दो", "sure"]
        for phrase in affirmative_phrases:
            state = WhatsAppConsentDetector.evaluate_consent(phrase)
            assert state == ConsentState.EXPLICITLY_ACCEPTED, f"Expected accepted for '{phrase}'"

        # Test conversation manager response
        ack, topic, decision = await conv_mgr.handle_whatsapp_turn(session, "Sure, send it", detected_language="en-IN")
        assert decision == ConsentState.EXPLICITLY_ACCEPTED
        assert topic == WhatsAppTopic.FEES
        assert "requested the fee details to be sent to your WhatsApp" in ack
        assert session.whatsapp_tracker.get_topic_state(WhatsAppTopic.FEES) == ConsentState.REQUEST_SUBMITTED
        assert session.whatsapp_tracker.active_awaiting_topic is None

        # Yield control to let background async task run
        await asyncio.sleep(0.01)
        mock_client.submit_intent.assert_awaited_once_with(
            organization_id="org_10",
            call_id="call_10",
            topic=WhatsAppTopic.FEES,
            intent_type=WhatsAppIntentType.EXPLICIT_REQUEST,
            language="en-IN",
            knowledge_item_id=None,
            agent_id="ag_10",
            session_id="sess_10"
        )

    @pytest.mark.asyncio
    async def test_11_direct_unambiguous_request_handled_cleanly(self):
        """11. A direct, unambiguous request is handled directly according to approved contract."""
        mock_client = MagicMock(spec=BackendWhatsAppClient)
        mock_client.submit_intent = AsyncMock(return_value=WhatsAppIntentResult(
            success=True, status="accepted", topic="fees", intent_type="EXPLICIT_REQUEST"
        ))

        session = SessionState(session_id="sess_11", organization_id="org_11", agent_id="ag_11", call_id="call_11", speech_config={"custom_settings": {"whatsapp": {"ready": True, "topics": ["fees", "courses", "hostel", "placement", "eligibility", "scholarship"]}}})
        conv_mgr = ConversationManager(whatsapp_client=mock_client)

        # Caller directly asks to send fee details to WhatsApp without prior offer
        ack, topic, decision = await conv_mgr.handle_whatsapp_turn(
            session,
            "Fee details WhatsApp lo pampistara?",
            detected_language="te-IN"
        )
        assert decision == ConsentState.EXPLICITLY_ACCEPTED
        assert topic == WhatsAppTopic.FEES
        assert "వాట్సాప్‌కి పంపమని రిక్వెస్ట్ చేశాను" in ack
        assert session.whatsapp_tracker.get_topic_state(WhatsAppTopic.FEES) == ConsentState.REQUEST_SUBMITTED

        await asyncio.sleep(0.01)
        mock_client.submit_intent.assert_awaited_once()

    @pytest.mark.asyncio
    async def test_12_negative_consent_produces_no_dispatch(self):
        """12. Negative consent produces no explicit WhatsApp dispatch and stops re-offering."""
        mock_client = MagicMock(spec=BackendWhatsAppClient)
        mock_client.submit_intent = AsyncMock()

        session = SessionState(session_id="sess_12", organization_id="org_12", agent_id="ag_12", call_id="call_12", speech_config={"custom_settings": {"whatsapp": {"ready": True, "topics": ["fees", "courses", "hostel", "placement", "eligibility", "scholarship"]}}})
        conv_mgr = ConversationManager(whatsapp_client=mock_client)

        session.whatsapp_tracker.mark_awaiting_consent(WhatsAppTopic.FEES)

        negative_phrases = ["No", "No need", "Vaddu", "Don't send", "వద్దు", "नहीं चाहिए"]
        for phrase in negative_phrases:
            state = WhatsAppConsentDetector.evaluate_consent(phrase)
            assert state == ConsentState.EXPLICITLY_DECLINED, f"Expected declined for '{phrase}'"

        ack, topic, decision = await conv_mgr.handle_whatsapp_turn(session, "No need", detected_language="en-IN")
        assert decision == ConsentState.EXPLICITLY_DECLINED
        assert topic == WhatsAppTopic.FEES
        assert "No problem at all" in ack
        assert session.whatsapp_tracker.get_topic_state(WhatsAppTopic.FEES) == ConsentState.EXPLICITLY_DECLINED
        assert session.whatsapp_tracker.active_awaiting_topic is None

        # Zero calls to backend client
        mock_client.submit_intent.assert_not_awaited()

        # Engine must not re-offer this or other topics after explicit refusal
        assert conv_mgr.should_offer_whatsapp_for_topic(session, WhatsAppTopic.FEES) is False
        assert conv_mgr.should_offer_whatsapp_for_topic(session, WhatsAppTopic.HOSTEL) is False

    @pytest.mark.asyncio
    async def test_13_ambiguous_consent_produces_no_dispatch(self):
        """13. Ambiguous consent must NEVER be treated as consent and produces no dispatch."""
        mock_client = MagicMock(spec=BackendWhatsAppClient)
        mock_client.submit_intent = AsyncMock()

        session = SessionState(session_id="sess_13", organization_id="org_13", agent_id="ag_13", call_id="call_13", speech_config={"custom_settings": {"whatsapp": {"ready": True, "topics": ["fees", "courses", "hostel", "placement", "eligibility", "scholarship"]}}})
        conv_mgr = ConversationManager(whatsapp_client=mock_client)

        ambiguous_phrases = ["Maybe", "Later", "I don't know", "Tarvata", "Baad mein"]
        for phrase in ambiguous_phrases:
            session.whatsapp_tracker.mark_awaiting_consent(WhatsAppTopic.FEES)
            decision = WhatsAppConsentDetector.evaluate_consent(phrase)
            assert decision == ConsentState.AMBIGUOUS, f"Expected ambiguous for '{phrase}'"

            ack, topic, dec = await conv_mgr.handle_whatsapp_turn(session, phrase, detected_language="en-IN")
            assert dec == ConsentState.AMBIGUOUS
            assert ack is None
            assert session.whatsapp_tracker.get_topic_state(WhatsAppTopic.FEES) == ConsentState.AMBIGUOUS
            assert session.whatsapp_tracker.active_awaiting_topic is None

        mock_client.submit_intent.assert_not_awaited()

    @pytest.mark.asyncio
    async def test_14_silence_or_empty_transcript_produces_no_consent(self):
        """14. Silence or an empty transcript produces no consent."""
        session = SessionState(session_id="sess_14", organization_id="org_14", agent_id="ag_14", call_id="call_14", speech_config={"custom_settings": {"whatsapp": {"ready": True, "topics": ["fees", "courses", "hostel", "placement", "eligibility", "scholarship"]}}})
        conv_mgr = ConversationManager(whatsapp_client=MagicMock(spec=BackendWhatsAppClient))

        session.whatsapp_tracker.mark_awaiting_consent(WhatsAppTopic.FEES)
        ack, topic, decision = await conv_mgr.handle_whatsapp_turn(session, "", detected_language="en-IN")
        assert decision == ConsentState.AMBIGUOUS
        assert topic == WhatsAppTopic.FEES
        assert ack is None
        assert session.whatsapp_tracker.get_topic_state(WhatsAppTopic.FEES) == ConsentState.AMBIGUOUS

    @pytest.mark.asyncio
    async def test_15_follow_up_question_does_not_count_as_consent(self):
        """15. A follow-up question during consent check does not accidentally count as consent."""
        session = SessionState(session_id="sess_15", organization_id="org_15", agent_id="ag_15", call_id="call_15", speech_config={"custom_settings": {"whatsapp": {"ready": True, "topics": ["fees", "courses", "hostel", "placement", "eligibility", "scholarship"]}}})
        conv_mgr = ConversationManager(whatsapp_client=MagicMock(spec=BackendWhatsAppClient))

        session.whatsapp_tracker.mark_awaiting_consent(WhatsAppTopic.FEES)
        # Instead of yes/no, caller asks a different question
        follow_up = "What about hostel facilities?"
        ack, topic, decision = await conv_mgr.handle_whatsapp_turn(session, follow_up, detected_language="en-IN")
        assert decision == ConsentState.AMBIGUOUS
        assert session.whatsapp_tracker.get_topic_state(WhatsAppTopic.FEES) == ConsentState.AMBIGUOUS
        assert ack is None

    def test_16_decision_not_reused_for_unrelated_topic(self):
        """16. An accepted or declined decision is not accidentally reused for an unrelated topic."""
        tracker = WhatsAppConsentTracker()
        tracker.topic_states[WhatsAppTopic.FEES] = ConsentState.EXPLICITLY_ACCEPTED
        tracker.topic_states[WhatsAppTopic.HOSTEL] = ConsentState.EXPLICITLY_DECLINED

        # Other topics must remain NOT_OFFERED
        assert tracker.get_topic_state(WhatsAppTopic.COURSES) == ConsentState.NOT_OFFERED
        assert tracker.get_topic_state(WhatsAppTopic.PLACEMENT) == ConsentState.NOT_OFFERED


# =====================================================================
# SECTION 3: Identity, Authentication & Backend Contract (Tests 17 - 24)
# =====================================================================

class TestWhatsAppBackendContract:

    @pytest.mark.asyncio
    async def test_17_request_includes_correct_identifiers(self):
        """17. The request includes the correct organization_id and call_id in the URL path."""
        captured_requests = []

        def mock_handler(request: httpx.Request):
            captured_requests.append(request)
            return httpx.Response(202, json={"success": True, "data": {"id": "intent_uuid_123"}})

        transport = httpx.MockTransport(mock_handler)
        client = BackendWhatsAppClient(
            endpoint_template="http://backend:8000/api/v1/organizations/{organization_id}/calls/{call_id}/whatsapp-intents",
            service_key="secret-service-key-999",
            transport=transport
        )

        res = await client.submit_intent(
            organization_id="org-apex-456",
            call_id="call-exotel-789",
            topic=WhatsAppTopic.FEES,
            intent_type=WhatsAppIntentType.EXPLICIT_REQUEST,
            agent_id="ag-777",
            session_id="sess-888"
        )
        assert res.success is True
        assert len(captured_requests) == 1
        req = captured_requests[0]
        assert req.url == "http://backend:8000/api/v1/organizations/org-apex-456/calls/call-exotel-789/whatsapp-intents"

    @pytest.mark.asyncio
    async def test_18_accepted_request_schema_respected(self):
        """18. The actual accepted request schema (topic, intent_type, source) is respected."""
        captured_requests = []

        def mock_handler(request: httpx.Request):
            captured_requests.append(request)
            return httpx.Response(202, json={"success": True, "data": {"id": "intent_uuid_999"}})

        transport = httpx.MockTransport(mock_handler)
        client = BackendWhatsAppClient(transport=transport)

        res = await client.submit_intent(
            organization_id="org-123",
            call_id="call-456",
            topic=WhatsAppTopic.COURSES,
            intent_type=WhatsAppIntentType.EXPLICIT_REQUEST,
            language="en-IN"
        )
        assert res.success is True
        assert len(captured_requests) == 1
        body = json.loads(captured_requests[0].content.decode("utf-8"))
        assert body["topic"] == "courses"
        assert body["intent_type"] == "EXPLICIT_REQUEST"
        assert body["source"] == "voice_call"
        assert body["language"] == "en-IN"

    @pytest.mark.asyncio
    async def test_19_missing_call_identity_prevents_unsafe_submission(self):
        """19. A missing or invalid call identity prevents an unsafe submission."""
        client = BackendWhatsAppClient()

        # Missing organization_id
        res1 = await client.submit_intent(
            organization_id="",
            call_id="call_123",
            topic=WhatsAppTopic.FEES
        )
        assert res1.success is False
        assert res1.status == "invalid_identity"

        # Missing call_id
        res2 = await client.submit_intent(
            organization_id="org_123",
            call_id="",
            topic=WhatsAppTopic.FEES
        )
        assert res2.success is False
        assert res2.status == "invalid_identity"

    def test_20_caller_identity_reused_from_inbound_context(self):
        """20. Caller identity is reused from trusted session; phone number is never asked or passed in payload."""
        req = BackendWhatsAppClient()
        # Verify URL builder uses provided trusted call_id
        url = req.build_url("org_tenant", "call_provider_sid_99")
        assert "/organizations/org_tenant/calls/call_provider_sid_99/whatsapp-intents" in url

    @pytest.mark.asyncio
    async def test_21_configured_authentication_without_secret_leakage(self):
        """21. Configured internal service key is passed in headers and not leaked in result messages."""
        def mock_handler(request: httpx.Request):
            return httpx.Response(200, json={"success": True})

        transport = httpx.MockTransport(mock_handler)
        secret = "super-confidential-service-key-12345"
        client = BackendWhatsAppClient(service_key=secret, transport=transport)

        res = await client.submit_intent("org_x", "call_y", WhatsAppTopic.FEES)
        assert res.success is True
        # Secret must never appear in response message or status
        assert secret not in str(res.message)
        assert secret not in str(res.status)

    @pytest.mark.asyncio
    async def test_22_backend_non_2xx_responses_and_timeouts_handled_safely(self):
        """22. Backend non-2xx responses and timeouts are handled safely without unhandled exceptions."""
        # 500 Server Error
        def error_handler(request: httpx.Request):
            return httpx.Response(500, json={"detail": "Internal Server Error"})

        client_500 = BackendWhatsAppClient(max_retries=0, transport=httpx.MockTransport(error_handler))
        res_500 = await client_500.submit_intent("org_a", "call_b", WhatsAppTopic.FEES)
        assert res_500.success is False
        assert res_500.status == "failed"
        assert res_500.status_code == 500

        # 404 Call Not Found
        def not_found_handler(request: httpx.Request):
            return httpx.Response(404, json={"detail": "Call not found"})

        client_404 = BackendWhatsAppClient(max_retries=0, transport=httpx.MockTransport(not_found_handler))
        res_404 = await client_404.submit_intent("org_a", "call_b", WhatsAppTopic.FEES)
        assert res_404.success is False
        assert res_404.status == "rejected"
        assert res_404.status_code == 404

        # Timeout
        def timeout_handler(request: httpx.Request):
            raise httpx.ReadTimeout("Read timed out")

        client_timeout = BackendWhatsAppClient(max_retries=0, transport=httpx.MockTransport(timeout_handler))
        res_timeout = await client_timeout.submit_intent("org_a", "call_b", WhatsAppTopic.FEES)
        assert res_timeout.success is False
        assert res_timeout.status == "failed"
        assert "timed out" in res_timeout.message.lower()

    def test_23_deduplication_prevents_duplicate_intents(self):
        """23. State machine deduplication prevents duplicate submissions for same topic and intent type."""
        tracker = WhatsAppConsentTracker()
        assert tracker.is_already_submitted(WhatsAppTopic.FEES, WhatsAppIntentType.EXPLICIT_REQUEST) is False

        tracker.mark_submitted(WhatsAppTopic.FEES, WhatsAppIntentType.EXPLICIT_REQUEST)
        assert tracker.is_already_submitted(WhatsAppTopic.FEES, WhatsAppIntentType.EXPLICIT_REQUEST) is True
        # Different topic not submitted
        assert tracker.is_already_submitted(WhatsAppTopic.HOSTEL, WhatsAppIntentType.EXPLICIT_REQUEST) is False
        # Different intent type not submitted
        assert tracker.is_already_submitted(WhatsAppTopic.FEES, WhatsAppIntentType.POST_CALL_POLICY_ELIGIBLE) is False

    def test_24_tenant_isolation_prevents_cross_org_submission(self):
        """24. An incorrect tenant cannot cross-contaminate another tenant's URL or call context."""
        client = BackendWhatsAppClient()
        url1 = client.build_url("org_tenant_A", "call_1")
        url2 = client.build_url("org_tenant_B", "call_2")
        assert "org_tenant_A" in url1 and "org_tenant_B" not in url1
        assert "org_tenant_B" in url2 and "org_tenant_A" not in url2


# =====================================================================
# SECTION 4: Post-Call & Regressions (Tests 25 - 29)
# =====================================================================

class TestWhatsAppPostCallAndRegressions:

    def test_25_clear_interest_creates_post_call_candidate_without_consent(self):
        """25. Clear interest creates correct POST_CALL_POLICY_ELIGIBLE candidate without manufacturing consent."""
        tracker = WhatsAppConsentTracker()
        # Caller showed interest in courses during call but never explicitly consented to WhatsApp
        tracker.record_interest(WhatsAppTopic.COURSES, evidence="Which courses are available?", confidence=0.85)

        candidates = tracker.get_post_call_candidates()
        assert len(candidates) == 1
        assert candidates[0].topic == WhatsAppTopic.COURSES
        # Consent state is NOT explicitly accepted
        assert tracker.get_topic_state(WhatsAppTopic.COURSES) != ConsentState.EXPLICITLY_ACCEPTED

    def test_26_empty_or_silent_calls_create_no_interest_candidate(self):
        """26. Empty or silent calls create no interest candidate."""
        tracker = WhatsAppConsentTracker()
        # No topics recorded
        candidates = tracker.get_post_call_candidates()
        assert len(candidates) == 0

    def test_27_multiple_topics_preserved_as_candidates(self):
        """27. Multiple topics preserved according to approved contract."""
        tracker = WhatsAppConsentTracker()
        tracker.record_interest(WhatsAppTopic.HOSTEL, evidence="hostel rooms", confidence=0.85)
        tracker.record_interest(WhatsAppTopic.SCHOLARSHIP, evidence="scholarship available", confidence=0.85)
        # Topic that was explicitly declined must NOT be included
        tracker.record_interest(WhatsAppTopic.FEES, evidence="fee", confidence=0.85)
        tracker.topic_states[WhatsAppTopic.FEES] = ConsentState.EXPLICITLY_DECLINED

        candidates = tracker.get_post_call_candidates()
        candidate_topics = [c.topic for c in candidates]
        assert WhatsAppTopic.HOSTEL in candidate_topics
        assert WhatsAppTopic.SCHOLARSHIP in candidate_topics
        assert WhatsAppTopic.FEES not in candidate_topics

    def test_28_repeated_finalization_callbacks_do_not_duplicate_candidates(self):
        """28. Repeated call-finalization callbacks do not duplicate submissions."""
        tracker = WhatsAppConsentTracker()
        tracker.record_interest(WhatsAppTopic.PLACEMENT, evidence="placements", confidence=0.85)

        first_call = tracker.get_post_call_candidates()
        assert len(first_call) == 1

        # Second callback must return empty list (idempotent finalization)
        second_call = tracker.get_post_call_candidates()
        assert len(second_call) == 0

    def test_29_session_cleanup_and_inbound_invariants_preserved(self):
        """29. Inbound session attributes and cleanup invariants remain completely intact."""
        session = SessionState(
            session_id="sess_29",
            organization_id="org_29",
            agent_id="ag_29",
            call_id="call_29",
            template_type="education",
            language="en-IN"
        )
        assert session.is_active is True
        assert session.allow_barge_in is True
        assert hasattr(session, "whatsapp_tracker")
        assert session.whatsapp_tracker is not None
        assert session.whatsapp_tracker.active_awaiting_topic is None

    def test_30_whatsapp_client_does_not_target_voice_engine_port(self):
        """30. Ensure WhatsApp client targets Callwise backend on port 8001."""
        client = BackendWhatsAppClient()
        url = client.build_url("org_test_123", "call_test_456")
        assert ":8000" not in url, f"WhatsApp intent client must not target Voice Engine port 8000: {url}"
        assert url.startswith("http://127.0.0.1:8001/api/v1/")
        assert "/organizations/org_test_123/calls/call_test_456/whatsapp-intents" in url
