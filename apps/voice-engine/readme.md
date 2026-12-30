# VoiceKing-Live

Callwise handles inbound and outbound calls in English, Telugu and Hindi. It answers questions using a business’s knowledge base, collects lead details, discusses appointment availability and can request a transfer to a human.

This is the **VoiceKing-Live voice engine**. The dashboard at [callwise.in](https://callwise.in), telephony gateway, backend and Supabase database run separately.

## Local development

Follow the [workspace setup](../../README.md) before running the engine. From the workspace root, use the following PowerShell commands individually.

~~~powershell
.\.venv\Scripts\python.exe callwise.py engine
.\.venv\Scripts\python.exe callwise.py account-check
.\.venv\Scripts\python.exe callwise.py live-engine
~~~

The first command uses offline providers. The second checks the configured SSH connection. The third uses connected speech and knowledge services, which can consume credits. Stop the offline engine before switching modes. Use a trusted SSH host and keep the key outside the project. The connected launcher forwards loopback port 18001 to the API on port 8001.

## Architecture

~~~mermaid
flowchart LR
    Caller[Caller] <--> Exotel
    Exotel <--> Gateway[Telephony gateway 8002]
    Gateway <-->|Audio and session events| Engine[Voice engine 8000]
    Gateway <-->|Routing and call records| API[Backend 8001]
    Engine <-->|Knowledge and actions| API
    Engine <-->|Speech and language models| Sarvam[Sarvam AI]
    Browser[callwise.in] --> Nginx --> Dashboard[Dashboard 3000]
    Dashboard --> API
    API <--> DB[(Supabase)]
    API --> WhatsApp[WhatsApp delivery]
~~~

| Service | Responsibility |
| --- | --- |
| Dashboard | Agent settings, knowledge, campaigns, call history and account management |
| Backend | Business context, scheduling, call persistence, billing, knowledge search and follow-up delivery |
| Gateway | Exotel connection, telephone number routing, audio conversion, recording and human transfers |
| Voice engine | Per-call state, speech detection, conversation decisions, language handling and streamed replies |
| Supabase | Database, authentication and storage. VoiceKing-Live accesses knowledge through the backend. |

## Call workflow

1. **Connect.** An inbound call reaches the gateway through Exotel. For an outbound call the backend schedules the attempt and the gateway initiates telephony. The gateway resolves the organization and agent.
2. **Initialize.** The gateway sends `session.start` with call context, speech settings, language policy and agent instructions. The engine validates the identifiers and replies with `session.ready`.
3. **Listen.** Silero voice activity detection and turn management identify speech, pauses and interruptions. Sarvam STT transcribes incoming audio. Session settings guide language selection and switching.
4. **Decide.** The conversation router handles simple requests. Other turns combine history, agent instructions and retrieved tenant knowledge. The agent can capture an alternate number, discuss available time slots, request a callback or escalate to a human.
5. **Speak.** The language model streams text. Optional response checks review claims before speech. The synthesizer selects a voice and returns audio in chunks. When a caller interrupts, the engine cancels stale playback and preserves completed transcripts. Missing ambience assets fall back to clean speech.
6. **Close.** On `session.end`, the engine prepares summary and lead events. The gateway and backend handle storage, recording, follow-up and credits. Verify those results in an end-to-end call.

## API and event contract

| Endpoint | Purpose |
| --- | --- |
| `GET /health` | Service identity and active session count |
| `GET /ready` | Warm-up status. HTTP 503 indicates pending readiness. |
| `GET /metrics` | Turn latency measurements |
| `WS /ws/voice` or `WS /ws/audio` | Bidirectional JSON audio and session events |

Connect to `ws://127.0.0.1:8000/ws/voice` for local testing. This example uses synthetic identifiers for offline mode.

~~~json
{
  "event": "session.start",
  "session_id": "demo-session",
  "call_id": "demo-call",
  "organization_id": "demo-org",
  "agent_id": "demo-agent",
  "language": "en-IN",
  "client_sample_rate": 16000
}
~~~

- Supply both organization and agent IDs. Keep the call and session identifiers stable across events. The engine can generate the session ID.
- After `session.ready`, send `audio.input` with base64 PCM16 in `data` and a sequence number in `seq`. The common format is 16 kHz mono with 20 ms frames.
- Preserve `transcript.final` text, speaker, language, turn ID and one-based `turn_index`. Each new caller turn advances the index, including after interruptions.
- The gateway handles `handoff.requested` and responds with `handoff.acknowledged` or `handoff.fallback`. Send `session.end` on hang-up and collect `call.summary` and any `lead.extracted` events.

See [WebSocket handling](app/api/websocket.py), [event formats](app/session/contract.py) and [session state](app/session/state.py) for field-level behavior.

### Backend requests

The engine authenticates internal requests with `X-Internal-Service-Key`.

| Action | Backend POST path |
| --- | --- |
| Retrieve knowledge | `/api/v1/internal/knowledge/retrieve` |
| Submit WhatsApp intent | `/api/v1/organizations/{organization_id}/calls/{call_id}/whatsapp-intents` |
| Request a callback | `/api/v1/organizations/{organization_id}/calls/{call_id}/callbacks` or the organization-level callbacks route |

Knowledge queries carry the organization, agent, text and retrieval options. Treat missing or rejected results as unverified. WhatsApp follow-ups depend on configured topics and approved templates. Keep the same idempotency key across retries. The client handles HTTP 200, 201 and 202, avoids retries on client errors and limits retries on server errors. Confirm final delivery in the backend.

## Implementation guide

| Source | Responsibility |
| --- | --- |
| [Launcher](scripts/callwise.py), [settings](app/core/config.py), [application](app/main.py) | Startup, environment, ports and browser origins |
| [Session](app/session), [pipeline](app/pipeline) | Call state, turn timing, cancellation, queues and interruptions |
| [Audio](app/audio), [VAD](app/vad), [STT](app/stt) | Audio conversion, speech detection and transcription |
| [Conversation](app/conversation), [templates](app/templates) | Greetings, language, routing, prompts and time slots |
| [Knowledge](app/rag), [LLM](app/llm), [response checks](app/brain) | Retrieval, generated answers and speaking rules |
| [TTS](app/tts), [assets](assets) | Voices, pronunciation, synthesis, caching and ambience |
| [Tools](app/tools), [WhatsApp](app/whatsapp), [intelligence](app/intelligence) | Actions, topic detection, lead extraction and summaries |
| [Tests](tests), [scripts](scripts) | Regression coverage and local clients |

### Configuration

The settings class reads the project-root `.env`. Process environment variables take priority. Some switches are read directly from the process environment. Set them before launch. The YAML in `configs/default.yaml` is a reference.

- **Speech** — `STT_PROVIDER`, `LLM_PROVIDER` and `TTS_PROVIDER` select the provider chain. The connected configuration checked in December 2026 used `saaras:v3`, `sarvam-105b-conversations` and `bulbul:v4-flash`. Test per-language voice and pace changes with greetings, short replies and interruptions.
- **Knowledge** — `RAG_ENDPOINT`, `RAG_USE_MOCK` and `RAG_TIMEOUT_SECONDS` control retrieval. The connected launcher selects a loopback SSH tunnel.
- **Credentials** — keep private keys, environment backups, call data and archives out of commits and builds. The launcher loads selected service settings in memory over SSH. The backend handles knowledge queries. The deployed engine also uses server-side Supabase settings to record compliance events.

### Response checks and speaking rules

`RESPONSE_BRAIN_ENABLED` enables pre-speech checks for unsupported promises, offers, prices, restricted advice and blocked phrases. The checker can replace risky claims with a request for team confirmation. Test refusals separately from affirmative promises.

`RESPONSE_BRAIN_SKILLS` adds five [prompt resources](app/brain/skills) in the order defined in [skills.py](app/brain/skills.py). They cover reasoning, persuasion, value, caller mood and pronunciation. The loader avoids duplicating guidance already present in an advisor prompt. Restart after changing cached prompts.

Both switches default to off. Per-agent `custom_settings.response_brain` supports `enabled`, `skills`, `allowed_phrases`, `blocked_phrases`, localized `confirm` text and `learn`. Learned lessons guide style. Agent instructions and verified facts take priority.

## Testing and troubleshooting

Run these commands from the voice-engine directory. The second command focuses on response checks.

~~~powershell
..\..\.venv\Scripts\python.exe -X utf8 -m pytest tests -q -m "not simulated_call"
..\..\.venv\Scripts\python.exe -X utf8 -m pytest tests\test_response_brain.py -q
~~~

With the engine running, use a second PowerShell window in the voice-engine directory. Install sounddevice for microphone input. Choose the simulated client or microphone client.

~~~powershell
..\..\.venv\Scripts\python.exe -X utf8 scripts\local_test_client.py
..\..\.venv\Scripts\python.exe -X utf8 scripts\local_test_client.py --mic
~~~

The paid simulated-call suite requires `RUN_SIMULATED_CALLS=1` and the `simulated_call` marker. Review its endpoint, account and test data first.

| Symptom | First checks |
| --- | --- |
| Startup fails | Use the Windows interpreter, run `pip check` and check port 8000. |
| SSH check fails | Verify the key path, known host, server reachability and availability of local port 18001. |
| Mock or incomplete answers | Check the launch mode, organization and agent IDs. Verify knowledge with an approved fixture. |
| Silent or incorrect voice | Check model, language, speaker, provider health and cache location. |
| Missing transcript or summary | Trace the call ID, session ID and turn indices through gateway and backend logs. Confirm the end event. |

## Production, staging and recovery

Production uses systemd services `callwise-voice-engine`, `callwise-gateway`, `callwise-backend` and `callwise-dashboard`, with nginx and the gateway tunnel. The engine runs from `/opt/callwise/voice-engine`. Settings are under `/opt/callwise/env` in `voice-engine.env`, `shared.secrets.env` and `voice-engine.secrets.env`.

1. **Stage separately.** Isolate storage, database, credentials and test numbers.
2. **Verify call behavior.** Test inbound and outbound sessions, supported languages, interruptions, transfers, duplicate events, transcript ordering, summaries and tenant isolation. Confirm recordings and credits in the backend. Include failed calls and missing knowledge.
3. **Prepare recovery.** Check free space and preserve the current release target and configuration. For database changes, review migration order in the backend repository, back up schema and data and rehearse restoration in isolation.
4. **Get approval before pushing or deploying.** Use a versioned release. Verify health, readiness and a controlled call. If verification fails, restore the previous release target and compatible configuration, restart the affected service and repeat the checks. Handle any database rollback using its tested recovery plan.
