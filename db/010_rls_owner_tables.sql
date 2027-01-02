-- 010: defense in depth. Row level security on the two demandcast tables that still have none,
-- with policies that reproduce EXACTLY the access their grants give today (004, 005):
--   final_mappings : no grant to any role (owner only). RLS with no policy: a role granted SELECT
--                    by mistake still sees no row. The owner (table owner, not FORCE) is unaffected,
--                    so the canonical_hourly / reconcile views, owned by the owner, are unchanged.
--   collector_runs : SELECT for demandcast_ingest and demandcast_app, INSERT for demandcast_ingest
--                    (the 005 grants); no UPDATE or DELETE policy; PUBLIC has no access.
-- Additive and idempotent: no grant changes, no data change, earlier files untouched. Apply after
-- 004 and 005, as the owner, in one transaction. Rollback: see docs/Migrations.md (010).
DO $$
BEGIN
  IF to_regclass('demandcast.final_mappings') IS NULL THEN RAISE EXCEPTION 'precondition: 004 not applied'; END IF;
  IF to_regclass('demandcast.collector_runs') IS NULL THEN RAISE EXCEPTION 'precondition: 005 not applied'; END IF;
END $$;
ALTER TABLE demandcast.final_mappings ENABLE ROW LEVEL SECURITY;
ALTER TABLE demandcast.collector_runs ENABLE ROW LEVEL SECURITY;
DO $$
BEGIN
  IF NOT EXISTS (SELECT 1 FROM pg_policies WHERE schemaname = 'demandcast' AND tablename = 'collector_runs'
                 AND policyname = 'collector_runs_read') THEN
    CREATE POLICY collector_runs_read ON demandcast.collector_runs FOR SELECT
      TO demandcast_ingest, demandcast_app USING (true);
  END IF;
  IF NOT EXISTS (SELECT 1 FROM pg_policies WHERE schemaname = 'demandcast' AND tablename = 'collector_runs'
                 AND policyname = 'collector_runs_insert') THEN
    CREATE POLICY collector_runs_insert ON demandcast.collector_runs FOR INSERT
      TO demandcast_ingest WITH CHECK (true);
  END IF;
END $$;
