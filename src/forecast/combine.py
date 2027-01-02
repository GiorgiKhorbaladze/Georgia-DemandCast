"""Forecast combinations evaluated out of sample (research; historical backtest forecasts only).

    python -m src.forecast.combine FORECASTS.csv.gz [--members ridge lightgbm xgboost catboost]

Input: a tournament forecasts file (cutoff, target, actual, one column per model). Rolling origin by
calendar month of the target day: the combination for month m is fitted ONLY on target days
before m (expanding window, at least MIN_DAYS days), so weights never see the hours they are
scored on. Methods:
- equal: equal mean of the members (no fitting);
- inverse_mae: weights proportional to 1 / past MAE;
- simplex: non-negative weights summing to 1 that minimise past squared error (projected gradient);
- stacking: ridge regression of the actual on the member forecasts plus an intercept (alpha fixed).
The first months (before MIN_DAYS of history) are not scored by any method, so all methods are
compared on the same hours. No method, member list or alpha is tuned on the scored months.
"""
import argparse
import json

import numpy as np
import pandas as pd

MIN_DAYS = 60
ALPHA = 1.0          # fixed in advance; not tuned on scored data
DEFAULT_MEMBERS = ("ridge", "lightgbm", "xgboost", "catboost")


def simplex_weights(x, y, iters=2000):
    """argmin ||x w - y||^2 subject to w >= 0, sum w = 1 (projected gradient on the simplex)."""
    k = x.shape[1]
    w = np.full(k, 1.0 / k)
    lip = np.linalg.norm(x, 2) ** 2 or 1.0
    for _ in range(iters):
        w = _project(w - (x.T @ (x @ w - y)) / lip)
    return w


def _project(v):
    u = np.sort(v)[::-1]
    css = np.cumsum(u) - 1
    rho = np.nonzero(u - css / (np.arange(len(v)) + 1) > 0)[0][-1]
    return np.maximum(v - css[rho] / (rho + 1), 0)


def stacking(x, y, alpha=ALPHA):
    mu, sd = x.mean(0), x.std(0) + 1e-9
    z = (x - mu) / sd
    a = np.c_[np.ones(len(z)), z]
    reg = alpha * np.eye(a.shape[1])
    reg[0, 0] = 0
    beta = np.linalg.solve(a.T @ a + reg, a.T @ y)          # ridge penalty ALPHA on standardised inputs
    return lambda xn: np.c_[np.ones(len(xn)), (xn - mu) / sd] @ beta


def run(frame, members=DEFAULT_MEMBERS, hours_per_day=24):
    f = frame.dropna(subset=list(members) + ["actual"]).copy()
    f["day"] = f.target // hours_per_day
    f["month"] = f.day // 30                       # position-based months (calendar mapping not needed)
    out = {m: np.full(len(f), np.nan) for m in ("equal", "inverse_mae", "simplex", "stacking")}
    weights = []
    x_all, y_all = f[list(members)].to_numpy(float), f.actual.to_numpy(float)
    for month in sorted(f.month.unique()):
        test = (f.month == month).to_numpy()
        past = (f.day < f.day[test].min()).to_numpy()
        if f.day[past].nunique() < MIN_DAYS:
            continue
        xp, yp, xt = x_all[past], y_all[past], x_all[test]
        out["equal"][test] = xt.mean(1)
        inv = 1 / np.abs(xp - yp[:, None]).mean(0)
        out["inverse_mae"][test] = xt @ (inv / inv.sum())
        w = simplex_weights(xp, yp)
        out["simplex"][test] = xt @ w
        out["stacking"][test] = stacking(xp, yp)(xt)
        weights.append({"month_index": int(month), "simplex": dict(zip(members, np.round(w, 3).tolist()))})
    scored = ~np.isnan(out["equal"])
    y = y_all[scored]
    res = {"members": list(members), "hours_scored": int(scored.sum()), "min_days": MIN_DAYS, "alpha": ALPHA,
           "methods": {}, "weights": weights}
    for name, pred in list(out.items()) + [(m, x_all[:, i]) for i, m in enumerate(members)]:
        e = pred[scored] - y
        res["methods"][name] = {"mae": float(np.abs(e).mean()), "rmse": float(np.sqrt((e ** 2).mean())),
                                "wape_pct": float(np.abs(e).sum() / np.abs(y).sum() * 100), "bias": float(e.mean())}
    return res


def main(argv=None):
    p = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    p.add_argument("forecasts")
    p.add_argument("--members", nargs="+", default=list(DEFAULT_MEMBERS))
    a = p.parse_args(argv)
    print(json.dumps(run(pd.read_csv(a.forecasts), a.members), indent=1))


if __name__ == "__main__":
    main()
