"""db/010: RLS on final_mappings and collector_runs keeps exactly the role behaviour of 004/005
(disposable PostgreSQL, real roles from 001/002, synthetic rows)."""
import hashlib
import os
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
DSN = os.environ.get("DEMANDCAST_TEST_PG_DSN")
# Historical migrations must never change once published (owners may have applied them).
PINNED = {"db/004_provisional.sql": "79a43d2c4edeba147dae957aaf53baaeeefcca0a7b63d6fcaa72e0e85ac7a9bd",
          "db/005_collector_status.sql": "261ff6b840e21fd924694548af03aa160d3a9eecb1db0798cc600f0546f2a414",
          "db/008_da_decision_1700.sql": "0f63a057e0278e8f46d68162a3808aa0a82d67ee6a295dfc287f03be82d337e6"}
ROLES = ("demandcast_app", "demandcast_writer", "demandcast_reader", "demandcast_ingest")


class Pinned(unittest.TestCase):
    def test_earlier_files_unchanged(self):
        for path, digest in PINNED.items():
            self.assertEqual(hashlib.sha256((ROOT / path).read_bytes()).hexdigest(), digest, path)


@unittest.skipUnless(DSN, "DEMANDCAST_TEST_PG_DSN not set")
class Rls(unittest.TestCase):
    def setUp(self):
        import psycopg
        self.pg = psycopg
        c = psycopg.connect(DSN, autocommit=True)
        c.execute("DROP SCHEMA IF EXISTS demandcast CASCADE")
        for r in ROLES:
            if c.execute("SELECT 1 FROM pg_roles WHERE rolname=%s", (r,)).fetchone():
                c.execute(f"DROP OWNED BY {r}")
                c.execute(f"DROP ROLE {r}")
        for r in ("anon", "authenticated"):
            c.execute(f"DO $$BEGIN IF NOT EXISTS (SELECT 1 FROM pg_roles WHERE rolname='{r}') THEN CREATE ROLE {r}; END IF; END$$")
        c.close()

    def sql(self, *names):
        c = self.pg.connect(DSN, autocommit=True)
        for n in names:
            c.execute(next((ROOT / "db").glob(f"{n}_*.sql")).read_text())
        c.close()

    def behaviour(self):
        """What each role can do on the two tables: (select ok, rows seen, insert ok, update ok, delete ok)."""
        c = self.pg.connect(DSN, autocommit=True)
        c.execute("INSERT INTO demandcast.final_mappings (convention, match_rule, approved_by, approved_on)"
                  " VALUES ('end', 'r', 'owner', '2027-01-01') ON CONFLICT DO NOTHING")
        c.execute("INSERT INTO demandcast.collector_runs (collector, finished_utc, ok) SELECT 'owner', now(), true"
                  " WHERE NOT EXISTS (SELECT 1 FROM demandcast.collector_runs)")
        c.close()
        out = {}
        for role in ROLES + ("anon", "authenticated", "public"):
            for table, ins in (("final_mappings", "INSERT INTO demandcast.final_mappings (convention, match_rule, approved_by,"
                                                  " approved_on) VALUES ('start', 'r', 'x', '2027-01-01')"),
                               ("collector_runs", "INSERT INTO demandcast.collector_runs (collector, finished_utc, ok)"
                                                  " VALUES ('t', now(), true)")):
                c = self.pg.connect(DSN)
                if role != "public":
                    c.execute(f"SET ROLE {role}")
                else:
                    c.execute("CREATE ROLE rls_probe") if not c.execute(
                        "SELECT 1 FROM pg_roles WHERE rolname='rls_probe'").fetchone() else None
                    c.execute("SET ROLE rls_probe")                     # a role with only PUBLIC's rights
                res = []
                for q in (f"SELECT count(*) FROM demandcast.{table}", ins,
                          f"UPDATE demandcast.{table} SET approved_by = approved_by" if table == "final_mappings"
                          else f"UPDATE demandcast.{table} SET ok = ok",
                          f"DELETE FROM demandcast.{table}"):
                    c.execute("SAVEPOINT s")
                    try:
                        r = c.execute(q)
                        res.append(("ok", r.fetchone()[0]) if q.startswith("SELECT") else ("ok", r.rowcount))
                    except self.pg.Error as exc:
                        res.append((type(exc).__name__, None))
                    c.execute("ROLLBACK TO SAVEPOINT s")
                c.rollback()
                c.close()
                out[role, table] = tuple(res)
        return out

    maxDiff = None

    def test_010_preserves_role_behaviour_and_is_idempotent(self):
        self.sql("001", "002", "003", "004", "005")
        before = self.behaviour()
        self.sql("010")
        self.sql("010")                                                 # idempotent
        after = self.behaviour()
        self.assertEqual(before, after)
        # the expected access, stated explicitly
        self.assertEqual(after["demandcast_app", "collector_runs"][0][0], "ok")
        self.assertEqual(after["demandcast_app", "collector_runs"][1][0], "InsufficientPrivilege")
        self.assertEqual(after["demandcast_ingest", "collector_runs"][1], ("ok", 1))
        for role in ("demandcast_app", "demandcast_reader", "demandcast_writer", "demandcast_ingest", "anon",
                     "authenticated", "public"):
            self.assertEqual(after[role, "final_mappings"][0][0], "InsufficientPrivilege", role)
        self.assertEqual(after["demandcast_writer", "collector_runs"][:2], (("ok", 1), ("ok", 1)))  # member of ingest (002)
        for role in ("demandcast_reader", "anon", "authenticated", "public"):
            self.assertEqual({r[0] for r in after[role, "collector_runs"]}, {"InsufficientPrivilege"}, role)
        for role in ROLES:                                              # never UPDATE or DELETE
            self.assertEqual({r[0] for r in after[role, "collector_runs"][2:]}, {"InsufficientPrivilege"}, role)
        c = self.pg.connect(DSN, autocommit=True)
        flags = c.execute("SELECT relname, relrowsecurity, relforcerowsecurity FROM pg_class WHERE oid IN "
                          "('demandcast.final_mappings'::regclass, 'demandcast.collector_runs'::regclass) ORDER BY 1").fetchall()
        self.assertEqual(flags, [("collector_runs", True, False), ("final_mappings", True, False)])
        c.close()

    def test_mistaken_grant_is_contained_by_rls(self):
        self.sql("001", "002", "003", "004", "005", "010")
        c = self.pg.connect(DSN, autocommit=True)
        c.execute("INSERT INTO demandcast.final_mappings (convention, match_rule, approved_by, approved_on)"
                  " VALUES ('end', 'r', 'owner', '2027-01-01')")
        c.execute("GRANT SELECT ON demandcast.final_mappings, demandcast.collector_runs TO demandcast_reader")
        c.execute("INSERT INTO demandcast.collector_runs (collector, finished_utc, ok) VALUES ('owner', now(), true)")
        c.close()
        c = self.pg.connect(DSN)
        c.execute("SET ROLE demandcast_reader")
        self.assertEqual(c.execute("SELECT count(*) FROM demandcast.final_mappings").fetchone()[0], 0)
        self.assertEqual(c.execute("SELECT count(*) FROM demandcast.collector_runs").fetchone()[0], 0)
        c.rollback()
        c.close()
        c = self.pg.connect(DSN)                                         # the owner still sees the rows
        self.assertEqual(c.execute("SELECT count(*) FROM demandcast.final_mappings").fetchone()[0], 1)
        c.close()

    def state(self):
        from src import migrate_check
        c = self.pg.connect(DSN)
        try:
            r = migrate_check.check(c)
        finally:
            c.close()
        return next(m for m in r["migrations"] if m["id"] == "010")["rls"], r

    def flags(self):
        c = self.pg.connect(DSN, autocommit=True)
        out = c.execute("SELECT relname, relrowsecurity, (SELECT count(*) FROM pg_policies p WHERE p.schemaname='demandcast'"
                        " AND p.tablename=c.relname) FROM pg_class c WHERE oid IN ('demandcast.final_mappings'::regclass,"
                        " 'demandcast.collector_runs'::regclass) ORDER BY 1").fetchall()
        c.close()
        return out

    def test_checker_missing_applied_altered(self):
        self.sql("001", "002", "003", "004", "005")
        self.assertEqual(self.state()[0], "missing")
        self.sql("010")
        self.assertEqual(self.state()[0], "applied")
        c = self.pg.connect(DSN, autocommit=True)
        c.execute("CREATE POLICY extra ON demandcast.final_mappings FOR SELECT TO demandcast_app USING (true)")
        c.close()
        st, r = self.state()
        self.assertEqual(st, "altered")
        self.assertIn("010", r["altered"])
        self.assertFalse(r["schema_ok"])

    def test_preexisting_correct_state_is_accepted_unchanged(self):
        self.sql("001", "002", "003", "004", "005")
        c = self.pg.connect(DSN, autocommit=True)
        c.execute("ALTER TABLE demandcast.collector_runs ENABLE ROW LEVEL SECURITY")
        c.execute("CREATE POLICY collector_runs_insert ON demandcast.collector_runs FOR INSERT TO demandcast_ingest WITH CHECK (true)")
        c.execute("CREATE POLICY collector_runs_read ON demandcast.collector_runs FOR SELECT TO demandcast_app, demandcast_ingest USING (true)")
        c.close()
        self.sql("010")
        self.assertEqual(self.state()[0], "applied")

    def test_wrong_same_name_policy_or_grant_drift_refused_with_no_change(self):
        for setup, msg in (
                ("CREATE POLICY collector_runs_read ON demandcast.collector_runs FOR SELECT TO demandcast_app USING (ok)",
                 "unexpected or altered policy"),
                ("CREATE POLICY collector_runs_insert ON demandcast.collector_runs AS RESTRICTIVE FOR INSERT TO demandcast_ingest WITH CHECK (true)",
                 "unexpected or altered policy"),
                ("GRANT SELECT ON demandcast.final_mappings TO demandcast_reader", "grants differ"),
                ("ALTER TABLE demandcast.collector_runs FORCE ROW LEVEL SECURITY", "FORCE ROW LEVEL SECURITY")):
            self.setUp()
            self.sql("001", "002", "003", "004", "005")
            c = self.pg.connect(DSN, autocommit=True)
            c.execute(setup)
            c.close()
            before = self.flags()
            with self.assertRaises(self.pg.Error) as ctx:
                self.sql("010")
            self.assertIn(msg, str(ctx.exception), setup)
            self.assertEqual(self.flags(), before, setup)                  # nothing changed

    def test_precondition_refuses_without_005(self):
        self.sql("001", "002", "003", "004")
        with self.assertRaises(self.pg.Error) as ctx:
            self.sql("010")
        self.assertIn("precondition: 005 not applied", str(ctx.exception))


if __name__ == "__main__":
    unittest.main()
