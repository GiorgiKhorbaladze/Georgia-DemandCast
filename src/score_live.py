"""Matched day-ahead evaluation. Hour END is an experimental convention.

One Day-Ahead version per model, target hour and role (see VERSIONS): final (default), fallback or
preliminary. GSE's Day-Ahead forecast is, by default (gse_at='decision', owner-approved
2027-01-02), the latest GSE version received by D-1 17:00:00; gse_at='issue' uses the version
received by our own issue time. Actuals are the latest available at query time (database clock); a
later actual revision can change errors. No actual or forecast gaps are filled.
"""
from collections import defaultdict
from datetime import datetime, timedelta, timezone
from math import fsum, isfinite

import pandas as pd

from src.live import TBILISI
from src.live.hourly import expected_slots

COLUMNS = ["model", "model_version", "date", "hour", "actual", "demandcast", "gse",
           "issued_at", "run_id", "gse_received_utc", "actual_received_utc",
           "input_cutoff", "weather_vintage", "demandcast_error", "gse_error",
           "demandcast_ae", "gse_ae"]

# Day-Ahead versions. Every batch issued by D-1 17:00:00 is kept unchanged (append-only); per
# (model, target hour) the versions are ordered by issue time and given a role:
#   fallback    - the first version of the day (the early safety net),
#   preliminary - any later version except the last,
#   final       - the last version issued at or before D-1 17:00:00 (scored by default).
# Selection (ISSUED) is by position, so each role has exactly one version per model and target:
# final = the last (n = total), fallback = the first (n = 1), preliminary = the one just before the
# final, only where a third version exists (total >= 3, n = total - 1). Other intermediate versions
# stay stored and visible in VERSIONS but are not scored, so no target hour counts twice. A sole version
# is selected as BOTH final and fallback, so the fallback score is not biased towards days with
# several versions. GSE matching: see _match (gse_at).
VERSIONS = """
WITH v AS (
  SELECT model, model_version, target, issued_at, run_id, value, input_cutoff, weather_vintage,
         row_number() OVER (PARTITION BY model, target ORDER BY issued_at, run_id) AS n,
         count(*) OVER (PARTITION BY model, target) AS total
  FROM demandcast.issued
  WHERE horizon='day_ahead' AND timing='forecast'
    AND split_part(target,'/',1) = ((issued_at AT TIME ZONE 'Asia/Tbilisi')::date + 1)::text
    AND (issued_at AT TIME ZONE 'Asia/Tbilisi')::time <= time '17:00'
    AND split_part(target,'/',1) <= (CURRENT_TIMESTAMP AT TIME ZONE 'Asia/Tbilisi')::date::text)
SELECT model, model_version, target, issued_at, run_id, value, input_cutoff, weather_vintage,
       CASE WHEN n = total THEN 'final' WHEN n = 1 THEN 'fallback' ELSE 'preliminary' END AS role, n, total
FROM v
"""
ROLES = ("final", "fallback", "preliminary")
ISSUED = ("SELECT model, model_version, target, issued_at, run_id, value, input_cutoff, weather_vintage "
          "FROM (" + VERSIONS + ") r WHERE CASE %s WHEN 'final' THEN n = total WHEN 'fallback' THEN n = 1 "
          "ELSE total >= 3 AND n = total - 1 END ORDER BY model, target, issued_at, run_id")

# Only transfer total consumption. Keep all forecast vintages, not a current
# view; ambiguous equal receipt timestamps fail closed in _latest().
LIVE = """
SELECT kind, key, received_utc,
       CASE WHEN kind='forecast' AND content->>'date'=key
                 THEN content->'rows'->'Total Consumption'
            WHEN kind='actual' AND content->>'slot'=key AND content->>'period'='03M'
                 THEN jsonb_path_query_array(content, '$.values[*] ? (@.block == "TOTAL CONSUMPTION" && @.b3 == "" && @.el == "P" && @.interval == "MvAvr03m").value')
       END
FROM demandcast.scoring_live
WHERE channel='gse' AND key >= %s AND key <= %s AND received_utc <= CURRENT_TIMESTAMP
"""


def _latest(entries, cutoff, size):
    eligible = [(stamp, values) for stamp, values in entries if stamp <= cutoff]
    if not eligible:
        return None
    last = max(stamp for stamp, _ in eligible)
    candidates = [values for stamp, values in eligible if stamp == last]
    values = candidates[0]
    if (len(candidates) != 1 or not isinstance(values, list) or len(values) != size
            or not all(type(v) in (float, int) and isfinite(v) for v in values)):
        return None
    return last, values


def _match(issues, records, now, gse_at="decision"):
    """gse_at: which GSE Day-Ahead version is compared. 'decision' (default, conservative for any
    claim against GSE): the latest GSE version received by D-1 17:00:00, whatever our issue time,
    so GSE is never handicapped by our earlier issue. 'issue': the version received by our own
    issue time (both sides then use information up to the same instant)."""
    if gse_at not in ("decision", "issue"):
        raise ValueError("gse_at must be 'decision' or 'issue'")
    by_key = defaultdict(list)
    for kind, key, stamp, values in records:
        by_key[kind, key].append((stamp.astimezone(timezone.utc), values))
    output = []
    for model, version, target, issued, run_id, prediction, cutoff, weather in issues:
        day, label = target.split("/")
        hour = int(label)
        midnight = datetime.fromisoformat(day).replace(tzinfo=TBILISI)
        issued = issued.astimezone(timezone.utc)
        if not (1 <= hour <= 24 and midnight - timedelta(days=1) <= issued <= midnight - timedelta(hours=7)
                and midnight + timedelta(hours=hour) <= now and isfinite(float(prediction))):
            continue
        forecast = _latest(by_key["forecast", day], midnight - timedelta(hours=7) if gse_at == "decision" else issued, 24)
        if forecast is None:
            continue
        slots = expected_slots(day, hour, "end")
        samples = [_latest(by_key["actual", slot], now, 1) for slot in slots]
        if any(entry is None or entry[0] < datetime.fromisoformat(slot).replace(tzinfo=TBILISI)
               for slot, entry in zip(slots, samples)):
            continue
        actual = fsum(entry[1][0] for entry in samples) / len(slots)
        own, gse = float(prediction), forecast[1][hour - 1]
        output.append((model, version, day, hour, actual, own, gse, issued, str(run_id),
                       forecast[0], max(entry[0] for entry in samples), cutoff, weather,
                       own - actual, gse - actual, abs(own - actual), abs(gse - actual)))
    return pd.DataFrame(output, columns=COLUMNS).sort_values(["date", "hour", "model"], ignore_index=True)


def score(conn, role="final", gse_at="decision"):
    """One matched model-hour per row, or an empty frame with stable columns. `role` selects the
    Day-Ahead version scored: final (default), fallback or preliminary."""
    if role not in ROLES:
        raise ValueError(f"role must be one of {ROLES}")
    issues = conn.execute(ISSUED, (role,)).fetchall()
    if not issues:
        return pd.DataFrame(columns=COLUMNS)
    days = [row[2].split("/")[0] for row in issues]
    end = (datetime.fromisoformat(max(days)) + timedelta(days=1)).strftime("%Y-%m-%dT00:00")
    records = conn.execute(LIVE, (min(days), end)).fetchall()
    # "now" is the database's transaction time, the same clock as the CURRENT_TIMESTAMP filters of
    # VERSIONS and LIVE (a host clock ahead of the server could otherwise score an unfinished hour)
    now = conn.execute("SELECT CURRENT_TIMESTAMP").fetchone()[0]
    return _match(issues, records, now.astimezone(timezone.utc), gse_at)
