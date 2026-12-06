Read docs/Project-Instructions.md and docs/Backlog.md. Start with source discovery and a small reviewable PR. Preserve originals and hashes. Confirm demand definition, source publication permissions, units, hour convention, reconciliation, revisions and 2026 coverage. Prepare versioned Parquet and DuckDB queries after schema verification. Use observed hours only.
Train separately from Streamlit. Implement chronological seasonal naive baselines, then statistical and ML challengers with common information cutoffs, archived weather and untouched test period. Separate rolling 24h, fixed Day-Ahead, 7d, 30d and annual horizons. Archive issued_at, weather vintage, model version, input cutoff and target. Expose historical vs prospective MAE, RMSE, WAPE, bias and peak timing separately. Introduce deep learning only on demonstrated merit.
Build all ten agreed pages with responsive navy/teal styling and Plotly, based on design/. Report tests, limitations and rollback per PR. Do not self-approve.

## Repository rules (binding; GitHub Free cannot enforce them technically)
- Never push directly to `main`. All changes go through a pull request from a non-`main` branch.
- Never force-push, rebase or otherwise rewrite published history, on any branch.
- Never approve, or merge, your own pull request. Never merge any pull request without a recorded independent QA verdict of APPROVED on its exact current HEAD SHA and owner approval where docs/Audit-Work.md requires it. Do not enable auto-merge.
- Before starting any new task, list the open and recently closed Issues, pull requests and branches, and build on or reference existing work instead of duplicating it.
- Keep owner workbooks, derived observations, file hashes/manifests (`data/manifest/`) and design references out of Git; CI uses synthetic data only.
- Preserve source values exactly: no rounding, scaling or reinterpretation of fractional values.
- Unit, demand definition and hour-interval convention remain UNCONFIRMED until documentary evidence is recorded in docs/Source-Discovery.md; do not present them as facts in code, UI or docs. Do not use unverified external data.
