"""Experimental live-data model: the same hour one week earlier, scaled by the recent level.

value(t) = actual(t - 168 h) * sum(actual of the last 3 complete hours) / sum(actual of the same
3 hours one week earlier). Actuals are GSE three-minute records (gse channel only, received by
the database clock at issue) averaged into complete hours (all 20 slots, hour END convention,
see src/compare_live.py); nothing is filled. A batch is issued only when every needed hour exists,
so a gap skips the run instead of inventing a value; so do stale actuals (newest complete hour
started more than MAX_AGE = 3 h before the current hour). Runs after the live sync in pg-sync.yml.
"""
from datetime import datetime, timedelta, timezone

from src import pgstore
from src.compare_live import actuals, days_between
from src.live import TBILISI
from src.score_live import LIVE

MODEL = "live_week_ratio"
HORIZONS = ("rolling24", "day_ahead")
WEEK = timedelta(hours=168)
RECENT = 3
MAX_AGE = 3  # hours: the newest complete hour must have started at most this long before the current hour


def key(local):
    """Local naive hour start -> (ISO day, hour label 1-24)."""
    return str(local.date()), local.hour + 1


def start(day, label):
    return datetime.fromisoformat(day) + timedelta(hours=label - 1)


def last_complete(hours, now_local):
    """Hour starts of the RECENT latest complete hours that ended by now (newest first), or None
    when the newest complete hour is older than MAX_AGE hours (stale actuals: skip, never issue)."""
    out, t = [], now_local.replace(minute=0, second=0, microsecond=0) - timedelta(hours=1)
    for step in range(MAX_AGE + RECENT):
        if not out and step >= MAX_AGE:
            return None
        if key(t) in hours:
            out.append(t)
            if len(out) == RECENT:
                return out
        elif out:
            return None  # recent hours must be consecutive
        t -= timedelta(hours=1)
    return None


def values(hours, grid, now_local):
    """Forecast values for the grid targets, or None when any needed hour is missing."""
    recent = last_complete(hours, now_local)
    if recent is None:
        return None, None
    base = [hours.get(key(t - WEEK)) for t in recent]
    if None in base or sum(base) <= 0:
        return None, None
    ratio = sum(hours[key(t)] for t in recent) / sum(base)
    out = []
    for target, _ in grid:
        day, label = target.split("/")
        ref = hours.get(key(start(day, int(label)) - WEEK))
        if ref is None:
            return None, None
        out.append(ref * ratio)
    return out, recent[0]


DA_DONE = ("SELECT 1 FROM forecast_batches b JOIN forecast_values v ON v.run_id = b.run_id AND v.position = 0 "
           "WHERE b.horizon = 'day_ahead' AND b.model = %s AND b.input_cutoff = %s AND split_part(v.target, '/', 1) = %s")


def data_cutoff(newest):
    """Cutoff label of the newest complete input hour (local naive hour START -> 'YYYY-MM-DD/label')."""
    day, label = key(newest)
    return f"{day}/{label}"


def run(conn, model=MODEL, predict=values, prefix="live-v1", days_back=9):
    """Issue one batch per horizon when due; returns the run ids. All-or-nothing per horizon.
    `predict(hours, grid, now_local)` returns (values, newest hour start) or (None, None)."""
    ids = []
    with conn.transaction():
        conn.execute("SELECT pg_advisory_xact_lock(781445593)")
        now = conn.execute("SELECT clock_timestamp()").fetchone()[0].astimezone(timezone.utc)
        local = now.astimezone(TBILISI).replace(tzinfo=None)
        days = days_between(local.date() - timedelta(days=days_back), local.date())
        end = (datetime.fromisoformat(days[-1]) + timedelta(days=1)).strftime("%Y-%m-%dT00:00")
        records = conn.execute(LIVE, (days[0], end)).fetchall()
        hours = actuals(records, days, now)
        for horizon in HORIZONS:
            if horizon == "day_ahead" and not pgstore.in_da_window(local):
                continue
            cut, grid = pgstore.grid(horizon, now)
            boundary = local.replace(minute=0, second=0, microsecond=0)
            if horizon == "day_ahead":
                boundary = boundary.replace(hour=0)
            if horizon != "day_ahead":
                done = conn.execute("SELECT 1 FROM forecast_batches WHERE horizon=%s AND model=%s AND "
                                    "(input_cutoff=%s OR issued_at >= %s)",
                                    (horizon, model, cut, boundary.replace(tzinfo=TBILISI))).fetchone()
                if done:
                    continue
            # a predictor flagged `uses_records` also gets the raw 3-minute records and the DB clock
            vals, newest = (predict(hours, grid, local, records=records, now=now)
                            if getattr(predict, "uses_records", False) else predict(hours, grid, local))
            if vals is None:
                print(f"::notice::{model} {horizon}: skipped, live hours incomplete")
                continue
            if horizon == "day_ahead":
                # Fixed Day-Ahead grid, but the input cutoff is the newest complete hour that ACTUALLY
                # arrived (the predictor's newest input), never the wall-clock hour: delayed actuals
                # cannot be stored as a later cutoff, and once they arrive a new version is issued.
                # Dedupe after that check, per model, data cutoff and target day; all versions kept.
                cut = data_cutoff(newest)
                target_day = grid[0][0].split("/")[0]
                done = conn.execute(DA_DONE, (model, cut, target_day)).fetchone()
                if done:
                    continue
            version = f"{prefix}/{newest:%Y-%m-%dT%H:00}"
            batch = [{"target": t, "timing": k, "value": v} for (t, k), v in zip(grid, vals, strict=True)]
            run_id = issue_one(conn, model, version, horizon, cut, batch)
            if run_id:
                ids.append(run_id)
    return ids


def issue_one(conn, model, version, horizon, cut, batch):
    """Issue in a savepoint. Only a Day-Ahead refusal by the database decision-time guard is
    tolerated (database still on the 001 D-1 12:00 guard, db/008 not applied): it is reported and
    skips that batch, keeping the rolling24 batch of the same run. Anything else is raised."""
    try:
        with conn.transaction():
            return str(pgstore.issue_forecast(conn, model, version, horizon, cut, batch, "none"))
    except Exception as exc:
        if horizon != "day_ahead" or "issued_after_decision_time" not in str(exc):
            raise
        print(f"::warning::{model} day_ahead: refused by the database decision-time guard; apply db/008")
        return None


def main():
    with pgstore.connect() as conn:
        print(f"{MODEL}: issued {len(run(conn))} batch(es)")


if __name__ == "__main__":
    main()
