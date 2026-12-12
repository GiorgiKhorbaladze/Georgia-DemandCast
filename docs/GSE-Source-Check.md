# Manual check of public demand sources

Purpose: close Backlog milestone 1 items that the development session cannot reach
(network policy). Record only what the source itself shows; mark everything else
"not found". Do not paste data values into Git: record locations, formats and terms.

Candidate sources. Web-search leads only, not opened by the development session:

| Source | Starting point | Expected role (to verify) |
|---|---|---|
| GSE | `https://www.gse.com.ge` - look for data, reports, dispatch or transparency sections | Hourly national load, if published |
| ESCO (market operator) | `https://esco.ge/en/energy-balance/by-year-1/` - yearly "Electricity Balance" pages | Monthly balance: candidate for monthly reconciliation |
| Geostat | `https://www.geostat.ge` - energy balance publications | Annual balance: candidate for annual reconciliation |
| GNERC (regulator) | `https://www.gnerc.org` | Rules or reports defining consumption and publication |

## For each source, record

1. **URL and access date** of every page used; save a PDF or screenshot privately.
2. **Granularity and coverage**: hourly, daily or monthly; first and latest period available.
3. **Format**: HTML table, XLSX, CSV, PDF or API; one example file URL.
4. **Publication cadence and latency**: how long after the period the data appears. Check
   on two different dates if no schedule is stated.
5. **Unit**, exactly as written (e.g. MW, MWh, million kWh).
6. **Definition**: what "consumption" or "demand" includes: losses, exports, own use,
   pumping, consumption in Abkhazia, direct consumers. Quote the source wording.
7. **Time convention**: meaning of hour labels, time zone, any clock-change handling.
8. **Revisions**: whether published values change later and whether changes are announced.
9. **Terms of use**: copyright, licence or reuse statement (URL and short quote). If none,
   write "none stated"; that is not a permission.
10. **Match with owner workbooks**: whether layout, hour labels and daily `0` column look
   like the same series (structure only; numeric comparison is done in Backlog 2).

## How to close the check

- Put the answers in an issue comment on #1, or send them for a PR that updates
  docs/Source-Discovery.md, sections 1 and 3.
- A definition, unit or convention moves from UNCONFIRMED to confirmed only with a quoted
  source and URL, or a written provider statement kept privately and referenced.
- Alternative: the owner allows the hosts above in the cloud environment's network
  settings; the development session then repeats this check and cites each page.
