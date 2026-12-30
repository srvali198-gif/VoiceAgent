-- ==============================================================================
-- Migration 00011: [HELD / SUSPENDED PENDING DATABASE OWNER CLARIFICATION]
-- Project: Edu-Voice-AI / Maya Admission Counselor
--
-- STATUS: CRITICAL OWNER CORRECTION
-- The owner has confirmed via Exotel Installed Apps Console that Maya's intended
-- virtual number is 04041893634 (+914041893634), attached to App ID 1367294
-- (eduagentai1 Landing Flow).
--
-- The previously proposed target number 04045209857 (+914045209857) is UNCONFIRMED.
--
-- SAFETY GUARD:
-- This migration proposal is strictly HELD and BLOCKED from execution.
-- Any logic that would rename, release, or reassign Maya's intended number
-- (+914041893634) has been removed. Unconfirmed DID +914045209857 must NOT
-- be activated without separate owner confirmation.
-- ==============================================================================

DO $$
BEGIN
    RAISE EXCEPTION 'MIGRATION 00011 IS HELD: Maya owner-confirmed DID is 04041893634 (+914041893634). Unconfirmed number 04045209857 must not be activated or assigned.';
END $$;
