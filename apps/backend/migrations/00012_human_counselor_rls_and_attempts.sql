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
