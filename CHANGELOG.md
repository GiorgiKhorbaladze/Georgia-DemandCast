# Initial private bootstrap: historical workbook validation and Streamlit archive.
# Audit fixes for PR #2: reject Excel booleans and unexpected rows after the calendar; bilingual empty and invalid archive states; byte-exact CSV download; wider .gitignore with a tracked-file guard in CI.
# Data access: owner upload (passphrase, session only), private S3-compatible or HTTPS store with SigV4 and SHA-256 pin, local file; bilingual not-connected state.
# Historical analytics (experimental branch): annual, monthly, weekly, hourly and day-type profiles, seasonality, peaks and minima, duration curves, growth rates; GSE public-source findings.
# Weather: Open-Meteo client for ten Georgian points (archive, historical forecast, previous runs), degree days, temperature sensitivity and regional weighting (research).
# Dashboard (Issue #4): ten bilingual pages (Overview, Actual Demand, Forecasts, History, Weather & Demand, Load Profiles, Models & Accuracy, Downloads, Data Quality, Methodology), navy/teal Plotly theme, freshness and quality badges, explicit empty states; aggregate results folder (local or private store) built by src/results_bundle.py.
