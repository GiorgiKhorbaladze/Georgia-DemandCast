"""Synthetic workbooks in the owner-file layout; no owner data is used."""
from calendar import monthrange
from zipfile import ZipFile

from openpyxl import Workbook


def make_workbook(path, year, edit=None):
    """Write a 12-sheet workbook; edit(sheet, month) may alter a sheet in place."""
    book = Workbook()
    book.remove(book.active)
    for month in range(1, 13):
        sheet = book.create_sheet(f"{month:02}")
        sheet.append([None] * 29)
        sheet.append([None, "პერიოდი", 0, *range(1, 25), "Max", "Min"])
        for day in range(1, monthrange(year, month)[1] + 1):
            hours = [1000 + 10 * h + day for h in range(1, 25)]
            sheet.append([None, day, sum(hours) / 1000, *hours, max(hours), min(hours)])
        if monthrange(year, month)[1] == 30:
            sheet.append([None] * 29)  # trailing empty row, as in the owner files
        if edit:
            edit(sheet, month)
    book.save(path)
    return path


def data_row(month, day):
    """Worksheet row number of a calendar day (two header rows)."""
    return day + 2


def set_exact_value(path, sheet_number, written, exact):
    """Replace one stored number text, because openpyxl writes floats with only
    15 significant digits while Excel files can hold the full 17-digit form."""
    member = f"xl/worksheets/sheet{sheet_number}.xml"
    with ZipFile(path) as source:
        parts = {name: source.read(name) for name in source.namelist()}
    old, new = f"<v>{written}</v>".encode(), f"<v>{exact}</v>".encode()
    if parts[member].count(old) != 1:
        raise ValueError(f"{written} is not unique in {member}")
    parts[member] = parts[member].replace(old, new)
    with ZipFile(path, "w") as target:
        for name, data in parts.items():
            target.writestr(name, data)
