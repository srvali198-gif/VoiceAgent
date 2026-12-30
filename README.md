# Callwise AI | VoiceKing-Live

**[Open the live Callwise AI dashboard](https://callwise.in/dashboard/agents)** · [Callwise website](https://callwise.in/)

Sign in with your Callwise account to view the agents and call history for your workspace.

Callwise manages voice agents, workspace knowledge and call history. An incoming Exotel call reaches the gateway, which asks the API for the assigned workspace and agent. The voice engine transcribes audio, retrieves business facts and streams replies. The gateway returns session events to the API for call history, recording access and follow-up.

[Architecture](docs/architecture.md) | [Deployment and recovery](docs/operations.md) | [Staging configuration](compose.yaml)

## Source map

| Service | Local port | Main files |
| --- | --- | --- |
| [Dashboard](apps/dashboard/src/app/dashboard) | 3000 | Next.js pages, agent settings, knowledge and call review |
| [Backend](apps/backend/app/api/v1) | 8001 | FastAPI routes, authorization, agent versions, credits and database access |
| [Gateway](apps/telephony-gateway/backend/app/services/telephony) | 8002 | Exotel streams, number lookup, audio conversion and handoff |
| [Voice engine](apps/voice-engine/readme.md) | 8000 | Turn detection, language selection, provider routing and response checks |

## Local Windows setup

Run these commands in PowerShell from this directory. Use Python 3.14, Node.js 24 and npm. Keep the three service requirement files separate for deployment. The local launcher shares one Python environment and uses the backend test runner versions.

~~~powershell
py -3.14 -m venv .venv
.\.venv\Scripts\python.exe -m pip install -r requirements-local.txt
.\.venv\Scripts\python.exe -m pip check
npm.cmd ci --prefix apps/dashboard
.\.venv\Scripts\python.exe callwise.py verify
.\.venv\Scripts\python.exe callwise.py engine
~~~

The engine runs offline with mock providers. Check [health](http://127.0.0.1:8000/health) and [readiness](http://127.0.0.1:8000/ready). See the [engine guide](apps/voice-engine/readme.md) for the WebSocket contract and provider options.

## Single environment file

The workspace launcher reads a private `.env` from the repository root or, if absent, `~/.ssh/Callwise-Production-Env/.env`. It uses one file at a time. Copy [the template](.env.example) to the repository root as `.env` for isolated local testing. Keep the file out of Git. Use literal values without variable substitution. Offline verification and mock mode skip the file.

[Service settings](scripts/service_env.py) map BACKEND_PORT, DASHBOARD_PORT, GATEWAY_PORT and VOICE_ENGINE_PORT to PORT. DASHBOARD_BACKEND_INTERNAL_URL includes /api/v1 and GATEWAY_BACKEND_INTERNAL_URL points to the API root. Each service gets only its listed keys. Never load all settings into a shell or expose credentials through NEXT_PUBLIC variables. Restart affected services after edits.

## Integrated testing

Prepare an isolated database and configure the services before starting them. The launcher disables outbound campaigns and demo dialing. Use synthetic workspaces and numbers for testing.

- Dashboard: set SUPABASE_URL and SUPABASE_PUBLISHABLE_KEY in the single private file. Keep service-role keys outside the dashboard. Configure BACKEND_INTERNAL_URL and PUBLIC_SITE_URL per deployment.
- Backend: set DATABASE_URL, Supabase settings and INTERNAL_SERVICE_KEY. See [backend settings](apps/backend/app/core/config.py). For agent-specific voice access, copy apps/backend/voice_access.example.json to apps/backend/voice_access.json and map organization IDs to approved agent ID lists. Keep that file private.
- Gateway: configure authorized Exotel account credentials, number routes and webhook authentication in the environment. See [gateway settings](apps/telephony-gateway/backend/app/services/telephony/config.py). Use the same internal service key as the API.
- Voice engine: configure speech credentials in the private file. The optional account-check and live-engine commands require a privately configured OpenSSH alias named `callwise-production` and a trusted host key. Keep the connection details in your personal SSH config. Offline development needs no server access. Connected sessions can consume provider credits.

Build the dashboard with npm.cmd run build --prefix apps/dashboard. The build downloads Google Fonts. Start each service in a separate terminal with the engine already running.

~~~powershell
.\.venv\Scripts\python.exe callwise.py backend
.\.venv\Scripts\python.exe callwise.py gateway
.\.venv\Scripts\python.exe callwise.py dashboard
~~~

Open [the local dashboard](http://127.0.0.1:3000). Publish a test voice, start a fresh session and check the greeting, selected voice, knowledge scope, interruption handling, transcript ordering, recording authorization and credit entries. The offline verification command does not place calls or test real provider accounts.

## Release checklist

1. Compare all four service revisions with the deployed release. Review schema changes in apps/backend/migrations before applying them. Keep the gateway migration set separate.
2. Run the offline checks and dashboard production build, then exercise a complete staging call with isolated credentials.
3. Back up configuration and database state. Preserve per-workspace access settings and record a rollback target for each service.
4. Deploy only the selected release during an idle window. Verify service health, routing and a controlled call. Restore the previous compatible release if a check fails.

Keep keys, account overrides, recordings, runtime caches, backups and customer exports outside Git.

