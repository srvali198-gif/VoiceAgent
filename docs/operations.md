# Callwise release and recovery

## Map the repository to the systemd host

The server uses one release link per service under /opt/callwise. Keep the links and service names stable. The repository can change independently of these operating paths.

| Source | Link under /opt/callwise | Run from that directory | Port |
| --- | --- | --- | --- |
| apps/backend | backend | uvicorn app.main:app | 8001 |
| apps/dashboard | dashboard | node .next/standalone/server.js | 3000 |
| apps/telephony-gateway | gateway | uvicorn backend.app.main:app | 8002 |
| apps/voice-engine | voice-engine | uvicorn app.main:app | 8000 |

Use loopback bindings behind the existing reverse proxy and gateway tunnel. The dashboard systemd working directory is dashboard/.next/standalone. Keep Python environments separate on the server. Never run both systemd and Compose on these same ports.

## Production settings

Use /etc/callwise/.env owned by root with mode 0600. Each callwise service has a systemd drop-in that clears old EnvironmentFile directives, reads this file, and prefixes the original ExecStart with /usr/bin/python3 -IS /etc/callwise/service_env.py SERVICE. Install the reviewed scripts/service_env.py there with root ownership. The wrapper filters keys before executing the original command. Keep the routing JSON and runtime data in place. SSH client settings belong only on the laptop. Dashboard build credentials are excluded from runtime.

Use sudoedit /etc/callwise/.env for changes. Check for active sessions before restarting affected units. Restart the gateway last and check health, readiness and the dashboard. The laptop and server copies are independent. Never print the resolved environment or commit it.

## Stage without production traffic

1. Run the checks in the [workspace guide](../README.md). Run python scripts/package_release.py from a reviewed index. The resulting source archive and SHA-256 file are in dist. Record the digest in the release approval. The archive excludes local secrets, built assets, operating data and systemd configuration.
2. On a separate staging machine, prepare one private .env at the project root from .env.example. Use a separate test database, matching internal service keys across the Python services, isolated provider accounts and test numbers. Keep this file private. Set GATEWAY_DATABASE_URL separately if a staging gateway needs database access. Add account-specific Exotel credentials to the backend for recording retrieval as needed.
3. Validate the Compose topology with docker compose config --no-env-resolution --quiet. Once test settings are installed, use docker compose config --quiet and docker compose up --build --wait. The staging file binds loopback only and disables outbound dialing. Check python scripts/health.py on the host. A valid Compose file alone does not demonstrate that images start.
4. Verify authentication, denied cross-workspace requests, publishing a voice, incoming audio, interruption, hang-up, transcript turns, recording playback, credits and safe retries. Never use the production phone routes for a staging test. Stop the stack with docker compose down without removing volumes.

## Prepare a systemd release

- Run bash scripts/release-check.sh on the host from the extracted checkout. Save the printed link targets privately. Stop if a unit is inactive, health fails, or free disk is below 2 GiB or 10%. Check additional space for extraction, dependencies, backups and rollback. Keep at least one known working release for each service.
- Take an encrypted database backup or confirm a recent restore point and test its restore separately. Save the current environment, unit files and access policies outside the release. Review migrations by service. The gateway and API migration numbering overlaps. Do not run both sets automatically.
- Verify the received archive against the approved digest and extract into a new versioned directory under /opt/callwise/releases. Never unpack over a running service. Use a compatible Linux build host for npm ci and npm run build. Include .next/static and public under the standalone dashboard directory. Do not copy Windows node_modules or environments.
- Prepare each service's dependencies independently. Preserve the existing private runtime files where applicable. Mount or provision backend/voice_access.json, backend/app/api/v1/internal/fast_inbound.json and voice-engine/app/conversation/coached_routes.json relative to their service locations. Review agent and workspace mappings before rollout. For Compose, mount each private file read-only at its corresponding path under /app. Never commit these files.
- Use the current service account and permissions. Confirm the server has the required environment variables and writable cache paths. Compare deployed revisions against the new source, especially voice routing, response timing, call reviews and gateway contracts.

## Cutover and recovery

1. Drain calls and pause new traffic. Verify there are no active sessions or in-flight campaign jobs. Record the current release paths, database version and dependency versions.
2. Switch each affected link atomically to the prepared service directory. Restart only affected units in dependency order, starting with backend and voice engine, then gateway and dashboard. Keep traffic paused during incompatible changes.
3. Repeat the preflight. Check login and the public gateway, then make an approved test call per affected route. Verify the correct workspace and voice, ordered caller and agent turns, and actual authenticated playback. Reopen traffic only after success.
4. If checks fail, keep traffic paused, restore the saved links, dependencies and compatible settings and restart affected services. Recheck health and call behavior. A code rollback does not undo database changes. Use a separately tested migration recovery plan.
