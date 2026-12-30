-- ==============================================================================
-- 00017: Supabase Security Advisor hardening (idempotent, safe to run again)
-- ==============================================================================
-- Run this on a project that already has supabase_init_full_schema.sql applied.
-- The same statements are part of supabase_init_full_schema.sql for new projects.
--
-- 1. Trigger-only SECURITY DEFINER functions can no longer be called directly by
--    PUBLIC, anon or authenticated. Triggers still fire: PostgreSQL checks EXECUTE
--    on a trigger function only when the trigger is created, not when it runs.
-- 2. SECURITY DEFINER RPCs keep their grants (authenticated + service_role) and
--    each one is limited to the caller's own organizations:
--      get_auth_user_org_ids()          only the caller's org ids (auth.uid())
--      has_org_role(org, roles)         only the caller's own membership
--      create_organization_with_owner() creates a new org owned by the caller
--      match_knowledge_chunks(org, ...) authenticated: caller must be a member of
--                                       org; service_role: backend only; anyone
--                                       else (anon, no JWT): refused
-- 3. call_leads gets organization_id so leads are separated per organization.
--    It stays service_role only (no browser access).
-- The "extension vector in public" warning is left as is on purpose.
-- ==============================================================================

BEGIN;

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

COMMIT;
