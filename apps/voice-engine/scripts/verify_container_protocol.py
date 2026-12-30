"""Protocol-level functional verification for Callwise Voice Engine staging container.

Tests live against the temporary container on 127.0.0.1:18010:
1. Malformed JSON handling
2. Missing required parameters in session.start
3. Premature audio.input prior to session initialization
4. Full valid session.start -> session.ready handshake
5. Audio frame streaming (both base64 audio.input and raw binary PCM frames)
6. Handoff event handling (handoff.acknowledged and handoff.fallback)
7. Session teardown via session.end with verification of lead.extracted and call.summary schemas
8. Dual-route test on /ws/audio with query-parameter CallSid fallback
"""
import asyncio
import json
import websockets
import sys

BASE_WS_URL = "ws://127.0.0.1:18010"


async def test_invalid_json():
    print("\n--- Test 1: Invalid JSON handling on /ws/voice ---")
    async with websockets.connect(f"{BASE_WS_URL}/ws/voice") as ws:
        await ws.send("INVALID_NOT_JSON")
        resp = await asyncio.wait_for(ws.recv(), timeout=3.0)
        data = json.loads(resp)
        print("Received:", data)
        assert data.get("event") == "error", f"Expected error event, got {data}"
        assert data.get("message") == "Invalid JSON format"
        await ws.close()
    print("[PASS] Invalid JSON handled correctly.")


async def test_missing_required_session_fields():
    print("\n--- Test 2: Missing required fields in session.start ---")
    async with websockets.connect(f"{BASE_WS_URL}/ws/voice") as ws:
        # Omitting organization_id and agent_id
        await ws.send(json.dumps({"event": "session.start"}))
        resp = await asyncio.wait_for(ws.recv(), timeout=3.0)
        data = json.loads(resp)
        print("Received:", data)
        assert data.get("event") == "error", f"Expected error event, got {data}"
        assert "organization_id and agent_id are required" in data.get("message", "")
        await ws.close()
    print("[PASS] Missing required fields rejected with error event.")


async def test_premature_audio_input():
    print("\n--- Test 3: Audio input before session initialization ---")
    async with websockets.connect(f"{BASE_WS_URL}/ws/voice") as ws:
        await ws.send(json.dumps({
            "event": "audio.input",
            "data": "AAAAAAAAAAAAAAAAAAAAAAAAAAAAAA=="
        }))
        resp = await asyncio.wait_for(ws.recv(), timeout=3.0)
        data = json.loads(resp)
        print("Received:", data)
        assert data.get("event") == "error", f"Expected error event, got {data}"
        assert data.get("message") == "Session not initialized"
        await ws.close()
    print("[PASS] Premature audio input rejected.")


async def test_valid_voice_session_lifecycle():
    print("\n--- Test 4: Full valid session lifecycle on /ws/voice ---")
    session_id = "sess_live_functional_01"
    call_id = "call_live_functional_01"
    org_id = "org_apex_univ"
    agent_id = "agent_admission_counselor"

    async with websockets.connect(f"{BASE_WS_URL}/ws/voice") as ws:
        # 1. session.start
        await ws.send(json.dumps({
            "event": "session.start",
            "session_id": session_id,
            "call_id": call_id,
            "organization_id": org_id,
            "agent_id": agent_id,
            "language": "en-IN",
            "client_sample_rate": 16000,
            "business_name": "Apex University",
            "agent_name": "Callwise"
        }))

        # 2. Expect session.ready
        ready_raw = await asyncio.wait_for(ws.recv(), timeout=5.0)
        ready_data = json.loads(ready_raw)
        print("Received session.ready:", ready_data)
        assert ready_data.get("event") == "session.ready"
        assert ready_data.get("session_id") == session_id
        assert ready_data.get("call_id") == call_id
        assert ready_data.get("status") == "ready"

        # 3. Stream Base64 audio chunk (silence / speech frame)
        import base64
        pcm_chunk = bytes([0] * 640)  # 20ms of 16kHz 16-bit mono silence
        b64_audio = base64.b64encode(pcm_chunk).decode("ascii")
        await ws.send(json.dumps({
            "event": "audio.input",
            "data": b64_audio,
            "seq": 1
        }))
        print("Sent Base64 audio.input frame.")

        # 4. Stream Raw Binary PCM frame
        await ws.send(pcm_chunk)
        print("Sent raw binary PCM audio frame.")

        # 5. Send handoff.acknowledged
        await ws.send(json.dumps({
            "event": "handoff.acknowledged",
            "session_id": session_id,
            "call_id": call_id,
            "status": "resolving_target",
            "hold_media": True
        }))
        print("Sent handoff.acknowledged.")

        # 6. Send handoff.fallback
        await ws.send(json.dumps({
            "event": "handoff.fallback",
            "session_id": session_id,
            "call_id": call_id,
            "reason": "NO_ELIGIBLE_STAFF",
            "prompt_instruction": "All counselors are currently assisting other applicants."
        }))
        print("Sent handoff.fallback.")

        # 7. session.end
        await ws.send(json.dumps({
            "event": "session.end",
            "session_id": session_id,
            "call_id": call_id,
            "reason": "caller_hangup"
        }))
        print("Sent session.end.")

        # 8. Drain and verify post-call artifacts
        events_received = []
        try:
            while len(events_received) < 10:
                raw_msg = await asyncio.wait_for(ws.recv(), timeout=4.0)
                msg_data = json.loads(raw_msg)
                events_received.append(msg_data)
                print(f"Post-end event received: {msg_data.get('event')}")
                if msg_data.get("event") == "call.summary":
                    break
        except asyncio.TimeoutError:
            pass

        evt_types = [e.get("event") for e in events_received]
        print(f"Total post-session events collected: {len(events_received)}: {evt_types}")

        assert "lead.extracted" in evt_types, f"lead.extracted missing in {evt_types}"
        assert "call.summary" in evt_types, f"call.summary missing in {evt_types}"

        lead_evt = next(e for e in events_received if e.get("event") == "lead.extracted")
        assert lead_evt.get("session_id") == session_id
        assert lead_evt.get("call_id") == call_id
        assert lead_evt.get("organization_id") == org_id
        assert "lead" in lead_evt and isinstance(lead_evt["lead"], dict)
        assert "data" in lead_evt and isinstance(lead_evt["data"], dict)

        summary_evt = next(e for e in events_received if e.get("event") == "call.summary")
        assert summary_evt.get("session_id") == session_id
        assert summary_evt.get("call_id") == call_id
        assert summary_evt.get("organization_id") == org_id
        assert "summary" in summary_evt and isinstance(summary_evt["summary"], (dict, str))
        assert "data" in summary_evt and isinstance(summary_evt["data"], (dict, str))

        await ws.close()
    print("[PASS] Full session lifecycle on /ws/voice completed successfully.")


async def test_audio_route_query_params():
    print("\n--- Test 5: Dual route /ws/audio with query param CallSid ---")
    org_id = "org_apex_univ"
    agent_id = "agent_admission_counselor"
    call_sid = "exotel_live_call_sid_998877"

    async with websockets.connect(f"{BASE_WS_URL}/ws/audio?CallSid={call_sid}") as ws:
        # Start session without call_id in payload; must extract from CallSid query param
        await ws.send(json.dumps({
            "event": "session.start",
            "organization_id": org_id,
            "agent_id": agent_id
        }))

        ready_raw = await asyncio.wait_for(ws.recv(), timeout=5.0)
        ready_data = json.loads(ready_raw)
        print("Received session.ready on /ws/audio:", ready_data)
        assert ready_data.get("event") == "session.ready"
        assert ready_data.get("call_id") == call_sid, f"Expected {call_sid}, got {ready_data.get('call_id')}"

        # Clean session end
        await ws.send(json.dumps({"event": "session.end"}))

        events_received = []
        try:
            while len(events_received) < 5:
                raw_msg = await asyncio.wait_for(ws.recv(), timeout=3.0)
                msg_data = json.loads(raw_msg)
                events_received.append(msg_data)
                if msg_data.get("event") == "call.summary":
                    break
        except asyncio.TimeoutError:
            pass

        evt_types = [e.get("event") for e in events_received]
        print(f"Events on /ws/audio: {evt_types}")
        assert "lead.extracted" in evt_types
        assert "call.summary" in evt_types

        await ws.close()
    print("[PASS] Dual route /ws/audio with CallSid fallback completed successfully.")


async def main():
    try:
        await test_invalid_json()
        await test_missing_required_session_fields()
        await test_premature_audio_input()
        await test_valid_voice_session_lifecycle()
        await test_audio_route_query_params()
        print("\n==========================================")
        print(">>> ALL PROTOCOL FUNCTIONAL TESTS PASSED! <<<")
        print("==========================================")
    except Exception as e:
        import traceback
        print(f"\n[FAIL] Test failure: {e}", file=sys.stderr)
        traceback.print_exc()
        sys.exit(1)


if __name__ == "__main__":
    asyncio.run(main())
