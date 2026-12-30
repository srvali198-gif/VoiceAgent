"""Local entry points for the Callwise workspace."""
from pathlib import Path
import argparse
import os
import subprocess
import sys
import shutil

ROOT = Path(__file__).resolve().parent
APPS = ROOT / "apps"
PY = sys.executable
NPM = shutil.which("npm.cmd" if os.name == "nt" else "npm") or "npm"

def run(folder, *command, **settings):
    cwd = ROOT if folder == "." else APPS / ("telephony-gateway" if folder == "gateway" else folder)
    env = dict(os.environ, **settings)
    env.update(TELEPHONY_ENABLE_OUTBOUND_CALLS="false", ENABLE_OUTBOUND_CAMPAIGNS="false",
               TELEPHONY_OUTBOUND_KILL_SWITCH="true", OUTBOUND_KILL_SWITCH="true",
               PUBLIC_DEMO_OUTBOUND_ENABLED="false", NEXT_TELEMETRY_DISABLED="1")
    subprocess.run(command, cwd=cwd, env=env, check=True)

def main():
    parser = argparse.ArgumentParser()
    parser.add_argument("action", choices=["verify","account-check","dashboard","engine","live-engine","backend","gateway"])
    action = parser.parse_args().action
    gateway = dict(PYTHONPATH=os.pathsep.join(str(p) for p in (APPS/"telephony-gateway", APPS/"telephony-gateway"/"backend")),
                   TELEPHONY_BACKEND_INTERNAL_URL="http://127.0.0.1:8001",
                   TELEPHONY_VOICE_ENGINE_WS_URL="ws://127.0.0.1:8000/ws/voice")
    if action == "verify":
        run(".", PY, "-B", "tests/integration/verify_exotel.py")
        run("backend", PY, "-B", "-m","pytest","-q","tests/test_outbound_configuration.py")
        run("gateway", PY, "-B", "-m","pytest","-q","backend/tests/test_canonical_telephony_contract.py",
            "backend/tests/test_webhook_did_router.py", **gateway)
        run("dashboard", NPM, "test")
        run("dashboard", "node", "--test", "tests/dashboard-live.mjs")
        run("dashboard", "node", "test-turns.mjs")
        run("voice-engine", PY, "-B", "-m", "pytest", "-q",
            "tests/unit/test_sample_continuous_speech.py", "tests/unit/test_sample_latency_and_continuity_regression.py",
            "tests/unit/test_telugu_tts_continuity.py", "tests/unit/test_mid_sentence_continuity_and_starvation.py",
            "tests/unit/test_audio_latency_continuity.py", "tests/unit/test_stall_and_cec_recovery.py")
    elif action == "dashboard":
        run("dashboard", NPM, "run","start","--","-H","127.0.0.1","-p","3000",
            BACKEND_INTERNAL_URL="http://127.0.0.1:8001/api/v1",PUBLIC_SITE_URL="https://callwise.in")
    elif action in ("backend","gateway"):
        opts = gateway if action == "gateway" else dict(TELEPHONY_GATEWAY_URL="http://127.0.0.1:8002")
        run(action, PY, "-m", "uvicorn", "app.main:app", "--host", "127.0.0.1",
            "--port", "8002" if action=="gateway" else "8001", **opts)
    else:
        flags = {"account-check":["--check"],"live-engine":["--live"],"engine":[]}
        run("voice-engine", PY, "-B", "scripts/callwise.py", *flags[action])

if __name__ == "__main__":
    main()

