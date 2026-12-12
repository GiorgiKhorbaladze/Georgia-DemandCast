# Initial private bootstrap: historical workbook validation and Streamlit archive.
# Audit fixes for PR #2: reject Excel booleans and unexpected rows after the calendar; bilingual empty and invalid archive states; byte-exact CSV download; wider .gitignore with a tracked-file guard in CI.
# Milestone 1 (partial): source discovery record, private raw-file manifest check, daily Max/Min validation, governance rules in CLAUDE.md, GSE source-check instructions.
# Data access: owner upload (passphrase, session only), private S3-compatible or HTTPS store with SigV4 and SHA-256 pin, local file; bilingual not-connected state.
# #9 re-audit (2026-12-12): viewer gate before the upload panel, any session archive and every read; denied or revoked access drops the session archive; a pinned-store mismatch stops without local fallback.
