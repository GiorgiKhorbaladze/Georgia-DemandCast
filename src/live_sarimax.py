"""Experimental SARIMAX challenger on GSE live hours (Issue #34). Research only: not issued by
any workflow and not shown on the site.

Pre-registered specification (2026-12-26, fixed before any result; not tuned):
- endog: the last WINDOW_DAYS x 24 hourly values up to the origin hour `newest`, as built by
  src/compare_live.py; missing hours stay NaN (the Kalman filter skips them).
- exog: the value one week earlier, y(t - 168 h); every target needs it, so the lead is at most
  168 h and day-ahead is covered. No weather: archived forecasts are too short a history.
- order (1, 0, 0), seasonal (0, 1, 1, 24), trend none; MLE with at most MAXITER iterations.
- Missing forecast (None) when fewer than MIN_OBS observed hours, an exog value is missing,
  the fit fails or does not converge, or any output is non-finite or negative. CPU: one fit per origin, about a second on 504 points.
Hour keys: (day, label h) with label h = GSE index h-1, the one-hour interval starting at
(h-1):00 Asia/Tbilisi (owner-confirmed rule). Each hourly value is the mean of that hour's 20
three-minute GSE slots; the slot-to-hour grouping (src/live/hourly.py, "end") is an
experimental choice that the owner rule does not settle. Values are hourly mean power in MW,
used as stored (docs/Source-Discovery.md, section 4b).
"""
import warnings
from datetime import timedelta

MODEL = "live_sarimax"
H = timedelta(hours=1)
WEEK = timedelta(hours=168)
WINDOW_DAYS = 21
MIN_OBS = 14 * 24
MAXITER = 50
ORDER, SEASONAL = (1, 0, 0), (0, 1, 1, 24)


def k(t):
    return str(t.date()), t.hour + 1


def predict_at(hours, newest, targets):
    """Forecasts for target hour starts after origin hour start `newest`, or None."""
    import numpy as np
    from statsmodels.tsa.statespace.sarimax import SARIMAX
    steps = [round((t - newest) / H) for t in targets]
    if not steps or min(steps) < 1 or max(steps) > 168:
        return None
    n = WINDOW_DAYS * 24
    times = [newest - H * (n - 1 - i) for i in range(n)]
    y = np.array([hours.get(k(t), np.nan) for t in times], float)
    x = np.array([hours.get(k(t - WEEK), np.nan) for t in times], float)
    future = [newest + H * s for s in range(1, max(steps) + 1)]
    xf = np.array([hours.get(k(t - WEEK), np.nan) for t in future], float)
    if np.isfinite(y).sum() < MIN_OBS or not np.isfinite(xf).all():
        return None
    keep = np.isfinite(x)                      # exog must be finite: blank both where it is not
    y = np.where(keep, y, np.nan)
    x = np.where(keep, x, np.nanmean(x))
    try:
        with warnings.catch_warnings():
            warnings.simplefilter("ignore")
            res = SARIMAX(y, exog=x[:, None], order=ORDER, seasonal_order=SEASONAL, trend="n",
                          enforce_stationarity=False, enforce_invertibility=False).fit(disp=False, maxiter=MAXITER)
            if not converged(res):             # warnings are silenced, so convergence is checked here
                return None
            path = res.forecast(steps=max(steps), exog=xf[:, None])
    except Exception:                          # a failed fit is a missing forecast, never a guess
        return None
    return valid([float(path[s - 1]) for s in steps])


def converged(res):
    """True only if the optimiser reports convergence (statsmodels returns a result after MAXITER too)."""
    return bool(getattr(res, "mle_retvals", None) and res.mle_retvals.get("converged", False))


def valid(out):
    """The forecasts, or None if any is non-finite or negative (impossible demand: missing, not clipped)."""
    import numpy as np
    return out if all(np.isfinite(v) and v >= 0 for v in out) else None
