"""db/009 + src/forecast/provenance.py: provenance cannot be omitted, forged, changed, or built from
inputs received after the cutoff. Synthetic data only; needs DEMANDCAST_TEST_PG_DSN."""
import datetime as dt
import hashlib
import json
import os
import unittest
from pathlib import Path

from src import pgstore
from src.forecast import provenance

ROOT = Path(__file__).resolve().parents[1]
DSN = os.environ.get("DEMANDCAST_TEST_PG_DSN")
UTC = dt.timezone.utc
CODE = ["src/forecast/provenance.py"]
CONFIG = {"baseline": "live_week_ratio", "recent": 3}


class Offline(unittest.TestCase):
    def test_snapshot_text_is_fixed(self):
        r = [("actual", "2027-01-01T00:03", {}, "a" * 64, dt.datetime(2027, 1, 1, 0, 4, tzinfo=UTC))]
        want = hashlib.sha256(f"actual|2027-01-01T00:03|{'a' * 64}|2027-01-01T00:04:00.000000Z".encode()).hexdigest()
        self.assertEqual(provenance.snapshot_sha256(r), want)

    def test_naive_cutoff_and_unpaired_weather_refused(self):
        with self.assertRaises(ValueError):
            provenance.read_snapshot(None, "a", "b", dt.datetime(2027, 1, 1))
        with self.assertRaises(ValueError):
            provenance.issue(None, model="m", model_version="v", horizon="rolling24", input_cutoff="x", values=[],
                             load={}, config={}, code_paths=CODE, weather_digests=["a" * 64])

    def test_migration_does_not_redefine_issue_forecast(self):
        sql = (ROOT / "db/009_issue_provenance.sql").read_text()
        self.assertNotIn("FUNCTION issue_forecast(", sql)          # 008 and 009 apply in either order


@unittest.skipUnless(DSN, "DEMANDCAST_TEST_PG_DSN not set")
class Database(unittest.TestCase):
    def setUp(self):
        import psycopg
        self.psycopg = psycopg
        c = pgstore.connect(DSN)
        c.execute("DROP SCHEMA IF EXISTS demandcast CASCADE")
        if not c.execute("SELECT 1 FROM pg_roles WHERE rolname = 'anon'").fetchone():
            c.execute("CREATE ROLE anon NOLOGIN")
        c.commit()
        files = ["001_schema.sql", "002_supabase.sql", "003_ops.sql"]
        files += [f for f in ("007_ecmwf_vintages.sql", "008_da_decision_1700.sql") if (ROOT / "db" / f).exists()]
        pgstore.apply_schema(c, [ROOT / "db" / f for f in files + ["009_issue_provenance.sql"]])
        self.real_007 = (ROOT / "db/007_ecmwf_vintages.sql").exists()
        self.now = c.execute("SELECT clock_timestamp()").fetchone()[0].astimezone(UTC)
        self.admin = c
        local = self.now + dt.timedelta(hours=4)
        self.day = str(local.date() - dt.timedelta(days=1))
        for m in range(0, 60, 3):                                   # 20 slots received 2 h ago
            self.record(f"{self.day}T10:{m:02d}", self.now - dt.timedelta(hours=2), 1000 + m)
        self.record(f"{self.day}T11:00", self.now + dt.timedelta(hours=1), 9999)   # received "later"
        self.vintage("1" * 64, self.now - dt.timedelta(hours=3))
        self.vintage("2" * 64, self.now + dt.timedelta(minutes=30))          # received after any cutoff
        self.vintage("3" * 64, self.now - dt.timedelta(hours=3), uncertain=True)
        c.commit()

    def tearDown(self):
        self.admin.rollback()
        self.admin.close()

    def record(self, key, received, value):
        content = json.dumps([value])
        self.admin.execute("INSERT INTO demandcast.live_records (channel, kind, key, content, content_sha256, received_utc) "
                           "VALUES ('gse', 'actual', %s, %s::jsonb, %s, %s)",
                           (key, content, hashlib.sha256(content.encode()).hexdigest(), received))

    def vintage(self, digest, received, uncertain=False):
        if not self.real_007:        # on a branch without #69: a stand-in with only the columns 009 reads
            self.admin.execute("CREATE TABLE IF NOT EXISTS demandcast.ecmwf_vintages (digest text PRIMARY KEY, "
                               "received_utc timestamptz NOT NULL, issued_uncertain boolean NOT NULL)")
            self.admin.execute("INSERT INTO demandcast.ecmwf_vintages VALUES (%s, %s, %s)", (digest, received, uncertain))
            return
        self.admin.execute(
            "INSERT INTO demandcast.ecmwf_vintages (digest, model, issued_utc, issued_uncertain, received_utc, valid_tz, "
            "valid_first_utc, valid_last_utc, cities, variables, units, null_values, source_url, attribution, "
            "payload_sha256, payload) VALUES (%s, 'ecmwf_ifs025', %s, %s, %s, 'Asia/Tbilisi', %s, %s, '{Tbilisi}', "
            "'{temperature_2m}', '{}'::jsonb, 0, 'synthetic', 'synthetic', %s, '[]'::jsonb)",
            (digest, received - dt.timedelta(hours=7), uncertain, received, received, received, digest))

    def ingest(self):
        c = pgstore.connect(DSN)
        c.execute("SET ROLE demandcast_ingest")
        c.commit()
        return c

    def request(self, conn, cutoff=None, sha=None, weather=(), weather_cutoff=None):
        cutoff = cutoff or self.now - dt.timedelta(hours=1)
        _, real = provenance.read_snapshot(conn, f"{self.day}T00:00", f"{self.day}T24:00", cutoff)
        cut, grid = pgstore.grid("rolling24", self.now)
        values = [{"target": t, "timing": k, "value": 1000.5 + i} for i, (t, k) in enumerate(grid)]
        return dict(model="wx_candidate", model_version="r1", horizon="rolling24", input_cutoff=cut, values=values,
                    load={"from_key": f"{self.day}T00:00", "to_key": f"{self.day}T24:00", "cutoff": cutoff,
                          "sha256": sha or real},
                    config=CONFIG, code_paths=CODE, weather_digests=list(weather), weather_cutoff=weather_cutoff)

    def refused(self, reason, **kw):
        c = self.ingest()
        try:
            with self.assertRaises(self.psycopg.Error) as ctx:
                provenance.issue(c, **self.request(c, **kw))
            self.assertIn(reason, str(ctx.exception))
        finally:
            c.close()
        self.assertEqual(self.counts(), (0, 0, 0))

    def counts(self):
        row = self.admin.execute("SELECT (SELECT count(*) FROM demandcast.forecast_batches), "
                                 "(SELECT count(*) FROM demandcast.forecast_values), "
                                 "(SELECT count(*) FROM demandcast.forecast_provenance)").fetchone()
        self.admin.rollback()
        return tuple(row)

    def test_refusal_after_the_batch_is_written_is_atomic(self):
        """A failure inside issue_forecast_provenanced AFTER issue_forecast() stored the batch (here:
        a provenance insert forced to fail) leaves no batch, values or provenance; the caller's
        connection is rolled back and can issue again."""
        self.admin.execute("CREATE FUNCTION demandcast.fail_once() RETURNS trigger LANGUAGE plpgsql AS "
                           "$$ BEGIN RAISE EXCEPTION 'forced provenance failure'; END $$")
        self.admin.execute("CREATE TRIGGER fail_once BEFORE INSERT ON demandcast.forecast_provenance "
                           "FOR EACH ROW EXECUTE FUNCTION demandcast.fail_once()")
        self.admin.commit()
        c = self.ingest()
        try:
            with self.assertRaises(self.psycopg.Error) as ctx:
                provenance.issue(c, **self.request(c))
            self.assertIn("forced provenance failure", str(ctx.exception))
            self.assertEqual(self.counts(), (0, 0, 0))
            self.admin.execute("DROP TRIGGER fail_once ON demandcast.forecast_provenance")
            self.admin.commit()
            provenance.issue(c, **self.request(c))                 # same connection, after the refusal
        finally:
            c.close()
        self.assertEqual(self.counts(), (1, 24, 1))

    def test_wrong_provenance_on_an_open_read_transaction_rolls_back_cleanly(self):
        c = self.ingest()
        try:
            req = self.request(c)                                  # leaves a read transaction open
            req["load"] = dict(req["load"], sha256="f" * 64)
            with self.assertRaises(self.psycopg.Error):
                provenance.issue(c, **req)
            self.assertEqual(c.info.transaction_status, self.psycopg.pq.TransactionStatus.IDLE)
        finally:
            c.close()
        self.assertEqual(self.counts(), (0, 0, 0))

    def test_binds_snapshot_weather_config_code_and_output(self):
        c = self.ingest()
        try:
            rid = provenance.issue(c, **self.request(c, weather=["1" * 64], weather_cutoff=self.now - dt.timedelta(hours=1)))
            row = c.execute("SELECT load_rows, load_sha256, weather_digests, config_sha256, code_sha256, output_verified, "
                            "weather_vintage, issued_at, load_cutoff_utc FROM demandcast.issued_with_provenance "
                            "WHERE run_id = %s", (rid,)).fetchone()
        finally:
            c.close()
        rows, sha, digests, cfg, code, verified, wv, issued, lc = row
        self.assertEqual(rows, 20)                                  # the late-received record is excluded
        self.assertEqual(digests, ["1" * 64])
        self.assertEqual(code, provenance.code_sha256(CODE))
        self.assertTrue(verified)
        self.assertEqual(wv, "ecmwf:" + hashlib.sha256(("1" * 64).encode()).hexdigest())
        self.assertLessEqual(lc, issued)

    def test_code_identity_is_caller_declared_not_attested(self):
        c = self.ingest()
        try:
            req = self.request(c)
            req["code_paths"] = ["src/pgstore.py"]               # declare code that did NOT produce the values
            rid = provenance.issue(c, **req)
            rows = provenance.research_batches(c)
        finally:
            c.close()
        (row,) = rows
        self.assertEqual(str(row["run_id"]), str(rid))
        self.assertTrue(row["output_verified"])                  # the stored output is intact ...
        self.assertEqual(row["code_attestation"], "caller_declared")
        self.assertIs(row["execution_attested"], False)          # ... which says nothing about what ran
        self.assertEqual(row["code_sha256"], provenance.code_sha256(["src/pgstore.py"]))
        for sql in ("UPDATE demandcast.forecast_provenance SET code_attestation = 'attested'",
                    "INSERT INTO demandcast.forecast_provenance (run_id, code_attestation) VALUES (gen_random_uuid(), 'attested')"):
            with self.assertRaises(self.psycopg.Error):         # cannot be upgraded, even by the owner
                self.admin.execute(sql)
            self.admin.rollback()
        self.assertIn("execution_attested", provenance.RESEARCH_BATCHES)

    def test_omitted_or_partial_provenance_refused(self):
        c = self.ingest()
        try:
            req = self.request(c)
            for drop in (None, "load", "weather", "config", "code_sha256"):
                payload = {"model": "m", "model_version": "v", "horizon": "rolling24", "input_cutoff": req["input_cutoff"],
                           "weather_vintage": "none", "values": req["values"], "payload_sha256": "a" * 64}
                if drop is not None:
                    prov = {"load": {}, "weather": {"digests": []}, "config": {}, "code_sha256": "a" * 64, "code_ref": None}
                    prov.pop(drop)
                    payload["provenance"] = prov
                with self.assertRaises(self.psycopg.Error) as ctx:
                    c.execute("SELECT demandcast.issue_forecast_provenanced(%s::jsonb)", (json.dumps(payload),))
                self.assertIn("provenance_", str(ctx.exception))
                c.rollback()
        finally:
            c.close()

    def test_forged_or_late_inputs_refused(self):
        self.refused("load_snapshot_mismatch", sha="f" * 64)
        self.refused("load_cutoff_after_issue", cutoff=self.now + dt.timedelta(hours=2))
        self.refused("weather_received_after_cutoff", weather=["2" * 64], weather_cutoff=self.now - dt.timedelta(minutes=1))
        self.refused("weather_cutoff_after_issue", weather=["1" * 64], weather_cutoff=self.now + dt.timedelta(hours=2))
        self.refused("weather_vintage_unknown", weather=["4" * 64], weather_cutoff=self.now - dt.timedelta(hours=1))
        self.refused("weather_vintage_uncertain", weather=["3" * 64], weather_cutoff=self.now - dt.timedelta(hours=1))

    def test_empty_snapshot_refused(self):
        c = self.ingest()
        try:
            req = self.request(c)
            req["load"] = dict(req["load"], from_key="1999-01-01T00:00", to_key="1999-01-02T00:00",
                               sha256=hashlib.sha256(b"").hexdigest())
            with self.assertRaises(self.psycopg.Error) as ctx:
                provenance.issue(c, **req)
            self.assertIn("load_snapshot_empty", str(ctx.exception))
        finally:
            c.close()

    def test_immutable_and_role_bound(self):
        c = self.ingest()
        rid = provenance.issue(c, **self.request(c))
        c.rollback()                                                # a later rollback cannot undo an issue
        self.assertEqual(self.admin.execute("SELECT count(*) FROM demandcast.forecast_provenance").fetchone()[0], 1)
        self.admin.rollback()
        for sql in ("UPDATE demandcast.forecast_provenance SET load_rows = 1",
                    "DELETE FROM demandcast.forecast_provenance",
                    "INSERT INTO demandcast.forecast_provenance SELECT * FROM demandcast.forecast_provenance"):
            with self.assertRaises(self.psycopg.Error):
                c.execute(sql)
            c.rollback()
        c.close()
        for sql in ("UPDATE demandcast.forecast_provenance SET load_rows = 1",          # even the owner
                    "DELETE FROM demandcast.forecast_provenance", "TRUNCATE demandcast.forecast_provenance"):
            with self.assertRaises(self.psycopg.Error):
                self.admin.execute(sql)
            self.admin.rollback()
        for role in ("anon", "demandcast_reader"):
            r = pgstore.connect(DSN)
            r.execute(f"SET ROLE {role}")
            with self.assertRaises(self.psycopg.errors.InsufficientPrivilege):
                r.execute("SELECT 1 FROM demandcast.forecast_provenance").fetchall()
            r.close()
        app = pgstore.connect(DSN)
        app.execute("SET ROLE demandcast_app")
        self.assertEqual(app.execute("SELECT count(*) FROM demandcast.issued_with_provenance WHERE output_verified").fetchone()[0], 1)
        with self.assertRaises(self.psycopg.errors.InsufficientPrivilege):
            app.execute("SELECT demandcast.issue_forecast_provenanced('{}'::jsonb)")
        app.close()
        self.assertEqual(str(rid), str(self.admin.execute("SELECT run_id FROM demandcast.forecast_provenance").fetchone()[0]))

    def test_plain_issue_has_no_provenance_and_migration_is_idempotent(self):
        c = self.ingest()
        cut, grid = pgstore.grid("rolling24", self.now)
        pgstore.issue_forecast(c, "wx_candidate", "r1", "rolling24", cut,
                               [{"target": t, "timing": k, "value": 1.0} for t, k in grid])
        self.assertEqual(c.execute("SELECT count(*) FROM demandcast.issued_with_provenance").fetchone()[0], 0)
        c.close()
        pgstore.apply_schema(self.admin, [ROOT / "db/009_issue_provenance.sql"])


if __name__ == "__main__":
    unittest.main()
