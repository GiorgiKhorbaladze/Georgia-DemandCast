"""Live data channels: A = GSE official public server (primary), B = Pipeworx (reserve).

Shared conventions:
- Slot times are Tbilisi local time (UTC+4, no DST), as GSE names its files.
- A normalised actual record: {"slot": "YYYY-MM-DDTHH:MM", "export_time": str,
  "values": [{"block", "b1", "b2", "b3", "el", "interval", "value", "quality"}]}.
- A normalised forecast record: {"date": "YYYY-MM-DD", "rows": {label: [24 values]},
  "daily": {label: value}}.
- Units are NOT asserted by GSE files; Pipeworx's unit statements are kept as its claim.
"""
from datetime import datetime, timedelta, timezone

TBILISI = timezone(timedelta(hours=4), "Asia/Tbilisi")
USER_AGENT = "Georgia-DemandCast-probe/0.1 (private research; low request rate)"


def now_tbilisi():
    return datetime.now(TBILISI).replace(tzinfo=None)


def floor_slot(moment):
    """Floor a naive Tbilisi datetime to the 3-minute grid."""
    return moment.replace(second=0, microsecond=0) - timedelta(minutes=moment.minute % 3)


def slot_key(moment):
    return moment.strftime("%Y-%m-%dT%H:%M")
