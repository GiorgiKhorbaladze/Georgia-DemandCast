"""db/006: public_live is GSE-only, owner_live (relay as failover) is app-login only.
Synthetic data; runs when DEMANDCAST_TEST_PG_DSN points at a disposable database (CI)."""
import os
import unittest
from unittest import mock

DSN = os.environ.get("DEMANDCAST_TEST_PG_DSN")
SLOT_BOTH, SLOT_RELAY_ONLY = "2026-12-31T09:03", "2026-12-31T09:06"


@unittest.skipUnless(DSN, "DEMANDCAST_TEST_PG_DSN not set")
class PublicLiveGseOnly(unittest.TestCase):
    files = ("001_schema.sql", "002_supabase.sql", "003_ops.sql", "006_public_live_gse_only.sql")

    def setUp(self):
        from src import pgstore
        self.pg = pgstore
        conn = pgstore.connect(DSN)
        conn.execute("DROP SCHEMA IF EXISTS demandcast CASCADE")
        for role in ("anon", "authenticated"):            # Supabase-like roles, so 002 grants to them
            if not conn.execute("SELECT 1 FROM pg_roles WHERE rolname = %s", (role,)).fetchone():
                conn.execute(f"CREATE ROLE {role} NOLOGIN")
        conn.commit()
        pgstore.apply_schema(conn, [pgstore.ROOT / "db" / n for n in self.files])
        pgstore.ingest_live(conn, "gse", "actual", SLOT_BOTH, {"mw": 1})
        pgstore.ingest_live(conn, "pipeworx", "actual", SLOT_BOTH, {"mw": 2})
        pgstore.ingest_live(conn, "pipeworx", "actual", SLOT_RELAY_ONLY, {"mw": 3})   # GSE missing
        conn.execute("INSERT INTO demandcast.datasets VALUES ('live_gse', 'GSE actuals', true, 'test', '2026-12-31')")
        conn.commit()
        conn.close()

    def rows(self, role, view):
        conn = self.pg.connect(DSN)
        try:
            conn.execute(f"SET ROLE {role}")
            return sorted(conn.execute(f"SELECT key, channel FROM demandcast.{view} WHERE kind = 'actual'").fetchall())
        finally:
            conn.close()

    def test_anon_sees_only_gse(self):
        import psycopg
        self.assertEqual(self.rows("anon", "public_live"), [(SLOT_BOTH, "gse")])
        with self.assertRaises(psycopg.errors.InsufficientPrivilege):
            self.rows("anon", "owner_live")
        with self.assertRaises(psycopg.errors.InsufficientPrivilege):
            self.rows("authenticated", "owner_live")

    def test_owner_app_sees_relay(self):
        self.assertEqual(self.rows("demandcast_app", "owner_live"),
                         [(SLOT_BOTH, "gse"), (SLOT_RELAY_ONLY, "pipeworx")])

    def connect_as_app(self, dsn):
        conn = self.pg.connect(dsn)
        conn.execute("SET ROLE demandcast_app")
        return conn

    def selected(self, **kw):
        from src.live import dashboard_feed
        with mock.patch.object(dashboard_feed, "summarize", lambda sel, *a, **k: sel):
            return dashboard_feed.load_postgres(DSN, connect=self.connect_as_app, **kw)

    def test_public_app_hides_relay_even_where_gse_missing(self):
        from src.live.dashboard_feed import PUBLIC_CHANNELS
        sel = self.selected(channels=PUBLIC_CHANNELS, view="public")
        self.assertEqual(sorted(sel), [SLOT_BOTH])
        self.assertEqual(sel[SLOT_BOTH]["channel"], "gse")

    def test_owner_gate_reads_owner_live(self):
        sel = self.selected(channels=None, view="owner")
        self.assertEqual(sel[SLOT_RELAY_ONLY]["channel"], "pipeworx")


@unittest.skipUnless(DSN, "DEMANDCAST_TEST_PG_DSN not set")
class Db006NotApplied(PublicLiveGseOnly):
    """Code deployed before db/006: the owner gate falls back to public_live instead of failing."""
    files = ("001_schema.sql", "002_supabase.sql", "003_ops.sql")

    def test_owner_gate_reads_owner_live(self):
        sel = self.selected(channels=None, view="owner")          # owner_live missing: no error
        self.assertIn(SLOT_BOTH, sel)

    def test_anon_sees_only_gse(self):
        self.assertEqual(self.rows("anon", "public_live"), [(SLOT_BOTH, "gse")])   # canonical 001 filter

    def test_owner_app_sees_relay(self):
        import psycopg
        with self.assertRaises(psycopg.errors.UndefinedTable):
            self.rows("demandcast_app", "owner_live")


# The public_live definition deployed from main before this PR (unfiltered): a fixture of the
# starting state, so the migration is tested against it rather than against the new 001.
PRE_006_PUBLIC_LIVE = """
CREATE OR REPLACE VIEW demandcast.public_live AS
  SELECT l.kind, l.key, l.channel, l.content, l.received_utc, l.source_last_modified_utc FROM demandcast.live_current l
  JOIN demandcast.datasets d ON d.name = CASE l.kind WHEN 'actual' THEN 'live_gse' ELSE 'gse_day_ahead' END WHERE d.published
"""


@unittest.skipUnless(DSN, "DEMANDCAST_TEST_PG_DSN not set")
class MigrationFromDeployedState(PublicLiveGseOnly):
    """Existing database: 001-002 as deployed (unfiltered public_live), then db/006."""
    files = ("001_schema.sql", "002_supabase.sql")

    def setUp(self):
        super().setUp()
        conn = self.pg.connect(DSN)
        conn.execute(PRE_006_PUBLIC_LIVE)
        conn.commit()
        conn.close()

    def apply_006(self):
        conn = self.pg.connect(DSN)
        self.pg.apply_schema(conn, [self.pg.ROOT / "db/006_public_live_gse_only.sql"])
        conn.close()

    def test_anon_sees_only_gse(self):
        # before 006: the relay-only slot is exposed to anon (the risk this PR closes)
        self.assertIn((SLOT_RELAY_ONLY, "pipeworx"), self.rows("anon", "public_live"))
        self.apply_006()
        self.assertEqual(self.rows("anon", "public_live"), [(SLOT_BOTH, "gse")])

    def test_owner_app_sees_relay(self):
        self.apply_006()
        self.assertEqual(self.rows("demandcast_app", "owner_live"),
                         [(SLOT_BOTH, "gse"), (SLOT_RELAY_ONLY, "pipeworx")])

    def test_public_app_hides_relay_even_where_gse_missing(self):
        self.apply_006()
        super().test_public_app_hides_relay_even_where_gse_missing()

    def test_owner_gate_reads_owner_live(self):
        self.apply_006()
        super().test_owner_gate_reads_owner_live()

    def test_without_003_to_005(self):
        self.apply_006()                                         # 003-005 never applied: no dependency
        conn = self.pg.connect(DSN)
        try:
            self.assertIsNone(conn.execute("SELECT to_regclass('demandcast.scoring_live')").fetchone()[0])
        finally:
            conn.close()


class FallbackScope(unittest.TestCase):
    """_rows falls back only when demandcast.owner_live itself is missing."""
    def err(self, message):
        e = Exception(message)
        e.sqlstate = "42P01"
        e.diag = mock.Mock(message_primary=message)
        return e

    def conn(self, first_error):
        c = mock.MagicMock()
        c.execute.side_effect = [first_error, mock.Mock(fetchall=lambda: ["public-row"])]
        return c

    def test_missing_owner_live_falls_back(self):
        from src.live.dashboard_feed import _rows
        c = self.conn(self.err('relation "demandcast.owner_live" does not exist'))
        self.assertEqual(_rows(c, "owner", "SELECT * FROM {rel}"), ["public-row"])

    def test_other_missing_relation_reraises(self):
        from src.live.dashboard_feed import _rows
        for msg in ('relation "demandcast.live_current" does not exist', 'relation "owner_live" does not exist'):
            with self.assertRaises(Exception):
                _rows(self.conn(self.err(msg)), "owner", "SELECT * FROM {rel}")

    def test_public_view_never_falls_back(self):
        from src.live.dashboard_feed import _rows
        with self.assertRaises(Exception):
            _rows(self.conn(self.err('relation "demandcast.owner_live" does not exist')), "public", "SELECT * FROM {rel}")


if __name__ == "__main__":
    unittest.main()
