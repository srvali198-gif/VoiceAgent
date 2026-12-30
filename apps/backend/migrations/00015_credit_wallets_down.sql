-- Rollback for 00015_credit_wallets.sql
-- WARNING: deletes all credit balances, the credit ledger and Razorpay order records.
BEGIN;
DROP TABLE IF EXISTS public.credit_transactions;
DROP TABLE IF EXISTS public.credit_payment_orders;
DROP TABLE IF EXISTS public.credit_wallets;
COMMIT;
