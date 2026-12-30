"""Deterministic tests for natural admissions receptionist conversation behavior and WhatsApp pronunciation."""
import pytest
import asyncio
from app.session.state import SessionState, GreetingStateEnum, TurnStateEnum
from app.templates.education import EducationTemplate
from app.conversation.router import FastQueryRouter, QueryComplexity
from app.conversation.prompts import build_admission_system_prompt
from app.conversation.manager import ConversationManager
from app.rag.base import RAGProvider, RetrievalResult, KnowledgeItem
from app.pipeline.turn_manager import TurnManager
from app.pipeline.queues import PipelineQueueBundle
from app.tts.text_normalizer import SpeechTextNormalizer


class MockKnowledgeRAG(RAGProvider):
    """Mock RAG Provider providing verified institutional knowledge for testing."""
    def __init__(self, items=None):
        self.items = items or [
            KnowledgeItem(
                id="cse_fee",
                organization_id="org_apex_univ",
                agent_id="ag_test",
                title="BTech CSE Fee",
                content="At Apex University, BTech CSE annual fee is INR 1,50,000.",
                category="fees"
            ),
            KnowledgeItem(
                id="ece_fee",
                organization_id="org_apex_univ",
                agent_id="ag_test",
                title="BTech ECE Fee",
                content="At Apex University, BTech ECE annual fee is INR 1,20,000.",
                category="fees"
            ),
            KnowledgeItem(
                id="hostel_fee",
                organization_id="org_apex_univ",
                agent_id="ag_test",
                title="Hostel Fee",
                content="Hostel fee is INR 80,000 per year including food.",
                category="hostel"
            ),
            KnowledgeItem(
                id="courses_list",
                organization_id="org_apex_univ",
                agent_id="ag_test",
                title="Offered Programs",
                content="Apex University offers BTech Computer Science & Engineering (CSE) and Electronics & Communication Engineering (ECE).",
                category="courses"
            )
        ]

    async def retrieve(self, query):
        q_lower = query.query_text.lower()
        matched = []
        for it in self.items:
            if "fee" in q_lower or "fees" in q_lower or "ఖర్చు" in q_lower or "ఫీజు" in q_lower or "ఎంత" in q_lower:
                if it.category in ("fees", "hostel", "comparison"):
                    matched.append(it)
            elif "cse" in q_lower and "cse" in it.title.lower():
                matched.append(it)
            elif "ece" in q_lower and "ece" in it.title.lower():
                matched.append(it)
            elif "course" in q_lower or "కోర్సు" in q_lower or "ఉందా" in q_lower:
                if it.category in ("courses", "fees"):
                    matched.append(it)
        if not matched:
            matched = self.items
        return RetrievalResult(
            items=matched,
            has_verified_info=bool(matched)
        )


def test_1_initial_greeting_uses_configured_institution_identity():
    """Initial greeting uses configured institution identity dynamically in English and Telugu."""
    t = EducationTemplate()

    # Apex University configured session
    session_apex_en = SessionState(
        session_id="s1", organization_id="org_apex_univ", agent_id="a1",
        business_name="Apex University", institution_name="Apex University", language="en-IN"
    )
    en_greeting = t.get_greeting(session_apex_en, lang="en-IN")
    assert "Apex University" in en_greeting
    assert "admissions" in en_greeting.lower()
    assert en_greeting == "Hello! You've reached Apex University admissions. How can I help you today?"

    session_apex_te = SessionState(
        session_id="s2", organization_id="org_apex_univ", agent_id="a1",
        business_name="Apex University", institution_name="Apex University", language="te-IN"
    )
    te_greeting = t.get_greeting(session_apex_te, lang="te-IN")
    assert "Apex University" in te_greeting
    assert te_greeting == "హలో అండి! మీరు Apex University admissions కి కాల్ చేశారు. చెప్పండి, మీకు ఎలా సహాయం చేయగలను?"

    # Custom tenant (e.g. Vasavi College)
    session_custom = SessionState(
        session_id="s3", organization_id="org_vasavi", agent_id="a1",
        business_name="Vasavi College of Engineering", institution_name="Vasavi College of Engineering", language="te-IN"
    )
    te_custom = t.get_greeting(session_custom, lang="te-IN")
    assert "Vasavi College of Engineering" in te_custom
    assert "Apex University" not in te_custom
    assert te_custom == "హలో అండి! మీరు Vasavi College of Engineering admissions కి కాల్ చేశారు. చెప్పండి, మీకు ఎలా సహాయం చేయగలను?"

    # Unconfigured / ambiguous tenant uses safe generic fallback without hallucinating
    session_unconf = SessionState(
        session_id="s4", organization_id="org_unknown", agent_id="a1",
        business_name="your institution", institution_name="your institution", language="te-IN"
    )
    te_fallback = t.get_greeting(session_unconf, lang="te-IN")
    assert "Apex University" not in te_fallback
    assert te_fallback == "హలో అండి! చెప్పండి, మీకు ఎలా సహాయం చేయగలను?"

    # Unconfigured English fallback
    session_unconf_en = SessionState(
        session_id="s5", organization_id="org_unknown", agent_id="a1",
        business_name="your institution", institution_name="your institution", language="en-IN"
    )
    en_fallback = t.get_greeting(session_unconf_en, lang="en-IN")
    assert en_fallback == "Hello! How can I help you today?"


@pytest.mark.asyncio
async def test_2_caller_asking_who_are_you_receives_direct_identity_response():
    """Caller asking 'Who are you?' receives a direct receptionist identity response."""
    rag = MockKnowledgeRAG()
    session = SessionState(
        session_id="s_id", organization_id="org_apex_univ", agent_id="a1",
        business_name="Apex University", institution_name="Apex University", language="te-IN"
    )

    # Telugu inquiries
    for q in ["హలో, మీరెవరు?", "మీరెవరు?", "ఎవరండి మాట్లాడేది?", "evaru matladedi?"]:
        comp, resp = await FastQueryRouter.route_and_resolve_fast_path(session, q, rag)
        assert comp == QueryComplexity.SIMPLE
        assert resp is not None
        assert "Apex University" in resp
        assert "admissions AI assistant" in resp
        assert "ఏ సమాచారం కావాలి" in resp

    # English inquiries
    session_en = SessionState(
        session_id="s_id_en", organization_id="org_apex_univ", agent_id="a1",
        business_name="Apex University", institution_name="Apex University", language="en-IN"
    )
    for q in ["Hello, who are you?", "Who am I speaking with?", "Who is speaking?"]:
        comp, resp = await FastQueryRouter.route_and_resolve_fast_path(session_en, q, rag)
        assert comp == QueryComplexity.SIMPLE
        assert resp is not None
        assert "Apex University" in resp
        assert "admissions AI assistant" in resp
        assert "What information would you like?" in resp


@pytest.mark.asyncio
async def test_3_caller_asking_which_college_receives_truthful_institution():
    """Caller asking 'Which college is this?' receives truthful institution information."""
    rag = MockKnowledgeRAG()
    session = SessionState(
        session_id="s_col", organization_id="org_apex_univ", agent_id="a1",
        business_name="Apex University", institution_name="Apex University", language="te-IN"
    )

    # Telugu inquiries
    for q in ["ఇది ఏ కాలేజ్?", "ఏ కాలేజ్ అండీ?", "నేను ఏ కాలేజీకి కాల్ చేశాను?", "ఇది ఏ యూనివర్సిటీ?"]:
        comp, resp = await FastQueryRouter.route_and_resolve_fast_path(session, q, rag)
        assert comp == QueryComplexity.SIMPLE
        assert resp is not None
        assert "Apex University" in resp
        assert "మీరు Apex University admissions కి కాల్ చేశారు అండి" in resp
        assert "ఏ course గురించి తెలుసుకోవాలనుకుంటున్నారు" in resp

    # English inquiries
    session_en = SessionState(
        session_id="s_col_en", organization_id="org_apex_univ", agent_id="a1",
        business_name="Apex University", institution_name="Apex University", language="en-IN"
    )
    for q in ["Which college is this?", "What university is this?", "Where did I call?"]:
        comp, resp = await FastQueryRouter.route_and_resolve_fast_path(session_en, q, rag)
        assert comp == QueryComplexity.SIMPLE
        assert resp is not None
        assert "Apex University" in resp
        assert "You've reached Apex University admissions" in resp


@pytest.mark.asyncio
async def test_4_repeated_hello_does_not_restart_full_introduction():
    """A caller saying 'Hello' mid-call or after greeting does NOT restart the full introduction."""
    rag = MockKnowledgeRAG()
    session = SessionState(
        session_id="s_rep", organization_id="org_apex_univ", agent_id="a1",
        business_name="Apex University", institution_name="Apex University", language="te-IN"
    )
    # Simulate greeting completed
    session.greeting_state = GreetingStateEnum.COMPLETED
    session.append_message(role="assistant", content=session.get_greeting_text("te-IN"))

    # Telugu hello
    for q in ["హలో?", "హలో అండి", "నమస్కారం"]:
        comp, resp = await FastQueryRouter.route_and_resolve_fast_path(session, q, rag)
        assert comp == QueryComplexity.SIMPLE
        assert resp is not None
        # Must be short continuation, NOT full welcome intro!
        assert resp == "హలో అండి, చెప్పండి."
        assert "మీరు Apex University admissions కి కాల్ చేశారు" not in resp

    # English hello
    session_en = SessionState(
        session_id="s_rep_en", organization_id="org_apex_univ", agent_id="a1",
        business_name="Apex University", institution_name="Apex University", language="en-IN"
    )
    session_en.greeting_state = GreetingStateEnum.COMPLETED
    session_en.append_message(role="assistant", content=session_en.get_greeting_text("en-IN"))
    for q in ["Hello?", "Hello", "Hi"]:
        comp, resp = await FastQueryRouter.route_and_resolve_fast_path(session_en, q, rag)
        assert comp == QueryComplexity.SIMPLE
        assert resp is not None
        assert resp == "Hello! Yes, please tell me. How can I help?"
        assert "You've reached Apex University admissions" not in resp


@pytest.mark.asyncio
async def test_5_course_and_fee_questions_answered_from_verified_knowledge():
    """Course availability and fee questions are answered from verified institutional knowledge."""
    rag = MockKnowledgeRAG()
    session = SessionState(
        session_id="s_course", organization_id="org_apex_univ", agent_id="a1",
        business_name="Apex University", institution_name="Apex University", language="te-IN"
    )

    # Course availability query: "BTech CSE ఉందా?"
    comp_c, resp_c = await FastQueryRouter.route_and_resolve_fast_path(session, "BTech CSE ఉందా?", rag)
    assert comp_c == QueryComplexity.SIMPLE
    assert resp_c is not None
    assert "ఉందండి" in resp_c
    assert "BTech CSE" in resp_c
    assert "eligibility" in resp_c or "fee" in resp_c

    # Fee query: "BTech CSE ఫీజు ఎంత?"
    comp_f, resp_f = await FastQueryRouter.route_and_resolve_fast_path(session, "BTech CSE ఫీజు ఎంత?", rag)
    assert comp_f == QueryComplexity.SIMPLE
    assert resp_f is not None
    assert "1,50,000" in resp_f
    assert "Apex University" in resp_f


@pytest.mark.asyncio
async def test_6_english_callers_receive_natural_english_responses():
    """English callers receive natural English responses without forced Telugu."""
    rag = MockKnowledgeRAG()
    session = SessionState(
        session_id="s_en", organization_id="org_apex_univ", agent_id="a1",
        business_name="Apex University", institution_name="Apex University", language="te-IN",
        response_language_policy="auto",
    )

    # Caller speaks purely in English: "Can you tell me the fee?"
    comp, resp = await FastQueryRouter.route_and_resolve_fast_path(session, "Can you tell me the fee?", rag)
    assert comp == QueryComplexity.SIMPLE
    assert resp is not None
    assert "1,50,000" in resp
    assert "Apex University" in resp
    # No Telugu characters in English response
    assert not any('\u0C00' <= char <= '\u0C7F' for char in resp)


@pytest.mark.asyncio
async def test_7_telugu_and_tenglish_retain_conversational_context():
    """Telugu and Tenglish conversations retain natural language context and polite endings."""
    rag = MockKnowledgeRAG()
    session = SessionState(
        session_id="s_te_ctx", organization_id="org_apex_univ", agent_id="a1",
        business_name="Apex University", institution_name="Apex University", language="te-IN"
    )

    # Tenglish fee inquiry
    comp, resp = await FastQueryRouter.route_and_resolve_fast_path(session, "fee entha?", rag)
    assert comp == QueryComplexity.SIMPLE
    assert resp is not None
    assert "1,50,000" in resp or "రూపాయలు" in resp or "rupees" in resp

    # Admission intent statement in Telugu
    comp_adm, resp_adm = await FastQueryRouter.route_and_resolve_fast_path(
        session, "నేను అడ్మిషన్స్ గురించి మాట్లాడాలి", rag
    )
    assert comp_adm == QueryComplexity.SIMPLE
    assert resp_adm is not None
    assert "చెప్పండి, మీరు ఏ course గురించి తెలుసుకోవాలనుకుంటున్నారు?" in resp_adm


@pytest.mark.asyncio
async def test_8_assistant_does_not_invent_institution_when_unconfigured():
    """The assistant does not invent an institution name when tenant identity is unconfigured."""
    rag = MockKnowledgeRAG()
    session_anon = SessionState(
        session_id="s_anon", organization_id="org_unknown_unverified", agent_id="a1",
        business_name="your institution", institution_name="your institution", language="te-IN"
    )

    # Identity question
    comp, resp = await FastQueryRouter.route_and_resolve_fast_path(session_anon, "Who are you?", rag)
    assert comp == QueryComplexity.SIMPLE
    assert "Apex University" not in resp
    assert "admissions AI assistant" in resp

    # College identity question
    comp_col, resp_col = await FastQueryRouter.route_and_resolve_fast_path(session_anon, "Which college is this?", rag)
    assert comp_col == QueryComplexity.SIMPLE
    assert "Apex University" not in resp_col
    assert "admissions" in resp_col


def test_9_session_state_prevents_duplicate_initial_greetings():
    """SessionState greeting_state lifecycle ensures greeting only runs once."""
    session = SessionState(session_id="s_greet", organization_id="org_apex_univ", agent_id="a1")
    assert session.greeting_state == GreetingStateEnum.NOT_STARTED

    session.greeting_state = GreetingStateEnum.PLAYING
    assert session.greeting_state != GreetingStateEnum.NOT_STARTED

    session.greeting_state = GreetingStateEnum.COMPLETED
    assert session.greeting_state == GreetingStateEnum.COMPLETED


@pytest.mark.asyncio
async def test_10_barge_in_cancels_greeting_and_records_floor():
    """Barge-in correctly cancels the greeting generation and transfers floor to user speech."""
    queues = PipelineQueueBundle()
    session = SessionState(session_id="s_barge", organization_id="org_apex_univ", agent_id="a1")
    session.greeting_state = GreetingStateEnum.PLAYING
    session.is_greeting_playing = True
    turn = session.current_turn
    gen_id = turn.generation_id

    tm = TurnManager(session=session, queues=queues, min_barge_in_duration_ms=40)
    loud_frame = b"\x10\x10" * 160
    transitions = []
    for _ in range(4):
        t = tm.handle_speech_frame(is_speech=True, frame_data=loud_frame, frame_duration_ms=20.0)
        if t:
            transitions.append(t)

    assert "BARGE_IN" in transitions
    assert session.is_greeting_playing is False
    assert session.greeting_state == GreetingStateEnum.COMPLETED
    assert session.is_generation_cancelled(gen_id) is True


def test_11_system_prompt_contains_receptionist_instructions_and_dynamic_identity():
    """System prompt includes realistic receptionist rules and dynamic institution identity."""
    prompt = build_admission_system_prompt(
        institution_name="Apex University",
        agent_name="Priya",
        preferred_language="te-IN"
    )
    assert "Priya" in prompt
    assert "Apex University" in prompt
    assert "admissions counselor and receptionist" in prompt or "receptionist" in prompt.lower()
    assert "మీరెవరు" in prompt
    assert "ఇది ఏ కాలేజ్" in prompt
    assert "హలో అండి, చెప్పండి." in prompt
    assert "220 characters" in prompt


def test_12_whatsapp_telugu_normalization_and_english_preservation():
    """WhatsApp is normalized phonetically for Telugu TTS while remaining untouched in English speech."""
    # 1. Attached suffix in Telugu sentence (the exact reported issue)
    raw_te_1 = "సరే అండి, మీకు ఫీజు వివరాలు WhatsAppలో పంపించనా?"
    norm_te_1 = SpeechTextNormalizer.normalize_for_speech(raw_te_1, language_code="te-IN")
    assert norm_te_1 == "సరే అండి, మీకు ఫీజు వివరాలు వాట్సాప్ లో పంపించనా?"

    # 2. Separated suffix in Telugu sentence
    raw_te_2 = "సరే అండి, మీకు ఫీజు వివరాలు WhatsApp లో పంపించనా?"
    norm_te_2 = SpeechTextNormalizer.normalize_for_speech(raw_te_2, language_code="te-IN")
    assert norm_te_2 == "సరే అండి, మీకు ఫీజు వివరాలు వాట్సాప్ లో పంపించనా?"

    # 3. Postposition 'ద్వారా'
    raw_te_3 = "సరే అండి, మీకు ఫీజు వివరాలు WhatsApp ద్వారా పంపించనా?"
    norm_te_3 = SpeechTextNormalizer.normalize_for_speech(raw_te_3, language_code="te-IN")
    assert norm_te_3 == "సరే అండి, మీకు ఫీజు వివరాలు వాట్సాప్ ద్వారా పంపించనా?"

    # 4. Telugu script with attached suffix 'వాట్సాప్లో' -> space added for smooth prosody
    raw_te_4 = "మీకు ఫీజు వివరాలు వాట్సాప్లో పంపించనా?"
    norm_te_4 = SpeechTextNormalizer.normalize_for_speech(raw_te_4, language_code="te-IN")
    assert norm_te_4 == "మీకు ఫీజు వివరాలు వాట్సాప్ లో పంపించనా?"

    # 5. Standalone WhatsApp in Telugu context
    assert SpeechTextNormalizer.normalize_for_speech("WhatsApp", language_code="te-IN") == "వాట్సాప్"
    assert SpeechTextNormalizer.normalize_for_speech("whatsapp", language_code="te-IN") == "వాట్సాప్"

    # 6. English WhatsApp must remain strictly untouched
    raw_en_1 = "Sure, should I send you the fee details on WhatsApp?"
    norm_en_1 = SpeechTextNormalizer.normalize_for_speech(raw_en_1, language_code="en-IN")
    assert norm_en_1 == "Sure, should I send you the fee details on WhatsApp?"
    assert "వాట్సాప్" not in norm_en_1
    assert SpeechTextNormalizer.normalize_for_speech("WhatsApp", language_code="en-IN") == "WhatsApp"


def test_13_whatsapp_chunk_boundary_protection():
    """Ensure chunk boundary detector protects WhatsApp before postpositions from unnatural splits."""
    assert SpeechTextNormalizer.is_safe_chunk_boundary("సరే అండి, వివరాలు WhatsApp") is False
    assert SpeechTextNormalizer.is_safe_chunk_boundary("సరే అండి, వివరాలు వాట్సాప్") is False
    # Trailing postposition 'లో' is a dangling connector and must not end a chunk
    assert SpeechTextNormalizer.is_safe_chunk_boundary("వివరాలు వాట్సాప్ లో") is False
    # Punctuation marks make it safe
    assert SpeechTextNormalizer.is_safe_chunk_boundary("వివరాలు వాట్సాప్ లో పంపించనా?") is True
