# PostgreSQL / Supabase Free - owner setup (synthetic first)

Status: adapter tested on synthetic data only (local PostgreSQL 16 and the CI `postgres` job).
No real database has been created and no data has been transferred. Activating a real project,
and loading any non-synthetic dataset into it, needs the owner's decision.

Free-tier limits change; check them on supabase.com before relying on them (at the time of
writing the published figures were about 500 MB database storage and a pause of inactive free
projects - UNVERIFIED here). `storage_report` shows usage against a configurable limit.

## Owner steps
1. supabase.com -> New project (Free plan, region nearest Tbilisi, e.g. Frankfurt). Store the
   database password in a password manager only.
2. SQL editor -> run `db/001_schema.sql`, then `db/002_supabase.sql` (both are re-runnable).
3. SQL editor, two different strong passwords:
   `ALTER ROLE demandcast_writer PASSWORD '<writer password>';` (GitHub Actions: writes)
   `ALTER ROLE demandcast_app PASSWORD '<app password>';` (public Streamlit app: read-only)
4. Do not add the `demandcast` schema to "Exposed schemas" in the API settings: the app reads
   through a database connection, not the REST API.
5. Connection string (Project settings -> Database, session pooler):
   `postgresql://<role>.<project-ref>:<password>@<pooler-host>:5432/postgres?sslmode=require`
   - GitHub: Settings -> Secrets -> Actions -> `DEMANDCAST_PG_DSN` = the **demandcast_writer** DSN.
     This activates `.github/workflows/pg-sync.yml` (hourly; GSE primary, Pipeworx failover, GSE day-ahead).
   - Streamlit Cloud: App -> Settings -> Secrets -> `[postgres] dsn_readonly` = the **demandcast_app** DSN.
     Never give the app the writer DSN.
6. Synthetic smoke test from a trusted machine:
   `DEMANDCAST_TEST_PG_DSN=<dsn of a disposable project> python -m unittest tests.test_pgstore`
   (the tests drop and recreate the `demandcast` schema: never point them at a project with real data).
7. Publishing a dataset requires a recorded approval:
   `UPDATE demandcast.datasets SET published = true, approved_by = '<name>', approved_on = current_date WHERE name = '<dataset>';`

8. Load the archive once from a trusted machine (writer DSN, final 2026 workbook):
   `python -m src.pgstore import --archive data/processed/demand.csv --dataset historical`
   It stays invisible to the public until step 7 is done for `historical`; live data likewise
   needs `live_gse` / `gse_day_ahead` rows published (INSERT into demandcast.datasets with approval).

## Operations
- Import: `python -m src.pgstore import --archive <csv> --dataset historical` - the same file twice
  is a no-op; a changed value becomes a new version, older versions stay.
- Usage: `python -m src.pgstore report`.
- Backup: `python -m src.pgstore backup --out <folder>` (CSV per table + SHA-256 manifest).
  Keep backups outside Git.
- Restore: as the schema owner into an empty schema (`schema`, then `restore --from <folder>`); files are checked
  against the manifest before anything is written.
- All data tables are append-only (UPDATE/DELETE/TRUNCATE raise). `issued_at`, `received_at` and
  `received_utc` are set by the database. Forecast batches are `research_only` by default;
  the writer can only issue forecasts through the validated function. Operational issuance needs CENTRAL approval of model, units and hour convention (UNCONFIRMED).

## Rollback
Drop the secrets; the app falls back to its local store or the synthetic demo. In Supabase:
`DROP SCHEMA demandcast CASCADE;` after taking a backup.
