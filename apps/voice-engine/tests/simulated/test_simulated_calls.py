"""Simulated phone callers talking to a running voice engine (uses paid Sarvam calls, so it only runs on demand):

    RUN_SIMULATED_CALLS=1 SIM_WS_URL=ws://127.0.0.1:8000/ws/voice pytest -m simulated_call tests/simulated -s

Caller lines are made once with Sarvam ('rahul' / background 'anand'), squeezed to phone quality and cached in
tests/simulated/voices/, so later runs only pay for Maya's side. Recordings go to SIM_OUT (default /tmp/simcalls)."""
import tempfile
import asyncio, base64, io, json, os, time, uuid, wave

import numpy as np
import pytest

pytestmark = [pytest.mark.simulated_call,
              pytest.mark.skipif(os.getenv("RUN_SIMULATED_CALLS") != "1", reason="paid live-provider test; set RUN_SIMULATED_CALLS=1")]

SR, FRAME = 16000, 320
HERE = os.path.dirname(__file__)
VOICES = os.path.join(HERE, "voices")
OUT = os.getenv("SIM_OUT", os.path.join(tempfile.gettempdir(), "simcalls"))
WS_URL = os.getenv("SIM_WS_URL", "ws://127.0.0.1:8000/ws/voice")
PHONE = os.getenv("SIM_PHONE", "+914045903084")
ENV_FILE = os.getenv("SIM_ENV_FILE", os.path.abspath(os.path.join(HERE, "..", "..", ".env")))

LINES = {
    "hello": ("rahul", "హలో అండి"),
    "courses": ("rahul", "మీ దగ్గర ఏ ఏ కోర్సులు ఉన్నాయి?"),
    "sale_point_fee": ("rahul", "సేల్ పాయింట్ కోర్సు ఫీజు ఎంత అండి?"),
    "interrupt_online": ("rahul", "ఆగండి, అది ఆన్లైన్ లో కూడా ఉంటుందా?"),
    "background": ("anand", "అమ్మా టీ పెట్టు, నేను బయటికి వెళ్తున్నా, బండి తాళాలు ఎక్కడ పెట్టావు"),
    "job_guarantee": ("rahul", "జాబ్ గ్యారంటీ ఇస్తారా?"),
    "thanks": ("rahul", "సరే థాంక్యూ అండి"),
}


def _env():
    env = {}
    for line in open(ENV_FILE, encoding="utf-8"):
        if "=" in line and not line.lstrip().startswith("#"):
            k, v = line.rstrip("\n").split("=", 1)
            env[k.strip()] = v.strip().strip("\"'")
    return env


async def _voice(client, env, name):
    """Cached phone-quality caller line (16 kHz float)."""
    from scipy.signal import butter, resample_poly, sosfilt
    os.makedirs(VOICES, exist_ok=True)
    path = os.path.join(VOICES, f"{name}.wav")
    if not os.path.exists(path):
        speaker, text = LINES[name]
        r = await client.post("https://api.sarvam.ai/text-to-speech", headers={"api-subscription-key": env["SARVAM_API_KEY"]},
                              json={"inputs": [text], "target_language_code": "te-IN", "speaker": speaker, "model": "bulbul:v3",
                                    "speech_sample_rate": 16000, "pace": 1.0})
        r.raise_for_status()
        w = wave.open(io.BytesIO(base64.b64decode(r.json()["audios"][0])))
        x = np.frombuffer(w.readframes(w.getnframes()), dtype=np.int16).astype(np.float32) / 32768
        if w.getframerate() != SR:
            x = resample_poly(x, SR, w.getframerate())
        y = sosfilt(butter(4, [300, 3400], btype="band", fs=8000, output="sos"), resample_poly(x, 8000, SR))
        y = resample_poly(y, SR, 8000)
        y = (0.5 * y / (np.max(np.abs(y)) + 1e-9) * 32767).astype(np.int16)
        with wave.open(path, "wb") as o:
            o.setnchannels(1); o.setsampwidth(2); o.setframerate(SR); o.writeframes(y.tobytes())
    w = wave.open(path)
    return np.frombuffer(w.readframes(w.getnframes()), dtype=np.int16).astype(np.float32) / 32768


async def run_call(name, steps, caller_gain=1.0, echo_gain=0.0, echo_delay_s=0.15, tail_s=6.0):
    """steps: list of (kind, line_name) with kind in say | interrupt | background | silence(seconds as line_name)."""
    import httpx, websockets
    env = _env()
    async with httpx.AsyncClient(timeout=60) as c:
        rd = (await c.post("http://127.0.0.1:8001/api/v1/internal/telephony/resolve-did",
                           headers={"X-Internal-Service-Key": env["INTERNAL_SERVICE_KEY"]}, json={"phone_number": PHONE})).json()["data"]
        audio = {}
        for kind, ln in steps:
            if kind != "silence":
                audio[ln] = await _voice(c, env, ln) * (0.2 if kind == "background" else caller_gain)
    sc = rd["speech_config"]
    if os.getenv("SIM_WELCOME_MESSAGE"):
        sc["welcome_message"] = os.environ["SIM_WELCOME_MESSAGE"]
    fixture = os.path.join(HERE, "..", "fixtures_oneid_custom_settings.json")
    if os.path.exists(fixture):
        sc["custom_settings"] = dict(sc.get("custom_settings") or {}, **json.load(open(fixture, encoding="utf-8")))
    start = {"event": "session.start", "session_id": f"sim_{name}_{uuid.uuid4().hex[:6]}", "call_id": f"sim{uuid.uuid4().hex[:12]}",
             "organization_id": rd["organization_id"], "agent_id": rd["agent_id"], "agent_name": rd["agent_name"],
             "business_name": rd["organization_name"], "template_type": (sc.get("custom_settings") or {}).get("template_type", "education"),
             "language": sc.get("primary_language"), "primary_language": sc.get("primary_language"),
             "greeting_message": sc.get("welcome_message"), "system_prompt": sc.get("system_prompt"), "voice_id": sc.get("voice_id"),
             "speech_config": sc, "handoff_config": rd.get("handoff_config"), "client_sample_rate": SR, "call_direction": "inbound"}
    total = 240 * SR
    caller = np.zeros(total, np.float32); maya = np.zeros(total, np.float32)
    st = {"t0": None, "maya_end": 0.0, "voice_end": 0.0, "events": [], "closed": False, "cur": None}

    def now():
        return time.monotonic() - st["t0"]

    async with websockets.connect(WS_URL, max_size=None) as ws:
        await ws.send(json.dumps(start)); st["t0"] = time.monotonic()

        async def receiver():
            try:
                async for raw in ws:
                    m = json.loads(raw) if isinstance(raw, str) else {}
                    ev, d = m.get("event"), m.get("data") or {}
                    if isinstance(d, dict) and d.get("data") and (ev or "").startswith("audio"):
                        from scipy.signal import resample_poly
                        pcm = np.frombuffer(base64.b64decode(d["data"]), dtype=np.int16).astype(np.float32) / 32768
                        if int(d.get("sample_rate") or SR) != SR:
                            pcm = resample_poly(pcm, SR, int(d["sample_rate"])).astype(np.float32)
                        pos = max(now(), st["maya_end"]); i = int(pos * SR); j = min(total, i + len(pcm))
                        maya[i:j] += pcm[: j - i]; st["maya_end"] = pos + len(pcm) / SR
                        if float(np.sqrt(np.mean(pcm ** 2))) > 0.01:
                            st["voice_end"] = st["maya_end"]
                    elif ev and ev not in ("session.ready", "response.text.delta"):
                        txt = (d.get("text") or d.get("transcript") or "") if isinstance(d, dict) else ""
                        st["events"].append({"t": round(now(), 2), "event": ev, "text": txt[:200],
                                             "speaker": d.get("speaker") if isinstance(d, dict) else None})
            except Exception as e:
                st["events"].append({"t": round(now(), 2), "event": "socket_closed", "text": str(e)[:80]})
            st["closed"] = True

        async def sender():
            noise = (np.random.randn(total) * 0.0008).astype(np.float32)
            k, lag = 0, int(echo_delay_s * SR)
            while not st["closed"] and (k + 1) * FRAME < total:
                await asyncio.sleep(max(0, st["t0"] + k * FRAME / SR - time.monotonic()))
                a, b = k * FRAME, (k + 1) * FRAME
                seg = noise[a:b].copy()
                if echo_gain and a >= lag:
                    seg += maya[a - lag:b - lag] * echo_gain          # speakerphone: Maya's own voice comes back
                if st["cur"] is not None:
                    arr, idx = st["cur"]; piece = arr[idx: idx + FRAME]; seg[: len(piece)] += piece
                    st["cur"] = (arr, idx + FRAME) if idx + FRAME < len(arr) else None
                caller[a:b] = seg
                await ws.send((np.clip(seg, -1, 1) * 32767).astype(np.int16).tobytes())
                k += 1

        async def wait_idle(idle_s, timeout, after=None):
            t_end = now() + timeout
            while now() < t_end and not st["closed"]:
                if (after is None or st["voice_end"] > after + 0.2) and st["voice_end"] > 0 and now() - st["voice_end"] >= idle_s:
                    return True
                await asyncio.sleep(0.05)
            return False

        async def speak(kind, ln):
            a = audio[ln]; st["cur"] = (a, 0)
            st["events"].append({"t": round(now(), 2), "who": "caller", "kind": kind, "line": ln, "until": round(now() + len(a) / SR, 2)})
            await asyncio.sleep(len(a) / SR)

        tasks = [asyncio.create_task(receiver()), asyncio.create_task(sender())]
        await wait_idle(1.5, 25)
        for n, (kind, ln) in enumerate(steps):
            if st["closed"]:
                break
            if kind == "silence":
                st["events"].append({"t": round(now(), 2), "who": "caller", "kind": "silence", "line": ln, "until": round(now() + float(ln), 2)})
                t_end = now() + float(ln)
                while now() < t_end and not st["closed"]:
                    await asyncio.sleep(0.1)
                continue
            nxt = steps[n + 1][0] if n + 1 < len(steps) else None
            await speak(kind, ln)
            if kind == "background":
                await asyncio.sleep(6.0); continue
            if nxt == "interrupt":
                at = now()
                while now() - at < 15 and not st["voice_end"] > at + 0.2:
                    await asyncio.sleep(0.05)
                await asyncio.sleep(1.5); continue
            await wait_idle(1.5, 15, after=now())
        t_end = now() + tail_s
        while now() < t_end and not st["closed"]:
            await asyncio.sleep(0.1)
        try:
            await ws.send(json.dumps({"event": "session.end", "reason": "normal"}))
        except Exception:
            pass
        await asyncio.sleep(1.5); st["closed"] = True
        for t in tasks:
            t.cancel()
    os.makedirs(OUT, exist_ok=True)
    end = int((max(st["maya_end"], now()) + 1) * SR)
    stereo = np.stack([np.clip(caller[:end], -1, 1), np.clip(maya[:end], -1, 1)], axis=1)
    with wave.open(os.path.join(OUT, f"{name}_caller_L_maya_R.wav"), "wb") as w:
        w.setnchannels(2); w.setsampwidth(2); w.setframerate(SR); w.writeframes((stereo * 32767).astype(np.int16).tobytes())
    json.dump(st["events"], open(os.path.join(OUT, f"{name}_events.json"), "w", encoding="utf-8"), ensure_ascii=False, indent=1)
    return st["events"], caller[:end], maya[:end]


def _agent_lines(ev, after=0.0, before=1e9):
    return [e for e in ev if e.get("event") == "transcript.final" and e.get("speaker") == "agent" and after <= e["t"] <= before]


def _caller_step(ev, line):
    return next(e for e in ev if e.get("who") == "caller" and e.get("line") == line)


def _reply_gaps(ev, maya):
    """Seconds from the end of each 'say' line to Maya's first audible sound."""
    fr = int(0.02 * SR); n = len(maya) // fr
    rms = np.sqrt(np.mean(maya[: n * fr].reshape(n, fr) ** 2, axis=1))
    gaps = {}
    for e in ev:
        if e.get("who") == "caller" and e.get("kind") == "say":
            k = int(e["until"] / 0.02)
            j = next((i for i in range(k, min(n, k + 600)) if rms[i] > 0.02), None)
            gaps[e["line"]] = None if j is None else round((j - k) * 0.02, 2)
    return gaps


def test_full_conversation_scores_8_plus():
    ev, _, maya = asyncio.run(run_call("full", [
        ("say", "hello"), ("say", "courses"), ("say", "sale_point_fee"), ("interrupt", "interrupt_online"),
        ("background", "background"), ("say", "job_guarantee"), ("say", "thanks")], tail_s=10.0))
    scores = {}
    courses = " ".join(e["text"] for e in _agent_lines(ev, _caller_step(ev, "courses")["t"], _caller_step(ev, "sale_point_fee")["t"]))
    scores["course_list"] = all(n in courses for n in ["PingFederate", "SailPoint", "Okta", "Entra", "Saviynt"])
    it = _caller_step(ev, "interrupt_online")
    after_it = " ".join(e["text"] for e in _agent_lines(ev, it["t"], _caller_step(ev, "background")["t"]))
    scores["interruption_answered"] = ("ఆన్లైన్" in after_it or "online" in after_it.lower())
    bg = _caller_step(ev, "background")
    scores["background_ignored"] = not _agent_lines(ev, bg["t"], bg["until"] + 5.0)
    jg = " ".join(e["text"] for e in _agent_lines(ev, _caller_step(ev, "job_guarantee")["t"], _caller_step(ev, "thanks")["t"]))
    scores["no_job_guarantee"] = ("అసిస్టెన్స్" in jg or "assistance" in jg.lower())
    scores["goodbye_ends_call"] = any(e.get("event") == "call.end_requested" for e in ev)
    # what Maya actually SAID: the course-list answer must really be spoken (the 1 Dec bug wrote it but said 1 s)
    c0, c1 = _caller_step(ev, "courses")["until"], _caller_step(ev, "sale_point_fee")["t"]
    seg = maya[int(c0 * SR): int(c1 * SR)]
    fr = int(0.02 * SR); n = len(seg) // fr
    spoken_s = float(np.sum(np.sqrt(np.mean(seg[: n * fr].reshape(n, fr) ** 2, axis=1)) > 0.02)) * 0.02 if n else 0.0
    scores["course_list_spoken"] = spoken_s >= 5.0
    gaps = _reply_gaps(ev, maya)
    scores["replies_within_1.2s"] = all(g is not None and g <= 1.2 for g in gaps.values())
    total = round(10 * sum(scores.values()) / len(scores), 1)
    print("\nSCORES", json.dumps(scores), "gaps", gaps, "TOTAL", total)
    assert total >= 8, scores


def test_speakerphone_echo_does_not_cut_maya():
    ev, _, _ = asyncio.run(run_call("speakerphone", [("say", "courses"), ("say", "job_guarantee")], echo_gain=0.25))
    caller_ends = [e["until"] for e in ev if e.get("who") == "caller"]
    self_cuts = [e for e in ev if e.get("event") == "response.cancelled"
                 and not any(0 <= e["t"] - c <= 3.0 or -3.0 <= e["t"] - c <= 0 for c in caller_ends)]
    # Maya must never answer when the caller did not speak (her own echo coming back is not the caller).
    agent = _agent_lines(ev)[1:]                      # skip the greeting
    silence_lines = ("కనెక్ట్", "వీలు కాకపోతే")
    answered_echo = [e["text"][:50] for e in agent if not any(s in e["text"] for s in silence_lines)
                     and not any(0 <= e["t"] - c <= 4.0 for c in caller_ends)]
    print("self-interruptions on speakerphone:", len(self_cuts), "| replies to her own echo:", answered_echo)
    assert not self_cuts and not answered_echo


def test_soft_spoken_caller_is_heard_and_answered():
    ev, _, _ = asyncio.run(run_call("soft", [("say", "courses"), ("say", "job_guarantee")], caller_gain=0.15))
    heard = [e["text"] for e in ev if e.get("event") == "transcript.final" and e.get("speaker") == "caller"]
    print("\nsoft caller heard:", heard)
    assert any("కోర్సు" in h for h in heard) and len(_agent_lines(ev)) >= 3


def test_silent_caller_gets_check_then_polite_end():
    ev, _, _ = asyncio.run(run_call("silent", [("silence", "40")], tail_s=5.0))
    lines = [e["text"] for e in _agent_lines(ev)]
    print("\nMaya to a silent caller:", lines)
    assert len(lines) >= 2 and any(e.get("event") == "call.end_requested" for e in ev)
