"""Issue #35 sync/monitor on synthetic records: overlap re-derivation, revisions, idempotency,
concurrency (advisory lock) and missing/freshness reporting."""
import os
import unittest
from datetime import datetime, timedelta, timezone
from unittest.mock import patch

from src import pgstore, provisional_sync as ps
from tests.test_reconcile import recs

DSN = os.environ.get("DEMANDCAST_TEST_PG_DSN")
NOW = datetime(2026, 12, 21, 1, 30, tzinfo=timezone.utc)        # 05:30 Tbilisi on 12-21


class Monitor(unittest.TestCase):
    def test_missing_hours_and_freshness(self):
        r = [x for x in recs() if x[1] not in ("2026-12-20T10:00", "2026-12-20T10:03")]
        m = ps.monitor(r, ["2026-12-20", "2026-12-21"], NOW)["start"]
        self.assertIn(("2026-12-20", 11, 2), m["missing"])
        self.assertEqual(m["complete"], 23)
        self.assertTrue(m["stale"])                                  # nothing after 12-21 00:00 local
        self.assertIn("2026-12-20 h11: 2 of 20 slots missing", ps.text({"start": m}))
        fresh = ps.monitor(recs(), ["2026-12-20"], datetime(2026, 12, 20, 21, tzinfo=timezone.utc))["start"]
        self.assertFalse(fresh["stale"])

    def test_window_includes_lookback(self):
        self.assertEqual(ps.window(NOW, 2), ["2026-12-19", "2026-12-20", "2026-12-21"])


@unittest.skipUnless(DSN, "DEMANDCAST_TEST_PG_DSN not set")
class Sync(unittest.TestCase):
    def setUp(self):
        self.admin = pgstore.connect(DSN)
        self.addCleanup(self.admin.close)
        self.admin.execute("DROP SCHEMA IF EXISTS demandcast CASCADE")
        self.admin.commit()
        pgstore.apply_schema(self.admin, [pgstore.ROOT / "db" / n for n in
                                          ("001_schema.sql", "002_supabase.sql", "003_ops.sql", "004_provisional.sql")])

    def writer(self):
        conn = pgstore.connect(DSN)
        self.addCleanup(conn.close)
        conn.execute("SET ROLE demandcast_writer")
        conn.commit()
        return conn

    def count(self):
        return self.admin.execute("SELECT count(*) FROM demandcast.provisional_hourly").fetchone()[0]

    def test_rerun_is_noop_and_revision_adds_a_row(self):
        w = self.writer()
        with patch.object(ps, "fetch", return_value=recs()):
            new, _ = ps.sync(w, NOW, 1)
            self.assertEqual(new, {"end": 24, "start": 24})
            again, _ = ps.sync(w, NOW, 1)
        self.assertEqual(again, {"end": 0, "start": 0})
        revised = recs() + [("actual", "2026-12-20T03:00", datetime(2026, 12, 21, tzinfo=timezone.utc), [1003.0], ["SUB"])]
        with patch.object(ps, "fetch", return_value=revised):
            new, _ = ps.sync(w, NOW, 1)
        self.assertEqual(new, {"end": 1, "start": 1})               # code-only revision of one slot
        self.assertEqual(self.count(), 50)
        cur = self.admin.execute("SELECT qualified FROM demandcast.provisional_current "
                                 "WHERE convention='start' AND hour_label=4").fetchone()[0]
        self.assertFalse(cur)

    def test_concurrent_runs_serialise_on_the_lock(self):
        holder, w = self.writer(), self.writer()
        holder.execute("BEGIN")
        holder.execute("SELECT pg_advisory_xact_lock(%s)", (ps.LOCK,))
        w.execute("SET lock_timeout = '300ms'")
        w.commit()
        with patch.object(ps, "fetch", return_value=recs()), self.assertRaises(Exception):
            ps.sync(w, NOW, 1)                                        # blocked while another run holds it
        holder.rollback()
        w.rollback()
        with patch.object(ps, "fetch", return_value=recs()):
            new, _ = ps.sync(w, NOW, 1)
        self.assertEqual(new["start"], 24)

    def test_final_values_are_never_read(self):
        w = self.writer()
        with patch.object(ps, "fetch", return_value=recs()):
            ps.sync(w, NOW, 1)
        with self.assertRaises(Exception):
            w.execute("SELECT 1 FROM demandcast.canonical_hourly")

class FailureSignalling(unittest.TestCase):
    """pg-sync.yml must not mask sync errors: exit 3 = stale data (warning), anything else fails."""
    def wf(self):
        from pathlib import Path
        return (Path(__file__).resolve().parents[1] / ".github/workflows/pg-sync.yml").read_text()

    def test_workflow_does_not_mask_errors(self):
        text = self.wf()
        step = text[text.index("- name: Provisional hours"):text.index("- name: Issue the live-data")]
        self.assertNotIn("|| echo", step)
        self.assertIn("vars.PROVISIONAL_SYNC_APPROVED == 'true'", step)        # gate unchanged
        self.assertIn('if [ "$rc" -eq 3 ]', step)
        self.assertIn('exit "$rc"', step)
        tail = text[text.index("- name: Fail the job if the provisional sync failed"):]
        self.assertIn("steps.provisional.outcome == 'failure'", tail)
        self.assertIn("exit 1", tail)

    def steps(self):
        text = self.wf()
        out = {}
        for block in text.split("      - name: ")[1:]:
            name, rest = block.split("\n", 1)
            cond = next((l.split("if:", 1)[1].strip() for l in rest.splitlines() if l.strip().startswith("if:")), "")
            out[name] = cond
        return out

    @staticmethod
    def runs(cond, outcome, dsn=True):
        """Evaluate the two conditions these steps use (env DSN, provisional outcome)."""
        ok = True
        if "env.DEMANDCAST_PG_DSN != ''" in cond:
            ok = ok and dsn
        if "steps.provisional.outcome != 'failure'" in cond:
            ok = ok and outcome != "failure"
        return ok

    def test_model_steps_blocked_after_sync_failure_only(self):
        models = {n: c for n, c in self.steps().items() if n.startswith("Issue the live")}
        self.assertEqual(len(models), 3)
        for name, cond in models.items():
            self.assertIn("steps.provisional.outcome != 'failure'", cond, name)
            self.assertFalse(self.runs(cond, "failure"), name)      # Python/DB error: no issue
            self.assertTrue(self.runs(cond, "skipped"), name)       # owner gate off
            self.assertTrue(self.runs(cond, "success"), name)       # ok, or exit 3 stale warning
        fail = self.steps()["Fail the job if the provisional sync failed"]
        self.assertEqual(fail, "always() && steps.provisional.outcome == 'failure'")

    def test_models_do_not_read_provisional_rows(self):
        """Why exit 3 (stale provisional hours) does not suppress the models: they never read them."""
        from pathlib import Path
        root = Path(__file__).resolve().parents[1]
        for mod in ("src/live_model.py", "src/live_xgb.py", "src/live_nowcast.py"):
            self.assertNotIn("provisional", (root / mod).read_text(), mod)

    def test_stale_exit_code_distinct_and_errors_raise(self):
        from unittest import mock
        from datetime import datetime, timezone
        from src import provisional_sync as ps
        self.assertEqual(ps.STALE_EXIT, 3)
        conn = mock.MagicMock()
        conn.__enter__.return_value = conn
        conn.execute.return_value.fetchone.return_value = (datetime(2026, 12, 31, tzinfo=timezone.utc),)
        stale = {c: {"stale": True, "complete": 0, "qualified": 0, "missing": [], "newest": None, "age_h": None}
                 for c in ("end",)}
        with mock.patch("src.pgstore.connect", return_value=conn), \
                mock.patch.object(ps, "sync", return_value=({}, stale)):
            self.assertEqual(ps.main(["sync"]), 3)
        with mock.patch("src.pgstore.connect", return_value=conn), \
                mock.patch.object(ps, "sync", side_effect=RuntimeError("db down")):
            with self.assertRaises(RuntimeError):                          # -> exit 1, step fails
                ps.main(["sync"])



if __name__ == "__main__":
    unittest.main()
