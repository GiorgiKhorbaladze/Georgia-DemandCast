"""Owner workbook hour labels -> GSE (SSE) hour index and clock interval.

Rule (owner-confirmed 2026-12-26): a GSE hour index marks the START of a one-hour interval in
Asia/Tbilisi; index 0 = 00:00-01:00. Workbook hourly columns are labelled 1-24, so label h is
GSE index h-1: label 1 = 00:00-01:00, label 24 = 23:00-24:00.

Layouts (columns are located by their header labels in src/ingest.py, not hard-coded here):
- 2026 workbook: hourly columns J:AG, labels 1-24.
  Evidence: owner rule + a cross-check of December 2026 against GSE's public 3-minute data.
- 2021-2025 workbooks: hourly columns D:AA, labels 1-24. Column C, headed "0", is a daily
  aggregate formula, NOT an hourly value, and is never mapped.
  Evidence: source structure + owner rule only; no public-data cross-check is possible for
  those years.

Source values are never changed here; this only labels them.
"""
from datetime import date, datetime, time, timedelta
from zoneinfo import ZoneInfo

TBILISI = ZoneInfo("Asia/Tbilisi")
WORKBOOK_LABELS = tuple(range(1, 25))
EVIDENCE = {
    "2026": "owner rule + public-data cross-check (December 2026)",
    "2021-2025": "source structure + owner rule; no public-data cross-check",
}


def gse_index(label):
    """Workbook hour label (int 1..24) -> GSE hour index 0..23."""
    if type(label) is not int or label not in WORKBOOK_LABELS:
        raise ValueError(f"workbook hour label must be an int 1..24, got {label!r}")
    return label - 1


def interval(day, label):
    """(start, end) of a workbook hour as tz-aware Asia/Tbilisi datetimes."""
    if not isinstance(day, date) or isinstance(day, datetime):
        raise TypeError("day must be a date")
    start = datetime.combine(day, time(gse_index(label)), TBILISI)
    return start, start + timedelta(hours=1)


def evidence(year):
    return EVIDENCE["2026"] if year == 2026 else EVIDENCE["2021-2025"] if 2021 <= year <= 2025 else None
