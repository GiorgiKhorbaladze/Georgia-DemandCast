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
                writer.writerows(observations(path))
        except BaseException:
            temp_path.unlink()
            raise
    temp_path.replace(target)


if __name__ == "__main__":
    build(Path(__file__).resolve().parents[1] / "data")
