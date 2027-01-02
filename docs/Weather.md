# Weather: Open-Meteo integration and temperature sensitivity

Code: `src/weather/openmeteo.py` (client, regions, cache), `src/weather/analysis.py`
(degree days, sensitivity, regional weighting). Outputs and cache stay under `data/weather/`
(ignored by Git). Run: `python -m src.weather.analysis --archive data/processed/demand.csv`.

## Sources and what each may be used for

| Endpoint | What it is | Use |
|---|---|---|
| `archive` (ERA5 reanalysis) | best estimate of past weather | history, sensitivity, explanatory analysis; **never** as a forecast input in a backtest (it was not known at the cutoff) |
| `historical_forecast` | stitched from the first hours of successive runs | not a day-ahead vintage; not used for backtests |
| `previous_runs` (`..._previous_dayN`) | the value forecast N days before | closest free stand-in for weather known at a D-1 cutoff; the exact run time per value is not stated, so it is an approximation |

Measured availability (Tbilisi grid point, `temperature_2m_previous_day1`, share of hours):
2021: 77.5 %, 2022: 100 %, 2023: 99.5 %, 2024: 94.9 %, 2025: 100 %. The archive endpoint
returned every hour 2021-2025 for all ten points.

Terms: Open-Meteo's free API is for non-commercial use, attribution CC BY 4.0. Use by GSE or
any official or commercial purpose needs the owner's decision (a paid plan is not allowed
under the current rules).

## Regions

Ten points (approximate city centres): Tbilisi, Rustavi, Kutaisi, Batumi, Zugdidi, Poti,
Gori, Telavi, Akhaltsikhe, Zestaponi. Weightings compared: equal, Tbilisi only, and
non-negative least squares (NNLS) fitted on training years. Population or consumption
weights need verified Geostat or distribution data; none is used.

## Indicators

- Daily mean temperature of the weighted series; heating degrees `max(Tb_heat - T, 0)` and
  cooling degrees `max(T - Tb_cool, 0)`, balance points chosen by grid search on training years.
- Relative humidity is fetched; it is not yet in the model (to be tested as a cooling-season
  interaction).

## Results on the owner archive

Temperature-sensitivity results (balance points, slopes, holdout errors, weighting comparison) are
derived from owner data and kept outside Git (`data/private/docs-results/`) until publication is
approved. Equal or Tbilisi-only weights remain the defaults until verified weights exist.

## Limits and decisions needed

- Archive temperatures are not forecasts; backtests must use `previous_runs` (or a stored
  vintage) with its gaps in 2021 and 2024.
- Hour alignment for hourly models depends on the UNCONFIRMED hour convention; both mappings
  will be tested.
- Owner: whether Open-Meteo's non-commercial terms fit this project; whether verified
  regional weights (population or distribution-zone consumption) can be provided.

## Day-Ahead temperature planning candidate (research only; `src/forecast/wx_da.py`)

Not wired into any workflow or production forecast, and no uplift is claimed. Its tests use synthetic data and validate code and leakage rules only.

- **Origin:** D-1 17:00:00 Asia/Tbilisi, inclusive. Load and weather must both have been received by the cutoff (the origin in a replay; the database clock at issue for a shadow issue, never later than the origin).
- **Arms:** the same `live_week_ratio` baseline, load snapshot, origins, target hours and common sample for both. The candidate multiplies the baseline by `1 + a + b*HDD + c*CDD` (base temperatures 18 °C and 22 °C, fixed assumptions). The coefficients are fitted only on earlier days complete at the origin; fewer than 14 such days means no candidate.
- **Weather:** only stored ECMWF IFS vintages (the #69 store). A vintage is eligible if it:
  - is certain;
  - was issued and received by the cutoff;
  - matches its payload hash and passes validation;
  - has `temperature_2m` in °C;
  - has all 24 local hours of D for all 5 cities.

  The latest eligible run is used, and its exact digest is kept. Realised, reanalysis or retro-fetched weather is never used.
- **Feature:** the value at each hour's interval start (label h = local h-1:00), as the equal-weight mean of the 5 cities. Asia/Tbilisi is a fixed UTC+4; any other offset is refused.
- **Report:** three separate sections. The historical backtest replays stored vintages; the prospective shadow covers provenance-bound issues (#76); the live operational section is empty because no weather model runs.
- **Dependencies:** shadow issuance needs the vintage store (#69, on main; db/007 owner-applied), vintages collected by #77 (db/007 + `ECMWF_COLLECT_APPROVED`), and provenance #76 (db/009). Without #76 it refuses with `requires #76`; nothing of it is copied here.
