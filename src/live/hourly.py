"""Aggregate 3-minute TOTAL CONSUMPTION slots to hourly means.

Two conventions are offered because GSE documents neither:
- "end" (default): a slot labelled HH:MM averages the 3 minutes ending at HH:MM
  (evidence: files appear ~2-3 minutes AFTER their label time). Hour label h then
  holds slots (h-1):03 ... h:00, i.e. hour ending h.
- "start": the GSE website's own display, hour label h = slots (h-1):00 ... (h-1):57.
Both are UNCONFIRMED. A complete hour has 20 slots; incomplete hours are flagged,
never filled. Quality counts travel with every hour. Values are not rounded.
"""
from collections import Counter
from datetime import datetime, timedelta

SERIES = ("TOTAL CONSUMPTION", "")
SLOTS_PER_HOUR = 20


def hour_label(slot, convention="end"):
    """Map a slot 'YYYY-MM-DDTHH:MM' to (date, hour label 1-24)."""
    moment = datetime.strptime(slot, "%Y-%m-%dT%H:%M")
    if convention == "end":
        moment -= timedelta(minutes=1)  # 01:00 belongs to hour ending 01:00
    elif convention != "start":
        raise ValueError(f"Unknown convention {convention}")
    return moment.date().isoformat(), moment.hour + 1


def aggregate(records, convention="end", series=SERIES):
    """records: {slot key: normalised actual record (with optional 'channel')}."""
    hours = {}
    for slot, record in records.items():
        content = record.get("content", record)
        match = [v for v in content["values"] if (v["block"], v["b3"]) == series]
        if not match:
            continue
        key = hour_label(slot, convention)
        bucket = hours.setdefault(key, {"values": [], "quality": Counter(), "channels": Counter()})
        bucket["values"].append(match[0]["value"])
        bucket["quality"][match[0]["quality"]] += 1
        bucket["channels"][record.get("channel", "unknown")] += 1
    out = []
    for (day, hour), b in sorted(hours.items()):
        out.append({"date": day, "hour_label": hour, "mean": sum(b["values"]) / len(b["values"]),
                    "slots": len(b["values"]), "complete": len(b["values"]) == SLOTS_PER_HOUR,
                    "quality": dict(b["quality"]), "act_share": b["quality"].get("ACT", 0) / len(b["values"]),
                    "channels": dict(b["channels"]), "convention": convention})
    return out
