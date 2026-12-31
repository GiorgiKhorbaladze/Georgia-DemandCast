"""Issue #54: lightweight GSE actual collector (fake HTTP, synthetic payloads, no network)."""
import re
import sqlite3
import unittest
from datetime import datetime, timedelta, timezone
from pathlib import Path
from tempfile import TemporaryDirectory

from src.live import TBILISI, fastsync, slot_key
from src.pgstore import sync_sqlite
from tests.test_live import FakeHTTP

NOW = datetime(2026, 12, 29, 12, 40)            # Tbilisi, naive
LATEST = datetime(2026, 12, 29, 12, 36)


def slots(db):
    c = sqlite3.connect(db)
    try:
        return [k for (k,) in c.execute("SELECT key FROM records WHERE channel='gse' AND kind='actual' ORDER BY key")]
    finally:
        c.close()


class Window(unittest.TestCase):
    def test_incremental_from_checkpoint_with_overlap(self):
        moments, capped = fastsync.window("2026-12-29T12:21", LATEST)
        self.assertEqual(slot_key(moments[0]), "2026-12-29T12:09")     # 4 slots overlap
        self.assertEqual(slot_key(moments[-1]), "2026-12-29T12:36")
        self.assertEqual(len(moments), 10)
        self.assertFalse(capped)

    def test_large_gap_capped_and_flagged(self):
        moments, capped = fastsync.window("2026-12-29T04:00", LATEST)
        self.assertTrue(capped)
        self.assertEqual(len(moments), fastsync.MAX_SLOTS)
        self.assertEqual(slot_key(moments[0]), "2026-12-29T03:48")      # oldest first (#63): contiguous advance

    def test_first_run_last_hour_only(self):
        moments, _ = fastsync.window(None, LATEST)
        self.assertEqual(len(moments), fastsync.FIRST_RUN_SLOTS)


class Run(unittest.TestCase):
    def test_short_path_requests_runtime_and_no_other_channels(self):
        http = FakeHTTP(LATEST)
        with TemporaryDirectory() as d:
            db = str(Path(d) / "f.sqlite")
            r = fastsync.run("2026-12-29T12:21", db, http=http, now=NOW)
            self.assertEqual(r["latest_slot"], "2026-12-29T12:36")
            self.assertEqual(slots(db)[0], "2026-12-29T12:09")
            self.assertEqual(len(slots(db)), 10)
        # 2 existence probes (12:39 absent, 12:36 present) + 10 slot files
        self.assertEqual(r["requests"], 12)
        self.assertEqual(len(http.calls), 12)
        self.assertLess(r["seconds"], 5)
        self.assertFalse(any(re.search("pipeworx|FORECAST|translations|open-meteo", u) for u in http.calls))
        self.assertTrue(all("gse.com.ge" in u for u in http.calls))

    def test_repeat_run_is_idempotent(self):
        with TemporaryDirectory() as d:
            db = str(Path(d) / "f.sqlite")
            fastsync.run("2026-12-29T12:21", db, http=FakeHTTP(LATEST), now=NOW)
            first = slots(db)
            fastsync.run("2026-12-29T12:21", db, http=FakeHTTP(LATEST), now=NOW)
            self.assertEqual(slots(db), first)                           # no duplicate records

    def test_overlapping_revised_slot_is_refetched_and_versioned(self):
        target = "2026-12-29T12:30"

        class RevisedHTTP(FakeHTTP):
            def value(self, moment):
                value = super().value(moment)
                return value + 25 if slot_key(moment) == target else value

        with TemporaryDirectory() as d:
            db = str(Path(d) / "f.sqlite")
            fastsync.run("2026-12-29T12:21", db, http=FakeHTTP(LATEST), now=NOW)
            r = fastsync.run("2026-12-29T12:21", db, http=RevisedHTTP(LATEST), now=NOW)
            c = sqlite3.connect(db)
            try:
                versions = c.execute(
                    "SELECT count(*) FROM records WHERE channel='gse' AND kind='actual' AND key=?",
                    (target,),
                ).fetchone()[0]
            finally:
                c.close()
            self.assertEqual(versions, 2)
            self.assertEqual(r["stored"].get("revision"), 1)

    def test_missing_slot_reported_not_filled(self):
        with TemporaryDirectory() as d:
            db = str(Path(d) / "f.sqlite")
            r = fastsync.run("2026-12-29T12:21", db, http=FakeHTTP(LATEST, missing={"2026-12-29T12:30"}), now=NOW)
            self.assertIn("2026-12-29T12:30", r["failed"])
            self.assertNotIn("2026-12-29T12:30", slots(db))

    def test_gse_down(self):
        with TemporaryDirectory() as d:
            r = fastsync.run("2026-12-29T12:21", str(Path(d) / "f.sqlite"), http=FakeHTTP(LATEST, gse_up=False), now=NOW)
            self.assertIsNone(r["latest_slot"])
            self.assertIn("error", r)


class Append(unittest.TestCase):
    """The temporary store feeds the existing idempotent sync-live path."""
    def test_sync_sqlite_reused(self):
        import inspect
        self.assertIn("ON CONFLICT", inspect.getsource(sync_sqlite))


class Freshness(unittest.TestCase):
    def now(self, local):
        return local.replace(tzinfo=TBILISI).astimezone(timezone.utc)

    def test_within_limit(self):
        f = fastsync.freshness("2026-12-29T12:30", self.now(datetime(2026, 12, 29, 12, 40)), self.now(datetime(2026, 12, 29, 12, 45)))
        self.assertEqual(f["state"], "ok")
        self.assertEqual(f["source_lag_minutes"], 15.0)

    def test_over_limit_stale(self):
        f = fastsync.freshness("2026-12-29T12:24", self.now(datetime(2026, 12, 29, 12, 30)), self.now(datetime(2026, 12, 29, 12, 40)))
        self.assertEqual(f["state"], "stale")

    def test_missed_scheduled_runs_overdue(self):
        # the 2026-12-29 case: store to 05:48, last receipt 05:52, viewed at 12:40
        f = fastsync.freshness("2026-12-29T05:48", self.now(datetime(2026, 12, 29, 5, 52)), self.now(datetime(2026, 12, 29, 12, 40)))
        self.assertEqual(f["state"], "overdue")
        self.assertGreater(f["receipt_age_minutes"], fastsync.OVERDUE_MINUTES)

    def test_empty(self):
        self.assertEqual(fastsync.freshness(None, None)["state"], "empty")


class Separation(unittest.TestCase):
    ROOT = Path(__file__).resolve().parents[1]

    def test_module_imports_no_model_weather_or_pipeworx(self):
        src = (self.ROOT / "src/live/fastsync.py").read_text()
        imports = "\n".join(l for l in src.splitlines() if l.startswith(("import", "from")) or "    from " in l)
        for banned in ("pipeworx", "weather", "live_model", "live_xgb", "live_nowcast", "operations", "issue"):
            self.assertNotIn(banned, imports)

    def test_workflow_separate_schedule_and_steps(self):
        fast = (self.ROOT / ".github/workflows/gse-fast.yml").read_text()
        slow = (self.ROOT / ".github/workflows/pg-sync.yml").read_text()
        self.assertIn("cron: '5-59/15 * * * *'", fast)
        self.assertIn("group: gse-fast", fast)
        for banned in ("live_model", "live_xgb", "live_nowcast", "src.operations", "PIPEWORX", "PEPEWORK", "collect collect"):
            self.assertNotIn(banned, fast)
        self.assertIn("src.live.collect collect", slow)          # full recovery path kept
        self.assertIn("src.live_model", slow)                    # issuance stays in pg-sync


if __name__ == "__main__":
    unittest.main()


class Display(unittest.TestCase):
    def test_overdue_store_shows_error_not_silent(self):
        from unittest import mock
        import src.dashboard.simple as simple
        cp = ("2026-12-29T05:48", datetime(2026, 12, 29, 1, 52, tzinfo=timezone.utc))
        ctx = mock.Mock(ka=False, dsn="x")
        with mock.patch.object(simple, "cached_checkpoint", return_value=cp), \
             mock.patch.object(simple.st, "error") as err, mock.patch.object(simple.st, "caption") as cap:
            simple.store_freshness(ctx)
        self.assertTrue(err.called)
        self.assertIn("05:48", err.call_args[0][0])
        # only the separate collector-heartbeat line is a caption, never the stale archive status
        self.assertEqual([c[0][0] for c in cap.call_args_list],
                         ["Collector last successful cycle: not recorded (db/005 not applied)"])

    def test_heartbeat_shown_apart_from_slot_receipt(self):
        import src.dashboard.simple as simple
        ok = datetime(2026, 12, 30, 4, 50, tzinfo=timezone.utc)
        last = datetime(2026, 12, 30, 4, 55, tzinfo=timezone.utc)
        self.assertEqual(simple.collector_text(False, (ok, last)),
                         "Collector last successful cycle 08:50 · last recorded cycle 08:55")
        self.assertIn("-", simple.collector_text(False, (None, last)))
        self.assertEqual(simple.collector_text(False, ("error", "InsufficientPrivilege")),
                         "Collector status could not be read (InsufficientPrivilege)")

    def test_empty_store_still_shows_collector(self):
        from unittest import mock
        import src.dashboard.simple as simple
        ok = datetime(2026, 12, 30, 4, 50, tzinfo=timezone.utc)
        with mock.patch.object(simple, "cached_checkpoint", return_value=(None, None, 0, (ok, ok))), \
             mock.patch.object(simple.st, "caption") as cap:
            simple.store_freshness(mock.Mock(ka=False, dsn="x"))
        self.assertIn("08:50", cap.call_args[0][0])

    def test_heartbeat_error_kinds(self):
        from unittest import mock
        class E(Exception):
            def __init__(self, state): self.sqlstate = state
        for state, expected in (("42P01", None), ("42501", ("error", "E"))):
            conn = mock.Mock()
            conn.execute.side_effect = E(state)
            self.assertEqual(fastsync.heartbeat(conn), expected)


class Loop(unittest.TestCase):
    def test_cycles_until_deadline_and_isolates_failures(self):
        t = [0.0]
        calls = []

        def once(n):
            calls.append(n)
            t[0] += 5
            if n == 1:
                raise ConnectionError("db down")
            return {"latest_slot": f"slot{n}", "appended": 1}

        def sleep(s):
            t[0] += s

        reports = fastsync.loop(minutes=20, interval=300, workdir=".", once=once, sleep=sleep, clock=lambda: t[0])
        self.assertEqual(calls, [0, 1, 2, 3])                     # 0, 5, 10, 15 min; next would pass 20
        self.assertEqual(reports[1]["error"], "ConnectionError")  # no message (could hold details)
        self.assertEqual(reports[2]["latest_slot"], "slot2")      # next cycle runs clean

    def test_workflow_self_dispatch_and_guard(self):
        wf = (Separation.ROOT / ".github/workflows/gse-loop.yml").read_text()
        self.assertIn("actions/workflows/gse-loop.yml/dispatches", wf)
        self.assertIn("status=in_progress", wf)
        self.assertIn("actions: write", wf)
        self.assertIn("timeout-minutes: 330", wf)
        self.assertIn("--loop-minutes 295", wf)
        for banned in ("live_model", "live_xgb", "PIPEWORX", "PEPEWORK", "src.operations"):
            self.assertNotIn(banned, wf)


class LoopSerialization(unittest.TestCase):
    """Overlap race (PR #61 review): near-simultaneous cron/dispatch starts must not run two
    collectors. GitHub's workflow-level concurrency group is atomic; the API guard is not.
    Plain-text checks: CI has no YAML parser installed."""
    def text(self):
        return (Separation.ROOT / ".github/workflows/gse-loop.yml").read_text()

    def top_level(self, key):
        """Lines of a top-level YAML block (`key:` at column 0 up to the next column-0 key)."""
        lines, out, inside = self.text().splitlines(), [], False
        for line in lines:
            if line.startswith(f"{key}:"):
                inside = True
                continue
            if inside and line and not line[0].isspace() and not line.startswith("#"):
                break
            if inside and line.strip() and not line.lstrip().startswith("#"):
                out.append(line.strip())
        return out

    def test_workflow_level_group_never_cancels_active_run(self):
        self.assertEqual(self.top_level("concurrency"), ["group: gse-loop", "cancel-in-progress: false"])
        self.assertEqual(self.text().count("concurrency:"), 1)      # not (also) per job

    def test_group_is_static_so_every_trigger_shares_it(self):
        group = self.top_level("concurrency")[0]
        self.assertNotIn("${{", group)                              # no run_id/ref/event in the key
        on = self.top_level("on")
        self.assertIn("workflow_dispatch:", on)
        self.assertIn("schedule:", on)

    def test_self_dispatch_skipped_when_cancelled(self):
        t = self.text()
        step = t[t.index("- name: Start the next loop"):]
        self.assertIn("!cancelled()", step.splitlines()[1])


class Refill(unittest.TestCase):
    def test_known_holes_fetched_with_window(self):
        import tempfile, os
        from tests.test_live import FakeHTTP
        now = datetime(2026, 12, 29, 12, 40)
        with tempfile.TemporaryDirectory() as d:
            report = fastsync.run("2026-12-29T12:30", os.path.join(d, "s.sqlite"), http=FakeHTTP(now), now=now,
                                  missing=["2026-12-29T10:03", "2026-12-29T10:06"])
        self.assertEqual(report["holes_refetched"], 2)
        self.assertEqual(report["window"]["first"], "2026-12-29T10:03")


class HoleRotation(unittest.TestCase):
    def test_permanent_old_holes_do_not_starve_newer_ones(self):
        missing = [f"h{i:03d}" for i in range(100)]          # 100 holes, 40 per cycle
        seen = set()
        for n in range(3):
            batch = fastsync.hole_batch(missing, n)
            self.assertLessEqual(len(batch), fastsync.MAX_HOLE_SLOTS)
            seen |= set(batch)
        self.assertEqual(seen, set(missing))                 # every hole within ceil(100/40) cycles

    def test_small_list_unchanged(self):
        self.assertEqual(fastsync.hole_batch(["a", "b"], 7), ["a", "b"])


class HoleRotationBound(unittest.TestCase):
    """Actual bound (gse-loop.yml: 295 min at 300 s = ~59 cycles per run; holes() <= 24 h = 480
    slots; 40 per cycle). The cycle number restarts at 0 in every run, yet one run covers a full
    stable hole list in ceil(480/40) = 12 cycles, so a restart does not starve. Modelled with the
    24 h window moving 5/3 slots per cycle and three consecutive runs, every slot permanently
    missing is retried. Only runs repeatedly cut short below ~12 cycles could leave slots untried."""
    def test_worst_case_all_slots_missing_moving_window_restarts(self):
        cycles_per_run, window, attempted, k = 59, 24 * 20, set(), 0
        for _run in range(3):
            for n in range(cycles_per_run):                    # n restarts each run
                hi = int(k * 5 / 3) + window
                attempted |= set(fastsync.hole_batch(list(range(hi - window, hi)), n))
                k += 1
        middle = range(int(cycles_per_run * 5 / 3) + window, int(2 * cycles_per_run * 5 / 3) + window)
        self.assertTrue(all(s in attempted for s in middle))
        self.assertEqual(-(-window // fastsync.MAX_HOLE_SLOTS), 12)


class CycleOk(unittest.TestCase):
    def test_rules(self):
        ok = fastsync.cycle_ok
        self.assertTrue(ok({"latest_slot": "2026-12-30T08:06", "checkpoint_after": "2026-12-30T08:06"}))
        self.assertFalse(ok({"latest_slot": "2026-12-30T08:06", "checkpoint_after": "2026-12-30T08:03",
                             "failed": ["2026-12-30T08:06"]}))
        self.assertFalse(ok({"latest_slot": "2026-12-30T08:06", "checkpoint_after": None}))
        self.assertFalse(ok({"latest_slot": None, "checkpoint_after": "2026-12-30T08:06"}))
        self.assertFalse(ok({"latest_slot": "a", "checkpoint_after": "b", "error": "X"}))
        # refresh of an already-stored latest key failed: archive covers it, cycle still not ok
        self.assertFalse(ok({"latest_slot": "2026-12-30T08:06", "checkpoint_after": "2026-12-30T08:06",
                             "failed": ["2026-12-30T08:06"]}))
        self.assertFalse(ok({"latest_slot": "2026-12-30T08:06", "checkpoint_after": "2026-12-30T08:06", "deferred": 3}))
        self.assertTrue(ok({"latest_slot": "2026-12-30T08:06", "checkpoint_after": "2026-12-30T08:06",
                            "failed": ["2026-12-30T07:00"], "deferred": 0}))
