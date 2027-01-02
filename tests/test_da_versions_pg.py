"""Day-Ahead versions: every batch kept; fallback / preliminary / final roles (PostgreSQL, synthetic)."""
import os
import unittest
from datetime import datetime, timedelta, timezone

from src import score_live

DSN = os.environ.get("DEMANDCAST_TEST_PG_DSN")
UTC = timezone.utc


@unittest.skipUnless(DSN, "DEMANDCAST_TEST_PG_DSN not set")
class Versions(unittest.TestCase):
    def setUp(self):
        import psycopg
        self.c = psycopg.connect(DSN, autocommit=True)
        self.c.execute("DROP SCHEMA IF EXISTS dav CASCADE")
        self.c.execute("CREATE SCHEMA dav")
        self.c.execute("CREATE TABLE dav.issued (model text, model_version text, target text, issued_at timestamptz,"
                       " run_id text, value numeric, input_cutoff text, weather_vintage text, horizon text, timing text)")

    def tearDown(self):
        self.c.execute("DROP SCHEMA IF EXISTS dav CASCADE")
        self.c.close()

    def add(self, model, issued_local_hour, minute=0, day="2026-10-20", target_day="2026-10-21"):
        at = datetime.fromisoformat(day).replace(hour=issued_local_hour, minute=minute, tzinfo=UTC) - timedelta(hours=4)
        run = f"{model}-{issued_local_hour}-{minute}"
        for h in (1, 24):
            self.c.execute("INSERT INTO dav.issued VALUES (%s,%s,%s,%s,%s,%s,%s,'none','day_ahead','forecast')",
                           (model, f"v/{issued_local_hour}", f"{target_day}/{h}", at, run, 100 + issued_local_hour,
                            f"{day}/{issued_local_hour}"))

    def roles(self):
        q = score_live.VERSIONS.replace("demandcast.issued", "dav.issued")
        return sorted((r[0], r[2], r[3].astimezone(UTC).hour + 4, r[8]) for r in self.c.execute(q).fetchall())

    def test_roles_and_late_excluded(self):
        self.add("m", 8)
        self.add("m", 12)
        self.add("m", 16, 55)
        self.add("m", 17, 1)                       # after D-1 17:00: never a version
        self.add("solo", 15)
        got = self.roles()
        self.assertEqual([g for g in got if g[0] == "m" and g[1].endswith("/1")],
                         [("m", "2026-10-21/1", 8, "fallback"), ("m", "2026-10-21/1", 12, "preliminary"),
                          ("m", "2026-10-21/1", 16, "final")])
        self.assertEqual([g[3] for g in got if g[0] == "solo"], ["final", "final"])

    def test_final_selection_picks_latest_per_target(self):
        self.add("m", 8)
        self.add("m", 16, 59)
        q = score_live.ISSUED.replace("demandcast.issued", "dav.issued")
        rows = self.c.execute(q, ("final",)).fetchall()
        self.assertEqual({float(r[5]) for r in rows}, {116.0})
        rows = self.c.execute(q, ("fallback",)).fetchall()
        self.assertEqual({float(r[5]) for r in rows}, {108.0})

    def test_four_or_more_versions_give_one_row_per_role_and_target(self):
        for h in (8, 10, 12, 14, 16):
            self.add("m", h)
        q = score_live.ISSUED.replace("demandcast.issued", "dav.issued")
        for role, value in (("final", 116.0), ("preliminary", 114.0), ("fallback", 108.0)):
            rows = self.c.execute(q, (role,)).fetchall()
            self.assertEqual(sorted(r[2] for r in rows), ["2026-10-21/1", "2026-10-21/24"], role)   # no duplicate hours
            self.assertEqual({float(r[5]) for r in rows}, {value}, role)
        self.assertEqual(len(self.c.execute(score_live.VERSIONS.replace("demandcast.issued", "dav.issued")
                                            .replace("split_part(target,'/',1) <= (CURRENT_TIMESTAMP AT TIME ZONE 'Asia/Tbilisi')::date::text", "true")).fetchall()), 10)

    def test_sole_version_is_both_final_and_fallback(self):
        self.add("solo", 15)
        self.add("m", 8)
        self.add("m", 12)
        self.add("m", 16)
        q = score_live.ISSUED.replace("demandcast.issued", "dav.issued")
        picked = {role: sorted((r[0], float(r[5])) for r in self.c.execute(q, (role,)).fetchall())
                  for role in score_live.ROLES}
        self.assertEqual(picked["final"], [("m", 116.0)] * 2 + [("solo", 115.0)] * 2)
        self.assertEqual(picked["fallback"], [("m", 108.0)] * 2 + [("solo", 115.0)] * 2)
        self.assertEqual(picked["preliminary"], [("m", 112.0)] * 2)        # total 3: the middle one
        for role, rows in picked.items():                  # one version per model and target
            self.assertEqual(len(rows), len({(r[0], i) for i, r in enumerate(rows)}))

    def test_unknown_role_rejected(self):
        with self.assertRaises(ValueError):
            score_live.score(None, role="best")
