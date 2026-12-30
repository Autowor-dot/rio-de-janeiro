-- 0002_test_tickets.sql — isolate demonstration (test-mode) orders from real sales.
--
-- Test orders/payments/tickets are flagged is_test=1 on every row they span.
-- Genuine revenue and inventory queries filter is_test=0, test check-ins are
-- counted separately, and test tickets carry a reserved token prefix so they
-- can never be confused with real paid admission. Existing rows default to 0
-- (genuine) and are untouched by this migration. Applied automatically by
-- db.init_database (auto-migrate) on the next server cold start.

ALTER TABLE orders ADD COLUMN IF NOT EXISTS is_test INTEGER NOT NULL DEFAULT 0 CHECK (is_test IN (0, 1));
ALTER TABLE payments ADD COLUMN IF NOT EXISTS is_test INTEGER NOT NULL DEFAULT 0 CHECK (is_test IN (0, 1));
ALTER TABLE tickets ADD COLUMN IF NOT EXISTS is_test INTEGER NOT NULL DEFAULT 0 CHECK (is_test IN (0, 1));

CREATE INDEX IF NOT EXISTS idx_orders_test ON orders(is_test, status);
CREATE INDEX IF NOT EXISTS idx_payments_test ON payments(is_test, status);
CREATE INDEX IF NOT EXISTS idx_tickets_test ON tickets(is_test, status);
