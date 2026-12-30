// Safe access to environment variables with development defaults and fallback flags

export const ENV = {
  // Backend REST API Base URL (FastAPI Backend - Edu-Voice-AI via Next.js BFF Proxy)
  API_BASE_URL: process.env.NEXT_PUBLIC_API_BASE_URL || "/api/backend",

  // Telephony Gateway Endpoint (Exotel/SIP Call Controller)
  TELEPHONY_API_URL: process.env.NEXT_PUBLIC_TELEPHONY_API_URL || "/api/backend/telephony",

  // WebSocket Server URL for live calls and telemetry
  WS_URL: process.env.NEXT_PUBLIC_WS_URL || "ws://localhost:8000/ws",

  // Voice Engine Server URL (STT/TTS/LLM Real-time Audio Stream)
  VOICE_ENGINE_URL: process.env.NEXT_PUBLIC_VOICE_ENGINE_URL || "ws://localhost:8080/ws",

  // Mock Fallback Flag: Strictly disabled for real V1 inbound production runtime
  USE_MOCK_FALLBACK: false,

  // Tenant Storage Keys (Zero credentials or tokens stored in browser)
  ORG_ID_KEY: "swaram_active_org_id",
  USER_KEY: "swaram_user",
};
