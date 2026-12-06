"""Live channels on a fake HTTP layer with synthetic payloads (no network, no GSE data)."""
from datetime import date, datetime, timedelta, timezone
import json
import os
from pathlib import Path
from tempfile import TemporaryDirectory
import unittest
from urllib.parse import unquote

from src.live import compare, floor_slot, gse, hourly, pipeworx, slot_key, status_view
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
                 missing=(), broken=(), tier="anonymous", rate_headers=True, accept=None, reject_with=401):
        self.latest, self.retention, self.gse_up, self.shift = latest, retention_days, gse_up, pipeworx_shift
        self.forecast_days = forecast_days or set()
        self.missing, self.broken = set(missing), set(broken)  # slot keys: 404 / 503 at GSE
        self.tier, self.rate_headers = tier, rate_headers
        self.accept, self.reject_with = accept, reject_with  # which auth header form the gateway honours
        self.calls, self.remaining, self.sent_headers = [], 50, []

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
            return Response(url, 200, headers, json.dumps(pipeworx_grid(moment, self.value(moment) + self.shift)).encode())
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
        self.assertEqual(self.store.put("gse", "actual", "k", self.record, {}), "new")
        self.assertEqual(self.store.put("gse", "actual", "k", self.record, {}), "duplicate")
        changed = json.loads(json.dumps(self.record))
        changed["values"][0]["value"] = 2.0
        self.assertEqual(self.store.put("gse", "actual", "k", changed, {}), "revision")
        rows = self.store.db.execute("SELECT revision, seen_count FROM records ORDER BY revision").fetchall()
        self.assertEqual(rows, [(1, 2), (2, 1)])
        self.assertEqual(self.store.counts()["anomalies"], {"revision": 1})
        self.assertEqual(self.store.latest("gse", "actual", "k")["values"][0]["value"], 2.0)

    def test_original_payload_is_kept_once_and_restorable(self):
        body = export_xml(datetime(2026, 12, 5, 12, 0), 2000.0)
        meta = {"payload": body, "payload_sha256": __import__("hashlib").sha256(body).hexdigest(), "source_url": "u"}
        self.store.put("gse", "actual", "k", self.record, meta)
        self.store.put("gse", "actual", "k", self.record, meta)
        self.assertEqual(self.store.raw(meta["payload_sha256"]), body)
        self.assertEqual(self.store.db.execute("SELECT COUNT(*) FROM raw_payloads").fetchone()[0], 1)

    def test_selected_prefers_gse_and_falls_back_to_pipeworx_with_label(self):
        self.store.put("pipeworx", "actual", "a", self.record, {})
        self.store.put("gse", "actual", "a", self.record, {})
        self.store.put("pipeworx", "actual", "b", self.record, {})
        selected = self.store.selected("actual")
        self.assertEqual({k: v["channel"] for k, v in selected.items()}, {"a": "gse", "b": "pipeworx"})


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
    def tearDown(self):
        os.environ.pop(pipeworx.TOKEN_ENV, None)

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
        self.assertIn("not a known free tier", budget.stopped)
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
        status = {"priority": ["gse", "pipeworx"], "channels": {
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


if __name__ == "__main__":
    unittest.main()
