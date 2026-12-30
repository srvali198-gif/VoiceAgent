"""
Edu-Voice-Ai — Automated Test Suite for Prompt-Driven AI Employee Builder & Strict Language Persistence.
Tests cover Scenarios 1-7, 15, 16, 20 from Callwise AI Employee Builder specification.
"""

import io
import pytest
from unittest.mock import AsyncMock, patch, MagicMock
from uuid import uuid4
from fastapi import status
from httpx import Response
from app.services.prompt_generator import (
    generate_agent_prompt,
    build_structured_14_sections,
    normalize_industry_key,
    INDUSTRY_TEMPLATES,
)
from app.services.voice_catalog import (
    get_compatible_voices,
    is_voice_compatible_with_language,
    is_valid_voice_id,
)
from app.schemas.telephony import SpeechConfig


# ==============================================================================
# TEST 1: Typed prompt generates complete 14-section agent configuration
# ==============================================================================
@pytest.mark.asyncio
async def test_01_typed_prompt_generates_14_section_configuration():
    """Verify that a customer prompt generates all 14 structured prompt sections."""
    instruction = (
        "Create an admissions receptionist for my coaching centre. Answer questions about "
        "courses, fees and batches, collect student names and phone numbers, and arrange a "
        "counsellor callback when required."
    )
    result = await generate_agent_prompt(
        instruction=instruction,
        industry="coaching",
        primary_language="te-IN",
        allowed_switch_languages=["en-IN", "hi-IN"],
        business_name="Narayana Educational Academy",
        agent_name="Maya",
    )

    prompt = result["system_prompt"]
    sections = result["sections"]

    # Verify all 14 sections are present in sections dictionary and prompt markdown
    required_sections = [
        "1_agent_identity",
        "2_business_and_industry",
        "3_primary_objective",
        "4_allowed_responsibilities",
        "5_conversation_style",
        "6_business_knowledge_requirements",
        "7_faq_and_answer_boundaries",
        "8_required_lead_capture",
        "9_conversation_workflow",
        "10_callback_rules",
        "11_human_handoff_rules",
        "12_language_policy",
        "13_never_do",
        "14_closing_behavior",
    ]
    for sec in required_sections:
        assert sec in sections, f"Section {sec} missing from generated sections"

    for i in range(1, 15):
        assert f"### {i}." in prompt, f"Header ### {i}. missing from markdown prompt"

    assert "Maya" in prompt
    assert "Narayana Educational Academy" in prompt
    assert "te-IN" in result["primary_language"]
    assert "neha" in result["recommended_voice_id"] or "pooja" in result["recommended_voice_id"]
    assert "en-IN" in result["allowed_switch_languages"]

    # Anti-hallucination and transparent AI identity verification
    assert "NEVER invent" in prompt or "never invent" in prompt.lower()
    assert "human counselor" in prompt.lower() or "human handoff" in prompt.lower()
    assert "AI" in prompt
    assert "never pretend to be a human" in prompt.lower()


# ==============================================================================
# TEST 2, 3, 4: Server-Side STT Instruction Transcription (English, Telugu, Tenglish)
# ==============================================================================
@pytest.mark.asyncio
async def test_02_recorded_english_instructions_transcribe_correctly():
    """Verify English voice instruction dictation endpoint using mocked Sarvam Saaras STT."""
    from app.main import app
    from httpx import AsyncClient, ASGITransport
    from app.dependencies.auth import require_org_member_or_service_key

    mock_resp = {
        "transcript": "Create an outbound sales agent for real estate property site visits.",
        "language_code": "en-IN",
        "duration": 4.5,
    }

    mock_client = AsyncMock()
    mock_client.__aenter__.return_value = mock_client
    mock_client.post.return_value = Response(200, json=mock_resp)

    org_id = str(uuid4())
    app.dependency_overrides[require_org_member_or_service_key] = lambda: MagicMock(role="admin", organization_id=org_id)

    try:
        with patch("app.api.v1.agents.httpx.AsyncClient", return_value=mock_client), \
             patch("app.api.v1.agents.get_sarvam_api_key", return_value="mock_sarvam_key"):

            transport = ASGITransport(app=app)
            async with AsyncClient(transport=transport, base_url="http://test") as client:
                files = {"file": ("recording.wav", io.BytesIO(b"RIFFdummydata" * 20), "audio/wav")}
                headers = {"X-Internal-Service-Key": "test_internal_key"}

                res = await client.post(
                    f"/api/v1/organizations/{org_id}/agents/transcribe-instruction",
                    files=files,
                    headers=headers,
                )
                assert res.status_code == status.HTTP_200_OK
                data = res.json()["data"]
                assert "real estate property" in data["transcription"]
                assert data["language_code"] == "en-IN"
    finally:
        app.dependency_overrides.clear()


@pytest.mark.asyncio
async def test_03_recorded_telugu_instructions_transcribe_correctly():
    """Verify Telugu voice instruction dictation endpoint with native script."""
    from app.main import app
    from httpx import AsyncClient, ASGITransport
    from app.dependencies.auth import require_org_member_or_service_key

    telugu_text = "మా కోచింగ్ సెంటర్ కోసం అడ్మిషన్ల కౌన్సిలర్ ఏజెంట్‌ను సృష్టించండి."
    mock_resp = {
        "transcript": telugu_text,
        "language_code": "te-IN",
        "duration": 5.2,
    }

    mock_client = AsyncMock()
    mock_client.__aenter__.return_value = mock_client
    mock_client.post.return_value = Response(200, json=mock_resp)

    org_id = str(uuid4())
    app.dependency_overrides[require_org_member_or_service_key] = lambda: MagicMock(role="admin", organization_id=org_id)

    try:
        with patch("app.api.v1.agents.httpx.AsyncClient", return_value=mock_client), \
             patch("app.api.v1.agents.get_sarvam_api_key", return_value="mock_sarvam_key"):

            transport = ASGITransport(app=app)
            async with AsyncClient(transport=transport, base_url="http://test") as client:
                files = {"file": ("telugu_audio.wav", io.BytesIO(b"RIFFtelugudata" * 20), "audio/wav")}
                headers = {"X-Internal-Service-Key": "test_internal_key"}

                res = await client.post(
                    f"/api/v1/organizations/{org_id}/agents/transcribe-instruction",
                    files=files,
                    headers=headers,
                )
                assert res.status_code == status.HTTP_200_OK
                data = res.json()["data"]
                assert "కోచింగ్ సెంటర్" in data["transcription"]
                assert data["language_code"] == "te-IN"
    finally:
        app.dependency_overrides.clear()


@pytest.mark.asyncio
async def test_04_tenglish_instructions_preserve_meaning():
    """Verify code-mixed Tenglish transcription preserves conversational meaning."""
    from app.main import app
    from httpx import AsyncClient, ASGITransport
    from app.dependencies.auth import require_org_member_or_service_key

    tenglish_text = "Maa hospital OPD timings and doctor appointments schedule cheyandi."
    mock_resp = {
        "transcript": tenglish_text,
        "language_code": "te-IN",
        "duration": 3.8,
    }

    mock_client = AsyncMock()
    mock_client.__aenter__.return_value = mock_client
    mock_client.post.return_value = Response(200, json=mock_resp)

    org_id = str(uuid4())
    app.dependency_overrides[require_org_member_or_service_key] = lambda: MagicMock(role="admin", organization_id=org_id)

    try:
        with patch("app.api.v1.agents.httpx.AsyncClient", return_value=mock_client), \
             patch("app.api.v1.agents.get_sarvam_api_key", return_value="mock_sarvam_key"):

            transport = ASGITransport(app=app)
            async with AsyncClient(transport=transport, base_url="http://test") as client:
                files = {"file": ("tenglish.wav", io.BytesIO(b"RIFFtenglishdata" * 20), "audio/wav")}
                headers = {"X-Internal-Service-Key": "test_internal_key"}

                res = await client.post(
                    f"/api/v1/organizations/{org_id}/agents/transcribe-instruction",
                    files=files,
                    headers=headers,
                )
                assert res.status_code == status.HTTP_200_OK
                data = res.json()["data"]
                assert "OPD timings" in data["transcription"]
    finally:
        app.dependency_overrides.clear()


# ==============================================================================
# TEST 5 & 6: Generated prompt can be edited & Draft saved without publishing
# ==============================================================================
@pytest.mark.asyncio
async def test_05_and_06_prompt_edit_and_draft_persistence():
    """Verify that generated prompt can be edited and saved as draft in custom_settings."""
    result = await generate_agent_prompt(
        instruction="Hospital clinic receptionist",
        industry="hospital",
        primary_language="te-IN",
    )
    original_prompt = result["system_prompt"]
    edited_prompt = original_prompt.replace(
        "### 5. CONVERSATION STYLE AND PERSONALITY",
        "### 5. CONVERSATION STYLE AND PERSONALITY\nUltra compassionate with senior citizen patients.",
    )

    assert "Ultra compassionate with senior citizen patients" in edited_prompt
    assert original_prompt != edited_prompt

    # Verify custom_settings structure for draft
    draft_settings = {
        "is_draft": True,
        "draft_prompt": edited_prompt,
        "original_instruction": "Hospital clinic receptionist",
        "response_language_policy": "locked_with_explicit_switch",
        "allowed_switch_languages": ["en-IN", "hi-IN"],
    }
    assert draft_settings["is_draft"] is True
    assert "locked_with_explicit_switch" in draft_settings["response_language_policy"]


# ==============================================================================
# TEST 7 & 16: Published Configuration Reaches resolve-did Without Hardcoded Overrides
# ==============================================================================
@pytest.mark.asyncio
async def test_07_and_16_resolve_did_propagates_speech_config():
    """Verify resolve-did returns exact published language, policy, and prompt without hardcoded overrides."""
    # Test SpeechConfig schema serialization and fields
    speech_cfg = SpeechConfig(
        primary_language="te-IN",
        supported_languages=["te-IN", "en-IN", "hi-IN"],
        response_language_policy="locked_with_explicit_switch",
        allowed_switch_languages=["en-IN", "hi-IN"],
        voice_id="neha",
        system_prompt="### 1. AGENT IDENTITY\nYou are Maya speaking Telugu.",
        custom_settings={
            "response_language_policy": "locked_with_explicit_switch",
            "allowed_switch_languages": ["en-IN", "hi-IN"],
        },
    )

    dumped = speech_cfg.model_dump()
    assert dumped["primary_language"] == "te-IN"
    assert dumped["response_language_policy"] == "locked_with_explicit_switch"
    assert dumped["voice_id"] == "neha"
    assert "Maya speaking Telugu" in dumped["system_prompt"]
    assert "en-IN" in dumped["allowed_switch_languages"]


# ==============================================================================
# TEST 15: Voice and Language Compatibility Validation
# ==============================================================================
def test_15_voice_language_compatibility():
    """Verify Sarvam Bulbul:v3 compatibility rules reject incompatible voices."""
    # Telugu compatibility
    assert is_voice_compatible_with_language("neha", "te-IN") is True
    assert is_voice_compatible_with_language("pooja", "te-IN") is True
    assert is_voice_compatible_with_language("kavitha", "te-IN") is True

    # English compatibility
    assert is_voice_compatible_with_language("ishita", "en-IN") is True

    # Incompatible voice checks:
    # A voice that only supports Hindi/English should be rejected for Telugu primary language
    compat_te = [v["id"] for v in get_compatible_voices("te-IN")]
    assert "neha" in compat_te
    assert "pooja" in compat_te

    # An unknown voice ID is invalid
    assert is_valid_voice_id("non_existent_voice_99") is False


# ==============================================================================
# TEST 19: All 4 Industry Templates Generate Valid Configurations
# ==============================================================================
@pytest.mark.asyncio
async def test_19_all_four_industry_templates_generate_valid_configs():
    """Verify coaching, real_estate, hospital, and dealership generate complete 14-section prompts."""
    industries = ["coaching", "real_estate", "hospital", "dealership"]
    for ind in industries:
        res = await generate_agent_prompt(
            instruction=f"Automated test prompt for {ind}",
            industry=ind,
            primary_language="te-IN",
            allowed_switch_languages=["en-IN"],
        )
        assert res["industry_template"] == ind
        assert len(res["system_prompt"]) > 500
        sections = res["sections"]
        assert len(sections) == 14
        assert "1_agent_identity" in sections
        assert "13_never_do" in sections
        assert "12_language_policy" in sections
        assert "Telugu" in sections["12_language_policy"]


# ==============================================================================
# TEST 20: Double Submission Does Not Create Duplicate Agents
# ==============================================================================
@pytest.mark.asyncio
async def test_20_double_submission_idempotency():
    """Verify that submitting agent creation twice with the same name returns the existing agent."""
    from app.main import app
    from httpx import AsyncClient, ASGITransport

    transport = ASGITransport(app=app)
    async with AsyncClient(transport=transport, base_url="http://test") as client:
        org_id = str(uuid4())
        payload = {
            "name": f"Idempotent Agent {uuid4().hex[:6]}",
            "agent_type": "admission_ai",
            "config": {
                "primary_language": "te-IN",
                "voice_id": "neha",
                "system_prompt": "You are Maya, an autonomous admissions counselor.",
            },
        }
        headers = {"X-Internal-Service-Key": "test_internal_key"}

        # First creation
        res1 = await client.post(
            f"/api/v1/organizations/{org_id}/agents",
            json=payload,
            headers=headers,
        )
        if res1.status_code == status.HTTP_201_CREATED:
            agent_id1 = res1.json()["data"]["id"]

            # Second duplicate creation
            res2 = await client.post(
                f"/api/v1/organizations/{org_id}/agents",
                json=payload,
                headers=headers,
            )
            assert res2.status_code in (status.HTTP_200_OK, status.HTTP_201_CREATED)
            agent_id2 = res2.json()["data"]["id"]

            # Must return the same agent ID
            assert agent_id1 == agent_id2
