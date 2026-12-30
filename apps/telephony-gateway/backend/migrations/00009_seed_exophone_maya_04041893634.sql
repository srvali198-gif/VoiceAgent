-- ==============================================================================
-- Migration 00009: Register Inbound ExoPhone (+914041893634) for Maya
-- Project: Edu-Voice-AI / Maya Admission Counselor
-- Target Environment: Supabase PostgreSQL (Production / Staging)
-- Tenant: Apex Engineering College (UUID: a0000000-0000-0000-0000-000000000001)
-- Agent:  Maya - Admission Counselor (UUID: c0000000-0000-0000-0000-000000000001)
-- Provider: Exotel (Account SID: eduagentai1 / Installed App ID: 1367294)
-- Inbound DID: 04041893634 -> Normalized E.164: +914041893634
-- Direction: STRICTLY INBOUND-ONLY (Version 1 Scope)
-- ==============================================================================
-- NOTE:
-- This script must be executed by the authorized Database Owner.
-- It enforces strict tenant isolation via composite foreign keys:
--   - phone_numbers(id, organization_id)
--   - phone_assignments(phone_number_id, organization_id)
--   - phone_assignments(agent_id, organization_id)
--
-- The DID resolver normalizes all Indian formats (04041893634, 914041893634, 4041893634, 040-418-93634)
-- to standard E.164 (+914041893634). Hence, phone_numbers.phone_number MUST be stored as
-- '+914041893634'.
-- ==============================================================================

BEGIN;

-- 1. Ensure phone_numbers record exists and is active for +914041893634
INSERT INTO public.phone_numbers (
    id,
    organization_id,
    phone_number,
    provider,
    provider_sid,
    country_code,
    status,
    created_at,
    updated_at
)
VALUES (
    'b0000000-0000-0000-0000-000000000004',
    'a0000000-0000-0000-0000-000000000001',
    '+914041893634',
    'exotel',
    'eduagentai1',
    'IN',
    'active',
    NOW(),
    NOW()
)
ON CONFLICT (phone_number) 
DO UPDATE SET 
    organization_id = EXCLUDED.organization_id,
    provider = EXCLUDED.provider,
    provider_sid = EXCLUDED.provider_sid,
    country_code = EXCLUDED.country_code,
    status = 'active',
    updated_at = NOW()
WHERE public.phone_numbers.organization_id = 'a0000000-0000-0000-0000-000000000001';

-- 2. Ensure phone_assignments record routes +914041893634 to Maya
INSERT INTO public.phone_assignments (
    id,
    organization_id,
    phone_number_id,
    agent_id,
    is_active,
    created_at,
    updated_at
)
VALUES (
    'd0000000-0000-0000-0000-000000000004',
    'a0000000-0000-0000-0000-000000000001',
    'b0000000-0000-0000-0000-000000000004',
    'c0000000-0000-0000-0000-000000000001',
    TRUE,
    NOW(),
    NOW()
)
ON CONFLICT (phone_number_id) 
DO UPDATE SET 
    agent_id = 'c0000000-0000-0000-0000-000000000001',
    is_active = TRUE,
    updated_at = NOW()
WHERE public.phone_assignments.organization_id = 'a0000000-0000-0000-0000-000000000001';

-- 3. Verification Query to confirm complete relational resolution chain
SELECT 
    pn.id AS phone_id,
    pn.phone_number,
    pn.status AS phone_status,
    pn.provider,
    o.id AS organization_id,
    o.name AS organization_name,
    o.is_active AS organization_active,
    a.id AS agent_id,
    a.name AS agent_name,
    a.agent_type,
    a.is_active AS agent_active,
    pa.id AS assignment_id,
    pa.is_active AS assignment_active,
    ac.primary_language,
    ac.voice_id
FROM public.phone_numbers pn
JOIN public.organizations o 
    ON o.id = pn.organization_id
JOIN public.phone_assignments pa 
    ON pa.phone_number_id = pn.id AND pa.organization_id = pn.organization_id
JOIN public.agents a 
    ON a.id = pa.agent_id AND a.organization_id = pa.organization_id
JOIN public.agent_configs ac 
    ON ac.agent_id = a.id AND ac.organization_id = a.organization_id
WHERE pn.phone_number = '+914041893634';

COMMIT;
