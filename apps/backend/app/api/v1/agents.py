"""
Edu-Voice-Ai — Admission AI Agent & Config Endpoints
"""

import base64
import math
import os
import struct
from datetime import datetime, timezone
from typing import List, Optional
from uuid import UUID, uuid4
from fastapi import APIRouter, Depends, status, Body, UploadFile, File, Query
import httpx
from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession
from sqlalchemy.orm import selectinload
from app.core.config import settings
from app.core.exceptions import NotFoundException, ConfigurationException, AppException
from app.core.logging import logger
from app.db.session import get_db
from app.db.models.agent import Agent, AgentConfig
from app.db.models.organization import OrganizationMember
from app.dependencies.tenant import get_tenant_membership
from app.dependencies.rbac import require_org_admin, require_org_member
from app.dependencies.auth import require_org_member_or_service_key, require_org_staff_or_service_key
from app.schemas.common import SuccessResponse
from app.schemas.agent import (
    AgentCreate,
    AgentResponse,
    AgentDetailResponse,
    AgentConfigResponse,
    AgentConfigUpdate,
    AgentVoiceUpdateRequest,
    VoiceItemResponse,
    VoicePreviewRequest,
    VoicePreviewResponse,
    AgentPromptGenerateRequest,
    AgentPromptGenerateResponse,
    AgentInstructionTranscribeResponse,
)
from app.services.voice_catalog import (
    get_voice_catalog,
    get_voice_by_id,
    is_valid_voice_id,
    synthesize_preview_audio,
    get_compatible_voices,
    is_voice_compatible_with_language,
    get_sarvam_api_key,
    voice_persona,
    merge_voice_adjustments,
)
from app.services.prompt_generator import generate_agent_prompt
from app.services.voice_library import choose_voice, premium, sync_identity

async def synthesize_voice_preview(
    text: str,
    voice_id: str = "ishita",
    language_code: Optional[str] = None,
    pace: float = 1.0,
    include_ambience: bool = False,
    ambient_profile: str = "natural_office",
) -> tuple[str, float]:
    """
    Synthesizes TTS audio using Sarvam AI Bulbul:v3 model.
    Returns (audio_base64, duration_seconds).
    """
    audio_b64, dur, _ = await synthesize_preview_audio(
        text=text,
        voice_id=voice_id,
        language_code=language_code,
        pace=pace,
        include_ambience=include_ambience,
        ambient_profile=ambient_profile,
    )
    return audio_b64, dur


router = APIRouter(prefix="/organizations/{organization_id}/agents", tags=["Admission AI Agents"])


@router.post(
    "/transcribe-instruction",
    response_model=SuccessResponse[AgentInstructionTranscribeResponse],
    status_code=status.HTTP_200_OK,
)
async def transcribe_instruction(
    organization_id: UUID,
    file: UploadFile = File(...),
    auth=Depends(require_org_member_or_service_key),
) -> SuccessResponse[AgentInstructionTranscribeResponse]:
    """
    Transcribes audio instruction using Sarvam AI Saaras STT provider.
    Enforces strict 10MB size limit and immediate memory/temp file cleanup.
    """
    MAX_SIZE = 10 * 1024 * 1024  # 10 MB
    content = await file.read()
    try:
        if len(content) > MAX_SIZE:
            raise AppException(
                message="Audio file exceeds maximum allowed size of 10 MB.",
                status_code=status.HTTP_413_REQUEST_ENTITY_TOO_LARGE,
                error_code="AUDIO_FILE_TOO_LARGE",
            )
        if len(content) < 50:
            raise AppException(
                message="Audio file is empty or corrupted.",
                status_code=status.HTTP_400_BAD_REQUEST,
                error_code="INVALID_AUDIO_FILE",
            )

        sarvam_key = get_sarvam_api_key()
        if not sarvam_key:
            raise ConfigurationException("SARVAM_API_KEY is not configured on the server.")

        filename = file.filename or "instruction.wav"
        content_type = file.content_type or "audio/wav"

        try:
            async with httpx.AsyncClient(timeout=30.0) as client:
                files = {"file": (filename, content, content_type)}
                data = {"model": "saaras:v2", "language_code": "unknown"}
                headers = {"api-subscription-key": sarvam_key}
                resp = await client.post(
                    "https://api.sarvam.ai/speech-to-text",
                    files=files,
                    data=data,
                    headers=headers,
                )
                if resp.status_code != 200:
                    logger.error(f"[SarvamSTT] Error {resp.status_code}: {resp.text}")
                    raise AppException(
                        message=f"Sarvam STT failed: {resp.text}",
                        status_code=status.HTTP_502_BAD_GATEWAY,
                        error_code="STT_PROVIDER_ERROR",
                    )
                result = resp.json()
                transcription = result.get("transcript") or result.get("transcription") or ""
                lang_code = result.get("language_code") or "en-IN"
                duration = float(result.get("duration") or 0.0)

                return SuccessResponse(
                    success=True,
                    data=AgentInstructionTranscribeResponse(
                        transcription=transcription,
                        language_code=lang_code,
                        duration_seconds=duration,
                    ),
                    message="Audio instruction transcribed successfully.",
                )
        except httpx.RequestError as exc:
            logger.error(f"[SarvamSTT] Network error: {exc}")
            raise AppException(
                message="STT provider connection error.",
                status_code=status.HTTP_503_SERVICE_UNAVAILABLE,
                error_code="STT_UNAVAILABLE",
            )
    finally:
        del content


@router.post(
    "/generate-prompt",
    response_model=SuccessResponse[AgentPromptGenerateResponse],
    status_code=status.HTTP_200_OK,
)
async def generate_prompt_endpoint(
    organization_id: UUID,
    payload: AgentPromptGenerateRequest,
    auth=Depends(require_org_member_or_service_key),
) -> SuccessResponse[AgentPromptGenerateResponse]:
    """
    Converts customer natural language requirements into a structured 14-section agent prompt.
    """
    result = await generate_agent_prompt(
        instruction=payload.instruction,
        industry=payload.industry,
        primary_language=payload.primary_language,
        allowed_switch_languages=payload.allowed_switch_languages,
        business_name=payload.business_name,
        agent_name=payload.agent_name,
        force_industry_template=payload.force_industry_template,
    )
    return SuccessResponse(
        success=True,
        data=AgentPromptGenerateResponse(**result),
        message="Agent prompt generated successfully.",
    )


def _voice_access(organization_id):
    """Explicit exceptions for voice selection only, independent of telephony and billing."""
    import json
    from pathlib import Path
    path = Path(__file__).resolve().parents[3] / "voice_access.json"
    if not path.exists():
        return []
    return json.loads(path.read_text(encoding="utf8")).get(str(organization_id), [])


@router.get("/voice-library/premium")
async def premium_voices(organization_id: UUID, membership: OrganizationMember = Depends(require_org_member)):
    enabled = _voice_access(organization_id)
    return {"success":True,"data":[dict(v, enabled_agent_ids=enabled) for v in await premium()]}


@router.get("/voices", response_model=SuccessResponse[List[VoiceItemResponse]], status_code=status.HTTP_200_OK)
async def list_available_voices(
    organization_id: UUID,
    membership: OrganizationMember = Depends(require_org_member),
) -> SuccessResponse[List[VoiceItemResponse]]:
    """Returns the authoritative server-supported Sarvam Bulbul:v3 voices catalog (37 verified personas)."""
    catalog = get_voice_catalog(current_voice_id="ishita")
    return SuccessResponse(
        success=True,
        data=[VoiceItemResponse.model_validate(v) for v in catalog],
        message="Voices catalog retrieved.",
    )


@router.get("/{agent_id}/voices", response_model=SuccessResponse[List[VoiceItemResponse]], status_code=status.HTTP_200_OK)
async def list_agent_voices(
    organization_id: UUID,
    agent_id: UUID,
    membership: OrganizationMember = Depends(require_org_member),
    db: AsyncSession = Depends(get_db),
) -> SuccessResponse[List[VoiceItemResponse]]:
    """Returns the full 37-voice catalog with is_active flag synchronized with the agent's current voice."""
    stmt = (
        select(Agent)
        .where(Agent.id == agent_id, Agent.organization_id == organization_id)
        .options(selectinload(Agent.config))
    )
    agent = (await db.execute(stmt)).scalar_one_or_none()
    if not agent:
        raise NotFoundException("Agent", str(agent_id))

    current_voice = (agent.config.voice_id if agent.config else "ishita") or "ishita"
    catalog = get_voice_catalog(current_voice_id=current_voice)
    return SuccessResponse(
        success=True,
        data=[VoiceItemResponse.model_validate(v) for v in catalog],
        message="Agent voices catalog retrieved.",
    )

@router.get("", response_model=SuccessResponse[List[AgentDetailResponse]], status_code=status.HTTP_200_OK)
async def list_organization_agents(
    organization_id: UUID,
    status_filter: Optional[str] = Query(None, alias="status"),
    auth=Depends(require_org_member_or_service_key),
    db: AsyncSession = Depends(get_db),
) -> SuccessResponse[List[AgentDetailResponse]]:
    """Lists all configured AI agents for the target organization, supporting draft/published/archived filtering."""
    stmt = (
        select(Agent)
        .where(Agent.organization_id == organization_id)
        .options(selectinload(Agent.config))
        .order_by(Agent.created_at.desc())
    )
    result = await db.execute(stmt)
    agents = result.scalars().all()

    agent_items: List[AgentDetailResponse] = []
    for a in agents:
        cfg = a.config
        cfg_custom = cfg.custom_settings if (cfg and isinstance(cfg.custom_settings, dict)) else {}
        if cfg_custom.get("removed_at"):
            continue
        derived_status = cfg_custom.get("status")
        if not derived_status:
            derived_status = "published" if a.is_active else "draft"

        if status_filter and status_filter.lower() != "all":
            filter_norm = status_filter.lower().rstrip("s")
            if derived_status.lower() != filter_norm:
                continue

        resp_cfg = None
        if cfg:
            resp_cfg = AgentConfigResponse.model_validate(cfg)
            resp_cfg.response_language_policy = cfg_custom.get("response_language_policy", "locked_with_explicit_switch")
            resp_cfg.allowed_switch_languages = cfg_custom.get("allowed_switch_languages", cfg.supported_languages)

        agent_items.append(
            AgentDetailResponse(
                id=a.id,
                organization_id=a.organization_id,
                name=a.name,
                agent_type=a.agent_type,
                description=a.description,
                is_active=a.is_active,
                status=derived_status,
                created_at=a.created_at,
                updated_at=a.updated_at,
                config=resp_cfg,
            )
        )

    return SuccessResponse(
        success=True,
        data=agent_items,
        message="Agents retrieved successfully.",
    )


@router.post("", response_model=SuccessResponse[AgentDetailResponse], status_code=status.HTTP_201_CREATED)
async def create_organization_agent(
    organization_id: UUID,
    payload: AgentCreate,
    auth=Depends(require_org_staff_or_service_key),
    db: AsyncSession = Depends(get_db),
) -> SuccessResponse[AgentDetailResponse]:
    """Creates a new AI agent or draft in a database transaction with idempotency and duplicate prevention."""
    req_status = (payload.status or ("published" if payload.is_active else "draft")).lower()

    # Prevent duplicate agent creation on double submission
    stmt_check = (
        select(Agent)
        .where(Agent.organization_id == organization_id, Agent.name == payload.name)
        .options(selectinload(Agent.config))
    )
    existing_agent = (await db.execute(stmt_check)).scalar_one_or_none()

    config_data = payload.config.model_dump() if payload.config else {}
    primary_lang = config_data.get("primary_language", "en-IN")
    voice_id = config_data.get("voice_id", "ishita")

    # Validate voice and language compatibility
    # bulbul:v3 speakers speak every language and the voice engine uses one speaker
    # for all languages, so a language mismatch is only noted, never refused.
    if is_valid_voice_id(voice_id) and not is_voice_compatible_with_language(voice_id, primary_lang):
        logger.info(f"[VoiceConfig] voice {voice_id} not listed for {primary_lang}; allowed (bulbul:v3 is multilingual)")

    custom_cfg = dict(config_data.get("custom_settings", {}))
    custom_cfg["status"] = req_status
    # The agent says the name of its picked voice unless the owner typed another name.
    _av = custom_cfg.get("agent_voice")
    if isinstance(_av, dict) and _av.get("speaker") and is_valid_voice_id(str(_av["speaker"])) \
            and not _av.get("cloned_voice_id") and _av.get("provider", "sarvam") == "sarvam":
        custom_cfg["agent_voice"] = {**_av, **voice_persona(str(_av["speaker"]), _av.get("persona_name"))}
    if "response_language_policy" in config_data:
        custom_cfg["response_language_policy"] = config_data["response_language_policy"]
    if "allowed_switch_languages" in config_data:
        custom_cfg["allowed_switch_languages"] = config_data["allowed_switch_languages"]
    if "industry_template" in config_data:
        custom_cfg["industry_template"] = config_data["industry_template"]
    if "original_instruction" in config_data:
        custom_cfg["original_instruction"] = config_data["original_instruction"]

    if existing_agent:
        existing_cfg_custom = existing_agent.config.custom_settings if (existing_agent.config and isinstance(existing_agent.config.custom_settings, dict)) else {}
        existing_status = existing_cfg_custom.get("status", "published" if existing_agent.is_active else "draft")

        # If existing is a draft or request is saving draft, update the draft in place (idempotent, no duplicates)
        if existing_status == "draft" or req_status == "draft":
            logger.info(f"[CreateAgent] Updating existing draft '{payload.name}' in place (idempotent save).")
            existing_agent.description = payload.description or existing_agent.description
            existing_agent.agent_type = payload.agent_type or existing_agent.agent_type
            if req_status == "published":
                existing_agent.is_active = True
                custom_cfg["status"] = "published"
            if existing_agent.config:
                existing_agent.config.primary_language = primary_lang
                existing_agent.config.voice_id = voice_id
                if "system_prompt" in config_data and config_data["system_prompt"]:
                    existing_agent.config.system_prompt = config_data["system_prompt"]
                existing_agent.config.custom_settings = custom_cfg
            await db.commit()
            await db.refresh(existing_agent)
            if existing_agent.config:
                await db.refresh(existing_agent.config)

            resp_cfg = AgentConfigResponse.model_validate(existing_agent.config) if existing_agent.config else None
            return SuccessResponse(
                success=True,
                data=AgentDetailResponse(
                    id=existing_agent.id,
                    organization_id=existing_agent.organization_id,
                    name=existing_agent.name,
                    agent_type=existing_agent.agent_type,
                    description=existing_agent.description,
                    is_active=existing_agent.is_active,
                    status=custom_cfg["status"],
                    created_at=existing_agent.created_at,
                    updated_at=existing_agent.updated_at,
                    config=resp_cfg,
                ),
                message="Draft agent updated successfully.",
            )
        elif req_status == "published" and existing_agent.is_active:
            logger.info(f"[CreateAgent] Double submission prevented for '{payload.name}', returning existing agent.")
            resp_cfg = AgentConfigResponse.model_validate(existing_agent.config) if existing_agent.config else None
            return SuccessResponse(
                success=True,
                data=AgentDetailResponse(
                    id=existing_agent.id,
                    organization_id=existing_agent.organization_id,
                    name=existing_agent.name,
                    agent_type=existing_agent.agent_type,
                    description=existing_agent.description,
                    is_active=existing_agent.is_active,
                    status=existing_status,
                    created_at=existing_agent.created_at,
                    updated_at=existing_agent.updated_at,
                    config=resp_cfg,
                ),
                message="Existing agent retrieved (double submission prevented).",
            )

    # Create new agent and config in a database transaction
    is_active_flag = (req_status == "published" and payload.is_active)
    new_agent_id = uuid4()
    now_dt = datetime.now(timezone.utc)
    agent = Agent(
        id=new_agent_id,
        organization_id=organization_id,
        name=payload.name,
        agent_type=payload.agent_type,
        description=payload.description,
        is_active=is_active_flag,
        created_at=now_dt,
        updated_at=now_dt,
    )
    db.add(agent)
    await db.flush()

    agent_config = AgentConfig(
        id=uuid4(),
        agent_id=agent.id,
        organization_id=organization_id,
        primary_language=primary_lang,
        supported_languages=config_data.get("supported_languages", ["en-IN", "hi-IN", "te-IN"]),
        voice_id=voice_id,
        voice_speed=config_data.get("voice_speed", 1.00),
        system_prompt=config_data.get(
            "system_prompt",
            "You are an AI admissions assistant for an educational institution. Answer questions accurately based strictly on the provided knowledge base.",
        ),
        welcome_message=config_data.get(
            "welcome_message",
            "Hello! Thank you for calling our admissions office. How may I assist you today?",
        ),
        allow_barge_in=config_data.get("allow_barge_in", True),
        vad_silence_threshold_ms=config_data.get("vad_silence_threshold_ms", 400),
        human_handoff_enabled=config_data.get("human_handoff_enabled", True),
        human_handoff_number=config_data.get("human_handoff_number"),
        human_handoff_condition=config_data.get("human_handoff_condition", "on_request_or_unknown"),
        operating_hours=config_data.get(
            "operating_hours",
            {"enabled": False, "timezone": "Asia/Kolkata", "start_time": "09:00", "end_time": "19:00", "working_days": [1, 2, 3, 4, 5, 6]},
        ),
        max_call_duration_seconds=config_data.get("max_call_duration_seconds", 600),
        custom_settings=custom_cfg,
        created_at=now_dt,
        updated_at=now_dt,
    )
    db.add(agent_config)
    await db.commit()
    await db.refresh(agent)
    await db.refresh(agent_config)

    resp_cfg = AgentConfigResponse.model_validate(agent_config)
    resp_cfg.response_language_policy = custom_cfg.get("response_language_policy", "locked_with_explicit_switch")
    resp_cfg.allowed_switch_languages = custom_cfg.get("allowed_switch_languages", agent_config.supported_languages)

    response_data = AgentDetailResponse(
        id=agent.id,
        organization_id=agent.organization_id,
        name=agent.name,
        agent_type=agent.agent_type,
        description=agent.description,
        is_active=agent.is_active,
        status=req_status,
        created_at=agent.created_at,
        updated_at=agent.updated_at,
        config=resp_cfg,
    )

    return SuccessResponse(
        success=True,
        data=response_data,
        message="Agent created successfully." if req_status == "published" else "Agent draft saved successfully.",
    )


@router.post("/{agent_id}/publish", response_model=SuccessResponse[AgentDetailResponse], status_code=status.HTTP_200_OK)
async def publish_organization_agent(
    organization_id: UUID,
    agent_id: UUID,
    auth=Depends(require_org_staff_or_service_key),
    db: AsyncSession = Depends(get_db),
) -> SuccessResponse[AgentDetailResponse]:
    """Publishes a draft agent, validating voice/language settings and setting is_active=True."""
    stmt = (
        select(Agent)
        .where(Agent.id == agent_id, Agent.organization_id == organization_id)
        .options(selectinload(Agent.config))
    )
    agent = (await db.execute(stmt)).scalar_one_or_none()
    if not agent:
        raise NotFoundException(f"Agent '{agent_id}' not found.")

    cfg = agent.config
    if not cfg:
        raise AppException("Agent configuration missing; cannot publish.", status_code=status.HTTP_422_UNPROCESSABLE_ENTITY)

    plan = "standard"
    if cfg.voice_id.startswith("elevenlabs:"):
        from app.api.v1.internal.telephony import _resolve_plan
        plan = await _resolve_plan(db, organization_id, cfg.custom_settings or {})

    elif not is_valid_voice_id(cfg.voice_id):
        raise AppException(
            message=f"Voice '{cfg.voice_id}' is not a supported Sarvam bulbul:v3 voice. Pick a voice first.",
            status_code=status.HTTP_422_UNPROCESSABLE_ENTITY,
            error_code="UNSUPPORTED_VOICE_ID",
            details={"requested_voice": cfg.voice_id, "supported_model": "bulbul:v3"},
        )
    # bulbul:v3 speakers speak every language and the voice engine uses one speaker
    # for all languages, so a language mismatch is only noted, never refused.
    if not is_voice_compatible_with_language(cfg.voice_id, cfg.primary_language):
        logger.info(f"[VoiceConfig] voice {cfg.voice_id} not listed for {cfg.primary_language}; allowed (bulbul:v3 is multilingual)")

    agent.is_active = True
    custom_cfg = dict(cfg.custom_settings if isinstance(cfg.custom_settings, dict) else {})
    selected = await choose_voice(cfg.voice_id, cfg.primary_language, cfg.voice_speed,
                                  custom_cfg.get("agent_voice") or {}, plan=="premium" or str(agent.id) in _voice_access(organization_id))
    updates = {}
    sync_identity(agent.name, cfg, updates, custom_cfg, selected)
    for field, value in updates.items():
        setattr(cfg, field, value)
    custom_cfg.update(agent_voice=selected, tts_provider=selected["provider"])
    custom_cfg["status"] = "published"
    cfg.custom_settings = custom_cfg
    await db.commit()
    await db.refresh(agent)
    await db.refresh(cfg)

    resp_cfg = AgentConfigResponse.model_validate(cfg)
    return SuccessResponse(
        success=True,
        data=AgentDetailResponse(
            id=agent.id,
            organization_id=agent.organization_id,
            name=agent.name,
            agent_type=agent.agent_type,
            description=agent.description,
            is_active=agent.is_active,
            status="published",
            created_at=agent.created_at,
            updated_at=agent.updated_at,
            config=resp_cfg,
        ),
        message="Agent published successfully.",
    )


@router.delete("/{agent_id}", response_model=SuccessResponse[dict], status_code=status.HTTP_200_OK)
async def delete_organization_agent(
    organization_id: UUID,
    agent_id: UUID,
    membership: OrganizationMember = Depends(require_org_admin),
    db: AsyncSession = Depends(get_db),
) -> SuccessResponse[dict]:
    """Remove from the workspace without cascading through historical call data."""
    from datetime import datetime, timezone
    from app.db.models.phone import PhoneAssignment
    pair = (await db.execute(select(Agent,AgentConfig).join(AgentConfig,AgentConfig.agent_id==Agent.id)
        .where(Agent.id==agent_id,Agent.organization_id==organization_id,
               AgentConfig.organization_id==organization_id).with_for_update())).one_or_none()
    if not pair:
        raise NotFoundException("Agent not found.")
    agent,cfg=pair
    linked = await db.scalar(select(PhoneAssignment.id).where(
        PhoneAssignment.agent_id==agent_id,PhoneAssignment.organization_id==organization_id,
        PhoneAssignment.is_active.is_(True)).limit(1))
    if linked or ("maya" in agent.name.lower() and agent.is_active):
        raise AppException("Reassign active phone routes first. Protected default agents cannot be removed.",status_code=409)
    agent.is_active=False
    cfg.custom_settings={**(cfg.custom_settings or {}),"status":"archived","removed_at":datetime.now(timezone.utc).isoformat()}
    await db.commit()

    return SuccessResponse(
        success=True,
        data={"deleted_agent_id": str(agent_id)},
        message="Agent removed successfully.",
    )


@router.get("/{agent_id}", response_model=SuccessResponse[AgentDetailResponse], status_code=status.HTTP_200_OK)
async def get_agent_detail(
    organization_id: UUID,
    agent_id: UUID,
    membership: OrganizationMember = Depends(require_org_member),
    db: AsyncSession = Depends(get_db),
) -> SuccessResponse[AgentDetailResponse]:
    """Retrieves full agent details including speech parameters, voice, and prompts."""
    stmt = (
        select(Agent)
        .where(Agent.id == agent_id, Agent.organization_id == organization_id)
        .options(selectinload(Agent.config))
    )
    agent = (await db.execute(stmt)).scalar_one_or_none()
    if not agent:
        raise NotFoundException("Agent", str(agent_id))

    config_response = None
    if agent.config:
        config_response = AgentConfigResponse.model_validate(agent.config)
        custom_cfg = agent.config.custom_settings if isinstance(agent.config.custom_settings, dict) else {}
        config_response.response_language_policy = custom_cfg.get("response_language_policy", "locked_with_explicit_switch")
        config_response.allowed_switch_languages = custom_cfg.get("allowed_switch_languages", agent.config.supported_languages)

    return SuccessResponse(
        success=True,
        data=AgentDetailResponse(
            id=agent.id,
            organization_id=agent.organization_id,
            name=agent.name,
            agent_type=agent.agent_type,
            description=agent.description,
            is_active=agent.is_active,
            created_at=agent.created_at,
            updated_at=agent.updated_at,
            config=config_response,
        ),
        message="Agent details retrieved.",
    )


@router.patch("/{agent_id}/config", response_model=SuccessResponse[AgentConfigResponse], status_code=status.HTTP_200_OK)
async def update_agent_config(
    organization_id: UUID,
    agent_id: UUID,
    payload: AgentConfigUpdate,
    publish: bool = False,
    membership: OrganizationMember = Depends(require_org_admin),
    db: AsyncSession = Depends(get_db),
) -> SuccessResponse[AgentConfigResponse]:
    """Updates voice, prompt, speech, and barge-in settings for the agent (Admin/Owner only)."""
    stmt = select(AgentConfig,Agent).join(Agent,Agent.id==AgentConfig.agent_id).where(
        AgentConfig.agent_id == agent_id,
        AgentConfig.organization_id == organization_id,
        Agent.organization_id == organization_id,
    ).with_for_update()
    pair = (await db.execute(stmt)).one_or_none()
    config, agent = pair if pair else (None,None)
    if not config:
        raise NotFoundException("AgentConfig for agent", str(agent_id))

    # Voice and Language Compatibility Validation
    target_lang = payload.primary_language or config.primary_language
    target_voice = payload.voice_id or config.voice_id
    # bulbul:v3 speakers speak every language and the voice engine uses one speaker
    # for all languages, so a language mismatch is only noted, never refused.
    if target_voice and target_lang and is_valid_voice_id(target_voice) and not is_voice_compatible_with_language(target_voice, target_lang):
        logger.info(f"[VoiceConfig] voice {target_voice} not listed for {target_lang}; allowed (bulbul:v3 is multilingual)")

    update_data = payload.model_dump(exclude_unset=True)
    custom_settings = dict(config.custom_settings or {})

    selected = None
    if publish:
        from app.api.v1.internal.telephony import _resolve_plan
        if not target_voice or not target_lang or len((update_data.get("system_prompt",config.system_prompt) or "").strip()) < 10:
            raise AppException("Check the voice, language and agent instructions.",status_code=422)
        previous = custom_settings.get("agent_voice") or {}
        plan = await _resolve_plan(db, organization_id, custom_settings) if target_voice.startswith("elevenlabs:") else "standard"
        selected = await choose_voice(target_voice,target_lang,payload.voice_speed or config.voice_speed,previous,
                                      plan=="premium" or str(agent.id) in _voice_access(organization_id))
        incoming = update_data.get("custom_settings")
        if isinstance(incoming,dict):
            for reserved in ("plan","status","tts","voice_config","agent_voice"):
                incoming.pop(reserved,None)
    if "response_language_policy" in update_data:
        custom_settings["response_language_policy"] = update_data.pop("response_language_policy")
    if "allowed_switch_languages" in update_data:
        allowed = update_data.pop("allowed_switch_languages")
        custom_settings["allowed_switch_languages"] = allowed
        if "supported_languages" not in update_data:
            all_supported = list(dict.fromkeys([target_lang] + (allowed or [])))
            config.supported_languages = all_supported
    if "original_instruction" in update_data:
        custom_settings["original_instruction"] = update_data.pop("original_instruction")
    if "industry_template" in update_data:
        custom_settings["industry_template"] = update_data.pop("industry_template")

    previous_voice = dict(custom_settings["agent_voice"]) if isinstance(custom_settings.get("agent_voice"), dict) else {}
    persona_override = None
    if "custom_settings" in update_data and isinstance(update_data["custom_settings"], dict):
        incoming = update_data.pop("custom_settings")
        if isinstance(incoming.get("agent_voice"), dict):
            persona_override = incoming["agent_voice"].get("persona_name")
        custom_settings.update(incoming)

    # Keep the two voice fields in sync: a named speaker set through this endpoint
    # (voice_id / voice_speed) is also the voice the engine speaks with
    # (custom_settings.agent_voice). Cloned/ElevenLabs agent voices are left alone.
    new_voice = (update_data.get("voice_id") or "").lower().strip()
    if new_voice and is_valid_voice_id(new_voice):
        current = custom_settings.get("agent_voice") if isinstance(custom_settings.get("agent_voice"), dict) else {}
        if not current.get("cloned_voice_id") and current.get("provider", "sarvam") == "sarvam":
            pace = update_data.get("voice_speed", config.voice_speed)
            custom_settings["agent_voice"] = {
                "provider": "sarvam",
                "speaker": new_voice,
                "pace": float(pace if pace is not None else 1.0),
                **voice_persona(new_voice, persona_override, previous_voice),
                **merge_voice_adjustments(previous_voice),
            }
            update_data["voice_id"] = new_voice
            logger.info(f"[VoiceConfig] agent '{agent_id}' voice_id -> '{new_voice}' (agent_voice synced)")
    elif "voice_speed" in update_data and isinstance(custom_settings.get("agent_voice"), dict) \
            and custom_settings["agent_voice"].get("speaker"):
        custom_settings["agent_voice"] = {**custom_settings["agent_voice"], "pace": float(update_data["voice_speed"])}
    av = custom_settings.get("agent_voice")
    if isinstance(av, dict) and av.get("speaker") and is_valid_voice_id(str(av["speaker"])) \
            and not av.get("cloned_voice_id") and av.get("provider", "sarvam") == "sarvam" \
            and not av.get("persona_name"):
        custom_settings["agent_voice"] = {**av, **voice_persona(str(av["speaker"]), persona_override, previous_voice)}

    if selected:
        agent.is_active = True
        sync_identity(agent.name, config, update_data, custom_settings, selected)
        custom_settings.pop("tts",None)
        custom_settings.update(agent_voice=selected,tts_provider=selected["provider"],status="published")
        custom_settings["voice_config"] = {**(custom_settings.get("voice_config") or {}),
            "provider":selected["provider"], "voice_id":target_voice, "pace":selected.get("pace",1.0)}
        update_data["voice_id"] = target_voice
        update_data["voice_speed"] = selected.get("pace",1.0)
    config.custom_settings = custom_settings

    for key, value in update_data.items():
        setattr(config, key, value)

    await db.commit()
    await db.refresh(config)

    resp_data = AgentConfigResponse.model_validate(config)
    resp_data.response_language_policy = custom_settings.get("response_language_policy", "locked_with_explicit_switch")
    resp_data.allowed_switch_languages = custom_settings.get("allowed_switch_languages", config.supported_languages)

    return SuccessResponse(
        success=True,
        data=resp_data,
        message="Agent configuration updated successfully.",
    )


@router.patch("/{agent_id}/voice", response_model=SuccessResponse[AgentConfigResponse], status_code=status.HTTP_200_OK)
@router.put("/{agent_id}/voice", response_model=SuccessResponse[AgentConfigResponse], status_code=status.HTTP_200_OK)
async def update_agent_voice(
    organization_id: UUID,
    agent_id: UUID,
    payload: AgentVoiceUpdateRequest,
    membership: OrganizationMember = Depends(require_org_admin),
    db: AsyncSession = Depends(get_db),
) -> SuccessResponse[AgentConfigResponse]:
    """
    Persists selected real TTS voice configuration for the target agent.
    Strictly validates against verified Sarvam AI Bulbul:v3 catalog.
    """
    requested_voice = payload.voice_id.lower().strip()
    if not is_valid_voice_id(requested_voice):
        raise AppException(
            message=f"Voice '{payload.voice_id}' is not supported by Sarvam Bulbul:v3 provider.",
            status_code=status.HTTP_422_UNPROCESSABLE_ENTITY,
            error_code="UNSUPPORTED_VOICE_ID",
            details={"requested_voice": payload.voice_id, "supported_model": "bulbul:v3"},
        )

    stmt = (
        select(Agent)
        .where(Agent.id == agent_id, Agent.organization_id == organization_id)
        .options(selectinload(Agent.config))
    )
    agent = (await db.execute(stmt)).scalar_one_or_none()
    if not agent:
        raise NotFoundException("Agent", str(agent_id))

    config = agent.config
    _cs = config.custom_settings if (config and isinstance(config.custom_settings, dict)) else {}
    if str(_cs.get("status") or "").lower() == "archived":
        # An archived copy answers no calls, so a voice saved on it never reaches a caller
        # (16 Dec: picks for "Sana" landed on the archived TechPark copy).
        raise AppException(
            message=(
                f"'{agent.name}' is archived and answers no calls, so its voice was not changed. "
                "Pick the live agent instead (switch organization in the header if it belongs to another one)."
            ),
            status_code=status.HTTP_409_CONFLICT,
            error_code="AGENT_ARCHIVED",
            details={"agent_id": str(agent_id)},
        )
    primary_lang = payload.language or (config.primary_language if config else "en-IN")
    if not is_valid_voice_id(requested_voice):
        raise AppException(
            message=f"Voice '{requested_voice}' is not a supported Sarvam bulbul:v3 voice. Pick a voice first.",
            status_code=status.HTTP_422_UNPROCESSABLE_ENTITY,
            error_code="UNSUPPORTED_VOICE_ID",
            details={"requested_voice": requested_voice, "supported_model": "bulbul:v3"},
        )
    # bulbul:v3 speakers speak every language and the voice engine uses one speaker
    # for all languages, so a language mismatch is only noted, never refused.
    if not is_voice_compatible_with_language(requested_voice, primary_lang):
        logger.info(f"[VoiceConfig] voice {requested_voice} not listed for {primary_lang}; allowed (bulbul:v3 is multilingual)")
    if not agent:
        raise NotFoundException("Agent", str(agent_id))

    config = agent.config
    if not config:
        config = AgentConfig(
            agent_id=agent_id,
            organization_id=organization_id,
            system_prompt="You are Maya, an autonomous voice counselor.",
            primary_language=payload.language or "en-IN",
            voice_id=requested_voice,
            custom_settings={"agent_voice": {
                "provider": "sarvam", "speaker": requested_voice, "pace": 1.0,
                **voice_persona(requested_voice, payload.persona_name),
            }},
        )
        db.add(config)
    else:
        config.voice_id = requested_voice
        if payload.speaking_rate is not None:
            config.voice_speed = float(payload.speaking_rate)
        if payload.language is not None:
            config.primary_language = payload.language

        # Store complete voice specification snapshot in custom_settings
        custom_settings = dict(config.custom_settings or {})
        custom_settings["voice_config"] = {
            "provider": "sarvam",
            "model": "bulbul:v3",
            "voice_id": requested_voice,
            "language": config.primary_language,
            "speaking_rate": float(config.voice_speed),
            "pitch": float(custom_settings.get("agent_voice", {}).get("pitch", 0.0) if isinstance(custom_settings.get("agent_voice"), dict) else (payload.pitch or 0.0)),
            "ambient_profile": payload.ambient_profile or "natural_office",
            "ambient_enabled": bool(payload.ambient_enabled),
            "configuration_version": int(payload.configuration_version or 1),
        }
        # The voice the agent actually speaks with on calls (read by the voice engine;
        # overrides the plan routing table). Named speaker only, never a cloned id.
        previous_voice = custom_settings.get("agent_voice") if isinstance(custom_settings.get("agent_voice"), dict) else None
        persona = voice_persona(requested_voice, payload.persona_name, previous_voice)
        custom_settings["agent_voice"] = {
            "provider": "sarvam",
            "speaker": requested_voice,
            "pace": float(config.voice_speed),
            **persona,
            # Pitch / loudness / expressiveness: new values win, the rest stay as they were.
            **merge_voice_adjustments(
                previous_voice, pitch=payload.pitch, loudness=payload.loudness, temperature=payload.temperature,
            ),
        }
        config.custom_settings = custom_settings

    await db.commit()
    await db.refresh(config)

    logger.info(
        f"[VoiceConfig] Updated agent '{agent_id}' voice to '{requested_voice}' "
        f"spoken_name='{((config.custom_settings or {}).get('agent_voice') or {}).get('persona_name')}' (org={organization_id})"
    )

    return SuccessResponse(
        success=True,
        data=AgentConfigResponse.model_validate(config),
        message=f"Agent voice updated successfully to '{requested_voice}'.",
    )


@router.post("/{agent_id}/voices/{voice_id}/preview", response_model=SuccessResponse[VoicePreviewResponse], status_code=status.HTTP_200_OK)
async def preview_specific_voice(
    organization_id: UUID,
    agent_id: UUID,
    voice_id: str,
    payload: Optional[VoicePreviewRequest] = Body(default=None),
    auth=Depends(require_org_member_or_service_key),
    db: AsyncSession = Depends(get_db),
) -> SuccessResponse[VoicePreviewResponse]:
    """Synthesizes preview for a specific voice ID with optional background ambience."""
    norm_voice_id = voice_id.lower().strip()
    voice_meta = get_voice_by_id(norm_voice_id)
    if not voice_meta:
        raise AppException(
            message=f"Voice '{voice_id}' is not in the verified Sarvam Bulbul:v3 catalog.",
            status_code=status.HTTP_404_NOT_FOUND,
            error_code="VOICE_NOT_FOUND",
        )

    text = (payload and payload.text) or voice_meta.get("sample_text") or "Hello! Welcome to our campus admissions office."
    lang = (payload and payload.language_code) or voice_meta.get("language") or "en-IN"
    speed = (payload and payload.speed) or 1.0
    include_ambience = bool(payload and payload.include_ambience)
    ambient_profile = (payload and payload.ambient_profile) or "natural_office"

    audio_base64, duration, is_cached = await synthesize_preview_audio(
        text=text,
        voice_id=norm_voice_id,
        language_code=lang,
        pace=speed,
        include_ambience=include_ambience,
        ambient_profile=ambient_profile,
        pitch=payload.pitch if payload else None,
        loudness=payload.loudness if payload else None,
        temperature=payload.temperature if payload else None,
    )

    return SuccessResponse(
        success=True,
        data=VoicePreviewResponse(
            audio_base64=audio_base64,
            content_type="audio/wav",
            duration_seconds=duration,
            voice_id=norm_voice_id,
            language_code=lang,
            text=text,
            provider="sarvam",
            model="bulbul:v3",
            cached=is_cached,
            with_ambience=include_ambience,
        ),
        message="Voice preview synthesized successfully.",
    )


@router.post("/{agent_id}/voice-preview", response_model=SuccessResponse[VoicePreviewResponse], status_code=status.HTTP_200_OK)
@router.post("/{agent_id}/preview-voice", response_model=SuccessResponse[VoicePreviewResponse], status_code=status.HTTP_200_OK)
async def preview_agent_voice(
    organization_id: UUID,
    agent_id: UUID,
    payload: Optional[VoicePreviewRequest] = Body(default=None),
    auth=Depends(require_org_member_or_service_key),
    db: AsyncSession = Depends(get_db),
) -> SuccessResponse[VoicePreviewResponse]:
    """
    Synthesizes an audio preview for the selected voice persona and speech settings.
    Returns base64-encoded WAV audio for instant playback in frontend Voice Profile preview.
    """
    stmt = (
        select(Agent)
        .where(Agent.id == agent_id, Agent.organization_id == organization_id)
        .options(selectinload(Agent.config))
    )
    agent = (await db.execute(stmt)).scalar_one_or_none()
    if not agent:
        raise NotFoundException("Agent", str(agent_id))

    config = agent.config
    voice_id = (payload and payload.voice_id) or (config and config.voice_id) or "ishita"
    norm_voice_id = voice_id.lower().strip()
    voice_meta = get_voice_by_id(norm_voice_id)

    text = (payload and payload.text) or (config and config.welcome_message) or (voice_meta and voice_meta.get("sample_text")) or "Hello! Welcome to our admissions office."
    language_code = (payload and payload.language_code) or (config and config.primary_language) or (voice_meta and voice_meta.get("language")) or "en-IN"
    speed = (payload and payload.speed) or (config and config.voice_speed) or 1.0
    include_ambience = bool(payload and payload.include_ambience)
    ambient_profile = (payload and payload.ambient_profile) or "natural_office"

    audio_base64, duration, is_cached = await synthesize_preview_audio(
        text=text,
        voice_id=norm_voice_id,
        language_code=language_code,
        pace=speed,
        include_ambience=include_ambience,
        ambient_profile=ambient_profile,
        pitch=payload.pitch if payload else None,
        loudness=payload.loudness if payload else None,
        temperature=payload.temperature if payload else None,
    )

    return SuccessResponse(
        success=True,
        data=VoicePreviewResponse(
            audio_base64=audio_base64,
            content_type="audio/wav",
            duration_seconds=duration,
            voice_id=norm_voice_id,
            language_code=language_code,
            text=text,
            provider="sarvam",
            model="bulbul:v3",
            cached=is_cached,
            with_ambience=include_ambience,
        ),
        message="Voice preview synthesized successfully.",
    )


@router.post("/preview-voice", response_model=SuccessResponse[VoicePreviewResponse], status_code=status.HTTP_200_OK)
async def preview_voice_generic(
    organization_id: UUID,
    payload: VoicePreviewRequest,
    auth=Depends(require_org_member_or_service_key),
    db: AsyncSession = Depends(get_db),
) -> SuccessResponse[VoicePreviewResponse]:
    """
    Generic voice preview endpoint by voice persona name and text without specifying agent ID.
    """
    voice_id = payload.voice_id or "ishita"
    if voice_id.startswith("elevenlabs:"):
        sample = await premium({"voice_id":voice_id,"language_code":payload.language_code or "en-IN",
                                "text":(payload.text or "Hello, how can I help?")[:300]})
        return SuccessResponse(success=True,data=VoicePreviewResponse(**sample),message="Preview ready.")
    if not is_valid_voice_id(voice_id):
        raise AppException("Voice unavailable.",status_code=422)
    norm_voice_id = voice_id.lower().strip()
    voice_meta = get_voice_by_id(norm_voice_id)

    text = payload.text or (voice_meta and voice_meta.get("sample_text")) or "Hello! Welcome to our admissions office. How may I assist you today?"
    language_code = payload.language_code or (voice_meta and voice_meta.get("language")) or "en-IN"
    speed = payload.speed or 1.0
    include_ambience = bool(payload.include_ambience)
    ambient_profile = payload.ambient_profile or "natural_office"

    audio_base64, duration, is_cached = await synthesize_preview_audio(
        text=text,
        voice_id=norm_voice_id,
        language_code=language_code,
        pace=speed,
        include_ambience=include_ambience,
        ambient_profile=ambient_profile,
        pitch=payload.pitch if payload else None,
        loudness=payload.loudness if payload else None,
        temperature=payload.temperature if payload else None,
    )

    return SuccessResponse(
        success=True,
        data=VoicePreviewResponse(
            audio_base64=audio_base64,
            content_type="audio/wav",
            duration_seconds=duration,
            voice_id=norm_voice_id,
            language_code=language_code,
            text=text,
            provider="sarvam",
            model="bulbul:v3",
            cached=is_cached,
            with_ambience=include_ambience,
        ),
        message="Voice preview synthesized successfully.",
    )

