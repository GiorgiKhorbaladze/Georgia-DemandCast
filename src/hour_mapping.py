"""Hour labels -> GSE (SSE) hour index and clock interval.

Rule (owner-confirmed 2026-12-26): a GSE hour index marks the START of a one-hour interval in
Asia/Tbilisi; index 0 = 00:00-01:00. Hourly labels 1-24 map to GSE index h-1: label 1 =
00:00-01:00, label 24 = 23:00-24:00.

Source values are never changed here; this only labels them.
"""
from datetime import date, datetime, time, timedelta
from zoneinfo import ZoneInfo

TBILISI = ZoneInfo("Asia/Tbilisi")
HOUR_LABELS = tuple(range(1, 25))


def gse_index(label):
    """Hour label (int 1..24) -> GSE hour index 0..23."""
    if type(label) is not int or label not in HOUR_LABELS:
        raise ValueError(f"hour label must be an int 1..24, got {label!r}")
    return label - 1


def interval(day, label):
    """(start, end) of an hour label as tz-aware Asia/Tbilisi datetimes."""
    if not isinstance(day, date) or isinstance(day, datetime):
        raise TypeError("day must be a date")
    start = datetime.combine(day, time(gse_index(label)), TBILISI)
    return start, start + timedelta(hours=1)
