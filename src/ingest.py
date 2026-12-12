"""Validate the private historical workbooks, retaining source hour labels.

Values are written exactly as read: no rounding, scaling or unit conversion.
"""
from calendar import monthrange
from datetime import date
import csv
from hashlib import sha256
from math import isclose, isfinite
from pathlib import Path
from tempfile import NamedTemporaryFile

from openpyxl import load_workbook

HEADER = ("პერიოდი", 0, *range(1, 25), "Max", "Min")


def is_number(value):
    # bool is a subclass of int: an Excel TRUE/FALSE must not pass as 1/0.
    return type(value) in (int, float) and isfinite(value)


def observations(path):
    year = int(path.stem)
    digest = sha256(path.read_bytes()).hexdigest()
    book = load_workbook(path, read_only=True, data_only=True)
    try:
        for month in range(1, 13):
            sheet = book[f"{month:02}"]
            where = f"{path.name}/{sheet.title}"
            rows = iter(sheet.values)
            next(rows)
            if tuple(next(rows)[1:29]) != HEADER:
                raise ValueError(f"Unexpected hour labels in {where}")
            for day in range(1, monthrange(year, month)[1] + 1):
                row = next(rows, None)
                if row is None:
                    raise ValueError(f"Missing day: {where}/{day}")
                hours = row[3:27]
                if (type(row[1]) is not int or row[1] != day or len(hours) != 24
                        or not all(is_number(v) and v > 0 for v in hours)):
                    raise ValueError(f"Invalid observation: {path.name}/{month}/{day}")
                if not is_number(row[2]) or not isclose(sum(hours)/1000, row[2], abs_tol=0.000001):
                    raise ValueError(f"Daily total mismatch: {year}/{month}/{day}")
                if not all(is_number(v) for v in row[27:29]) or row[27:29] != (max(hours), min(hours)):
                    raise ValueError(f"Daily Max/Min mismatch: {year}/{month}/{day}")
                for hour, value in enumerate(hours, 1):
                    yield date(year, month, day), hour, value, digest
            # The supplied workbooks hold no summary rows: anything after the
            # last calendar day other than a fully empty row is rejected.
            for extra in rows:
                if any(v is not None for v in extra):
                    raise ValueError(f"Unexpected row after the last day: {where}")
    finally:
        book.close()


# ---------- headed workbooks (2026 layout) ----------
# The 2026 workbook differs from 2021-2025: a leading empty column on some sheets, daily
# consumption and temperature columns for three years side by side, a Deviation column,
# summary rows after the days, and a partial year (months and days not yet published).
# Columns are located by their header text, never by fixed position.
SUMMARY_LABELS = ("ოპერატიული", "ფაქტი", "სხვაობა")


def _headed_layout(rows, where, year):
    for index, row in enumerate(rows):
        if "პერიოდი" in row:
            header = row
            break
    else:
        raise ValueError(f"No header row with 'პერიოდი' in {where}")
    hours = {}
    for column, label in enumerate(header):
        if isinstance(label, str) and label.strip().isdigit():
            hours[int(label.strip())] = column
    if sorted(hours) != list(range(1, 25)):
        raise ValueError(f"Hour labels 1-24 not found exactly once in {where}")
    names = {label: column for column, label in enumerate(header) if isinstance(label, str)}
    for needed in ("Max", "Min", "Deviation"):
        if needed not in names:
            raise ValueError(f"Column {needed} missing in {where}")
    years = [column for column, label in enumerate(header) if type(label) is int and label == year]
    if len(years) != 1:
        raise ValueError(f"Daily column for {year} not found exactly once in {where}")
    return {"header_row": index, "day": header.index("პერიოდი"), "hours": [hours[h] for h in range(1, 25)],
            "max": names["Max"], "min": names["Min"], "deviation": names["Deviation"],
            "daily": years[0], "temp_mean": years[0] + 1, "temp_max": years[0] + 2}


def headed_days(path, year=None):
    """Complete days of a headed workbook: dicts with date, hours (24 source values, untouched),
    daily (the workbook's own daily figure), max, min, deviation, temp_mean, temp_max, sheet.
    A day is either complete (24 finite positive numbers) or entirely empty (not yet published);
    anything else is an error. Summary rows after the days are skipped, never read as days."""
    year = year or int(path.stem)
    book = load_workbook(path, read_only=True, data_only=True)
    try:
        for sheet in book.worksheets:
            month = int(sheet.title)
            where = f"{path.name}/{sheet.title}"
            rows = list(sheet.values)
            layout = _headed_layout(rows, where, year)
            seen, ended = set(), False
            for row in rows[layout["header_row"] + 1:]:
                cells = list(row) + [None] * (max(layout["hours"]) + 3 - len(row))
                day = cells[layout["day"]]
                if day is None or isinstance(day, str):
                    text = " ".join(str(v) for v in cells if isinstance(v, str))
                    if day is None and not text and all(v is None for v in cells[layout["hours"][0]:]):
                        continue  # the units row or an empty row
                    if any(label in text for label in SUMMARY_LABELS):
                        continue  # monthly summary rows: not observations
                    if all(v is None for v in cells[layout["hours"][0]:layout["deviation"] + 1]):
                        continue
                    raise ValueError(f"Unexpected row in {where}: {cells[:4]}")
                hours = [cells[c] for c in layout["hours"]]
                if type(day) is int and monthrange(year, month)[1] < day <= 31 and all(v is None for v in hours):
                    continue  # template row for a day the month does not have (e.g. 29 February)
                if type(day) is not int or not 1 <= day <= monthrange(year, month)[1] or day in seen:
                    raise ValueError(f"Invalid or repeated day {day!r} in {where}")
                seen.add(day)
                if all(v is None for v in hours):
                    ended = True  # not yet published
                    continue
                if ended:
                    raise ValueError(f"A published day after an unpublished one in {where}/{day}")
                if not all(is_number(v) and v > 0 for v in hours):
                    raise ValueError(f"Invalid observation: {where}/{day}")
                yield {"date": date(year, month, day), "hours": hours, "daily": cells[layout["daily"]],
                       "max": cells[layout["max"]], "min": cells[layout["min"]],
                       "deviation": cells[layout["deviation"]], "temp_mean": cells[layout["temp_mean"]],
                       "temp_max": cells[layout["temp_max"]], "sheet": sheet.title}
    finally:
        book.close()


def headed_observations(path):
    """(date, hour label, source value, workbook sha256) for every published hour, in order.
    Days must run without gaps from 1 January; Max, Min and Deviation must match the hours."""
    digest = sha256(path.read_bytes()).hexdigest()
    expected = date(int(path.stem), 1, 1)
    for day in headed_days(path):
        if day["date"] != expected:
            raise ValueError(f"Missing day before {day['date']} in {path.name}")
        hours = day["hours"]
        if day["max"] != max(hours) or day["min"] != min(hours):
            raise ValueError(f"Daily Max/Min mismatch: {day['date']}")
        if not is_number(day["deviation"]) or not isclose(day["deviation"], max(hours) - min(hours), abs_tol=1e-6):
            raise ValueError(f"Daily Deviation mismatch: {day['date']}")
        for hour, value in enumerate(hours, 1):
            yield day["date"], hour, value, digest
        expected = date.fromordinal(expected.toordinal() + 1)


def control_report(path):
    """The workbook's own daily figure as a control on the hourly values (never used to change them).
    Relative difference = (sum of hours / 1000 - daily) / daily, i.e. assuming hours in MW and the
    daily figure in million kWh: units UNCONFIRMED."""
    days = list(headed_days(path))
    rows = []
    for day in days:
        total = sum(day["hours"])
        daily = day["daily"]
        rows.append({"date": day["date"].isoformat(), "hourly_sum": total, "daily_column": daily,
                     "relative_difference_pct": (total / 1000 - daily) / daily * 100 if is_number(daily) and daily else None})
    total_hours = sum(r["hourly_sum"] for r in rows)
    total_daily = sum(r["daily_column"] for r in rows if is_number(r["daily_column"]))
    return {"workbook": path.name, "workbook_sha256": sha256(path.read_bytes()).hexdigest(),
            "first_day": rows[0]["date"] if rows else None, "last_day": rows[-1]["date"] if rows else None,
            "day_count": len(rows), "hours": 24 * len(rows),
            "total_relative_difference_pct": (total_hours / 1000 - total_daily) / total_daily * 100 if total_daily else None,
            "units_assumed_for_the_control": "hours MW (source values), daily column million kWh: UNCONFIRMED",
            "days": rows}


def workbook_observations(path):
    """The one dispatcher for every entry point (CLI build and dashboard upload): headed
    (2026-layout) workbooks use headed_observations, all others the original strict parser."""
    return headed_observations(path) if is_headed(path) else observations(path)


def is_headed(path):
    """A 2026-layout workbook: its first sheet carries a Deviation column."""
    book = load_workbook(path, read_only=True, data_only=True)
    try:
        first = book.worksheets[0]
        for row in first.iter_rows(max_row=5, values_only=True):
            if "Deviation" in row:
                return True
        return False
    finally:
        book.close()


def build(root):
    files = sorted((root / "raw/gse").glob("[0-9][0-9][0-9][0-9].xlsx"))
    if not files:
        raise ValueError("No workbooks in data/raw/gse")
    target = root / "processed/demand.csv"
    target.parent.mkdir(exist_ok=True, parents=True)
    with NamedTemporaryFile(mode="w", dir=target.parent, newline="", delete=False) as tmp:
        temp_path = Path(tmp.name)
        try:
            writer = csv.writer(tmp)
            writer.writerow(["source_date", "source_hour", "source_value", "workbook_sha256"])
            for path in files:
                # 2021-2025 keep their own strict parser (unchanged bytes); headed files use the
                # header-driven parser. A year must appear once.
                writer.writerows(workbook_observations(path))
        except BaseException:
            temp_path.unlink()
            raise
    temp_path.replace(target)


if __name__ == "__main__":
    build(Path(__file__).resolve().parents[1] / "data")
