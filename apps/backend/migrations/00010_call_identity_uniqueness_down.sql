-- ==============================================================================
-- Migration 00010 Down: Rollback Composite Call Identity & FK Remediation
-- Project: Edu-Voice-Ai (Swaram V1)
-- Safe, Non-Destructive Rollback
-- ==============================================================================

-- 1. Remove composite uniqueness constraint
ALTER TABLE public.calls DROP CONSTRAINT IF EXISTS uq_calls_org_provider_call_id;

-- 2. Restore fk_calls_agent_org to original definition (ON DELETE SET NULL)
DO $$
BEGIN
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
        ON DELETE SET NULL;
END $$;

-- 3. Restore fk_calls_phone_org to original definition (ON DELETE SET NULL)
DO $$
BEGIN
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
        ON DELETE SET NULL;
END $$;

-- 4. Restore legacy single-column provider_call_id UNIQUE constraint
DO $$
BEGIN
    IF NOT EXISTS (
        SELECT 1 FROM pg_constraint
        WHERE conname = 'calls_provider_call_id_key'
          AND conrelid = 'public.calls'::regclass
    ) THEN
        ALTER TABLE public.calls
            ADD CONSTRAINT calls_provider_call_id_key UNIQUE (provider_call_id);
    END IF;
END $$;

