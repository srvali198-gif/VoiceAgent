"""Start Callwise on the laptop, optionally using production speech and knowledge."""
import argparse
import os
from pathlib import Path
import subprocess
import sys
from contextlib import contextmanager
from io import StringIO

import httpx
import uvicorn
from dotenv import dotenv_values

ROOT = Path(__file__).resolve().parents[1]
BACKEND = "http://127.0.0.1:18001"


@contextmanager
def callwise_backend():
    """Keep the loopback tunnel open for the lifetime of the engine."""
    local = dotenv_values(ROOT.parents[1] / ".env.ssh.local", interpolate=False)
    server = os.getenv("CALLWISE_SSH_HOST") or local.get("CALLWISE_SSH_HOST")
    key_path = os.getenv("CALLWISE_SSH_KEY") or local.get("CALLWISE_SSH_KEY")
    if not server or server.startswith("-") or not key_path:
        raise SystemExit("Set CALLWISE_SSH_HOST and CALLWISE_SSH_KEY for connected mode")
    key = Path(key_path).expanduser()
    if not key.is_file():
        raise SystemExit(f"SSH key missing: {key}")
    fields = ("SARVAM_API_KEY", "INTERNAL_SERVICE_KEY", "STT_MODEL", "LLM_MODEL",
              "TTS_MODEL", "TTS_SPEAKER", "TTS_TELUGU_SPEAKER", "TTS_TRANSPORT")
    command = [
        "ssh", "-T", "-i", str(key), "-o", "BatchMode=yes", "-o", "IdentitiesOnly=yes",
        "-o", "StrictHostKeyChecking=yes", "-o", "ExitOnForwardFailure=yes",
        "-o", "ConnectTimeout=12", "-o", "ServerAliveInterval=20",
        "-L", "127.0.0.1:18001:127.0.0.1:8001", server,
        f"sudo -n grep -hE '^({'|'.join(fields)})=' "
        "/opt/callwise/env/voice-engine.env /opt/callwise/env/shared.secrets.env "
        "/opt/callwise/env/voice-engine.secrets.env && echo CALLWISE_READY && cat >/dev/null",
    ]
    with subprocess.Popen(command, stdin=subprocess.PIPE, stdout=subprocess.PIPE,
                          text=True, encoding="utf-8") as tunnel:
        try:
            lines = []
            for line in tunnel.stdout:
                if line.strip() == "CALLWISE_READY":
                    break
                lines.append(line)
            else:
                raise SystemExit("Callwise SSH configuration unavailable")
            values = dotenv_values(stream=StringIO("".join(lines)), interpolate=False)
            if not all(values.get(key) for key in ("SARVAM_API_KEY", "INTERNAL_SERVICE_KEY")):
                raise SystemExit("Callwise provider or internal key missing")
            with httpx.Client(trust_env=False, timeout=10) as client:
                client.get(BACKEND + "/health").raise_for_status()
            os.environ.update({k: values[k] for k in fields if values.get(k)})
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
            uvicorn.run("app.main:app", host="127.0.0.1", port=8000)
    else:
        os.environ.update(STT_PROVIDER="mock", TTS_PROVIDER="mock", LLM_PROVIDER="mock",
                          RAG_USE_MOCK="true", SARVAM_API_KEY="", ELEVENLABS_API_KEY="",
                          INTERNAL_SERVICE_KEY="")
        uvicorn.run("app.main:app", host="127.0.0.1", port=8000)


if __name__ == "__main__":
    main()
