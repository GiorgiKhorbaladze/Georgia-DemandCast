"""Issue #35: provisional hourly values from GSE 3-minute slots, the owner's final workbook values
superseding them, and the overlap report that compares the two.

- Provisional: mean of the 20 grid slots of a complete hour, latest received version of each slot
  as of `now`, for BOTH groupings ('end': (h-1):03..h:00, 'start': (h-1):00..(h-1):57). Neither is
  confirmed (docs/Source-Discovery.md, Q3); the report shows which one the finals match.
- Quality: each slot's GSE QUALITY code is kept; an hour is 'qualified' only if all 20 are ACT
  (provisional rule). Unqualified hours are stored and flagged, never silently mixed.
- Final: the owner's workbook, validated and versioned by src/ingest.py and src/pgstore.py
  (observations_current, dataset 'historical'). Finals enter the canonical series only for a
  grouping whose mapping the owner approved (db/004 final_mappings); until then they are
  candidates only. Provisional never overrides an applied final.
- Nothing is rounded, filled or rescaled. The report prints aggregate differences only, and is
  meant for the private owner console, NOT for a public Actions log (finals are owner data).
"""
import sys
from collections import Counter, defaultdict
from datetime import datetime, timedelta, timezone
from hashlib import sha256
from math import fsum, isfinite, sqrt

from src.live import TBILISI
from src.live.hourly import expected_slots

CONVENTIONS = ("end", "start")


QUALIFYING = frozenset({"ACT"})   # provisional rule: an hour qualifies only if all 20 slots are ACT.
# GSE does not document its QUALITY codes (docs/Live-Channels.md: meanings are inferences), so
# every other code (SUB, NRE, INV, blank, ...) leaves the hour stored but UNQUALIFIED; the rule
# is the owner's to change.

LIVE_Q = """
SELECT kind, key, received_utc,
  jsonb_path_query_array(content, '$.values[*] ? (@.block == "TOTAL CONSUMPTION" && @.b3 == "" && @.el == "P" && @.interval == "MvAvr03m").value'),
  jsonb_path_query_array(content, '$.values[*] ? (@.block == "TOTAL CONSUMPTION" && @.b3 == "" && @.el == "P" && @.interval == "MvAvr03m").quality')
FROM demandcast.scoring_live
WHERE channel='gse' AND kind='actual' AND content->>'slot'=key AND content->>'period'='03M'
  AND key >= %s AND key <= %s AND received_utc <= CURRENT_TIMESTAMP
"""


def _slots(records):
    """{slot key: [(received_utc, value, quality)]}; records (kind, key, received, [value], [quality])."""
    out = defaultdict(list)
    for kind, key, stamp, values, qualities in records:
        if kind == "actual":
            out[key].append((stamp.astimezone(timezone.utc), values, qualities))
    return out


def _latest_slot(entries, now):
    eligible = [e for e in entries if e[0] <= now]
    if not eligible:
        return None
    last = max(e[0] for e in eligible)
    same = [e for e in eligible if e[0] == last]
    _, values, qualities = same[0]
    if (len(same) != 1 or not isinstance(values, list) or len(values) != 1 or type(values[0]) not in (int, float)
            or not isfinite(values[0]) or not isinstance(qualities, list) or len(qualities) != 1):
        return None
    return last, values[0], str(qualities[0])


def provisional(records, days, now, convention):
    """{(day, hour): {"value", "digest", "as_of", "quality": {code: n}, "qualified"}} for complete
    hours under `convention`. A slot received before its own time is invalid (as in
    compare_live.actuals); the latest received version of each slot as of `now` is used."""
    by_key, out = _slots(records), {}
    for day in days:
        for hour in range(1, 25):
            slots = expected_slots(day, hour, convention)
            if datetime.fromisoformat(slots[-1]).replace(tzinfo=TBILISI) > now:
                continue
            samples = [_latest_slot(by_key[s], now) for s in slots]
            if all(e is not None and e[0] >= datetime.fromisoformat(s).replace(tzinfo=TBILISI)
                   for s, e in zip(slots, samples)):
                vals, codes = [e[1] for e in samples], [e[2] for e in samples]
                digest = sha256(repr([(repr(v), c) for v, c in zip(vals, codes)]).encode()).hexdigest()
                out[day, hour] = {"value": fsum(vals) / len(vals), "digest": digest,
                                  "as_of": max(e[0] for e in samples), "quality": dict(Counter(codes)),
                                  "qualified": all(c in QUALIFYING for c in codes)}
    return out


def canonical(finals, prov, approved=False):
    """{(day, hour): (value, status)}. Finals apply only when `approved` (the owner approved the
    mapping of the final series onto this grouping, db/004 final_mappings); otherwise provisional."""
    if not approved:
        finals = {}
    out = {k: (v["value"], "provisional" if v["qualified"] else "provisional_unqualified") for k, v in prov.items()}
    out.update({k: (v, "final") for k, v in finals.items()})
    return out


def overlap(finals, prov, qualified=None):
    """Differences provisional - final on hours present in both (MW as stored, owner-specified unit; perimeter UNCONFIRMED).
    qualified=True / False restricts to qualified / unqualified provisional hours; None = all."""
    keys = sorted(k for k in set(finals) & set(prov) if qualified is None or prov[k]["qualified"] is qualified)
    d = [prov[k]["value"] - float(finals[k]) for k in keys]
    if not d:
        return {"hours": 0}
    mean_final = fsum(float(finals[k]) for k in keys) / len(keys)
    return {"hours": len(d), "days": len({k[0] for k in keys}), "mean_diff": fsum(d) / len(d),
            "mae": fsum(abs(x) for x in d) / len(d), "rmse": sqrt(fsum(x * x for x in d) / len(d)),
            "max_abs": max(abs(x) for x in d), "mae_pct_of_mean": fsum(abs(x) for x in d) / len(d) / mean_final * 100,
            "exact_equal": sum(1 for x in d if x == 0)}


def _rows(finals, provs, qualified):
    out = []
    for c in CONVENTIONS:
        o = overlap(finals, provs[c], qualified)
        if not o["hours"]:
            out.append(f"| {c} | 0 | 0 | - | - | - | - | - | - |")
            continue
        out.append(f"| {c} | {o['hours']} | {o['days']} | {o['mean_diff']:+.3f} | {o['mae']:.3f} | {o['rmse']:.3f} | "
                   f"{o['max_abs']:.3f} | {o['mae_pct_of_mean']:.3f} | {o['exact_equal']} |")
    return out


def report(finals, provs):
    """Text: per convention, overlap statistics on QUALIFIED provisional hours (primary alignment
    evidence) and, separately, on unqualified ones; sample sizes; hour counts. Interpretation
    (which convention, whether perimeters match) is left to the owner."""
    head = ["| convention | overlap h | days | mean diff | MAE | RMSE | max abs | MAE % of mean | exactly equal |",
            "|---|---|---|---|---|---|---|---|---|"]
    lines = ["Final vs provisional overlap (aggregate only; units, conventions and the quality rule UNCONFIRMED).",
             "'Qualified' = all 20 slots ACT: a PROVISIONAL rule (GSE does not document its QUALITY codes).", "",
             "PRIMARY alignment evidence - qualified provisional hours only:", *head, *_rows(finals, provs, True), "",
             "Secondary - unqualified provisional hours (not alignment evidence):", *head, *_rows(finals, provs, False), ""]
    for c in CONVENTIONS:
        q = sum(1 for v in provs[c].values() if v["qualified"])
        lines.append(f"- {c}: provisional hours {len(provs[c])} (qualified {q}, unqualified {len(provs[c]) - q}); "
                     f"provisional-only {len(set(provs[c]) - set(finals))}, final-only {len(set(finals) - set(provs[c]))}")
    lines.append("- Finals enter the canonical series only for a grouping with an owner-approved final_mappings row "
                 "(empty by default); no threshold or quarantine rule is applied automatically (owner decision).")
    return "\n".join(lines)


def store(conn, prov, convention):
    """Insert provisional rows; an identical derivation (same slot digest) is a no-op. Returns new rows."""
    n = 0
    from psycopg.types.json import Jsonb
    for (day, hour), r in sorted(prov.items()):
        cur = conn.execute("INSERT INTO demandcast.provisional_hourly(source_date,hour_label,convention,value,slots,"
                           "slot_digest,quality,qualified,as_of) VALUES(%s,%s,%s,%s,20,%s,%s,%s,%s) ON CONFLICT DO NOTHING",
                           (day, hour, convention, repr(r["value"]), r["digest"], Jsonb(r["quality"]), r["qualified"], r["as_of"]))
        n += cur.rowcount
    return n


def main(argv=None):
    """python -m src.reconcile report DAYS   (owner console; reads PostgreSQL, prints aggregates)."""
    argv = sys.argv[1:] if argv is None else argv
    if not argv or argv[0] != "report":
        raise SystemExit(main.__doc__)
    from src import pgstore
    from src.compare_live import days_between
    back = int(argv[1]) if len(argv) > 1 else 30
    with pgstore.connect() as conn:
        now = conn.execute("SELECT clock_timestamp()").fetchone()[0]
        today = now.astimezone(TBILISI).date()
        days = days_between(today - timedelta(days=back), today)
        end = (datetime.fromisoformat(days[-1]) + timedelta(days=1)).strftime("%Y-%m-%dT00:30")
        records = conn.execute(LIVE_Q, (days[0], end)).fetchall()
        finals = {(str(d), h): v for d, h, v in conn.execute(
            "SELECT source_date, hour_label, value FROM demandcast.observations_current "
            "WHERE dataset='historical' AND source_date >= %s", (days[0],))}
    provs = {c: provisional(records, days, now, c) for c in CONVENTIONS}
    print(report(finals, provs))


if __name__ == "__main__":
    main()
