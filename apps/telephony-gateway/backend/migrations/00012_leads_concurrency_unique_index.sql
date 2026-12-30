-- ==============================================================================
-- Migration 00012: Lead Concurrency Partial Unique Index
-- Project: Edu-Voice-Ai / Swaram V1
-- Description: Enforces strict 1-to-1 lead-per-call uniqueness constraint
--              (uq_leads_source_call_org) on public.leads(source_call_id, organization_id)
--              where source_call_id IS NOT NULL, preventing concurrent ingestion
--              race conditions and duplicate admission prospect records.
-- ==============================================================================

BEGIN;

-- 1. Pre-requisite Inspection Advisory:
-- Before applying to existing environments, verify there are no existing duplicate
-- records that would cause the unique index creation to fail:
--
-- SELECT source_call_id, organization_id, COUNT(*)
-- FROM public.leads
-- WHERE source_call_id IS NOT NULL
-- GROUP BY source_call_id, organization_id
-- HAVING COUNT(*) > 1;

-- 2. Create PostgreSQL partial unique index
CREATE UNIQUE INDEX IF NOT EXISTS uq_leads_source_call_org
ON public.leads(source_call_id, organization_id)
WHERE source_call_id IS NOT NULL;

COMMIT;

