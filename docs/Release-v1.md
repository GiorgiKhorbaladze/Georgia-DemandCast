# Release v1.0 - public read-only site

Status: release candidate. The public shell runs on synthetic data until the owner approves real
datasets. Operational forecast issuance stays inactive (CENTRAL decision).
This is the deployment mode chosen by the owner (public repository, public site). The private
alternative and the shared viewer gates are in [Private-Deployment.md](Private-Deployment.md).

## What a visitor sees
- Ten bilingual pages, read-only, no sign-in (`[public] enabled = true`).
- Data: only what `config/public_datasets.json` approves. Shipped state: `synthetic_demo` only, shown
  with a "SYNTHETIC" banner. Real archive, results, live GSE actuals and the GSE day-ahead forecast are
  listed as `pending_owner_approval` and shown as inactive.
- Sidebar "System status": version, build SHA (git HEAD of the deployed clone), data end date and
  the state of every feature (active / inactive).

## Protected owner paths
"Owner sign-in" (sidebar) uses `[viewer_access]`. Only after it: owner upload (with its own
passphrase), unapproved private-store data, live feeds not yet approved. An anonymous session drops
any owner archive held in it. Tests: `tests/test_public.py` (anonymous pages in both languages,
negative owner-path tests, unapproved store archive never shown, approved SHA shown).

## Publishing real data (owner)
1. Decide publication rights for each dataset (archive, results, GSE actuals, GSE day-ahead).
2. For a file dataset, put the exact SHA-256 in the manifest; the site shows it only if the served
   file has that SHA-256:
   - archive: SHA-256 of the private-store `demand.csv` (shown in the owner view caption);
   - results: the whole-bundle digest `_sha256` from `src/results.py` (owner view).
3. Set `status = "approved"`, `approved_by`, `approved_on`; merge through a reviewed PR.

## Streamlit Community Cloud (free)
Repository `GiorgiKhorbaladze/Georgia-DemandCast`, branch `main`, main file `app.py`, app URL
`georgia-demandcast`, Python 3.12. Secrets: copy `.streamlit/secrets.example.toml`, set
`[public] enabled = true`, a `[viewer_access] passphrase_sha256`, an `[owner_upload] passphrase_sha256`;
add `[private_store]` only after a store is approved. Sharing: public.

## Smoke evidence (this branch)
- `python -m unittest discover -s tests`: all pass (CI).
- Chromium, iPhone 13 viewport, public mode: all ten pages, 0 exceptions, 0 page errors, no
  horizontal overflow (390/390 px).
