"""QUALITY code distribution over everything stored (codes and counts only, no values).

    python -m src.live.quality_report [--db data/live/live.sqlite] [--out data/live/quality_report.json]

GSE publishes no meaning for its QUALITY codes, so nothing is excluded or ranked here:
the report only describes how often each code occurs, by block, by day, by hour of day,
in runs, how the TOTAL CONSUMPTION code co-occurs with the codes of the other blocks, and
whether TOTAL CONSUMPTION = TOTAL GENERATION + sum of tie lines closes per code group.
Output goes to data/live/ (ignored by Git) unless --out says otherwise.
"""
import argparse
from collections import Counter, defaultdict
import json
from pathlib import Path

from src.live.store import DEFAULT, Store

TARGET = "TOTAL CONSUMPTION"


def runs(sequence):
    """Longest uninterrupted run (in slots) per code, over consecutive stored slots."""
    longest, current, previous = Counter(), 0, None
    for code in sequence:
        current = current + 1 if code == previous else 1
        previous = code
        longest[code] = max(longest[code], current)
    return dict(longest)


def balance(selected, tolerance=0.01):
    """Does TOTAL CONSUMPTION equal TOTAL GENERATION plus the sum of all tie-line values?
    An empirical check, not a definition: shares within `tolerance` and residual quantiles
    per TOTAL CONSUMPTION code, plus tie-line series that are zero in every slot."""
    residuals, nonzero = defaultdict(list), Counter()
    for item in selected.values():
        values = item["content"]["values"]
        target = [v for v in values if v["block"] == TARGET]
        generation = [v for v in values if v["block"].startswith("TOTAL GENERATION")]
        if not target or not generation:
            continue
        ties = [v for v in values if "TIE LINES" in v["block"]]
        for v in ties:
            nonzero[f"{v['block']} / {v['b3']}"] += v["value"] != 0
        residuals[target[0]["quality"]].append(abs(target[0]["value"] - generation[0]["value"] - sum(v["value"] for v in ties)))
    out = {}
    for code, values in sorted(residuals.items()):
        values.sort()
        out[code] = {"slots": len(values), "share_within_tolerance": sum(r <= tolerance for r in values) / len(values),
                     "median_abs_residual": values[len(values) // 2], "p95_abs_residual": values[int(0.95 * (len(values) - 1))]}
    return {"tolerance": tolerance, "by_code": out, "always_zero_tie_series": sorted(k for k, n in nonzero.items() if n == 0),
            "note": "Residuals are in source units (UNCONFIRMED). Closure in a code group is evidence about how "
                    "the series is computed, not an official definition."}


def report(selected):
    by_block = defaultdict(Counter)
    by_day, by_hour = defaultdict(Counter), defaultdict(Counter)
    co_occurrence = Counter()
    target_sequence, channels = [], Counter()
    for slot, item in selected.items():
        channels[item["channel"]] += 1
        values = item["content"]["values"]
        target = None
        for v in values:
            by_block[v["block"] + (f" / {v['b3']}" if v["b3"] else "")][v["quality"]] += 1
            if v["block"] == TARGET:
                target = v["quality"]
        if target is None:
            continue
        target_sequence.append(target)
        by_day[slot[:10]][target] += 1
        by_hour[int(slot[11:13])][target] += 1
        others = tuple(sorted({v["quality"] for v in values if v["block"] != TARGET}))
        co_occurrence[(target, others)] += 1
    counts, total = Counter(target_sequence), len(target_sequence)
    return {
        "slots": len(selected), "channels": dict(channels),
        "first_slot": min(selected) if selected else None, "last_slot": max(selected) if selected else None,
        "target": TARGET, "target_counts": dict(counts),
        "target_shares": {k: v / total for k, v in counts.items()} if total else {},
        "days_with_any_act": sum(1 for c in by_day.values() if c.get("ACT")),
        "days": len(by_day),
        "by_day": {d: dict(c) for d, c in sorted(by_day.items())},
        "by_hour_of_day": {h: dict(c) for h, c in sorted(by_hour.items())},
        "longest_run_slots": runs(target_sequence),
        "by_block": {b: dict(c) for b, c in sorted(by_block.items())},
        "co_occurrence": [{"target": t, "other_blocks": list(o), "slots": n} for (t, o), n in co_occurrence.most_common(25)],
        "balance": balance(selected),
        "note": "Codes are reported as published. Meanings are not documented by GSE; none is excluded.",
    }


def main(argv=None):
    parser = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    parser.add_argument("--db", type=Path, default=DEFAULT)
    parser.add_argument("--out", type=Path, default=DEFAULT.parent / "quality_report.json")
    args = parser.parse_args(argv)
    store = Store(args.db)
    result = report(store.selected("actual"))
    store.close()
    args.out.parent.mkdir(parents=True, exist_ok=True)
    args.out.write_text(json.dumps(result, indent=2, ensure_ascii=False))
    print(json.dumps({k: result[k] for k in ("slots", "first_slot", "last_slot", "target_counts", "days_with_any_act",
                                              "days", "longest_run_slots")}, ensure_ascii=False))
    print(json.dumps({code: {k: round(v, 4) if isinstance(v, float) else v for k, v in row.items()}
                      for code, row in result["balance"]["by_code"].items()}))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
