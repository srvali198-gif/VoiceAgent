-- =============================================================================
-- 00015 Prepaid call credits: wallets, ledger, Razorpay top-up orders
-- =============================================================================
-- 1 credit = Rs 1. Amounts are stored in paise (integer) to avoid rounding errors.
--   * credit_wallets        one per organization: balance, plan (standard Rs5/min | premium Rs7/min), overdraft
--   * credit_transactions   append-only ledger (top-ups, call charges, admin adjustments, refunds)
--   * credit_payment_orders Razorpay orders created for online top-ups
-- Safe to re-run (IF NOT EXISTS). No existing table is changed.
-- Rollback: 00015_credit_wallets_down.sql
-- =============================================================================

BEGIN;

CREATE TABLE IF NOT EXISTS public.credit_wallets (
    id                    UUID PRIMARY KEY DEFAULT gen_random_uuid(),
    organization_id       UUID NOT NULL UNIQUE REFERENCES public.organizations(id) ON DELETE CASCADE,
    balance_paise         BIGINT NOT NULL DEFAULT 0,          -- may go negative down to -overdraft_limit_paise
    plan                  TEXT NOT NULL DEFAULT 'standard',   -- standard | premium
    overdraft_limit_paise BIGINT NOT NULL DEFAULT 2000,       -- Rs 20: new calls blocked at or below -Rs 20
    low_balance_paise     BIGINT NOT NULL DEFAULT 10000,      -- Rs 100: low-balance alert amount (college can change)
    alert_email           TEXT,                               -- where low-balance emails go (blank = owner's email)
    alert_whatsapp        TEXT,                               -- where low-balance WhatsApp alerts go (blank = owner's phone)
    alert_email_enabled   BOOLEAN NOT NULL DEFAULT TRUE,
    alert_whatsapp_enabled BOOLEAN NOT NULL DEFAULT TRUE,
    alert_level_sent      TEXT,                               -- last alert sent: low | negative | stopped (reset on recharge)
    last_alert_at         TIMESTAMPTZ,
    created_at            TIMESTAMPTZ NOT NULL DEFAULT now(),
    updated_at            TIMESTAMPTZ NOT NULL DEFAULT now(),
    CONSTRAINT credit_wallets_plan_chk CHECK (plan IN ('standard', 'premium'))
);

CREATE TABLE IF NOT EXISTS public.credit_transactions (
    id                  UUID PRIMARY KEY DEFAULT gen_random_uuid(),
    organization_id     UUID NOT NULL REFERENCES public.organizations(id) ON DELETE CASCADE,
    type                TEXT NOT NULL,                      -- topup | call_charge | adjustment | refund
    amount_paise        BIGINT NOT NULL,                    -- + credit / - debit
    balance_after_paise BIGINT NOT NULL,
    call_id             UUID,                               -- set for call_charge
    minutes             INTEGER,                            -- billed minutes for call_charge rows
    rate_paise          INTEGER,                            -- per-minute rate used
    payment_order_id    UUID,
    razorpay_payment_id TEXT UNIQUE,                        -- one credit per Razorpay payment
    description         TEXT,
    created_by_user_id  UUID,
    created_at          TIMESTAMPTZ NOT NULL DEFAULT now()
);
CREATE INDEX IF NOT EXISTS idx_credit_tx_org_created ON public.credit_transactions (organization_id, created_at DESC);
CREATE INDEX IF NOT EXISTS idx_credit_tx_call ON public.credit_transactions (call_id) WHERE call_id IS NOT NULL;

CREATE TABLE IF NOT EXISTS public.credit_payment_orders (
    id                  UUID PRIMARY KEY DEFAULT gen_random_uuid(),
    organization_id     UUID NOT NULL REFERENCES public.organizations(id) ON DELETE CASCADE,
    razorpay_order_id   TEXT NOT NULL UNIQUE,
    amount_paise        BIGINT NOT NULL,
    status              TEXT NOT NULL DEFAULT 'created',    -- created | paid | failed
    razorpay_payment_id TEXT,
    created_by_user_id  UUID,
    created_at          TIMESTAMPTZ NOT NULL DEFAULT now(),
    updated_at          TIMESTAMPTZ NOT NULL DEFAULT now()
);
CREATE INDEX IF NOT EXISTS idx_credit_orders_org ON public.credit_payment_orders (organization_id, created_at DESC);

DO $$
DECLARE t TEXT;
BEGIN
    FOREACH t IN ARRAY ARRAY['credit_wallets', 'credit_payment_orders'] LOOP
        IF NOT EXISTS (SELECT 1 FROM pg_trigger WHERE tgname = 'trg_' || t || '_updated_at') THEN
            EXECUTE format('CREATE TRIGGER %I BEFORE UPDATE ON public.%I FOR EACH ROW EXECUTE FUNCTION public.handle_updated_at()', 'trg_' || t || '_updated_at', t);
        END IF;
    END LOOP;
END $$;

-- Members may read their org's credits; all writes go through the backend service role.
DO $$
DECLARE t TEXT;
BEGIN
    FOREACH t IN ARRAY ARRAY['credit_wallets', 'credit_transactions', 'credit_payment_orders'] LOOP
        EXECUTE format('ALTER TABLE public.%I ENABLE ROW LEVEL SECURITY', t);
        IF NOT EXISTS (SELECT 1 FROM pg_policies WHERE tablename = t AND policyname = 'Members can view own org ' || t) THEN
            EXECUTE format(
                'CREATE POLICY %I ON public.%I FOR SELECT USING (organization_id IN (SELECT organization_id FROM public.organization_members WHERE user_id = auth.uid()))',
                'Members can view own org ' || t, t);
        END IF;
    END LOOP;
END $$;

COMMIT;
