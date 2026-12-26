"""Experimental live XGBoost (Issue #34): corrects live_week_ratio with recent GSE live hours.

Inputs at an origin are only hours complete at that origin: the 24 newest hours (lags 1-24 from
the origin, never from the target, so no future actual enters a multi-step forecast), the target
hour one week earlier (lag 168 from the target; every lead is at most MAX_LEAD < 168), the
latest same-hour value already observed, the live_week_ratio level and the owner-confirmed
holiday calendar. The model is direct (one pooled model, lead as a feature, no recursion) and
learns the residual actual - live_week_ratio, so the forecast is live_week_ratio + correction.

It is retrained at each issue on the live hours in the database (gse channel, complete hours,
hour END convention, see src/compare_live.py). A gap in any needed hour, or too little history,
skips the run with a notice; nothing is filled. Determinism: fixed seed, single thread.
"""
import sys
from datetime import timedelta
from math import ceil

from src.calendar_ge import holiday_dates
from src.live_model import RECENT, WEEK, key, last_complete, run

MODEL = "live_xgboost"
PREFIX = "live-xgb-v1"
H = timedelta(hours=1)
LAGS = 24
MAX_LEAD = 48
DAYS = 35
MIN_ROWS = 2000
ROUNDS = 300
PARAMS = dict(max_depth=4, eta=0.05, subsample=1.0, seed=0, nthread=1, tree_method="hist",
              objective="reg:squarederror")
_HOLIDAYS = None


def holiday(t):
    global _HOLIDAYS
    if _HOLIDAYS is None:
        _HOLIDAYS = set(holiday_dates())
    return float(t.date() in _HOLIDAYS)


def features(hours, newest, target):
    """(live_week_ratio value, feature row) known at an origin whose newest complete hour starts
    at `newest` (local naive), or None when a needed hour is missing."""
    lead = round((target - newest) / H)
    if not 1 <= lead <= MAX_LEAD:
        return None
    recent = [hours.get(key(newest - H * k)) for k in range(LAGS)]
    week = [hours.get(key(newest - H * k - WEEK)) for k in range(RECENT)]
    w1 = hours.get(key(target - WEEK))
    same = hours.get(key(target - H * 24 * ceil(lead / 24)))   # latest same hour observed by the origin
    if None in recent or None in week or w1 is None or same is None or sum(week) <= 0:
        return None
    ratio = sum(recent[:RECENT]) / sum(week)
    base = w1 * ratio
    row = [lead, target.hour + 1, target.weekday(), holiday(target), holiday(target - WEEK),
           ratio, w1, same, base, *recent]
    return base, row


def training(hours, newest):
    """Rows whose target hour is complete at the origin `newest` (as-of; no later hour used)."""
    from datetime import datetime
    starts = sorted(datetime.fromisoformat(d) + H * (h - 1) for d, h in hours)
    x, y = [], []
    for origin in starts:
        for lead in range(1, MAX_LEAD + 1):
            target = origin + H * lead
            if target > newest:
                break
            actual = hours.get(key(target))
            f = actual is not None and features(hours, origin, target)
            if f:
                x.append(f[1])
                y.append(actual - f[0])
    return x, y


class _Model:
    """Native xgboost booster (no scikit-learn dependency in the sync job)."""
    def __init__(self, booster):
        self.booster = booster

    def predict(self, x):
        import numpy as np
        import xgboost
        return self.booster.predict(xgboost.DMatrix(np.asarray(x, float)))


def fit(x, y):
    import numpy as np
    import xgboost
    data = xgboost.DMatrix(np.asarray(x, float), label=np.asarray(y, float))
    return _Model(xgboost.train(PARAMS, data, num_boost_round=ROUNDS))


def predict_at(hours, newest, targets, model=None):
    """Forecasts for target hour starts from origin `newest`, or None (gap or too little history)."""
    import numpy as np
    rows = [features(hours, newest, t) for t in targets]
    if None in rows:
        return None
    if model is None:
        x, y = training(hours, newest)
        if len(x) < MIN_ROWS:
            return None
        model = fit(x, y)
    corr = model.predict(np.asarray([r[1] for r in rows], float))
    return [float(b + c) for (b, _), c in zip(rows, corr, strict=True)]


def values(hours, grid, now_local):
    """live_model.run hook: (values, newest hour start) or (None, None)."""
    from datetime import datetime
    recent = last_complete(hours, now_local)
    if recent is None:
        return None, None
    targets = []
    for target, _ in grid:
        day, label = target.split("/")
        targets.append(datetime.fromisoformat(day) + H * (int(label) - 1))
    vals = predict_at(hours, recent[0], targets)
    return (vals, recent[0]) if vals is not None else (None, None)


def backtest(hours_at, truth, origins, leads=range(1, 25)):
    """Rolling-origin comparison on common origins and targets. `hours_at(origin)` returns the
    complete hours as known at that origin (records received by then: inputs and training labels);
    `truth` holds the latest versions, used only to score. A later correction of a past hour can
    therefore change the score, never an origin's inputs or training set (QA #36, P2)."""
    import pandas as pd
    out = []
    for origin in origins:
        hours = hours_at(origin)
        x, y = training(hours, origin)
        if len(x) < MIN_ROWS:
            continue
        model = fit(x, y)
        for t in (origin + H * k for k in leads):
            f, actual = features(hours, origin, t), truth.get(key(t))
            if f is None or actual is None:
                continue
            lead, same, w1 = f[1][0], f[1][7], f[1][6]
            out.append({"origin": origin, "target": t, "lead": lead, "actual": actual,
                        "live_xgboost": f[0] + float(model.predict([f[1]])[0]),
                        "live_week_ratio": f[0], "daily_naive": same, "weekly_naive": w1})
    return pd.DataFrame(out)


def as_of(records, days, receipt=timedelta(minutes=10)):
    """hours_at for backtest: an origin (newest complete hour start, local naive) is issued `receipt`
    after that hour ends, as the sync does; only records received by then count."""
    from src.compare_live import actuals
    from src.live import TBILISI
    return lambda origin: actuals(records, days, (origin + H + receipt).replace(tzinfo=TBILISI))


def main(argv=None):
    argv = sys.argv[1:] if argv is None else argv
    from src import pgstore
    if argv[:1] == ["backtest"]:
        # Aggregate metrics only: no hourly values are printed (the run log may be public).
        from datetime import datetime, timezone
        from src.compare_live import actuals, days_between, metrics
        from src.live import TBILISI
        from src.score_live import LIVE
        days_back = int(argv[1]) if len(argv) > 1 else 7
        with pgstore.connect() as conn:
            now = conn.execute("SELECT clock_timestamp()").fetchone()[0].astimezone(timezone.utc)
            local = now.astimezone(TBILISI).replace(tzinfo=None)
            days = days_between(local.date() - timedelta(days=DAYS), local.date())
            end = (datetime.fromisoformat(days[-1]) + timedelta(days=1)).strftime("%Y-%m-%dT00:00")
            records = conn.execute(LIVE, (days[0], end)).fetchall()
            truth = actuals(records, days, now)
        first = local.replace(minute=0, second=0, microsecond=0) - timedelta(days=days_back)
        origins = [first + H * 6 * k for k in range(days_back * 4)]
        frame = backtest(as_of(records, days), truth, origins)
        if frame.empty:
            print("backtest: not enough complete live hours")
            return
        print(f"backtest: {frame.origin.nunique()} origins, {len(frame)} common targets, leads 1-24 h")
        print("| model | hours | MAE | RMSE | WAPE % | bias |\n|---|---|---|---|---|---|")
        for name in ("live_xgboost", "live_week_ratio", "daily_naive", "weekly_naive"):
            m = metrics(frame[name], frame.actual)
            print(f"| {name} | {m['hours']} | {m['MAE']:.1f} | {m['RMSE']:.1f} | {m['WAPE %']:.2f} | {m['bias']:.1f} |")
        return
    with pgstore.connect() as conn:
        ids = run(conn, model=MODEL, predict=values, prefix=PREFIX, days_back=DAYS)
        print(f"{MODEL}: issued {len(ids)} batch(es)")


if __name__ == "__main__":
    main()
