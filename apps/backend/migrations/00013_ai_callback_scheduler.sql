-- ==============================================================================
-- Migration 00013: AI Callback Scheduler & Missed Call Retry Engine
-- Project: Swaram AI Voice Receptionist Platform
-- Author: Senior Telephony & Distributed Systems Architect
-- Date: November 9, 2026
--
-- Features:
--   1. organization_callback_settings: Configurable org-level callback policy,
--      calling hours, timezone, retry delays, and missed-call enablement.
--   2. callbacks: Durable scheduled callback jobs with lease claiming (SKIP LOCKED),
--      idempotency keys, attempt counters, and consent tracking.
--   3. callback_attempts: Historical record of each outbound attempt, provider SID,
--      duration, status, and retry decisions.
--   4. callback_suppressions: Strict opt-out / suppression list (caller opt-outs, org DIDs).
--   5. Full Row-Level Security (RLS) policies for multi-tenant isolation.
-- ==============================================================================

-- ------------------------------------------------------------------------------
-- 1. Organization Callback Settings
-- ------------------------------------------------------------------------------
CREATE TABLE IF NOT EXISTS public.organization_callback_settings (
    id UUID PRIMARY KEY DEFAULT gen_random_uuid(),
    organization_id UUID NOT NULL REFERENCES public.organizations(id) ON DELETE CASCADE,
    enabled BOOLEAN NOT NULL DEFAULT FALSE,
    missed_call_callback_enabled BOOLEAN NOT NULL DEFAULT FALSE,
    initial_delay_minutes INTEGER NOT NULL DEFAULT 5 CHECK (initial_delay_minutes >= 0 AND initial_delay_minutes <= 1440),
    retry_delays_minutes INTEGER[] NOT NULL DEFAULT '{10}'::integer[],
    max_attempts INTEGER NOT NULL DEFAULT 2 CHECK (max_attempts >= 1 AND max_attempts <= 10),
    calling_hours_start VARCHAR(8) NOT NULL DEFAULT '09:00',
    calling_hours_end VARCHAR(8) NOT NULL DEFAULT '19:00',
    timezone VARCHAR(64) NOT NULL DEFAULT 'Asia/Kolkata',
    allowed_days INTEGER[] NOT NULL DEFAULT '{1,2,3,4,5,6}'::integer[], -- 1=Mon, 7=Sun
    retry_on_no_answer BOOLEAN NOT NULL DEFAULT TRUE,
    retry_on_busy BOOLEAN NOT NULL DEFAULT TRUE,
    retry_on_failure BOOLEAN NOT NULL DEFAULT TRUE,
    workflow_type VARCHAR(32) NOT NULL DEFAULT 'maya' CHECK (workflow_type IN ('maya', 'human_counselor')),
    created_at TIMESTAMPTZ NOT NULL DEFAULT NOW(),
    updated_at TIMESTAMPTZ NOT NULL DEFAULT NOW(),
    CONSTRAINT uq_org_callback_settings UNIQUE (organization_id)
);

-- ------------------------------------------------------------------------------
-- 2. Callbacks (Scheduled Jobs)
-- ------------------------------------------------------------------------------
CREATE TABLE IF NOT EXISTS public.callbacks (
    id UUID PRIMARY KEY DEFAULT gen_random_uuid(),
    organization_id UUID NOT NULL REFERENCES public.organizations(id) ON DELETE CASCADE,
    call_id UUID NULL REFERENCES public.calls(id) ON DELETE SET NULL,
    agent_id UUID NULL REFERENCES public.agents(id) ON DELETE SET NULL,
    destination_phone VARCHAR(32) NOT NULL,
    callback_reason VARCHAR(64) NOT NULL CHECK (callback_reason IN ('customer_requested', 'missed_call', 'retry', 'manual_staff_request', 'unanswered_handoff_followup')),
    consent_source VARCHAR(64) NOT NULL CHECK (consent_source IN ('explicit_caller_request', 'missed_call_policy', 'manual_staff_request', 'staff_scheduled')),
    status VARCHAR(32) NOT NULL DEFAULT 'scheduled' CHECK (status IN (
        'scheduled', 'processing', 'calling', 'answered', 'no_answer', 'busy', 'failed', 'completed', 'canceled', 'callback_exhausted'
    )),
    requested_time TIMESTAMPTZ NULL,
    scheduled_at TIMESTAMPTZ NOT NULL DEFAULT NOW(),
    next_attempt_at TIMESTAMPTZ NOT NULL,
    attempt_count INTEGER NOT NULL DEFAULT 0 CHECK (attempt_count >= 0),
    max_attempts INTEGER NOT NULL DEFAULT 2 CHECK (max_attempts >= 1),
    last_attempt_status VARCHAR(32) NULL,
    last_provider_call_sid VARCHAR(64) NULL,
    last_error_code VARCHAR(64) NULL,
    idempotency_key VARCHAR(128) NOT NULL,
    metadata JSONB NOT NULL DEFAULT '{}'::jsonb,
    claimed_at TIMESTAMPTZ NULL,
    claimed_by VARCHAR(64) NULL,
    completed_at TIMESTAMPTZ NULL,
    created_at TIMESTAMPTZ NOT NULL DEFAULT NOW(),
    updated_at TIMESTAMPTZ NOT NULL DEFAULT NOW(),
    CONSTRAINT uq_callbacks_org_idempotency UNIQUE (organization_id, idempotency_key),
    CONSTRAINT uq_callbacks_id_org UNIQUE (id, organization_id)
);

CREATE INDEX IF NOT EXISTS idx_callbacks_next_attempt 
    ON public.callbacks (status, next_attempt_at) 
    WHERE status IN ('scheduled', 'processing');

CREATE INDEX IF NOT EXISTS idx_callbacks_org_status 
    ON public.callbacks (organization_id, status);

CREATE INDEX IF NOT EXISTS idx_callbacks_call_id 
    ON public.callbacks (call_id);

CREATE INDEX IF NOT EXISTS idx_callbacks_destination_phone 
    ON public.callbacks (organization_id, destination_phone);

-- ------------------------------------------------------------------------------
-- 3. Callback Attempts History
-- ------------------------------------------------------------------------------
CREATE TABLE IF NOT EXISTS public.callback_attempts (
    id UUID PRIMARY KEY DEFAULT gen_random_uuid(),
    callback_id UUID NOT NULL REFERENCES public.callbacks(id) ON DELETE CASCADE,
    organization_id UUID NOT NULL REFERENCES public.organizations(id) ON DELETE CASCADE,
    attempt_number INTEGER NOT NULL CHECK (attempt_number >= 1),
    provider_call_sid VARCHAR(64) NULL,
    status VARCHAR(32) NOT NULL DEFAULT 'initiated' CHECK (status IN (
        'initiated', 'ringing', 'answered', 'completed', 'no_answer', 'busy', 'failed', 'canceled'
    )),
    error_code VARCHAR(64) NULL,
    started_at TIMESTAMPTZ NOT NULL DEFAULT NOW(),
    ended_at TIMESTAMPTZ NULL,
    duration_seconds INTEGER NOT NULL DEFAULT 0 CHECK (duration_seconds >= 0),
    next_retry_decision VARCHAR(64) NULL CHECK (next_retry_decision IN ('retry_scheduled', 'exhausted', 'completed', 'opted_out', 'permanent_failure')),
    metadata JSONB NOT NULL DEFAULT '{}'::jsonb,
    created_at TIMESTAMPTZ NOT NULL DEFAULT NOW(),
    CONSTRAINT uq_callback_attempts_num UNIQUE (callback_id, attempt_number)
);

CREATE INDEX IF NOT EXISTS idx_callback_attempts_cb_id 
    ON public.callback_attempts (callback_id);

CREATE INDEX IF NOT EXISTS idx_callback_attempts_provider_sid 
    ON public.callback_attempts (provider_call_sid) 
    WHERE provider_call_sid IS NOT NULL;

-- ------------------------------------------------------------------------------
-- 4. Callback Suppressions (Opt-Out & Do-Not-Call Protection)
-- ------------------------------------------------------------------------------
CREATE TABLE IF NOT EXISTS public.callback_suppressions (
    id UUID PRIMARY KEY DEFAULT gen_random_uuid(),
    organization_id UUID NOT NULL REFERENCES public.organizations(id) ON DELETE CASCADE,
    phone_number VARCHAR(32) NOT NULL,
    reason VARCHAR(64) NOT NULL DEFAULT 'caller_opt_out' CHECK (reason IN (
        'caller_opt_out', 'org_did', 'internal_system', 'admin_suppressed'
    )),
    created_at TIMESTAMPTZ NOT NULL DEFAULT NOW(),
    CONSTRAINT uq_callback_suppressions_org_phone UNIQUE (organization_id, phone_number)
);

CREATE INDEX IF NOT EXISTS idx_callback_suppressions_lookup 
    ON public.callback_suppressions (organization_id, phone_number);

-- ------------------------------------------------------------------------------
-- 5. Row-Level Security (RLS)
-- ------------------------------------------------------------------------------
ALTER TABLE public.organization_callback_settings ENABLE ROW LEVEL SECURITY;
ALTER TABLE public.callbacks ENABLE ROW LEVEL SECURITY;
ALTER TABLE public.callback_attempts ENABLE ROW LEVEL SECURITY;
ALTER TABLE public.callback_suppressions ENABLE ROW LEVEL SECURITY;

-- Settings Policies
CREATE POLICY "org_members_select_callback_settings"
    ON public.organization_callback_settings FOR SELECT
    TO authenticated
    USING (organization_id IN (
        SELECT organization_id FROM public.organization_members WHERE user_id = auth.uid()
    ));

CREATE POLICY "org_admins_manage_callback_settings"
    ON public.organization_callback_settings FOR ALL
    TO authenticated
    USING (organization_id IN (
        SELECT organization_id FROM public.organization_members 
        WHERE user_id = auth.uid() AND role IN ('owner', 'admin')
    ))
    WITH CHECK (organization_id IN (
        SELECT organization_id FROM public.organization_members 
        WHERE user_id = auth.uid() AND role IN ('owner', 'admin')
    ));

-- Callbacks Policies
CREATE POLICY "org_members_select_callbacks"
    ON public.callbacks FOR SELECT
    TO authenticated
    USING (organization_id IN (
        SELECT organization_id FROM public.organization_members WHERE user_id = auth.uid()
    ));

CREATE POLICY "org_members_manage_callbacks"
    ON public.callbacks FOR ALL
    TO authenticated
    USING (organization_id IN (
        SELECT organization_id FROM public.organization_members WHERE user_id = auth.uid()
    ))
    WITH CHECK (organization_id IN (
        SELECT organization_id FROM public.organization_members WHERE user_id = auth.uid()
    ));

-- Callback Attempts Policies
CREATE POLICY "org_members_select_callback_attempts"
    ON public.callback_attempts FOR SELECT
    TO authenticated
    USING (organization_id IN (
        SELECT organization_id FROM public.organization_members WHERE user_id = auth.uid()
    ));

-- Suppressions Policies
CREATE POLICY "org_members_select_suppressions"
    ON public.callback_suppressions FOR SELECT
    TO authenticated
    USING (organization_id IN (
        SELECT organization_id FROM public.organization_members WHERE user_id = auth.uid()
    ));

CREATE POLICY "org_admins_manage_suppressions"
    ON public.callback_suppressions FOR ALL
    TO authenticated
    USING (organization_id IN (
        SELECT organization_id FROM public.organization_members 
        WHERE user_id = auth.uid() AND role IN ('owner', 'admin')
    ))
    WITH CHECK (organization_id IN (
        SELECT organization_id FROM public.organization_members 
        WHERE user_id = auth.uid() AND role IN ('owner', 'admin')
    ));

