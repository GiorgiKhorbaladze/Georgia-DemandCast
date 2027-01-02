"""LSTM and GRU challengers (research; optional dependency torch, CPU only).

Direct multi-output sequence models: for a cutoff c the input is the last LOOKBACK hourly values up
to and including c (divided by their own mean, so the level is carried by that scale), plus the
target day's weekday (one-hot) and day-of-year (sin/cos); the output is the next HORIZON positions
c+1..c+HORIZON, and only the targets asked for are read (the loss masks the rest). Hyperparameters
are fixed in advance (not tuned on scored data). Seeded; threads bounded by DEMANDCAST_THREADS.
A missing input value leaves that origin unforecast (NaN); nothing is filled.
"""
import os

import numpy as np

from src.forecast.models import Model

LOOKBACK, HORIZON, HIDDEN, EPOCHS, LR, BATCH, SEED = 168, 48, 64, 40, 3e-3, 64, 7


def _calendar(series, day):
    d = series.dates[min(day, len(series.dates) - 1)]
    wk = np.zeros(7)
    wk[d.day_of_week] = 1
    a = 2 * np.pi * d.day_of_year / 366
    return np.r_[wk, np.sin(a), np.cos(a)]


class _RNN(Model):
    needs_fit = True
    cell = "LSTM"

    def _samples(self, series, cutoffs, targets, labels=True):
        """Inputs (window up to the cutoff, calendar of the target day) and, only when labels=True
        (training), the target actuals. Inference (labels=False) never reads a target value."""
        cuts = np.unique(cutoffs)
        xs, cal, ys, masks, keep = [], [], [], [], []
        for c in cuts:
            if c - LOOKBACK + 1 < 0:
                continue
            w = series.values[c - LOOKBACK + 1:c + 1].astype(float)
            if np.isnan(w).any():
                continue
            scale = w.mean()
            t = targets[cutoffs == c]
            off = t - c - 1
            ok = (off >= 0) & (off < HORIZON)
            y, m = np.zeros(HORIZON), np.zeros(HORIZON)
            if labels:
                vals = series.values[t[ok]].astype(float) / scale
                y[off[ok]] = np.nan_to_num(vals)
                m[off[ok]] = ~np.isnan(vals)
            xs.append(w / scale)
            cal.append(_calendar(series, int(t.min()) // 24))
            ys.append(y), masks.append(m), keep.append((c, scale))
        return np.array(xs), np.array(cal), np.array(ys), np.array(masks), keep

    def _net(self, torch):
        nn = torch.nn
        cell = getattr(nn, self.cell)

        class Net(nn.Module):
            def __init__(s):
                super().__init__()
                s.rnn = cell(1, HIDDEN, batch_first=True)
                s.head = nn.Sequential(nn.Linear(HIDDEN + 9, HIDDEN), nn.ReLU(), nn.Linear(HIDDEN, HORIZON))

            def forward(s, x, c):
                _, h = s.rnn(x.unsqueeze(-1))
                h = h[0] if isinstance(h, tuple) else h
                return s.head(torch.cat([h[-1], c], dim=1))
        return Net()

    def fit(self, series, cutoffs, targets, weather=None, weights=None):
        import torch
        torch.manual_seed(SEED)
        torch.set_num_threads(max(1, int(os.environ.get("DEMANDCAST_THREADS", "2"))))
        x, c, y, m, _ = self._samples(series, cutoffs, targets)
        self.net_ = self._net(torch)
        opt = torch.optim.Adam(self.net_.parameters(), lr=LR)
        X, C, Y, M = (torch.tensor(a, dtype=torch.float32) for a in (x, c, y, m))
        g = torch.Generator().manual_seed(SEED)
        for _ in range(EPOCHS):
            for idx in torch.randperm(len(X), generator=g).split(BATCH):
                opt.zero_grad()
                err = (self.net_(X[idx], C[idx]) - Y[idx]) * M[idx]
                loss = (err ** 2).sum() / M[idx].sum().clamp(min=1)
                loss.backward()
                opt.step()
        return self

    def predict(self, series, cutoffs, targets, weather=None):
        import torch
        out = np.full(len(targets), np.nan)
        x, c, _, _, keep = self._samples(series, cutoffs, targets, labels=False)
        if not keep:
            return out
        with torch.no_grad():
            p = self.net_(torch.tensor(x, dtype=torch.float32), torch.tensor(c, dtype=torch.float32)).numpy()
        for row, (cut, scale) in enumerate(keep):
            sel = np.nonzero(cutoffs == cut)[0]
            off = targets[sel] - cut - 1
            ok = (off >= 0) & (off < HORIZON)
            out[sel[ok]] = p[row, off[ok]] * scale
        return out


class LSTM(_RNN):
    name, cell = "lstm", "LSTM"


class GRU(_RNN):
    name, cell = "gru", "GRU"
