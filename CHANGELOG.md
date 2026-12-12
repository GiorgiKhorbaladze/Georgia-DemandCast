# Initial private bootstrap: historical workbook validation and Streamlit archive.
# Audit fixes for PR #2: reject Excel booleans and unexpected rows after the calendar; bilingual empty and invalid archive states; byte-exact CSV download; wider .gitignore with a tracked-file guard in CI.
# Milestone 1 (partial): source discovery record, private raw-file manifest check, daily Max/Min validation, governance rules in CLAUDE.md, GSE source-check instructions.
# Weather: Open-Meteo client for ten Georgian points (archive, historical forecast, previous runs), degree days, temperature sensitivity and regional weighting (research).
# #11 re-audit (2026-12-12): weightings scored on common holdout days with counts reported; best-by-holdout selection marked exploratory; research only.
# Historical analytics (experimental branch): annual, monthly, weekly, hourly and day-type profiles, seasonality, peaks and minima, duration curves, growth rates; GSE public-source findings.
# Data access: owner upload (passphrase, session only), private S3-compatible or HTTPS store with SigV4 and SHA-256 pin, local file; bilingual not-connected state.
# #9 re-audit (2026-12-12): viewer gate before the upload panel, any session archive and every read; denied or revoked access drops the session archive; a pinned-store mismatch stops without local fallback.
# Dashboard (Issue #4): ten bilingual pages (Overview, Actual Demand, Forecasts, History, Weather & Demand, Load Profiles, Models & Accuracy, Downloads, Data Quality, Methodology), navy/teal Plotly theme, freshness and quality badges, explicit empty states; aggregate results folder (local or private store) built by src/results_bundle.py.
# #12 re-audit (2026-12-12): viewer gate before every page, direct link, upload panel, archive and derived-results read; upload-derived tables kept in the session only; privacy tests on all ten pages in both languages.
# #13 re-audit (2026-12-12): registry writes complete batches only and refuses retroactive or post-decision issues; rolling 24h peak metrics per origin with window coverage; research only.
# #13 (2026-12-12, CENTRAL): registry stores whole batches with run identity and checksum under a lock; strict labels and exact horizon grids; prospective scoring explicitly disabled; annual registry unsupported.
# #13 QA (2026-12-12): per-target nowcast/forecast timing inside the batch checksum; day-ahead forecast-only; forecast_positions for forecast-only metrics.
# PostgreSQL/Supabase adapter (synthetic only): append-only versioned schema, role isolation, idempotent import, live receipt provenance, transactional five-horizon forecast batches, backup/restore with SHA-256 manifest, storage report, CI postgres job, owner setup guide.
