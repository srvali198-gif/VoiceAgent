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
