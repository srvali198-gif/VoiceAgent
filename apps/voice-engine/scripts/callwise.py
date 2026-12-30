"""Start Callwise on the laptop, optionally using production speech and knowledge."""
import argparse
import os
from pathlib import Path
import subprocess
import sys
from contextlib import contextmanager

import httpx
import uvicorn

ROOT = Path(__file__).resolve().parents[1]
BACKEND = "http://127.0.0.1:18001"


@contextmanager
def callwise_backend():
    """Keep the loopback tunnel open for the lifetime of the engine."""
    if not all(os.getenv(key) for key in ("SARVAM_API_KEY", "INTERNAL_SERVICE_KEY")):
        raise SystemExit("Run the workspace launcher with the combined .env")
    command = [
        "ssh", "-T", "-o", "BatchMode=yes", "-o", "IdentitiesOnly=yes",
        "-o", "StrictHostKeyChecking=yes", "-o", "ExitOnForwardFailure=yes",
        "-o", "ConnectTimeout=12", "-o", "ServerAliveInterval=20",
        "-L", "127.0.0.1:18001:127.0.0.1:8001", "callwise-production",
        "echo CALLWISE_READY && cat >/dev/null",
    ]
    with subprocess.Popen(command, stdin=subprocess.PIPE, stdout=subprocess.PIPE,
                          text=True, encoding="utf-8") as tunnel:
        try:
            if not any(line.strip() == "CALLWISE_READY" for line in tunnel.stdout):
                raise SystemExit("Callwise SSH tunnel unavailable")
            with httpx.Client(trust_env=False, timeout=10) as client:
                client.get(BACKEND + "/health").raise_for_status()
            os.environ.update(STT_PROVIDER="sarvam", LLM_PROVIDER="sarvam", TTS_PROVIDER="sarvam",
                              RAG_USE_MOCK="false", RAG_TIMEOUT_SECONDS="3",
                              RAG_ENDPOINT=BACKEND + "/api/v1/internal/knowledge/retrieve")
            yield
        finally:
            tunnel.stdin.close()
            try:
                tunnel.wait(timeout=5)
            except subprocess.TimeoutExpired:
                tunnel.terminate()


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--live", action="store_true", help="Use Callwise Sarvam and backend accounts")
    parser.add_argument("--check", action="store_true", help="Check SSH and backend health then exit")
    args = parser.parse_args()
    os.chdir(ROOT)
    sys.path.insert(0, str(ROOT))
    cache = ROOT / "data" / ("callwise-live" if args.live else "callwise-offline")
    os.environ.update(TTS_CACHE_DIR=str(cache / "tts_cache"),
                      GREETING_AUDIO_DIR=str(cache / "greetings"),
                      GOLDEN_AUDIO_DIR=str(cache / "golden"),
                      FALLBACK_AUDIO_DIR=str(cache / "fallback"))
    os.environ.update(SERVICE_CANARY="false", STARTUP_WARMUP="false", WHATSAPP_ENABLED="false",
                      CALLWISE_DISABLE_CALLBACKS="true", ENABLE_STARTUP_TTS_PRECACHE="false")
    os.environ.pop("ELEVENLABS_API_KEY", None)
    if args.live or args.check:
        with callwise_backend():
            if args.check:
                from app.core.config import get_settings
                settings = get_settings()
                if settings.rag_use_mock or not settings.sarvam_api_key:
                    raise SystemExit("Live settings were not loaded")
                print("Callwise backend healthy. Sarvam and internal credentials loaded.")
                return
            uvicorn.run("app.main:app", host="127.0.0.1", port=int(os.getenv("PORT", "8000")))
    else:
        os.environ.update(STT_PROVIDER="mock", TTS_PROVIDER="mock", LLM_PROVIDER="mock",
                          RAG_USE_MOCK="true", SARVAM_API_KEY="", ELEVENLABS_API_KEY="",
                          INTERNAL_SERVICE_KEY="")
        uvicorn.run("app.main:app", host="127.0.0.1", port=int(os.getenv("PORT", "8000")))


if __name__ == "__main__":
    main()
