# Data access for the dashboard

The deployed app holds no data. It looks for the private hourly archive (`demand.csv`,
2021-2025, 43,824 rows as produced by `src/ingest.py`) in this order (`src/datasource.py`):

| Order | Source | When it is used | Persistence |
|---|---|---|---|
| 1 | **Owner upload** in the sidebar | the owner entered the passphrase and uploaded `YYYY.xlsx` files | this browser session only |
| 2 | **Private store** (`[private_store]` in Streamlit secrets) | configured by the owner | permanent, outside GitHub |
| 3 | **Local file** (`DEMANDCAST_ARCHIVE` or `data/processed/demand.csv`) | local runs | the owner's machine |

With nothing configured, every page shows the bilingual "not connected" state. No value is
ever shown that does not come from one of these sources.

## Owner upload

- Off unless `[owner_upload] passphrase_sha256` is set in Streamlit secrets. Only the
  SHA-256 of the passphrase is stored and compared in constant time.
- Files must be named by year (`2024.xlsx`). They are parsed with exactly the rules of
  `src/ingest.py` in a temporary folder that is deleted at once; the result is the same bytes
  `ingest.build` writes, held in the session state, and gone when the session ends.
- The owner can download the processed `demand.csv` to place it in the private store.
- Limits: anyone who learns the passphrase can upload in their own session (they see only
  their own uploads; nothing is shared between sessions). Streamlit Community Cloud keeps
  uploads in the app container's memory; the container is managed by Streamlit (Snowflake).
  Whether the deployed app itself is private or public is set in Streamlit Cloud sharing
  settings, not in this repository: the owner should confirm it is restricted to invited
  viewers before any data is loaded.

## Private store

- `kind = "s3"`: any S3-compatible bucket, read with AWS Signature V4 (stdlib code, tested
  against the AWS documented example signature). Use a read-only key limited to one bucket.
- `kind = "https"`: any private URL with one optional auth header.
- `sha256` pins the exact archive: a different file is refused, not shown.
- Read at most once an hour per app instance (cache); errors never print the URL or keys.

Candidate stores (free tiers as described by the providers; to be re-checked by the owner
before sign-up; none is activated):

| Store | Free allowance (provider statements, not verified here) | Notes |
|---|---|---|
| Cloudflare R2 | 10 GB storage, no egress fees | sign-up may ask for a payment method; a usage cap must be checked so no charge can arise |
| Backblaze B2 | 10 GB storage | S3-compatible; check the sign-up and egress terms |
| Supabase Storage | small free project | free projects pause after inactivity; S3-compatible endpoint |
| Owner machine | unlimited | the app cannot reach it from Streamlit Cloud; local runs only |

Recommendation: decide data-use rights first (CLAUDE.md, decision 11). Then, if a cloud store
is approved, choose one whose free plan cannot bill (no card on file, or a hard cap), create a
private bucket with a read-only key, upload `demand.csv`, pin its SHA-256 in secrets.

## Not done here

- No store is created or activated; no secrets are set.
- Owner workbooks, the processed CSV and hashes stay out of Git (`.gitignore`, CI hygiene test).
