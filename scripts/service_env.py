"""Project one private configuration into the environment for a single service."""
import os
import sys

# Only explicitly listed variables reach each service. Never forward all of .env.
FIELDS = {
    "backend": """
        ENVIRONMENT DEBUG HOST BACKEND_PORT VERSION SUPABASE_URL SUPABASE_JWKS_URL
        SUPABASE_ANON_KEY CORS_ORIGINS PUBLIC_WEBHOOK_BASE_URL BILLING_PAGE_URL
        TELEPHONY_GATEWAY_URL VOICE_ENGINE_URL ENABLE_OUTBOUND_CAMPAIGNS OUTBOUND_KILL_SWITCH
        TELEPHONY_ENABLE_OUTBOUND_CALLS TELEPHONY_OUTBOUND_KILL_SWITCH
        PUBLIC_DEMO_OUTBOUND_ENABLED DEMO_EMERGENCY_KILL_SWITCH CALLBACK_ENABLED
        MISSED_CALL_CALLBACK_ENABLED WHATSAPP_CHATBOT_ENABLED DID_POOL DATABASE_URL
        SUPABASE_SERVICE_ROLE_KEY SARVAM_API_KEY EXOTEL_ACCOUNT_SID EXOTEL_API_KEY
        EXOTEL_API_TOKEN EXOTEL_WEBHOOK_SECRET DEMO_CHALLENGE_SECRET EXOTEL_PREMIUM_ACCOUNT_SID
        INTERNAL_SERVICE_KEY WHATSAPP_PROVIDER
    """.split(),
    "gateway": """
        ENVIRONMENT TELEPHONY_ENVIRONMENT GATEWAY_PUBLIC_HOST GATEWAY_PUBLIC_WS_SCHEME
        GATEWAY_BACKEND_INTERNAL_URL TELEPHONY_VOICE_ENGINE_WS_URL TELEPHONY_VOICE_ENGINE_ENABLED
        TELEPHONY_SIGNATURE_VERIFICATION_ENABLED TELEPHONY_ENABLE_OUTBOUND_CALLS
        TELEPHONY_OUTBOUND_KILL_SWITCH CORS_ORIGINS EXOTEL_EXOPHONE EXOTEL_BASE_URL
        HUMAN_HANDOFF_ENABLED HUMAN_HANDOFF_NUMBER DID_RESOLVE_TIMEOUT_MS
        TELEPHONY_DEFAULT_COUNTRY_CODE TELEPHONY_MAX_ACTIVE_SESSIONS
        TELEPHONY_SESSION_TIMEOUT_SECONDS TELEPHONY_MAX_SESSION_DURATION_SECONDS
        TELEPHONY_VOICE_ENGINE_SAMPLE_RATE EXOTEL_ALLOW_UNAUTHENTICATED EXOTEL_ALLOWED_IPS
        TELEPHONY_DID_RESOLVE_TIMEOUT_MS EXOTEL_PREMIUM_EXOPHONES EXOTEL_PREMIUM_BASE_URL
        EXOTEL_ACCOUNT_SID EXOTEL_API_KEY EXOTEL_API_TOKEN EXOTEL_APPLET_TOKEN
        TELEPHONY_WEBHOOK_SECRET EXOTEL_PREMIUM_ACCOUNT_SID EXOTEL_PREMIUM_API_KEY
        EXOTEL_PREMIUM_API_TOKEN INTERNAL_SERVICE_KEY GATEWAY_PORT
    """.split(),
    "dashboard": """
        NODE_ENV DASHBOARD_PORT HOSTNAME NEXT_TELEMETRY_DISABLED SUPABASE_URL
        SUPABASE_PUBLISHABLE_KEY DASHBOARD_BACKEND_INTERNAL_URL UI_PREVIEW_MOCK
        NEXT_PUBLIC_USE_MOCK_FALLBACK PUBLIC_SITE_URL
    """.split(),
    "voice-engine": """
        APP_ENV DEBUG LOG_LEVEL HOST VOICE_ENGINE_PORT SUPABASE_URL RAG_ENDPOINT RAG_USE_MOCK
        LOG_CONVERSATION_TEXT VOICE_ENGINE_CORS_ORIGINS LLM_MODEL LLM_PROVIDER STT_PROVIDER
        TTS_PROVIDER VAD_PROVIDER SAMPLE_RATE CHANNELS FRAME_DURATION_MS TTS_SPEAKER VOICE_ID
        AGENT_NAME STT_MODEL TTS_MODEL RAG_TIMEOUT_SECONDS ELEVENLABS_MODEL
        TTS_ROUTE_FIRST_AUDIO_TIMEOUT_MS ELEVENLABS_VOICE_HI ELEVENLABS_VOICE_EN TTS_ROUTING_TABLE
        SARVAM_API_KEY SUPABASE_SECRET_KEY ELEVENLABS_API_KEY INTERNAL_SERVICE_KEY
        WHATSAPP_ENABLED TTS_TELUGU_SPEAKER TTS_TRANSPORT
    """.split(),
}

def target(service, key):
    prefix = service.upper().replace("-", "_") + "_"
    if key in (prefix + "PORT", prefix + "BACKEND_INTERNAL_URL"):
        return key[len(prefix):]
    return key


def project(service, values):
    keys = list(FIELDS[service])
    if service == "backend":
        keys.extend(key for key in values if key.startswith(("EXOTEL_API_KEY_", "EXOTEL_API_TOKEN_")))
    return {target(service, key): values[key] for key in keys if values.get(key) is not None}


def local_values():
    from pathlib import Path
    from dotenv import dotenv_values
    root = Path(__file__).resolve().parents[1]
    path = root / ".env"
    if not path.exists():
        path = Path.home() / ".ssh" / "Callwise-Production-Env" / ".env"
    if not path.is_file():
        raise SystemExit("Create a private .env using .env.example")
    return dotenv_values(path, interpolate=False, encoding="utf-8-sig")


if __name__ == "__main__":
    # systemd parses the root-owned EnvironmentFile. Replace this process so
    # service signals, restart handling and MainPID continue to work normally.
    service, executable, *args = sys.argv[1:]
    settings = project(service, os.environ)
    for key in ("PATH", "LANG", "HOME", "USER", "LOGNAME", "SHELL", "TZ",
                "PYTHONPATH", "PYTHONUNBUFFERED", "PYTHONDONTWRITEBYTECODE",
                "MEMORY_PRESSURE_WATCH", "MEMORY_PRESSURE_WRITE",
                "INVOCATION_ID", "JOURNAL_STREAM", "SYSTEMD_EXEC_PID"):
        if key in os.environ:
            settings[key] = os.environ[key]
    if "--port" in args:
        args[args.index("--port") + 1] = str(int(settings["PORT"]))
    os.execve(executable, [executable, *args], settings)
