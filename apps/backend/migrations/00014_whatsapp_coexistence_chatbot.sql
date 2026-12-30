-- =============================================================================
-- 00014 WhatsApp coexistence onboarding, chatbot inbox, templates, campaigns, opt-outs
-- =============================================================================
-- Adds what the WhatsApp Business coexistence integration needs:
--   * whatsapp_conversations   one thread per (organization, customer phone); bot on/off; 24 h window
--   * whatsapp_chat_messages   every inbound / outbound / app-echo message in a thread
--   * whatsapp_templates       Meta message templates synced or created per organization
--   * whatsapp_campaigns       bulk template sends
--   * whatsapp_campaign_recipients  one row per recipient with delivery state
--   * whatsapp_opt_outs        customers who replied STOP (never messaged again by campaigns)
-- The ORM already declares WhatsAppConversation / WhatsAppTemplate but no migration created them,
-- so the existing /whatsapp/conversations and /whatsapp/templates endpoints fail without this.
-- Safe to re-run: every statement is IF NOT EXISTS. No existing column or row is changed.
-- Rollback: 00014_whatsapp_coexistence_chatbot_down.sql
-- =============================================================================

BEGIN;

-- 1. Conversations ----------------------------------------------------------------
CREATE TABLE IF NOT EXISTS public.whatsapp_conversations (
    id                 UUID PRIMARY KEY DEFAULT gen_random_uuid(),
    organization_id    UUID NOT NULL REFERENCES public.organizations(id) ON DELETE CASCADE,
    contact_phone_e164 TEXT NOT NULL,
    contact_name       TEXT,
    lead_id            UUID REFERENCES public.leads(id) ON DELETE SET NULL,
    status             TEXT NOT NULL DEFAULT 'active',      -- active | needs_human | resolved
    bot_enabled        BOOLEAN NOT NULL DEFAULT TRUE,        -- false while a staff member handles it
    assigned_user_id   UUID,
    last_inbound_at    TIMESTAMPTZ,                          -- opens the 24 h free-form reply window
    last_message_at    TIMESTAMPTZ NOT NULL DEFAULT now(),
    last_message_preview TEXT,
    unread_count       INTEGER NOT NULL DEFAULT 0,
    metadata           JSONB NOT NULL DEFAULT '{}'::jsonb,
    created_at         TIMESTAMPTZ NOT NULL DEFAULT now(),
    updated_at         TIMESTAMPTZ NOT NULL DEFAULT now(),
    CONSTRAINT uq_whatsapp_conversations_org_phone UNIQUE (organization_id, contact_phone_e164)
);
CREATE INDEX IF NOT EXISTS idx_wa_conversations_org_last ON public.whatsapp_conversations (organization_id, last_message_at DESC);

-- 2. Chat messages ----------------------------------------------------------------
CREATE TABLE IF NOT EXISTS public.whatsapp_chat_messages (
    id                  UUID PRIMARY KEY DEFAULT gen_random_uuid(),
    organization_id     UUID NOT NULL REFERENCES public.organizations(id) ON DELETE CASCADE,
    conversation_id     UUID NOT NULL REFERENCES public.whatsapp_conversations(id) ON DELETE CASCADE,
    direction           TEXT NOT NULL,                       -- inbound | outbound | echo (sent from the WhatsApp Business app)
    sender              TEXT NOT NULL,                       -- customer | bot | staff | business_app | campaign
    message_type        TEXT NOT NULL DEFAULT 'text',        -- text | template | document | location | image | audio | interactive | unsupported
    body                TEXT,
    payload             JSONB NOT NULL DEFAULT '{}'::jsonb,
    provider_message_id TEXT UNIQUE,
    status              TEXT NOT NULL DEFAULT 'received',    -- received | queued | sent | delivered | read | failed
    failure_reason      TEXT,
    created_by_user_id  UUID,
    created_at          TIMESTAMPTZ NOT NULL DEFAULT now()
);
CREATE INDEX IF NOT EXISTS idx_wa_chat_messages_conv ON public.whatsapp_chat_messages (conversation_id, created_at);

-- 3. Templates --------------------------------------------------------------------
CREATE TABLE IF NOT EXISTS public.whatsapp_templates (
    id               UUID PRIMARY KEY DEFAULT gen_random_uuid(),
    organization_id  UUID NOT NULL REFERENCES public.organizations(id) ON DELETE CASCADE,
    name             TEXT NOT NULL,
    category         TEXT NOT NULL DEFAULT 'MARKETING',      -- MARKETING | UTILITY | AUTHENTICATION
    language         TEXT NOT NULL DEFAULT 'en',
    status           TEXT NOT NULL DEFAULT 'PENDING',        -- PENDING | APPROVED | REJECTED | PAUSED | DISABLED
    components       JSONB NOT NULL DEFAULT '[]'::jsonb,
    meta_template_id TEXT,
    rejected_reason  TEXT,
    created_at       TIMESTAMPTZ NOT NULL DEFAULT now(),
    updated_at       TIMESTAMPTZ NOT NULL DEFAULT now(),
    CONSTRAINT uq_whatsapp_templates_org_name_lang UNIQUE (organization_id, name, language)
);
-- If an earlier hand-made whatsapp_templates table exists, add the new columns.
ALTER TABLE public.whatsapp_templates ADD COLUMN IF NOT EXISTS meta_template_id TEXT;
ALTER TABLE public.whatsapp_templates ADD COLUMN IF NOT EXISTS rejected_reason TEXT;

-- 4. Campaigns --------------------------------------------------------------------
CREATE TABLE IF NOT EXISTS public.whatsapp_campaigns (
    id                 UUID PRIMARY KEY DEFAULT gen_random_uuid(),
    organization_id    UUID NOT NULL REFERENCES public.organizations(id) ON DELETE CASCADE,
    name               TEXT NOT NULL,
    template_name      TEXT NOT NULL,
    template_language  TEXT NOT NULL DEFAULT 'en',
    variable_mapping   JSONB NOT NULL DEFAULT '{}'::jsonb,   -- {"1": "name", "2": "course"} or fixed text
    header             JSONB NOT NULL DEFAULT '{}'::jsonb,   -- optional media/location header for the template
    audience           JSONB NOT NULL DEFAULT '{}'::jsonb,   -- filter used to build the recipient list
    status             TEXT NOT NULL DEFAULT 'draft',        -- draft | scheduled | running | paused | completed | cancelled
    consent_confirmed  BOOLEAN NOT NULL DEFAULT FALSE,       -- staff confirmed every recipient opted in
    scheduled_at       TIMESTAMPTZ,
    started_at         TIMESTAMPTZ,
    completed_at       TIMESTAMPTZ,
    total_recipients   INTEGER NOT NULL DEFAULT 0,
    sent_count         INTEGER NOT NULL DEFAULT 0,
    delivered_count    INTEGER NOT NULL DEFAULT 0,
    read_count         INTEGER NOT NULL DEFAULT 0,
    replied_count      INTEGER NOT NULL DEFAULT 0,
    failed_count       INTEGER NOT NULL DEFAULT 0,
    skipped_count      INTEGER NOT NULL DEFAULT 0,
    created_by_user_id UUID,
    created_at         TIMESTAMPTZ NOT NULL DEFAULT now(),
    updated_at         TIMESTAMPTZ NOT NULL DEFAULT now()
);
CREATE INDEX IF NOT EXISTS idx_wa_campaigns_org ON public.whatsapp_campaigns (organization_id, created_at DESC);

CREATE TABLE IF NOT EXISTS public.whatsapp_campaign_recipients (
    id                  UUID PRIMARY KEY DEFAULT gen_random_uuid(),
    organization_id     UUID NOT NULL REFERENCES public.organizations(id) ON DELETE CASCADE,
    campaign_id         UUID NOT NULL REFERENCES public.whatsapp_campaigns(id) ON DELETE CASCADE,
    phone_e164          TEXT NOT NULL,
    name                TEXT,
    lead_id             UUID REFERENCES public.leads(id) ON DELETE SET NULL,
    variables           JSONB NOT NULL DEFAULT '{}'::jsonb,
    status              TEXT NOT NULL DEFAULT 'pending',     -- pending | sent | delivered | read | replied | failed | skipped
    skip_reason         TEXT,                                -- opted_out | invalid_number | duplicate
    provider_message_id TEXT UNIQUE,
    failure_reason      TEXT,
    sent_at             TIMESTAMPTZ,
    updated_at          TIMESTAMPTZ NOT NULL DEFAULT now(),
    CONSTRAINT uq_wa_campaign_recipient UNIQUE (campaign_id, phone_e164)
);
CREATE INDEX IF NOT EXISTS idx_wa_campaign_recipients_pending ON public.whatsapp_campaign_recipients (campaign_id, status);

-- 5. Opt-outs ---------------------------------------------------------------------
CREATE TABLE IF NOT EXISTS public.whatsapp_opt_outs (
    id              UUID PRIMARY KEY DEFAULT gen_random_uuid(),
    organization_id UUID NOT NULL REFERENCES public.organizations(id) ON DELETE CASCADE,
    phone_e164      TEXT NOT NULL,
    reason          TEXT NOT NULL DEFAULT 'customer_stop',   -- customer_stop | staff
    created_at      TIMESTAMPTZ NOT NULL DEFAULT now(),
    CONSTRAINT uq_whatsapp_opt_outs_org_phone UNIQUE (organization_id, phone_e164)
);

-- 6. updated_at triggers ----------------------------------------------------------
DO $$
DECLARE t TEXT;
BEGIN
    FOREACH t IN ARRAY ARRAY['whatsapp_conversations', 'whatsapp_templates', 'whatsapp_campaigns', 'whatsapp_campaign_recipients'] LOOP
        IF NOT EXISTS (SELECT 1 FROM pg_trigger WHERE tgname = 'trg_' || t || '_updated_at') THEN
            EXECUTE format('CREATE TRIGGER %I BEFORE UPDATE ON public.%I FOR EACH ROW EXECUTE FUNCTION public.handle_updated_at()', 'trg_' || t || '_updated_at', t);
        END IF;
    END LOOP;
END $$;

-- 7. Row-level security (same tenant pattern as 00009) ----------------------------
DO $$
DECLARE t TEXT;
BEGIN
    FOREACH t IN ARRAY ARRAY['whatsapp_conversations', 'whatsapp_chat_messages', 'whatsapp_templates', 'whatsapp_campaigns', 'whatsapp_campaign_recipients', 'whatsapp_opt_outs'] LOOP
        EXECUTE format('ALTER TABLE public.%I ENABLE ROW LEVEL SECURITY', t);
        IF NOT EXISTS (SELECT 1 FROM pg_policies WHERE tablename = t AND policyname = 'Members can view own org ' || t) THEN
            EXECUTE format(
                'CREATE POLICY %I ON public.%I FOR SELECT USING (organization_id IN (SELECT organization_id FROM public.organization_members WHERE user_id = auth.uid()))',
                'Members can view own org ' || t, t);
        END IF;
        IF NOT EXISTS (SELECT 1 FROM pg_policies WHERE tablename = t AND policyname = 'Admins can manage own org ' || t) THEN
            EXECUTE format(
                'CREATE POLICY %I ON public.%I FOR ALL USING (organization_id IN (SELECT organization_id FROM public.organization_members WHERE user_id = auth.uid() AND role IN (''owner'', ''admin'')))',
                'Admins can manage own org ' || t, t);
        END IF;
    END LOOP;
END $$;

COMMIT;
