"""Channel A: GSE official public server (admin.gse.com.ge). Primary channel.

Endpoints (verified 2026-12-06):
- fact/GSE_EXPORT_NEW_PERIOD_03M_DDMMYYYY_HHMM.XML  3-minute real-time export
- api/file-exists?path=uploads/fact/<name>          existence probe (JSON)
- consumption_files/excel/FORECAST-YYYYMMDD.xls      day-ahead forecast (Excel 97)
"""
from datetime import date, datetime, timedelta, timezone
from email.utils import parsedate_to_datetime
from hashlib import sha256
import math
import re
from urllib.parse import quote

from src.live import TBILISI, floor_slot, slot_key
from src.live.http import request

BASE = "https://admin.gse.com.ge"
FACT = f"{BASE}/storage/uploads/fact"
FORECAST = f"{BASE}/storage/uploads/consumption_files/excel"
CHANNEL = "gse"


def slot_name(moment):
    return f"GSE_EXPORT_NEW_PERIOD_03M_{moment:%d%m%Y_%H%M}.XML"


def slot_url(moment):
    return f"{FACT}/{slot_name(moment)}"


def forecast_url(day):
    return f"{FORECAST}/FORECAST-{day:%Y%m%d}.xls"


def parse_export(body):
    """Parse a real-time export without resolving its DTD or stylesheet."""
    text = body.decode("iso-8859-1")
    export = re.search(r"<Export\s+([^>]*)/>", text)
    if not export:
        raise ValueError("No <Export> element")
    attrs = dict(re.findall(r"(\w+)='([^']*)'", export.group(1)))
    values = []
    for name, block in re.findall(r"<BLOCK_AREA\s+Name='([^']*)'\s*>(.*?)</BLOCK_AREA>", text, re.S):
        for ta in re.findall(r"<TA\s+([^>]*)/>", block):
            a = dict(re.findall(r"(\w+)='([^']*)'", ta))
            values.append({"block": name.strip(), "b1": a.get("B1", "").strip(), "b2": a.get("B2", "").strip(),
                           "b3": a.get("B3", "").strip(), "el": a.get("EL", ""), "interval": a.get("IN", ""),
                           "value": float(a["VALUE"]), "quality": a.get("QUALITY", "").strip()})
    if not values:
        raise ValueError("No telemetry values")
    from src.live.pipeworx import check_values
    check_values(values)
    if any(not math.isfinite(v["value"]) for v in values):
        raise ValueError("telemetry value is not a finite number")
    return {"export_time": attrs.get("Time", ""), "period": attrs.get("Period", ""), "values": values}


def provenance(resp):
    lm = resp.headers.get("last-modified")
    return {"source_url": resp.url, "http_status": resp.status, "etag": resp.headers.get("etag", ""),
            "last_modified_utc": parsedate_to_datetime(lm).astimezone(timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ") if lm else "",
            "payload_sha256": sha256(resp.body).hexdigest() if resp.ok else "", "elapsed_s": round(resp.elapsed, 3),
            "error": resp.error, **({"payload": resp.body} if resp.ok else {})}


def exists(moment, http=request):
    """GSE's own existence probe; returns (bool or None if the probe failed, response)."""
    resp = http(f"{BASE}/api/file-exists?path={quote('uploads/fact/' + slot_name(moment))}")
    if not resp.ok:
        return None, resp
    try:
        return bool(resp.json().get("exists")), resp
    except ValueError:
        return None, resp


EXCEL_EPOCH = date(1899, 12, 30)


def export_slot(record):
    """The slot the file itself states ('Time' attribute, Tbilisi), as 'YYYY-MM-DDTHH:MM'."""
    return datetime.strptime(record["export_time"], "%d.%m.%Y %H:%M:%S").strftime("%Y-%m-%dT%H:%M")


def forecast_date(record):
    """The date stated in cell A1 of a forecast file (Excel serial), ISO format."""
    return (EXCEL_EPOCH + timedelta(days=int(float(record["target_serial"])))).isoformat()


def fetch_slot(moment, http=request):
    """Fetch and parse one 3-minute slot. Returns (record or None, provenance).
    The record is returned only if the file's own Export Time equals the requested slot;
    otherwise meta['failure'] is 'malformed' or 'identity_mismatch' (with 'observed_key')."""
    resp = http(slot_url(moment))
    meta = provenance(resp)
    if not resp.ok:
        return None, meta
    try:
        record = parse_export(resp.body)
        observed = export_slot(record)
    except (ValueError, KeyError) as exc:
        meta["error"], meta["failure"] = f"parse: {exc}", "malformed"
        return None, meta
    if observed != slot_key(moment):
        meta["error"], meta["failure"], meta["observed_key"] = (
            f"identity: file states {observed}, requested {slot_key(moment)}", "identity_mismatch", observed)
        return None, meta
    record["slot"] = observed
    return record, meta


def latest_slot(now, max_lookback=20, http=request):
    """Walk back from now (naive Tbilisi) to the newest slot that exists."""
    moment = floor_slot(now)
    for _ in range(max_lookback):
        found, _ = exists(moment, http)
        if found:
            return moment
        if found is None:  # probe unavailable: fall back to fetching the file itself
            if http(slot_url(moment)).ok:
                return moment
        moment -= timedelta(minutes=3)
    return None


def retention_start(now, http=request, max_days=60):
    """Earliest day (from today back to max_days) whose 12:00 slot still exists,
    assuming contiguous retention. Returns (date or None, probes used)."""
    today = floor_slot(now).replace(hour=12, minute=0)
    lo, hi, probes = 0, max_days, 0  # lo exists (assumed), hi not

    def ok(days):
        nonlocal probes
        probes += 1
        found, _ = exists(today - timedelta(days=days), http)
        return bool(found)
    if not ok(1):
        return None, probes
    lo = 1
    if ok(hi):
        return (today - timedelta(days=hi)).date(), probes
    while hi - lo > 1:
        mid = (lo + hi) // 2
        if ok(mid):
            lo = mid
        else:
            hi = mid
    return (today - timedelta(days=lo)).date(), probes


def retention_first_slot(start_day, http=request):
    """Earliest slot still served, between the 12:00 slot of the day before `start_day`
    (absent, by retention_start) and the 12:00 slot of `start_day` (present). Retention
    rolls by the hour, so the boundary is rarely midnight. Returns (datetime, probes)."""
    present = datetime.combine(start_day, datetime.min.time()).replace(hour=12)
    lo, hi, probes = -480, 0, 0  # slot offsets from `present`: lo absent, hi present
    while hi - lo > 1:
        mid = (lo + hi) // 2
        probes += 1
        found, _ = exists(present + timedelta(minutes=3 * mid), http)
        if found:
            hi = mid
        else:
            lo = mid
    return present + timedelta(minutes=3 * hi), probes


def parse_forecast_rows(rows):
    """rows: list of lists as read from the sheet. Returns a normalised forecast."""
    header = [str(v).strip() for v in rows[1]]
    if header[:2] != ["Organization", "Daily"] or header[2:26] != [str(h) for h in range(1, 25)]:
        raise ValueError(f"Unexpected forecast header: {header[:4]}")
    out, daily = {}, {}
    for row in rows[2:]:
        label = str(row[0]).strip()
        if not label:
            continue
        if label in out:
            raise ValueError(f"forecast row {label} is repeated")
        if len(row) < 26 or any(v in ("", None) for v in row[1:26]):
            raise ValueError(f"forecast row {label} is incomplete: needs a daily total and 24 hourly values")
        out[label] = [float(v) for v in row[2:26]]
        daily[label] = float(row[1])
    from src.live.pipeworx import check_forecast
    check_forecast(out, daily)
    return {"rows": out, "daily": daily}


def parse_forecast(body):
    import xlrd  # Excel 97 (BIFF8)
    if not body.startswith(b"\xd0\xcf\x11\xe0"):
        raise ValueError("Not an Excel 97 file")
    sheet = xlrd.open_workbook(file_contents=body).sheet_by_index(0)
    rows = [sheet.row_values(r) for r in range(sheet.nrows)]
    record = parse_forecast_rows(rows)
    record["target_serial"] = rows[0][0]
    return record


def fetch_forecast(day, http=request):
    resp = http(forecast_url(day))
    meta = provenance(resp)
    if not resp.ok:
        return None, meta
    try:
        record = parse_forecast(resp.body)
        observed = forecast_date(record)
    except Exception as exc:
        meta["error"], meta["failure"] = f"parse: {exc}", "malformed"
        return None, meta
    if observed != day.isoformat():
        meta["error"], meta["failure"], meta["observed_key"] = (
            f"identity: file states {observed}, requested {day.isoformat()}", "identity_mismatch", observed)
        return None, meta
    record["date"] = observed
    return record, meta


def lag_seconds(record, meta):
    """Seconds between a slot's label time and the file's Last-Modified time."""
    if not meta.get("last_modified_utc"):
        return None
    label = datetime.strptime(record["slot"], "%Y-%m-%dT%H:%M").replace(tzinfo=TBILISI)
    written = datetime.strptime(meta["last_modified_utc"], "%Y-%m-%dT%H:%M:%SZ").replace(tzinfo=timezone.utc)
    return (written - label).total_seconds()


def forecast_history_start(today, http=request, max_days=730, step=7):
    """Earliest forecast file found by a weekly scan back to today-max_days, refined
    day by day before the earliest hit. Files have gaps, so a binary search would stop
    in a gap; a gap longer than `step` days before the true start can still hide it."""
    probes = 0

    def ok(day):
        nonlocal probes
        probes += 1
        resp = http(forecast_url(day))
        return resp.ok and resp.body.startswith(b"\xd0\xcf\x11\xe0")
    earliest = None
    for back in range(0, max_days + 1, step):
        day = today - timedelta(days=back)
        if ok(day):
            earliest = day
    if earliest is None:
        return None, probes
    for back in range(step - 1, 0, -1):
        day = earliest - timedelta(days=back)
        if ok(day):
            return day, probes
    return earliest, probes
