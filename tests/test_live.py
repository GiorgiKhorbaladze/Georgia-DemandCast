"""Live channels on a fake HTTP layer with synthetic payloads (no network, no GSE data)."""
from datetime import date, datetime, timedelta, timezone
import json
import os
from pathlib import Path
from tempfile import TemporaryDirectory
import unittest
from unittest import mock
from urllib.parse import unquote

from src.live import compare, floor_slot, gse, hourly, pipeworx, slot_key, status_view, storage
from src.live.collect import run
from src.live.http import Response
from src.live.store import Store

BLOCKS = [("TOTAL HYDRO STATIONS", "AllHPP"), ("TOTAL CONSUMPTION", "")]


def export_xml(moment, consumption, quality="SUB"):
    rows = [f"<BLOCK_AREA Name='{name:<44}'>\n<TA B1='AllGeorg' B2='X' B3='{b3}' EL='P' IN='MvAvr03m' "
            f"VALUE='{consumption if name == 'TOTAL CONSUMPTION' else 1000.5:.6f}' QUALITY='{quality}'/>\n</BLOCK_AREA>"
            for name, b3 in BLOCKS]
    return ("<?xml version='1.0' encoding='ISO-8859-1'?>\n<?xml-stylesheet type='text/xsl' href='GSE_V1.XSL'?>\n"
            "<!DOCTYPE GSE SYSTEM 'GSE_V1.DTD'>\n<GSE DTD_Version='1'>\n"
            f"<Export Time='{moment:%d.%m.%Y %H:%M:%S}' Period='03M' Type='Real Time Data'/>\n<BLOCKS>\n"
            + "\n".join(rows) + "\n</BLOCKS>\n</GSE>").encode("iso-8859-1")


def pipeworx_grid(moment, consumption, quality="SUB"):
    return {"export_time_tbilisi": f"{moment:%d.%m.%Y %H:%M:%S}", "unit": "MW (3-minute moving average)",
            "blocks": [{"block": name, "values": [{"block": name, "b1": "AllGeorg", "b2": "X", "b3": b3 or None,
                                                   "element": "P", "interval": "MvAvr03m",
                                                   "value": consumption if name == "TOTAL CONSUMPTION" else 1000.5,
                                                   "quality": quality}]} for name, b3 in BLOCKS]}


def forecast_payload(day, base=1500.0):
    return {"date": day.isoformat(), "unit": "MWh per hour",
            "rows": [{"label": "Total Consumption", "daily_total_mwh": sum(base + h for h in range(1, 25)),
                      "hourly": [{"hour": h, "mwh": base + h} for h in range(1, 25)]}]}


class FakeHTTP:
    """Serves synthetic GSE files for slots up to `latest` within `retention`, and Pipeworx JSON."""

    def __init__(self, latest, retention_days=30, gse_up=True, pipeworx_shift=0.0, forecast_days=None,
                 missing=(), broken=(), tier="anonymous", rate_headers=True, accept=None, reject_with=401,
                 wrong_time=(), garbled=(), throttled=(), pipeworx_offset=0):
        self.latest, self.retention, self.gse_up, self.shift = latest, retention_days, gse_up, pipeworx_shift
        self.forecast_days = forecast_days or set()
        self.missing, self.broken = set(missing), set(broken)  # slot keys: 404 / 503 at GSE
        self.tier, self.rate_headers = tier, rate_headers
        self.accept, self.reject_with = accept, reject_with  # which auth header form the gateway honours
        self.calls, self.remaining, self.sent_headers = [], 50, []
        # slot keys: file states another time / unparsable 200 / HTTP 429 at GSE
        self.wrong_time, self.garbled, self.throttled = set(wrong_time), set(garbled), set(throttled)
        self.pipeworx_offset = pipeworx_offset  # minutes added to the time Pipeworx states

    def value(self, moment):
        return 1500.0 + moment.hour * 10 + moment.minute / 10

    def available(self, moment):
        return self.latest - timedelta(days=self.retention) <= moment <= self.latest

    def __call__(self, url, data=None, headers=None, timeout=20):
        self.calls.append(url)
        if "gse.com.ge" in url and not self.gse_up:
            return Response(url, 0, error="URLError: down")
        if "file-exists" in url:
            name = unquote(url.split("path=")[1]).split("/")[-1]
            moment = datetime.strptime(name[26:39], "%d%m%Y_%H%M")
            return Response(url, 200, body=json.dumps({"exists": self.available(moment)}).encode())
        if "/fact/" in url:
            moment = datetime.strptime(url.split("/")[-1][26:39], "%d%m%Y_%H%M")
            if slot_key(moment) in self.broken:
                return Response(url, 503, body=b"busy")
            if slot_key(moment) in self.throttled:
                return Response(url, 429, body=b"slow down")
            if slot_key(moment) in self.garbled and self.available(moment):
                return Response(url, 200, {"last-modified": "Sat, 05 Dec 2026 09:00:00 GMT"}, b"<html>maintenance</html>")
            if slot_key(moment) in self.wrong_time and self.available(moment):
                stated = moment + timedelta(minutes=3)
                return Response(url, 200, {"last-modified": "Sat, 05 Dec 2026 09:00:00 GMT"}, export_xml(stated, self.value(stated)))
            if not self.available(moment) or slot_key(moment) in self.missing:
                return Response(url, 404, body=b"not found")
            written = (moment - timedelta(hours=4) + timedelta(seconds=78)).strftime("%a, %d %b %Y %H:%M:%S GMT")
            return Response(url, 200, {"last-modified": written, "etag": '"x"'}, export_xml(moment, self.value(moment)))
        if "FORECAST-" in url:
            day = datetime.strptime(url.split("FORECAST-")[1][:8], "%Y%m%d").date()
            if day not in self.forecast_days:
                return Response(url, 404, body=b"")
            return Response(url, 200, body=b"\xd0\xcf\x11\xe0fake")
        if "translations" in url:
            return Response(url, 200, body=json.dumps({"data": {"rights": "GSE. All rights reserved."}}).encode())
        if "gateway.pipeworx.io" in url:
            self.remaining -= 1
            sent = dict(headers or {})
            self.sent_headers.append(sent)
            form = "bearer" if "Authorization" in sent else ("x-api-key" if "X-API-Key" in sent else None)
            tier, limit = self.tier, "50"
            if form and form == self.accept:
                tier, limit = "free", "200"
            elif form and self.reject_with:
                return Response(url, self.reject_with, {"x-ratelimit-remaining": str(self.remaining),
                                                        "x-ratelimit-limit": "50", "x-ratelimit-tier": "anonymous"},
                                b'{"error":"invalid key"}')
            headers = {"x-ratelimit-remaining": str(self.remaining), "x-ratelimit-limit": limit,
                       "x-ratelimit-tier": tier} if self.rate_headers else {}
            args = json.loads(data)
            if url.endswith("gse_demand_forecast"):
                return Response(url, 200, headers, json.dumps(forecast_payload(date.fromisoformat(args["date"]))).encode())
            if url.endswith("gse_grid_now"):
                moment = self.latest
            else:
                moment = datetime.strptime(args["timestamp"], "%Y-%m-%d %H:%M")
            stated = moment + timedelta(minutes=self.pipeworx_offset)
            return Response(url, 200, headers, json.dumps(pipeworx_grid(stated, self.value(moment) + self.shift)).encode())
        return Response(url, 404)


class Parsing(unittest.TestCase):
    def test_export_parses_without_dtd_and_trims_padded_names(self):
        record = gse.parse_export(export_xml(datetime(2026, 12, 5, 12, 0), 2157.504395, "NRE"))
        self.assertEqual(record["export_time"], "05.12.2026 12:00:00")
        consumption = [v for v in record["values"] if v["block"] == "TOTAL CONSUMPTION"][0]
        self.assertEqual(consumption["value"], 2157.504395)
        self.assertEqual(consumption["quality"], "NRE")
        self.assertEqual((consumption["el"], consumption["interval"]), ("P", "MvAvr03m"))

    def test_slot_names_use_tbilisi_ddmmyyyy_hhmm(self):
        self.assertEqual(gse.slot_name(datetime(2026, 12, 5, 9, 3)), "GSE_EXPORT_NEW_PERIOD_03M_05122026_0903.XML")
        self.assertEqual(floor_slot(datetime(2026, 12, 5, 9, 5, 59)), datetime(2026, 12, 5, 9, 3))

    def test_forecast_rows_require_hours_1_to_24(self):
        rows = [[46362.0] + [""] * 25, ["Organization", "Daily"] + [str(h) for h in range(1, 25)],
                ["Total Consumption", 300.0] + [12.5] * 24]
        record = gse.parse_forecast_rows(rows)
        self.assertEqual(record["rows"]["Total Consumption"], [12.5] * 24)
        rows[1][5] = "X"
        with self.assertRaises(ValueError):
            gse.parse_forecast_rows(rows)

    def test_pipeworx_payload_normalises_to_the_same_shape(self):
        moment = datetime(2026, 12, 5, 12, 0)
        ours = gse.parse_export(export_xml(moment, 2000.0))
        ours["slot"] = slot_key(moment)
        theirs = pipeworx.normalise_grid(pipeworx_grid(moment, 2000.0))
        self.assertEqual(compare.compare_actual(ours, theirs), [])
        self.assertEqual(theirs["claimed_unit"], "MW (3-minute moving average)")

    def test_lag_uses_last_modified_minus_label(self):
        record = {"slot": "2026-12-05T12:00"}
        self.assertEqual(gse.lag_seconds(record, {"last_modified_utc": "2026-12-05T08:02:17Z"}), 137)


    def test_forecast_history_start_is_not_fooled_by_gaps(self):
        today = date(2026, 12, 6)
        first = date(2026, 4, 23)
        gaps = {date(2026, 6, 23), date(2026, 8, 15), today - timedelta(days=112)}
        days = {first + timedelta(days=i) for i in range((today - first).days + 1)} - gaps
        found, probes = gse.forecast_history_start(today, http=FakeHTTP(datetime(2026, 12, 6), forecast_days=days))
        self.assertEqual(found, first)
        self.assertLess(probes, 120)

    def test_annotation_properties_are_escaped(self):
        from contextlib import redirect_stdout
        from io import StringIO
        from os import environ
        from src.live.collect import annotate
        environ["GITHUB_ACTIONS"] = "true"
        try:
            out = StringIO()
            with redirect_stdout(out):
                annotate("notice", "File lag (s, median): x", "a,b\n100%")
        finally:
            environ.pop("GITHUB_ACTIONS")
        self.assertEqual(out.getvalue().strip(), "::notice title=File lag (s%2C median)%3A x::a,b%0A100%25")


class Comparison(unittest.TestCase):
    def test_value_quality_and_time_differences_are_reported(self):
        moment = datetime(2026, 12, 5, 12, 0)
        ours = gse.parse_export(export_xml(moment, 2000.0, "SUB"))
        ours["slot"] = slot_key(moment)
        theirs = pipeworx.normalise_grid(pipeworx_grid(moment + timedelta(minutes=3), 2000.5, "ACT"))
        fields = {i["field"] for i in compare.compare_actual(ours, theirs)}
        self.assertEqual(fields, {"slot", "export_time", "value", "quality"})

    def test_forecast_difference_is_reported_per_hour(self):
        a = pipeworx.normalise_forecast(forecast_payload(date(2026, 12, 7)))
        b = pipeworx.normalise_forecast(forecast_payload(date(2026, 12, 7)))
        b["rows"]["Total Consumption"][18] += 5
        issues = compare.compare_forecast(a, b)
        self.assertEqual([(i["field"], i.get("hour")) for i in issues], [("value", 19)])


class StoreBehaviour(unittest.TestCase):
    def setUp(self):
        self.temp = TemporaryDirectory()
        self.store = Store(Path(self.temp.name) / "live.sqlite")
        self.record = {"slot": "2026-12-05T12:00", "values": [{"block": "TOTAL CONSUMPTION", "b3": "", "value": 1.0, "quality": "SUB"}]}

    def tearDown(self):
        self.store.close()
        self.temp.cleanup()

    def test_duplicates_are_not_stored_twice_and_revisions_are_kept_and_flagged(self):
        self.assertEqual(self.store.put("gse", "actual", "2026-12-05T12:00", self.record, {}), "new")
        self.assertEqual(self.store.put("gse", "actual", "2026-12-05T12:00", self.record, {}), "duplicate")
        changed = json.loads(json.dumps(self.record))
        changed["values"][0]["value"] = 2.0
        self.assertEqual(self.store.put("gse", "actual", "2026-12-05T12:00", changed, {}), "revision")
        rows = self.store.db.execute("SELECT revision, seen_count FROM records ORDER BY revision").fetchall()
        self.assertEqual(rows, [(1, 2), (2, 1)])
        self.assertEqual(self.store.counts()["anomalies"], {"revision": 1})
        self.assertEqual(self.store.latest("gse", "actual", "2026-12-05T12:00")["values"][0]["value"], 2.0)

    def test_original_payload_is_kept_once_and_restorable(self):
        body = export_xml(datetime(2026, 12, 5, 12, 0), 2000.0)
        meta = {"payload": body, "payload_sha256": __import__("hashlib").sha256(body).hexdigest(), "source_url": "u"}
        self.store.put("gse", "actual", "2026-12-05T12:00", self.record, meta)
        self.store.put("gse", "actual", "2026-12-05T12:00", self.record, meta)
        self.assertEqual(self.store.raw(meta["payload_sha256"]), body)
        self.assertEqual(self.store.db.execute("SELECT COUNT(*) FROM raw_payloads").fetchone()[0], 1)

    def test_selected_prefers_gse_and_falls_back_to_pipeworx_with_label(self):
        other = dict(self.record, slot="2026-12-05T12:03")
        self.store.put("pipeworx", "actual", "2026-12-05T12:00", self.record, {})
        self.store.put("gse", "actual", "2026-12-05T12:00", self.record, {})
        self.store.put("pipeworx", "actual", "2026-12-05T12:03", other, {})
        selected = self.store.selected("actual")
        self.assertEqual({k: v["channel"] for k, v in selected.items()},
                         {"2026-12-05T12:00": "gse", "2026-12-05T12:03": "pipeworx"})


class Hourly(unittest.TestCase):
    def records(self, start, n):
        out = {}
        for i in range(n):
            moment = start + timedelta(minutes=3 * i)
            out[slot_key(moment)] = {"channel": "gse", "content": {"values": [
                {"block": "TOTAL CONSUMPTION", "b3": "", "value": float(i), "quality": "ACT" if i % 2 else "SUB"}]}}
        return out

    def test_end_convention_hour_ending(self):
        hours = hourly.aggregate(self.records(datetime(2026, 12, 5, 0, 3), 20), "end")
        self.assertEqual(len(hours), 1)
        self.assertEqual((hours[0]["date"], hours[0]["hour_label"], hours[0]["slots"]), ("2026-12-05", 1, 20))
        self.assertTrue(hours[0]["complete"])
        self.assertEqual(hours[0]["mean"], sum(range(20)) / 20)
        self.assertEqual(hours[0]["quality"], {"SUB": 10, "ACT": 10})

    def test_start_convention_and_midnight_slot(self):
        records = self.records(datetime(2026, 12, 5, 0, 0), 21)  # 00:00 .. 01:00
        start = hourly.aggregate(records, "start")
        self.assertEqual([(h["hour_label"], h["slots"]) for h in start], [(1, 20), (2, 1)])
        end = hourly.aggregate(records, "end")
        self.assertEqual([(h["date"], h["hour_label"], h["slots"]) for h in end],
                         [("2026-12-04", 24, 1), ("2026-12-05", 1, 20)])
        self.assertFalse(end[0]["complete"])


class CollectRuns(unittest.TestCase):
    def setUp(self):
        self.temp = TemporaryDirectory()
        self.dir = Path(self.temp.name)
        self.now = datetime(2026, 12, 5, 14, 1)
        self.latest = datetime(2026, 12, 5, 13, 57)

    def tearDown(self):
        self.temp.cleanup()

    def go(self, http, **kw):
        return run("probe", db=self.dir / "live.sqlite", status_path=self.dir / "status.json", http=http, now=self.now, **kw)

    def test_probe_with_both_channels_agreeing(self):
        http = FakeHTTP(self.latest, forecast_days=set())
        report = self.go(http, forecast_days=1)
        c = report["checks"]
        self.assertEqual(c["latest_slot"], "2026-12-05T13:57")
        self.assertEqual(c["retention_start"], "2026-11-06")
        self.assertEqual(c["retention_first_slot"], "2026-11-05T13:57")
        self.assertEqual(c["gse_slots"]["failed"], 0)
        self.assertEqual(c["file_lag_seconds"]["median"], 78)
        self.assertEqual([x["differences"] for x in report["comparisons"] if x["kind"] == "actual"], [0])
        self.assertTrue(all("mean" not in h for h in c["hourly_end"]))
        status = json.loads((self.dir / "status.json").read_text())
        self.assertEqual(status["channels"]["gse"]["status"], "ok")
        self.assertEqual(status["channels"]["pipeworx"]["status"], "ok")

    def test_mismatch_is_recorded_not_overwritten(self):
        report = self.go(FakeHTTP(self.latest, pipeworx_shift=2.0), forecast_days=0)
        self.assertEqual([x["differences"] for x in report["comparisons"] if x["kind"] == "actual"], [1])
        store = Store(self.dir / "live.sqlite")
        self.assertEqual(store.counts()["anomalies"].get("channel_mismatch"), 1)
        key = slot_key(self.latest - timedelta(minutes=30))
        self.assertEqual(store.selected("actual")[key]["channel"], "gse")
        self.assertEqual(store.db.execute("SELECT COUNT(*) FROM records WHERE key=?", (key,)).fetchone()[0], 2)
        store.close()

    def test_gse_down_falls_back_to_pipeworx_with_label(self):
        report = self.go(FakeHTTP(self.latest, gse_up=False), forecast_days=0)
        self.assertIsNone(report["checks"]["latest_slot"])
        self.assertEqual(report["fallback_used"][0]["channel"], "pipeworx")
        status = json.loads((self.dir / "status.json").read_text())
        self.assertEqual(status["channels"]["gse"]["status"], "down")
        store = Store(self.dir / "live.sqlite")
        self.assertEqual({v["channel"] for v in store.selected("actual").values()}, {"pipeworx"})
        store.close()

    def test_pipeworx_budget_is_never_exceeded(self):
        http = FakeHTTP(self.latest, gse_up=False)
        self.go(http, forecast_days=0, pipeworx_calls=1)
        self.assertEqual(sum("gateway.pipeworx.io" in u for u in http.calls), 1)

    def test_rerun_deduplicates(self):
        http = FakeHTTP(self.latest)
        self.go(http, forecast_days=0)
        store = Store(self.dir / "live.sqlite")
        first = store.counts()["records"]["gse:actual"]
        store.close()
        self.go(http, forecast_days=0)
        store = Store(self.dir / "live.sqlite")
        self.assertEqual(store.counts()["records"]["gse:actual"], first)
        store.close()


class SourceGapsAndRecovery(unittest.TestCase):
    def setUp(self):
        self.temp = TemporaryDirectory()
        self.dir = Path(self.temp.name)
        self.now = datetime(2026, 12, 5, 14, 1)
        self.latest = datetime(2026, 12, 5, 13, 57)

    def tearDown(self):
        self.temp.cleanup()

    def go(self, http, mode="probe", **kw):
        return run(mode, db=self.dir / "live.sqlite", status_path=self.dir / "status.json", http=http, now=self.now,
                   forecast_days=0, **kw)

    def test_404_is_a_source_gap_and_503_falls_back_to_pipeworx(self):
        http = FakeHTTP(self.latest, missing={"2026-12-05T13:00"}, broken={"2026-12-05T13:03"})
        report = self.go(http)
        c = report["checks"]
        self.assertEqual((c["gse_slots"]["failed"], c["gse_slots"]["source_gaps"]), (2, 1))
        self.assertEqual([f["key"] for f in report["fallback_used"] if f["kind"] == "actual"], ["2026-12-05T13:03"])
        self.assertFalse(any("13%3A00" in u or "2026-12-05 13:00" in u for u in http.calls if "pipeworx" in u))
        self.assertEqual(c["window"]["missing_after"], 1)
        store = Store(self.dir / "live.sqlite")
        self.assertEqual(store.counts()["anomalies"].get("source_gap"), 1)
        store.close()

    def test_gap_recovery_fetches_oldest_first_within_cap_and_completes_on_rerun(self):
        first = self.go(FakeHTTP(self.latest), mode="collect", days=0.25, max_fetch=50)
        self.assertEqual(first["checks"]["gse_slots"]["new"], 50)
        self.assertEqual(first["checks"]["gse_slots"]["deferred_by_cap"], first["checks"]["window"]["slots"] - 50)
        store = Store(self.dir / "live.sqlite")
        keys = sorted(k for (k,) in store.db.execute("SELECT key FROM records WHERE channel='gse'"))
        store.close()
        self.assertEqual(keys[0], first["checks"]["window"]["first"])
        second = self.go(FakeHTTP(self.latest), mode="collect", days=0.25)
        self.assertEqual(second["checks"]["window"]["missing_after"], 0)
        self.assertEqual(second["checks"]["gse_slots"]["new"], first["checks"]["gse_slots"]["deferred_by_cap"])

    def test_window_starts_at_the_retention_edge_and_edge_expiry_is_not_a_gap(self):
        http = FakeHTTP(self.latest, missing={"2026-11-05T14:03", "2026-11-20T10:00"})
        report = self.go(http, mode="collect", days=31)
        c = report["checks"]
        self.assertEqual(c["window"]["first"], "2026-11-05T13:57")
        self.assertEqual((c["gse_slots"]["expired_at_edge"], c["gse_slots"]["source_gaps"]), (1, 1))
        self.assertEqual(c["gse_slots"]["failed"], 2)

    def test_future_forecast_dates_are_pending_not_missing(self):
        report = self.go(FakeHTTP(self.latest))
        self.assertEqual(report["forecast_pending"], ["2026-12-06", "2026-12-07", "2026-12-08"])
        self.assertEqual(report["forecast_missing"], ["2026-12-05"])

    def test_crosscheck_samples_across_the_stored_range_within_budget(self):
        self.go(FakeHTTP(self.latest), mode="collect", days=0.25)
        http = FakeHTTP(self.latest)
        report = self.go(http, mode="crosscheck", sample_actual=6, pipeworx_calls=6)
        keys = [c["key"] for c in report["comparisons"]]
        self.assertEqual(len(keys), 6)
        self.assertEqual(keys, sorted(keys))
        self.assertLessEqual(sum("pipeworx" in u for u in http.calls), 6)
        self.assertTrue(all(c["differences"] == 0 for c in report["comparisons"]))
        self.assertFalse(any("gse.com.ge" in u for u in http.calls))


class PipeworxKey(unittest.TestCase):
    def setUp(self):
        os.environ[pipeworx.CONFIRM_ENV] = "yes"  # owner confirmed a non-metered account

    def tearDown(self):
        os.environ.pop(pipeworx.TOKEN_ENV, None)
        os.environ.pop(pipeworx.CONFIRM_ENV, None)

    def test_token_is_sent_as_bearer_and_never_reported(self):
        os.environ[pipeworx.TOKEN_ENV] = "secret-token-123"
        http = FakeHTTP(datetime(2026, 12, 5, 13, 57), accept="bearer")
        budget = pipeworx.Budget(2)
        record, meta = pipeworx.grid_at("2026-12-05T13:00", budget, http)
        self.assertIsNotNone(record)
        self.assertEqual(http.sent_headers[0]["Authorization"], "Bearer secret-token-123")
        self.assertNotIn("secret-token-123", json.dumps([meta, budget.as_dict(), record], default=str))
        state = budget.as_dict()
        self.assertEqual((state["tier"], state["limit"], state["auth_mode"], state["auth_accepted"]),
                         ("free", 200, "bearer", True))

    def test_key_rejected_as_bearer_is_retried_as_x_api_key(self):
        os.environ[pipeworx.TOKEN_ENV] = "secret-token-123"
        http = FakeHTTP(datetime(2026, 12, 5, 13, 57), accept="x-api-key")
        budget = pipeworx.Budget(3)
        first, meta = pipeworx.grid_at("2026-12-05T13:00", budget, http)
        self.assertIsNone(first)
        self.assertNotIn("secret-token-123", json.dumps(meta, default=str))
        second, _ = pipeworx.grid_at("2026-12-05T13:00", budget, http)
        self.assertIsNotNone(second)
        self.assertEqual(http.sent_headers[1]["X-API-Key"], "secret-token-123")
        self.assertNotIn("Authorization", http.sent_headers[1])
        self.assertEqual((budget.auth_mode, budget.auth_ok, budget.tier), ("x-api-key", True, "free"))

    def test_key_accepted_by_neither_form_falls_back_to_anonymous(self):
        os.environ[pipeworx.TOKEN_ENV] = "secret-token-123"
        http = FakeHTTP(datetime(2026, 12, 5, 13, 57), accept=None)
        budget = pipeworx.Budget(3)
        for _ in range(3):
            pipeworx.grid_at("2026-12-05T13:00", budget, http)
        self.assertEqual([("Authorization" in h, "X-API-Key" in h) for h in http.sent_headers],
                         [(True, False), (False, True), (False, False)])
        self.assertEqual((budget.auth_mode, budget.auth_ok), ("none", False))

    def test_without_token_no_authorization_header(self):
        http = FakeHTTP(datetime(2026, 12, 5, 13, 57))
        pipeworx.grid_at("2026-12-05T13:00", pipeworx.Budget(1), http)
        self.assertNotIn("Authorization", http.sent_headers[0])

    def test_non_free_tier_or_missing_headers_stop_the_channel(self):
        for http in (FakeHTTP(datetime(2026, 12, 5, 13, 57), tier="paid"),
                     FakeHTTP(datetime(2026, 12, 5, 13, 57), rate_headers=False)):
            budget = pipeworx.Budget(10)
            pipeworx.grid_at("2026-12-05T13:00", budget, http)
            self.assertTrue(budget.stopped)
            _, meta = pipeworx.grid_at("2026-12-05T13:03", budget, http)
            self.assertIn("call not made", meta["error"])
            self.assertEqual(len(http.sent_headers), 1)

    def test_oauth_tier_is_free_only_with_a_limit_of_at_most_200(self):
        budget = pipeworx.Budget(10)
        budget.update({"x-ratelimit-remaining": "199", "x-ratelimit-limit": "200", "x-ratelimit-tier": "oauth"})
        self.assertEqual(budget.stopped, "")
        self.assertTrue(budget.allows())
        budget.update({"x-ratelimit-remaining": "999", "x-ratelimit-limit": "1000", "x-ratelimit-tier": "oauth"})
        self.assertIn("outside the free allowance", budget.stopped)
        self.assertFalse(budget.allows())

    def test_error_text_is_redacted(self):
        os.environ[pipeworx.TOKEN_ENV] = "secret-token-123"
        self.assertEqual(pipeworx.redact("bad token secret-token-123"), "bad token ***")


class ForecastVersions(unittest.TestCase):
    def setUp(self):
        self.temp = TemporaryDirectory()
        self.store = Store(Path(self.temp.name) / "live.sqlite")
        self.record = {"date": "2026-12-07", "rows": {"Total Consumption": [1.5] * 24}, "daily": {"Total Consumption": 36.0}}

    def tearDown(self):
        self.store.close()
        self.temp.cleanup()

    def test_versions_keep_source_time_and_receipt_time_apart(self):
        meta = {"last_modified_utc": "2026-12-06T11:49:00Z", "source_url": "u", "payload_sha256": "a"}
        self.assertEqual(self.store.put("gse", "forecast", "2026-12-07", self.record, meta), "new")
        # same values re-uploaded later: not a new version, but the re-upload is logged
        self.assertEqual(self.store.put("gse", "forecast", "2026-12-07", self.record,
                                        dict(meta, last_modified_utc="2026-12-06T14:17:00Z")), "duplicate")
        revised = json.loads(json.dumps(self.record))
        revised["rows"]["Total Consumption"][0] = 1.25
        self.assertEqual(self.store.put("gse", "forecast", "2026-12-07", revised,
                                        dict(meta, last_modified_utc="2026-12-06T15:00:00Z")), "revision")
        versions = self.store.versions("forecast", "2026-12-07")
        self.assertEqual([(v["revision"], v["source_last_modified_utc"], v["republications"]) for v in versions],
                         [(1, "2026-12-06T11:49:00Z", 1), (2, "2026-12-06T15:00:00Z", 0)])
        self.assertTrue(all(v["received_utc"] for v in versions))
        self.assertEqual(self.store.counts()["anomalies"], {"forecast_revision": 1})


class QualityReport(unittest.TestCase):
    def test_counts_runs_and_co_occurrence_without_values(self):
        from src.live import quality_report
        codes = ["SUB", "SUB", "NRE", "ACT", "SUB"]
        selected = {}
        for i, code in enumerate(codes):
            slot = slot_key(datetime(2026, 12, 5, 23, 51) + timedelta(minutes=3 * i))
            selected[slot] = {"channel": "gse", "content": {"values": [
                {"block": "TOTAL CONSUMPTION", "b3": "", "value": 1234.5, "quality": code},
                {"block": "TOTAL HYDRO STATIONS", "b3": "AllHPP", "value": 1.0, "quality": "ACT"}]}}
        r = quality_report.report(selected)
        self.assertEqual(r["target_counts"], {"SUB": 3, "NRE": 1, "ACT": 1})
        self.assertEqual(r["longest_run_slots"], {"SUB": 2, "NRE": 1, "ACT": 1})
        self.assertEqual(r["by_day"], {"2026-12-05": {"SUB": 2, "NRE": 1}, "2026-12-06": {"ACT": 1, "SUB": 1}})
        self.assertEqual(r["days_with_any_act"], 1)
        self.assertEqual(r["by_block"]["TOTAL HYDRO STATIONS / AllHPP"], {"ACT": 5})
        self.assertEqual(r["co_occurrence"][0], {"target": "SUB", "other_blocks": ["ACT"], "slots": 3})
        self.assertNotIn("1234.5", json.dumps(r))


class Balance(unittest.TestCase):
    def test_closure_is_reported_per_code_and_zero_ties_are_listed(self):
        from src.live import quality_report
        def slot(consumption, code):
            return {"channel": "gse", "content": {"values": [
                {"block": "TOTAL CONSUMPTION", "b3": "", "value": consumption, "quality": code},
                {"block": "TOTAL GENERATION (HYDRO+TERMAL+WIND+SUN)", "b3": "", "value": 1000.0, "quality": code},
                {"block": "TOTAL TURKEY TIE LINES", "b3": "Turkey", "value": -100.0, "quality": "ACT"},
                {"block": "TOTAL ARMENIA TIE LINES", "b3": "Armenia", "value": 0.0, "quality": "SUB"}]}}
        selected = {"a": slot(900.0, "SUB"), "b": slot(900.004, "SUB"), "c": slot(910.0, "NRE")}
        result = quality_report.balance(selected)
        self.assertEqual(result["by_code"]["SUB"]["share_within_tolerance"], 1.0)
        self.assertEqual(result["by_code"]["NRE"]["share_within_tolerance"], 0.0)
        self.assertAlmostEqual(result["by_code"]["NRE"]["median_abs_residual"], 10.0)
        self.assertEqual(result["always_zero_tie_series"], ["TOTAL ARMENIA TIE LINES / Armenia"])


class ForecastTiming(unittest.TestCase):
    def test_files_rewritten_after_the_target_day_began_are_counted(self):
        from src.live.collect import forecast_timing
        with TemporaryDirectory() as temp:
            store = Store(Path(temp) / "live.sqlite")
            record = {"rows": {"Total Consumption": [1.0] * 24}, "daily": {"Total Consumption": 24.0}}
            store.put("gse", "forecast", "2026-12-07", dict(record, date="2026-12-07"),
                      {"last_modified_utc": "2026-12-06T09:43:17Z"})  # D-1 13:43 Tbilisi
            store.put("gse", "forecast", "2026-11-01", dict(record, date="2026-11-01"),
                      {"last_modified_utc": "2026-10-31T20:30:00Z"})  # 00:30 Tbilisi on the target day
            result = forecast_timing(store)
            store.close()
        self.assertEqual((result["modified_before_target_day"], result["modified_after_target_day_began"]), (1, 1))
        self.assertEqual(result["late_examples"], ["2026-11-01"])


class StatusView(unittest.TestCase):
    def test_rows_show_lag_last_success_and_budget(self):
        status = {"updated_utc": "2026-12-05T10:05:00Z", "priority": ["gse", "pipeworx"], "channels": {
            "gse": {"status": "ok", "last_success_utc": "2026-12-05T10:00:00Z", "latest_actual_slot": "2026-12-05T13:57"},
            "pipeworx": {"status": "down", "last_success_utc": "", "budget": {"remaining": 40, "limit": 50}}}}
        now = datetime(2026, 12, 5, 10, 7, tzinfo=timezone.utc)  # 14:07 Tbilisi
        en = status_view.rows(status, ka=False, now_utc=now)
        self.assertEqual(en[0]["last_success"], "2026-12-05 14:00")
        self.assertEqual(en[0]["lag"], "10 min")
        self.assertEqual(en[1]["last_success"], "never")
        self.assertEqual(en[1]["budget"], "40/50")
        ka = status_view.rows(status, ka=True, now_utc=now)
        self.assertEqual(ka[1]["status"], "მიუწვდომელია")



class Chronology(unittest.TestCase):
    """Content dedupe is separate from the publication chronology (QA P2, A -> B -> A)."""

    def setUp(self):
        self.temp = TemporaryDirectory()
        self.path = Path(self.temp.name) / "live.sqlite"
        self.store = Store(self.path)
        self.a = {"date": "2026-12-06", "rows": {"T": [1.0] * 24}}
        self.b = {"date": "2026-12-06", "rows": {"T": [2.0] * 24}}

    def tearDown(self):
        self.store.close()
        self.temp.cleanup()

    def put_at(self, when, content, modified=""):
        with mock.patch("src.live.store.utcnow", return_value=when):
            return self.store.put("gse", "forecast", "2026-12-06", content, {"last_modified_utc": modified})

    def test_return_to_an_earlier_content_is_an_event_and_becomes_current(self):
        self.assertEqual(self.put_at("2026-12-05T08:00:00Z", self.a), "new")
        self.assertEqual(self.put_at("2026-12-05T10:00:00Z", self.b), "revision")
        self.assertEqual(self.put_at("2026-12-05T12:00:00Z", self.a), "reverted")
        self.assertEqual(self.put_at("2026-12-05T13:00:00Z", self.a), "duplicate")
        self.assertEqual(self.store.latest("gse", "forecast", "2026-12-06"), self.a)
        self.assertEqual([e["event"] for e in self.store.events("forecast")], ["first", "changed", "reverted"])
        self.assertEqual(self.store.db.execute("SELECT COUNT(*) FROM records").fetchone()[0], 2)  # content stored once
        self.assertIn("forecast_reverted", self.store.counts()["anomalies"])

    def test_cutoff_selects_the_version_received_by_then_not_by_source_time(self):
        self.put_at("2026-12-05T08:00:00Z", self.a, modified="2026-12-05T07:00:00Z")
        # B arrives after the cutoff although its source stamp claims an earlier time
        self.put_at("2026-12-05T13:00:00Z", self.b, modified="2026-12-05T07:30:00Z")
        self.put_at("2026-12-05T15:00:00Z", self.a)
        at = lambda cutoff: self.store.selected("forecast", cutoff=cutoff).get("2026-12-06")
        self.assertIsNone(at("2026-12-05T07:59:59Z"))
        self.assertEqual(at("2026-12-05T12:00:00Z")["content"], self.a)
        self.assertEqual(at("2026-12-05T12:00:00Z")["available_utc"], "2026-12-05T08:00:00Z")
        self.assertEqual(at("2026-12-05T14:00:00Z")["content"], self.b)
        self.assertEqual(at("2026-12-05T16:00:00Z")["content"], self.a)
        self.assertEqual(self.store.selected("forecast")["2026-12-06"]["content"], self.a)

    def test_store_written_before_events_existed_is_migrated_in_revision_order(self):
        self.put_at("2026-12-05T08:00:00Z", self.a)
        self.put_at("2026-12-05T10:00:00Z", self.b)
        self.store.db.execute("DELETE FROM events")
        self.store.close()
        self.store = Store(self.path)
        self.assertEqual([e["event"] for e in self.store.events("forecast")], ["first", "changed"])
        self.assertEqual(self.store.latest("gse", "forecast", "2026-12-06"), self.b)


class SourceIdentity(unittest.TestCase):
    """A reply is stored only under the key it states; failures are classified (QA P2)."""

    def setUp(self):
        self.temp = TemporaryDirectory()
        self.dir = Path(self.temp.name)
        self.now = datetime(2026, 12, 5, 14, 1)
        self.latest = datetime(2026, 12, 5, 13, 57)

    def tearDown(self):
        self.temp.cleanup()

    def go(self, http, **kw):
        return run("probe", db=self.dir / "live.sqlite", status_path=self.dir / "status.json", http=http, now=self.now,
                   forecast_days=0, **kw)

    def store(self):
        return Store(self.dir / "live.sqlite")

    def test_gse_file_stating_another_slot_is_not_stored_under_the_requested_key(self):
        report = self.go(FakeHTTP(self.latest, wrong_time={"2026-12-05T13:00"}), pipeworx_calls=5)
        c = report["checks"]["gse_slots"]
        self.assertEqual((c["identity_mismatch"], c["source_gaps"]), (1, 0))
        store = self.store()
        self.assertIsNone(store.latest("gse", "actual", "2026-12-05T13:00"))
        detail = json.loads(store.db.execute("SELECT detail FROM anomalies WHERE kind='identity_mismatch'").fetchone()[0])
        self.assertEqual(detail["observed_key"], "2026-12-05T13:03")
        self.assertIsNotNone(store.raw(detail["payload_sha256"]))  # original kept for review
        self.assertEqual(store.selected("actual")["2026-12-05T13:00"]["channel"], "pipeworx")  # labelled fallback
        store.close()

    def test_unparsable_200_and_429_are_not_source_gaps(self):
        http = FakeHTTP(self.latest, garbled={"2026-12-05T13:00"}, throttled={"2026-12-05T13:03"},
                        missing={"2026-12-05T13:06"})
        c = self.go(http, pipeworx_calls=6)["checks"]["gse_slots"]
        self.assertEqual((c["malformed"], c["unreachable"], c["source_gaps"]), (1, 1, 1))
        store = self.store()
        anomalies = store.counts()["anomalies"]
        self.assertEqual((anomalies.get("malformed_payload"), anomalies.get("source_gap")), (1, 1))
        gaps = [k for (k,) in store.db.execute("SELECT key FROM anomalies WHERE kind='source_gap'")]
        self.assertEqual(gaps, ["gse:actual:2026-12-05T13:06"])
        store.close()

    def test_classification(self):
        from src.live.collect import classify
        self.assertEqual(classify({"http_status": 404}), "not_found")
        self.assertEqual(classify({"http_status": 429}), "unreachable")
        self.assertEqual(classify({"http_status": 0}), "unreachable")
        self.assertEqual(classify({"http_status": 403}), "unreachable")
        self.assertEqual(classify({"http_status": 200, "error": "parse: x"}), "malformed")
        self.assertEqual(classify({"http_status": 200, "failure": "identity_mismatch"}), "identity_mismatch")

    def test_pipeworx_reply_for_another_time_is_rejected(self):
        http = FakeHTTP(self.latest, pipeworx_offset=3)
        record, meta = pipeworx.grid_at("2026-12-05T13:00", pipeworx.Budget(2), http)
        self.assertIsNone(record)
        self.assertEqual((meta["failure"], meta["observed_key"]), ("identity_mismatch", "2026-12-05T13:03"))
        report = self.go(http, pipeworx_calls=3)
        store = self.store()
        self.assertEqual(store.counts()["records"].get("pipeworx:actual"), None)
        self.assertGreaterEqual(store.counts()["anomalies"].get("identity_mismatch", 0), 1)
        store.close()
        self.assertTrue(report["pipeworx_errors"])

    def test_forecast_file_stating_another_date_is_reported_not_stored(self):
        other = (date(2026, 12, 4) - gse.EXCEL_EPOCH).days
        fake = {"rows": {"T": [1.0] * 24}, "daily": {"T": 24.0}, "target_serial": float(other)}
        http = FakeHTTP(self.latest, forecast_days={date(2026, 12, 5)})
        with mock.patch.object(gse, "parse_forecast", return_value=dict(fake)):
            report = self.go(http)
        self.assertEqual(report["forecast_failed"], [{"key": "2026-12-05", "class": "identity_mismatch",
                                                      "status": 200, "observed_key": "2026-12-04"}])
        self.assertNotIn("2026-12-05", report["forecast_missing"])
        store = self.store()
        self.assertIsNone(store.latest("gse", "forecast", "2026-12-05"))
        store.close()

    def test_excel_serial_date(self):
        self.assertEqual(gse.forecast_date({"target_serial": 46135.0}), "2026-04-23")


class HourGrid(unittest.TestCase):
    """Completeness needs every expected grid slot, not a count of 20 (QA P3)."""

    def record(self, value, quality="SUB"):
        return {"channel": "gse", "content": {"values": [{"block": "TOTAL CONSUMPTION", "b3": "", "value": value,
                                                          "quality": quality}]}}

    def test_twenty_slots_with_one_off_grid_are_not_complete(self):
        records = {slot_key(datetime(2026, 12, 5, 0, 3) + timedelta(minutes=3 * i)): self.record(1.0) for i in range(19)}
        records["2026-12-05T00:59"] = self.record(9.0)  # off the 3-minute grid
        hour = hourly.aggregate(records, "end")[0]
        self.assertEqual((hour["slots"], hour["complete"], hour["off_grid"]), (19, False, 1))
        self.assertEqual(hour["missing_slots"], ["01:00"])
        self.assertEqual(hour["mean"], 1.0)  # the off-grid value is not used

    def test_quality_changes_and_missing_hours_are_reported(self):
        records = {}
        for i in range(20):
            records[slot_key(datetime(2026, 12, 5, 0, 3) + timedelta(minutes=3 * i))] = self.record(1.0, "NRE" if 5 <= i < 8 else "SUB")
        for i in range(20):
            records[slot_key(datetime(2026, 12, 5, 2, 3) + timedelta(minutes=3 * i))] = self.record(1.0)
        hours = hourly.aggregate(records, "end")
        self.assertEqual(hours[0]["quality_changes"], 2)
        cover = hourly.coverage(records, "end")
        self.assertEqual((cover["complete"], cover["missing"], cover["missing_hours"]), (2, 1, ["2026-12-05 h2"]))


class StorageGuardAndBackup(unittest.TestCase):
    """No write without owner-confirmed persistent storage; versioned backup with a restore test (QA P1, P2)."""

    def setUp(self):
        self.temp = TemporaryDirectory()
        self.dir = Path(self.temp.name)

    def tearDown(self):
        self.temp.cleanup()

    def test_guard_blocks_hosted_runner_temp_paths_and_missing_marker(self):
        db = str(self.dir / "live.sqlite")
        hosted = {"GITHUB_ACTIONS": "true", "RUNNER_KIND": "github-hosted"}
        self.assertFalse(storage.guard(db, hosted, temp_roots=())[0])
        self.assertFalse(storage.guard(db, {"GITHUB_ACTIONS": "true"}, temp_roots=())[0])
        selfhosted = {"GITHUB_ACTIONS": "true", "RUNNER_KIND": "self-hosted", "RUNNER_TEMP": str(self.dir)}
        ok, reason = storage.guard(db, selfhosted, temp_roots=())
        self.assertFalse(ok)
        self.assertIn("RUNNER_TEMP", reason)
        self.assertFalse(storage.guard(db, {}, temp_roots=(str(self.dir),))[0])
        self.assertFalse(storage.guard("relative.sqlite", {}, temp_roots=())[0])
        ok, reason = storage.guard(db, {}, temp_roots=())
        self.assertFalse(ok)
        self.assertIn("marker", reason)
        self.assertFalse((self.dir / "live.sqlite").exists())  # the guard writes nothing

    def test_guard_allows_a_marked_folder_on_a_self_hosted_runner(self):
        (self.dir / storage.MARKER).write_text("confirmed by owner")
        env = {"GITHUB_ACTIONS": "true", "RUNNER_KIND": "self-hosted"}
        self.assertTrue(storage.guard(str(self.dir / "live.sqlite"), env, temp_roots=())[0])
        hosted = dict(env, RUNNER_KIND="github-hosted")
        self.assertFalse(storage.guard(str(self.dir / "live.sqlite"), hosted, temp_roots=())[0])

    def make_store(self):
        path = self.dir / "live.sqlite"
        store = Store(path)
        body = export_xml(datetime(2026, 12, 5, 12, 0), 2000.0)
        meta = {"payload": body, "payload_sha256": __import__("hashlib").sha256(body).hexdigest(), "source_url": "u"}
        store.put("gse", "actual", "2026-12-05T12:00", gse.parse_export(body), meta)
        store.put("gse", "forecast", "2026-12-06", {"rows": {"T": [1.0]}}, {})
        store.put("gse", "forecast", "2026-12-06", {"rows": {"T": [2.0]}}, {})
        store.close()
        return path

    def test_backup_verify_and_restore_round_trip(self):
        path = self.make_store()
        target, manifest = storage.backup(path, self.dir / "backups", now=datetime(2026, 12, 6, 12, 0, tzinfo=timezone.utc))
        self.assertTrue(manifest["verify"]["ok"])
        self.assertEqual(manifest["sha256"], storage.file_sha256(target))
        with self.assertRaises(FileExistsError):  # versioned: never overwritten
            storage.backup(path, self.dir / "backups", now=datetime(2026, 12, 6, 12, 0, tzinfo=timezone.utc))
        restored = self.dir / "restored" / "live.sqlite"
        result = storage.restore(target, restored)
        self.assertEqual((result["ok"], result["records_checked"], result["raw_checked"]), (True, 3, 1))
        original, copy = Store(path), Store(restored)
        self.assertEqual(original.counts(), copy.counts())
        self.assertEqual(copy.latest("gse", "forecast", "2026-12-06"), {"rows": {"T": [2.0]}})
        original.close()
        copy.close()
        with self.assertRaises(FileExistsError):  # restore never overwrites
            storage.restore(target, restored)

    def test_tampered_backup_and_altered_content_are_detected(self):
        path = self.make_store()
        target, _ = storage.backup(path, self.dir / "backups")
        db = __import__("sqlite3").connect(path)
        db.execute("UPDATE records SET content='{}' WHERE kind='actual'")
        db.commit()
        db.close()
        self.assertEqual(storage.verify(path)["records_bad"], 1)
        with open(target, "r+b") as handle:  # flip bytes in the copy
            handle.seek(200)
            handle.write(b"\x00\x01\x02")
        with self.assertRaises(ValueError):
            storage.restore(target, self.dir / "x" / "live.sqlite")


class AuditDecember11(unittest.TestCase):
    """Regression tests for the 2026-12-11 re-audit of PR #8 (P2 x5, P3)."""

    def setUp(self):
        self.temp = TemporaryDirectory()
        self.dir = Path(self.temp.name)
        self.now = datetime(2026, 12, 5, 14, 1)
        self.latest = datetime(2026, 12, 5, 13, 57)

    def tearDown(self):
        os.environ.pop(pipeworx.TOKEN_ENV, None)
        os.environ.pop(pipeworx.CONFIRM_ENV, None)
        self.temp.cleanup()

    def go(self, http, now=None, **kw):
        return run("probe", db=self.dir / "live.sqlite", status_path=self.dir / "status.json", http=http,
                   now=now or self.now, forecast_days=0, **kw)

    # P2 collect: acceptance gates
    def test_fresh_probe_passes_every_gate(self):
        report = self.go(FakeHTTP(self.latest))
        self.assertTrue(report["acceptance"]["passed"], report["acceptance"])
        self.assertEqual(report["status"]["channels"]["gse"]["status"], "ok")

    def test_stale_lag_fails_and_status_is_not_ok(self):
        report = self.go(FakeHTTP(self.latest), now=self.latest + timedelta(minutes=40))
        self.assertIn("lag_within_limit", report["acceptance"]["failed"])
        self.assertEqual(report["status"]["channels"]["gse"]["status"], "stale")
        self.assertEqual(report["status"]["channels"]["gse"]["last_success_utc"], "")
        with mock.patch("src.live.collect.run", return_value=report):
            from src.live import collect
            self.assertEqual(collect.main(["probe"]), 1)

    def test_existence_only_latest_slot_with_all_downloads_failed_fails(self):
        window = {slot_key(self.latest - timedelta(minutes=3 * k)) for k in range(41)}
        report = self.go(FakeHTTP(self.latest, missing=window), pipeworx_calls=0)
        failed = report["acceptance"]["failed"]
        self.assertIn("latest_slot_stored", failed)
        self.assertIn("slot_downloads", failed)
        self.assertEqual(report["status"]["channels"]["gse"]["status"], "down")

    def test_pipeworx_down_alone_is_not_fatal_but_is_reported(self):
        http = FakeHTTP(self.latest, rate_headers=False)  # gateway stops after its first reply
        report = self.go(http)
        self.assertTrue(report["acceptance"]["passed"])
        self.assertFalse(report["acceptance"]["gates"]["comparison_made"]["ok"])

    def test_gse_down_with_fresh_pipeworx_fallback_passes_with_gse_down(self):
        report = self.go(FakeHTTP(self.latest, gse_up=False))
        self.assertTrue(report["acceptance"]["passed"], report["acceptance"])
        self.assertEqual(report["status"]["channels"]["gse"]["status"], "down")

    def test_acceptance_gates_are_the_first_annotation(self):
        import contextlib
        import io
        report = self.go(FakeHTTP(self.latest))
        out = io.StringIO()
        env = {k: v for k, v in os.environ.items() if k != "GITHUB_ACTIONS"}  # same output locally and in CI
        with mock.patch("src.live.collect.run", return_value=report), mock.patch.dict(os.environ, env, clear=True), \
                contextlib.redirect_stdout(out):
            from src.live import collect
            self.assertEqual(collect.main(["probe"]), 0)
        lines = out.getvalue().splitlines()
        self.assertTrue(lines[0].startswith("[notice] Acceptance gates: PASSED"), lines[0])
        self.assertLessEqual(sum(line.startswith("[notice]") for line in lines), 10)

    # P2 store: legacy mislabelled records are quarantined, not selected, not migrated
    def test_legacy_mislabelled_forecast_is_quarantined_without_deletion(self):
        path = self.dir / "legacy.sqlite"
        store = Store(path)
        good = {"date": "2026-12-06", "rows": {"T": [1.0] * 24}}
        store.put("gse", "forecast", "2026-12-06", good, {})
        # simulate a store from before identity checks: a file for 12-07 stored under 12-08, one without identity
        for key, content in (("2026-12-08", {"date": "2026-12-07", "rows": {"T": [9.0] * 24}}),
                             ("2026-12-09", {"rows": {"T": [8.0] * 24}})):
            store.db.execute("INSERT INTO records(channel, kind, key, content_sha256, content, first_seen_utc, "
                             "last_seen_utc, revision) VALUES ('gse','forecast',?,?,?,'t','t',1)",
                             (key, key, json.dumps(content)))
        store.db.execute("DELETE FROM events")
        store.db.execute("DELETE FROM store_meta")
        store.close()
        store = Store(path)
        reasons = {q["key"]: (q["reason"], q["stated_key"]) for q in store.quarantined()}
        self.assertEqual(reasons, {"2026-12-08": ("identity_mismatch", "2026-12-07"),
                                   "2026-12-09": ("identity_unverifiable", "")})
        self.assertEqual(set(store.selected("forecast")), {"2026-12-06"})
        self.assertIsNone(store.latest("gse", "forecast", "2026-12-08"))
        self.assertEqual({e["key"] for e in store.events("forecast")}, {"2026-12-06"})
        self.assertEqual(store.db.execute("SELECT COUNT(*) FROM records").fetchone()[0], 3)  # nothing deleted
        store.close()

    def test_put_refuses_content_stating_another_key(self):
        store = Store(self.dir / "s.sqlite")
        with self.assertRaises(ValueError):
            store.put("gse", "forecast", "2026-12-08", {"date": "2026-12-07", "rows": {}}, {})
        with self.assertRaises(ValueError):
            store.put("gse", "forecast", "2026-12-08", {"target_serial": 46363.0, "rows": {}}, {})  # 2026-12-07
        store.close()

    # P2 pipeworx: strict, fail-closed budget headers and owner confirmation before a token is sent
    def test_incomplete_or_malformed_rate_headers_stop_the_channel(self):
        cases = [{"x-ratelimit-remaining": "40", "x-ratelimit-limit": "50"},                       # no tier
                 {"x-ratelimit-remaining": "40", "x-ratelimit-tier": "free"},                      # no limit
                 {"x-ratelimit-remaining": "forty", "x-ratelimit-limit": "50", "x-ratelimit-tier": "free"},
                 {"x-ratelimit-remaining": "40", "x-ratelimit-limit": "5000", "x-ratelimit-tier": "free"},
                 {"x-ratelimit-remaining": "40", "x-ratelimit-limit": "0", "x-ratelimit-tier": "anonymous"},
                 {"x-ratelimit-remaining": "90", "x-ratelimit-limit": "50", "x-ratelimit-tier": "free"},
                 {"x-ratelimit-remaining": "40", "x-ratelimit-limit": "50", "x-ratelimit-tier": "pro"}]
        for headers in cases:
            budget = pipeworx.Budget(10)
            budget.update(headers)
            self.assertTrue(budget.stopped, headers)
            self.assertFalse(budget.allows(), headers)
        budget = pipeworx.Budget(10)
        budget.update({"x-ratelimit-remaining": "40", "x-ratelimit-limit": "50", "x-ratelimit-tier": "anonymous"})
        self.assertEqual(budget.stopped, "")

    def test_token_is_not_sent_without_owner_confirmation(self):
        os.environ[pipeworx.TOKEN_ENV] = "secret-token-123"
        http = FakeHTTP(self.latest, accept="bearer")
        budget = pipeworx.Budget(2)
        pipeworx.grid_at("2026-12-05T13:00", budget, http)
        self.assertNotIn("Authorization", http.sent_headers[0])
        self.assertNotIn("X-API-Key", http.sent_headers[0])
        self.assertEqual((budget.as_dict()["account_confirmed_free"], budget.auth_mode), (False, "none"))

    # P2 parsers: empty, incomplete, non-finite or duplicate data is refused before storage
    def test_malformed_pipeworx_and_gse_payloads_are_refused(self):
        grid = pipeworx_grid(self.latest, 1500.0)
        empty = dict(grid, blocks=[])
        nan = json.loads(json.dumps(grid))
        nan["blocks"][1]["values"][0]["value"] = "nan"
        dup = json.loads(json.dumps(grid))
        dup["blocks"][1]["values"].append(dup["blocks"][1]["values"][0])
        for payload in (empty, nan, dup):
            with self.assertRaises(ValueError):
                pipeworx.normalise_grid(payload)
        fc = forecast_payload(date(2026, 12, 6))
        inf = json.loads(json.dumps(fc))
        inf["rows"][0]["hourly"][3]["mwh"] = "inf"
        repeated = json.loads(json.dumps(fc))
        repeated["rows"].append(repeated["rows"][0])
        for payload in (dict(fc, rows=[]), inf, repeated):
            with self.assertRaises(ValueError):
                pipeworx.normalise_forecast(payload)
        header = [["46362"], ["Organization", "Daily"] + [str(h) for h in range(1, 25)]]
        short = header + [["Total", 100.0] + [1.0] * 23]
        blank = header + [["Total", 100.0] + [1.0] * 23 + [""]]
        twice = header + [["Total", 24.0] + [1.0] * 24] * 2
        nan_row = header + [["Total", 24.0] + [float("nan")] + [1.0] * 23]
        for rows in (short, blank, twice, nan_row, header):
            with self.assertRaises(ValueError):
                gse.parse_forecast_rows(rows)
        self.assertEqual(len(gse.parse_forecast_rows(header + [["Total", 24.0] + [1.0] * 24])["rows"]["Total"]), 24)
        bad_xml = export_xml(self.latest, 1500.0).replace(b"VALUE='1500", b"VALUE='nan")
        with self.assertRaises(ValueError):
            gse.parse_export(bad_xml)

    # P2 storage: manifest required, referential integrity checked
    def make_store(self):
        path = self.dir / "live.sqlite"
        store = Store(path)
        body = export_xml(datetime(2026, 12, 5, 12, 0), 2000.0)
        meta = {"payload": body, "payload_sha256": __import__("hashlib").sha256(body).hexdigest(), "source_url": "u"}
        store.put("gse", "actual", "2026-12-05T12:00", gse.parse_export(body), meta)
        store.close()
        return path

    def test_restore_requires_the_manifest(self):
        target, _ = storage.backup(self.make_store(), self.dir / "backups")
        Path(str(target) + ".json").unlink()
        with self.assertRaises(ValueError):
            storage.restore(target, self.dir / "r" / "live.sqlite")
        self.assertFalse((self.dir / "r" / "live.sqlite").exists())

    def test_dangling_payload_and_event_key_mismatch_fail_verification(self):
        path = self.make_store()
        self.assertTrue(storage.verify(path)["ok"])
        db = __import__("sqlite3").connect(path)
        db.execute("DELETE FROM raw_payloads")
        db.commit()
        result = storage.verify(path)
        self.assertFalse(result["ok"])
        self.assertEqual(result["dangling_payload_refs"], 1)
        path2 = self.dir / "two.sqlite"
        Store(path2).close()
        store = Store(path2)
        store.put("gse", "forecast", "2026-12-06", {"date": "2026-12-06", "rows": {}}, {})
        store.db.execute("UPDATE events SET key='2026-12-07'")
        store.close()
        self.assertEqual(storage.verify(path2)["event_record_mismatch"], 1)
        db.execute("DROP TABLE events")
        db.commit()
        db.close()
        self.assertIn("unsupported", storage.verify(path)["schema"])

    # P3 status view: a cached OK goes stale
    def test_old_status_or_old_data_is_shown_as_stale_not_ok(self):
        status = {"updated_utc": "2026-12-05T08:00:00Z", "priority": ["gse"], "channels": {
            "gse": {"status": "ok", "last_success_utc": "2026-12-05T08:00:00Z", "latest_actual_slot": "2026-12-05T11:57"}}}
        now = datetime(2026, 12, 5, 10, 0, tzinfo=timezone.utc)
        self.assertEqual(status_view.rows(status, False, now)[0]["state"], "stale")
        fresh = dict(status, updated_utc="2026-12-05T09:58:00Z")
        self.assertEqual(status_view.rows(fresh, False, now)[0]["state"], "stale")  # data 2 h old
        fresh["channels"]["gse"]["latest_actual_slot"] = "2026-12-05T13:57"
        self.assertEqual(status_view.rows(fresh, False, now)[0]["state"], "ok")




class AuditDecember12(unittest.TestCase):
    """QA 2026-12-12 (P2): the stored and freshness gates must judge the same record."""

    class Stored:
        def __init__(self, *pairs):
            self.pairs = set(pairs)

        def latest(self, channel, kind, key):
            return {"key": key} if (channel, key) in self.pairs else None

    def report(self, fallback_keys, lag=3.0, latest="2026-12-05T13:57"):
        return {"checks": {"latest_slot": latest, "lag_minutes_vs_clock": lag, "clock_local": "2026-12-05T14:00",
                           "gse_slots": {"new": 1, "failed": 1}},
                "fallback_used": [{"kind": "actual", "key": k, "channel": "pipeworx"} for k in fallback_keys],
                "comparisons": []}

    def gates(self, report, store):
        from src.live.collect import acceptance
        return acceptance(report, store)

    def test_qa_reproduction_old_fallback_with_fresh_unstored_gse_label_fails(self):
        report = self.report(["2026-12-04T13:57"])  # GSE payload not stored; day-old fallback stored
        gates = self.gates(report, self.Stored(("pipeworx", "2026-12-04T13:57")))
        self.assertTrue(gates["latest_slot_stored"]["ok"])
        self.assertFalse(gates["lag_within_limit"]["ok"], gates["lag_within_limit"])
        self.assertEqual(report["checks"]["accepted_candidate"]["key"], "2026-12-04T13:57")
        self.assertEqual(report["checks"]["accepted_candidate"]["lag_minutes"], 24 * 60 + 3)

    def test_fresh_stored_fallback_is_the_candidate_and_passes(self):
        report = self.report(["2026-12-04T13:57", "2026-12-05T13:54"])
        store = self.Stored(("pipeworx", "2026-12-04T13:57"), ("pipeworx", "2026-12-05T13:54"))
        gates = self.gates(report, store)
        self.assertTrue(gates["lag_within_limit"]["ok"])
        self.assertEqual(report["checks"]["accepted_candidate"],
                         {"channel": "pipeworx", "key": "2026-12-05T13:54", "lag_minutes": 6.0})

    def test_stored_gse_record_is_preferred_and_judged_on_its_own_lag(self):
        report = self.report(["2026-12-05T13:54"])
        store = self.Stored(("gse", "2026-12-05T13:57"), ("pipeworx", "2026-12-05T13:54"))
        self.assertTrue(self.gates(report, store)["lag_within_limit"]["ok"])
        self.assertEqual(report["checks"]["accepted_candidate"]["channel"], "gse")

    def test_negative_or_missing_lag_fails(self):
        for lag in (-1.0, None):
            report = self.report([], lag=lag)
            gates = self.gates(report, self.Stored(("gse", "2026-12-05T13:57")))
            self.assertFalse(gates["lag_within_limit"]["ok"], lag)

    def test_future_fallback_slot_fails(self):
        report = self.report(["2026-12-05T14:30"])
        gates = self.gates(report, self.Stored(("pipeworx", "2026-12-05T14:30")))
        self.assertFalse(gates["lag_within_limit"]["ok"])

    def test_nothing_stored_fails_both(self):
        gates = self.gates(self.report(["2026-12-05T13:54"]), self.Stored())
        self.assertFalse(gates["latest_slot_stored"]["ok"])
        self.assertFalse(gates["lag_within_limit"]["ok"])


class AuditDecember12Health(unittest.TestCase):
    """QA 2026-12-12 final (P2): GSE health is judged on GSE's own record, not on acceptance."""

    def state(self, candidate, slot_downloads_ok=True, latest="2026-12-05T13:57", lag_ok=True):
        from src.live.collect import gse_state
        gates = {"latest_slot_found": {"ok": True, "fatal": True}, "latest_slot_stored": {"ok": True, "fatal": True},
                 "lag_within_limit": {"ok": lag_ok, "fatal": True},
                 "slot_downloads": {"ok": slot_downloads_ok, "fatal": True},
                 "comparison_made": {"ok": True, "fatal": False}}
        report = {"checks": {"latest_slot": latest, "accepted_candidate": candidate}}
        return gse_state(gates, report)

    def test_qa_reproduction_pipeworx_failover_is_not_reported_as_gse_ok(self):
        # latest GSE label without payload; six-minute-old Pipeworx record accepted; acceptance passes
        state, failed = self.state({"channel": "pipeworx", "key": "2026-12-05T13:54", "lag_minutes": 6.0})
        self.assertEqual(state, "degraded")
        self.assertIn("gse_latest_payload_not_stored", failed)

    def test_failover_with_no_gse_download_at_all_is_down(self):
        state, _ = self.state({"channel": "pipeworx", "key": "2026-12-05T13:54", "lag_minutes": 6.0},
                              slot_downloads_ok=False)
        self.assertEqual(state, "down")

    def test_gse_record_accepted_is_ok_and_stale_when_old(self):
        gse = {"channel": "gse", "key": "2026-12-05T13:57", "lag_minutes": 3.0}
        self.assertEqual(self.state(gse)[0], "ok")
        self.assertEqual(self.state(dict(gse, lag_minutes=40.0), lag_ok=False)[0], "stale")

    def test_no_gse_label_is_down(self):
        self.assertEqual(self.state(None, latest=None)[0], "down")


class FailoverEndToEnd(unittest.TestCase):
    """CENTRAL 2026-12-12: end-to-end through run(): a missing or malformed latest GSE payload with a
    fresh Pipeworx fallback reports GSE truthfully (never ok); a later healthy run recovers to ok."""

    def setUp(self):
        self.temp = TemporaryDirectory()
        self.dir = Path(self.temp.name)
        self.now = datetime(2026, 12, 5, 14, 1)
        self.latest = datetime(2026, 12, 5, 13, 57)

    def tearDown(self):
        self.temp.cleanup()

    def go(self, http, now):
        return run("probe", db=self.dir / "live.sqlite", status_path=self.dir / "status.json", http=http,
                   now=now, forecast_days=0)

    def check_failover(self, **broken):
        report = self.go(FakeHTTP(self.latest, **broken), self.now)
        gse = report["status"]["channels"]["gse"]
        candidate = report["checks"].get("accepted_candidate") or {}
        self.assertNotEqual(gse["status"], "ok", (broken, candidate))
        self.assertIn(gse["status"], ("degraded", "down"))
        # the run itself passes, on a validated fresh Pipeworx record; GSE's state is reported apart
        self.assertTrue(report["acceptance"]["passed"], report["acceptance"]["failed"])
        self.assertEqual(report["acceptance"]["accepted_channel"], "pipeworx")
        self.assertEqual(candidate.get("key"), slot_key(self.latest))
        self.assertLessEqual(candidate["lag_minutes"], 15)
        self.assertNotIn("gse_latest_payload_not_stored", report["acceptance"]["failed"])
        self.assertIn("gse_latest_payload_not_stored", gse["failed_gates"])
        self.assertEqual(gse["last_success_utc"], "")
        return report

    def test_missing_latest_gse_payload_with_fresh_fallback(self):
        report = self.check_failover(missing={slot_key(self.latest)})
        self.assertEqual(report["status"]["channels"]["gse"]["status"], "degraded")

    def test_malformed_latest_gse_payload_with_fresh_fallback(self):
        report = self.check_failover(garbled={slot_key(self.latest)})
        self.assertEqual(report["status"]["channels"]["gse"]["status"], "degraded")

    def test_wrong_time_latest_gse_payload_is_not_ok(self):
        report = self.check_failover(wrong_time={slot_key(self.latest)})
        self.assertEqual(report["status"]["channels"]["gse"]["status"], "degraded")

    def test_older_404_slots_keep_source_gap_evidence_without_fallback(self):
        older = slot_key(self.latest - timedelta(minutes=30))
        report = self.go(FakeHTTP(self.latest, missing={older}), self.now)
        self.assertTrue(report["acceptance"]["passed"])
        self.assertEqual(report["acceptance"]["accepted_channel"], "gse")
        # a failed slot inside the window marks GSE degraded (existing rule), never a fallback
        self.assertEqual(report["status"]["channels"]["gse"]["status"], "degraded")
        self.assertNotIn(older, [f["key"] for f in report["fallback_used"] if f["kind"] == "actual"])

    def test_recovery_after_failover_returns_gse_to_ok(self):
        first = self.check_failover(missing={slot_key(self.latest)})
        self.assertEqual(first["status"]["channels"]["gse"]["last_success_utc"], "")
        later_latest = self.latest + timedelta(minutes=3)
        second = self.go(FakeHTTP(later_latest), later_latest + timedelta(minutes=4))
        self.assertTrue(second["acceptance"]["passed"], second["acceptance"])
        self.assertEqual(second["checks"]["accepted_candidate"]["channel"], "gse")
        self.assertEqual(second["status"]["channels"]["gse"]["status"], "ok")
        self.assertNotEqual(second["status"]["channels"]["gse"]["last_success_utc"], "")


if __name__ == "__main__":
    unittest.main()
