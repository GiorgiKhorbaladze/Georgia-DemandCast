# Dashboard (Issue #4)

Ten pages, Georgian and English, selected in the sidebar (deep link: `?page=<key>`).

| Key | Page | Needs | Shows when the input is missing |
|---|---|---|---|
| overview | Overview / მიმოხილვა | archive; optional tournament results | badges and "not connected" |
| actual | Actual Demand | archive | live feed "not connected" (direct GSE ingestion awaits QA of PR #8) |
| forecasts | Forecasts | backtest forecasts (results) | "no operational forecasts are issued" (always, until CENTRAL approves a model and the registry) |
| history | History | archive | "not connected" |
| weather | Weather & Demand | weather results; archive for the scatter | "not connected" |
| profiles | Load Profiles | archive | "not connected" |
| models | Models & Accuracy | tournament results | prospective section always separate and empty until forecasts are issued |
| downloads | Downloads | archive and/or results | "not connected" |
| quality | Data Quality | archive | "not connected" |
| methodology | Methodology | nothing | - |

## Rules the pages follow
- No figure is shown without its input: missing data gives a dashed "not available" box, never a placeholder value.
- Values are displayed rounded; downloads of the archive are byte for byte.
- Unit, demand definition and hour convention are labelled UNCONFIRMED. Hour labels 1-24 are plotted at
  position date + (label - 1) h, which is not a clock timestamp.
- The bundled holiday list is off by default and marked UNVERIFIED when switched on.
- Backtest (historical) results and prospective (issued) forecasts are always in separate sections.
- Freshness: days since the last observation in the archive (warning above 2 days).

## Results folder
`python -m src.results_bundle --archive <demand.csv> --tournament <dir> --weather --out data/results`
writes aggregate files only (tournament metrics JSON, day-ahead backtest forecasts CSV, weather
sensitivity JSON, daily weighted temperature CSV, bundle.json with the archive SHA-256). The app reads
it from `DEMANDCAST_RESULTS` (default `data/results`, ignored by Git) or, when the owner approves a
private store, from `[private_store].results_prefix` with the same read-only credentials.

## Tests
`tests/test_dashboard.py` renders every page in both languages without data (checks the empty
state and that no table is shown) and with a synthetic archive and synthetic results.
Screenshots were checked at 1440 px and 390 px.

## Limitations
- Streamlit Cloud deploys `main`; this branch is not visible on the public app until merged.
- The live page needs PR #8 (independent QA pending). Weather results need the owner's decision on
  Open-Meteo terms (free tier is non-commercial).
