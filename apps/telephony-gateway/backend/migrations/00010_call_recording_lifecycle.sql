-- ==============================================================================
-- Migration 00010: Call Recording Lifecycle, Provider Identifiers, and Sync
-- Project: Edu-Voice-Ai / Maya
-- Description: Adds recording state, provider recording SID, sync timestamps,
--              and recording check audit fields to public.calls.
-- ==============================================================================

BEGIN;

-- 1. Add recording lifecycle and synchronization columns to public.calls
ALTER TABLE public.calls
    ADD COLUMN IF NOT EXISTS recording_status TEXT NOT NULL DEFAULT 'pending'
        CHECK (recording_status IN ('pending', 'available', 'unavailable', 'failed')),
    ADD COLUMN IF NOT EXISTS recording_sid TEXT,
    ADD COLUMN IF NOT EXISTS recording_duration_seconds INT,
    ADD COLUMN IF NOT EXISTS recording_last_checked_at TIMESTAMPTZ,
    ADD COLUMN IF NOT EXISTS synced_at TIMESTAMPTZ;

-- 2. Indexes for efficient dashboard filtering and reconciliation queries
CREATE INDEX IF NOT EXISTS idx_calls_recording_status ON public.calls(recording_status);
CREATE INDEX IF NOT EXISTS idx_calls_recording_sid ON public.calls(recording_sid);
CREATE INDEX IF NOT EXISTS idx_calls_synced_at ON public.calls(synced_at DESC);

COMMIT;
