-- Rollback for 00016_outbound_batches.sql (scheduled calls in public.callbacks are kept).
BEGIN;
DROP INDEX IF EXISTS public.idx_callbacks_outbound_batch;
DROP TABLE IF EXISTS public.outbound_batches;
COMMIT;
