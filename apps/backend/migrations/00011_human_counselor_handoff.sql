-- 00011_human_counselor_handoff.sql
-- Human Counselor Handoff tables: Direct Counselor & Counselor Group
-- Provides dedicated data structures for Swaram human transfer management.

CREATE TABLE IF NOT EXISTS public.handoff_counselors (
    id UUID PRIMARY KEY DEFAULT gen_random_uuid(),
    organization_id UUID NOT NULL REFERENCES public.organizations(id) ON DELETE CASCADE,
    name TEXT NOT NULL,
    phone_number TEXT NOT NULL,
    department TEXT NULL DEFAULT 'Admissions',
    verification_status TEXT NOT NULL DEFAULT 'verified' CHECK (verification_status IN ('pending', 'verified', 'rejected')),
    active BOOLEAN NOT NULL DEFAULT TRUE,
    created_at TIMESTAMPTZ NOT NULL DEFAULT NOW(),
    updated_at TIMESTAMPTZ NOT NULL DEFAULT NOW()
);

CREATE INDEX IF NOT EXISTS idx_handoff_counselors_org ON public.handoff_counselors(organization_id);

CREATE TABLE IF NOT EXISTS public.handoff_counselor_groups (
    id UUID PRIMARY KEY DEFAULT gen_random_uuid(),
    organization_id UUID NOT NULL REFERENCES public.organizations(id) ON DELETE CASCADE,
    name TEXT NOT NULL,
    department TEXT NULL DEFAULT 'Admissions',
    active BOOLEAN NOT NULL DEFAULT TRUE,
    created_at TIMESTAMPTZ NOT NULL DEFAULT NOW(),
    updated_at TIMESTAMPTZ NOT NULL DEFAULT NOW()
);

CREATE INDEX IF NOT EXISTS idx_handoff_counselor_groups_org ON public.handoff_counselor_groups(organization_id);

CREATE TABLE IF NOT EXISTS public.handoff_group_members (
    id UUID PRIMARY KEY DEFAULT gen_random_uuid(),
    organization_id UUID NOT NULL REFERENCES public.organizations(id) ON DELETE CASCADE,
    group_id UUID NOT NULL REFERENCES public.handoff_counselor_groups(id) ON DELETE CASCADE,
    counselor_id UUID NOT NULL REFERENCES public.handoff_counselors(id) ON DELETE CASCADE,
    priority_order INTEGER NOT NULL,
    active BOOLEAN NOT NULL DEFAULT TRUE,
    created_at TIMESTAMPTZ NOT NULL DEFAULT NOW(),
    CONSTRAINT uq_group_counselor UNIQUE (group_id, counselor_id),
    CONSTRAINT uq_group_priority UNIQUE (group_id, priority_order)
);

CREATE INDEX IF NOT EXISTS idx_handoff_group_members_group ON public.handoff_group_members(group_id);

CREATE TABLE IF NOT EXISTS public.organization_handoff_configs (
    id UUID PRIMARY KEY DEFAULT gen_random_uuid(),
    organization_id UUID NOT NULL REFERENCES public.organizations(id) ON DELETE CASCADE,
    active_method TEXT NOT NULL DEFAULT 'direct_counselor' CHECK (active_method IN ('direct_counselor', 'counselor_group')),
    enabled BOOLEAN NOT NULL DEFAULT FALSE,
    direct_counselor_id UUID NULL REFERENCES public.handoff_counselors(id) ON DELETE SET NULL,
    counselor_group_id UUID NULL REFERENCES public.handoff_counselor_groups(id) ON DELETE SET NULL,
    fallback_action TEXT NOT NULL DEFAULT 'ai_announcement',
    fallback_message TEXT NOT NULL DEFAULT 'All our admission counselors are currently assisting other callers. Please leave your details or we will arrange a callback.',
    ring_timeout_seconds INTEGER NOT NULL DEFAULT 25,
    publication_status TEXT NOT NULL DEFAULT 'draft' CHECK (publication_status IN ('draft', 'validated', 'published', 'awaiting_provisioning')),
    config_version INTEGER NOT NULL DEFAULT 1,
    created_at TIMESTAMPTZ NOT NULL DEFAULT NOW(),
    updated_at TIMESTAMPTZ NOT NULL DEFAULT NOW(),
    CONSTRAINT uq_org_handoff_config UNIQUE (organization_id)
);

CREATE INDEX IF NOT EXISTS idx_org_handoff_configs_org ON public.organization_handoff_configs(organization_id);

