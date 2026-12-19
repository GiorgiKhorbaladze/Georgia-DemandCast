# Private deployment: owner steps, storage proposal, recovery

Status: proposal. Nothing here is activated. Each step needs the owner's decision (Issue #4, PR #9).
Free-tier limits quoted below must be re-checked on the provider's page on the day of activation.

> **Scope.** The owner chose a **public** repository and a **public** read-only site; that deployment
> is described in [Release-v1.md](Release-v1.md). This document covers only the **alternative private
> mode** (private app, invited viewers) and its gates, which the public site also uses for the owner
> view. Steps below that say "private repository" or "set the app to private" apply only if the owner
> later chooses that mode; they do not apply to the public release.

## 1. Order of gates (fail closed)

1. `[viewer_access]` absent -> the app loads **no** real data (message `gate_not_configured`).
2. Viewer not invited and wrong/no passphrase -> nothing is loaded (`access_required`).
   Any archive already held in the session is dropped (covers revoked access).
3. Only then: the owner upload panel is shown, and data is read: owner upload (this session only)
   -> private store -> local file.
4. Pinning: if the private store is pinned (`sha256`) and serves other content, the app **stops**
   (`hash_mismatch`); it never falls back to a local or older copy. Unreachable or 5xx stores do
   fall back.
`DEMANDCAST_ALLOW_LOCAL_UNGATED=1` exists for tests and local development only; never set it in a deployment.

## 2. Owner configuration steps

1. Confirm in writing the rights to use and the visibility of the demand archive.
2. Streamlit Community Cloud: deploy from the private repository and set the app to **private**;
   invite viewers by e-mail (platform setting, outside this repository).
3. App settings > Secrets: paste `[viewer_access]` from `.streamlit/secrets.example.toml` with the invited
   e-mails; optionally a viewer passphrase hash. Add `[owner_upload]` passphrase hash.
4. Do **not** add `[private_store]` until step 5 is approved.
5. Private store (optional): create the bucket private, one read-only key scoped to that bucket,
   upload `demand.csv`, put its SHA-256 in `sha256` (pinning: any other content is refused).
6. Verify: open the app logged out -> nothing shown; logged in as an invited viewer -> data shown;
   footer label names the source and never the URL or key.
7. Rotation: replace the key in Secrets, revoke the old one; no code change.

## 3. Zero-cost storage proposal

| Option | Cost | Fit | Note |
|---|---|---|---|
| A. No store: owner upload per session | 0 | works today | data leaves with the session; nothing persisted |
| B. Cloudflare R2 private bucket, read-only key | free tier (verify) | recommended if persistence is wanted | requires a card on file: risk of paid usage if limits change - owner decision |
| C. Private GitHub release asset in a separate private repo | 0 | possible | token with read scope; not in this repository; HTTPS kind |

Recommendation: start with A; move to B or C only after the owner confirms rights and accepts the
billing-account condition. The app reads one file (~1.5 MB); request volume is negligible.

## 4. Backup and restore

- Master copy: the owner's original workbooks and `demand.csv` (SHA-256 recorded in the private manifest).
- Backup: a second offline copy held by the owner; the store is a cache, not the master.
- Restore: rebuild with `python -m src.ingest` from the workbooks, compare SHA-256 with the manifest,
  re-upload, update `sha256` in Secrets.

## 5. Outage recovery

| Failure | App behaviour | Action |
|---|---|---|
| Store unreachable / 5xx | falls back to owner upload or local; bilingual error, no URL shown | wait or upload for the session |
| Redirect (3xx) | refused; credentials are never sent to the new location | check the endpoint configuration |
| Hash mismatch | refused (`hash_mismatch`), no fallback to any other copy | restore the pinned file or update the hash deliberately |
| Streamlit Cloud down | no service | run locally with the same Secrets file outside Git |
| Key leaked | - | revoke in the provider, rotate in Secrets, review access logs |
