# Georgia hourly consumption

The owner authorized publication of hourly observations on 2026-12-13. The gzip file contains only date, original hour label (1-24) and original numeric text. Coverage is 2021-01-01 through 2026-12-10. The manifest pins SHA-256 of the decompressed CSV. The source workbooks, their hashes, private results and event records are excluded. Owner-specified display units are MW and MWh. Interval boundaries and equivalence with the separate GSE 3-minute series remain unconfirmed. No gaps were filled. The archive is a fixed snapshot.

GSE direct mode reads public 3-minute exports and the published day-ahead forecast on access with a three-minute cache. It does not issue forecasts or retain prior versions. To roll back, revert this release and disable public sharing. Reverting does not erase previously published content.

## Historical comparison
Run python -m src.comparison_build with the forecast dependencies to regenerate the estimates. The 365-day period ends on 2026-12-10. Each target day uses observations through D-2 inclusive. Learned models refit every 28 days. The blend uses 30% Ridge, 30% Extra Trees and 40% histogram gradient boosting. This retrospective comparison has no receipt vintages, weather or archived GSE forecasts. Rankings describe the selected historical window only. No operational forecasts are issued.
