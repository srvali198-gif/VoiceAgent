-- ==============================================================================
-- Migration 00012 Down: Security-Preserving Rollback Strategy
-- Project: Edu-Voice-Ai (Swaram V1)
-- Author: Senior Backend & Telephony Architect
-- Review Date: November 7, 2026
--
-- SECURITY & DATA INTEGRITY GUARANTEES:
-- 1. RLS REMAINS ENABLED: Does NOT disable RLS on handoff_counselors,
--    handoff_counselor_groups, handoff_group_members, or organization_handoff_configs.
-- 2. POLICIES PRESERVED: Preserves all organization-scoped RLS policies on the
--    existing handoff tables so tenant isolation is never weakened.
-- 3. COMPOSITE KEY PRESERVED: Retains uq_handoff_counselor_id_org on handoff_counselors
--    to preserve composite foreign-key integrity for existing and archived attempt records.
-- 4. ATTEMPT DATA PRESERVED: call_handoff_attempts is safely archived to
--    call_handoff_attempts_deprecated (or timestamp-suffixed) with RLS ENABLED.
-- 5. NAMESPACE FREED: Indexes and constraints on the table being deprecated are
--    timestamp-renamed, freeing names so a new UP migration can be applied without collision.
-- 6. AUDIT ACCESS RESTRICTED: The deprecated table retains tenant-scoped SELECT policies
--    for authenticated users; anonymous access is blocked; modifications are prohibited.
-- ==============================================================================

-- 1. Safely Deprecate call_handoff_attempts while Preserving RLS & Data
DO $$
DECLARE
    v_ts TEXT := to_char(CLOCK_TIMESTAMP(), 'YYYYMMDD_HH24MISS_MS');
    v_new_tbl TEXT := 'call_handoff_attempts_deprecated_' || v_ts;
    v_sql TEXT;
BEGIN
    IF EXISTS (SELECT 1 FROM information_schema.tables WHERE table_schema = 'public' AND table_name = 'call_handoff_attempts') THEN
        -- Drop modification policies on the active table before deprecation
        DROP POLICY IF EXISTS "Staff can insert call handoff attempts" ON public.call_handoff_attempts;
        DROP POLICY IF EXISTS "Staff can update call handoff attempts" ON public.call_handoff_attempts;
        DROP POLICY IF EXISTS "Admins can delete call handoff attempts" ON public.call_handoff_attempts;
        DROP POLICY IF EXISTS "Staff can manage call handoff attempts" ON public.call_handoff_attempts;

        -- Choose deprecated table name
        IF NOT EXISTS (SELECT 1 FROM information_schema.tables WHERE table_schema = 'public' AND table_name = 'call_handoff_attempts_deprecated') THEN
            v_new_tbl := 'call_handoff_attempts_deprecated';
        END IF;

        -- Rename unique constraint to free name for future UP migration
        IF EXISTS (SELECT 1 FROM pg_constraint WHERE conname = 'uq_handoff_attempt_priority' AND conrelid = 'public.call_handoff_attempts'::regclass) THEN
            EXECUTE 'ALTER TABLE public.call_handoff_attempts RENAME CONSTRAINT uq_handoff_attempt_priority TO ' || quote_ident('uq_handoff_attempt_priority_dep_' || v_ts);
        END IF;

        -- Rename indexes to free names for future UP migration
        IF EXISTS (SELECT 1 FROM pg_indexes WHERE indexname = 'call_handoff_attempts_pkey' AND tablename = 'call_handoff_attempts') THEN
            EXECUTE 'ALTER INDEX public.call_handoff_attempts_pkey RENAME TO ' || quote_ident('call_handoff_attempts_pkey_dep_' || v_ts);
        END IF;
        IF EXISTS (SELECT 1 FROM pg_indexes WHERE indexname = 'idx_handoff_attempts_handoff' AND tablename = 'call_handoff_attempts') THEN
            EXECUTE 'ALTER INDEX public.idx_handoff_attempts_handoff RENAME TO ' || quote_ident('idx_handoff_attempts_handoff_dep_' || v_ts);
        END IF;
        IF EXISTS (SELECT 1 FROM pg_indexes WHERE indexname = 'idx_handoff_attempts_org' AND tablename = 'call_handoff_attempts') THEN
            EXECUTE 'ALTER INDEX public.idx_handoff_attempts_org RENAME TO ' || quote_ident('idx_handoff_attempts_org_dep_' || v_ts);
        END IF;
        IF EXISTS (SELECT 1 FROM pg_indexes WHERE indexname = 'idx_handoff_attempts_provider_sid' AND tablename = 'call_handoff_attempts') THEN
            EXECUTE 'ALTER INDEX public.idx_handoff_attempts_provider_sid RENAME TO ' || quote_ident('idx_handoff_attempts_provider_sid_dep_' || v_ts);
        END IF;

        -- Rename table to deprecated archive
        EXECUTE 'ALTER TABLE public.call_handoff_attempts RENAME TO ' || quote_ident(v_new_tbl);

        -- Ensure RLS remains ENABLED on the deprecated archive table
        EXECUTE 'ALTER TABLE public.' || quote_ident(v_new_tbl) || ' ENABLE ROW LEVEL SECURITY';

        -- Ensure tenant-scoped SELECT policy is active on the deprecated table
        -- (PostgreSQL automatically carries over table policies through RENAME TABLE)
        -- Explicitly grant SELECT only to authenticated; block modifications
        EXECUTE 'REVOKE ALL ON public.' || quote_ident(v_new_tbl) || ' FROM PUBLIC, anon';
        EXECUTE 'GRANT SELECT ON public.' || quote_ident(v_new_tbl) || ' TO authenticated';
    END IF;
END $$;
