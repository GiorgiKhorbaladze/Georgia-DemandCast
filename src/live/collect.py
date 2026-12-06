"""Collect actual 3-minute data and day-ahead forecasts from both channels.

    python -m src.live.collect probe   [--report probe.json] [--pipeworx-calls 3]
    python -m src.live.collect collect [--days 1] [--forecast-days 7] [--pipeworx-calls 5] [--refresh]

GSE (channel A) is primary. Pipeworx (channel B) is used (1) to cross-check a few
slots and the forecast, and (2) as fallback for slots GSE cannot serve, within the
anonymous daily budget. Every record keeps its channel; differences become anomalies.
Outputs: data/live/live.sqlite and data/live/status.json (both ignored by Git).
"""
import argparse
from concurrent.futures import ThreadPoolExecutor
from datetime import date, datetime, timedelta
import json
import os
from pathlib import Path
import sys

from src.live import TBILISI, now_tbilisi, slot_key
from src.live import compare, gse, hourly, pipeworx
from src.live.http import request
from src.live.store import ROOT, Store, utcnow

STATUS = ROOT / "data/live/status.json"
WORKERS = 4  # polite concurrency towards admin.gse.com.ge


def annotate(level, title, message):
    """GitHub Actions annotation when running in Actions; plain line otherwise."""
    if os.environ.get("GITHUB_ACTIONS") == "true":
        def esc(text, prop=False):
            text = str(text).replace("%", "%25").replace("\r", "%0D").replace("\n", "%0A")
            return text.replace(":", "%3A").replace(",", "%2C") if prop else text
        print(f"::{level} title={esc(title, True)}::{esc(message)}")
    else:
        print(f"[{level}] {title}: {message}")


def slots_between(start, end):
    moment, out = start, []
    while moment <= end:
        out.append(moment)
        moment += timedelta(minutes=3)
    return out


def store_actual(store, channel, record, meta, stats):
    outcome = store.put(channel, "actual", record["slot"], record, meta)
    stats[outcome] = stats.get(outcome, 0) + 1


def fetch_gse_slots(store, moments, refresh, stats, http=request):
    """Fetch slots from GSE; returns the slot keys GSE could not serve."""
    existing = {k for (k,) in store.db.execute("SELECT DISTINCT key FROM records WHERE channel='gse' AND kind='actual'")}
    todo = [m for m in moments if refresh or slot_key(m) not in existing]
    failed = []
    with ThreadPoolExecutor(WORKERS) as pool:
        for moment, (record, meta) in zip(todo, pool.map(lambda m: gse.fetch_slot(m, http), todo)):
            store.log("gse", "actual", slot_key(moment), meta, record is not None)
            if record is None:
                failed.append((slot_key(moment), meta))
            else:
                record_meta = dict(meta)
                record["file_lag_s"] = gse.lag_seconds(record, meta)
                store_actual(store, "gse", record, record_meta, stats)
    return failed


def cross_check(store, keys, budget, report, http=request):
    for key in keys:
        theirs, meta = pipeworx.grid_at(key, budget, http)
        store.log("pipeworx", "actual", key, meta, theirs is not None)
        if theirs is None:
            report["pipeworx_errors"].append({"key": key, "error": meta.get("error"), "status": meta.get("http_status")})
            continue
        store.put("pipeworx", "actual", key, theirs, meta)
        ours = store.latest("gse", "actual", key)
        if ours is None:
            continue
        issues = compare.compare_actual(ours, theirs)
        note = compare.unit_note(theirs)
        if note:
            store.anomaly("unit_claim", "pipeworx:actual", note)
        for issue in issues:
            store.anomaly("channel_mismatch", f"actual:{key}", issue)
        report["comparisons"].append({"kind": "actual", "key": key, "differences": len(issues),
                                      "fields": sorted({i["field"] for i in issues})})


def collect_forecasts(store, days, budget, compare_day, report, http=request):
    latest = None
    for day in days:
        record, meta = gse.fetch_forecast(day, http)
        store.log("gse", "forecast", day.isoformat(), meta, record is not None)
        if record is None:
            report["forecast_missing"].append(day.isoformat())
            continue
        record["last_modified_utc"] = meta.get("last_modified_utc", "")
        store.put("gse", "forecast", day.isoformat(), record, meta)
        latest = day.isoformat()
    if compare_day:
        theirs, meta = pipeworx.forecast(compare_day, budget, http)
        store.log("pipeworx", "forecast", compare_day.isoformat(), meta, theirs is not None)
        if theirs is not None:
            store.put("pipeworx", "forecast", compare_day.isoformat(), theirs, meta)
            ours = store.latest("gse", "forecast", compare_day.isoformat())
            if ours is None:
                report["fallback_used"].append({"kind": "forecast", "key": compare_day.isoformat(), "channel": "pipeworx"})
            else:
                issues = compare.compare_forecast(ours, theirs)
                for issue in issues:
                    store.anomaly("channel_mismatch", f"forecast:{compare_day.isoformat()}", issue)
                report["comparisons"].append({"kind": "forecast", "key": compare_day.isoformat(), "differences": len(issues),
                                              "fields": sorted({i["field"] for i in issues})})
        else:
            report["pipeworx_errors"].append({"key": f"forecast {compare_day}", "error": meta.get("error"),
                                              "status": meta.get("http_status")})
    return latest


def write_status(path, channels):
    path = Path(path)
    previous = json.loads(path.read_text()) if path.exists() else {}
    for name, info in channels.items():
        old = previous.get("channels", {}).get(name, {})
        if not info.get("last_success_utc"):
            info["last_success_utc"] = old.get("last_success_utc", "")
            info.setdefault("latest_actual_slot", old.get("latest_actual_slot", ""))
    status = {"updated_utc": utcnow(), "priority": ["gse", "pipeworx"], "channels": channels,
              "notes": "Slot times are Tbilisi local (UTC+4). Unit and interval convention UNCONFIRMED."}
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(json.dumps(status, indent=2, ensure_ascii=False))
    return status


def run(mode, days=1, forecast_days=7, pipeworx_calls=3, refresh=False, db=None, status_path=STATUS, http=request,
        now=None):
    now = now or now_tbilisi()
    store = Store(db) if db else Store()
    budget = pipeworx.Budget(pipeworx_calls)
    report = {"mode": mode, "run_at_utc": utcnow(), "now_tbilisi": now.strftime("%Y-%m-%dT%H:%M"),
              "checks": {}, "comparisons": [], "pipeworx_errors": [], "fallback_used": [], "forecast_missing": []}
    stats = {}
    gse_info = {"last_attempt_utc": utcnow(), "last_success_utc": "", "status": "down", "error": ""}
    pw_info = {"last_attempt_utc": utcnow(), "last_success_utc": "", "status": "not used", "error": ""}

    # 1, 5: newest slot and publication lag
    latest = gse.latest_slot(now, http=http)
    report["checks"]["latest_slot"] = slot_key(latest) if latest else None
    if latest:
        report["checks"]["lag_minutes_vs_clock"] = (now - latest).total_seconds() / 60
    # 2: retention window
    start, probes = gse.retention_start(now, http=http)
    report["checks"]["retention_start"] = start.isoformat() if start else None
    report["checks"]["retention_probes"] = probes

    # 1, 4, 6: slots (probe: last two hours; collect: N days back within retention)
    if latest:
        first = latest - (timedelta(hours=2) if mode == "probe" else timedelta(days=days))
        if start:
            first = max(first, datetime.combine(start, datetime.min.time()))
        failed = fetch_gse_slots(store, slots_between(first, latest), refresh, stats, http)
        report["checks"]["gse_slots"] = dict(stats, failed=len(failed))
        gse_info.update(status="ok" if not failed else "degraded", last_success_utc=utcnow(),
                        latest_actual_slot=slot_key(latest), actual_lag_minutes=report["checks"]["lag_minutes_vs_clock"])
        # fallback for slots GSE could not serve (non-404 failures first)
        for key, meta in failed:
            if not budget.allows():
                break
            record, pmeta = pipeworx.grid_at(key, budget, http)
            store.log("pipeworx", "actual", key, pmeta, record is not None)
            if record is not None:
                store.put("pipeworx", "actual", key, record, pmeta)
                report["fallback_used"].append({"kind": "actual", "key": key, "channel": "pipeworx",
                                                "gse_status": meta.get("http_status")})
    else:
        gse_info["error"] = "no slot found in the look-back window"
        record, pmeta = pipeworx.grid_now(budget, http)
        store.log("pipeworx", "actual", "now", pmeta, record is not None)
        if record is not None:
            store.put("pipeworx", "actual", record["slot"], record, pmeta)
            report["fallback_used"].append({"kind": "actual", "key": record["slot"], "channel": "pipeworx"})
            pw_info["latest_actual_slot"] = record["slot"]

    # 3: forecasts (yesterday-N .. tomorrow), cross-check tomorrow
    today = now.date()
    days_list = [today + timedelta(days=d) for d in range(-forecast_days, 2)]
    first_forecast, fprobes = gse.forecast_history_start(today, http=http)
    report["checks"]["forecast_history_start"] = first_forecast.isoformat() if first_forecast else None
    report["checks"]["forecast_history_probes"] = fprobes
    report["checks"]["forecast_latest"] = collect_forecasts(store, days_list, budget, today + timedelta(days=1), report, http)

    # cross-check one recent GSE slot on Pipeworx
    if latest:
        cross_check(store, [slot_key(latest - timedelta(minutes=30))], budget, report, http)

    # 4, 6: quality and hourly aggregation of the last complete hours
    selected = store.selected("actual")
    for convention in ("end", "start"):
        hours = [h for h in hourly.aggregate(selected, convention) if h["complete"]]
        # values stay in the private store; the report carries counts and quality only
        report["checks"][f"hourly_{convention}"] = [{k: v for k, v in h.items() if k != "mean"} for h in hours[-2:]]
    quality = {}
    for item in selected.values():
        for v in item["content"]["values"]:
            if v["block"] == "TOTAL CONSUMPTION":
                quality[v["quality"]] = quality.get(v["quality"], 0) + 1
    report["checks"]["consumption_quality"] = quality
    lags = [i["content"].get("file_lag_s") for i in selected.values() if i["content"].get("file_lag_s") is not None]
    if lags:
        lags.sort()
        report["checks"]["file_lag_seconds"] = {"min": lags[0], "median": lags[len(lags) // 2], "max": lags[-1], "n": len(lags)}

    # 7: terms as published
    resp = http(f"{gse.BASE}/api/en/translations")
    try:
        report["checks"]["gse_rights_text"] = resp.json().get("data", {}).get("rights", "") if resp.ok else f"HTTP {resp.status}"
    except ValueError:
        report["checks"]["gse_rights_text"] = "unreadable"

    pw_ok = store.db.execute("SELECT COUNT(*) FROM fetch_log WHERE channel='pipeworx' AND ok=1 AND at_utc>=?",
                             (report["run_at_utc"],)).fetchone()[0]
    pw_info["budget"] = budget.as_dict()
    if budget.used:
        pw_info["status"] = "ok" if pw_ok and not report["pipeworx_errors"] else ("degraded" if pw_ok else "down")
        pw_info["last_success_utc"] = utcnow() if pw_ok else ""
        if report["pipeworx_errors"]:
            pw_info["error"] = str(report["pipeworx_errors"][0])[:200]
    report["store"] = store.counts()
    report["pipeworx_budget"] = budget.as_dict()
    status = write_status(status_path, {"gse": gse_info, "pipeworx": pw_info})
    report["status"] = status
    store.close()
    return report


def main(argv=None):
    parser = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    parser.add_argument("mode", choices=["probe", "collect"])
    parser.add_argument("--days", type=float, default=1)
    parser.add_argument("--forecast-days", type=int, default=7)
    parser.add_argument("--pipeworx-calls", type=int, default=3)
    parser.add_argument("--refresh", action="store_true")
    parser.add_argument("--db", type=Path)
    parser.add_argument("--status", type=Path, default=STATUS)
    parser.add_argument("--report", type=Path)
    args = parser.parse_args(argv)
    report = run(args.mode, args.days, args.forecast_days, args.pipeworx_calls, args.refresh, args.db, args.status)
    c = report["checks"]
    annotate("notice" if c.get("latest_slot") else "error", "GSE 3-minute actuals",
             f"latest slot {c.get('latest_slot')}, lag vs clock {c.get('lag_minutes_vs_clock')} min, slots {c.get('gse_slots')}")
    annotate("notice", "GSE retention", f"earliest 12:00 slot on {c.get('retention_start')} ({c.get('retention_probes')} probes)")
    annotate("notice" if c.get("forecast_latest") else "warning", "GSE day-ahead forecast",
             f"latest target date {c.get('forecast_latest')}; earliest found {c.get('forecast_history_start')} "
             f"(weekly scan refined daily; gaps exist); missing in window {report['forecast_missing']}")
    annotate("notice", "QUALITY (TOTAL CONSUMPTION)", json.dumps(c.get("consumption_quality")))
    annotate("notice", "File lag in seconds (Last-Modified minus slot label)", json.dumps(c.get("file_lag_seconds")))
    for conv in ("end", "start"):
        h = c.get(f"hourly_{conv}") or []
        annotate("notice", f"Hourly aggregation {conv}-labelled UNCONFIRMED",
                 "; ".join(f"{x['date']} h{x['hour_label']}: n={x['slots']} ACT share={x['act_share']:.2f}" for x in h) or "none")
    annotate("notice", "Terms", f"GSE footer: {c.get('gse_rights_text')}; Pipeworx anonymous budget {report['pipeworx_budget']}")
    for comp in report["comparisons"]:
        annotate("warning" if comp["differences"] else "notice", f"GSE vs Pipeworx {comp['kind']} {comp['key']}",
                 f"{comp['differences']} differences")
    for err in report["pipeworx_errors"]:
        annotate("warning", "Pipeworx", json.dumps(err)[:300])
    if args.report:
        args.report.write_text(json.dumps(report, indent=2, ensure_ascii=False, default=str))
    both_down = not c.get("latest_slot") and not report["fallback_used"]
    return 1 if both_down else 0


if __name__ == "__main__":
    sys.exit(main())
