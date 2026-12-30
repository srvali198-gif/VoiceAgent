-- =============================================================================
-- 00016 Outbound call lists (CSV uploads)
-- =============================================================================
-- One row per uploaded list. Each person in the list becomes a scheduled call in
-- public.callbacks with callback_reason = 'lead_followup' and metadata.outbound_batch_id,
-- so dialing, retries, calling hours and opt-outs reuse the existing callback worker.
-- Safe to re-run. Rollback: 00016_outbound_batches_down.sql
-- =============================================================================

BEGIN;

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

COMMIT;
