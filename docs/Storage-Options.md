# Persistent private storage: free options compared

Status: comparison only. **Nothing is activated.** CENTRAL decision 11: persistent storage
and any public distribution wait until data-use rights are confirmed. GitHub artifacts
and cache are not an archive (decision 7). Limits below were read from the providers'
pages on 2026-12-06. Free tiers change: re-check before activation.

## What has to be stored (measured on 2026-12-05/06 files)

| Item | Size | Per day | Per year |
|---|---|---|---|
| 3-minute XML original | 2.3 KB raw, 0.63 KB gzip | 480 files: 1.1 MB raw, 0.30 MB gzip | ≈ 110 MB gzip |
| Normalised slot record (all blocks, JSON in SQLite) | ≈ 1.9 KB | ≈ 0.93 MB | ≈ 340 MB |
| Day-ahead forecast XLS original | ≈ 22 KB | 1-3 versions | ≈ 10-25 MB |
| Fetch log, revisions, anomalies | small | ≈ 0.1 MB | ≈ 40 MB |
| **Full store as built (SQLite)** | | **≈ 1.4 MB** | **≈ 0.5 GB** |
| Slim alternative: TOTAL CONSUMPTION value + QUALITY + provenance hash only | ≈ 60 B per slot | ≈ 30 KB | ≈ 11 MB |

Writes per day: 480 slot records + 480 originals + about 500 fetch-log rows + forecast rows,
about 1,500-2,000 rows. Engineering estimates from the measured sizes; SQLite page overhead
not included.

## Options

| | Local (owner's machine) | Google Drive (personal) | Cloudflare R2 | Cloudflare D1 | Supabase (Free) |
|---|---|---|---|---|---|
| Free capacity | disk you own | 15 GB, shared with Gmail and Photos | 10 GB-month storage; 1 M Class A and 10 M Class B operations per month; no egress fee | 500 MB per database, 5 GB per account, 10 databases; 100 k rows written and 5 M read per day | 500 MB database per project, 1 GB file storage, 5 GB egress; 2 active projects |
| Fits ≥ 5 years of full store? | yes | yes (≈ 2.5 GB) | yes | no as built (500 MB per database ≈ 1 year); yes with the slim schema or one database per year | no as built (≈ 1 year); yes slim |
| What happens over the limit | - | uploads fail | billed if a payment method is on file | queries fail until the daily reset (no charge on Free) | over-quota restrictions; Free projects are not billed |
| Card needed | no | no | conflicting: Cloudflare's product page says no card; a third-party guide reports a payment-method prompt. **Unverified** | no (Workers Free) | no |
| Reliability risks | machine uptime, disk failure: needs a backup copy | OAuth refresh token can expire (7 days while the OAuth app is in "Testing"; forum reports, not official docs) or be revoked: silent stop | mature object store | daily write cap; D1 changelog announces free-tier limit enforcement | **paused after about a week of low activity**, manual restore |
| Security | data never leaves owner control | Google account scope; token in GitHub Secrets | scoped API token in GitHub Secrets; private bucket | scoped API token; private | service key in Secrets; row-level security must be set correctly |
| Automation | self-hosted GitHub runner (free minutes) or OS scheduler; gap recovery covers up to ~29 days offline | Drive API, extra OAuth set-up; no service-account storage on personal accounts | S3-compatible API; upload SQLite snapshot plus gzip originals | HTTP API or Worker; per-row inserts | Postgres or REST API |
| Streamlit | reads the same SQLite file locally | download a snapshot first | download a snapshot first | query through the REST API | direct Postgres connection |
| Third party holds the data | no | Google | Cloudflare | Cloudflare | Supabase |

## Recommendation

**Now (rights unconfirmed): local storage on the owner's machine.** No third party receives
GSE data, it costs nothing, and the full store fits. Run it with a self-hosted GitHub runner
registered to this private repository only (`LIVE_RUNNER` label, `LIVE_DB` path), or with
the OS scheduler. Because GSE keeps about 30 days, the gap recovery fills outages up to
about 29 days. Keep a second copy on another disk: `python -m src.live.storage backup` (or
the `LIVE_BACKUP_DIR` variable) writes versioned, verified copies, and `restore` is tested.
The owner creates the marker file `.demandcast-persistent-storage` in each confirmed folder;
without it `ingest.yml` stops before writing.

Do not register a self-hosted runner for a public repository (e.g. Georgia-WindCast is
public): pull requests from forks could run code on the machine.

**After rights are confirmed, if an off-site copy is wanted:** Cloudflare R2 for SQLite
snapshots plus gzip originals, if CENTRAL confirms that R2 can be enabled without a payment
method, or with a payment method and a zero-spend guard accepted. D1 only with the slim
schema. Supabase is the weakest fit for a write-only archive because of the inactivity
pause. Google Drive works but its OAuth token is the most fragile part.

## Decisions needed (CENTRAL)

1. Confirm GSE data-use rights for private archiving (and, separately, for any distribution).
2. Choose: local only, or local plus one off-site option.
3. If local: which machine, which disk, backup location; whether to use a self-hosted runner.

## Sources

- [GitHub Actions billing](https://docs.github.com/en/billing/concepts/product-billing/github-actions): 2,000 minutes per month for private repositories on GitHub Free, each job rounded up to a minute, free on public repositories and self-hosted runners.
- [Cloudflare R2 pricing](https://developers.cloudflare.com/r2/pricing/), [R2 product page](https://www.cloudflare.com/developer-platform/products/r2/).
- [Cloudflare D1 limits](https://developers.cloudflare.com/d1/platform/limits/), [D1 pricing](https://developers.cloudflare.com/d1/platform/pricing/), [D1 free-tier enforcement](https://developers.cloudflare.com/changelog/post/2026-09-01-d1-free-tier-limit-enforcement/).
- [Supabase billing](https://supabase.com/docs/guides/platform/billing-on-supabase), [project pausing](https://supabase.com/docs/guides/platform/free-project-pausing).
- [Google storage](https://support.google.com/drive/answer/9312312), [Drive API limits](https://developers.google.com/workspace/drive/api/guides/limits), [7-day refresh token reports](https://groups.google.com/g/adwords-api/c/Z_kihrf6VCE).
