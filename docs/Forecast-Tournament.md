# Forecast tournament (Issue #6) - historical backtest

**Status: HISTORICAL BACKTEST.** These are simulated issue times on past data, not issued forecasts.
No production model is selected; that is a CENTRAL decision. Unit UNCONFIRMED: errors are in source
units (mean per hour ≈ 1,650-1,710 in 2021-2025).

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
| Fixed Day-Ahead | D-1, hour label 12 | day D, labels 1-24 | daily (refit 30 d) |
| 7 days | D-1, label 24 | days D..D+6 | daily (refit 91 d) |
| 30 days | D-1, label 24 | days D..D+29 | weekly |
| 12 months | end of month M | monthly sums M+1..M+12 | monthly |

Models: daily seasonal naive (same label, latest day at or before the cutoff), weekly seasonal naive,
naive blend, Ridge, LightGBM, XGBoost, CatBoost, ETS / SARIMA / Prophet on daily means spread over hours
with the profile of the last four same weekdays, ensembles (equal means). Metrics: MAE, RMSE, WAPE,
bias (forecast - actual), daily peak MAE and bias, peak timing MAE (hours).

## Results - validation (2024)

### rolling24 (pairs 210816, origins 8807)

| Model | Coverage | MAE (common) | RMSE | WAPE % | Bias | Peak MAE | Peak timing h | CPU s |
|---|---|---|---|---|---|---|---|---|
| ensemble_ml_mean | 1.000 | 45.7 | 63.54 | 2.77 | -1.89 | 49.17 | 1.09 | - |
| catboost | 1.000 | 46.6 | 64.03 | 2.82 | -2.62 | 48.90 | 1.11 | 62.80 |
| lightgbm | 1.000 | 47.5 | 65.91 | 2.88 | -3.30 | 50.68 | 1.13 | 33.70 |
| ridge | 1.000 | 47.8 | 65.70 | 2.89 | 0.80 | 50.38 | 1.19 | 5.10 |
| xgboost | 1.000 | 47.8 | 67.06 | 2.89 | -2.45 | 50.82 | 1.26 | 40.20 |
| daily_naive | 1.000 | 53.5 | 75.63 | 3.24 | -0.01 | 50.36 | 1.37 | 0.20 |
| naive_blend | 1.000 | 60.5 | 81.48 | 3.66 | 0.45 | 62.09 | 1.21 | 0.20 |
| weekly_naive | 1.000 | 91.5 | 121.87 | 5.54 | 0.91 | 97.02 | 1.69 | 0.20 |

### day_ahead (pairs 8784, origins 366)

| Model | Coverage | MAE (common) | RMSE | WAPE % | Bias | Peak MAE | Peak timing h | CPU s |
|---|---|---|---|---|---|---|---|---|
| ensemble_ml_mean | 1.000 | 52.7 | 71.72 | 3.19 | -12.53 | 64.15 | 1.20 | - |
| ridge_weather | 0.946 | 53.7 | 70.61 | 3.27 | -9.62 | 59.71 | 1.24 | 2.70 |
| ridge | 1.000 | 53.9 | 72.51 | 3.29 | -9.75 | 62.04 | 1.28 | 2.60 |
| lightgbm | 1.000 | 54.1 | 74.30 | 3.27 | -13.29 | 65.07 | 1.37 | 47.00 |
| lightgbm_weather | 0.946 | 54.3 | 73.63 | 3.30 | -14.34 | 62.65 | 1.38 | 48.00 |
| ensemble_all_mean | 1.000 | 54.5 | 73.72 | 3.33 | -6.92 | 62.69 | 1.23 | - |
| xgboost | 1.000 | 54.8 | 75.12 | 3.32 | -12.52 | 65.13 | 1.47 | 56.40 |
| catboost | 1.000 | 54.9 | 74.41 | 3.32 | -14.55 | 68.47 | 1.20 | 72.20 |
| daily_naive | 1.000 | 61.3 | 86.84 | 3.78 | -0.18 | 66.26 | 1.77 | 0.00 |
| ets | 1.000 | 62.6 | 84.81 | 3.88 | -0.03 | 65.97 | 1.46 | 247.60 |
| naive_blend | 1.000 | 63.8 | 85.47 | 3.96 | 0.56 | 72.72 | 1.28 | 0.00 |
| sarima | 1.000 | 66.9 | 89.50 | 4.16 | -3.15 | 71.87 | 1.46 | 452.30 |
| prophet | 1.000 | 85.9 | 110.94 | 5.22 | 4.84 | 93.93 | 1.46 | 27.00 |
| weekly_naive | 1.000 | 89.0 | 118.61 | 5.54 | 1.30 | 97.02 | 1.69 | 0.00 |

### d7 (pairs 61488, origins 372)

| Model | Coverage | MAE (common) | RMSE | WAPE % | Bias | Peak MAE | Peak timing h | CPU s |
|---|---|---|---|---|---|---|---|---|
| ensemble_all_mean | 1.000 | 68.3 | 91.87 | 4.14 | -1.73 | 73.42 | 1.25 | - |
| ensemble_ml_mean | 1.000 | 69.7 | 94.66 | 4.22 | -2.33 | 75.31 | 1.29 | - |
| ridge | 1.000 | 70.0 | 94.06 | 4.24 | 7.58 | 73.78 | 1.34 | 3.20 |
| lightgbm | 1.000 | 72.2 | 97.99 | 4.37 | -5.18 | 77.84 | 1.48 | 43.60 |
| xgboost | 1.000 | 73.0 | 99.14 | 4.42 | -7.08 | 79.03 | 1.56 | 48.20 |
| catboost | 1.000 | 74.1 | 101.14 | 4.49 | -4.64 | 81.51 | 1.30 | 105.50 |
| ets | 1.000 | 74.6 | 101.53 | 4.52 | 0.47 | 78.60 | 1.46 | 378.50 |
| sarima | 1.000 | 77.4 | 102.55 | 4.68 | -7.30 | 82.71 | 1.46 | 629.50 |
| naive_blend | 1.000 | 77.8 | 104.57 | 4.71 | 0.66 | 81.30 | 1.43 | 0.00 |
| daily_naive | 1.000 | 79.7 | 109.10 | 4.83 | 0.40 | 80.73 | 1.65 | 0.00 |
| weekly_naive | 1.000 | 91.5 | 121.87 | 5.54 | 0.91 | 97.02 | 1.69 | 0.00 |
| prophet | 1.000 | 91.8 | 118.11 | 5.56 | 4.05 | 100.53 | 1.46 | 34.40 |

### d30 (pairs 37656, origins 57)

| Model | Coverage | MAE (common) | RMSE | WAPE % | Bias | Peak MAE | Peak timing h | CPU s |
|---|---|---|---|---|---|---|---|---|
| ensemble_all_mean | 1.000 | 86.6 | 112.71 | 5.25 | -7.93 | 96.70 | 1.59 | - |
| ensemble_ml_mean | 1.000 | 89.2 | 117.40 | 5.41 | -6.88 | 102.15 | 1.47 | - |
| ridge | 1.000 | 91.3 | 119.57 | 5.53 | 4.78 | 100.81 | 1.60 | 2.20 |
| lightgbm | 1.000 | 95.0 | 125.45 | 5.76 | -18.55 | 110.21 | 1.63 | 107.50 |
| sarima | 1.000 | 103.5 | 131.19 | 6.27 | -25.07 | 113.60 | 1.72 | 134.50 |
| prophet | 1.000 | 105.8 | 135.58 | 6.41 | 4.46 | 119.62 | 1.72 | 8.90 |
| ets | 1.000 | 106.6 | 139.22 | 6.46 | -5.28 | 117.68 | 1.72 | 74.90 |
| naive_blend | 1.000 | 109.3 | 141.70 | 6.62 | -4.63 | 118.33 | 1.72 | 0.00 |
| daily_naive | 1.000 | 111.1 | 144.60 | 6.73 | -10.49 | 118.26 | 1.82 | 0.00 |
| weekly_naive | 1.000 | 119.7 | 154.83 | 7.25 | 1.24 | 128.68 | 1.92 | 0.00 |

### m12 (pairs -, origins -)

| Model | Coverage | MAE (common) | RMSE | WAPE % | Bias | Peak MAE | Peak timing h | CPU s |
|---|---|---|---|---|---|---|---|---|
| seasonal_naive | 1.000 | 71,769.8 | 89,659.92 | 5.94 | -57,579.46 | - | - | 0.00 |
| ets | 1.000 | 86,802.8 | 103,106.07 | 7.18 | -59,951.17 | - | - | 3.70 |
| sarima | 1.000 | 107,590.4 | 128,812.89 | 8.90 | -85,750.06 | - | - | 2.72 |
| prophet | 1.000 | 122,466.2 | 139,518.16 | 10.13 | -114,734.86 | - | - | 1.34 |

## Results - test (2025, run once)

### rolling24 (pairs 210240, origins 8783)

| Model | Coverage | MAE (common) | RMSE | WAPE % | Bias | Peak MAE | Peak timing h | CPU s |
|---|---|---|---|---|---|---|---|---|
| ridge | 1.000 | 49.2 | 66.90 | 2.88 | -3.94 | 49.46 | 0.88 | 4.60 |
| ensemble_ml_mean | 1.000 | 49.6 | 67.74 | 2.90 | -6.15 | 56.71 | 0.97 | - |
| catboost | 1.000 | 50.8 | 70.11 | 2.98 | -7.63 | 59.93 | 1.22 | 71.80 |
| lightgbm | 1.000 | 51.5 | 70.73 | 3.01 | -6.20 | 58.51 | 1.12 | 36.50 |
| xgboost | 1.000 | 52.7 | 72.45 | 3.08 | -6.84 | 61.36 | 1.35 | 40.60 |
| daily_naive | 1.000 | 54.5 | 76.17 | 3.19 | -0.83 | 47.76 | 1.07 | 0.20 |
| naive_blend | 1.000 | 69.0 | 93.54 | 4.04 | -3.38 | 67.79 | 1.00 | 0.20 |
| weekly_naive | 1.000 | 108.9 | 148.62 | 6.37 | -5.93 | 110.88 | 1.53 | 0.20 |

### day_ahead (pairs 8760, origins 365)

| Model | Coverage | MAE (common) | RMSE | WAPE % | Bias | Peak MAE | Peak timing h | CPU s |
|---|---|---|---|---|---|---|---|---|
| lightgbm_weather | 1.000 | 54.5 | 74.06 | 3.19 | -14.28 | 67.37 | 1.00 | 60.30 |
| ridge_weather | 1.000 | 55.8 | 74.62 | 3.26 | -17.96 | 67.11 | 0.90 | 3.50 |
| ensemble_ml_mean | 1.000 | 55.9 | 76.73 | 3.27 | -11.95 | 68.84 | 0.96 | - |
| ridge | 1.000 | 57.1 | 77.63 | 3.34 | -14.67 | 64.41 | 0.95 | 2.60 |
| catboost | 1.000 | 57.5 | 78.80 | 3.36 | -11.29 | 72.45 | 1.04 | 86.70 |
| lightgbm | 1.000 | 58.0 | 80.14 | 3.39 | -10.85 | 71.34 | 1.12 | 50.00 |
| xgboost | 1.000 | 58.2 | 80.07 | 3.40 | -10.99 | 71.98 | 1.21 | 70.40 |
| ensemble_all_mean | 1.000 | 59.2 | 80.10 | 3.46 | -9.77 | 66.96 | 0.95 | - |
| daily_naive | 1.000 | 63.5 | 89.33 | 3.71 | -1.16 | 62.88 | 1.42 | 0.00 |
| ets | 1.000 | 64.9 | 89.14 | 3.80 | -1.48 | 67.39 | 1.24 | 235.70 |
| naive_blend | 1.000 | 73.5 | 101.13 | 4.30 | -3.55 | 75.11 | 0.98 | 0.00 |
| sarima | 1.000 | 76.6 | 121.14 | 4.48 | 0.55 | 79.22 | 1.24 | 432.00 |
| weekly_naive | 1.000 | 108.9 | 148.62 | 6.37 | -5.93 | 110.88 | 1.53 | 0.00 |
| prophet | 1.000 | 110.6 | 137.11 | 6.47 | -19.67 | 116.35 | 1.24 | 24.50 |

### d7 (pairs 61320, origins 371)

| Model | Coverage | MAE (common) | RMSE | WAPE % | Bias | Peak MAE | Peak timing h | CPU s |
|---|---|---|---|---|---|---|---|---|
| ets | 1.000 | 82.8 | 115.96 | 4.85 | -3.21 | 88.27 | 1.24 | 273.80 |
| ensemble_ml_mean | 1.000 | 83.1 | 113.01 | 4.86 | -10.54 | 95.42 | 1.11 | - |
| ensemble_all_mean | 1.000 | 83.1 | 111.16 | 4.86 | -10.55 | 91.75 | 1.08 | - |
| ridge | 1.000 | 83.5 | 111.98 | 4.88 | -12.86 | 92.23 | 1.09 | 3.80 |
| catboost | 1.000 | 84.8 | 115.76 | 4.96 | -9.25 | 96.77 | 1.31 | 112.40 |
| lightgbm | 1.000 | 85.0 | 116.03 | 4.98 | -9.89 | 98.38 | 1.29 | 51.90 |
| xgboost | 1.000 | 86.5 | 118.48 | 5.06 | -10.18 | 100.39 | 1.39 | 51.00 |
| daily_naive | 1.000 | 87.6 | 122.98 | 5.13 | -3.25 | 85.44 | 1.36 | 0.00 |
| naive_blend | 1.000 | 90.3 | 125.00 | 5.28 | -4.59 | 91.21 | 1.19 | 0.00 |
| sarima | 1.000 | 93.8 | 134.31 | 5.49 | -6.71 | 99.61 | 1.24 | 474.80 |
| weekly_naive | 1.000 | 108.9 | 148.62 | 6.37 | -5.93 | 110.88 | 1.53 | 0.00 |
| prophet | 1.000 | 118.9 | 146.68 | 6.95 | -21.72 | 125.86 | 1.24 | 31.50 |

### d30 (pairs 37560, origins 57)

| Model | Coverage | MAE (common) | RMSE | WAPE % | Bias | Peak MAE | Peak timing h | CPU s |
|---|---|---|---|---|---|---|---|---|
| ensemble_ml_mean | 1.000 | 110.1 | 148.00 | 6.44 | -34.10 | 125.94 | 1.21 | - |
| lightgbm | 1.000 | 111.1 | 152.01 | 6.50 | -34.85 | 127.48 | 1.50 | 31.70 |
| ridge | 1.000 | 115.6 | 151.43 | 6.76 | -33.34 | 132.08 | 1.32 | 2.90 |
| ensemble_all_mean | 1.000 | 117.1 | 152.04 | 6.85 | -24.64 | 126.46 | 1.38 | - |
| ets | 1.000 | 135.3 | 182.07 | 7.91 | -13.29 | 148.42 | 1.49 | 45.80 |
| daily_naive | 1.000 | 136.6 | 184.92 | 7.99 | -9.46 | 144.34 | 1.50 | 0.00 |
| naive_blend | 1.000 | 137.4 | 183.77 | 8.03 | -12.17 | 146.87 | 1.43 | 0.00 |
| sarima | 1.000 | 138.3 | 178.39 | 8.09 | -13.33 | 149.94 | 1.49 | 83.60 |
| prophet | 1.000 | 142.2 | 176.01 | 8.32 | -28.41 | 151.30 | 1.49 | 10.20 |
| weekly_naive | 1.000 | 151.8 | 198.88 | 8.88 | -14.88 | 161.58 | 1.66 | 0.00 |

### m12 (pairs -, origins -)

| Model | Coverage | MAE (common) | RMSE | WAPE % | Bias | Peak MAE | Peak timing h | CPU s |
|---|---|---|---|---|---|---|---|---|
| prophet | 1.000 | 58,852.7 | 75,990.22 | 4.72 | -20,977.06 | - | - | 1.73 |
| seasonal_naive | 1.000 | 63,307.0 | 78,818.43 | 5.07 | -38,788.04 | - | - | 0.01 |
| ets | 1.000 | 66,105.1 | 82,427.54 | 5.30 | -23,410.64 | - | - | 5.44 |
| sarima | 1.000 | 81,487.3 | 101,312.50 | 6.53 | 11,035.28 | - | - | 3.88 |

## Intervals (empirical residual quantiles fitted on validation 2024, scored on test 2025)

| Horizon | Model | 80 % cov. | 95 % cov. | 80 % width |
|---|---|---|---|---|
| rolling24 | daily_naive | 0.789 | 0.946 | 170 |
| rolling24 | weekly_naive | 0.752 | 0.888 | 305 |
| rolling24 | naive_blend | 0.749 | 0.902 | 193 |
| rolling24 | ridge | 0.785 | 0.946 | 148 |
| rolling24 | lightgbm | 0.774 | 0.938 | 150 |
| rolling24 | xgboost | 0.757 | 0.932 | 148 |
| rolling24 | catboost | 0.770 | 0.934 | 147 |
| rolling24 | ensemble_ml_mean | 0.769 | 0.938 | 143 |
| day_ahead | daily_naive | 0.776 | 0.956 | 195 |
| day_ahead | weekly_naive | 0.749 | 0.887 | 303 |
| day_ahead | naive_blend | 0.753 | 0.900 | 209 |
| day_ahead | ridge | 0.779 | 0.941 | 170 |
| day_ahead | lightgbm | 0.779 | 0.933 | 168 |
| day_ahead | xgboost | 0.776 | 0.935 | 170 |
| day_ahead | catboost | 0.774 | 0.931 | 170 |
| day_ahead | ridge_weather | 0.791 | 0.945 | 167 |
| day_ahead | lightgbm_weather | 0.800 | 0.952 | 168 |
| day_ahead | ets | 0.790 | 0.949 | 202 |
| day_ahead | sarima | 0.768 | 0.935 | 215 |
| day_ahead | prophet | 0.661 | 0.845 | 274 |
| day_ahead | ensemble_ml_mean | 0.771 | 0.930 | 161 |
| day_ahead | ensemble_all_mean | 0.774 | 0.928 | 173 |
| d7 | daily_naive | 0.779 | 0.921 | 260 |
| d7 | weekly_naive | 0.752 | 0.888 | 305 |
| d7 | naive_blend | 0.754 | 0.900 | 252 |
| d7 | ridge | 0.729 | 0.889 | 225 |
| d7 | lightgbm | 0.746 | 0.913 | 233 |
| d7 | xgboost | 0.740 | 0.909 | 234 |
| d7 | catboost | 0.760 | 0.918 | 241 |
| d7 | ets | 0.776 | 0.923 | 242 |
| d7 | sarima | 0.734 | 0.904 | 250 |
| d7 | prophet | 0.662 | 0.842 | 295 |
| d7 | ensemble_ml_mean | 0.739 | 0.910 | 225 |
| d7 | ensemble_all_mean | 0.730 | 0.896 | 222 |
| d30 | daily_naive | 0.718 | 0.867 | 368 |
| d30 | weekly_naive | 0.706 | 0.873 | 399 |
| d30 | naive_blend | 0.713 | 0.867 | 366 |
| d30 | ridge | 0.699 | 0.872 | 300 |
| d30 | lightgbm | 0.755 | 0.893 | 311 |
| d30 | ets | 0.713 | 0.869 | 359 |
| d30 | sarima | 0.646 | 0.838 | 328 |
| d30 | prophet | 0.654 | 0.823 | 340 |
| d30 | ensemble_ml_mean | 0.730 | 0.878 | 298 |
| d30 | ensemble_all_mean | 0.669 | 0.843 | 283 |

## Day-Ahead cutoff sensitivity (validation 2024, MAE)

Label 12 is the experimental D-1 cutoff; labels 10 and 14 move it via `latency` (+2 / -2).

| Model | label 10 | label 12 | label 14 |
|---|---|---|---|
| daily_naive | 64.3 | 62.4 | 60.8 |
| ridge | 56.1 | 54.4 | 52.9 |
| lightgbm | 55.3 | 54.0 | 52.0 |
| ridge_weather | 55.0 | 53.7 | 52.1 |
| ensemble_ml_mean | 53.9 | 52.5 | 50.7 |

## Rolling 24h peak metrics per origin (corrected 2026-12-12, QA #13 P2)

The rolling 24h peak columns in the tables above came from (origin, calendar day) groups with all
24 labels, which kept only the day-aligned origins: 365 of 8,783 in 2025 (about 4 %). Peaks are now
scored per origin over its own 24 targets, whatever days they span, with window coverage reported.
**These figures replace the rolling 24h peak columns above.** Common pairs; computed from the stored
private forecasts of the same run (models not refitted). Point metrics (MAE) are unchanged.

| Period | Model | MAE | Peak MAE | Peak bias | Peak timing h | Windows scored | Old day-groups |
|---|---|---|---|---|---|---|---|
| validation | catboost | 46.6 | 47.1 | -21.9 | 2.58 | 8,761/8,807 (0.995) | 366 |
| validation | ensemble_ml_mean | 45.7 | 47.3 | -21.8 | 2.47 | 8,761/8,807 (0.995) | 366 |
| validation | daily_naive | 53.5 | 48.3 | 0.0 | 3.12 | 8,761/8,807 (0.995) | 366 |
| validation | xgboost | 47.8 | 48.3 | -18.6 | 2.59 | 8,761/8,807 (0.995) | 366 |
| validation | lightgbm | 47.5 | 48.7 | -22.0 | 2.51 | 8,761/8,807 (0.995) | 366 |
| validation | ridge | 47.8 | 49.3 | -19.9 | 2.62 | 8,761/8,807 (0.995) | 366 |
| validation | naive_blend | 60.5 | 61.5 | -7.4 | 2.75 | 8,761/8,807 (0.995) | 366 |
| validation | weekly_naive | 91.5 | 96.0 | 0.7 | 3.26 | 8,761/8,807 (0.995) | 366 |
| test | daily_naive | 54.5 | 45.9 | -0.7 | 2.67 | 8,737/8,783 (0.995) | 365 |
| test | ridge | 49.2 | 48.4 | -22.1 | 2.09 | 8,737/8,783 (0.995) | 365 |
| test | ensemble_ml_mean | 49.6 | 54.4 | -30.2 | 2.17 | 8,737/8,783 (0.995) | 365 |
| test | lightgbm | 51.5 | 56.0 | -29.1 | 2.43 | 8,737/8,783 (0.995) | 365 |
| test | catboost | 50.8 | 57.1 | -33.2 | 2.54 | 8,737/8,783 (0.995) | 365 |
| test | xgboost | 52.7 | 58.7 | -30.0 | 2.58 | 8,737/8,783 (0.995) | 365 |
| test | naive_blend | 69.0 | 67.5 | -9.2 | 2.35 | 8,737/8,783 (0.995) | 365 |
| test | weekly_naive | 108.9 | 110.7 | -6.0 | 3.13 | 8,737/8,783 (0.995) | 365 |

Reading: on rolling peaks the daily seasonal naive is best in 2025 (45.9 vs ridge 48.4); the ML
models under-forecast the peak (bias about -22 to -33). The point-MAE ranking does not carry over to
peaks; any selection for peak use needs this metric (CENTRAL decision). Peak timing within a 24 h
window is measured in hours between the window positions of the two maxima.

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
D-1 12:00 Day-Ahead cutoff is experimental (labels 10 and 14 tested above). 2025 is the untouched
test year: no model, setting or interval is tuned on it. No production model is selected and nothing
issues forecasts.

## Not done / limitations

- No production model is selected, nothing is scheduled or deployed; that is CENTRAL's decision.
- GSE's own forecasts are **not** compared: no verified pre-cutoff publication evidence for the
  history; files whose stated date disagrees with content stay quarantined (#8).
- Weather is one point (Tbilisi) and research-only (Open-Meteo terms not confirmed for operational use).
- Holidays are not used (opt-in, UNVERIFIED calendar).
- d7/d30 intervals under-cover (≈0.70-0.75 at 80 %): not fit for operational use without recalibration.
- OpenSTEF 4.10 was installed but not integrated (timestamp API needs a leakage review);
  Chronos-2 not run (needs torch and huggingface.co, not allowed here). Deep learning not justified yet.
- Unit, demand definition and hour convention remain UNCONFIRMED.
- Private forecasts and per-hour outputs stay outside Git; only these aggregates are committed.
