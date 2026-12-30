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
