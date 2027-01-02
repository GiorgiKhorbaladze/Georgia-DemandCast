"""Experimental bounded-CPU LSTM challenger on GSE live hours (Issue #34). Research only: not
issued by any workflow and not shown on the site. CLAUDE.md: deep learning stays experimental
until it shows merit on a fair holdout.

Plain NumPy (no PyTorch: its CPU wheels are not reachable from the build network, and a small
model needs no framework). Pre-registered specification (2026-12-26, fixed before any result):
- input sequence: the last SEQ=24 hours up to the origin, features r = y/y(-168 h) - 1,
  sin and cos of the hour of day; one LSTM layer, HIDDEN=16 units, linear head to LEADS=48
  outputs = r at leads 1..48. Forecast = y(t - 168 h) x (1 + r_hat).
- samples: every origin in the last TRAIN_DAYS days before `newest` whose inputs and 48
  targets are all observed (targets end at `newest`: nothing after the origin is used).
- chronological split: the latest VAL_SHARE of origins validate; training origins end at least
  LEADS hours before the first validation origin (embargo, so no training target overlaps a
  validation window). Scaling (mean, sd of r) is fitted on TRAINING inputs only.
- full batch Adam lr 0.01, seed 0, gradient-norm clip 1, at most MAX_EPOCHS, early stopping
  with PATIENCE on validation MSE; the best-validation weights are used. Needs >= MIN_SAMPLES
  training samples and >= MIN_VAL validation samples.
- None when history is short, an input or week-ago value is missing, the lead is > 48 h, or
  any output is non-finite or negative (never clipped).
Hour keys: (day, label h) with label h = GSE index h-1, the one-hour interval starting at
(h-1):00 Asia/Tbilisi (owner-confirmed rule). Each hourly value is the mean of that hour's 20
three-minute GSE slots; the slot-to-hour grouping (src/live/hourly.py, "end") is an
experimental choice that the owner rule does not settle. Values are hourly mean power in MW,
used as stored (docs/Source-Discovery.md, section 4b).
"""
from datetime import timedelta
from math import cos, pi, sin

import numpy as np

MODEL = "live_lstm"
H = timedelta(hours=1)
WEEK = timedelta(hours=168)
SEQ, HIDDEN, LEADS = 24, 16, 48
TRAIN_DAYS, MAX_EPOCHS, PATIENCE, LR, SEED, MIN_SAMPLES, MIN_VAL, VAL_SHARE = 21, 300, 20, 0.01, 0, 120, 24, 0.2


def k(t):
    return str(t.date()), t.hour + 1


def _ratio(hours, t):
    y, w = hours.get(k(t)), hours.get(k(t - WEEK))
    return None if y is None or w is None or w <= 0 else y / w - 1


def sequence(hours, newest):
    rows = []
    for i in range(SEQ):
        t = newest - H * (SEQ - 1 - i)
        r = _ratio(hours, t)
        if r is None:
            return None
        rows.append((r, sin(2 * pi * t.hour / 24), cos(2 * pi * t.hour / 24)))
    return np.array(rows)


def samples(hours, newest):
    """Chronological (oldest first) arrays of inputs, targets and origin offsets j (hours before newest)."""
    xs, ys, js = [], [], []
    for j in range(TRAIN_DAYS * 24 - 1, LEADS - 1, -1):
        origin = newest - H * j
        x = sequence(hours, origin)
        if x is None:
            continue
        y = [_ratio(hours, origin + H * s) for s in range(1, LEADS + 1)]
        if None not in y:
            xs.append(x)
            ys.append(y)
            js.append(j)
    return np.array(xs), np.array(ys), np.array(js)


def split(js):
    """Boolean masks (train, validation) by origin time with a LEADS-hour embargo."""
    n_val = max(1, int(round(len(js) * VAL_SHARE)))
    val = np.zeros(len(js), bool)
    val[-n_val:] = True
    first_val = js[-n_val]                       # hours before newest of the oldest validation origin
    train = (~val) & (js >= first_val + LEADS)
    return train, val


def scaler(x):
    m, sd = float(x[:, :, 0].mean()), float(x[:, :, 0].std())
    return m, (sd if sd > 0 else 1.0)


def scale(x, sc):
    z = x.copy()
    z[:, :, 0] = (z[:, :, 0] - sc[0]) / sc[1]
    return z


def init(rng, n_in=3):
    s = 1 / np.sqrt(HIDDEN)
    return {"W": rng.uniform(-s, s, (4 * HIDDEN, n_in + HIDDEN)), "b": np.zeros(4 * HIDDEN),
            "V": rng.uniform(-s, s, (LEADS, HIDDEN)), "c": np.zeros(LEADS)}


def _sig(z):
    return 1 / (1 + np.exp(-z))


def forward(p, x):
    """x: (batch, SEQ, n_in) -> outputs (batch, LEADS) and the cache for backward."""
    n = x.shape[0]
    h, c, cache = np.zeros((n, HIDDEN)), np.zeros((n, HIDDEN)), []
    for t in range(x.shape[1]):
        v = np.concatenate([x[:, t], h], axis=1)
        z = v @ p["W"].T + p["b"]
        i, f, o, g = _sig(z[:, :HIDDEN]), _sig(z[:, HIDDEN:2 * HIDDEN]), _sig(z[:, 2 * HIDDEN:3 * HIDDEN]), np.tanh(z[:, 3 * HIDDEN:])
        c_prev, c = c, f * c + i * g
        h = o * np.tanh(c)
        cache.append((v, i, f, o, g, c_prev, c))
    return h @ p["V"].T + p["c"], (cache, h)


def loss_grad(p, x, y):
    out, (cache, h) = forward(p, x)
    n = x.shape[0]
    d = 2 * (out - y) / (n * LEADS)
    g = {"V": d.T @ h, "c": d.sum(0), "W": np.zeros_like(p["W"]), "b": np.zeros_like(p["b"])}
    dh, dc = d @ p["V"], np.zeros((n, HIDDEN))
    n_in = x.shape[2]
    for v, i, f, o, gg, c_prev, c in reversed(cache):
        tc = np.tanh(c)
        do = dh * tc
        dc = dc + dh * o * (1 - tc ** 2)
        di, df, dg = dc * gg, dc * c_prev, dc * i
        dz = np.concatenate([di * i * (1 - i), df * f * (1 - f), do * o * (1 - o), dg * (1 - gg ** 2)], axis=1)
        g["W"] += dz.T @ v
        g["b"] += dz.sum(0)
        dv = dz @ p["W"]
        dh, dc = dv[:, n_in:], dc * f
    return float(((out - y) ** 2).mean()), g


def train(x, y, xv=None, yv=None):
    """Adam; with validation data, early stopping and the best-validation weights."""
    rng = np.random.default_rng(SEED)
    p = init(rng, x.shape[2])
    m = {key: np.zeros_like(v) for key, v in p.items()}
    s = {key: np.zeros_like(v) for key, v in p.items()}
    best, best_p, wait = np.inf, {key: v.copy() for key, v in p.items()}, 0
    for step in range(1, MAX_EPOCHS + 1):
        _, g = loss_grad(p, x, y)
        norm = np.sqrt(sum((v ** 2).sum() for v in g.values()))
        scale_ = min(1.0, 1.0 / norm) if norm > 0 else 1.0
        for key in p:
            gk = g[key] * scale_
            m[key] = 0.9 * m[key] + 0.1 * gk
            s[key] = 0.999 * s[key] + 0.001 * gk ** 2
            p[key] -= LR * (m[key] / (1 - 0.9 ** step)) / (np.sqrt(s[key] / (1 - 0.999 ** step)) + 1e-8)
        if xv is None:
            continue
        v = float(((forward(p, xv)[0] - yv) ** 2).mean())
        if v < best:
            best, best_p, wait = v, {key: val.copy() for key, val in p.items()}, 0
        else:
            wait += 1
            if wait >= PATIENCE:
                break
    return (best_p if xv is not None else p), step


def predict_at(hours, newest, targets):
    """Forecasts for target hour starts after origin hour start `newest`, or None."""
    steps = [round((t - newest) / H) for t in targets]
    if not steps or min(steps) < 1 or max(steps) > LEADS:
        return None
    x = sequence(hours, newest)
    weeks = [hours.get(k(t - WEEK)) for t in targets]
    if x is None or None in weeks:
        return None
    xs, ys, js = samples(hours, newest)
    if len(xs) == 0:
        return None
    tr, va = split(js)
    if tr.sum() < MIN_SAMPLES or va.sum() < MIN_VAL:
        return None
    sc = scaler(xs[tr])                          # training inputs only
    p, _ = train(scale(xs[tr], sc), ys[tr] / sc[1], scale(xs[va], sc), ys[va] / sc[1])
    r = forward(p, scale(x[None], sc))[0][0] * sc[1]
    return valid([float(w * (1 + r[s - 1])) for w, s in zip(weeks, steps)])


def valid(out):
    """The forecasts, or None if any is non-finite or negative (impossible demand: missing, not clipped)."""
    return out if all(np.isfinite(v) and v >= 0 for v in out) else None
