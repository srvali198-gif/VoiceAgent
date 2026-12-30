"""Local entry points for the Callwise workspace."""
from pathlib import Path
import argparse
import os
import subprocess
import sys
import shutil
from scripts.service_env import FIELDS, local_values, project, target

ROOT = Path(__file__).resolve().parent
APPS = ROOT / "apps"
PY = sys.executable
NPM = shutil.which("npm.cmd" if os.name == "nt" else "npm") or "npm"

def run(folder, *command, **settings):
    cwd = ROOT if folder == "." else APPS / ("telephony-gateway" if folder == "gateway" else folder)
    env = os.environ.copy()
    # Do not leak inherited project secrets to build tools, tests or other services.
    for service, keys in FIELDS.items():
        for key in keys:
            env.pop(key, None)
            env.pop(target(service, key), None)
    for key in ("NEXT_PUBLIC_DEMO_LOGIN_EMAIL", "NEXT_PUBLIC_DEMO_LOGIN_PASSWORD",
                "CALLWISE_SSH_HOST", "CALLWISE_SSH_KEY"):
        env.pop(key, None)
    for key in list(env):
        if key.startswith(("EXOTEL_API_KEY_", "EXOTEL_API_TOKEN_")):
            env.pop(key)
    env.update(settings)
    env.update(TELEPHONY_ENABLE_OUTBOUND_CALLS="false", ENABLE_OUTBOUND_CAMPAIGNS="false",
               TELEPHONY_OUTBOUND_KILL_SWITCH="true", OUTBOUND_KILL_SWITCH="true",
               PUBLIC_DEMO_OUTBOUND_ENABLED="false", NEXT_TELEMETRY_DISABLED="1")
    subprocess.run(command, cwd=cwd, env=env, check=True)

def main():
    parser = argparse.ArgumentParser()
    parser.add_argument("action", choices=["verify","account-check","dashboard","engine","live-engine","backend","gateway"])
    action = parser.parse_args().action
    values = {} if action in ("verify", "engine") else local_values()
    backend_port = values.get("BACKEND_PORT", "8001")
    gateway_port = values.get("GATEWAY_PORT", "8002")
    gateway = dict(PYTHONPATH=os.pathsep.join(str(p) for p in (APPS/"telephony-gateway", APPS/"telephony-gateway"/"backend")),
                   TELEPHONY_BACKEND_INTERNAL_URL=values.get("GATEWAY_BACKEND_INTERNAL_URL", f"http://127.0.0.1:{backend_port}"),
                   TELEPHONY_VOICE_ENGINE_WS_URL=values.get("TELEPHONY_VOICE_ENGINE_WS_URL", "ws://127.0.0.1:8000/ws/voice"))
    if action == "verify":
        run(".", PY, "-B", "-m", "unittest", "discover", "-s", "tests", "-p", "test_service_env.py")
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
        opts = project("dashboard", values)
        opts.setdefault("BACKEND_INTERNAL_URL", f"http://127.0.0.1:{backend_port}/api/v1")
        opts.setdefault("PUBLIC_SITE_URL", "https://callwise.in")
        run("dashboard", NPM, "run", "start", "--", "-H", "127.0.0.1", "-p",
            opts.get("PORT", "3000"), **opts)
    elif action in ("backend", "gateway"):
        opts = project(action, values)
        if action == "gateway":
            opts.update(gateway)
        else:
            opts.setdefault("TELEPHONY_GATEWAY_URL", f"http://127.0.0.1:{gateway_port}")
            opts.update(CALLBACK_ENABLED="false", MISSED_CALL_CALLBACK_ENABLED="false")
        module = "backend.app.main:app" if action == "gateway" else "app.main:app"
        run(action, PY, "-m", "uvicorn", module, "--host", "127.0.0.1",
            "--port", gateway_port if action == "gateway" else backend_port, **opts)
    else:
        flags = {"account-check":["--check"], "live-engine":["--live"], "engine":[]}
        opts = project("voice-engine", values)
        if action != "engine":
            if not Path(opts.get("TTS_ROUTING_TABLE", "")).is_file():
                opts.pop("TTS_ROUTING_TABLE", None)
        run("voice-engine", PY, "-B", "scripts/callwise.py", *flags[action], **opts)


if __name__ == "__main__":
    main()
