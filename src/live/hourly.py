"""Aggregate 3-minute TOTAL CONSUMPTION slots to hourly means.

Two conventions are offered because GSE documents neither:
- "end" (default): a slot labelled HH:MM averages the 3 minutes ending at HH:MM
  (evidence: files appear ~2-3 minutes AFTER their label time). Hour label h then
  holds slots (h-1):03 ... h:00, i.e. hour ending h.
- "start": the GSE website's own display, hour label h = slots (h-1):00 ... (h-1):57.
Both are UNCONFIRMED. An hour is complete only if each of its 20 expected 3-minute grid
slots is present; a count of 20 is not enough. Slots off the 3-minute grid are counted and
left out. Missing slots are listed, never filled. Quality counts and the number of QUALITY
changes within the hour travel with every hour; they describe codes, not their meaning,
which GSE does not publish. Values are not rounded. `coverage()` also lists hours with no
slot at all, which `aggregate()` cannot show.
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


def expected_slots(day, hour, convention="end"):
    """The 20 grid slot keys of hour label `hour` (1-24) on ISO date `day`."""
    start = datetime.strptime(day, "%Y-%m-%d") + timedelta(hours=hour - 1)
    if convention == "end":
        start += timedelta(minutes=3)
    elif convention != "start":
        raise ValueError(f"Unknown convention {convention}")
    return [(start + timedelta(minutes=3 * i)).strftime("%Y-%m-%dT%H:%M") for i in range(SLOTS_PER_HOUR)]


def on_grid(slot):
    moment = datetime.strptime(slot, "%Y-%m-%dT%H:%M")
    return moment.minute % 3 == 0


def aggregate(records, convention="end", series=SERIES):
    """records: {slot key: normalised actual record (with optional 'channel')}."""
    hours = {}
    for slot, record in records.items():
        key = hour_label(slot, convention)
        bucket = hours.setdefault(key, {"slots": {}, "off_grid": 0, "no_series": 0, "channels": Counter()})
        if not on_grid(slot):
            bucket["off_grid"] += 1
            continue
        content = record.get("content", record)
        match = [v for v in content["values"] if (v["block"], v["b3"]) == series]
        if not match:
            bucket["no_series"] += 1
            continue
        bucket["slots"][slot] = match[0]
        bucket["channels"][record.get("channel", "unknown")] += 1
    out = []
    for (day, hour), b in sorted(hours.items()):
        grid = expected_slots(day, hour, convention)
        present = [s for s in grid if s in b["slots"]]
        if not present:
            continue
        values = [b["slots"][s]["value"] for s in present]
        codes = [b["slots"][s]["quality"] for s in present]
        quality = Counter(codes)
        out.append({"date": day, "hour_label": hour, "mean": sum(values) / len(values),
                    "slots": len(present), "complete": len(present) == SLOTS_PER_HOUR,
                    "missing_slots": [s[-5:] for s in grid if s not in b["slots"]],
                    "off_grid": b["off_grid"], "no_series": b["no_series"],
                    "quality": dict(quality), "quality_changes": sum(a != c for a, c in zip(codes, codes[1:])),
                    "act_share": quality.get("ACT", 0) / len(present),
                    "channels": dict(b["channels"]), "convention": convention})
    return out


def coverage(records, convention="end", first=None, last=None, series=SERIES):
    """Hour-level completeness between the first and last hour (or the given (date, hour) bounds):
    counts of complete, incomplete and entirely missing hours, with the missing hours listed."""
    hours = aggregate(records, convention, series)
    seen = {(h["date"], h["hour_label"]): h for h in hours}
    if not seen and not (first and last):
        return {"convention": convention, "hours": 0, "complete": 0, "incomplete": 0, "missing": 0, "missing_hours": []}
    first = first or min(seen)
    last = last or max(seen)
    moment = datetime.strptime(first[0], "%Y-%m-%d") + timedelta(hours=first[1] - 1)
    end = datetime.strptime(last[0], "%Y-%m-%d") + timedelta(hours=last[1] - 1)
    complete = incomplete = 0
    missing = []
    while moment <= end:
        key = (moment.date().isoformat(), moment.hour + 1)
        if key not in seen:
            missing.append(f"{key[0]} h{key[1]}")
        elif seen[key]["complete"]:
            complete += 1
        else:
            incomplete += 1
        moment += timedelta(hours=1)
    return {"convention": convention, "hours": complete + incomplete + len(missing), "complete": complete,
            "incomplete": incomplete, "missing": len(missing), "missing_hours": missing}
