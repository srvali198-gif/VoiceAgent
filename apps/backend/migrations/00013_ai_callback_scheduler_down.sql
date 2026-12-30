-- ==============================================================================
-- Migration 00013 Down: AI Callback Scheduler & Missed Call Retry Engine Rollback
-- Project: Swaram AI Voice Receptionist Platform
-- ==============================================================================

DROP TABLE IF EXISTS public.callback_suppressions CASCADE;
DROP TABLE IF EXISTS public.callback_attempts CASCADE;
DROP TABLE IF EXISTS public.callbacks CASCADE;
DROP TABLE IF EXISTS public.organization_callback_settings CASCADE;

