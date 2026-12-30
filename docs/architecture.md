# Callwise service boundaries

~~~mermaid
flowchart LR
    Browser --> Dashboard
    Dashboard --> API
    API <--> Supabase
    Caller <--> Exotel
    Exotel <--> Gateway
    Gateway <--> API
    Gateway <--> Engine
    Engine --> API
    Engine <--> Sarvam
    Engine <--> ElevenLabs
~~~

The API resolves phone numbers and workspace permissions. The gateway carries audio and call events. The engine retrieves approved facts from the API and sends generated audio back through the gateway. The API persists call metadata and transcripts. The dashboard requests authorized recording streams through the API.

## Change ownership

- Dashboard pages and UI tests live in apps/dashboard. Keep public assets and generated route inputs inside this application.
- HTTP contracts, authorization, schema changes and storage policies belong to apps/backend.
- Audio frames, provider callbacks and the gateway's own compatibility migrations belong to apps/telephony-gateway/backend. Keep the backend package name for Python imports.
- Speech providers, turn handling, voice tests, models and pronunciation assets belong to apps/voice-engine.
- Keep service tests beside services. Place cross-service contracts in tests/integration. Run the root launcher to verify them together.
- Keep runtime secrets in the environment. Use [the release guide](operations.md) for private mappings, systemd paths, staging and rollback.
