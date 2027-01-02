# Forecast tournament (Issue #6) - historical backtest

**Status: HISTORICAL BACKTEST.** These are simulated issue times on past data, not issued forecasts.
No production model is selected; that is a CENTRAL decision. Unit UNCONFIRMED: errors are in source
units.

## Design
- Series: 43,824 hourly values 2021-01-01..2025-12-31, positions `i = day*24 + (hour_label-1)`.
  Hour labels are not turned into clock time (convention UNCONFIRMED).
- Periods by **target** time: validation = 2024 (model and setting choices), test = 2025, run **once**
  with the code frozen at 56540f4 (forecast models unchanged since).
- Leakage controls: features use positions ≤ cutoff only; direct models are refitted on expanding
  windows using only targets ≤ the first cutoff of each refit block; tests poison all values after the
  cutoff and spy on training targets. `latency` (default 0) shifts cutoffs if actuals arrive late.
- Weather (day-ahead only): Open-Meteo `previous_runs` day 2 for Tbilisi (issued before the D-1 cutoff),
  mean of the two clock hours around each label. Missing vintages leave those pairs unforecast
  (coverage < 100 %); compare models on **common pairs**.

| Horizon | Cutoff | Targets | Origins |
|---|---|---|---|
| Rolling 24h | every hour | next 24 positions | every position (train stride 6, refit 91 d) |
| Fixed Day-Ahead | D-1, hour label 17 (ends at the owner-confirmed D-1 17:00 decision time); `--da-cutoff-label 12` reproduces the earlier design | day D, labels 1-24 | daily (refit 30 d) |
| 7 days | D-1, label 24 | days D..D+6 | daily (refit 91 d) |
| 30 days | D-1, label 24 | days D..D+29 | weekly |
| 12 months | end of month M | monthly sums M+1..M+12 | monthly |

Models: daily seasonal naive (same label, latest day at or before the cutoff), weekly seasonal naive,
naive blend, Ridge, LightGBM, XGBoost, CatBoost, ETS / SARIMA / Prophet on daily means spread over hours
with the profile of the last four same weekdays, ensembles (equal means). Metrics: MAE, RMSE, WAPE,
bias (forecast - actual), daily peak MAE and bias, peak timing MAE (hours).

## Day-Ahead cutoff change (2027-01-02)
Results computed before this change used hour label 12 and are labelled so in the dashboard; new
reports record `day_ahead_cutoff_label`. Label 17 gives models five more known hours of D-1, so
the two sets are not comparable and earlier numbers must not be reused as label-17 evidence.
The 2025 test period has already been scored once under label 12; re-scoring it under label 17 is a
protocol alignment, not model selection, and any model choice stays on 2024 validation.

### Is label 17 known at 17:00? (latency)
GSE's newest file trails the clock by about 3-5 minutes (docs/Live-Channels.md) and the loop polls
every 5 minutes, so the full 16:00-17:00 hour is normally stored only at about 17:05-17:10. At the
17:00 decision the last **complete** hour is therefore label 16. Label 17 with `--latency 0` is an
upper bound. **`--latency 1` is the honest Day-Ahead protocol** (label 16 complete), and `--latency 2`
is a stress case. Operational scoring does not use this assumption: live issuance uses only actuals
whose `received_utc` is at or before the issue time (`live_model.run`).

### Protocol (owner decision 2027-01-02)
- **Main Day-Ahead protocol:** `--latency 1` (now the default). `--latency 0` is the optimistic scenario and `--latency 2` the conservative one.
- **Operational forecasts:** use the actual receipt times (`received_utc`).
- **Main ensemble:** the equal-weight combination. Weighted, per-hour and per-season combinations are research variants.
- **New challengers, all with parameters fixed in advance:**
  - ElasticNet (alpha 0.5, l1_ratio 0.5);
  - SARIMAX on daily means, with the vintage temperature and heating/cooling terms 18/22 °C as exogenous inputs. A day without a vintage stays unforecast. A numerically failed origin stays unforecast and shows in the coverage;
  - LSTM and GRU (`src/forecast/rnn.py`, optional torch): 168-hour input, 48 outputs, hidden size 64, 40 epochs, seeded.
- **Reporting:** `src/forecast/evaluate.py` gives segment metrics (winter, summer, workday, weekend or holiday, daily peak hour, daily minimum hour), daily energy and peak errors, and an equal-weight mean-rank table, all on the common sample of hours.

### Combinations (`src/forecast/combine.py`)
Equal, inverse-MAE, simplex-constrained and stacking combinations are evaluated by rolling origin
(month m fitted only on earlier target days, at least 60 days). The stacking penalty had a scaling
bug (multiplied by the sample size), found after a first look at validation output and fixed; the
fixed `ALPHA = 1.0` on standardised inputs was not tuned.


Numeric results (validation 2024, test 2025, test 2026, intervals, Day-Ahead cutoff sensitivity and
rolling 24h peak metrics) are derived from owner data whose publication rights are not confirmed.
They are kept outside Git (`data/private/docs-results/`) and shown only in the owner-gated
Dashboard until the owner approves publication (`config/public_datasets.json`). Rolling 24h peaks
are scored per origin over its own 24 targets, with window coverage reported.

## Prospective registry (scoring disabled)

**Nowcast vs forecast (QA 2026-12-12).** Every batch stores a per-target `timing` list inside its
checksum: `nowcast` when the target hour had already started at `issued_at` (the hour in progress),
otherwise `forecast`. `check_batch` recomputes it and rejects a mismatch (`timing_mismatch`).
Fixed day-ahead is a forecast-only route: any started target is refused (`target_already_started`).
Rolling 24h, 7 d and 30 d keep the backtest grid, so their first target (the hour in progress) is a
nowcast; `forecast_positions(batch)` gives the targets that forecast metrics may use, and any future
scoring must report nowcast and forecast separately. Lock, append, fsync and SHA-256 give local
integrity and recovery only, not authenticated issuance or actual-arrival provenance.

**Prospective scoring is explicitly disabled** (`registry.evaluate` raises
`ProspectiveScoringDisabled`). It stays disabled until a trusted durable store with authenticated
issuance and actual-receipt provenance exists; activating such a store needs an owner/CENTRAL
decision and is not done here. What exists (CENTRAL 2026-12-12):
- one JSON line per **complete batch** with `run_id`, `issued_at` (clock at the call, no back-dating),
  model and version, horizon, input cutoff, weather vintage, targets, values and a SHA-256 of the
  batch; written under an exclusive file lock with a single write and `fsync`;
- strict inputs: hour labels must be ints 1-24 (no coercion of "12", 12.0 or True); dates plain
  ISO days; exact grids: Day-Ahead = labels 1-24 of one day after the cutoff day; rolling 24 h,
  7 d and 30 d = the 24 / 168 / 720 consecutive positions after the cutoff;
- timing: refused if the input cutoff had not ended, if the first target's hour had already ended
  (retroactive; rolling 24 h's first target is the hour in progress, as in the backtest) or, for
  Day-Ahead, after D-1 12:00 local (Tbilisi UTC+4; the hour convention is UNCONFIRMED);
- `read()` re-checks every line; a line cut short by an interrupted write, a tampered line
  (checksum) or a hand-written retroactive line is rejected and reported, never used.
Tests cover the independent reproductions, strictness, grids, an interrupted write and 8
concurrent writer processes (40 batches, none interleaved).

**Not supported / experimental:** the 12-month horizon (monthly sums) has no registry format; the
D-1 12:00 Day-Ahead cutoff is experimental (labels 10 and 14 tested in the private results). 2025 is the untouched
test year: no model, setting or interval is tuned on it. No production model is selected and nothing
issues forecasts.

## Not done / limitations

- No production model is selected, nothing is scheduled or deployed; that is CENTRAL's decision.
- GSE's own forecasts are **not** compared: no verified pre-cutoff publication evidence for the
  history; files whose stated date disagrees with content stay quarantined (#8).
- Weather is one point (Tbilisi) and research-only (Open-Meteo terms not confirmed for operational use).
- Holidays are not used (opt-in, UNVERIFIED calendar).
- d7/d30 intervals under-cover at 80 %: not fit for operational use without recalibration.
- OpenSTEF 4.10 was installed but not integrated (timestamp API needs a leakage review);
  Chronos-2 not run (needs torch and huggingface.co, not allowed here). Deep learning not justified yet.
- Unit, demand definition and hour convention remain UNCONFIRMED.
- Private forecasts and per-hour outputs stay outside Git; aggregates are private too until publication is approved.
