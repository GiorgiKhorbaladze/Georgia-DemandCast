"""Load the processed hourly archive for the dashboard, failing with a reason."""
import pandas as pd

PRECISION = {} if int(pd.__version__.split(".")[0]) >= 3 else {"float_precision": "round_trip"}
COLUMNS = ["source_date", "source_hour", "source_value", "workbook_sha256"]


class ArchiveError(ValueError):
    """The archive exists but cannot be shown; .reason is a stable code."""

    def __init__(self, reason):
        super().__init__(reason)
        self.reason = reason


def load(path):
    try:
        # Every float must load exactly as written by src/ingest.py. pandas 3
        # parses round-trip by default and deprecates the option; pandas 2 needs it.
        frame = pd.read_csv(path, **PRECISION)
    except pd.errors.EmptyDataError:
        raise ArchiveError("empty") from None
    except (pd.errors.ParserError, UnicodeDecodeError):
        raise ArchiveError("schema") from None
    if list(frame.columns) != COLUMNS:
        raise ArchiveError("schema")
    if frame.empty:
        raise ArchiveError("empty")
    try:
        frame["source_date"] = pd.to_datetime(frame["source_date"], format="%Y-%m-%d")
    except (ValueError, TypeError):
        raise ArchiveError("schema") from None
    if (not pd.api.types.is_integer_dtype(frame["source_hour"])
            or not pd.api.types.is_numeric_dtype(frame["source_value"])
            or pd.api.types.is_bool_dtype(frame["source_value"])
            or frame[["source_hour", "source_value"]].isna().any().any()):
        raise ArchiveError("schema")
    if not frame["source_hour"].between(1, 24).all():      # source hour labels are 1-24 only
        raise ArchiveError("schema")
    return frame


def year_lines(path, year):
    """The archive's header and its lines for one year, byte for byte."""
    with open(path, newline="", encoding="utf-8") as handle:
        lines = handle.readlines()
    return lines[0] + "".join(line for line in lines[1:] if line.startswith(f"{year}-"))
