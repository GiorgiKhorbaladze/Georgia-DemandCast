-- 010: defense in depth. Row level security on the two demandcast tables that still have none,
-- with policies that reproduce EXACTLY the access their grants give today (004, 005):
--   final_mappings : no grant to any non-owner role (owner only); RLS with NO policy, so a role
--                    granted SELECT by mistake still sees no row. The owner (RLS not FORCEd) and the
--                    owner-owned canonical_hourly / reconcile_candidates views are unchanged.
--   collector_runs : SELECT for demandcast_ingest and demandcast_app, INSERT for demandcast_ingest
--                    (the 005 grants); no UPDATE or DELETE policy; PUBLIC has no access.
-- Fail closed: every check raises BEFORE any change if the starting state is not the expected
-- one (a policy other than exactly these, FORCE RLS, or grants differing from 004/005), and the
-- end state is verified exactly (command, roles, permissive, predicates, no other policy, RLS on
-- and not forced). Run the whole file as the owner in one transaction (psql -1, or BEGIN/COMMIT in
-- the SQL editor): any RAISE leaves nothing changed. Idempotent: re-running on the applied state
-- passes. Earlier migration files are not modified. Rollback: docs/Migrations.md (010).
SET LOCAL lock_timeout = '5s';
DO $pre$
DECLARE bad text;
BEGIN
  IF to_regclass('demandcast.final_mappings') IS NULL THEN RAISE EXCEPTION 'precondition: 004 not applied'; END IF;
  IF to_regclass('demandcast.collector_runs') IS NULL THEN RAISE EXCEPTION 'precondition: 005 not applied'; END IF;
  SELECT string_agg(tablename || '.' || policyname, ', ') INTO bad FROM pg_policies
   WHERE schemaname = 'demandcast' AND tablename IN ('final_mappings', 'collector_runs')
     AND NOT (tablename = 'collector_runs' AND (
       (policyname = 'collector_runs_read' AND cmd = 'SELECT' AND permissive = 'PERMISSIVE'
        AND (SELECT array_agg(r ORDER BY r) FROM unnest(roles) r) = ARRAY['demandcast_app', 'demandcast_ingest']::name[] AND qual = 'true' AND with_check IS NULL)
       OR (policyname = 'collector_runs_insert' AND cmd = 'INSERT' AND permissive = 'PERMISSIVE'
        AND roles = ARRAY['demandcast_ingest']::name[] AND qual IS NULL AND with_check = 'true')));
  IF bad IS NOT NULL THEN RAISE EXCEPTION 'precondition: unexpected or altered policy: %', bad; END IF;
  IF EXISTS (SELECT 1 FROM pg_class WHERE oid IN ('demandcast.final_mappings'::regclass, 'demandcast.collector_runs'::regclass)
             AND relforcerowsecurity) THEN RAISE EXCEPTION 'precondition: FORCE ROW LEVEL SECURITY is set'; END IF;
  SELECT string_agg(grantee || ':' || table_name || ':' || privilege_type, ', ') INTO bad
    FROM information_schema.role_table_grants g
   WHERE table_schema = 'demandcast' AND table_name IN ('final_mappings', 'collector_runs')
     AND grantee <> (SELECT pg_get_userbyid(relowner) FROM pg_class WHERE oid = ('demandcast.' || g.table_name)::regclass)
     AND NOT (table_name = 'collector_runs' AND ((grantee = 'demandcast_ingest' AND privilege_type IN ('INSERT', 'SELECT'))
                                              OR (grantee = 'demandcast_app' AND privilege_type = 'SELECT')));
  IF bad IS NOT NULL THEN RAISE EXCEPTION 'precondition: grants differ from 004/005: %', bad; END IF;
END $pre$;
ALTER TABLE demandcast.final_mappings ENABLE ROW LEVEL SECURITY;
ALTER TABLE demandcast.collector_runs ENABLE ROW LEVEL SECURITY;
DO $create$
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
END $create$;
DO $post$
BEGIN
  IF (SELECT count(*) FROM pg_policies WHERE schemaname = 'demandcast' AND tablename = 'final_mappings') <> 0
     OR (SELECT count(*) FROM pg_policies WHERE schemaname = 'demandcast' AND tablename = 'collector_runs') <> 2
     OR (SELECT count(*) FROM pg_policies WHERE schemaname = 'demandcast' AND tablename = 'collector_runs' AND (
          (policyname = 'collector_runs_read' AND cmd = 'SELECT' AND permissive = 'PERMISSIVE'
           AND (SELECT array_agg(r ORDER BY r) FROM unnest(roles) r) = ARRAY['demandcast_app', 'demandcast_ingest']::name[]
           AND qual = 'true' AND with_check IS NULL)
          OR (policyname = 'collector_runs_insert' AND cmd = 'INSERT' AND permissive = 'PERMISSIVE'
           AND roles = ARRAY['demandcast_ingest']::name[] AND qual IS NULL AND with_check = 'true'))) <> 2
     OR EXISTS (SELECT 1 FROM pg_class WHERE oid IN ('demandcast.final_mappings'::regclass, 'demandcast.collector_runs'::regclass)
                AND (NOT relrowsecurity OR relforcerowsecurity)) THEN
    RAISE EXCEPTION 'verification failed: RLS state or policy set is not exactly the 010 state';
  END IF;
END $post$;
