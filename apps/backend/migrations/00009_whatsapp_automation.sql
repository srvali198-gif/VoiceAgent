-- ==============================================================================
-- Migration 00009: WhatsApp Automation (Integrations, Intents, Messages, Events)
-- Project: Edu-Voice-Ai
-- Specification: docs/whatsapp/00_WHATSAPP_AUTOMATION_MASTER_BLUEPRINT.md
-- ==============================================================================

-- 1. WhatsApp Integrations Configuration Table
CREATE TABLE IF NOT EXISTS public.whatsapp_integrations (
    id UUID PRIMARY KEY DEFAULT gen_random_uuid(),
    organization_id UUID NOT NULL REFERENCES public.organizations(id) ON DELETE CASCADE,
    provider TEXT NOT NULL DEFAULT 'meta' CHECK (provider IN ('meta', 'mock')),
    business_account_id TEXT,
    phone_number_id TEXT,
    display_phone_number TEXT,
    status TEXT NOT NULL DEFAULT 'connected' CHECK (status IN ('connected', 'disconnected', 'pending')),
    enabled BOOLEAN NOT NULL DEFAULT TRUE,
    allow_inferred_followup BOOLEAN NOT NULL DEFAULT FALSE,
    webhook_verified BOOLEAN NOT NULL DEFAULT FALSE,
    config_metadata JSONB NOT NULL DEFAULT '{}'::jsonb,
    created_at TIMESTAMPTZ NOT NULL DEFAULT NOW(),
    updated_at TIMESTAMPTZ NOT NULL DEFAULT NOW(),
    CONSTRAINT uq_whatsapp_integrations_org UNIQUE (organization_id)
);

CREATE INDEX IF NOT EXISTS idx_whatsapp_integrations_org ON public.whatsapp_integrations(organization_id);

-- 2. WhatsApp Delivery Intents Table
CREATE TABLE IF NOT EXISTS public.whatsapp_delivery_intents (
    id UUID PRIMARY KEY DEFAULT gen_random_uuid(),
    organization_id UUID NOT NULL REFERENCES public.organizations(id) ON DELETE CASCADE,
    call_id UUID REFERENCES public.calls(id) ON DELETE SET NULL,
    session_id TEXT,
    agent_id UUID REFERENCES public.agents(id) ON DELETE SET NULL,
    contact_id UUID,
    recipient_phone_e164 TEXT NOT NULL,
    topic TEXT NOT NULL,
    consent_type TEXT NOT NULL CHECK (consent_type IN ('EXPLICIT_REQUEST', 'POST_CALL_POLICY_ELIGIBLE', 'STAFF_REQUESTED')),
    source TEXT NOT NULL DEFAULT 'voice_call' CHECK (source IN ('voice_call', 'post_call_analysis', 'staff_dashboard')),
    status TEXT NOT NULL DEFAULT 'pending' CHECK (status IN ('pending', 'queued', 'declined', 'completed', 'cancelled')),
    content_reference JSONB NOT NULL DEFAULT '{}'::jsonb,
    idempotency_key TEXT UNIQUE,
    created_at TIMESTAMPTZ NOT NULL DEFAULT NOW(),
    CONSTRAINT uq_whatsapp_delivery_intents_dedup UNIQUE (organization_id, call_id, topic, consent_type)
);

CREATE INDEX IF NOT EXISTS idx_whatsapp_intents_org ON public.whatsapp_delivery_intents(organization_id);
CREATE INDEX IF NOT EXISTS idx_whatsapp_intents_call ON public.whatsapp_delivery_intents(call_id);
CREATE INDEX IF NOT EXISTS idx_whatsapp_intents_recipient ON public.whatsapp_delivery_intents(recipient_phone_e164);

-- 3. WhatsApp Messages Table
CREATE TABLE IF NOT EXISTS public.whatsapp_messages (
    id UUID PRIMARY KEY DEFAULT gen_random_uuid(),
    organization_id UUID NOT NULL REFERENCES public.organizations(id) ON DELETE CASCADE,
    intent_id UUID REFERENCES public.whatsapp_delivery_intents(id) ON DELETE SET NULL,
    call_id UUID REFERENCES public.calls(id) ON DELETE SET NULL,
    lead_id UUID REFERENCES public.leads(id) ON DELETE SET NULL,
    contact_id UUID,
    recipient_phone_e164 TEXT NOT NULL,
    topic TEXT NOT NULL,
    template_key TEXT,
    message_body TEXT,
    provider_message_id TEXT UNIQUE,
    status TEXT NOT NULL DEFAULT 'queued' CHECK (status IN ('queued', 'sent', 'delivered', 'read', 'failed')),
    failure_code TEXT,
    failure_reason TEXT,
    delivery_reason TEXT NOT NULL DEFAULT 'explicit_consent',
    idempotency_key TEXT NOT NULL UNIQUE,
    sent_at TIMESTAMPTZ,
    delivered_at TIMESTAMPTZ,
    read_at TIMESTAMPTZ,
    created_at TIMESTAMPTZ NOT NULL DEFAULT NOW(),
    updated_at TIMESTAMPTZ NOT NULL DEFAULT NOW()
);

CREATE INDEX IF NOT EXISTS idx_whatsapp_messages_org ON public.whatsapp_messages(organization_id);
CREATE INDEX IF NOT EXISTS idx_whatsapp_messages_call ON public.whatsapp_messages(call_id);
CREATE INDEX IF NOT EXISTS idx_whatsapp_messages_provider_id ON public.whatsapp_messages(provider_message_id);
CREATE INDEX IF NOT EXISTS idx_whatsapp_messages_status ON public.whatsapp_messages(status);

-- 4. WhatsApp Events (Webhooks & Audit Log) Table
CREATE TABLE IF NOT EXISTS public.whatsapp_events (
    id UUID PRIMARY KEY DEFAULT gen_random_uuid(),
    organization_id UUID REFERENCES public.organizations(id) ON DELETE SET NULL,
    provider TEXT NOT NULL DEFAULT 'meta',
    provider_event_id TEXT UNIQUE,
    message_id UUID REFERENCES public.whatsapp_messages(id) ON DELETE SET NULL,
    event_type TEXT NOT NULL,
    payload_hash TEXT NOT NULL UNIQUE,
    raw_payload JSONB NOT NULL DEFAULT '{}'::jsonb,
    received_at TIMESTAMPTZ NOT NULL DEFAULT NOW()
);

CREATE INDEX IF NOT EXISTS idx_whatsapp_events_msg ON public.whatsapp_events(message_id);
CREATE INDEX IF NOT EXISTS idx_whatsapp_events_hash ON public.whatsapp_events(payload_hash);

-- Row Level Security (RLS)
ALTER TABLE public.whatsapp_integrations ENABLE ROW LEVEL SECURITY;
ALTER TABLE public.whatsapp_delivery_intents ENABLE ROW LEVEL SECURITY;
ALTER TABLE public.whatsapp_messages ENABLE ROW LEVEL SECURITY;
ALTER TABLE public.whatsapp_events ENABLE ROW LEVEL SECURITY;

-- Tenant Isolation Policies
CREATE POLICY "Members can view own org whatsapp_integrations"
    ON public.whatsapp_integrations FOR SELECT
    USING (organization_id IN (
        SELECT organization_id FROM public.organization_members WHERE user_id = auth.uid()
    ));

CREATE POLICY "Admins can update own org whatsapp_integrations"
    ON public.whatsapp_integrations FOR ALL
    USING (organization_id IN (
        SELECT organization_id FROM public.organization_members WHERE user_id = auth.uid() AND role IN ('owner', 'admin')
    ));

CREATE POLICY "Members can view own org whatsapp_delivery_intents"
    ON public.whatsapp_delivery_intents FOR SELECT
    USING (organization_id IN (
        SELECT organization_id FROM public.organization_members WHERE user_id = auth.uid()
    ));

CREATE POLICY "Members can view own org whatsapp_messages"
    ON public.whatsapp_messages FOR SELECT
    USING (organization_id IN (
        SELECT organization_id FROM public.organization_members WHERE user_id = auth.uid()
    ));
