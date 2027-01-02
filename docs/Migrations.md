# Database migrations: owner runbook

Migrations are applied **only by the owner**, in the Supabase SQL editor (or `psql` as the project
owner role). No workflow applies them. This page gives the order, the checks before and after, and
the rollback for each file that is on `main`.

## Check first (read-only)
- **Actions, Schema check (read-only), Run workflow**, or locally:
  `python -m src.migrate_check --dsn "$DEMANDCAST_PG_DSN"`.
- It reads only the catalog and `max()` times in a `READ ONLY` transaction and never prints the DSN.
- **Exit codes:**
  - 0: schema complete and operations data readable;
  - 2: a required migration missing, or `issue_forecast` altered;
  - 3: schema complete but an operations query unavailable (not a pass for operational validation);
  - 1: connection error.
- **Detection:**
  - 001-007 are detected by an object each file creates. This is indicative only: it does not prove every statement ran.
  - 008 is verified functionally: the stored body of `demandcast.issue_forecast(jsonb)` (exact signature) must equal the body in `db/008` of the checked-out commit. The db/001 body is reported as the old guard; any other body as ALTERED.
  - Run the check from the commit whose db/008 you apply.
- Each query runs in its own savepoint inside one `READ ONLY` transaction, so a failed query (missing table, no privilege) does not end the read-only mode.
- Output: one line per migration, plus the latest `live_records` receipt and the latest Day-Ahead and
  rolling issue times.

## Order and state as of 2027-01-02
The live sync log of 2027-01-02 11:27 UTC (15:27 Tbilisi, run 53290922605) shows each Day-Ahead
batch refused with "refused by the database decision-time guard; apply db/008". That run was after
12:00 Tbilisi. The old db/001 guard accepts a Day-Ahead batch issued by D-1 12:00, so this is
consistent with **008 not being applied**. It does not show that every Day-Ahead issue fails: a run
between 08:00 and 12:00 would still pass the old guard. Rolling batches are still issued. The state of the other files has not been read from the production
database; run the check.

| File | Needed by | Idempotent | What it changes | Rollback |
|---|---|---|---|---|
| 001-003 | everything, including Day-Ahead | yes (`IF NOT EXISTS`, `CREATE OR REPLACE`) | schema, roles, scoring | not applicable (base) |
| 004 `provisional` | provisional sync only (not Day-Ahead) | yes | adds `provisional_hourly` | not applicable |
| 005 `collector_status` | #64 heartbeat (merged) | yes | adds `collector_runs` | `DROP TABLE demandcast.collector_runs;` (the collector then skips the heartbeat) |
| 007 `ecmwf_vintages` | collector #77, candidate #75 | yes | adds an append-only table, RLS, grants | only while empty: `DROP TABLE demandcast.ecmwf_vintages CASCADE;` |
| **008 `da_decision_1700`** | **Day-Ahead issuance now** | yes | replaces `issue_forecast(jsonb)`: guard D-1 12:00 becomes D-1 17:00 (inclusive); also recreates `storage_report` (definition identical to db/001) and re-asserts the grants on `issue_forecast` (REVOKE from PUBLIC, EXECUTE to `demandcast_ingest`) | re-run only the `issue_forecast` definition and its grants from `db/001_schema.sql` (not the whole file) |
| 010 `rls_owner_tables` | defense in depth (optional) | yes | RLS on `final_mappings` (no policy: owner only, as its grants) and `collector_runs` (SELECT ingest/app, INSERT ingest, as the 005 grants); fails closed before any change on an unexpected policy, FORCE RLS or grant drift, and verifies the exact end state | see "010: apply and rollback" below; never a blanket disable |
| 009 (in #76, not on main) | provenance | yes | adds a table, functions, a view | not yet on main |

There is no `006` on `main` (it belongs to #67).

## Production state 2027-01-02 and the Day-Ahead step (decoupled from 004/005)

Read-only check run 53321999234 (exit 2): 001, 002, 003 present; 004, 005 missing; 007 not
applied; 008 not applied (old 12:00 guard). Last Day-Ahead issue 2026-12-30 10:24 Tbilisi.

**008 does not depend on 004 or 005.** db/008 replaces `issue_forecast(jsonb)` and `storage_report`
(both from 001) and grants EXECUTE to `demandcast_ingest` (from 001/002). It reads no table of 004
(`provisional_hourly`) or 005 (`collector_runs`). Shown by `test_day_ahead_needs_only_001_002_003_008`:
on 001+002+003 only, 008 applies, the checker reads the 17:00 guard, and a real Day-Ahead issue goes
through `pgstore.issue_forecast`. 004 (provisional sync) and 005 (collector heartbeat) serve other
features and can follow separately.

Pinned files (commit `40a5561` of main; check the hash before running):

| Step | File | sha256 |
|---|---|---|
| 1 (now) | db/008_da_decision_1700.sql | `0f63a057e0278e8f46d68162a3808aa0a82d67ee6a295dfc287f03be82d337e6` |
| 2 (later, own decision) | db/004_provisional.sql | `79a43d2c4edeba147dae957aaf53baaeeefcca0a7b63d6fcaa72e0e85ac7a9bd` |
| 3 (later, own decision) | db/005_collector_status.sql | `261ff6b840e21fd924694548af03aa160d3a9eecb1db0798cc600f0546f2a414` |

Step 1 is a generated, fail-closed script. Nothing is run by this tool; it only prints text.

```
python -m src.migrate_check --emit apply_008 > apply_008.sql      # at the merged commit of this PR
```

The same text is committed as `db/ops/apply_008.sql` (and `db/ops/rollback_008.sql`); a test keeps
both equal to the generator. Paste the whole of `db/ops/apply_008.sql` from the merged commit into the Supabase SQL editor as the database owner and run it once.
The script:
- opens a transaction with `SET LOCAL lock_timeout = '5s'` and `statement_timeout = '60s'`;
- preconditions (`DO ... RAISE EXCEPTION`): 001, 002, 003 present; `issue_forecast(jsonb)` is either
  the exact db/001 body or already the db/008 body (md5 of the stored body, not a text search);
- the unchanged db/008 file;
- verification (`DO ... RAISE EXCEPTION`): the stored body equals the db/008 body exactly (md5),
  `demandcast_ingest` can execute it, PUBLIC cannot;
- `COMMIT`. Any raised check aborts the transaction and the final COMMIT becomes a ROLLBACK: nothing
  is changed. A paste that alters the text (line endings, whitespace) fails verification, closed.

Tested in `test_emitted_apply_and_rollback_fail_closed`: refusal without 003, apply, idempotent
re-apply, rollback, refused rollback of a non-008 body, a failing verification that leaves the
previous body in place, and the grant re-asserted.

Verification after the script:
1. Dispatch "Schema check (read-only)" with `scope = day_ahead`: expect exit 0 and
   `008 applied (issue_forecast body = db/008)`. With `scope = all` it still exits 2 while 004/005 are
   missing; that is expected and does not affect Day-Ahead.
2. **Restoration is not shown by the script, CI or the check.** It is shown only by an actual issue:
   a complete, immutable 24-value Day-Ahead batch for the next day, issued by the live issuer at or
   before 17:00:00 Tbilisi (13:00 UTC), in `latest_day_ahead_issued_utc` and `demandcast.issued`,
   with no "apply db/008" warning in that run's log. No backdating: a day whose 17:00 has passed is
   not issued.

Rollback (restores the old 12:00 guard; issued forecasts stay, the archive is append-only):

```
python -m src.migrate_check --emit rollback_008 > rollback_008.sql
```

It requires the current body to be exactly the db/008 body, re-creates only the db/001
`issue_forecast(jsonb)` statement with its REVOKE/GRANT, and verifies the db/001 body and the grants
the same way. `storage_report` needs no rollback (identical body). The 008 file's own header says
"nothing else changes"; that is imprecise (it also recreates `storage_report` and re-asserts grants).
The file is left unchanged so its hash stays pinned.

Timing after 008: the live sync is scheduled hourly (`17 * * * *`), but GitHub ran it only 5 times
between 2027-01-01 08:15 and 2027-01-02 11:27 UTC (gaps of 4-8 hours). A delayed or skipped schedule
can miss the 17:00 window for a day; #79 adds a second issuer inside the 5-minute GSE loop. This is a
known limitation, not a guarantee of daily issuance.

## 010: apply and rollback

1. **Capture the pre-state.** Run "Schema check (read-only)" and keep the output.
   - The 010 line must read `not applied (optional)`; that is state *missing*: both tables have RLS off and no policy.
   - Any ALTERED state: stop, and do not apply.
2. **Apply** `db/010_rls_owner_tables.sql` as the owner in ONE transaction (SQL editor: `BEGIN;`, the whole file, `COMMIT;`).
   - Every check raises before any change if the start state is unexpected, so a failed run leaves the pre-state.
   - The end state is verified exactly.
3. **Check again.** The 010 line must read `applied`.
   - ALTERED makes the check exit 2; a correct 010 does not.
4. **Rollback**, only if the captured pre-state in step 1 was *missing* (it always is when step 1 passed), in one transaction:
   ```
   BEGIN;
   DROP POLICY IF EXISTS collector_runs_read ON demandcast.collector_runs;
   DROP POLICY IF EXISTS collector_runs_insert ON demandcast.collector_runs;
   ALTER TABLE demandcast.collector_runs DISABLE ROW LEVEL SECURITY;
   ALTER TABLE demandcast.final_mappings DISABLE ROW LEVEL SECURITY;
   COMMIT;
   ```
   This restores exactly the captured state.
   - If the pre-state already had RLS or policies (the check then read `applied` before step 2), 010 changed nothing and there is nothing to roll back. Do not disable.
   - Grants are never changed by 010 or by this rollback.

## What this page does not cover
- Secrets, variables and `ECMWF_COLLECT_APPROVED` (see docs/Weather.md and #77).
- `006` (#67) and `009` (#76): apply only after their PRs pass QA and are merged.
