-- ==============================================================================
-- VoiceKing: full schema for a brand-new Supabase project (one transaction)
-- Built from backend-whatsapp/migrations 00001-00016 (verbatim, in order),
-- plus tables the backend models need but no migration created, agent_prompts,
-- call_leads, RLS on every table, and private Storage buckets.
-- Any error rolls the whole thing back.
-- ==============================================================================

BEGIN;


-- ############################################################################
-- 00001_extensions_and_helpers.sql
-- ############################################################################
-- ==============================================================================
-- Migration 00001: Extensions and Base Trigger Helpers
-- Project: Edu-Voice-Ai
-- Description: Enables required PostgreSQL extensions (pgcrypto, pgvector) and
--              creates common updated_at trigger helper.
-- ==============================================================================

-- 1. Enable Required Extensions
DO $$
BEGIN
    CREATE EXTENSION IF NOT EXISTS "pgcrypto";
EXCEPTION WHEN OTHERS THEN
    RAISE NOTICE 'pgcrypto extension notice: %', SQLERRM;
END $$;

DO $$
BEGIN
    CREATE EXTENSION IF NOT EXISTS "vector";
EXCEPTION WHEN OTHERS THEN
    RAISE NOTICE 'vector extension not available in this environment; skipping pgvector initialization.';
END $$;

-- 2. Timestamp Trigger Function
-- Automatically updates updated_at column on row modification
CREATE OR REPLACE FUNCTION public.handle_updated_at()
RETURNS TRIGGER AS $$
BEGIN
    NEW.updated_at = NOW();
    RETURN NEW;
END;
$$ LANGUAGE plpgsql SECURITY DEFINER SET search_path = public;


-- ############################################################################
-- 00002_organizations_and_users.sql
-- ############################################################################
-- ==============================================================================
-- Migration 00002: Organizations, Profiles, and Memberships
-- Project: Edu-Voice-Ai
-- Description: Core tenancy, identity entities, membership helpers, and auth triggers.
-- ==============================================================================

-- 1. Profiles Table (1:1 with auth.users)
CREATE TABLE IF NOT EXISTS public.profiles (
    id UUID PRIMARY KEY REFERENCES auth.users(id) ON DELETE CASCADE,
    email TEXT NOT NULL,
    full_name TEXT,
    phone_number TEXT,
    avatar_url TEXT,
    created_at TIMESTAMPTZ NOT NULL DEFAULT NOW(),
    updated_at TIMESTAMPTZ NOT NULL DEFAULT NOW()
);

CREATE TRIGGER set_profiles_updated_at
    BEFORE UPDATE ON public.profiles
    FOR EACH ROW
    EXECUTE FUNCTION public.handle_updated_at();

-- 2. Organizations Table (Educational Institutions / Tenants)
CREATE TABLE IF NOT EXISTS public.organizations (
    id UUID PRIMARY KEY DEFAULT gen_random_uuid(),
    name TEXT NOT NULL,
    slug TEXT UNIQUE NOT NULL,
    institution_type TEXT NOT NULL DEFAULT 'college' 
        CHECK (institution_type IN ('school', 'college', 'coaching_institute', 'training_institute', 'university', 'other')),
    website TEXT,
    address JSONB DEFAULT '{}'::jsonb,
    timezone TEXT NOT NULL DEFAULT 'Asia/Kolkata',
    primary_contact_name TEXT,
    primary_contact_phone TEXT,
    primary_contact_email TEXT,
    is_active BOOLEAN NOT NULL DEFAULT TRUE,
    created_at TIMESTAMPTZ NOT NULL DEFAULT NOW(),
    updated_at TIMESTAMPTZ NOT NULL DEFAULT NOW()
);

CREATE INDEX idx_organizations_slug ON public.organizations(slug);
CREATE INDEX idx_organizations_is_active ON public.organizations(is_active);

CREATE TRIGGER set_organizations_updated_at
    BEFORE UPDATE ON public.organizations
    FOR EACH ROW
    EXECUTE FUNCTION public.handle_updated_at();

-- 3. Organization Members Table (Role-based access per tenant)
CREATE TABLE IF NOT EXISTS public.organization_members (
    id UUID PRIMARY KEY DEFAULT gen_random_uuid(),
    organization_id UUID NOT NULL REFERENCES public.organizations(id) ON DELETE CASCADE,
    user_id UUID NOT NULL REFERENCES public.profiles(id) ON DELETE CASCADE,
    role TEXT NOT NULL DEFAULT 'counselor'
        CHECK (role IN ('owner', 'admin', 'counselor', 'viewer')),
    created_at TIMESTAMPTZ NOT NULL DEFAULT NOW(),
    updated_at TIMESTAMPTZ NOT NULL DEFAULT NOW(),
    CONSTRAINT uq_organization_user UNIQUE (organization_id, user_id)
);

CREATE INDEX idx_org_members_org_id ON public.organization_members(organization_id);
CREATE INDEX idx_org_members_user_id ON public.organization_members(user_id);
CREATE INDEX idx_org_members_role ON public.organization_members(role);

CREATE TRIGGER set_organization_members_updated_at
    BEFORE UPDATE ON public.organization_members
    FOR EACH ROW
    EXECUTE FUNCTION public.handle_updated_at();

-- 4. Tenant Auth Helper Functions (Defined after organization_members table exists)
CREATE OR REPLACE FUNCTION public.get_auth_user_org_ids()
RETURNS SETOF UUID AS $$
BEGIN
    RETURN QUERY
    SELECT organization_id
    FROM public.organization_members
    WHERE user_id = auth.uid();
END;
$$ LANGUAGE plpgsql STABLE SECURITY DEFINER SET search_path = public;

CREATE OR REPLACE FUNCTION public.has_org_role(
    p_organization_id UUID,
    p_allowed_roles TEXT[]
)
RETURNS BOOLEAN AS $$
BEGIN
    RETURN EXISTS (
        SELECT 1
        FROM public.organization_members
        WHERE organization_id = p_organization_id
          AND user_id = auth.uid()
          AND role = ANY(p_allowed_roles)
    );
END;
$$ LANGUAGE plpgsql STABLE SECURITY DEFINER SET search_path = public;

REVOKE ALL ON FUNCTION public.get_auth_user_org_ids FROM PUBLIC, anon;
GRANT EXECUTE ON FUNCTION public.get_auth_user_org_ids TO authenticated, service_role;

REVOKE ALL ON FUNCTION public.has_org_role FROM PUBLIC, anon;
GRANT EXECUTE ON FUNCTION public.has_org_role TO authenticated, service_role;

-- 5. Subscriptions / Plan Limits Table
CREATE TABLE IF NOT EXISTS public.subscriptions (
    id UUID PRIMARY KEY DEFAULT gen_random_uuid(),
    organization_id UUID NOT NULL REFERENCES public.organizations(id) ON DELETE CASCADE,
    plan_tier TEXT NOT NULL DEFAULT 'trial'
        CHECK (plan_tier IN ('trial', 'basic', 'pro', 'enterprise')),
    status TEXT NOT NULL DEFAULT 'trialing'
        CHECK (status IN ('trialing', 'active', 'past_due', 'canceled', 'paused')),
    billing_cycle TEXT NOT NULL DEFAULT 'monthly'
        CHECK (billing_cycle IN ('monthly', 'yearly')),
    voice_minutes_limit INT NOT NULL DEFAULT 500,
    phone_numbers_limit INT NOT NULL DEFAULT 1,
    agents_limit INT NOT NULL DEFAULT 3,
    current_period_start TIMESTAMPTZ NOT NULL DEFAULT NOW(),
    current_period_end TIMESTAMPTZ NOT NULL DEFAULT (NOW() + INTERVAL '14 days'),
    created_at TIMESTAMPTZ NOT NULL DEFAULT NOW(),
    updated_at TIMESTAMPTZ NOT NULL DEFAULT NOW(),
    CONSTRAINT uq_subscription_org UNIQUE (organization_id)
);

CREATE INDEX idx_subscriptions_status ON public.subscriptions(status);

CREATE TRIGGER set_subscriptions_updated_at
    BEFORE UPDATE ON public.subscriptions
    FOR EACH ROW
    EXECUTE FUNCTION public.handle_updated_at();

-- 6. Atomic Organization Creation Function with First Owner
CREATE OR REPLACE FUNCTION public.create_organization_with_owner(
    p_name TEXT,
    p_slug TEXT,
    p_institution_type TEXT DEFAULT 'college',
    p_website TEXT DEFAULT NULL,
    p_timezone TEXT DEFAULT 'Asia/Kolkata',
    p_primary_contact_name TEXT DEFAULT NULL,
    p_primary_contact_phone TEXT DEFAULT NULL,
    p_primary_contact_email TEXT DEFAULT NULL
)
RETURNS UUID AS $$
DECLARE
    v_org_id UUID;
    v_user_id UUID;
BEGIN
    v_user_id := auth.uid();
    IF v_user_id IS NULL THEN
        RAISE EXCEPTION 'Authentication required to create an organization';
    END IF;

    -- Ensure profile exists for auth user
    INSERT INTO public.profiles (id, email)
    VALUES (v_user_id, COALESCE(auth.jwt()->>'email', ''))
    ON CONFLICT (id) DO NOTHING;

    -- Insert organization
    INSERT INTO public.organizations (
        name, slug, institution_type, website, timezone,
        primary_contact_name, primary_contact_phone, primary_contact_email
    )
    VALUES (
        p_name, p_slug, p_institution_type, p_website, p_timezone,
        p_primary_contact_name, p_primary_contact_phone, p_primary_contact_email
    )
    RETURNING id INTO v_org_id;

    -- Assign creating user as initial owner
    INSERT INTO public.organization_members (organization_id, user_id, role)
    VALUES (v_org_id, v_user_id, 'owner');

    -- Initialize trial subscription
    INSERT INTO public.subscriptions (organization_id, plan_tier, status, voice_minutes_limit)
    VALUES (v_org_id, 'trial', 'trialing', 500);

    RETURN v_org_id;
END;
$$ LANGUAGE plpgsql SECURITY DEFINER SET search_path = public;

REVOKE ALL ON FUNCTION public.create_organization_with_owner FROM PUBLIC, anon;
GRANT EXECUTE ON FUNCTION public.create_organization_with_owner TO authenticated, service_role;

-- 7. Automatic Profile Creation Trigger on Supabase Auth Sign Up
CREATE OR REPLACE FUNCTION public.handle_new_auth_user()
RETURNS TRIGGER AS $$
BEGIN
    INSERT INTO public.profiles (id, email, full_name, avatar_url)
    VALUES (
        NEW.id,
        NEW.email,
        COALESCE(NEW.raw_user_meta_data->>'full_name', NEW.raw_user_meta_data->>'name', ''),
        COALESCE(NEW.raw_user_meta_data->>'avatar_url', '')
    )
    ON CONFLICT (id) DO NOTHING;
    RETURN NEW;
END;
$$ LANGUAGE plpgsql SECURITY DEFINER SET search_path = public;

DROP TRIGGER IF EXISTS on_auth_user_created ON auth.users;
CREATE TRIGGER on_auth_user_created
    AFTER INSERT ON auth.users
    FOR EACH ROW
    EXECUTE FUNCTION public.handle_new_auth_user();


-- ############################################################################
-- 00003_agents_and_telephony.sql
-- ############################################################################
-- ==============================================================================
-- Migration 00003: AI Agents, Configurations, and Telephony Phone Numbers
-- Project: Edu-Voice-Ai
-- Description: Agent definitions (Admission AI, Attendance AI, etc.), speech/voice
--              parameters, operating hours, Exotel virtual numbers and routing.
-- ==============================================================================

-- 1. Agents Table
CREATE TABLE IF NOT EXISTS public.agents (
    id UUID PRIMARY KEY DEFAULT gen_random_uuid(),
    organization_id UUID NOT NULL REFERENCES public.organizations(id) ON DELETE CASCADE,
    name TEXT NOT NULL,
    agent_type TEXT NOT NULL DEFAULT 'admission_ai'
        CHECK (agent_type IN ('admission_ai', 'attendance_ai', 'fee_reminder_ai', 'general_enquiry_ai')),
    description TEXT,
    is_active BOOLEAN NOT NULL DEFAULT TRUE,
    created_at TIMESTAMPTZ NOT NULL DEFAULT NOW(),
    updated_at TIMESTAMPTZ NOT NULL DEFAULT NOW(),
    CONSTRAINT uq_agents_id_org UNIQUE (id, organization_id)
);

CREATE INDEX idx_agents_org_id ON public.agents(organization_id);
CREATE INDEX idx_agents_type ON public.agents(agent_type);
CREATE INDEX idx_agents_is_active ON public.agents(is_active);

CREATE TRIGGER set_agents_updated_at
    BEFORE UPDATE ON public.agents
    FOR EACH ROW
    EXECUTE FUNCTION public.handle_updated_at();

-- 2. Agent Configs Table (Prompting, Voice, Handoff & Speech Settings)
CREATE TABLE IF NOT EXISTS public.agent_configs (
    id UUID PRIMARY KEY DEFAULT gen_random_uuid(),
    agent_id UUID NOT NULL,
    organization_id UUID NOT NULL,
    primary_language TEXT NOT NULL DEFAULT 'en-IN',
    supported_languages TEXT[] NOT NULL DEFAULT ARRAY['en-IN', 'hi-IN', 'te-IN']::TEXT[],
    voice_id TEXT NOT NULL DEFAULT 'qwen3_indian_female_1',
    voice_speed NUMERIC(3,2) NOT NULL DEFAULT 1.00,
    system_prompt TEXT NOT NULL DEFAULT 'You are a warm, professional admission counselor for an educational institution. Answer questions accurately based strictly on the provided knowledge base. If you do not know the answer, offer to connect the caller to a human counselor.',
    welcome_message TEXT DEFAULT 'Hello! Thank you for calling our admissions office. How may I assist you today?',
    allow_barge_in BOOLEAN NOT NULL DEFAULT TRUE,
    vad_silence_threshold_ms INT NOT NULL DEFAULT 400,
    human_handoff_enabled BOOLEAN NOT NULL DEFAULT TRUE,
    human_handoff_number TEXT,
    human_handoff_condition TEXT NOT NULL DEFAULT 'on_request_or_unknown',
    operating_hours JSONB NOT NULL DEFAULT '{"enabled": false, "timezone": "Asia/Kolkata", "start_time": "09:00", "end_time": "19:00", "working_days": [1,2,3,4,5,6]}'::jsonb,
    max_call_duration_seconds INT NOT NULL DEFAULT 600,
    custom_settings JSONB NOT NULL DEFAULT '{}'::jsonb,
    created_at TIMESTAMPTZ NOT NULL DEFAULT NOW(),
    updated_at TIMESTAMPTZ NOT NULL DEFAULT NOW(),
    CONSTRAINT uq_agent_config UNIQUE (agent_id),
    CONSTRAINT fk_agent_configs_agent_org FOREIGN KEY (agent_id, organization_id)
        REFERENCES public.agents(id, organization_id) ON DELETE CASCADE
);

CREATE INDEX idx_agent_configs_org_id ON public.agent_configs(organization_id);

CREATE TRIGGER set_agent_configs_updated_at
    BEFORE UPDATE ON public.agent_configs
    FOR EACH ROW
    EXECUTE FUNCTION public.handle_updated_at();

-- 3. Phone Numbers Table (Exotel Indian Virtual / Inbound Numbers)
CREATE TABLE IF NOT EXISTS public.phone_numbers (
    id UUID PRIMARY KEY DEFAULT gen_random_uuid(),
    organization_id UUID NOT NULL REFERENCES public.organizations(id) ON DELETE CASCADE,
    phone_number TEXT UNIQUE NOT NULL,
    provider TEXT NOT NULL DEFAULT 'exotel',
    provider_sid TEXT,
    country_code TEXT NOT NULL DEFAULT 'IN',
    status TEXT NOT NULL DEFAULT 'active'
        CHECK (status IN ('active', 'provisioning', 'suspended', 'released')),
    created_at TIMESTAMPTZ NOT NULL DEFAULT NOW(),
    updated_at TIMESTAMPTZ NOT NULL DEFAULT NOW(),
    CONSTRAINT uq_phone_numbers_id_org UNIQUE (id, organization_id)
);

CREATE INDEX idx_phone_numbers_org_id ON public.phone_numbers(organization_id);
CREATE INDEX idx_phone_numbers_status ON public.phone_numbers(status);

CREATE TRIGGER set_phone_numbers_updated_at
    BEFORE UPDATE ON public.phone_numbers
    FOR EACH ROW
    EXECUTE FUNCTION public.handle_updated_at();

-- 4. Phone Assignments Table (Routes inbound number to an AI agent)
CREATE TABLE IF NOT EXISTS public.phone_assignments (
    id UUID PRIMARY KEY DEFAULT gen_random_uuid(),
    organization_id UUID NOT NULL,
    phone_number_id UUID NOT NULL,
    agent_id UUID NOT NULL,
    is_active BOOLEAN NOT NULL DEFAULT TRUE,
    created_at TIMESTAMPTZ NOT NULL DEFAULT NOW(),
    updated_at TIMESTAMPTZ NOT NULL DEFAULT NOW(),
    CONSTRAINT uq_phone_assignment UNIQUE (phone_number_id),
    CONSTRAINT fk_phone_assignments_phone_org FOREIGN KEY (phone_number_id, organization_id)
        REFERENCES public.phone_numbers(id, organization_id) ON DELETE CASCADE,
    CONSTRAINT fk_phone_assignments_agent_org FOREIGN KEY (agent_id, organization_id)
        REFERENCES public.agents(id, organization_id) ON DELETE CASCADE
);

CREATE INDEX idx_phone_assign_org_id ON public.phone_assignments(organization_id);
CREATE INDEX idx_phone_assign_agent_id ON public.phone_assignments(agent_id);

CREATE TRIGGER set_phone_assignments_updated_at
    BEFORE UPDATE ON public.phone_assignments
    FOR EACH ROW
    EXECUTE FUNCTION public.handle_updated_at();


-- ############################################################################
-- 00004_knowledge_and_rag.sql
-- ############################################################################
-- ==============================================================================
-- Migration 00004: Institutional Knowledge Base and Vector RAG
-- Project: Edu-Voice-Ai
-- Description: Document storage, chunking, and 1024-dimensional vector embeddings
--              (using BAAI/bge-m3) with pgvector HNSW index and retrieval RPC.
-- ==============================================================================

-- 1. Knowledge Documents Table
CREATE TABLE IF NOT EXISTS public.knowledge_documents (
    id UUID PRIMARY KEY DEFAULT gen_random_uuid(),
    organization_id UUID NOT NULL REFERENCES public.organizations(id) ON DELETE CASCADE,
    title TEXT NOT NULL,
    source_type TEXT NOT NULL DEFAULT 'pdf'
        CHECK (source_type IN ('pdf', 'docx', 'txt', 'csv', 'faq', 'manual_text', 'web_page')),
    category TEXT NOT NULL DEFAULT 'admissions'
        CHECK (category IN ('admissions', 'courses', 'fees', 'hostel', 'placements', 'general', 'policy')),
    file_url TEXT,
    file_size_bytes BIGINT,
    status TEXT NOT NULL DEFAULT 'pending'
        CHECK (status IN ('pending', 'processing', 'indexed', 'failed')),
    error_message TEXT,
    total_chunks INT NOT NULL DEFAULT 0,
    metadata JSONB NOT NULL DEFAULT '{}'::jsonb,
    created_at TIMESTAMPTZ NOT NULL DEFAULT NOW(),
    updated_at TIMESTAMPTZ NOT NULL DEFAULT NOW(),
    CONSTRAINT uq_k_docs_id_org UNIQUE (id, organization_id)
);

CREATE INDEX idx_k_docs_org_id ON public.knowledge_documents(organization_id);
CREATE INDEX idx_k_docs_category ON public.knowledge_documents(category);
CREATE INDEX idx_k_docs_status ON public.knowledge_documents(status);

CREATE TRIGGER set_knowledge_documents_updated_at
    BEFORE UPDATE ON public.knowledge_documents
    FOR EACH ROW
    EXECUTE FUNCTION public.handle_updated_at();

-- 2. Knowledge Chunks Table with 1024-Dimension Vector Embeddings (BAAI/bge-m3)
DO $$
BEGIN
    IF EXISTS (SELECT 1 FROM pg_extension WHERE extname = 'vector') THEN
        CREATE TABLE IF NOT EXISTS public.knowledge_chunks (
            id UUID PRIMARY KEY DEFAULT gen_random_uuid(),
            organization_id UUID NOT NULL,
            document_id UUID NOT NULL,
            chunk_index INT NOT NULL,
            content TEXT NOT NULL,
            metadata JSONB NOT NULL DEFAULT '{}'::jsonb,
            embedding VECTOR(1024), -- BAAI/bge-m3 1024-dimensional dense vectors
            created_at TIMESTAMPTZ NOT NULL DEFAULT NOW(),
            CONSTRAINT uq_knowledge_chunk_index UNIQUE (document_id, chunk_index),
            CONSTRAINT fk_k_chunks_doc_org FOREIGN KEY (document_id, organization_id)
                REFERENCES public.knowledge_documents(id, organization_id) ON DELETE CASCADE
        );

        CREATE INDEX IF NOT EXISTS idx_k_chunks_org_id ON public.knowledge_chunks(organization_id);
        CREATE INDEX IF NOT EXISTS idx_k_chunks_doc_id ON public.knowledge_chunks(document_id);

        -- HNSW Vector Index for ultra-fast cosine similarity search
        CREATE INDEX IF NOT EXISTS idx_k_chunks_embedding_hnsw 
            ON public.knowledge_chunks 
            USING hnsw (embedding vector_cosine_ops)
            WITH (m = 16, ef_construction = 64);
    ELSE
        CREATE TABLE IF NOT EXISTS public.knowledge_chunks (
            id UUID PRIMARY KEY DEFAULT gen_random_uuid(),
            organization_id UUID NOT NULL,
            document_id UUID NOT NULL,
            chunk_index INT NOT NULL,
            content TEXT NOT NULL,
            metadata JSONB NOT NULL DEFAULT '{}'::jsonb,
            embedding TEXT, -- Fallback when pgvector extension is not compiled in host PG
            created_at TIMESTAMPTZ NOT NULL DEFAULT NOW(),
            CONSTRAINT uq_knowledge_chunk_index UNIQUE (document_id, chunk_index),
            CONSTRAINT fk_k_chunks_doc_org FOREIGN KEY (document_id, organization_id)
                REFERENCES public.knowledge_documents(id, organization_id) ON DELETE CASCADE
        );

        CREATE INDEX IF NOT EXISTS idx_k_chunks_org_id ON public.knowledge_chunks(organization_id);
        CREATE INDEX IF NOT EXISTS idx_k_chunks_doc_id ON public.knowledge_chunks(document_id);
        RAISE NOTICE 'pgvector not installed: knowledge_chunks created with fallback embedding TEXT column.';
    END IF;
END $$;

-- 3. Semantic Vector Search RPC Function (Secured against Cross-Tenant Leakage)
DO $$
BEGIN
    IF EXISTS (SELECT 1 FROM pg_extension WHERE extname = 'vector') THEN
        EXECUTE $fn$
        CREATE OR REPLACE FUNCTION public.match_knowledge_chunks(
            p_organization_id UUID,
            p_query_embedding VECTOR(1024),
            p_match_threshold FLOAT DEFAULT 0.60,
            p_match_count INT DEFAULT 5,
            p_category TEXT DEFAULT NULL
        )
        RETURNS TABLE (
            id UUID,
            document_id UUID,
            document_title TEXT,
            category TEXT,
            content TEXT,
            metadata JSONB,
            similarity FLOAT
        ) AS $body$
        BEGIN
            -- Security Check: If executed by an authenticated client, verify user is an active member of target organization
            IF auth.role() = 'authenticated' THEN
                IF NOT EXISTS (
                    SELECT 1 FROM public.organization_members
                    WHERE organization_id = p_organization_id
                      AND user_id = auth.uid()
                ) THEN
                    RAISE EXCEPTION 'Access denied to organization knowledge base';
                END IF;
            ELSIF auth.role() = 'anon' OR auth.role() IS NULL THEN
                -- Prevent unauthenticated/anon access
                RAISE EXCEPTION 'Authentication required for knowledge retrieval';
            END IF;

            RETURN QUERY
            SELECT
                kc.id,
                kc.document_id,
                kd.title AS document_title,
                kd.category,
                kc.content,
                kc.metadata,
                1 - (kc.embedding <=> p_query_embedding) AS similarity
            FROM public.knowledge_chunks kc
            INNER JOIN public.knowledge_documents kd ON kc.document_id = kd.id
            WHERE kc.organization_id = p_organization_id
              AND kd.status = 'indexed'
              AND (p_category IS NULL OR kd.category = p_category)
              AND (1 - (kc.embedding <=> p_query_embedding)) >= p_match_threshold
            ORDER BY kc.embedding <=> p_query_embedding ASC
            LIMIT p_match_count;
        END;
        $body$ LANGUAGE plpgsql STABLE SECURITY DEFINER SET search_path = public;

        REVOKE ALL ON FUNCTION public.match_knowledge_chunks FROM PUBLIC, anon;
        GRANT EXECUTE ON FUNCTION public.match_knowledge_chunks TO authenticated, service_role;
        $fn$;
    END IF;
END $$;


-- ############################################################################
-- 00005_calls_and_voice.sql
-- ############################################################################
-- ==============================================================================
-- Migration 00005: Voice Calls, Real-Time Transcripts, and AI Summaries
-- Project: Edu-Voice-Ai
-- Description: Call session records, multi-speaker turn-by-turn transcripts,
--              latency metrics, handoff tracking, and post-call AI summaries.
-- ==============================================================================

-- 1. Calls Table (Call Sessions)
CREATE TABLE IF NOT EXISTS public.calls (
    id UUID PRIMARY KEY DEFAULT gen_random_uuid(),
    organization_id UUID NOT NULL REFERENCES public.organizations(id) ON DELETE CASCADE,
    agent_id UUID,
    phone_number_id UUID,
    provider_call_id TEXT UNIQUE, -- Exotel Call SID
    caller_number TEXT NOT NULL,
    receiver_number TEXT NOT NULL,
    direction TEXT NOT NULL DEFAULT 'inbound'
        CHECK (direction IN ('inbound', 'outbound')),
    status TEXT NOT NULL DEFAULT 'initiated'
        CHECK (status IN ('initiated', 'ringing', 'in_progress', 'completed', 'busy', 'no_answer', 'failed', 'canceled')),
    started_at TIMESTAMPTZ,
    answered_at TIMESTAMPTZ,
    ended_at TIMESTAMPTZ,
    duration_seconds INT NOT NULL DEFAULT 0,
    recording_url TEXT,
    transferred_to_human BOOLEAN NOT NULL DEFAULT FALSE,
    transferred_to_phone TEXT,
    handoff_reason TEXT,
    handoff_at TIMESTAMPTZ,
    disconnect_reason TEXT,
    language_detected TEXT,
    metadata JSONB NOT NULL DEFAULT '{}'::jsonb,
    created_at TIMESTAMPTZ NOT NULL DEFAULT NOW(),
    updated_at TIMESTAMPTZ NOT NULL DEFAULT NOW(),
    CONSTRAINT uq_calls_id_org UNIQUE (id, organization_id),
    CONSTRAINT fk_calls_agent_org FOREIGN KEY (agent_id, organization_id)
        REFERENCES public.agents(id, organization_id) ON DELETE SET NULL,
    CONSTRAINT fk_calls_phone_org FOREIGN KEY (phone_number_id, organization_id)
        REFERENCES public.phone_numbers(id, organization_id) ON DELETE SET NULL
);

CREATE INDEX idx_calls_org_id ON public.calls(organization_id);
CREATE INDEX idx_calls_agent_id ON public.calls(agent_id);
CREATE INDEX idx_calls_caller ON public.calls(caller_number);
CREATE INDEX idx_calls_status ON public.calls(status);
CREATE INDEX idx_calls_created_at ON public.calls(created_at DESC);
CREATE INDEX idx_calls_provider_call_id ON public.calls(provider_call_id);

CREATE TRIGGER set_calls_updated_at
    BEFORE UPDATE ON public.calls
    FOR EACH ROW
    EXECUTE FUNCTION public.handle_updated_at();

-- 2. Call Transcripts Table (Turn-by-turn conversation log)
CREATE TABLE IF NOT EXISTS public.call_transcripts (
    id UUID PRIMARY KEY DEFAULT gen_random_uuid(),
    call_id UUID NOT NULL,
    organization_id UUID NOT NULL,
    speaker TEXT NOT NULL
        CHECK (speaker IN ('agent', 'caller', 'system', 'counselor')),
    message TEXT NOT NULL,
    language TEXT,
    confidence NUMERIC(4,3),
    turn_index INT NOT NULL,
    audio_timestamp_offset_ms INT,
    latency_ms INT, -- End-to-end turnaround latency in ms for agent responses
    created_at TIMESTAMPTZ NOT NULL DEFAULT NOW(),
    CONSTRAINT uq_call_transcript_turn UNIQUE (call_id, turn_index),
    CONSTRAINT fk_transcripts_call_org FOREIGN KEY (call_id, organization_id)
        REFERENCES public.calls(id, organization_id) ON DELETE CASCADE
);

CREATE INDEX idx_transcripts_call_id ON public.call_transcripts(call_id);
CREATE INDEX idx_transcripts_org_id ON public.call_transcripts(organization_id);
CREATE INDEX idx_transcripts_turn_index ON public.call_transcripts(call_id, turn_index ASC);

-- 3. Call Summaries Table (Post-call AI Intelligence)
CREATE TABLE IF NOT EXISTS public.call_summaries (
    id UUID PRIMARY KEY DEFAULT gen_random_uuid(),
    call_id UUID NOT NULL,
    organization_id UUID NOT NULL,
    summary TEXT NOT NULL,
    sentiment TEXT
        CHECK (sentiment IN ('positive', 'neutral', 'negative', 'frustrated', 'confused')),
    intent TEXT, -- e.g. 'admission_enquiry', 'fee_structure', 'hostel_facility'
    key_topics TEXT[] DEFAULT ARRAY[]::TEXT[],
    action_items TEXT[] DEFAULT ARRAY[]::TEXT[],
    caller_satisfaction_score INT CHECK (caller_satisfaction_score BETWEEN 1 AND 5),
    created_at TIMESTAMPTZ NOT NULL DEFAULT NOW(),
    CONSTRAINT uq_call_summary UNIQUE (call_id),
    CONSTRAINT fk_call_summaries_call_org FOREIGN KEY (call_id, organization_id)
        REFERENCES public.calls(id, organization_id) ON DELETE CASCADE
);

CREATE INDEX idx_call_summaries_org_id ON public.call_summaries(organization_id);
CREATE INDEX idx_call_summaries_sentiment ON public.call_summaries(sentiment);


-- ############################################################################
-- 00006_leads_and_followups.sql
-- ############################################################################
-- ==============================================================================
-- Migration 00006: Admission Leads and Counselor Follow-ups
-- Project: Edu-Voice-Ai
-- Description: Lead qualification records extracted from Admission AI conversations,
--              structured student metadata, lead scoring, and counselor follow-up tasks.
-- ==============================================================================

-- 1. Leads Table (Admission Enquiries & Prospects)
CREATE TABLE IF NOT EXISTS public.leads (
    id UUID PRIMARY KEY DEFAULT gen_random_uuid(),
    organization_id UUID NOT NULL REFERENCES public.organizations(id) ON DELETE CASCADE,
    source_call_id UUID,
    full_name TEXT,
    phone_number TEXT NOT NULL,
    email TEXT,
    interested_course TEXT,
    qualification TEXT,
    preferred_batch TEXT,
    status TEXT NOT NULL DEFAULT 'new'
        CHECK (status IN (
            'new',
            'interested',
            'highly_interested',
            'follow_up_required',
            'not_interested',
            'callback_requested',
            'converted',
            'lost'
        )),
    interest_level TEXT NOT NULL DEFAULT 'medium'
        CHECK (interest_level IN ('high', 'medium', 'low', 'unclear')),
    lead_score INT NOT NULL DEFAULT 50
        CHECK (lead_score BETWEEN 0 AND 100),
    notes TEXT,
    assigned_to_user_id UUID REFERENCES public.profiles(id) ON DELETE SET NULL,
    extracted_data JSONB NOT NULL DEFAULT '{}'::jsonb,
    created_at TIMESTAMPTZ NOT NULL DEFAULT NOW(),
    updated_at TIMESTAMPTZ NOT NULL DEFAULT NOW(),
    CONSTRAINT uq_leads_id_org UNIQUE (id, organization_id),
    CONSTRAINT fk_leads_call_org FOREIGN KEY (source_call_id, organization_id)
        REFERENCES public.calls(id, organization_id) ON DELETE SET NULL
);

CREATE INDEX idx_leads_org_id ON public.leads(organization_id);
CREATE INDEX idx_leads_phone ON public.leads(phone_number);
CREATE INDEX idx_leads_status ON public.leads(status);
CREATE INDEX idx_leads_interest_level ON public.leads(interest_level);
CREATE INDEX idx_leads_assigned_user ON public.leads(assigned_to_user_id);
CREATE INDEX idx_leads_created_at ON public.leads(created_at DESC);

CREATE TRIGGER set_leads_updated_at
    BEFORE UPDATE ON public.leads
    FOR EACH ROW
    EXECUTE FUNCTION public.handle_updated_at();

-- 2. Follow-ups Table (Scheduled calls, tasks, callbacks)
CREATE TABLE IF NOT EXISTS public.followups (
    id UUID PRIMARY KEY DEFAULT gen_random_uuid(),
    organization_id UUID NOT NULL REFERENCES public.organizations(id) ON DELETE CASCADE,
    lead_id UUID NOT NULL,
    call_id UUID,
    assigned_to_user_id UUID REFERENCES public.profiles(id) ON DELETE SET NULL,
    scheduled_at TIMESTAMPTZ NOT NULL,
    status TEXT NOT NULL DEFAULT 'pending'
        CHECK (status IN ('pending', 'completed', 'rescheduled', 'canceled', 'missed')),
    followup_type TEXT NOT NULL DEFAULT 'phone_call'
        CHECK (followup_type IN ('phone_call', 'whatsapp', 'email', 'in_person_visit')),
    notes TEXT,
    outcome TEXT,
    completed_at TIMESTAMPTZ,
    created_at TIMESTAMPTZ NOT NULL DEFAULT NOW(),
    updated_at TIMESTAMPTZ NOT NULL DEFAULT NOW(),
    CONSTRAINT fk_followups_lead_org FOREIGN KEY (lead_id, organization_id)
        REFERENCES public.leads(id, organization_id) ON DELETE CASCADE,
    CONSTRAINT fk_followups_call_org FOREIGN KEY (call_id, organization_id)
        REFERENCES public.calls(id, organization_id) ON DELETE SET NULL
);

CREATE INDEX idx_followups_org_id ON public.followups(organization_id);
CREATE INDEX idx_followups_lead_id ON public.followups(lead_id);
CREATE INDEX idx_followups_assigned_user ON public.followups(assigned_to_user_id);
CREATE INDEX idx_followups_status ON public.followups(status);
CREATE INDEX idx_followups_scheduled_at ON public.followups(scheduled_at);

CREATE TRIGGER set_followups_updated_at
    BEFORE UPDATE ON public.followups
    FOR EACH ROW
    EXECUTE FUNCTION public.handle_updated_at();


-- ############################################################################
-- 00007_usage_and_audit.sql
-- ############################################################################
-- ==============================================================================
-- Migration 00007: Usage Records and Security Audit Logs
-- Project: Edu-Voice-Ai
-- Description: Detailed metric tracking for billing (voice minutes, LLM tokens,
--              STT audio, TTS characters) and immutable administrative audit logs.
-- ==============================================================================

-- 1. Usage Records Table
CREATE TABLE IF NOT EXISTS public.usage_records (
    id UUID PRIMARY KEY DEFAULT gen_random_uuid(),
    organization_id UUID NOT NULL REFERENCES public.organizations(id) ON DELETE CASCADE,
    call_id UUID,
    metric_type TEXT NOT NULL
        CHECK (metric_type IN (
            'voice_minutes',
            'llm_input_tokens',
            'llm_output_tokens',
            'stt_audio_seconds',
            'tts_characters',
            'whatsapp_message',
            'storage_bytes'
        )),
    quantity NUMERIC(12,4) NOT NULL,
    cost_cents NUMERIC(10,4) NOT NULL DEFAULT 0,
    recorded_date DATE NOT NULL DEFAULT CURRENT_DATE,
    metadata JSONB NOT NULL DEFAULT '{}'::jsonb,
    created_at TIMESTAMPTZ NOT NULL DEFAULT NOW(),
    CONSTRAINT fk_usage_call_org FOREIGN KEY (call_id, organization_id)
        REFERENCES public.calls(id, organization_id) ON DELETE SET NULL
);

CREATE INDEX idx_usage_org_id ON public.usage_records(organization_id);
CREATE INDEX idx_usage_recorded_date ON public.usage_records(organization_id, recorded_date);
CREATE INDEX idx_usage_metric_type ON public.usage_records(metric_type);
CREATE INDEX idx_usage_call_id ON public.usage_records(call_id);

-- 2. Audit Logs Table (Administrative & Security Event Logging)
CREATE TABLE IF NOT EXISTS public.audit_logs (
    id UUID PRIMARY KEY DEFAULT gen_random_uuid(),
    organization_id UUID REFERENCES public.organizations(id) ON DELETE CASCADE,
    actor_user_id UUID REFERENCES public.profiles(id) ON DELETE SET NULL,
    action TEXT NOT NULL, -- e.g. 'agent.create', 'agent.update', 'knowledge.upload', 'member.invite'
    resource_type TEXT NOT NULL, -- e.g. 'agent', 'knowledge_document', 'organization', 'phone_number'
    resource_id TEXT,
    changes JSONB DEFAULT '{}'::jsonb,
    ip_address TEXT,
    user_agent TEXT,
    created_at TIMESTAMPTZ NOT NULL DEFAULT NOW()
);

CREATE INDEX idx_audit_org_id ON public.audit_logs(organization_id);
CREATE INDEX idx_audit_actor_id ON public.audit_logs(actor_user_id);
CREATE INDEX idx_audit_action ON public.audit_logs(action);
CREATE INDEX idx_audit_created_at ON public.audit_logs(created_at DESC);


-- ############################################################################
-- 00008_row_level_security.sql
-- ############################################################################
-- ==============================================================================
-- Migration 00008: Row Level Security (RLS) Policies for Multi-Tenant Isolation
-- Project: Edu-Voice-Ai
-- Description: Strict isolation per organization_id using Supabase Auth (auth.uid()).
--              Guarantees Tenant A cannot access, modify, or query Tenant B's data,
--              and enforces strict role-based escalation protection (RBAC).
-- ==============================================================================

-- ==============================================================================
-- 1. ENABLE ROW LEVEL SECURITY ON ALL TABLES
-- ==============================================================================
ALTER TABLE public.profiles ENABLE ROW LEVEL SECURITY;
ALTER TABLE public.organizations ENABLE ROW LEVEL SECURITY;
ALTER TABLE public.organization_members ENABLE ROW LEVEL SECURITY;
ALTER TABLE public.subscriptions ENABLE ROW LEVEL SECURITY;
ALTER TABLE public.agents ENABLE ROW LEVEL SECURITY;
ALTER TABLE public.agent_configs ENABLE ROW LEVEL SECURITY;
ALTER TABLE public.phone_numbers ENABLE ROW LEVEL SECURITY;
ALTER TABLE public.phone_assignments ENABLE ROW LEVEL SECURITY;
ALTER TABLE public.knowledge_documents ENABLE ROW LEVEL SECURITY;
ALTER TABLE public.knowledge_chunks ENABLE ROW LEVEL SECURITY;
ALTER TABLE public.calls ENABLE ROW LEVEL SECURITY;
ALTER TABLE public.call_transcripts ENABLE ROW LEVEL SECURITY;
ALTER TABLE public.call_summaries ENABLE ROW LEVEL SECURITY;
ALTER TABLE public.leads ENABLE ROW LEVEL SECURITY;
ALTER TABLE public.followups ENABLE ROW LEVEL SECURITY;
ALTER TABLE public.usage_records ENABLE ROW LEVEL SECURITY;
ALTER TABLE public.audit_logs ENABLE ROW LEVEL SECURITY;

-- ==============================================================================
-- 2. PROFILES POLICIES
-- ==============================================================================
-- Users can view their own profile
CREATE POLICY "Users can view their own profile"
    ON public.profiles FOR SELECT
    USING (auth.uid() = id);

-- Users can update their own profile
CREATE POLICY "Users can update their own profile"
    ON public.profiles FOR UPDATE
    USING (auth.uid() = id)
    WITH CHECK (auth.uid() = id);

-- Members in the same organization can view each other's basic profile
CREATE POLICY "Org members can view fellow members profiles"
    ON public.profiles FOR SELECT
    USING (
        EXISTS (
            SELECT 1 FROM public.organization_members om1
            INNER JOIN public.organization_members om2 ON om1.organization_id = om2.organization_id
            WHERE om1.user_id = auth.uid()
              AND om2.user_id = public.profiles.id
        )
    );

-- ==============================================================================
-- 3. ORGANIZATIONS POLICIES
-- ==============================================================================
-- Members can view their organization
CREATE POLICY "Members can view their organization"
    ON public.organizations FOR SELECT
    USING (id IN (SELECT public.get_auth_user_org_ids()));

-- Authenticated users can create a new organization (onboarding)
CREATE POLICY "Authenticated users can create an organization"
    ON public.organizations FOR INSERT
    WITH CHECK (auth.role() = 'authenticated');

-- Owners and Admins can update their organization
CREATE POLICY "Owners and Admins can update their organization"
    ON public.organizations FOR UPDATE
    USING (public.has_org_role(id, ARRAY['owner', 'admin']))
    WITH CHECK (public.has_org_role(id, ARRAY['owner', 'admin']));

-- Only Owners can delete an organization
CREATE POLICY "Owners can delete their organization"
    ON public.organizations FOR DELETE
    USING (public.has_org_role(id, ARRAY['owner']));

-- ==============================================================================
-- 4. ORGANIZATION MEMBERS POLICIES (RBAC & Privilege Escalation Protection)
-- ==============================================================================
-- Members can view memberships for their organizations
CREATE POLICY "Members can view org members"
    ON public.organization_members FOR SELECT
    USING (organization_id IN (SELECT public.get_auth_user_org_ids()));

-- Owners can insert any member role; Admins can only insert non-owner roles
CREATE POLICY "Owners and Admins can insert org members"
    ON public.organization_members FOR INSERT
    WITH CHECK (
        (role = 'owner' AND public.has_org_role(organization_id, ARRAY['owner']))
        OR
        (role IN ('admin', 'counselor', 'viewer') AND public.has_org_role(organization_id, ARRAY['owner', 'admin']))
    );

-- Updating member roles: prevent self-promotion; only owners can promote to owner or modify owners
CREATE POLICY "Owners and Admins can update org members"
    ON public.organization_members FOR UPDATE
    USING (
        user_id != auth.uid()
        AND (
            public.has_org_role(organization_id, ARRAY['owner'])
            OR
            (public.has_org_role(organization_id, ARRAY['admin']) AND role != 'owner')
        )
    )
    WITH CHECK (
        user_id != auth.uid()
        AND (
            (role = 'owner' AND public.has_org_role(organization_id, ARRAY['owner']))
            OR
            (role IN ('admin', 'counselor', 'viewer') AND public.has_org_role(organization_id, ARRAY['owner', 'admin']))
        )
    );

-- Deleting member roles: Owners can remove anyone; Admins can only remove counselors and viewers; Users can leave
CREATE POLICY "Owners and Admins can delete org members"
    ON public.organization_members FOR DELETE
    USING (
        user_id = auth.uid()
        OR
        public.has_org_role(organization_id, ARRAY['owner'])
        OR
        (public.has_org_role(organization_id, ARRAY['admin']) AND role IN ('counselor', 'viewer'))
    );

-- ==============================================================================
-- 5. SUBSCRIPTIONS POLICIES
-- ==============================================================================
CREATE POLICY "Members can view their subscription"
    ON public.subscriptions FOR SELECT
    USING (organization_id IN (SELECT public.get_auth_user_org_ids()));

CREATE POLICY "Owners and Admins can manage subscription"
    ON public.subscriptions FOR ALL
    USING (public.has_org_role(organization_id, ARRAY['owner', 'admin']))
    WITH CHECK (public.has_org_role(organization_id, ARRAY['owner', 'admin']));

-- ==============================================================================
-- 6. AGENTS & AGENT CONFIGS POLICIES
-- ==============================================================================
-- Agents
CREATE POLICY "Members can view agents in their org"
    ON public.agents FOR SELECT
    USING (organization_id IN (SELECT public.get_auth_user_org_ids()));

CREATE POLICY "Admins and Owners can insert agents"
    ON public.agents FOR INSERT
    WITH CHECK (public.has_org_role(organization_id, ARRAY['owner', 'admin']));

CREATE POLICY "Admins and Owners can update agents"
    ON public.agents FOR UPDATE
    USING (public.has_org_role(organization_id, ARRAY['owner', 'admin']))
    WITH CHECK (public.has_org_role(organization_id, ARRAY['owner', 'admin']));

CREATE POLICY "Admins and Owners can delete agents"
    ON public.agents FOR DELETE
    USING (public.has_org_role(organization_id, ARRAY['owner', 'admin']));

-- Agent Configs
CREATE POLICY "Members can view agent configs in their org"
    ON public.agent_configs FOR SELECT
    USING (organization_id IN (SELECT public.get_auth_user_org_ids()));

CREATE POLICY "Admins and Owners can insert agent configs"
    ON public.agent_configs FOR INSERT
    WITH CHECK (public.has_org_role(organization_id, ARRAY['owner', 'admin']));

CREATE POLICY "Admins and Owners can update agent configs"
    ON public.agent_configs FOR UPDATE
    USING (public.has_org_role(organization_id, ARRAY['owner', 'admin']))
    WITH CHECK (public.has_org_role(organization_id, ARRAY['owner', 'admin']));

CREATE POLICY "Admins and Owners can delete agent configs"
    ON public.agent_configs FOR DELETE
    USING (public.has_org_role(organization_id, ARRAY['owner', 'admin']));

-- ==============================================================================
-- 7. PHONE NUMBERS & ASSIGNMENTS POLICIES
-- ==============================================================================
CREATE POLICY "Members can view phone numbers in their org"
    ON public.phone_numbers FOR SELECT
    USING (organization_id IN (SELECT public.get_auth_user_org_ids()));

CREATE POLICY "Admins and Owners can manage phone numbers"
    ON public.phone_numbers FOR ALL
    USING (public.has_org_role(organization_id, ARRAY['owner', 'admin']))
    WITH CHECK (public.has_org_role(organization_id, ARRAY['owner', 'admin']));

CREATE POLICY "Members can view phone assignments in their org"
    ON public.phone_assignments FOR SELECT
    USING (organization_id IN (SELECT public.get_auth_user_org_ids()));

CREATE POLICY "Admins and Owners can manage phone assignments"
    ON public.phone_assignments FOR ALL
    USING (public.has_org_role(organization_id, ARRAY['owner', 'admin']))
    WITH CHECK (public.has_org_role(organization_id, ARRAY['owner', 'admin']));

-- ==============================================================================
-- 8. KNOWLEDGE BASE POLICIES (DOCUMENTS & CHUNKS)
-- ==============================================================================
CREATE POLICY "Members can view knowledge documents"
    ON public.knowledge_documents FOR SELECT
    USING (organization_id IN (SELECT public.get_auth_user_org_ids()));

CREATE POLICY "Staff can manage knowledge documents"
    ON public.knowledge_documents FOR ALL
    USING (public.has_org_role(organization_id, ARRAY['owner', 'admin', 'counselor']))
    WITH CHECK (public.has_org_role(organization_id, ARRAY['owner', 'admin', 'counselor']));

CREATE POLICY "Members can view knowledge chunks"
    ON public.knowledge_chunks FOR SELECT
    USING (organization_id IN (SELECT public.get_auth_user_org_ids()));

CREATE POLICY "Staff can manage knowledge chunks"
    ON public.knowledge_chunks FOR ALL
    USING (public.has_org_role(organization_id, ARRAY['owner', 'admin', 'counselor']))
    WITH CHECK (public.has_org_role(organization_id, ARRAY['owner', 'admin', 'counselor']));

-- ==============================================================================
-- 9. CALLS, TRANSCRIPTS, & SUMMARIES POLICIES
-- ==============================================================================
CREATE POLICY "Members can view calls in their org"
    ON public.calls FOR SELECT
    USING (organization_id IN (SELECT public.get_auth_user_org_ids()));

CREATE POLICY "Staff can insert calls in their org"
    ON public.calls FOR INSERT
    WITH CHECK (public.has_org_role(organization_id, ARRAY['owner', 'admin', 'counselor']));

CREATE POLICY "Staff can update calls in their org"
    ON public.calls FOR UPDATE
    USING (public.has_org_role(organization_id, ARRAY['owner', 'admin', 'counselor']))
    WITH CHECK (public.has_org_role(organization_id, ARRAY['owner', 'admin', 'counselor']));

CREATE POLICY "Members can view call transcripts in their org"
    ON public.call_transcripts FOR SELECT
    USING (organization_id IN (SELECT public.get_auth_user_org_ids()));

CREATE POLICY "Members can view call summaries in their org"
    ON public.call_summaries FOR SELECT
    USING (organization_id IN (SELECT public.get_auth_user_org_ids()));

-- Note: Real-time call audio logging, live transcripts, and automated AI summaries
-- are written by backend services/voice engine using the Supabase Service Role Key (bypasses RLS).

-- ==============================================================================
-- 10. LEADS & FOLLOW-UPS POLICIES
-- ==============================================================================
CREATE POLICY "Members can view leads in their org"
    ON public.leads FOR SELECT
    USING (organization_id IN (SELECT public.get_auth_user_org_ids()));

CREATE POLICY "Staff can insert leads in their org"
    ON public.leads FOR INSERT
    WITH CHECK (public.has_org_role(organization_id, ARRAY['owner', 'admin', 'counselor']));

CREATE POLICY "Staff can update leads in their org"
    ON public.leads FOR UPDATE
    USING (public.has_org_role(organization_id, ARRAY['owner', 'admin', 'counselor']))
    WITH CHECK (public.has_org_role(organization_id, ARRAY['owner', 'admin', 'counselor']));

CREATE POLICY "Admins and Owners can delete leads in their org"
    ON public.leads FOR DELETE
    USING (public.has_org_role(organization_id, ARRAY['owner', 'admin']));

CREATE POLICY "Members can view followups in their org"
    ON public.followups FOR SELECT
    USING (organization_id IN (SELECT public.get_auth_user_org_ids()));

CREATE POLICY "Staff can manage followups in their org"
    ON public.followups FOR ALL
    USING (public.has_org_role(organization_id, ARRAY['owner', 'admin', 'counselor']))
    WITH CHECK (public.has_org_role(organization_id, ARRAY['owner', 'admin', 'counselor']));

-- ==============================================================================
-- 11. USAGE RECORDS & AUDIT LOGS POLICIES
-- ==============================================================================
CREATE POLICY "Members can view usage records in their org"
    ON public.usage_records FOR SELECT
    USING (organization_id IN (SELECT public.get_auth_user_org_ids()));

CREATE POLICY "Admins and Owners can view audit logs"
    ON public.audit_logs FOR SELECT
    USING (public.has_org_role(organization_id, ARRAY['owner', 'admin']));

CREATE POLICY "Members can insert audit logs in their org"
    ON public.audit_logs FOR INSERT
    WITH CHECK (organization_id IN (SELECT public.get_auth_user_org_ids()));


-- ############################################################################
-- 00009_whatsapp_automation.sql
-- ############################################################################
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


-- ############################################################################
-- 00010_call_identity_uniqueness.sql
-- ############################################################################
-- ==============================================================================
-- Migration 00010: Composite Call Identity Uniqueness & Foreign Key Remediation
-- Project: Edu-Voice-Ai (Swaram V1)
-- Author: Backend & Database team
-- Description: 
--   1. Replaces global single-column provider_call_id uniqueness with composite
--      multi-tenant uniqueness: (organization_id, provider_call_id).
--   2. Enforces non-destructive pre-flight deduplication check: if duplicate
--      records exist, aborts safely with diagnostic details instead of
--      destructively deleting call history, transcripts, summaries, or leads.
--   3. Eliminates redundant duplicate unique indexes.
--   4. Fixes composite foreign key deletion bug: alters fk_calls_agent_org and
--      fk_calls_phone_org from invalid ON DELETE SET NULL to ON DELETE RESTRICT,
--      preventing PostgreSQL NOT NULL violations on calls.organization_id.
-- Safe, Idempotent, and Fully Reversible.
-- ==============================================================================

-- ------------------------------------------------------------------------------
-- Step 1: Safe Pre-Flight Duplicate Identity Check (NON-DESTRUCTIVE)
-- ------------------------------------------------------------------------------
-- CRITICAL REQUIREMENT:
-- Under NO circumstances should this migration automatically or destructively
-- delete duplicate call records or child relational data (transcripts, summaries,
-- leads, follow-ups). If unresolved duplicates exist, abort with diagnostic report.
DO $$
DECLARE
    dup_count INT;
    dup_report TEXT;
BEGIN
    SELECT COUNT(*),
           string_agg(format('org_id=%s, provider_call_id=%s, count=%s', organization_id, provider_call_id, cnt), E'\n  ')
    INTO dup_count, dup_report
    FROM (
        SELECT organization_id, provider_call_id, COUNT(*) AS cnt
        FROM public.calls
        WHERE provider_call_id IS NOT NULL
        GROUP BY organization_id, provider_call_id
        HAVING COUNT(*) > 1
    ) duplicate_pairs;

    IF dup_count > 0 THEN
        RAISE EXCEPTION 'Migration 00010 Aborted: Detected % duplicate call identity pairs. Automated deletion is strictly prohibited to safeguard historical call records, transcripts, summaries, and leads from data loss. Unresolved duplicates: % - Please perform manual audit and data reconciliation before re-running migration.',
                        dup_count, dup_report;
    ELSE
        RAISE NOTICE 'Duplicate check passed: 0 duplicate (organization_id, provider_call_id) pairs found.';
    END IF;
END $$;

-- ------------------------------------------------------------------------------
-- Step 2: Remove Legacy Single-Column Global Uniqueness on provider_call_id
-- ------------------------------------------------------------------------------
-- Migration 00005 created provider_call_id TEXT UNIQUE.
-- In a multi-tenant platform, different organizations must not be blocked
-- by provider call ID collisions from other tenants.
DO $$
BEGIN
    IF EXISTS (
        SELECT 1 FROM pg_constraint
        WHERE conname = 'calls_provider_call_id_key'
          AND conrelid = 'public.calls'::regclass
    ) THEN
        ALTER TABLE public.calls DROP CONSTRAINT calls_provider_call_id_key;
        RAISE NOTICE 'Dropped legacy global unique constraint calls_provider_call_id_key.';
    END IF;
END $$;

-- ------------------------------------------------------------------------------
-- Step 3: Remove Redundant Indexes If Present
-- ------------------------------------------------------------------------------
-- If an external partial index idx_calls_org_provider_call_id exists, drop it
-- because the standard UNIQUE constraint uq_calls_org_provider_call_id below
-- creates its own supporting unique btree index automatically.
DROP INDEX IF EXISTS public.idx_calls_org_provider_call_id;

-- ------------------------------------------------------------------------------
-- Step 4: Create Multi-Tenant Composite Unique Constraint
-- ------------------------------------------------------------------------------
-- Enforces uniqueness of (organization_id, provider_call_id).
-- Standard SQL / PostgreSQL UNIQUE constraints allow multiple rows with NULL
-- provider_call_id (e.g. calls initiated before provider SID is assigned).
DO $$
BEGIN
    IF NOT EXISTS (
        SELECT 1 FROM pg_constraint
        WHERE conname = 'uq_calls_org_provider_call_id'
          AND conrelid = 'public.calls'::regclass
    ) THEN
        ALTER TABLE public.calls
            ADD CONSTRAINT uq_calls_org_provider_call_id
            UNIQUE (organization_id, provider_call_id);
        RAISE NOTICE 'Created composite unique constraint uq_calls_org_provider_call_id.';
    ELSE
        RAISE NOTICE 'Constraint uq_calls_org_provider_call_id already exists.';
    END IF;
END $$;

-- ------------------------------------------------------------------------------
-- Step 5: Fix Composite Foreign Keys (ON DELETE SET NULL -> ON DELETE RESTRICT)
-- ------------------------------------------------------------------------------
-- Problem: Migration 00005 defined:
--   fk_calls_agent_org: (agent_id, organization_id) -> agents(id, organization_id) ON DELETE SET NULL
--   fk_calls_phone_org: (phone_number_id, organization_id) -> phone_numbers(id, organization_id) ON DELETE SET NULL
-- In PostgreSQL, ON DELETE SET NULL on a composite foreign key attempts to set
-- ALL composite columns to NULL when the referenced row is deleted.
-- Because calls.organization_id is NOT NULL, deleting an agent or phone number
-- causes PostgreSQL to raise a runtime NOT NULL violation:
--   null value in column "organization_id" of relation "calls" violates not-null constraint.
-- Solution:
-- Historical calls are immutable institutional records. Deleting an agent or
-- phone number that has associated call history must be blocked (ON DELETE RESTRICT).
-- Agents and phone numbers must be soft-deactivated (is_active = FALSE) instead.
DO $$
BEGIN
    -- Fix fk_calls_agent_org
    IF EXISTS (
        SELECT 1 FROM pg_constraint
        WHERE conname = 'fk_calls_agent_org'
          AND conrelid = 'public.calls'::regclass
    ) THEN
        ALTER TABLE public.calls DROP CONSTRAINT fk_calls_agent_org;
    END IF;

    ALTER TABLE public.calls
        ADD CONSTRAINT fk_calls_agent_org
        FOREIGN KEY (agent_id, organization_id)
        REFERENCES public.agents(id, organization_id)
        ON DELETE RESTRICT;
    RAISE NOTICE 'Updated fk_calls_agent_org to ON DELETE RESTRICT.';

    -- Fix fk_calls_phone_org
    IF EXISTS (
        SELECT 1 FROM pg_constraint
        WHERE conname = 'fk_calls_phone_org'
          AND conrelid = 'public.calls'::regclass
    ) THEN
        ALTER TABLE public.calls DROP CONSTRAINT fk_calls_phone_org;
    END IF;

    ALTER TABLE public.calls
        ADD CONSTRAINT fk_calls_phone_org
        FOREIGN KEY (phone_number_id, organization_id)
        REFERENCES public.phone_numbers(id, organization_id)
        ON DELETE RESTRICT;
    RAISE NOTICE 'Updated fk_calls_phone_org to ON DELETE RESTRICT.';
END $$;

-- ==============================================================================
-- ADDED: call_handoffs (SQLAlchemy model CallHandoff; referenced by 00012 but never created)
-- ==============================================================================
CREATE TABLE IF NOT EXISTS public.call_handoffs (
    id UUID PRIMARY KEY DEFAULT gen_random_uuid(),
    call_id UUID NULL REFERENCES public.calls(id) ON DELETE CASCADE,
    organization_id UUID NOT NULL REFERENCES public.organizations(id) ON DELETE CASCADE,
    agent_id UUID NULL,
    staff_member_id UUID NULL,
    staff_user_id UUID NULL,
    requested_role TEXT NULL DEFAULT 'admission_counselor',
    requested_department TEXT NULL DEFAULT 'admissions',
    destination_phone_number TEXT NULL,
    status TEXT NOT NULL DEFAULT 'requested',
    duration_seconds INTEGER NOT NULL DEFAULT 0,
    provider_transfer_sid TEXT NULL,
    failure_reason TEXT NULL,
    metadata JSONB NOT NULL DEFAULT '{}'::jsonb,
    created_at TIMESTAMPTZ NOT NULL DEFAULT NOW(),
    updated_at TIMESTAMPTZ NOT NULL DEFAULT NOW(),
    CONSTRAINT uq_call_handoff_id_org UNIQUE (id, organization_id)
);
CREATE INDEX IF NOT EXISTS idx_call_handoffs_org ON public.call_handoffs(organization_id);
CREATE INDEX IF NOT EXISTS idx_call_handoffs_call ON public.call_handoffs(call_id);
ALTER TABLE public.call_handoffs ENABLE ROW LEVEL SECURITY;
CREATE POLICY "Members can view call handoffs in their org"
    ON public.call_handoffs FOR SELECT TO authenticated
    USING (organization_id IN (SELECT public.get_auth_user_org_ids()));


-- ############################################################################
-- 00011_human_counselor_handoff.sql
-- ############################################################################
-- 00011_human_counselor_handoff.sql
-- Human Counselor Handoff tables: Direct Counselor & Counselor Group
-- Provides dedicated data structures for Swaram human transfer management.

CREATE TABLE IF NOT EXISTS public.handoff_counselors (
    id UUID PRIMARY KEY DEFAULT gen_random_uuid(),
    organization_id UUID NOT NULL REFERENCES public.organizations(id) ON DELETE CASCADE,
    name TEXT NOT NULL,
    phone_number TEXT NOT NULL,
    department TEXT NULL DEFAULT 'Admissions',
    verification_status TEXT NOT NULL DEFAULT 'verified' CHECK (verification_status IN ('pending', 'verified', 'rejected')),
    active BOOLEAN NOT NULL DEFAULT TRUE,
    created_at TIMESTAMPTZ NOT NULL DEFAULT NOW(),
    updated_at TIMESTAMPTZ NOT NULL DEFAULT NOW()
);

CREATE INDEX IF NOT EXISTS idx_handoff_counselors_org ON public.handoff_counselors(organization_id);

CREATE TABLE IF NOT EXISTS public.handoff_counselor_groups (
    id UUID PRIMARY KEY DEFAULT gen_random_uuid(),
    organization_id UUID NOT NULL REFERENCES public.organizations(id) ON DELETE CASCADE,
    name TEXT NOT NULL,
    department TEXT NULL DEFAULT 'Admissions',
    active BOOLEAN NOT NULL DEFAULT TRUE,
    created_at TIMESTAMPTZ NOT NULL DEFAULT NOW(),
    updated_at TIMESTAMPTZ NOT NULL DEFAULT NOW()
);

CREATE INDEX IF NOT EXISTS idx_handoff_counselor_groups_org ON public.handoff_counselor_groups(organization_id);

CREATE TABLE IF NOT EXISTS public.handoff_group_members (
    id UUID PRIMARY KEY DEFAULT gen_random_uuid(),
    organization_id UUID NOT NULL REFERENCES public.organizations(id) ON DELETE CASCADE,
    group_id UUID NOT NULL REFERENCES public.handoff_counselor_groups(id) ON DELETE CASCADE,
    counselor_id UUID NOT NULL REFERENCES public.handoff_counselors(id) ON DELETE CASCADE,
    priority_order INTEGER NOT NULL,
    active BOOLEAN NOT NULL DEFAULT TRUE,
    created_at TIMESTAMPTZ NOT NULL DEFAULT NOW(),
    CONSTRAINT uq_group_counselor UNIQUE (group_id, counselor_id),
    CONSTRAINT uq_group_priority UNIQUE (group_id, priority_order)
);

CREATE INDEX IF NOT EXISTS idx_handoff_group_members_group ON public.handoff_group_members(group_id);

CREATE TABLE IF NOT EXISTS public.organization_handoff_configs (
    id UUID PRIMARY KEY DEFAULT gen_random_uuid(),
    organization_id UUID NOT NULL REFERENCES public.organizations(id) ON DELETE CASCADE,
    active_method TEXT NOT NULL DEFAULT 'direct_counselor' CHECK (active_method IN ('direct_counselor', 'counselor_group')),
    enabled BOOLEAN NOT NULL DEFAULT FALSE,
    direct_counselor_id UUID NULL REFERENCES public.handoff_counselors(id) ON DELETE SET NULL,
    counselor_group_id UUID NULL REFERENCES public.handoff_counselor_groups(id) ON DELETE SET NULL,
    fallback_action TEXT NOT NULL DEFAULT 'ai_announcement',
    fallback_message TEXT NOT NULL DEFAULT 'All our admission counselors are currently assisting other callers. Please leave your details or we will arrange a callback.',
    ring_timeout_seconds INTEGER NOT NULL DEFAULT 25,
    publication_status TEXT NOT NULL DEFAULT 'draft' CHECK (publication_status IN ('draft', 'validated', 'published', 'awaiting_provisioning')),
    config_version INTEGER NOT NULL DEFAULT 1,
    created_at TIMESTAMPTZ NOT NULL DEFAULT NOW(),
    updated_at TIMESTAMPTZ NOT NULL DEFAULT NOW(),
    CONSTRAINT uq_org_handoff_config UNIQUE (organization_id)
);

CREATE INDEX IF NOT EXISTS idx_org_handoff_configs_org ON public.organization_handoff_configs(organization_id);



-- ############################################################################
-- 00012_human_counselor_rls_and_attempts.sql
-- ############################################################################
-- ==============================================================================
-- Migration 00012: Human Counselor Handoff Sequential Routing & RLS Hardening (REVISED)
-- Project: Edu-Voice-Ai (Swaram V1)
-- Author: Senior Backend & Telephony Architect
-- Review Date: November 7, 2026
--
-- Security Enhancements:
--   1. Composite Foreign Keys for strict cross-tenant relational integrity:
--      - (handoff_id, organization_id) REFERENCES public.call_handoffs(id, organization_id)
--      - (counselor_id, organization_id) REFERENCES public.handoff_counselors(id, organization_id)
--        ON DELETE SET NULL (counselor_id)
--   2. Explicitly targets TO authenticated on all Supabase RLS policies (preventing anon leakage).
--   3. Granular permissions: Counselors have SELECT, INSERT, and UPDATE; DELETE is restricted to Owners & Admins.
--   4. Validates CHECK (priority >= 1) and CHECK (duration_seconds >= 0).
--   5. Idempotent composite index on provider_attempt_sid for fast webhook deduplication.
--   6. Strictly authenticated database grants; anonymous access (anon) is completely blocked.
-- ==============================================================================

-- ------------------------------------------------------------------------------
-- Step 1: Ensure Parent Table Composite Unique Constraints Exist
-- ------------------------------------------------------------------------------
DO $$
BEGIN
    IF NOT EXISTS (
        SELECT 1 FROM pg_constraint WHERE conname = 'uq_handoff_counselor_id_org'
    ) THEN
        ALTER TABLE public.handoff_counselors 
            ADD CONSTRAINT uq_handoff_counselor_id_org UNIQUE (id, organization_id);
    END IF;
END $$;

-- ------------------------------------------------------------------------------
-- Step 2: Create public.call_handoff_attempts with Composite Relational Integrity
-- ------------------------------------------------------------------------------
CREATE TABLE IF NOT EXISTS public.call_handoff_attempts (
    id UUID PRIMARY KEY DEFAULT gen_random_uuid(),
    handoff_id UUID NOT NULL,
    organization_id UUID NOT NULL,
    counselor_id UUID NULL,
    counselor_name TEXT NULL,
    destination_phone_number TEXT NOT NULL,
    priority INTEGER NOT NULL DEFAULT 1 CHECK (priority >= 1),
    status TEXT NOT NULL DEFAULT 'initiated' CHECK (status IN (
        'initiated', 'ringing', 'answered', 'busy', 'no_answer', 'failed', 'canceled', 'bridged', 'completed'
    )),
    provider_attempt_sid TEXT NULL,
    started_at TIMESTAMPTZ NOT NULL DEFAULT NOW(),
    ended_at TIMESTAMPTZ NULL,
    duration_seconds INTEGER NOT NULL DEFAULT 0 CHECK (duration_seconds >= 0),
    failure_reason TEXT NULL,
    metadata JSONB NOT NULL DEFAULT '{}'::jsonb,
    created_at TIMESTAMPTZ NOT NULL DEFAULT NOW(),
    updated_at TIMESTAMPTZ NOT NULL DEFAULT NOW(),
    CONSTRAINT uq_handoff_attempt_priority UNIQUE (handoff_id, priority),
    CONSTRAINT fk_handoff_attempt_handoff_org 
        FOREIGN KEY (handoff_id, organization_id) 
        REFERENCES public.call_handoffs(id, organization_id) 
        ON DELETE CASCADE,
    CONSTRAINT fk_handoff_attempt_counselor_org 
        FOREIGN KEY (counselor_id, organization_id) 
        REFERENCES public.handoff_counselors(id, organization_id) 
        ON DELETE SET NULL (counselor_id)
);

CREATE INDEX IF NOT EXISTS idx_handoff_attempts_handoff ON public.call_handoff_attempts(handoff_id);
CREATE INDEX IF NOT EXISTS idx_handoff_attempts_org ON public.call_handoff_attempts(organization_id);
CREATE INDEX IF NOT EXISTS idx_handoff_attempts_provider_sid ON public.call_handoff_attempts(provider_attempt_sid) WHERE provider_attempt_sid IS NOT NULL;

-- ------------------------------------------------------------------------------
-- Step 3: Enable Row Level Security (RLS) on all Handoff Tables
-- ------------------------------------------------------------------------------
ALTER TABLE public.handoff_counselors ENABLE ROW LEVEL SECURITY;
ALTER TABLE public.handoff_counselor_groups ENABLE ROW LEVEL SECURITY;
ALTER TABLE public.handoff_group_members ENABLE ROW LEVEL SECURITY;
ALTER TABLE public.organization_handoff_configs ENABLE ROW LEVEL SECURITY;
ALTER TABLE public.call_handoff_attempts ENABLE ROW LEVEL SECURITY;

-- Grant permissions strictly to authenticated application users; anon role is NOT granted access
GRANT SELECT, INSERT, UPDATE, DELETE ON public.call_handoff_attempts TO authenticated;

-- ------------------------------------------------------------------------------
-- Step 4: Policies for handoff_counselors
-- ------------------------------------------------------------------------------
DO $$
BEGIN
    IF NOT EXISTS (
        SELECT 1 FROM pg_policies
        WHERE tablename = 'handoff_counselors' AND policyname = 'Members can view counselors in their org'
    ) THEN
        CREATE POLICY "Members can view counselors in their org"
            ON public.handoff_counselors FOR SELECT
            TO authenticated
            USING (organization_id IN (SELECT public.get_auth_user_org_ids()));
    END IF;

    IF NOT EXISTS (
        SELECT 1 FROM pg_policies
        WHERE tablename = 'handoff_counselors' AND policyname = 'Admins and Owners can manage counselors'
    ) THEN
        CREATE POLICY "Admins and Owners can manage counselors"
            ON public.handoff_counselors FOR ALL
            TO authenticated
            USING (public.has_org_role(organization_id, ARRAY['owner', 'admin']))
            WITH CHECK (public.has_org_role(organization_id, ARRAY['owner', 'admin']));
    END IF;
END $$;

-- ------------------------------------------------------------------------------
-- Step 5: Policies for handoff_counselor_groups
-- ------------------------------------------------------------------------------
DO $$
BEGIN
    IF NOT EXISTS (
        SELECT 1 FROM pg_policies
        WHERE tablename = 'handoff_counselor_groups' AND policyname = 'Members can view counselor groups in their org'
    ) THEN
        CREATE POLICY "Members can view counselor groups in their org"
            ON public.handoff_counselor_groups FOR SELECT
            TO authenticated
            USING (organization_id IN (SELECT public.get_auth_user_org_ids()));
    END IF;

    IF NOT EXISTS (
        SELECT 1 FROM pg_policies
        WHERE tablename = 'handoff_counselor_groups' AND policyname = 'Admins and Owners can manage counselor groups'
    ) THEN
        CREATE POLICY "Admins and Owners can manage counselor groups"
            ON public.handoff_counselor_groups FOR ALL
            TO authenticated
            USING (public.has_org_role(organization_id, ARRAY['owner', 'admin']))
            WITH CHECK (public.has_org_role(organization_id, ARRAY['owner', 'admin']));
    END IF;
END $$;

-- ------------------------------------------------------------------------------
-- Step 6: Policies for handoff_group_members
-- ------------------------------------------------------------------------------
DO $$
BEGIN
    IF NOT EXISTS (
        SELECT 1 FROM pg_policies
        WHERE tablename = 'handoff_group_members' AND policyname = 'Members can view group members in their org'
    ) THEN
        CREATE POLICY "Members can view group members in their org"
            ON public.handoff_group_members FOR SELECT
            TO authenticated
            USING (organization_id IN (SELECT public.get_auth_user_org_ids()));
    END IF;

    IF NOT EXISTS (
        SELECT 1 FROM pg_policies
        WHERE tablename = 'handoff_group_members' AND policyname = 'Admins and Owners can manage group members'
    ) THEN
        CREATE POLICY "Admins and Owners can manage group members"
            ON public.handoff_group_members FOR ALL
            TO authenticated
            USING (public.has_org_role(organization_id, ARRAY['owner', 'admin']))
            WITH CHECK (public.has_org_role(organization_id, ARRAY['owner', 'admin']));
    END IF;
END $$;

-- ------------------------------------------------------------------------------
-- Step 7: Policies for organization_handoff_configs
-- ------------------------------------------------------------------------------
DO $$
BEGIN
    IF NOT EXISTS (
        SELECT 1 FROM pg_policies
        WHERE tablename = 'organization_handoff_configs' AND policyname = 'Members can view handoff config in their org'
    ) THEN
        CREATE POLICY "Members can view handoff config in their org"
            ON public.organization_handoff_configs FOR SELECT
            TO authenticated
            USING (organization_id IN (SELECT public.get_auth_user_org_ids()));
    END IF;

    IF NOT EXISTS (
        SELECT 1 FROM pg_policies
        WHERE tablename = 'organization_handoff_configs' AND policyname = 'Admins and Owners can manage handoff config'
    ) THEN
        CREATE POLICY "Admins and Owners can manage handoff config"
            ON public.organization_handoff_configs FOR ALL
            TO authenticated
            USING (public.has_org_role(organization_id, ARRAY['owner', 'admin']))
            WITH CHECK (public.has_org_role(organization_id, ARRAY['owner', 'admin']));
    END IF;
END $$;

-- ------------------------------------------------------------------------------
-- Step 8: Refined Policies for call_handoff_attempts (Granular Action Privileges)
-- ------------------------------------------------------------------------------
DO $$
BEGIN
    IF NOT EXISTS (
        SELECT 1 FROM pg_policies
        WHERE tablename = 'call_handoff_attempts' AND policyname = 'Members can view call handoff attempts in their org'
    ) THEN
        CREATE POLICY "Members can view call handoff attempts in their org"
            ON public.call_handoff_attempts FOR SELECT
            TO authenticated
            USING (organization_id IN (SELECT public.get_auth_user_org_ids()));
    END IF;

    IF NOT EXISTS (
        SELECT 1 FROM pg_policies
        WHERE tablename = 'call_handoff_attempts' AND policyname = 'Staff can insert call handoff attempts'
    ) THEN
        CREATE POLICY "Staff can insert call handoff attempts"
            ON public.call_handoff_attempts FOR INSERT
            TO authenticated
            WITH CHECK (public.has_org_role(organization_id, ARRAY['owner', 'admin', 'counselor']));
    END IF;

    IF NOT EXISTS (
        SELECT 1 FROM pg_policies
        WHERE tablename = 'call_handoff_attempts' AND policyname = 'Staff can update call handoff attempts'
    ) THEN
        CREATE POLICY "Staff can update call handoff attempts"
            ON public.call_handoff_attempts FOR UPDATE
            TO authenticated
            USING (public.has_org_role(organization_id, ARRAY['owner', 'admin', 'counselor']))
            WITH CHECK (public.has_org_role(organization_id, ARRAY['owner', 'admin', 'counselor']));
    END IF;

    IF NOT EXISTS (
        SELECT 1 FROM pg_policies
        WHERE tablename = 'call_handoff_attempts' AND policyname = 'Admins can delete call handoff attempts'
    ) THEN
        CREATE POLICY "Admins can delete call handoff attempts"
            ON public.call_handoff_attempts FOR DELETE
            TO authenticated
            USING (public.has_org_role(organization_id, ARRAY['owner', 'admin']));
    END IF;
END $$;


-- ############################################################################
-- 00013_ai_callback_scheduler.sql
-- ############################################################################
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



-- ############################################################################
-- 00014_whatsapp_coexistence_chatbot.sql
-- ############################################################################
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
-- (BEGIN; removed: whole file runs in one transaction)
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
-- (COMMIT; removed: whole file runs in one transaction)

-- ############################################################################
-- 00015_credit_wallets.sql
-- ############################################################################
-- =============================================================================
-- 00015 Prepaid call credits: wallets, ledger, Razorpay top-up orders
-- =============================================================================
-- 1 credit = Rs 1. Amounts are stored in paise (integer) to avoid rounding errors.
--   * credit_wallets        one per organization: balance, plan (standard Rs5/min | premium Rs7/min), overdraft
--   * credit_transactions   append-only ledger (top-ups, call charges, admin adjustments, refunds)
--   * credit_payment_orders Razorpay orders created for online top-ups
-- Safe to re-run (IF NOT EXISTS). No existing table is changed.
-- Rollback: 00015_credit_wallets_down.sql
-- =============================================================================
-- (BEGIN; removed: whole file runs in one transaction)
CREATE TABLE IF NOT EXISTS public.credit_wallets (
    id                    UUID PRIMARY KEY DEFAULT gen_random_uuid(),
    organization_id       UUID NOT NULL UNIQUE REFERENCES public.organizations(id) ON DELETE CASCADE,
    balance_paise         BIGINT NOT NULL DEFAULT 0,          -- may go negative down to -overdraft_limit_paise
    plan                  TEXT NOT NULL DEFAULT 'standard',   -- standard | premium
    overdraft_limit_paise BIGINT NOT NULL DEFAULT 2000,       -- Rs 20: new calls blocked at or below -Rs 20
    low_balance_paise     BIGINT NOT NULL DEFAULT 10000,      -- Rs 100: low-balance alert amount (college can change)
    alert_email           TEXT,                               -- where low-balance emails go (blank = owner's email)
    alert_whatsapp        TEXT,                               -- where low-balance WhatsApp alerts go (blank = owner's phone)
    alert_email_enabled   BOOLEAN NOT NULL DEFAULT TRUE,
    alert_whatsapp_enabled BOOLEAN NOT NULL DEFAULT TRUE,
    alert_level_sent      TEXT,                               -- last alert sent: low | negative | stopped (reset on recharge)
    last_alert_at         TIMESTAMPTZ,
    created_at            TIMESTAMPTZ NOT NULL DEFAULT now(),
    updated_at            TIMESTAMPTZ NOT NULL DEFAULT now(),
    CONSTRAINT credit_wallets_plan_chk CHECK (plan IN ('standard', 'premium'))
);

CREATE TABLE IF NOT EXISTS public.credit_transactions (
    id                  UUID PRIMARY KEY DEFAULT gen_random_uuid(),
    organization_id     UUID NOT NULL REFERENCES public.organizations(id) ON DELETE CASCADE,
    type                TEXT NOT NULL,                      -- topup | call_charge | adjustment | refund
    amount_paise        BIGINT NOT NULL,                    -- + credit / - debit
    balance_after_paise BIGINT NOT NULL,
    call_id             UUID,                               -- set for call_charge
    minutes             INTEGER,                            -- billed minutes for call_charge rows
    rate_paise          INTEGER,                            -- per-minute rate used
    payment_order_id    UUID,
    razorpay_payment_id TEXT UNIQUE,                        -- one credit per Razorpay payment
    description         TEXT,
    created_by_user_id  UUID,
    created_at          TIMESTAMPTZ NOT NULL DEFAULT now()
);
CREATE INDEX IF NOT EXISTS idx_credit_tx_org_created ON public.credit_transactions (organization_id, created_at DESC);
CREATE INDEX IF NOT EXISTS idx_credit_tx_call ON public.credit_transactions (call_id) WHERE call_id IS NOT NULL;

CREATE TABLE IF NOT EXISTS public.credit_payment_orders (
    id                  UUID PRIMARY KEY DEFAULT gen_random_uuid(),
    organization_id     UUID NOT NULL REFERENCES public.organizations(id) ON DELETE CASCADE,
    razorpay_order_id   TEXT NOT NULL UNIQUE,
    amount_paise        BIGINT NOT NULL,
    status              TEXT NOT NULL DEFAULT 'created',    -- created | paid | failed
    razorpay_payment_id TEXT,
    created_by_user_id  UUID,
    created_at          TIMESTAMPTZ NOT NULL DEFAULT now(),
    updated_at          TIMESTAMPTZ NOT NULL DEFAULT now()
);
CREATE INDEX IF NOT EXISTS idx_credit_orders_org ON public.credit_payment_orders (organization_id, created_at DESC);

DO $$
DECLARE t TEXT;
BEGIN
    FOREACH t IN ARRAY ARRAY['credit_wallets', 'credit_payment_orders'] LOOP
        IF NOT EXISTS (SELECT 1 FROM pg_trigger WHERE tgname = 'trg_' || t || '_updated_at') THEN
            EXECUTE format('CREATE TRIGGER %I BEFORE UPDATE ON public.%I FOR EACH ROW EXECUTE FUNCTION public.handle_updated_at()', 'trg_' || t || '_updated_at', t);
        END IF;
    END LOOP;
END $$;

-- Members may read their org's credits; all writes go through the backend service role.
DO $$
DECLARE t TEXT;
BEGIN
    FOREACH t IN ARRAY ARRAY['credit_wallets', 'credit_transactions', 'credit_payment_orders'] LOOP
        EXECUTE format('ALTER TABLE public.%I ENABLE ROW LEVEL SECURITY', t);
        IF NOT EXISTS (SELECT 1 FROM pg_policies WHERE tablename = t AND policyname = 'Members can view own org ' || t) THEN
            EXECUTE format(
                'CREATE POLICY %I ON public.%I FOR SELECT USING (organization_id IN (SELECT organization_id FROM public.organization_members WHERE user_id = auth.uid()))',
                'Members can view own org ' || t, t);
        END IF;
    END LOOP;
END $$;
-- (COMMIT; removed: whole file runs in one transaction)

-- ############################################################################
-- 00016_outbound_batches.sql
-- ############################################################################
-- =============================================================================
-- 00016 Outbound call lists (CSV uploads)
-- =============================================================================
-- One row per uploaded list. Each person in the list becomes a scheduled call in
-- public.callbacks with callback_reason = 'lead_followup' and metadata.outbound_batch_id,
-- so dialing, retries, calling hours and opt-outs reuse the existing callback worker.
-- Safe to re-run. Rollback: 00016_outbound_batches_down.sql
-- =============================================================================
-- (BEGIN; removed: whole file runs in one transaction)
CREATE TABLE IF NOT EXISTS public.outbound_batches (
    id                 UUID PRIMARY KEY DEFAULT gen_random_uuid(),
    organization_id    UUID NOT NULL REFERENCES public.organizations(id) ON DELETE CASCADE,
    agent_id           UUID REFERENCES public.agents(id) ON DELETE SET NULL,
    name               TEXT NOT NULL,                  -- e.g. "B.Tech enquiries - Nov"
    purpose            TEXT NOT NULL,                  -- why Maya is calling (told to Maya at call start)
    status             TEXT NOT NULL DEFAULT 'active', -- active | cancelled
    total_rows         INTEGER NOT NULL DEFAULT 0,
    scheduled_count    INTEGER NOT NULL DEFAULT 0,
    skipped_count      INTEGER NOT NULL DEFAULT 0,
    skipped_details    JSONB NOT NULL DEFAULT '[]'::jsonb,  -- [{row, phone_last4, reason}]
    consent_confirmed  BOOLEAN NOT NULL DEFAULT FALSE,
    start_at           TIMESTAMPTZ,
    created_by_user_id UUID,
    created_at         TIMESTAMPTZ NOT NULL DEFAULT now(),
    updated_at         TIMESTAMPTZ NOT NULL DEFAULT now()
);
CREATE INDEX IF NOT EXISTS idx_outbound_batches_org ON public.outbound_batches (organization_id, created_at DESC);
CREATE INDEX IF NOT EXISTS idx_callbacks_outbound_batch ON public.callbacks ((metadata->>'outbound_batch_id')) WHERE callback_reason = 'lead_followup';

DO $$
BEGIN
    IF NOT EXISTS (SELECT 1 FROM pg_trigger WHERE tgname = 'trg_outbound_batches_updated_at') THEN
        CREATE TRIGGER trg_outbound_batches_updated_at BEFORE UPDATE ON public.outbound_batches
            FOR EACH ROW EXECUTE FUNCTION public.handle_updated_at();
    END IF;
END $$;

ALTER TABLE public.outbound_batches ENABLE ROW LEVEL SECURITY;
DO $$
BEGIN
    IF NOT EXISTS (SELECT 1 FROM pg_policies WHERE tablename = 'outbound_batches' AND policyname = 'Members can view own org outbound_batches') THEN
        CREATE POLICY "Members can view own org outbound_batches" ON public.outbound_batches FOR SELECT
            USING (organization_id IN (SELECT organization_id FROM public.organization_members WHERE user_id = auth.uid()));
    END IF;
END $$;
-- (COMMIT; removed: whole file runs in one transaction)
-- ==============================================================================
-- ADDED: outbound campaign tables (SQLAlchemy models in app/db/models/campaign.py;
-- no migration creates them)
-- ==============================================================================
CREATE TABLE IF NOT EXISTS public.suppression_records (
    id UUID PRIMARY KEY DEFAULT gen_random_uuid(),
    organization_id UUID NOT NULL REFERENCES public.organizations(id) ON DELETE CASCADE,
    phone_number TEXT NOT NULL,
    source TEXT NOT NULL DEFAULT 'user_opt_out',
    reason TEXT NULL,
    created_at TIMESTAMPTZ NOT NULL DEFAULT NOW(),
    CONSTRAINT uq_suppression_org_phone UNIQUE (organization_id, phone_number)
);

CREATE TABLE IF NOT EXISTS public.campaigns (
    id UUID PRIMARY KEY DEFAULT gen_random_uuid(),
    organization_id UUID NOT NULL REFERENCES public.organizations(id) ON DELETE CASCADE,
    agent_id UUID NOT NULL REFERENCES public.agents(id),
    name TEXT NOT NULL,
    description TEXT NULL,
    status TEXT NOT NULL DEFAULT 'draft',
    caller_id TEXT NOT NULL,
    max_concurrent_calls INTEGER NOT NULL DEFAULT 5,
    scheduled_start_at TIMESTAMPTZ NULL,
    allowed_window_start TEXT NOT NULL DEFAULT '09:00:00',
    allowed_window_end TEXT NOT NULL DEFAULT '19:00:00',
    total_recipients INTEGER NOT NULL DEFAULT 0,
    eligible_recipients INTEGER NOT NULL DEFAULT 0,
    suppressed_recipients INTEGER NOT NULL DEFAULT 0,
    completed_recipients INTEGER NOT NULL DEFAULT 0,
    failed_recipients INTEGER NOT NULL DEFAULT 0,
    created_by UUID NULL REFERENCES public.profiles(id),
    approved_by UUID NULL REFERENCES public.profiles(id),
    approved_at TIMESTAMPTZ NULL,
    created_at TIMESTAMPTZ NOT NULL DEFAULT NOW(),
    updated_at TIMESTAMPTZ NOT NULL DEFAULT NOW()
);
CREATE INDEX IF NOT EXISTS idx_campaigns_org ON public.campaigns(organization_id);

CREATE TABLE IF NOT EXISTS public.campaign_recipients (
    id UUID PRIMARY KEY DEFAULT gen_random_uuid(),
    campaign_id UUID NOT NULL REFERENCES public.campaigns(id) ON DELETE CASCADE,
    organization_id UUID NOT NULL REFERENCES public.organizations(id) ON DELETE CASCADE,
    phone_number TEXT NOT NULL,
    contact_name TEXT NULL,
    variables JSONB NOT NULL DEFAULT '{}'::jsonb,
    status TEXT NOT NULL DEFAULT 'pending',
    consent_reference TEXT NULL,
    retry_count INTEGER NOT NULL DEFAULT 0,
    max_retries INTEGER NOT NULL DEFAULT 2,
    last_attempt_at TIMESTAMPTZ NULL,
    created_at TIMESTAMPTZ NOT NULL DEFAULT NOW(),
    updated_at TIMESTAMPTZ NOT NULL DEFAULT NOW()
);
CREATE INDEX IF NOT EXISTS idx_campaign_recipients_campaign ON public.campaign_recipients(campaign_id, status);

CREATE TABLE IF NOT EXISTS public.outbound_attempts (
    id UUID PRIMARY KEY DEFAULT gen_random_uuid(),
    call_id UUID NOT NULL UNIQUE DEFAULT gen_random_uuid(),
    campaign_id UUID NOT NULL REFERENCES public.campaigns(id) ON DELETE CASCADE,
    recipient_id UUID NOT NULL REFERENCES public.campaign_recipients(id) ON DELETE CASCADE,
    organization_id UUID NOT NULL REFERENCES public.organizations(id) ON DELETE CASCADE,
    attempt_number INTEGER NOT NULL DEFAULT 1,
    idempotency_key TEXT NOT NULL UNIQUE,
    provider_call_id TEXT NULL,
    status TEXT NOT NULL DEFAULT 'accepted',
    failure_reason TEXT NULL,
    dispatched_at TIMESTAMPTZ NOT NULL DEFAULT NOW(),
    answered_at TIMESTAMPTZ NULL,
    completed_at TIMESTAMPTZ NULL,
    duration_seconds INTEGER NOT NULL DEFAULT 0
);
CREATE INDEX IF NOT EXISTS idx_outbound_attempts_campaign ON public.outbound_attempts(campaign_id);

DO $$
DECLARE t TEXT;
BEGIN
    FOREACH t IN ARRAY ARRAY['suppression_records', 'campaigns', 'campaign_recipients', 'outbound_attempts'] LOOP
        EXECUTE format('ALTER TABLE public.%I ENABLE ROW LEVEL SECURITY', t);
        EXECUTE format(
            'CREATE POLICY "Members can view %s in their org" ON public.%I FOR SELECT TO authenticated '
            'USING (organization_id IN (SELECT public.get_auth_user_org_ids()))', t, t);
    END LOOP;
END $$;


-- ############################################################################
-- agent_prompts + call_leads (XYZ College voice agent)
-- ############################################################################
-- 00011: agent system prompts + call lead capture
-- Both tables are backend-only: RLS on, no policies, so only the secret
-- (service_role) key can read or write them.

create table if not exists public.agent_prompts (
  id            text primary key,              -- e.g. 'xyz-college'
  system_prompt text not null,
  updated_at    timestamptz not null default now()
);

alter table public.agent_prompts enable row level security;

-- keep updated_at current when the prompt is edited in the dashboard
create or replace function public.agent_prompts_touch_updated_at()
returns trigger language plpgsql
set search_path = ''
as $$
begin
  new.updated_at := now();
  return new;
end;
$$;

drop trigger if exists agent_prompts_touch_updated_at on public.agent_prompts;
create trigger agent_prompts_touch_updated_at
  before update on public.agent_prompts
  for each row execute function public.agent_prompts_touch_updated_at();


create table if not exists public.call_leads (
  id                 uuid primary key default gen_random_uuid(),
  created_at         timestamptz not null default now(),
  student_name       text,
  caller_role        text check (caller_role in ('student','parent','guardian','other')),
  programme_interest text,
  qualification      text,
  preferred_followup text,
  callback_number    text,                      -- nullable: only if caller volunteers it
  consent            boolean not null,
  call_id            text
);

alter table public.call_leads enable row level security;

create index if not exists call_leads_call_id_idx    on public.call_leads (call_id);
create index if not exists call_leads_created_at_idx on public.call_leads (created_at desc);


-- Explicit grants: backend secret key only; browser keys get nothing.
revoke all on public.agent_prompts from anon, authenticated;
revoke all on public.call_leads    from anon, authenticated;
grant select, insert, update, delete on public.agent_prompts to service_role;
grant select, insert, update, delete on public.call_leads    to service_role;

-- ==============================================================================
-- ADDED: RLS on EVERY public table (tables with no policy are backend-only:
-- the backend's direct Postgres connection and the secret key bypass RLS)
-- ==============================================================================
DO $$
DECLARE r RECORD;
BEGIN
    FOR r IN SELECT tablename FROM pg_tables WHERE schemaname = 'public' LOOP
        EXECUTE format('ALTER TABLE public.%I ENABLE ROW LEVEL SECURITY', r.tablename);
    END LOOP;
END $$;

-- No anon access to anything in public; agent_prompts / call_leads: secret key only.
REVOKE ALL ON ALL TABLES IN SCHEMA public FROM anon;
ALTER DEFAULT PRIVILEGES IN SCHEMA public REVOKE ALL ON TABLES FROM anon;
REVOKE ALL ON public.agent_prompts, public.call_leads FROM anon, authenticated;
GRANT SELECT, INSERT, UPDATE, DELETE ON public.agent_prompts, public.call_leads TO service_role;

-- ==============================================================================
-- ADDED: Supabase Security Advisor hardening (same block as 00017_security_advisor_hardening.sql)
-- ==============================================================================
-- >>> security-advisor-hardening (keep in sync with supabase_init_full_schema.sql)

-- 1. Trigger-only functions: no direct calls.
REVOKE ALL ON FUNCTION public.handle_updated_at() FROM PUBLIC, anon, authenticated;
REVOKE ALL ON FUNCTION public.handle_new_auth_user() FROM PUBLIC, anon, authenticated;
DO $$
BEGIN
    -- rls_auto_enable() is created by Supabase itself when automatic RLS is on.
    IF to_regprocedure('public.rls_auto_enable()') IS NOT NULL THEN
        EXECUTE 'REVOKE ALL ON FUNCTION public.rls_auto_enable() FROM PUBLIC, anon, authenticated';
    END IF;
END $$;

-- 2a. Org helper RPCs: re-assert that only signed-in users and the backend may call them.
REVOKE ALL ON FUNCTION public.get_auth_user_org_ids() FROM PUBLIC, anon;
GRANT EXECUTE ON FUNCTION public.get_auth_user_org_ids() TO authenticated, service_role;
REVOKE ALL ON FUNCTION public.has_org_role(UUID, TEXT[]) FROM PUBLIC, anon;
GRANT EXECUTE ON FUNCTION public.has_org_role(UUID, TEXT[]) TO authenticated, service_role;
REVOKE ALL ON FUNCTION public.create_organization_with_owner(TEXT, TEXT, TEXT, TEXT, TEXT, TEXT, TEXT, TEXT) FROM PUBLIC, anon;
GRANT EXECUTE ON FUNCTION public.create_organization_with_owner(TEXT, TEXT, TEXT, TEXT, TEXT, TEXT, TEXT, TEXT) TO authenticated, service_role;

-- 2b. Knowledge search: allow only service_role, or an authenticated member of the org.
DO $$
BEGIN
    IF EXISTS (SELECT 1 FROM pg_extension WHERE extname = 'vector') THEN
        EXECUTE $fn$
        CREATE OR REPLACE FUNCTION public.match_knowledge_chunks(
            p_organization_id UUID,
            p_query_embedding VECTOR(1024),
            p_match_threshold FLOAT DEFAULT 0.60,
            p_match_count INT DEFAULT 5,
            p_category TEXT DEFAULT NULL
        )
        RETURNS TABLE (
            id UUID,
            document_id UUID,
            document_title TEXT,
            category TEXT,
            content TEXT,
            metadata JSONB,
            similarity FLOAT
        ) AS $body$
        DECLARE
            v_role TEXT := COALESCE(auth.role(), '');
        BEGIN
            IF v_role = 'service_role' THEN
                NULL;  -- backend with the secret key: it scopes by organization itself
            ELSIF v_role = 'authenticated' THEN
                IF auth.uid() IS NULL OR NOT EXISTS (
                    SELECT 1 FROM public.organization_members
                    WHERE organization_id = p_organization_id
                      AND user_id = auth.uid()
                ) THEN
                    RAISE EXCEPTION 'Access denied to organization knowledge base';
                END IF;
            ELSE
                RAISE EXCEPTION 'Authentication required for knowledge retrieval';
            END IF;

            RETURN QUERY
            SELECT
                kc.id,
                kc.document_id,
                kd.title AS document_title,
                kd.category,
                kc.content,
                kc.metadata,
                1 - (kc.embedding <=> p_query_embedding) AS similarity
            FROM public.knowledge_chunks kc
            INNER JOIN public.knowledge_documents kd ON kc.document_id = kd.id
            WHERE kc.organization_id = p_organization_id
              AND kd.organization_id = p_organization_id
              AND kd.status = 'indexed'
              AND (p_category IS NULL OR kd.category = p_category)
              AND (1 - (kc.embedding <=> p_query_embedding)) >= p_match_threshold
            ORDER BY kc.embedding <=> p_query_embedding ASC
            LIMIT p_match_count;
        END;
        $body$ LANGUAGE plpgsql STABLE SECURITY DEFINER SET search_path = public;

        REVOKE ALL ON FUNCTION public.match_knowledge_chunks(UUID, VECTOR, FLOAT, INT, TEXT) FROM PUBLIC, anon;
        GRANT EXECUTE ON FUNCTION public.match_knowledge_chunks(UUID, VECTOR, FLOAT, INT, TEXT) TO authenticated, service_role;
        $fn$;
    END IF;
END $$;

-- 3. call_leads: one organization per lead.
ALTER TABLE public.call_leads
    ADD COLUMN IF NOT EXISTS organization_id UUID REFERENCES public.organizations(id) ON DELETE CASCADE;
CREATE INDEX IF NOT EXISTS call_leads_org_created_at_idx
    ON public.call_leads (organization_id, created_at DESC);
ALTER TABLE public.call_leads ENABLE ROW LEVEL SECURITY;
REVOKE ALL ON public.call_leads FROM PUBLIC, anon, authenticated;
GRANT SELECT, INSERT, UPDATE, DELETE ON public.call_leads TO service_role;

-- <<< security-advisor-hardening

-- ==============================================================================
-- ADDED: private Storage buckets
--   knowledge-base       original KB PDFs (XYZ College)
--   knowledge-documents  uploads saved by backend app/services/knowledge_files.py
-- No storage.objects policies: only the secret key can read or write them.
-- ==============================================================================
INSERT INTO storage.buckets (id, name, public)
VALUES ('knowledge-base', 'knowledge-base', false),
       ('knowledge-documents', 'knowledge-documents', false)
ON CONFLICT (id) DO UPDATE SET public = false;

-- ==============================================================================
-- 00018: privacy (DPDP) + telecom (TRAI/TCCCPR) compliance. Same block as
-- migrations/00018_privacy_and_telecom_compliance.sql (a test checks they match).
-- ==============================================================================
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
