"""Collect actual 3-minute data and day-ahead forecasts from both channels.

    python -m src.live.collect probe      [--report probe.json] [--pipeworx-calls 3]
    python -m src.live.collect collect    [--days 30] [--forecast-days 7] [--max-fetch 2000] [--forecast-history]
    python -m src.live.collect crosscheck [--sample-actual 30] [--sample-forecast 5] [--pipeworx-calls 40]

GSE (channel A) is primary. Pipeworx (channel B) is used (1) to cross-check slots and
forecasts, and (2) as labelled fallback, within a call budget. Each failed fetch has one class:
- not_found          HTTP 404/410: the file was not served at retrieval time. Inside the
                     window this is recorded as `source_gap`, which is evidence about that
                     moment only, not proof that GSE never published it. Pipeworx relays the
                     same files, so it is not asked;
- expired_at_edge    not_found within BOUNDARY_MARGIN of the retention edge;
- unreachable        no reply, HTTP 5xx, 429, 408 or another refusal: fallback to Pipeworx;
- malformed          HTTP 200 that cannot be parsed: anomaly, original kept, fallback;
- identity_mismatch  the file states another slot or date than requested: anomaly,
                     original kept, never stored under the requested key, fallback.
Pipeworx relays GSE, so agreement between the channels is not independent validation.
Every record keeps its channel; differences become anomalies; nothing is overwritten.
Gap recovery: `collect` fetches every slot of the window that is not stored yet, oldest
first (oldest slots leave GSE's ~30-day window first), up to --max-fetch per run.
Outputs: data/live/live.sqlite and data/live/status.json (both ignored by Git).

Acceptance gates (probe and collect; the run fails, exit 1, if a fatal gate fails):
- fatal  latest_slot_found     GSE names a newest slot (or a labelled Pipeworx fallback was stored);
- fatal  latest_slot_stored    that slot was downloaded, parsed and stored, not only seen to exist;
- fatal  lag_within_limit      newest slot is at most MAX_LAG_MINUTES behind the clock;
- fatal  slot_downloads        not every attempted slot download failed;
- warn   comparison_made       at least one GSE vs Pipeworx comparison (Pipeworx is optional:
                               its downtime alone never fails a run whose GSE data validated).
The channel status says 'ok' only when every fatal gate passed; otherwise 'stale', 'degraded'
or 'down', with the failed gates listed. last_success_utc moves only on a passing run.
"""
import argparse
from concurrent.futures import ThreadPoolExecutor
from datetime import datetime, timedelta, timezone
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
BOUNDARY_MARGIN = timedelta(hours=1)  # slots this close to the retention edge may expire during a run
FORECAST_AHEAD = 3  # files for Saturday to Monday appear on Friday
MAX_LAG_MINUTES = 15  # newest 3-minute slot older than this is stale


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


def stored_keys(store, channel="gse", kind="actual"):
    return {k for (k,) in store.db.execute("SELECT DISTINCT key FROM records WHERE channel=? AND kind=?", (channel, kind))}


FAILURES = ("not_found", "unreachable", "malformed", "identity_mismatch")
FALLBACK = {"unreachable", "malformed", "identity_mismatch"}


def classify(meta):
    """One failure class per failed fetch (see the module docstring)."""
    if meta.get("failure") in ("malformed", "identity_mismatch"):
        return meta["failure"]
    status = meta.get("http_status") or 0
    if status in (404, 410):
        return "not_found"
    if 200 <= status < 300:
        return "malformed"  # a 2xx reply without a usable record
    return "unreachable"


def note_failure(store, channel, kind, key, meta):
    """Keep the original of a malformed or mislabelled reply and record why it was not stored."""
    cls = classify(meta)
    if cls in ("malformed", "identity_mismatch"):
        store.keep_raw(meta)
        store.anomaly("malformed_payload" if cls == "malformed" else "identity_mismatch", f"{channel}:{kind}:{key}",
                      {"http_status": meta.get("http_status"), "error": str(meta.get("error", ""))[:200],
                       "observed_key": meta.get("observed_key", ""), "payload_sha256": meta.get("payload_sha256", "")})
    return cls


def fetch_gse_slots(store, moments, refresh, stats, http=request, max_fetch=None):
    """Fetch missing slots from GSE, oldest first. Returns (failed [(key, meta)], deferred by the cap)."""
    existing = set() if refresh else stored_keys(store)
    todo = sorted(m for m in moments if slot_key(m) not in existing)
    deferred = len(todo) - max_fetch if max_fetch and len(todo) > max_fetch else 0
    todo = todo[:max_fetch] if max_fetch else todo
    failed = []
    with ThreadPoolExecutor(WORKERS) as pool:
        for moment, (record, meta) in zip(todo, pool.map(lambda m: gse.fetch_slot(m, http), todo)):
            key = slot_key(moment)
            store.log("gse", "actual", key, meta, record is not None)
            if record is None:
                note_failure(store, "gse", "actual", key, meta)
                failed.append((key, meta))
                continue
            outcome = store.put("gse", "actual", key, record, meta)
            stats[outcome] = stats.get(outcome, 0) + 1
    return failed, deferred


def compare_actual_key(store, key, budget, report, http=request):
    theirs, meta = pipeworx.grid_at(key, budget, http)
    store.log("pipeworx", "actual", key, meta, theirs is not None)
    if theirs is None:
        note_failure(store, "pipeworx", "actual", key, meta)
        report["pipeworx_errors"].append({"key": key, "error": meta.get("error"), "status": meta.get("http_status")})
        return
    store.put("pipeworx", "actual", key, theirs, meta)
    note = compare.unit_note(theirs)
    if note:
        store.anomaly("unit_claim", "pipeworx:actual", note)
    ours = store.latest("gse", "actual", key)
    if ours is None:
        return
    issues = compare.compare_actual(ours, theirs)
    for issue in issues:
        store.anomaly("channel_mismatch", f"actual:{key}", issue)
    report["comparisons"].append({"kind": "actual", "key": key, "differences": len(issues),
                                  "fields": sorted({i["field"] for i in issues})})


def compare_forecast_day(store, day, budget, report, http=request):
    theirs, meta = pipeworx.forecast(day, budget, http)
    store.log("pipeworx", "forecast", day.isoformat(), meta, theirs is not None)
    if theirs is None:
        note_failure(store, "pipeworx", "forecast", day.isoformat(), meta)
        report["pipeworx_errors"].append({"key": f"forecast {day}", "error": meta.get("error"), "status": meta.get("http_status")})
        return
    store.put("pipeworx", "forecast", day.isoformat(), theirs, meta)
    ours = store.latest("gse", "forecast", day.isoformat())
    if ours is None:
        report["fallback_used"].append({"kind": "forecast", "key": day.isoformat(), "channel": "pipeworx"})
        return
    issues = compare.compare_forecast(ours, theirs)
    for issue in issues:
        store.anomaly("channel_mismatch", f"forecast:{day.isoformat()}", issue)
    report["comparisons"].append({"kind": "forecast", "key": day.isoformat(), "differences": len(issues),
                                  "fields": sorted({i["field"] for i in issues})})


def collect_forecasts(store, days, today, report, http=request):
    """GSE forecasts for the given target dates; every distinct version is kept."""
    latest, outcomes = None, {}
    for day in days:
        record, meta = gse.fetch_forecast(day, http)
        store.log("gse", "forecast", day.isoformat(), meta, record is not None)
        if record is None:
            cls = note_failure(store, "gse", "forecast", day.isoformat(), meta)
            if cls == "not_found":
                report["forecast_missing" if day <= today else "forecast_pending"].append(day.isoformat())
            else:
                report["forecast_failed"].append({"key": day.isoformat(), "class": cls, "status": meta.get("http_status"),
                                                  "observed_key": meta.get("observed_key", "")})
            continue
        outcome = store.put("gse", "forecast", day.isoformat(), record, meta)
        outcomes[outcome] = outcomes.get(outcome, 0) + 1
        latest = max(latest or day.isoformat(), day.isoformat())
    report["checks"]["forecast_versions_this_run"] = outcomes
    return latest


def spread(items, n):
    """n items evenly spaced over the sorted list (deterministic stratified sample)."""
    items = sorted(items)
    if n <= 0 or not items:
        return []
    if n >= len(items):
        return items
    if n == 1:
        return [items[-1]]
    return [items[round(i * (len(items) - 1) / (n - 1))] for i in range(n)]


def _lag_of(key, clock_local):
    """Minutes from a slot key to the run's local clock; None when either is unknown."""
    try:
        fmt = "%Y-%m-%dT%H:%M"
        return (datetime.strptime(clock_local, fmt) - datetime.strptime(key, fmt)).total_seconds() / 60
    except (TypeError, ValueError):
        return None


def acceptance(report, store):
    """Evaluate the gates in the module docstring. Returns {gate: {"ok", "fatal", "detail"}}."""
    c, gates = report["checks"], {}

    def gate(name, ok, fatal, detail):
        gates[name] = {"ok": bool(ok), "fatal": fatal, "detail": detail}
    latest = c.get("latest_slot")
    fallback_actual = [x for x in report["fallback_used"] if x["kind"] == "actual"]
    gate("latest_slot_found", latest or fallback_actual, True,
         latest or (f"GSE none; Pipeworx fallback {fallback_actual[0]['key']}" if fallback_actual else "no slot found"))
    # One candidate record drives both the stored and the freshness gate (QA 2026-12-12):
    # the GSE slot if its record is stored, else a stored Pipeworx fallback with its own lag.
    candidate = None
    if latest and store.latest("gse", "actual", latest) is not None:
        candidate = ("gse", latest, c.get("lag_minutes_vs_clock"))
    else:
        # newest stored fallback by its key; gap-fill records of old slots never count as fresh
        for x in sorted(fallback_actual, key=lambda x: x["key"], reverse=True):
            if store.latest("pipeworx", "actual", x["key"]) is not None:
                candidate = ("pipeworx", x["key"], _lag_of(x["key"], c.get("clock_local")))
                break
    gate("latest_slot_stored", candidate is not None, True,
         f"stored from {candidate[0]}: {candidate[1]}" if candidate else "not stored")
    lag = candidate[2] if candidate else None
    fresh = isinstance(lag, (int, float)) and 0 <= lag <= MAX_LAG_MINUTES
    gate("lag_within_limit", fresh, True,
         (f"{candidate[0]} {candidate[1]}: {lag:.1f} min (limit {MAX_LAG_MINUTES})"
          if isinstance(lag, (int, float)) else "unknown: no stored candidate with a lag"))
    report["checks"]["accepted_candidate"] = (
        {"channel": candidate[0], "key": candidate[1], "lag_minutes": lag} if candidate else None)
    slots = c.get("gse_slots") or {}
    attempted = sum(slots.get(k, 0) for k in ("new", "revision", "reverted", "duplicate")) + slots.get("failed", 0)
    succeeded = attempted - slots.get("failed", 0)
    gate("slot_downloads", attempted == 0 or succeeded > 0, True, f"{succeeded}/{attempted} succeeded")
    gate("comparison_made", report["comparisons"], False, f"{len(report['comparisons'])} comparisons")
    return gates


def gse_state(gates, report):
    """State of channel A, judged on GSE's own latest validated record, separately from overall
    acceptance (QA 2026-12-12): the run may pass on a fresh labelled Pipeworx fallback while GSE
    itself is degraded. 'down': GSE gave no latest slot, or none of its downloads succeeded;
    'degraded': it named a latest slot whose payload is not stored (failover), or another fatal
    gate failed; 'stale': only the
    freshness of GSE's own record failed; 'ok': GSE's record was accepted and every gate passed."""
    failed = [n for n, g in gates.items() if g["fatal"] and not g["ok"]]
    checks = report["checks"]
    if not checks.get("latest_slot"):
        return "down", failed
    candidate = checks.get("accepted_candidate") or {}
    if candidate.get("channel") != "gse":
        # every GSE download failed -> down; some GSE payloads arrived but not the latest -> degraded
        state = "down" if not gates.get("slot_downloads", {}).get("ok", True) else "degraded"
        return state, failed + ["gse_latest_payload_not_stored"]
    if not failed:
        return "ok", failed
    if failed == ["lag_within_limit"]:
        return "stale", failed
    return "degraded", failed


def write_status(path, channels):
    path = Path(path)
    previous = json.loads(path.read_text()) if path.exists() else {}
    for name, info in channels.items():
        old = previous.get("channels", {}).get(name, {})
        if not info.get("last_success_utc"):
            info["last_success_utc"] = old.get("last_success_utc", "")
            info.setdefault("latest_actual_slot", old.get("latest_actual_slot", ""))
    status = {"updated_utc": utcnow(), "priority": ["gse", "pipeworx"], "channels": channels,
              "notes": "Slot times are Tbilisi local (UTC+4). Values in MW as published (owner-specified unit); the 3-minute slot-to-hour grouping is experimental."}
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(json.dumps(status, indent=2, ensure_ascii=False))
    return status


def forecast_timing(store):
    """Per GSE forecast version: was the file's Last-Modified before the target day began
    (Tbilisi 00:00)? A later stamp means the file was rewritten after delivery, so it may not
    be what was available at D-1: such versions must not be used as a benchmark without a
    receipt time of our own before the cutoff."""
    on_time, late, unknown, late_keys = 0, 0, 0, []
    for v in store.versions("forecast"):
        if v["channel"] != "gse" or v["quarantined"]:
            continue
        if not v["source_last_modified_utc"]:
            unknown += 1
            continue
        modified = datetime.strptime(v["source_last_modified_utc"], "%Y-%m-%dT%H:%M:%SZ").replace(tzinfo=timezone.utc)
        start = datetime.strptime(v["key"], "%Y-%m-%d").replace(tzinfo=TBILISI)
        if modified < start:
            on_time += 1
        else:
            late += 1
            late_keys.append(v["key"])
    return {"modified_before_target_day": on_time, "modified_after_target_day_began": late, "unknown": unknown,
            "late_examples": late_keys[:10]}


def summarise(store, report):
    """Counts only: values stay in the private store."""
    report["checks"]["forecast_timing"] = forecast_timing(store)
    selected = store.selected("actual")
    for convention in ("end", "start"):
        hours = [h for h in hourly.aggregate(selected, convention) if h["complete"]]
        report["checks"][f"hourly_{convention}"] = [{k: v for k, v in h.items() if k != "mean"} for h in hours[-2:]]
        cover = hourly.coverage(selected, convention)
        report["checks"][f"hour_coverage_{convention}"] = dict(cover, missing_hours=cover["missing_hours"][:10])
    quality = {}
    for item in selected.values():
        for v in item["content"]["values"]:
            if v["block"] == "TOTAL CONSUMPTION":
                quality[v["quality"]] = quality.get(v["quality"], 0) + 1
    report["checks"]["consumption_quality"] = quality
    lags = sorted(x for x in (gse.lag_seconds({"slot": k}, i) for k, i in selected.items()
                              if i["channel"] == "gse" and i["last_modified_utc"]) if x is not None)
    if lags:
        report["checks"]["file_lag_seconds"] = {"min": lags[0], "median": lags[len(lags) // 2], "max": lags[-1], "n": len(lags)}


def run(mode, days=1, forecast_days=7, pipeworx_calls=3, refresh=False, db=None, status_path=STATUS, http=request,
        now=None, max_fetch=None, forecast_history=None, sample_actual=0, sample_forecast=0):
    now = now or now_tbilisi()
    store = Store(db) if db else Store()
    budget = pipeworx.Budget(pipeworx_calls)
    report = {"mode": mode, "run_at_utc": utcnow(), "now_tbilisi": now.strftime("%Y-%m-%dT%H:%M"),
              "checks": {}, "comparisons": [], "pipeworx_errors": [], "fallback_used": [],
              "forecast_missing": [], "forecast_pending": [], "forecast_failed": []}
    gse_info = {"last_attempt_utc": utcnow(), "last_success_utc": "", "status": "down", "error": ""}
    pw_info = {"last_attempt_utc": utcnow(), "last_success_utc": "", "status": "not used", "error": ""}
    today = now.date()

    if mode == "crosscheck":
        # stratified sample over what is stored, preferring keys not compared yet
        compared = stored_keys(store, "pipeworx")
        for key in spread([k for k in stored_keys(store) if k not in compared], sample_actual):
            compare_actual_key(store, key, budget, report, http)
        compared = stored_keys(store, "pipeworx", "forecast")
        candidates = [k for k in stored_keys(store, "gse", "forecast") if k not in compared and k <= today.isoformat()]
        for key in spread(candidates, sample_forecast):
            compare_forecast_day(store, datetime.strptime(key, "%Y-%m-%d").date(), budget, report, http)
        gse_info.update(status="not used", error="crosscheck compares GSE records already stored")
    else:
        report["checks"]["clock_local"] = now.strftime("%Y-%m-%dT%H:%M")
        # 1, 5: newest slot and publication lag
        latest = gse.latest_slot(now, http=http)
        report["checks"]["latest_slot"] = slot_key(latest) if latest else None
        if latest:
            report["checks"]["lag_minutes_vs_clock"] = (now - latest).total_seconds() / 60
        # 2: retention window
        start, probes = gse.retention_start(now, http=http)
        report["checks"]["retention_start"] = start.isoformat() if start else None
        report["checks"]["retention_probes"] = probes
        edge = None
        if start:
            edge, edge_probes = gse.retention_first_slot(start, http=http)
            report["checks"]["retention_first_slot"] = slot_key(edge)
            report["checks"]["retention_probes"] = probes + edge_probes

        if latest:
            first = latest - (timedelta(hours=2) if mode == "probe" else timedelta(days=days))
            if edge:
                first = max(first, edge)
            window = slots_between(first, latest)
            have = stored_keys(store) | stored_keys(store, "pipeworx")
            report["checks"]["window"] = {"first": slot_key(first), "last": slot_key(latest), "slots": len(window),
                                          "missing_before": sum(slot_key(m) not in have for m in window)}
            stats = {}
            failed, deferred = fetch_gse_slots(store, window, refresh, stats, http, max_fetch)
            # a 404 at the retention edge is expiry during the run, not a gap at the source
            near_edge = slot_key(edge + BOUNDARY_MARGIN) if edge else ""
            classes = {key: classify(meta) for key, meta in failed}
            expired = [k for k, meta in failed if classes[k] == "not_found" and k < near_edge]
            source_gaps = [(k, meta) for k, meta in failed if classes[k] == "not_found" and k >= near_edge]
            for key, meta in source_gaps:
                store.anomaly("source_gap", f"gse:actual:{key}", {"http_status": meta.get("http_status"),
                                                                   "meaning": "not served at retrieval time"})
            counts = {c: sum(v == c for v in classes.values()) for c in ("unreachable", "malformed", "identity_mismatch")}
            report["checks"]["gse_slots"] = dict(stats, failed=len(failed), source_gaps=len(source_gaps),
                                                 expired_at_edge=len(expired), deferred_by_cap=deferred, **counts)
            gse_info.update(latest_actual_slot=slot_key(latest), actual_lag_minutes=report["checks"]["lag_minutes_vs_clock"],
                            slot_failures=len(failed))
            # labelled fallback where GSE was unreachable or its reply unusable; not for a 404, except
            # for the latest slot GSE itself named: that one is needed for freshness (failover)
            latest_key = report["checks"].get("latest_slot")
            for key, meta in failed:
                wanted = classes[key] in FALLBACK or (key == latest_key and classes[key] == "not_found")
                if not wanted or not budget.allows():
                    continue
                record, pmeta = pipeworx.grid_at(key, budget, http)
                store.log("pipeworx", "actual", key, pmeta, record is not None)
                if record is not None:
                    store.put("pipeworx", "actual", key, record, pmeta)
                    report["fallback_used"].append({"kind": "actual", "key": key, "channel": "pipeworx",
                                                    "gse_status": meta.get("http_status"), "gse_failure": classes[key]})
                else:
                    note_failure(store, "pipeworx", "actual", key, pmeta)
            have = stored_keys(store) | stored_keys(store, "pipeworx")
            report["checks"]["window"]["missing_after"] = sum(slot_key(m) not in have for m in window)
        else:
            gse_info["error"] = "no slot found in the look-back window"
            record, pmeta = pipeworx.grid_now(budget, http)
            store.log("pipeworx", "actual", "now", pmeta, record is not None)
            if record is not None:
                store.put("pipeworx", "actual", record["slot"], record, pmeta)
                slot = datetime.strptime(record["slot"], "%Y-%m-%dT%H:%M")
                lag_fb = (now - slot).total_seconds() / 60
                report["fallback_used"].append({"kind": "actual", "key": record["slot"], "channel": "pipeworx",
                                                "lag_minutes": lag_fb})
                pw_info["latest_actual_slot"] = record["slot"]
                report["checks"]["fallback_lag_minutes"] = lag_fb

        # 3: forecasts from today-N to today+FORECAST_AHEAD; every distinct version kept
        if forecast_history if forecast_history is not None else mode == "probe":
            first_forecast, fprobes = gse.forecast_history_start(today, http=http)
            report["checks"]["forecast_history_start"] = first_forecast.isoformat() if first_forecast else None
            report["checks"]["forecast_history_probes"] = fprobes
            if first_forecast and mode == "collect":
                forecast_days = max(forecast_days, (today - first_forecast).days)
        days_list = [today + timedelta(days=d) for d in range(-forecast_days, FORECAST_AHEAD + 1)]
        report["checks"]["forecast_latest"] = collect_forecasts(store, days_list, today, report, http)
        compare_forecast_day(store, today + timedelta(days=1), budget, report, http)
        if latest:
            compare_actual_key(store, slot_key(latest - timedelta(minutes=30)), budget, report, http)

        # 7: terms as published
        resp = http(f"{gse.BASE}/api/en/translations")
        try:
            report["checks"]["gse_rights_text"] = resp.json().get("data", {}).get("rights", "") if resp.ok else f"HTTP {resp.status}"
        except ValueError:
            report["checks"]["gse_rights_text"] = "unreadable"

    summarise(store, report)
    if mode != "crosscheck":
        gates = acceptance(report, store)
        # Overall acceptance: the fatal gates only (a validated fresh record from either channel).
        # GSE's own health is judged separately and never decides acceptance (QA/CENTRAL 2026-12-12).
        fatal_failed = [n for n, g in gates.items() if g["fatal"] and not g["ok"]]
        state, failed_gates = gse_state(gates, report)
        report["acceptance"] = {"passed": not fatal_failed, "failed": fatal_failed, "gates": gates,
                                "accepted_channel": (report["checks"].get("accepted_candidate") or {}).get("channel")}
        gse_info["status"] = state
        gse_info["failed_gates"] = failed_gates
        if state == "ok":
            gse_info["last_success_utc"] = utcnow()
            if gse_info.get("slot_failures"):
                gse_info["status"] = "degraded"  # passed the gates, but some slots in the window failed
        elif not gse_info["error"]:
            gse_info["error"] = "failed gates: " + ", ".join(failed_gates)
    pw_ok = store.db.execute("SELECT COUNT(*) FROM fetch_log WHERE channel='pipeworx' AND ok=1 AND at_utc>=?",
                             (report["run_at_utc"],)).fetchone()[0]
    pw_info["budget"] = budget.as_dict()
    if budget.used:
        pw_info["status"] = "ok" if pw_ok and not report["pipeworx_errors"] else ("degraded" if pw_ok else "down")
        pw_info["last_success_utc"] = utcnow() if pw_ok else ""
        if report["pipeworx_errors"]:
            pw_info["error"] = str(report["pipeworx_errors"][0])[:200]
    if budget.stopped:
        pw_info["error"] = budget.stopped
    report["store"] = store.counts()
    report["pipeworx_budget"] = budget.as_dict()
    report["status"] = write_status(status_path, {"gse": gse_info, "pipeworx": pw_info})
    store.close()
    return report


def main(argv=None):
    parser = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    parser.add_argument("mode", choices=["probe", "collect", "crosscheck"])
    parser.add_argument("--days", type=float, default=1)
    parser.add_argument("--forecast-days", type=int, default=7)
    parser.add_argument("--forecast-history", action="store_true", default=None,
                        help="scan for the first forecast file (default: probe only); in collect, fetch from there")
    parser.add_argument("--max-fetch", type=int, help="cap on GSE slot downloads per run (oldest first)")
    parser.add_argument("--pipeworx-calls", type=int, default=3)
    parser.add_argument("--sample-actual", type=int, default=0)
    parser.add_argument("--sample-forecast", type=int, default=0)
    parser.add_argument("--refresh", action="store_true")
    parser.add_argument("--db", type=Path)
    parser.add_argument("--status", type=Path, default=STATUS)
    parser.add_argument("--report", type=Path)
    args = parser.parse_args(argv)
    report = run(args.mode, args.days, args.forecast_days, args.pipeworx_calls, args.refresh, args.db, args.status,
                 max_fetch=args.max_fetch, forecast_history=args.forecast_history,
                 sample_actual=args.sample_actual, sample_forecast=args.sample_forecast)
    c = report["checks"]
    if args.mode != "crosscheck":
        # first, so GitHub's limit of 10 notices per step never hides it
        accepted = report["acceptance"]
        annotate("notice" if accepted["passed"] else "error", "Acceptance gates",
                 ("PASSED " if accepted["passed"] else "FAILED ")
                 + json.dumps({n: [g["ok"], g["detail"]] for n, g in accepted["gates"].items()})[:900])
        annotate("notice" if c.get("latest_slot") else "error", "GSE 3-minute actuals",
                 f"latest slot {c.get('latest_slot')}, lag vs clock {c.get('lag_minutes_vs_clock')} min, "
                 f"window {c.get('window')}, slots {c.get('gse_slots')}")
        annotate("notice", "GSE retention", f"earliest slot served {c.get('retention_first_slot')} ({c.get('retention_probes')} probes)")
        annotate("notice" if c.get("forecast_latest") else "warning", "GSE day-ahead forecast",
                 f"latest target date {c.get('forecast_latest')}; earliest found {c.get('forecast_history_start', 'not scanned')}; "
                 f"versions this run {c.get('forecast_versions_this_run')}; missing {report['forecast_missing']}; "
                 f"not yet published {report['forecast_pending']}; failed {report['forecast_failed'][:5]}")
        timing = c.get("forecast_timing", {})
        annotate("warning" if timing.get("modified_after_target_day_began") else "notice", "Forecast file timing",
                 f"{json.dumps(timing)}; a file modified after its target day began may not be the D-1 version. "
                 f"GSE footer: {c.get('gse_rights_text')}")
    annotate("notice", "QUALITY (TOTAL CONSUMPTION)", json.dumps(c.get("consumption_quality")))
    annotate("notice", "File lag in seconds (Last-Modified minus slot label)", json.dumps(c.get("file_lag_seconds")))
    # GitHub shows at most 10 notices per step: keep the total at or below that
    annotate("notice", "Hourly aggregation (both conventions UNCONFIRMED)", " | ".join(
        f"{conv}-labelled: " + ("; ".join(f"{x['date']} h{x['hour_label']}: n={x['slots']} ACT share={x['act_share']:.2f}"
                                          for x in c.get(f"hourly_{conv}") or []) or "none") for conv in ("end", "start")))
    budget = report["pipeworx_budget"]
    annotate("warning" if budget.get("stopped") else "notice", "Pipeworx budget", json.dumps(budget))
    differing = [x for x in report["comparisons"] if x["differences"]]
    annotate("warning" if differing else "notice", "GSE vs Pipeworx comparison",
             f"{len(report['comparisons'])} compared, {len(differing)} with differences: "
             + json.dumps([{k: x[k] for k in ("kind", "key", "fields")} for x in differing])[:600])
    for err in report["pipeworx_errors"][:5]:
        annotate("warning", "Pipeworx", json.dumps(err)[:300])
    if args.report:
        args.report.write_text(json.dumps(report, indent=2, ensure_ascii=False, default=str))
    if args.mode == "crosscheck":
        return 0
    return 0 if report["acceptance"]["passed"] else 1


if __name__ == "__main__":
    sys.exit(main())
