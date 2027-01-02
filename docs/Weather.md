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

### ECMWF IFS vintage collection (Issue #55; owner decision 2026-12-31)

- **Basis of use:** the owner decided on 2026-12-31 to use Open-Meteo's free API for this independent, non-commercial public research project (no ads, no subscriptions, no mandatory recurring cost). The terms are at https://open-meteo.com/en/terms and the licence at https://open-meteo.com/en/license. This is the owner's decision; the repository holds no separate agreement with Open-Meteo or ECMWF. Any commercial or official deployment, or a change in Open-Meteo's terms, needs a new owner review.
- **Attribution (CC BY 4.0, https://creativecommons.org/licenses/by/4.0/):** "Weather data by Open-Meteo.com (ECMWF IFS)". It is printed in every collection report and must accompany any display or export of these data.
- **Storage:** `demandcast.ecmwf_vintages` (db/007), dedicated and append-only. `weather_snapshots` is a separate, older series and is not used for ECMWF.
- **Lineage (three times, never substituted):**
  - `issued_utc`: the model run's initialisation time, from Open-Meteo's metadata (`issued_uncertain` if the run changed during the request);
  - `received_utc`: the collector's receipt time;
  - the valid times: the hourly grid, in Asia/Tbilisi, plus the first and last in UTC.
- **Collector (`ecmwf-collect.yml`, `src/weather/ecmwf_collect.py`):**
  - 4 runs a day (`41 2,8,14,20 * * *` UTC), about 1 h after Open-Meteo usually publishes each 6-hourly IFS run, plus a manual dispatch; 3 requests per run;
  - requests are spaced 2 s apart; on HTTP 429 it waits `Retry-After` (at most 60 s) and retries once; a second 429 stops the run (exit 4) and stores nothing;
  - a failed or rate-limited run is never counted as coverage.
  - It stays off until the owner applies db/007 and sets the variable `ECMWF_COLLECT_APPROVED` to `true`. It uses the existing `DEMANDCAST_PG_DSN` secret.
- **Coverage:** only what was actually received and stored counts. The seven-day probe in #68 is a sample. No data was returned on the 2021-2023 sample days, shortwave radiation was missing on 2024-03-01, and `previous_runs` values carry no per-value run time, so they are not proven pre-cutoff vintages.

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
