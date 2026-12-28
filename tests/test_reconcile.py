"""Issue #35 on synthetic data: provisional per convention, finals supersede, no leakage."""
import os
import unittest
from datetime import datetime, timedelta, timezone

from src import pgstore, reconcile as rc
from src.live import TBILISI

SLOT = timedelta(minutes=3)
DSN = os.environ.get("DEMANDCAST_TEST_PG_DSN")


def recs(day="2026-12-20", value=lambda t: 1000.0 + t.hour, delay=timedelta(minutes=2), quality=lambda t: "ACT"):
    t0 = datetime.fromisoformat(day)
    out, t = [], t0
    while t <= t0 + timedelta(days=1):
        out.append(("actual", t.strftime("%Y-%m-%dT%H:%M"), (t + delay).replace(tzinfo=TBILISI), [value(t)], [quality(t)]))
        t += SLOT
    return out


NOW = datetime(2026, 12, 22, tzinfo=timezone.utc)


class Reconcile(unittest.TestCase):
    def test_conventions_group_slots_differently(self):
        end = rc.provisional(recs(), ["2026-12-20"], NOW, "end")
        start = rc.provisional(recs(), ["2026-12-20"], NOW, "start")
        self.assertEqual(len(start), 24)
        self.assertEqual(len(end), 24)
        self.assertEqual(start["2026-12-20", 1]["value"], 1000.0)          # 00:00..00:57, all hour 0
        self.assertAlmostEqual(end["2026-12-20", 1]["value"], 1000.05)    # 00:03..01:00: one slot of hour 1
        self.assertEqual(start["2026-12-20", 1]["quality"], {"ACT": 20})
        self.assertTrue(start["2026-12-20", 1]["qualified"])

    def test_incomplete_hour_and_late_receipt(self):
        r = [x for x in recs() if x[1] != "2026-12-20T05:30"]
        self.assertNotIn(("2026-12-20", 6), rc.provisional(r, ["2026-12-20"], NOW, "start"))
        as_of = datetime(2026, 12, 20, 8, tzinfo=TBILISI)
        p = rc.provisional(recs(), ["2026-12-20"], as_of, "start")
        self.assertEqual(max(h for _, h in p), 8)   # 07:00-07:57, last slot received 07:59; nothing after as_of

    def test_revised_slot_changes_digest_not_history(self):
        a = rc.provisional(recs(), ["2026-12-20"], NOW, "start")
        r = recs() + [("actual", "2026-12-20T03:00", datetime(2026, 12, 21, tzinfo=TBILISI), [5000.0], ["ACT"])]
        b = rc.provisional(r, ["2026-12-20"], NOW, "start")
        self.assertNotEqual(a["2026-12-20", 4]["digest"], b["2026-12-20", 4]["digest"])
        self.assertEqual(a["2026-12-20", 5], b["2026-12-20", 5])

    def test_mixed_quality_is_stored_but_unqualified_and_revision_of_code_counts(self):
        p = rc.provisional(recs(quality=lambda t: "SUB" if t.strftime("%H:%M") == "02:30" else "ACT"),
                           ["2026-12-20"], NOW, "start")
        self.assertEqual(p["2026-12-20", 3]["quality"], {"ACT": 19, "SUB": 1})
        self.assertFalse(p["2026-12-20", 3]["qualified"])
        self.assertTrue(p["2026-12-20", 4]["qualified"])
        same_value = recs() + [("actual", "2026-12-20T03:00", datetime(2026, 12, 21, tzinfo=TBILISI), [1003.0], ["INV"])]
        q = rc.provisional(same_value, ["2026-12-20"], NOW, "start")
        a = rc.provisional(recs(), ["2026-12-20"], NOW, "start")
        self.assertEqual(q["2026-12-20", 4]["value"], a["2026-12-20", 4]["value"])
        self.assertNotEqual(q["2026-12-20", 4]["digest"], a["2026-12-20", 4]["digest"])   # code-only revision
        self.assertFalse(q["2026-12-20", 4]["qualified"])
        self.assertEqual(rc.canonical({}, q)["2026-12-20", 4][1], "provisional_unqualified")

    def test_final_supersedes_and_overlap(self):
        p = rc.provisional(recs(), ["2026-12-20"], NOW, "start")
        finals = {("2026-12-20", h): 1000.0 + h - 1 for h in range(1, 13)}
        finals["2026-12-20", 12] = 1100.0
        self.assertEqual(rc.canonical(finals, p)["2026-12-20", 12][1], "provisional")   # not approved
        c = rc.canonical(finals, p, approved=True)
        self.assertEqual(c["2026-12-20", 12], (1100.0, "final"))
        self.assertEqual(c["2026-12-20", 13][1], "provisional")
        o = rc.overlap(finals, p)
        self.assertEqual((o["hours"], o["exact_equal"]), (12, 11))
        self.assertAlmostEqual(o["max_abs"], 89.0)
        text = rc.report(finals, {"end": {}, "start": p})
        self.assertIn("| end | 0 |", text)
        self.assertIn("provisional-only 12", text)
        self.assertNotIn("wherever", text)
        self.assertIn("PROVISIONAL rule", text)

    def test_qualified_and_unqualified_overlap_are_separate(self):
        p = rc.provisional(recs(quality=lambda t: "SUB" if t.hour < 3 else "ACT"), ["2026-12-20"], NOW, "start")
        finals = {("2026-12-20", h): 1000.0 + h - 1 for h in range(1, 7)}
        finals["2026-12-20", 1] = 900.0                     # unqualified hour with a large difference
        q, u = rc.overlap(finals, p, True), rc.overlap(finals, p, False)
        self.assertEqual((q["hours"], q["exact_equal"], q["mae"]), (3, 3, 0.0))
        self.assertEqual((u["hours"], u["exact_equal"]), (3, 2))
        self.assertEqual(rc.overlap(finals, p)["hours"], 6)
        text = rc.report(finals, {"end": {}, "start": p})
        primary = text.split("Secondary")[0]
        self.assertIn("| start | 3 | 1 | +0.000 | 0.000 |", primary)       # the 100 MW gap is not primary evidence
        self.assertIn("qualified 21, unqualified 3", text)


@unittest.skipUnless(DSN, "DEMANDCAST_TEST_PG_DSN not set")
class Store(unittest.TestCase):
    def setUp(self):
        self.admin = pgstore.connect(DSN)
        self.addCleanup(self.admin.close)
        self.admin.execute("DROP SCHEMA IF EXISTS demandcast CASCADE")
        self.admin.commit()
        pgstore.apply_schema(self.admin, [pgstore.ROOT / "db" / n for n in
                                          ("001_schema.sql", "002_supabase.sql", "003_ops.sql", "004_provisional.sql")])

    def role(self, name):
        conn = pgstore.connect(DSN)
        self.addCleanup(conn.close)
        conn.execute("SET ROLE " + name)
        conn.commit()
        return conn

    def test_final_never_displaced_and_app_cannot_read_canonical(self):
        writer = self.role("demandcast_writer")
        p = rc.provisional(recs(), ["2026-12-20"], NOW, "start")
        self.assertEqual(rc.store(writer, p, "start"), 24)
        self.assertEqual(rc.store(writer, p, "start"), 0)                 # duplicate import: no-op
        writer.commit()
        pgstore.register_dataset(self.admin, "historical", "synthetic")
        header = "source_date,source_hour,source_value,workbook_sha256\n"
        text = header + "".join(f"2026-12-20,{h},{2000 + h},{'b' * 64}\n" for h in range(1, 4))
        pgstore.import_archive(self.admin, text, "historical")
        self.admin.commit()
        self.admin.commit()
        later = rc.provisional(recs(value=lambda t: 3000.0), ["2026-12-20"], NOW, "start")
        rc.store(writer, later, "start")
        writer.commit()
        q = ("SELECT hour_label, value, status FROM demandcast.canonical_hourly "
             "WHERE convention=%s AND hour_label <= 4 ORDER BY 1")
        # mismatch case: finals 2001.. vs provisional 3000; no approved mapping -> finals NOT applied
        for conv in ("start", "end"):
            rows = self.admin.execute(q, (conv,)).fetchall()
            self.assertTrue(all(s != "final" for _, _, s in rows), conv)
        cand = self.admin.execute("SELECT count(*) FROM demandcast.reconcile_candidates WHERE final_value IS NOT NULL "
                                  "AND convention='start'").fetchone()[0]
        self.assertEqual(cand, 3)
        self.admin.execute("INSERT INTO demandcast.final_mappings(convention,match_rule,approved_by,approved_on) "
                           "VALUES('start','synthetic test rule','owner-test','2026-12-26')")
        rows = self.admin.execute(q, ("start",)).fetchall()
        self.assertEqual([(h, float(v), s) for h, v, s in rows],
                         [(1, 2001, "final"), (2, 2002, "final"), (3, 2003, "final"), (4, 3000, "provisional")])
        self.assertTrue(all(s != "final" for _, _, s in self.admin.execute(q, ("end",)).fetchall()))
        app = self.role("demandcast_app")
        self.assertEqual(app.execute("SELECT count(*) FROM demandcast.provisional_current").fetchone()[0], 24)
        with self.assertRaises(Exception):
            app.execute("SELECT 1 FROM demandcast.canonical_hourly")
        app.rollback()
        with self.assertRaises(Exception):
            app.execute("SELECT 1 FROM demandcast.reconcile_candidates")


if __name__ == "__main__":
    unittest.main()
