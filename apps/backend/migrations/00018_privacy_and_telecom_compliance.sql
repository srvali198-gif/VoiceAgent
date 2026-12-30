-- ==============================================================================
-- 00018: Privacy (DPDP) + telecom (TRAI/TCCCPR) compliance  — ADDITIVE ONLY
-- ==============================================================================
-- Run on a project that already has supabase_init_full_schema.sql + 00017.
-- Idempotent (safe to run again). Creates tables, columns, functions and triggers;
-- drops or rewrites NOTHING. No scheduled job is created: retention purge and
-- erasure only run when someone calls the functions, and both default to a dry run.
--
-- Inbound
--   compliance_events       append-only audit trail (notice, consent, opt-out, erasure,
--                           DLT, outbound gate blocks, purges). No caller speech, no
--                           phone numbers (only a salted-free SHA-256 + last 4 digits).
--   call_consents           one row per call: AI disclosure, notice (+ version),
--                           recording consent, data consent, opt-out, with timestamps.
--                           Kept up to date by a trigger on compliance_events.
--   suppression_records     (existing) = the do-not-contact list. New columns: scope,
--                           call_ref, phone_hash. Voice opt-outs are added by trigger.
--   data_erasure_requests   data-principal erasure requests and their outcome.
--   data_retention_policies retention period + purpose per data category.
--                           auto_delete_enabled is FALSE for every row until Yasin says so.
--   personal_data_inventory documented purpose for every personal-data column.
-- Outbound (stay blocked; these only hold the evidence the gate checks)
--   contact_consents        consent registry for outbound calling.
--   dlt_declarations        DLT entity / header / template declarations.
--   dnd_scrub_results       NCPR/DND scrub results per number.
--
-- All new tables: RLS on, no policies, service_role only (backend), like call_leads.
-- LAWYER: retention periods, erasure scope and what may be kept after erasure
-- (the suppression entry itself) need confirmation. See README "Compliance".
-- ==============================================================================

BEGIN;

-- >>> privacy-and-telecom-compliance (keep in sync with supabase_init_full_schema.sql)

-- ---------------------------------------------------------------------------
-- helpers
-- ---------------------------------------------------------------------------
-- Indian number -> +91XXXXXXXXXX, anything else -> digits with a leading +, NULL if empty.
CREATE OR REPLACE FUNCTION public.compliance_normalize_phone(p_phone TEXT)
RETURNS TEXT LANGUAGE plpgsql IMMUTABLE
SET search_path = ''
AS $$
DECLARE
    d TEXT := regexp_replace(coalesce(p_phone, ''), '\D', '', 'g');
BEGIN
    IF d = '' THEN RETURN NULL; END IF;
    IF length(d) = 10 THEN RETURN '+91' || d; END IF;
    IF length(d) = 11 AND left(d, 1) = '0' THEN RETURN '+91' || substr(d, 2); END IF;
    IF length(d) = 12 AND left(d, 2) = '91' THEN RETURN '+' || d; END IF;
    RETURN '+' || d;
END;
$$;

CREATE OR REPLACE FUNCTION public.compliance_phone_hash(p_phone TEXT)
RETURNS TEXT LANGUAGE sql IMMUTABLE
SET search_path = ''
AS $$
    SELECT CASE WHEN public.compliance_normalize_phone(p_phone) IS NULL THEN NULL
           ELSE encode(sha256(convert_to(public.compliance_normalize_phone(p_phone), 'UTF8')), 'hex') END;
$$;

-- ---------------------------------------------------------------------------
-- 1. Audit trail (append-only)
-- ---------------------------------------------------------------------------
CREATE TABLE IF NOT EXISTS public.compliance_events (
    id UUID PRIMARY KEY DEFAULT gen_random_uuid(),
    organization_id UUID,                     -- no FK: audit rows outlive the org row
    agent_id UUID,
    call_ref TEXT,                            -- calls.id or provider call SID, as the voice engine knows it
    session_id TEXT,
    event_type TEXT NOT NULL CHECK (event_type IN (
        -- voice engine (per call)
        'ai_disclosure_given', 'notice_given', 'notice_interrupted', 'notice_restated',
        'recording_declined', 'data_consent_given', 'data_consent_declined',
        'opt_out_requested', 'erasure_requested', 'sensitive_data_redacted', 'lead_save_blocked',
        -- backend / admin / database
        'suppression_added', 'suppression_removed', 'erasure_completed', 'erasure_rejected',
        'consent_registry_added', 'consent_registry_revoked',
        'dlt_declaration_added', 'dlt_declaration_revoked', 'dnd_scrub_recorded',
        'outbound_gate_blocked', 'retention_purge_run', 'recording_access_denied'
    )),
    source TEXT NOT NULL DEFAULT 'backend'
        CHECK (source IN ('voice_engine', 'backend', 'admin', 'database', 'system')),
    actor_user_id UUID,
    notice_version TEXT,
    language TEXT,
    phone_hash TEXT,
    phone_last4 TEXT,
    details JSONB NOT NULL DEFAULT '{}'::jsonb,
    occurred_at TIMESTAMPTZ NOT NULL DEFAULT NOW(),
    created_at TIMESTAMPTZ NOT NULL DEFAULT NOW()
);
CREATE INDEX IF NOT EXISTS idx_compliance_events_org_time ON public.compliance_events (organization_id, occurred_at DESC);
CREATE INDEX IF NOT EXISTS idx_compliance_events_call_ref ON public.compliance_events (call_ref);
CREATE INDEX IF NOT EXISTS idx_compliance_events_type ON public.compliance_events (event_type, occurred_at DESC);

-- Rows can be added, never changed or deleted. (A retried voice-engine write with the
-- same id is an upsert: identical content is let through, anything else is refused.)
CREATE OR REPLACE FUNCTION public.compliance_events_immutable()
RETURNS TRIGGER LANGUAGE plpgsql
SET search_path = ''
AS $$
BEGIN
    IF TG_OP = 'UPDATE'
       AND NEW.event_type = OLD.event_type
       AND NEW.call_ref IS NOT DISTINCT FROM OLD.call_ref
       AND NEW.details = OLD.details THEN
        RETURN OLD;  -- idempotent retry: keep the original row untouched
    END IF;
    RAISE EXCEPTION 'compliance_events is append-only (% refused)', TG_OP
        USING ERRCODE = 'insufficient_privilege';
END;
$$;
DROP TRIGGER IF EXISTS compliance_events_immutable ON public.compliance_events;
CREATE TRIGGER compliance_events_immutable
    BEFORE UPDATE OR DELETE ON public.compliance_events
    FOR EACH ROW EXECUTE FUNCTION public.compliance_events_immutable();

-- ---------------------------------------------------------------------------
-- 2. Per-call consent log
-- ---------------------------------------------------------------------------
CREATE TABLE IF NOT EXISTS public.call_consents (
    id UUID PRIMARY KEY DEFAULT gen_random_uuid(),
    organization_id UUID REFERENCES public.organizations(id) ON DELETE CASCADE,
    call_ref TEXT NOT NULL UNIQUE,
    call_id UUID,                              -- resolved calls.id, when found
    notice_version TEXT,
    notice_language TEXT,
    ai_disclosure_given_at TIMESTAMPTZ,
    notice_given_at TIMESTAMPTZ,
    notice_method TEXT CHECK (notice_method IN ('greeting', 'restated')),
    notice_interrupted BOOLEAN NOT NULL DEFAULT FALSE,
    -- Recording: the caller was told and can say no; NULL = did not object.
    recording_consent BOOLEAN,
    recording_declined_at TIMESTAMPTZ,
    -- Data: TRUE only after an explicit spoken yes (save_lead), FALSE after a refusal/opt-out.
    data_consent BOOLEAN,
    data_consent_at TIMESTAMPTZ,
    opt_out_kind TEXT,
    opted_out_at TIMESTAMPTZ,
    erasure_requested_at TIMESTAMPTZ,
    created_at TIMESTAMPTZ NOT NULL DEFAULT NOW(),
    updated_at TIMESTAMPTZ NOT NULL DEFAULT NOW()
);
CREATE INDEX IF NOT EXISTS idx_call_consents_org ON public.call_consents (organization_id, created_at DESC);
CREATE INDEX IF NOT EXISTS idx_call_consents_call_id ON public.call_consents (call_id);

-- ---------------------------------------------------------------------------
-- 3. Do-not-contact list = existing suppression_records, extended
-- ---------------------------------------------------------------------------
ALTER TABLE public.suppression_records ADD COLUMN IF NOT EXISTS scope TEXT NOT NULL DEFAULT 'all';
ALTER TABLE public.suppression_records ADD COLUMN IF NOT EXISTS call_ref TEXT;
ALTER TABLE public.suppression_records ADD COLUMN IF NOT EXISTS phone_hash TEXT;
DO $$
BEGIN
    IF NOT EXISTS (SELECT 1 FROM pg_constraint WHERE conname = 'ck_suppression_scope') THEN
        ALTER TABLE public.suppression_records
            ADD CONSTRAINT ck_suppression_scope CHECK (scope IN ('all', 'outbound', 'marketing'));
    END IF;
END $$;

-- ---------------------------------------------------------------------------
-- 4. Erasure requests
-- ---------------------------------------------------------------------------
CREATE TABLE IF NOT EXISTS public.data_erasure_requests (
    id UUID PRIMARY KEY DEFAULT gen_random_uuid(),
    organization_id UUID REFERENCES public.organizations(id) ON DELETE CASCADE,
    phone_e164 TEXT,                          -- needed to find the data; cleared when completed
    phone_hash TEXT,
    phone_last4 TEXT,
    call_ref TEXT,
    source TEXT NOT NULL DEFAULT 'voice_call'
        CHECK (source IN ('voice_call', 'dashboard', 'email', 'grievance', 'other')),
    status TEXT NOT NULL DEFAULT 'received'
        CHECK (status IN ('received', 'needs_lookup', 'completed', 'rejected')),
    requested_at TIMESTAMPTZ NOT NULL DEFAULT NOW(),
    due_by TIMESTAMPTZ,                       -- LAWYER: response deadline (default here: 30 days)
    completed_at TIMESTAMPTZ,
    completed_by UUID,
    result JSONB NOT NULL DEFAULT '{}'::jsonb, -- row counts only
    notes TEXT,
    created_at TIMESTAMPTZ NOT NULL DEFAULT NOW(),
    updated_at TIMESTAMPTZ NOT NULL DEFAULT NOW()
);
CREATE INDEX IF NOT EXISTS idx_erasure_org_status ON public.data_erasure_requests (organization_id, status, requested_at);
CREATE UNIQUE INDEX IF NOT EXISTS uq_erasure_open_per_call
    ON public.data_erasure_requests (call_ref) WHERE call_ref IS NOT NULL AND status IN ('received', 'needs_lookup');

-- ---------------------------------------------------------------------------
-- 5. Retention policy + documented purpose per field
-- ---------------------------------------------------------------------------
CREATE TABLE IF NOT EXISTS public.data_retention_policies (
    id UUID PRIMARY KEY DEFAULT gen_random_uuid(),
    organization_id UUID REFERENCES public.organizations(id) ON DELETE CASCADE, -- NULL = platform default
    data_category TEXT NOT NULL CHECK (data_category IN (
        'call_recording', 'call_transcript', 'call_summary', 'call_lead', 'lead', 'call_metadata',
        'compliance_event', 'suppression', 'contact_consent'
    )),
    retention_days INT NOT NULL CHECK (retention_days > 0),
    purpose TEXT NOT NULL,
    legal_basis TEXT NOT NULL,
    auto_delete_enabled BOOLEAN NOT NULL DEFAULT FALSE,
    needs_legal_review BOOLEAN NOT NULL DEFAULT TRUE,
    updated_at TIMESTAMPTZ NOT NULL DEFAULT NOW()
);
CREATE UNIQUE INDEX IF NOT EXISTS uq_retention_org_category
    ON public.data_retention_policies (coalesce(organization_id, '00000000-0000-0000-0000-000000000000'::uuid), data_category);

-- Platform defaults. LAWYER: every period below is an engineering placeholder.
INSERT INTO public.data_retention_policies (organization_id, data_category, retention_days, purpose, legal_basis)
VALUES
    (NULL, 'call_recording',   90,   'Quality review and dispute handling for the enquiry call', 'Notice at call start; caller can object'),
    (NULL, 'call_transcript',  180,  'Answering the enquiry and follow-up; quality review',       'Notice at call start'),
    (NULL, 'call_summary',     180,  'Admissions follow-up',                                       'Notice at call start'),
    (NULL, 'call_lead',        365,  'Admissions follow-up the caller agreed to',                  'Explicit spoken consent (save_lead)'),
    (NULL, 'lead',             365,  'Admissions follow-up the caller agreed to',                  'Explicit consent'),
    (NULL, 'call_metadata',    365,  'Billing, call logs, abuse and fraud checks',                 'Legitimate use / contract with the organisation'),
    (NULL, 'compliance_event', 2555, 'Proof of notice, consent and opt-out for regulators',        'Legal obligation (record keeping)'),
    (NULL, 'suppression',      3650, 'Honouring do-not-contact requests',                          'Legal obligation; needed to keep the promise'),
    (NULL, 'contact_consent',  1095, 'Proof of consent before any outbound call',                  'Legal obligation (consent registry)')
ON CONFLICT DO NOTHING;

CREATE TABLE IF NOT EXISTS public.personal_data_inventory (
    table_name TEXT NOT NULL,
    column_name TEXT NOT NULL,
    data_kind TEXT NOT NULL,
    purpose TEXT NOT NULL,
    retention_category TEXT NOT NULL,
    collected_when TEXT NOT NULL,
    PRIMARY KEY (table_name, column_name)
);
INSERT INTO public.personal_data_inventory VALUES
    ('calls', 'caller_number',     'phone number',   'Route and log the call, honour opt-outs', 'call_metadata',   'Every call (from telephony)'),
    ('calls', 'recording_url',     'voice recording','Quality review, disputes',                'call_recording',  'Every call, after the notice'),
    ('calls', 'metadata',          'call details',   'Call handling and analytics',             'call_metadata',   'Every call'),
    ('call_transcripts', 'message','caller speech (redacted)', 'Answer the enquiry, quality review', 'call_transcript', 'Every call; ID/card/OTP values are redacted'),
    ('call_summaries', 'summary',  'call summary',   'Admissions follow-up',                    'call_summary',    'After the call'),
    ('call_leads', 'student_name', 'name',           'Follow-up the caller agreed to',          'call_lead',       'Only after explicit spoken consent'),
    ('call_leads', 'caller_role',  'role',           'Talk to the right person on follow-up',   'call_lead',       'Only after explicit spoken consent'),
    ('call_leads', 'programme_interest', 'course interest', 'Answer and follow up on the enquiry', 'call_lead',    'Only after explicit spoken consent'),
    ('call_leads', 'qualification','education level','Check eligibility for the enquiry',       'call_lead',       'Only after explicit spoken consent'),
    ('call_leads', 'preferred_followup', 'time preference', 'Call back at the agreed time',     'call_lead',       'Only after explicit spoken consent'),
    ('call_leads', 'callback_number', 'phone number','Call back',                               'call_lead',       'Only if the caller volunteers it'),
    ('leads', 'full_name',         'name',           'Admissions follow-up',                    'lead',            'From consented call leads or forms'),
    ('leads', 'phone_number',      'phone number',   'Admissions follow-up',                    'lead',            'From consented call leads or forms'),
    ('leads', 'email',             'email',          'Admissions follow-up',                    'lead',            'From forms only'),
    ('suppression_records', 'phone_number', 'phone number', 'Never contact this number again',  'suppression',     'When the caller opts out'),
    ('data_erasure_requests', 'phone_e164', 'phone number', 'Find and delete the caller''s data', 'suppression',   'Until the request is completed, then cleared'),
    ('contact_consents', 'phone_e164', 'phone number', 'Prove consent before outbound calls',   'contact_consent', 'When consent is captured'),
    ('dnd_scrub_results', 'phone_e164', 'phone number', 'Prove NCPR scrub before outbound calls','contact_consent', 'Before each outbound campaign')
ON CONFLICT (table_name, column_name) DO NOTHING;

-- ---------------------------------------------------------------------------
-- 6. Outbound evidence (gates read these; nothing here enables calling)
-- ---------------------------------------------------------------------------
CREATE TABLE IF NOT EXISTS public.contact_consents (
    id UUID PRIMARY KEY DEFAULT gen_random_uuid(),
    organization_id UUID NOT NULL REFERENCES public.organizations(id) ON DELETE CASCADE,
    phone_e164 TEXT NOT NULL,
    purpose TEXT NOT NULL CHECK (purpose IN ('promotional', 'service', 'transactional')),
    consent_text TEXT NOT NULL,               -- the exact words the person agreed to
    consent_text_version TEXT NOT NULL,
    captured_via TEXT NOT NULL CHECK (captured_via IN ('inbound_call', 'web_form', 'whatsapp', 'sms', 'paper', 'dlt_consent_template')),
    evidence_ref TEXT,                        -- call_ref / form submission id / DLT consent id
    given_at TIMESTAMPTZ NOT NULL,
    expires_at TIMESTAMPTZ,
    revoked_at TIMESTAMPTZ,
    created_at TIMESTAMPTZ NOT NULL DEFAULT NOW()
);
CREATE INDEX IF NOT EXISTS idx_contact_consents_lookup ON public.contact_consents (organization_id, phone_e164, purpose);

CREATE TABLE IF NOT EXISTS public.dlt_declarations (
    id UUID PRIMARY KEY DEFAULT gen_random_uuid(),
    organization_id UUID NOT NULL REFERENCES public.organizations(id) ON DELETE CASCADE,
    principal_entity_id TEXT NOT NULL,        -- DLT PE ID
    caller_id TEXT NOT NULL,                  -- the header / number the call goes out from
    template_id TEXT NOT NULL,                -- DLT content template / campaign id
    purpose TEXT NOT NULL CHECK (purpose IN ('promotional', 'service', 'transactional')),
    telemarketer_id TEXT,                     -- TM registration (e.g. the telephony provider)
    status TEXT NOT NULL DEFAULT 'pending' CHECK (status IN ('pending', 'approved', 'revoked', 'expired')),
    declared_at TIMESTAMPTZ,
    valid_until TIMESTAMPTZ,
    evidence_ref TEXT,                        -- DLT portal reference / screenshot location
    recorded_by UUID,
    created_at TIMESTAMPTZ NOT NULL DEFAULT NOW(),
    updated_at TIMESTAMPTZ NOT NULL DEFAULT NOW(),
    CONSTRAINT uq_dlt_org_template_caller UNIQUE (organization_id, template_id, caller_id)
);

-- Campaigns say what they are for (decides 140 vs 160 series) and which DLT template they use.
ALTER TABLE public.campaigns ADD COLUMN IF NOT EXISTS call_purpose TEXT NOT NULL DEFAULT 'promotional';
ALTER TABLE public.campaigns ADD COLUMN IF NOT EXISTS dlt_template_id TEXT;
DO $$
BEGIN
    IF NOT EXISTS (SELECT 1 FROM pg_constraint WHERE conname = 'ck_campaigns_call_purpose') THEN
        ALTER TABLE public.campaigns
            ADD CONSTRAINT ck_campaigns_call_purpose CHECK (call_purpose IN ('promotional', 'service', 'transactional'));
    END IF;
END $$;

CREATE TABLE IF NOT EXISTS public.dnd_scrub_results (
    id UUID PRIMARY KEY DEFAULT gen_random_uuid(),
    organization_id UUID NOT NULL REFERENCES public.organizations(id) ON DELETE CASCADE,
    phone_e164 TEXT NOT NULL,
    registry TEXT NOT NULL DEFAULT 'ncpr',
    result TEXT NOT NULL CHECK (result IN ('not_registered', 'fully_blocked', 'partially_blocked', 'error')),
    blocked_categories JSONB NOT NULL DEFAULT '[]'::jsonb,
    provider TEXT NOT NULL,                   -- who scrubbed (DLT/TM/scrub API)
    provider_reference TEXT,
    checked_at TIMESTAMPTZ NOT NULL DEFAULT NOW()
);
CREATE INDEX IF NOT EXISTS idx_dnd_scrub_lookup ON public.dnd_scrub_results (organization_id, phone_e164, checked_at DESC);

-- ---------------------------------------------------------------------------
-- 7. Trigger: voice-engine events -> call_consents, do-not-contact, erasure requests
-- ---------------------------------------------------------------------------
CREATE OR REPLACE FUNCTION public.compliance_events_apply()
RETURNS TRIGGER LANGUAGE plpgsql
SECURITY DEFINER
SET search_path = ''
AS $$
DECLARE
    v_call_id UUID;
    v_org UUID := NEW.organization_id;
    v_phone TEXT;
BEGIN
    IF NEW.source <> 'voice_engine' OR NEW.call_ref IS NULL THEN
        RETURN NEW;
    END IF;

    -- Find the call row (the voice engine knows calls.id or the provider SID).
    SELECT c.id, c.organization_id, public.compliance_normalize_phone(c.caller_number)
      INTO v_call_id, v_org, v_phone
      FROM public.calls c
     WHERE c.id::text = NEW.call_ref OR c.provider_call_id = NEW.call_ref
     ORDER BY c.created_at DESC
     LIMIT 1;
    v_org := coalesce(v_org, NEW.organization_id);
    IF v_org IS NOT NULL AND NOT EXISTS (SELECT 1 FROM public.organizations o WHERE o.id = v_org) THEN
        v_org := NULL;
    END IF;

    INSERT INTO public.call_consents AS cc (organization_id, call_ref, call_id, notice_version, notice_language)
    VALUES (v_org, NEW.call_ref, v_call_id, NEW.notice_version, NEW.language)
    ON CONFLICT (call_ref) DO UPDATE
        SET organization_id = coalesce(cc.organization_id, EXCLUDED.organization_id),
            call_id = coalesce(cc.call_id, EXCLUDED.call_id),
            notice_version = coalesce(EXCLUDED.notice_version, cc.notice_version),
            notice_language = coalesce(EXCLUDED.notice_language, cc.notice_language),
            updated_at = NOW();

    UPDATE public.call_consents SET
        ai_disclosure_given_at = CASE WHEN NEW.event_type IN ('ai_disclosure_given', 'notice_restated')
                                      THEN coalesce(ai_disclosure_given_at, NEW.occurred_at) ELSE ai_disclosure_given_at END,
        notice_given_at = CASE WHEN NEW.event_type IN ('notice_given', 'notice_restated')
                               THEN coalesce(notice_given_at, NEW.occurred_at) ELSE notice_given_at END,
        notice_method = CASE WHEN NEW.event_type = 'notice_given' THEN coalesce(notice_method, 'greeting')
                             WHEN NEW.event_type = 'notice_restated' THEN coalesce(notice_method, 'restated')
                             ELSE notice_method END,
        notice_interrupted = notice_interrupted OR NEW.event_type = 'notice_interrupted',
        recording_consent = CASE WHEN NEW.event_type = 'recording_declined' THEN FALSE ELSE recording_consent END,
        recording_declined_at = CASE WHEN NEW.event_type = 'recording_declined'
                                     THEN coalesce(recording_declined_at, NEW.occurred_at) ELSE recording_declined_at END,
        data_consent = CASE WHEN NEW.event_type = 'data_consent_given' AND opted_out_at IS NULL THEN TRUE
                            WHEN NEW.event_type IN ('data_consent_declined', 'opt_out_requested', 'erasure_requested') THEN FALSE
                            ELSE data_consent END,
        data_consent_at = CASE WHEN NEW.event_type IN ('data_consent_given', 'data_consent_declined', 'opt_out_requested')
                               THEN NEW.occurred_at ELSE data_consent_at END,
        opt_out_kind = CASE WHEN NEW.event_type = 'opt_out_requested' THEN coalesce(opt_out_kind, NEW.details->>'kind') ELSE opt_out_kind END,
        opted_out_at = CASE WHEN NEW.event_type = 'opt_out_requested' THEN coalesce(opted_out_at, NEW.occurred_at) ELSE opted_out_at END,
        erasure_requested_at = CASE WHEN NEW.event_type = 'erasure_requested'
                                    THEN coalesce(erasure_requested_at, NEW.occurred_at) ELSE erasure_requested_at END,
        updated_at = NOW()
    WHERE call_ref = NEW.call_ref;

    -- Opt-out: always add the caller to the do-not-contact list.
    IF NEW.event_type = 'opt_out_requested' AND v_org IS NOT NULL AND v_phone IS NOT NULL THEN
        INSERT INTO public.suppression_records (organization_id, phone_number, source, reason, scope, call_ref, phone_hash)
        VALUES (v_org, v_phone, 'caller_voice_request', 'Caller opted out on a call: ' || coalesce(NEW.details->>'kind', 'opt_out'),
                'all', NEW.call_ref, public.compliance_phone_hash(v_phone))
        ON CONFLICT (organization_id, phone_number) DO UPDATE SET scope = 'all';
        -- The callback list has its own suppression table; keep both in step.
        INSERT INTO public.callback_suppressions (organization_id, phone_number, reason)
        VALUES (v_org, v_phone, 'caller_opt_out')
        ON CONFLICT (organization_id, phone_number) DO NOTHING;
        -- Cancel callbacks already scheduled for this number.
        UPDATE public.callbacks SET status = 'canceled', updated_at = NOW()
         WHERE organization_id = v_org AND destination_phone = v_phone AND status = 'scheduled';
        INSERT INTO public.compliance_events (organization_id, call_ref, event_type, source, phone_hash, phone_last4, details)
        VALUES (v_org, NEW.call_ref, 'suppression_added', 'database', public.compliance_phone_hash(v_phone), right(v_phone, 4),
                jsonb_build_object('reason', 'caller_voice_request'));
    END IF;

    -- Erasure: open a request (completed later by compliance_erase_request()).
    IF NEW.event_type = 'erasure_requested' THEN
        INSERT INTO public.data_erasure_requests
            (organization_id, phone_e164, phone_hash, phone_last4, call_ref, source, status, due_by)
        VALUES (v_org, v_phone, public.compliance_phone_hash(v_phone), right(v_phone, 4), NEW.call_ref, 'voice_call',
                CASE WHEN v_phone IS NULL THEN 'needs_lookup' ELSE 'received' END, NOW() + INTERVAL '30 days')
        ON CONFLICT DO NOTHING;
    END IF;

    RETURN NEW;
END;
$$;
DROP TRIGGER IF EXISTS compliance_events_apply ON public.compliance_events;
CREATE TRIGGER compliance_events_apply
    AFTER INSERT ON public.compliance_events
    FOR EACH ROW EXECUTE FUNCTION public.compliance_events_apply();

-- Erasure requests opened before the call row existed: fill in the number later.
CREATE OR REPLACE FUNCTION public.compliance_resolve_pending_erasures()
RETURNS INT LANGUAGE plpgsql SECURITY DEFINER
SET search_path = ''
AS $$
DECLARE n INT;
BEGIN
    UPDATE public.data_erasure_requests r
       SET phone_e164 = public.compliance_normalize_phone(c.caller_number),
           phone_hash = public.compliance_phone_hash(c.caller_number),
           phone_last4 = right(public.compliance_normalize_phone(c.caller_number), 4),
           organization_id = coalesce(r.organization_id, c.organization_id),
           status = 'received', updated_at = NOW()
      FROM public.calls c
     WHERE r.status = 'needs_lookup'
       AND (c.id::text = r.call_ref OR c.provider_call_id = r.call_ref);
    GET DIAGNOSTICS n = ROW_COUNT;
    RETURN n;
END;
$$;

-- ---------------------------------------------------------------------------
-- 8. Erasure: delete/anonymise one person's data. DRY RUN unless p_dry_run = false.
-- ---------------------------------------------------------------------------
-- Deletes: call_leads, leads, call_transcripts, call_summaries for the person's calls,
-- and leads/call_leads with their number. Anonymises the calls rows (number -> 'erased',
-- recording link removed, metadata cleared) so billing and counts still add up.
-- KEEPS: the do-not-contact entry (needed to honour it) and the audit trail (no number).
-- NOT DONE HERE: the audio file at Exotel (delete it there; see README).
CREATE OR REPLACE FUNCTION public.compliance_erase_request(
    p_request_id UUID,
    p_dry_run BOOLEAN DEFAULT TRUE,
    p_actor UUID DEFAULT NULL
)
RETURNS JSONB LANGUAGE plpgsql SECURITY DEFINER
SET search_path = ''
AS $$
DECLARE
    r public.data_erasure_requests%ROWTYPE;
    v_calls UUID[];
    v_call_refs TEXT[];
    v_counts JSONB;
    n_leads INT; n_call_leads INT; n_transcripts INT; n_summaries INT; n_calls INT;
BEGIN
    SELECT * INTO r FROM public.data_erasure_requests WHERE id = p_request_id FOR UPDATE;
    IF NOT FOUND THEN RAISE EXCEPTION 'erasure request % not found', p_request_id; END IF;
    IF r.status NOT IN ('received') THEN
        RAISE EXCEPTION 'erasure request % is %; only received requests can run', p_request_id, r.status;
    END IF;
    IF r.organization_id IS NULL OR r.phone_e164 IS NULL THEN
        RAISE EXCEPTION 'erasure request % has no organisation or number yet', p_request_id;
    END IF;

    SELECT coalesce(array_agg(c.id), '{}'), coalesce(array_agg(c.id::text) || array_agg(c.provider_call_id), '{}')
      INTO v_calls, v_call_refs
      FROM public.calls c
     WHERE c.organization_id = r.organization_id
       AND public.compliance_normalize_phone(c.caller_number) = r.phone_e164;

    SELECT count(*) INTO n_call_leads FROM public.call_leads
     WHERE (organization_id = r.organization_id OR organization_id IS NULL)
       AND (call_id = ANY (v_call_refs) OR public.compliance_normalize_phone(callback_number) = r.phone_e164);
    SELECT count(*) INTO n_leads FROM public.leads
     WHERE organization_id = r.organization_id
       AND (public.compliance_normalize_phone(phone_number) = r.phone_e164 OR source_call_id = ANY (v_calls));
    SELECT count(*) INTO n_transcripts FROM public.call_transcripts WHERE call_id = ANY (v_calls);
    SELECT count(*) INTO n_summaries FROM public.call_summaries WHERE call_id = ANY (v_calls);
    n_calls := coalesce(array_length(v_calls, 1), 0);

    v_counts := jsonb_build_object('call_leads', n_call_leads, 'leads', n_leads, 'call_transcripts', n_transcripts,
                                   'call_summaries', n_summaries, 'calls_anonymised', n_calls, 'dry_run', p_dry_run);
    IF p_dry_run THEN
        RETURN v_counts;
    END IF;

    DELETE FROM public.call_leads
     WHERE (organization_id = r.organization_id OR organization_id IS NULL)
       AND (call_id = ANY (v_call_refs) OR public.compliance_normalize_phone(callback_number) = r.phone_e164);
    DELETE FROM public.leads
     WHERE organization_id = r.organization_id
       AND (public.compliance_normalize_phone(phone_number) = r.phone_e164 OR source_call_id = ANY (v_calls));
    DELETE FROM public.call_transcripts WHERE call_id = ANY (v_calls);
    DELETE FROM public.call_summaries WHERE call_id = ANY (v_calls);
    UPDATE public.calls
       SET caller_number = 'erased', recording_url = NULL,
           metadata = jsonb_build_object('erased_at', NOW(), 'erasure_request_id', r.id), updated_at = NOW()
     WHERE id = ANY (v_calls);

    UPDATE public.data_erasure_requests
       SET status = 'completed', completed_at = NOW(), completed_by = p_actor,
           result = v_counts, phone_e164 = NULL, updated_at = NOW()
     WHERE id = r.id;
    INSERT INTO public.compliance_events (organization_id, call_ref, event_type, source, actor_user_id, phone_hash, phone_last4, details)
    VALUES (r.organization_id, r.call_ref, 'erasure_completed', 'database', p_actor, r.phone_hash, r.phone_last4,
            v_counts || jsonb_build_object('request_id', r.id));
    RETURN v_counts;
END;
$$;

-- ---------------------------------------------------------------------------
-- 9. Retention purge. DRY RUN unless p_dry_run = false, and only categories whose
--    policy has auto_delete_enabled = true are touched. No schedule is created.
-- ---------------------------------------------------------------------------
CREATE OR REPLACE FUNCTION public.compliance_retention_purge(p_dry_run BOOLEAN DEFAULT TRUE)
RETURNS JSONB LANGUAGE plpgsql SECURITY DEFINER
SET search_path = ''
AS $$
DECLARE
    p RECORD;
    v_out JSONB := '{}'::jsonb;
    n INT;
    cutoff TIMESTAMPTZ;
BEGIN
    FOR p IN
        SELECT DISTINCT ON (o.id, d.data_category) o.id AS org_id, d.data_category, d.retention_days, d.auto_delete_enabled
          FROM public.organizations o
          JOIN public.data_retention_policies d ON d.organization_id = o.id OR d.organization_id IS NULL
         WHERE d.data_category IN ('call_recording', 'call_transcript', 'call_summary', 'call_lead')
         ORDER BY o.id, d.data_category, (d.organization_id IS NULL)  -- org-specific policy wins
    LOOP
        CONTINUE WHEN NOT p.auto_delete_enabled;
        cutoff := NOW() - make_interval(days => p.retention_days);
        IF p.data_category = 'call_recording' THEN
            SELECT count(*) INTO n FROM public.calls WHERE organization_id = p.org_id AND recording_url IS NOT NULL AND created_at < cutoff;
            IF NOT p_dry_run THEN
                UPDATE public.calls SET recording_url = NULL, updated_at = NOW()
                 WHERE organization_id = p.org_id AND recording_url IS NOT NULL AND created_at < cutoff;
            END IF;
        ELSIF p.data_category = 'call_transcript' THEN
            SELECT count(*) INTO n FROM public.call_transcripts WHERE organization_id = p.org_id AND created_at < cutoff;
            IF NOT p_dry_run THEN
                DELETE FROM public.call_transcripts WHERE organization_id = p.org_id AND created_at < cutoff;
            END IF;
        ELSIF p.data_category = 'call_summary' THEN
            SELECT count(*) INTO n FROM public.call_summaries WHERE organization_id = p.org_id AND created_at < cutoff;
            IF NOT p_dry_run THEN
                DELETE FROM public.call_summaries WHERE organization_id = p.org_id AND created_at < cutoff;
            END IF;
        ELSE
            SELECT count(*) INTO n FROM public.call_leads WHERE organization_id = p.org_id AND created_at < cutoff;
            IF NOT p_dry_run THEN
                DELETE FROM public.call_leads WHERE organization_id = p.org_id AND created_at < cutoff;
            END IF;
        END IF;
        v_out := v_out || jsonb_build_object(p.org_id::text || ':' || p.data_category, n);
    END LOOP;
    IF NOT p_dry_run THEN
        INSERT INTO public.compliance_events (event_type, source, details)
        VALUES ('retention_purge_run', 'database', v_out);
    END IF;
    RETURN v_out || jsonb_build_object('dry_run', p_dry_run);
END;
$$;

-- Recording playback is refused when the caller objected or the data was erased.
CREATE OR REPLACE FUNCTION public.compliance_recording_allowed(p_call_id UUID)
RETURNS BOOLEAN LANGUAGE sql STABLE SECURITY DEFINER
SET search_path = ''
AS $$
    SELECT NOT EXISTS (
        SELECT 1 FROM public.call_consents cc
          JOIN public.calls c ON c.id = p_call_id
         WHERE (cc.call_id = p_call_id OR cc.call_ref = p_call_id::text OR cc.call_ref = c.provider_call_id)
           AND (cc.recording_consent IS FALSE OR cc.erasure_requested_at IS NOT NULL)
    );
$$;

-- ---------------------------------------------------------------------------
-- 10. Access: backend (service_role) only
-- ---------------------------------------------------------------------------
ALTER TABLE public.compliance_events       ENABLE ROW LEVEL SECURITY;
ALTER TABLE public.call_consents           ENABLE ROW LEVEL SECURITY;
ALTER TABLE public.data_erasure_requests   ENABLE ROW LEVEL SECURITY;
ALTER TABLE public.data_retention_policies ENABLE ROW LEVEL SECURITY;
ALTER TABLE public.personal_data_inventory ENABLE ROW LEVEL SECURITY;
ALTER TABLE public.contact_consents        ENABLE ROW LEVEL SECURITY;
ALTER TABLE public.dlt_declarations        ENABLE ROW LEVEL SECURITY;
ALTER TABLE public.dnd_scrub_results       ENABLE ROW LEVEL SECURITY;

REVOKE ALL ON public.compliance_events, public.call_consents, public.data_erasure_requests,
              public.data_retention_policies, public.personal_data_inventory, public.contact_consents,
              public.dlt_declarations, public.dnd_scrub_results
  FROM anon, authenticated;
GRANT SELECT, INSERT, UPDATE ON public.compliance_events TO service_role;  -- UPDATE only for idempotent retries
GRANT SELECT, INSERT, UPDATE, DELETE ON public.call_consents, public.data_erasure_requests,
              public.data_retention_policies, public.personal_data_inventory, public.contact_consents,
              public.dlt_declarations, public.dnd_scrub_results
  TO service_role;

REVOKE ALL ON FUNCTION public.compliance_events_apply() FROM PUBLIC, anon, authenticated;
REVOKE ALL ON FUNCTION public.compliance_events_immutable() FROM PUBLIC, anon, authenticated;
REVOKE ALL ON FUNCTION public.compliance_resolve_pending_erasures() FROM PUBLIC, anon, authenticated;
REVOKE ALL ON FUNCTION public.compliance_erase_request(UUID, BOOLEAN, UUID) FROM PUBLIC, anon, authenticated;
REVOKE ALL ON FUNCTION public.compliance_retention_purge(BOOLEAN) FROM PUBLIC, anon, authenticated;
REVOKE ALL ON FUNCTION public.compliance_recording_allowed(UUID) FROM PUBLIC, anon, authenticated;
GRANT EXECUTE ON FUNCTION public.compliance_resolve_pending_erasures() TO service_role;
GRANT EXECUTE ON FUNCTION public.compliance_erase_request(UUID, BOOLEAN, UUID) TO service_role;
GRANT EXECUTE ON FUNCTION public.compliance_retention_purge(BOOLEAN) TO service_role;
GRANT EXECUTE ON FUNCTION public.compliance_recording_allowed(UUID) TO service_role;

-- <<< privacy-and-telecom-compliance

COMMIT;
