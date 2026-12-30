"""Realtime WebSocket endpoint implementing the voice-session protocol."""
import json
import asyncio
from typing import Optional
from fastapi import APIRouter, WebSocket, WebSocketDisconnect
from app.audio.frames import AudioFrame
from app.audio.codec import AudioCodec
from app.session.state import SessionState, HandoffStateEnum
from app.session.events import SessionEvent, EventType
from app.session.manager import get_session_manager
from app.pipeline.engine import SpeechToSpeechEngine
from app.vad.silero import SileroVADProvider
from app.vad.mock import MockVADProvider
from app.stt.sarvam import SarvamSTTProvider
from app.stt.mock import MockSTTProvider
from app.llm.sarvam import SarvamLLMProvider
from app.llm.mock import MockLLMProvider
from app.tts.sarvam import SarvamTTSProvider
from app.tts.elevenlabs import ElevenLabsTTSProvider
from app.tts.mock import MockTTSProvider
from app.stt.selfhosted import SelfHostedSTTProvider
from app.tts.selfhosted import SelfHostedTTSProvider
from app.rag.mock import MockRAGProvider
from app.rag.client import BackendRAGClient
from app.whatsapp.client import BackendWhatsAppClient
from app.whatsapp.models import WhatsAppIntentType
from app.tools.base import ToolRegistry
from app.tools.admission import (
    GetCoursesTool,
    GetFeeTool,
    GetEligibilityTool,
    GetAdmissionDatesTool,
    GetDocumentsRequiredTool,
    GetHostelInformationTool,
    GetCampusInformationTool,
    CreateLeadTool,
)
from app.tools.handoff import RequestHumanHandoffTool
from app.conversation.manager import ConversationManager
from app.intelligence.lead_extraction import LeadExtractor
from app.intelligence.summary import CallSummarizer
from app.core.config import get_settings
from app.compliance.notice import brand_from_agent_name
from app.tts.agent_voice import SARVAM_VOICE_MODEL, apply_spoken_name, parse_agent_voice
from app.tts.routing import (
    ELEVENLABS,
    RoutedTTSProvider,
    load_routing_table,
    normalize_plan,
    plan_has_routes,
)
from app.tts.plan_elevenlabs import ElevenLabsTTSProvider as PlanElevenLabsProvider
from app.core.service_auth import is_authorized
from app.session.start_frame import FrameValidationError, validate_session_start
from app.core.ids import generate_session_id
from app.core.logging import get_logger

logger = get_logger("api.websocket")
router = APIRouter(tags=["Realtime Voice"])


def _route_factory(settings, sarvam_default: SarvamTTSProvider):
    """Builds the provider for one routing-table cell, or None if it cannot work here."""

    def build(route, lang: str):
        if route.provider == ELEVENLABS:
            if not settings.elevenlabs_api_key:
                return None
            voice = route.voice or getattr(settings, f"elevenlabs_voice_{lang}", None)
            if not voice:
                return None
            return PlanElevenLabsProvider(
                api_key=settings.elevenlabs_api_key,
                model_id=route.model or settings.elevenlabs_model,
                voice_id=voice,
            )
        # Sarvam cell with its own model / speaker (e.g. bulbul:v3 for Premium Telugu)
        model = settings.tts_model if route.model in ("", "default") else route.model
        speaker = route.speaker or "ishita"
        return SarvamTTSProvider(
            api_key=settings.sarvam_api_key,
            model=model,
            default_speaker=speaker,
            telugu_speaker=speaker,
            voice_mode="standard",
            min_chars=settings.tts_min_chars,
            max_chars=settings.tts_max_chars,
            pace=sarvam_default.pace,
            telugu_pace=sarvam_default.telugu_pace,
            telugu_output_gain=sarvam_default.telugu_output_gain,
        )

    return build


def _apply_agent_voice(session, settings, current_tts):
    """Agent's own voice (custom_settings.agent_voice) > plan routing table > default.

    Named Sarvam speaker: one bulbul:v3 provider for every language (v3 speakers are
    multilingual) with the agent's pace. Cloned voice: the existing cloned path.
    ElevenLabs voice id: ElevenLabs for every language. No/invalid selection: unchanged.
    """
    voice = parse_agent_voice(getattr(session, "agent_voice", None))
    if voice is None:
        return current_tts
    sid = getattr(session, "session_id", None)
    if voice.provider == "sarvam" and settings.sarvam_api_key:
        if voice.cloned_voice_id:
            tts = SarvamTTSProvider(
                api_key=settings.sarvam_api_key, model=settings.tts_model,
                voice_id=voice.cloned_voice_id, voice_mode="cloned",
                min_chars=settings.tts_min_chars, max_chars=settings.tts_max_chars,
                pace=voice.pace, telugu_pace=voice.pace,
                telugu_output_gain=settings.tts_telugu_output_gain,
            )
        else:
            tts = SarvamTTSProvider(
                api_key=settings.sarvam_api_key, model=SARVAM_VOICE_MODEL,
                default_speaker=voice.speaker, telugu_speaker=voice.speaker, voice_mode="standard",
                min_chars=settings.tts_min_chars, max_chars=settings.tts_max_chars,
                pace=voice.pace, telugu_pace=voice.pace,
                # An agent loudness setting is Sarvam's own loudness; the old Telugu
                # output-gain boost would stack on top of it, so it is skipped then.
                telugu_output_gain=(None if voice.loudness is not None else settings.tts_telugu_output_gain),
                voice_params=voice.voice_params,
            )
    elif voice.provider == "elevenlabs" and settings.elevenlabs_api_key:
        tts = ElevenLabsTTSProvider(
            api_key=settings.elevenlabs_api_key, model_id=settings.elevenlabs_model,
            voice_id=voice.elevenlabs_voice_id,
        )
    else:
        return current_tts
    tts.cache_tag = voice.cache_tag
    from app.conversation.turn_coaching import profile
    if voice.provider == "sarvam" and voice.speaker and not voice.cloned_voice_id and profile(session):
        tts.use_soft_delivery()
    logger.info(
        f"[AGENT_VOICE] session_id={sid} provider={voice.provider} "
        f"speaker={voice.speaker or ('cloned' if voice.cloned_voice_id else voice.elevenlabs_voice_id)} "
        f"pace={voice.pace} adjust={voice.voice_params or 'default'} (overrides plan={getattr(session, 'voice_plan', 'standard')} routing)"
    )
    return tts


def build_default_engine(session: SessionState) -> SpeechToSpeechEngine:
    """Instantiate standard engine with configured or fallback providers."""
    settings = get_settings()

    # VAD
    vad = SileroVADProvider(
        threshold=settings.vad_threshold,
        barge_in_threshold=settings.vad_barge_in_threshold,
        sample_rate=settings.sample_rate
    )

    # STT
    if getattr(settings, "stt_provider", "sarvam").lower() == "mock":
        stt = MockSTTProvider()
    elif getattr(settings, "stt_provider", "sarvam").lower() == "faster_whisper":
        stt = SelfHostedSTTProvider(settings.stt_endpoint)
    elif settings.sarvam_api_key:
        stt = SarvamSTTProvider(api_key=settings.sarvam_api_key, model=settings.stt_model)
    else:
        stt = MockSTTProvider()

    # LLM (Sarvam-only production baseline or configurable mock)
    if getattr(settings, "llm_provider", "sarvam").lower() == "mock":
        llm = MockLLMProvider()
    elif getattr(settings, "llm_provider", "sarvam").lower() == "vllm":
        # vLLM speaks the same OpenAI-style API; the key is unused but must be non-empty.
        llm = SarvamLLMProvider(api_key="self-hosted", model=settings.llm_model, base_url=settings.llm_base_url)
    elif settings.sarvam_api_key:
        llm = SarvamLLMProvider(api_key=settings.sarvam_api_key, model=settings.llm_model)
    else:
        llm = MockLLMProvider()

    # TTS (Supports Sarvam primary, ElevenLabs fallback, and Mock configurable via TTS_PROVIDER)
    session_voice_id = getattr(session, "voice_id", None)
    if isinstance(session_voice_id, str):
        session_voice_id = session_voice_id.strip() or None

    session_speech_cfg = getattr(session, "speech_config", None) or {}
    speech_cfg_voice = session_speech_cfg.get("voice_id") if isinstance(session_speech_cfg, dict) else None
    if isinstance(speech_cfg_voice, str):
        speech_cfg_voice = speech_cfg_voice.strip() or None

    settings_voice_id = getattr(settings, "voice_id", None)
    if isinstance(settings_voice_id, str):
        settings_voice_id = settings_voice_id.strip() or None

    effective_voice_id = session_voice_id or speech_cfg_voice or settings_voice_id

    # In standard mode, distinguish between valid native Sarvam personas and arbitrary cloned tenant IDs
    native_personas = {
        "aditya", "ritu", "ashutosh", "priya", "neha", "rahul", "pooja", "rohan", "simran", "kavya",
        "amit", "dev", "ishita", "shreya", "ratan", "varun", "manan", "sumit", "roopa", "kabir",
        "aayan", "shubh", "advait", "anand", "tanya", "tarun", "sunny", "mani", "gokul", "vijay",
        "shruti", "suhani", "mohit", "kavitha", "rehan", "soham", "rupali"
    }

    # The agent's own Sarvam v4 voice (picked in the dashboard), e.g. pooja_te_conversation: used for the whole call.
    import re as _re
    agent_v4_speaker = (effective_voice_id.lower() if isinstance(effective_voice_id, str) and _re.fullmatch(
        r"[a-z]+_(te|hi|en|enhi|ta|kn|mr|gu|bn|pa)_[a-z_]+", effective_voice_id.lower()) else None)

    if settings.is_standard_voice_mode:
        if effective_voice_id and effective_voice_id.lower() in native_personas:
            effective_speaker = effective_voice_id.lower()
        else:
            effective_speaker = settings.get_speaker_for_language("en-IN")
        effective_voice_id = None
    else:
        effective_speaker = effective_voice_id or settings.get_speaker_for_language("en-IN")

    tts_prov = getattr(settings, "tts_provider", "sarvam").lower()
    self_hosted_tts = tts_prov == "selfhosted"
    if self_hosted_tts:
        tts = SelfHostedTTSProvider(settings.tts_endpoint, sample_rate=settings.sample_rate,
                                    plan=normalize_plan(getattr(session, "voice_plan", "standard")))
    elif tts_prov == "elevenlabs" and settings.elevenlabs_api_key:
        tts = ElevenLabsTTSProvider(
            api_key=settings.elevenlabs_api_key,
            **({"voice_id": effective_voice_id} if effective_voice_id else {})
        )
    elif tts_prov == "mock":
        tts = MockTTSProvider(sample_rate=settings.sample_rate)
    elif settings.sarvam_api_key:
        tts = SarvamTTSProvider(
            api_key=settings.sarvam_api_key,
            model=settings.tts_model,
            default_speaker=effective_speaker,
            telugu_speaker=settings.get_speaker_for_language("te-IN"),
            voice_id=effective_voice_id,
            voice_mode=settings.tts_voice_mode,
            min_chars=settings.tts_min_chars,
            max_chars=settings.tts_max_chars,
            pace=settings.tts_pace,
            telugu_pace=settings.tts_telugu_pace,
            telugu_output_gain=settings.tts_telugu_output_gain
        )
        if agent_v4_speaker:
            tts.agent_speaker = agent_v4_speaker
            logger.info(f"[TTS] agent voice: Sarvam {agent_v4_speaker}")
    elif settings.elevenlabs_api_key:
        tts = ElevenLabsTTSProvider(
            api_key=settings.elevenlabs_api_key,
            **({"voice_id": effective_voice_id} if effective_voice_id else {})
        )
    else:
        tts = MockTTSProvider(sample_rate=settings.sample_rate)

    # An agent can choose its own ElevenLabs voice in its settings (custom_settings.tts). Its usual voice stays as
    # the backup, used only if ElevenLabs cannot be reached, so a call never goes silent.
    try:
        _cs_tts = (session_speech_cfg.get("custom_settings") or {}).get("tts") if isinstance(session_speech_cfg, dict) else None
        if (not self_hosted_tts and isinstance(_cs_tts, dict) and str(_cs_tts.get("provider", "")).strip().lower() == "elevenlabs"
                and str(_cs_tts.get("voice_id") or "").strip() and settings.elevenlabs_api_key):
            _backup = None if isinstance(tts, (MockTTSProvider, ElevenLabsTTSProvider)) else tts
            tts = ElevenLabsTTSProvider.from_agent_settings(settings.elevenlabs_api_key, _cs_tts, fallback=_backup)
            logger.info(f"[TTS] agent voice: ElevenLabs model={tts.model_id} effects={sorted(tts.audio_effects)} backup={type(_backup).__name__}")
    except Exception as _e:
        logger.warning(f"[TTS] agent ElevenLabs voice not used: {_e}")

    # Voice routing: (plan x language) -> provider from TTS_ROUTING_TABLE. Only the
    # voice changes per plan; STT and LLM above stay Sarvam on both tiers.
    # A plan whose cells are all the default Sarvam voice keeps the plain provider.
    voice_plan = normalize_plan(getattr(session, "voice_plan", "standard"))
    routing_table = load_routing_table(getattr(settings, "tts_routing_table", None))
    if isinstance(tts, SarvamTTSProvider) and plan_has_routes(routing_table, voice_plan):
        tts = RoutedTTSProvider(
            plan=voice_plan,
            default=tts,
            factory=_route_factory(settings, tts),
            table=routing_table,
            first_audio_timeout_s=float(getattr(settings, "tts_route_first_audio_timeout_ms", 2500)) / 1000.0,
            session_id=getattr(session, "session_id", None),
        )

    # Voice picked for this agent in the dashboard wins over the routing table.
    if not self_hosted_tts:  # paid per-agent voices must not override the self-hosted model
        tts = _apply_agent_voice(session, settings, tts)
    # RAG & Tools
    if settings.rag_use_mock:
        rag = MockRAGProvider()
    else:
        rag = BackendRAGClient(
            endpoint_url=settings.rag_endpoint,
            service_key=settings.rag_internal_service_key,
            timeout_seconds=settings.rag_timeout_seconds
        )

    from app.templates.registry import AgentTemplateRegistry
    template = AgentTemplateRegistry.get_template(getattr(session, "template_type", "education"))
    registry = template.get_tool_registry()

    whatsapp_client = None
    if getattr(settings, "whatsapp_enabled", True):
        whatsapp_client = BackendWhatsAppClient(
            endpoint_template=settings.whatsapp_endpoint_template,
            service_key=settings.effective_internal_service_key,
            timeout_seconds=settings.whatsapp_timeout_seconds,
            max_retries=settings.whatsapp_max_retries
        )

    from app.conversation.turn_coaching import hospital_demo
    if hospital_demo(session):
        # Use only the embedded practice dataset, never workspace-wide commerce documents.
        rag = registry = whatsapp_client = None

    conv_manager = ConversationManager(
        rag_provider=rag,
        tool_registry=registry,
        whatsapp_client=whatsapp_client
    )

    speech_cfg = getattr(session, "speech_config", None) or {}
    vad_silence = speech_cfg.get("vad_silence_threshold_ms") or settings.effective_conversational_silence_ms
    # The agent's own pronunciation list (custom_settings.pronunciations) is applied to everything this call says.
    try:
        _cs = speech_cfg.get("custom_settings") if isinstance(speech_cfg, dict) else None
        _prons = (_cs or {}).get("pronunciations") if isinstance(_cs, dict) else None
        if isinstance(_prons, list) and hasattr(tts, "__dict__"):
            tts.pronunciation_overrides = _prons
            if getattr(tts, "fallback", None) is not None and hasattr(tts.fallback, "__dict__"):
                tts.fallback.pronunciation_overrides = _prons
    except Exception:
        pass

    return SpeechToSpeechEngine(
        session=session,
        vad_provider=vad,
        stt_provider=stt,
        llm_provider=llm,
        tts_provider=tts,
        conversation_manager=conv_manager,
        min_silence_duration_ms=float(vad_silence),
        structured_input_silence_ms=settings.structured_input_silence_ms,
        min_barge_in_duration_ms=settings.barge_in_confirmation_ms,
        barge_in_min_confidence=settings.barge_in_min_confidence,
        barge_in_min_rms=settings.barge_in_min_rms,
    )


@router.websocket("/ws/voice")
@router.websocket("/ws/audio")
async def voice_websocket_endpoint(websocket: WebSocket):
    """Realtime full-duplex WebSocket connection for local microphone/audio streaming."""
    settings = get_settings()
    if settings.is_production and not is_authorized(websocket.headers, settings):
        await websocket.close(code=1008)
        return
    await websocket.accept()
    manager = get_session_manager()
    session: Optional[SessionState] = None
    engine: Optional[SpeechToSpeechEngine] = None
    writer_task: Optional[asyncio.Task] = None

    async def event_writer_loop(q: asyncio.Queue[SessionEvent]):
        """Pushes internal engine events down the WebSocket to the client."""
        while True:
            try:
                event = await q.get()
                if session:
                    if event.event in (EventType.RESPONSE_CANCELLED, EventType.AUDIO_PLAYBACK_STOP, EventType.AUDIO_FLUSH):
                        session.mark_playback_finished(force=True)
                    elif event.event in (EventType.RESPONSE_END, "response.end"):
                        session.mark_playback_finished(force=False)
                if event.event == EventType.HANDOFF_REQUESTED:
                    payload = {
                        "event": "handoff.requested",
                        "session_id": event.session_id,
                        "call_id": event.data.get("call_id") or (session.call_id if session else None),
                        "organization_id": event.data.get("organization_id") or (session.organization_id if session else None),
                        "agent_id": event.data.get("agent_id") or (session.agent_id if session else None),
                        "requested_role": event.data.get("requested_role", "admission_counselor"),
                        "requested_department": event.data.get("requested_department", "admissions"),
                        "reason": event.data.get("reason", "caller_requested_human"),
                        "confidence": float(event.data.get("confidence", 0.95)),
                        "timestamp": event.data.get("timestamp"),
                        "turn_id": event.turn_id,
                        "generation_id": event.generation_id,
                        "timestamp_ms": event.timestamp_ms,
                        "data": event.data
                    }
                elif event.event == EventType.HANDOFF_CANCELLED:
                    payload = {
                        "event": "handoff.cancelled",
                        "session_id": event.session_id,
                        "call_id": event.data.get("call_id") or (session.call_id if session else None),
                        "reason": event.data.get("reason", "caller_cancelled"),
                        "turn_id": event.turn_id,
                        "generation_id": event.generation_id,
                        "timestamp_ms": event.timestamp_ms,
                        "data": event.data
                    }
                elif event.event in (EventType.TRANSCRIPT_FINAL, "transcript.final"):
                    turn_idx = event.data.get("turn_index") if event.data.get("turn_index") is not None else (getattr(session, "turn_count", 1) if session else 1)
                    t_text = event.data.get("text", "")
                    c_id = event.data.get("call_id") or (session.call_id if session else None)
                    payload = {
                        "event": "transcript.final",
                        "session_id": event.session_id,
                        "call_id": c_id,
                        "turn_id": event.turn_id,
                        "turn_index": int(turn_idx),
                        "generation_id": event.generation_id,
                        "speaker": event.data.get("speaker", "caller"),
                        "text": t_text,
                        "timestamp_ms": event.timestamp_ms,
                        "data": event.data
                    }
                else:
                    payload = {
                        "event": event.event.value,
                        "session_id": event.session_id,
                        "turn_id": event.turn_id,
                        "generation_id": event.generation_id,
                        "timestamp_ms": event.timestamp_ms,
                        "data": event.data
                    }
                if event.event == EventType.AUDIO_OUTPUT:
                    seq_num = payload.get("data", {}).get("seq", 0)
                    if seq_num == 0 or seq_num % 50 == 0:
                        logger.info(f"[OUTBOUND_AUDIO_SENT] session_id={event.session_id} turn_id={event.turn_id} seq={seq_num}")
                await websocket.send_text(json.dumps(payload))
            except asyncio.CancelledError:
                break
            except Exception as ex:
                logger.warning(f"Error sending WS event: {ex}")
                break

    try:
        while True:
            message = await websocket.receive()
            
            # Binary Audio Chunk
            if "bytes" in message and message["bytes"]:
                raw_bytes = message["bytes"]
                if engine and session and session.is_active:
                    frame = AudioFrame(data=raw_bytes, sample_rate=session.client_sample_rate)
                    await engine.push_audio_frame(frame)
                continue

            # Text / JSON Control Frame
            if "text" in message and message["text"]:
                try:
                    payload = json.loads(message["text"])
                except json.JSONDecodeError:
                    await websocket.send_text(json.dumps({"event": "error", "message": "Invalid JSON format"}))
                    continue

                if not isinstance(payload, dict):
                    await websocket.send_json({"event": "error", "message": "Expected JSON object"})
                    continue
                event_type = payload.get("event")

                # 1. session.start
                if event_type == "session.start":
                    if engine is not None:
                        await websocket.send_json({"event": "error", "message": "Session already started"})
                        continue
                    sess_id = payload.get("session_id") or websocket.query_params.get("session_id") or generate_session_id()
                    call_id = (
                        payload.get("call_id")
                        or websocket.query_params.get("call_id")
                        or websocket.query_params.get("CallSid")
                        or websocket.headers.get("x-call-id")
                    )
                    org_id = payload.get("organization_id") or websocket.query_params.get("organization_id") or websocket.headers.get("x-organization-id")
                    agent_id = payload.get("agent_id") or websocket.query_params.get("agent_id") or websocket.headers.get("x-agent-id")
                    if not org_id or not agent_id:
                        await websocket.send_text(json.dumps({
                            "event": "error",
                            "message": "organization_id and agent_id are required"
                        }))
                        continue

                    # Backend speech_config and handoff_config mappings
                    speech_cfg = payload.get("speech_config") if isinstance(payload.get("speech_config"), dict) else {}
                    handoff_cfg = payload.get("handoff_config") if isinstance(payload.get("handoff_config"), dict) else {}

                    primary_lang = payload.get("primary_language") or speech_cfg.get("primary_language") or payload.get("language") or "en-IN"
                    resp_policy = payload.get("response_language_policy") or speech_cfg.get("response_language_policy") or "locked_with_explicit_switch"
                    allowed_switches = payload.get("allowed_switch_languages") or speech_cfg.get("allowed_switch_languages")
                    lang = primary_lang
                    try:
                        sr, max_call_duration_seconds = validate_session_start({
                            **payload, "session_id": sess_id, "call_id": call_id,
                            "organization_id": org_id, "agent_id": agent_id,
                        })
                    except FrameValidationError as exc:
                        await websocket.send_json({"event": "error", "message": str(exc)})
                        continue
                    template_type = payload.get("template_type") or payload.get("template", "education")
                    raw_biz = payload.get("business_name") or payload.get("institution_name")
                    if raw_biz and isinstance(raw_biz, str) and raw_biz.strip():
                        biz_name = raw_biz.strip()
                    elif org_id == "org_apex_univ":
                        biz_name = "Apex University"
                    else:
                        biz_name = "your institution"
                    agent_name = payload.get("agent_name") or getattr(settings, "agent_name", "Callwise")
                    greeting_msg = payload.get("greeting_message") or speech_cfg.get("welcome_message") or payload.get("welcome_message")
                    goodbye_msg = payload.get("goodbye_message") or speech_cfg.get("goodbye_message") or payload.get("goodbye_message")
                    sys_prompt = payload.get("system_prompt")
                    brand = brand_from_agent_name(agent_name)
                    if brand:
                        biz_name = brand
                    custom = speech_cfg.get("custom_settings")
                    raw_voice = payload.get("agent_voice")
                    if not isinstance(raw_voice, dict):
                        raw_voice = custom.get("agent_voice") if isinstance(custom, dict) else None
                    picked = parse_agent_voice(raw_voice)
                    agent_name, sys_prompt, greeting_msg, _ = apply_spoken_name(picked, agent_name, sys_prompt, greeting_msg)

                    allow_barge_in = payload.get("allow_barge_in", speech_cfg.get("allow_barge_in", True))

                    payload_voice_id = payload.get("voice_id")
                    if isinstance(payload_voice_id, str):
                        payload_voice_id = payload_voice_id.strip() or None

                    speech_cfg_voice = speech_cfg.get("voice_id") if isinstance(speech_cfg, dict) else None
                    if isinstance(speech_cfg_voice, str):
                        speech_cfg_voice = speech_cfg_voice.strip() or None

                    settings_voice_id = getattr(settings, "voice_id", None)
                    if isinstance(settings_voice_id, str):
                        settings_voice_id = settings_voice_id.strip() or None

                    session_voice_id = payload_voice_id or speech_cfg_voice or settings_voice_id

                    ambient_profile = payload.get("ambient_profile") or speech_cfg.get("ambient_profile")
                    ambient_enabled = payload.get("ambient_enabled", speech_cfg.get("ambient_enabled"))

                    call_direction = str(payload.get("call_direction") or websocket.query_params.get("call_direction") or "inbound")
                    callback_reason = payload.get("callback_reason") or speech_cfg.get("callback_reason")
                    callback_topic = payload.get("callback_topic") or speech_cfg.get("callback_topic")
                    callback_context_summary = payload.get("callback_context_summary") or speech_cfg.get("callback_context_summary")
                    is_demo_call = bool(payload.get("is_demo_call", speech_cfg.get("is_demo_call", False)))
                    visitor_name = payload.get("visitor_name") or speech_cfg.get("visitor_name")
                    concise_greeting = bool(payload.get("concise_greeting", speech_cfg.get("concise_greeting", False)))
                    session = await manager.create_session(
                        session_id=sess_id,
                        organization_id=org_id,
                        agent_id=agent_id,
                        call_id=call_id,
                        call_direction=call_direction,
                        language=lang,
                        primary_language=primary_lang,
                        response_language_policy=resp_policy,
                        allowed_switch_languages=list(allowed_switches) if allowed_switches else ["en-IN", "hi-IN", "te-IN"],
                        client_sample_rate=sr,
                        template_type=template_type,
                        business_name=biz_name,
                        institution_name=biz_name,
                        agent_name=agent_name,
                        voice_id=session_voice_id,
                        agent_voice=raw_voice,
                        voice_plan=str(payload.get("voice_plan") or "standard").strip().lower(),
                        spoken_gender=picked.persona_gender if picked else None,
                        ambient_enabled=ambient_enabled,
                        ambient_profile=ambient_profile,
                        greeting_message=greeting_msg,
                        goodbye_message=goodbye_msg,
                        system_prompt=sys_prompt,
                        speech_config=speech_cfg or None,
                        handoff_config=handoff_cfg or None,
                        allow_barge_in=bool(allow_barge_in),
                        max_call_duration_seconds=int(max_call_duration_seconds) if max_call_duration_seconds else None,
                        callback_reason=str(callback_reason) if callback_reason else None,
                        callback_topic=str(callback_topic) if callback_topic else None,
                        callback_context_summary=str(callback_context_summary) if callback_context_summary else None,
                        is_demo_call=is_demo_call,
                        visitor_name=str(visitor_name) if visitor_name else None,
                        concise_greeting=concise_greeting,
                    )

                    engine = build_default_engine(session)
                    await engine.start()
                    logger.info(
                        f"[INBOUND_SESSION_STARTED] session_id={session.session_id} "
                        f"call_id={session.call_id} org_id={session.organization_id} "
                        f"agent_id={session.agent_id} lang={session.language}"
                    )
                    writer_task = asyncio.create_task(event_writer_loop(engine.queues.event_out_queue))

                    await websocket.send_text(json.dumps({
                        "event": "session.ready",
                        "session_id": sess_id,
                        "call_id": call_id,
                        "status": "ready"
                    }))

                # 2. audio.input (Base64 encoded PCM16)
                elif event_type == "audio.input":
                    if not engine or not session:
                        await websocket.send_text(json.dumps({"event": "error", "message": "Session not initialized"}))
                        continue

                    raw_data = payload.get("data") or payload.get("audio", "")
                    if isinstance(raw_data, dict):
                        data_b64 = raw_data.get("data") or raw_data.get("audio") or ""
                        seq = raw_data.get("seq", payload.get("seq", 0))
                    else:
                        data_b64 = raw_data
                        seq = payload.get("seq", 0)

                    if data_b64 and isinstance(data_b64, str):
                        frame = AudioCodec.base64_to_frame(data_b64, sample_rate=session.client_sample_rate, seq=seq)
                        await engine.push_audio_frame(frame)

                # 3. handoff.acknowledged
                elif event_type == "handoff.acknowledged":
                    if engine and session:
                        status_val = payload.get("status", "resolving_target")
                        hold_media = payload.get("hold_media", True)
                        await engine.handle_handoff_acknowledged(status=status_val, hold_media=hold_media)

                # 4. handoff.fallback
                elif event_type == "handoff.fallback":
                    if engine and session:
                        reason_val = payload.get("reason", "NO_ELIGIBLE_STAFF")
                        prompt_inst = payload.get("prompt_instruction")
                        await engine.handle_handoff_fallback(reason=reason_val, prompt_instruction=prompt_inst)

                # 5. session.end
                elif event_type == "session.end":
                    if session:
                        reason = payload.get("reason", "normal")
                        if reason == "transferred_to_human":
                            session.handoff_state = HandoffStateEnum.TRANSFERRED
                        from app.session.contract import (
                            format_lead_extracted_payload,
                            format_call_summary_payload,
                            extract_session_post_call_artifacts,
                        )
                        lead, summary, candidates = extract_session_post_call_artifacts(session)
                        blocked = session.compliance and session.compliance.data_collection_blocked
                        if blocked:
                            lead = {}
                            summary["follow_up_recommended"] = False
                        if not blocked:
                            from app.conversation.turn_coaching import enrich
                            enrich(session, lead, summary)
                        session.extracted_lead = lead
                        session.call_summary = summary.get("key_outcome") or str(summary)
                        
                        await websocket.send_text(json.dumps(format_lead_extracted_payload(
                            session_id=session.session_id,
                            call_id=session.call_id,
                            organization_id=session.organization_id,
                            agent_id=session.agent_id,
                            lead=lead
                        )))
                        await websocket.send_text(json.dumps(format_call_summary_payload(
                            session_id=session.session_id,
                            call_id=session.call_id,
                            organization_id=session.organization_id,
                            agent_id=session.agent_id,
                            summary=summary
                        )))

                        # WhatsApp: Preserve and dispatch post-call policy eligible candidates
                        candidates = [] if blocked else session.whatsapp_tracker.get_post_call_candidates()
                        if candidates:
                            await websocket.send_text(json.dumps({
                                "event": "whatsapp.candidates_preserved",
                                "session_id": session.session_id,
                                "call_id": session.call_id,
                                "organization_id": session.organization_id,
                                "agent_id": session.agent_id,
                                "candidates": [
                                    {
                                        "topic": c.topic.value,
                                        "confidence": c.confidence,
                                        "evidence": c.evidence,
                                        "detected_language": c.detected_language
                                    }
                                    for c in candidates
                                ]
                            }))
                            if engine and engine.conversation_manager and engine.conversation_manager.whatsapp_client:
                                for cand in candidates:
                                    try:
                                        await engine.conversation_manager._dispatch_intent_safe(
                                            session=session,
                                            topic=cand.topic,
                                            intent_type=WhatsAppIntentType.POST_CALL_POLICY_ELIGIBLE,
                                            language=cand.detected_language,
                                            knowledge_item_id=cand.knowledge_item_id
                                        )
                                    except Exception as ex:
                                        logger.warning(f"[WHATSAPP_POST_CALL] Error dispatching candidate {cand.topic}: {ex}")
                    break

    except WebSocketDisconnect:
        logger.info("WebSocket client disconnected")
    except Exception as e:
        logger.error(f"WebSocket error: {e}")
    finally:
        if writer_task and not writer_task.done():
            writer_task.cancel()
            try:
                await writer_task
            except (asyncio.CancelledError, Exception):
                pass
        if engine:
            await engine.stop()
        if session:
            await manager.close_session(session.session_id)
