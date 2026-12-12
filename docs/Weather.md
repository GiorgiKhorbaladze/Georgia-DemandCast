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

## Results on the owner archive (2026-12-11; research, private data; unit UNCONFIRMED)

Daily mean demand, training years 2021-2024, holdout 2025, no holidays applied:

| Weighting | Balance points (heat / cool, °C) | Train R² | Heating slope | Cooling slope | 2025 MAE | 2025 bias |
|---|---|---|---|---|---|---|
| Equal | 16.5 / 19.0 | 0.765 | 27.0 | 39.5 | 90.8 | -66.7 |
| Tbilisi only | 15.5 / 18.0 | 0.756 | 25.2 | 31.1 | 89.6 | -64.2 |
| NNLS (train) | 16.5 / 19.0 | 0.774 | 25.2 | 35.6 | 87.3 | -63.5 |

All three weightings are scored on the **same** 365 holdout days (common sample; re-run
2026-12-12 after QA #11 P3, figures unchanged: no weighting had missing days in 2025). The code
now always scores on the common days and reports `holdout_days`, `common_days` and `common_mae`.
Choosing the weighting with the lowest 2025 MAE is **exploratory**: 2025 is then used to choose,
so it is not an independent validation of the chosen weighting.

Slopes are source units of daily mean demand per °C. Reading (inference, for review):
- Temperature explains about three quarters of the daily variation together with weekday
  and year levels; demand rises below about 16 °C and above about 19 °C.
- The cooling slope rose from about 22 (2021) to 45-54 (2023-2025) per °C in single-year fits,
  while the heating slope stayed at 20-31: summer sensitivity has grown.
- The 2025 holdout error is dominated by a level shift (bias about -64: 2025 above the 2024
  level), not by temperature; a forecast model needs recent-level information.
- The NNLS weights are unstable (most weight on Gori and Rustavi, none on Tbilisi) because
  regional temperatures move together; the gain over Tbilisi only is small (87.3 vs 89.6).
  Equal or Tbilisi-only weights are the defensible defaults until verified weights exist.

## Limits and decisions needed

- Archive temperatures are not forecasts; backtests must use `previous_runs` (or a stored
  vintage) with its gaps in 2021 and 2024.
- Hour alignment for hourly models depends on the UNCONFIRMED hour convention; both mappings
  will be tested.
- Owner: whether Open-Meteo's non-commercial terms fit this project; whether verified
  regional weights (population or distribution-zone consumption) can be provided.
