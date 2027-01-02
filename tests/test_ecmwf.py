import io
import json
import tempfile
import unittest
from datetime import datetime, timedelta, timezone
from pathlib import Path

from src.weather import ecmwf
from src.weather.openmeteo import REGIONS


def payload(n=168, null_last=False, unit_override=None, value=10.0):
    rows = []
    for c in ecmwf.CITIES:
        _, _, lat, lon = REGIONS[c]
        hourly = {"time": [(datetime(2026, 12, 28) + timedelta(hours=h)).isoformat(timespec="minutes") for h in range(n)]}
        units = {}
        for v in ecmwf.VARIABLES:
            hourly[v] = [value] * n
            if null_last:
                hourly[v][-1] = None
            units[v] = ecmwf.UNITS[v][0]
        if unit_override:
            units[unit_override] = "K"
        rows.append({"latitude": lat + .05, "longitude": lon - .05, "utc_offset_seconds": 14400,
                     "hourly": hourly, "hourly_units": units})
    return rows


class Opener:
    """Serves meta, forecast, meta in order; records URLs."""
    def __init__(self, data, runs=(1798437600, 1798437600)):
        self.queue = [{"last_run_initialisation_time": runs[0]}, data, {"last_run_initialisation_time": runs[1]}]
        self.urls = []

    def __call__(self, req, timeout=None):
        self.urls.append(req.full_url)
        return io.BytesIO(json.dumps(self.queue.pop(0)).encode())


class Url(unittest.TestCase):
    def test_five_cities_six_variables_ecmwf(self):
        u = ecmwf.forecast_url()
        self.assertIn("models=ecmwf_ifs025", u)
        self.assertEqual(u.split("hourly=")[1].split("&")[0].split(","), list(ecmwf.VARIABLES))
        self.assertEqual(len(u.split("latitude=")[1].split("&")[0].split(",")), 5)
        self.assertEqual(len(ecmwf.VARIABLES), 6)


class Validate(unittest.TestCase):
    def test_ok_and_nulls_counted(self):
        self.assertEqual(ecmwf.validate(payload()), 0)
        self.assertEqual(ecmwf.validate(payload(null_last=True)), 30)

    def test_grid_rules(self):
        with self.assertRaises(ValueError):
            ecmwf.validate(payload(n=167))                      # incomplete
        p = payload(); p[0]["hourly"]["time"][5] = "2026-12-28T05:30"
        with self.assertRaises(ValueError):
            ecmwf.validate(p)                                   # not hourly
        p = payload(); p[3]["hourly"]["time"] = [t.replace("2026-12-28", "2026-12-27", 1) for t in p[3]["hourly"]["time"]]
        with self.assertRaises(ValueError):
            ecmwf.validate(p)                                   # city grid shifted
        p = payload(); del p[1]["hourly"]["time"][-1]
        for v in ecmwf.VARIABLES: del p[1]["hourly"][v][-1]
        with self.assertRaises(ValueError):
            ecmwf.validate(p)                                   # one city short

    def test_rejects(self):
        for bad in (payload()[:4], payload(unit_override="temperature_2m"), payload(value=1e6)):
            with self.assertRaises(ValueError):
                ecmwf.validate(bad)
        p = payload(); p[2]["utc_offset_seconds"] = 0
        with self.assertRaises(ValueError):
            ecmwf.validate(p)


class Snapshot(unittest.TestCase):
    def test_times_kept_apart(self):
        now = datetime(2026, 12, 28, 9, 5, tzinfo=timezone.utc)
        s = ecmwf.snapshot(Opener(payload()), now=now)
        self.assertEqual(s["issued_utc"], "2026-12-28T06:00:00+00:00")
        self.assertEqual(s["received_utc"], now.isoformat())
        self.assertEqual((s["valid_first"], s["valid_last"], s["valid_tz"]), ("2026-12-28T00:00", "2027-01-03T23:00", "Asia/Tbilisi"))
        self.assertFalse(s["issued_uncertain"])

    def test_run_change_flagged(self):
        s = ecmwf.snapshot(Opener(payload(), runs=(1798437600, 1798459200)))
        self.assertTrue(s["issued_uncertain"])
        self.assertEqual(s["issued_utc"], "2026-12-28T06:00:00+00:00")

    def test_rate_limit_raises(self):
        o = Opener({"error": True, "reason": "Daily API request limit exceeded"})
        with self.assertRaises(RuntimeError):
            ecmwf.snapshot(o)


class Store(unittest.TestCase):
    def test_append_only_dedup(self):
        with tempfile.TemporaryDirectory() as d:
            s = ecmwf.snapshot(Opener(payload()))
            self.assertTrue(ecmwf.store(s, d))
            self.assertFalse(ecmwf.store(s, d))
            files = list(Path(d).glob("*.jsonl"))
            self.assertEqual(len(files), 1)
            self.assertEqual(len(files[0].read_text().splitlines()), 1)

    def test_collect_failure_stores_nothing(self):
        with tempfile.TemporaryDirectory() as d:
            self.assertIsNone(ecmwf.collect(d, Opener({"error": True, "reason": "limit"})))
            self.assertEqual(list(Path(d).iterdir()), [])


class Probe(unittest.TestCase):
    def test_error_recorded_not_counted(self):
        import importlib.util
        spec = importlib.util.spec_from_file_location("probe", Path(__file__).resolve().parents[1] / "tools/ecmwf_probe.py")
        probe = importlib.util.module_from_spec(spec); spec.loader.exec_module(probe)
        calls = []
        def opener(req, timeout=None):
            calls.append(req.full_url)
            return io.BytesIO(json.dumps({"error": True, "reason": "limit"}).encode())
        waits = []
        r = probe.probe(opener, sleep=waits.append)
        self.assertEqual(len(calls), 1 + 2 * len(probe.DATES))
        self.assertEqual(waits, [probe.PAUSE] * 2 * len(probe.DATES))     # paced, no retries
        self.assertTrue(all("error" in s and "non_null" not in s for s in r["samples"]))


class ProbeRateLimit(unittest.TestCase):
    def load(self):
        import importlib.util
        spec = importlib.util.spec_from_file_location("probe", Path(__file__).resolve().parents[1] / "tools/ecmwf_probe.py")
        probe = importlib.util.module_from_spec(spec); spec.loader.exec_module(probe)
        return probe

    def test_429_retried_once_honouring_retry_after_then_stops(self):
        from email.message import Message
        from urllib.error import HTTPError
        probe = self.load()
        calls, waits = [], []
        def opener(req, timeout=None):
            calls.append(req.full_url)
            if len(calls) == 1:
                return io.BytesIO(json.dumps({"last_run_initialisation_time": 1}).encode())
            h = Message(); h["Retry-After"] = "7"
            raise HTTPError(req.full_url, 429, "Too Many Requests", h, None)
        r = probe.probe(opener, sleep=waits.append)
        self.assertIn(7.0, waits)                                       # server's Retry-After used
        limited = [s for s in r["samples"] if s.get("rate_limited")]
        skipped = [s for s in r["samples"] if s["error"] == "not requested (rate limit)"]
        self.assertEqual(len(limited), probe.STOP_AFTER)
        self.assertEqual(len(limited) + len(skipped), 2 * len(probe.DATES))
        self.assertEqual(len(calls), 1 + 2 * probe.STOP_AFTER)          # each limited sample tried twice
        self.assertTrue(all("non_null" not in s for s in r["samples"]))  # never counted as coverage

    def test_retry_after_capped_and_defaulted(self):
        probe = self.load()
        self.assertEqual(probe._wait("999"), probe.MAX_WAIT)
        self.assertEqual(probe._wait(None), probe.RETRY_WAIT)
        self.assertEqual(probe._wait("3"), 3.0)


if __name__ == "__main__":
    unittest.main()
