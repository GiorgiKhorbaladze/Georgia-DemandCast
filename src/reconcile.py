"""Issue #35: provisional hourly values from GSE 3-minute slots, the owner's final workbook values
superseding them, and the overlap report that compares the two.

- Provisional: mean of the 20 grid slots of a complete hour, latest received version of each slot
  as of `now`, for BOTH groupings ('end': (h-1):03..h:00, 'start': (h-1):00..(h-1):57). Neither is
  confirmed (docs/Source-Discovery.md, Q3); the report shows which one the finals match.
- Final: the owner's workbook, validated and versioned by src/ingest.py and src/pgstore.py
  (observations_current, dataset 'historical'). Final always wins in the canonical series;
  provisional never overrides it (also enforced by the view in db/004_provisional.sql).
- Nothing is rounded, filled or rescaled. The report prints aggregate differences only, and is
  meant for the private owner console, NOT for a public Actions log (finals are owner data).
"""
import sys
from datetime import datetime, timedelta
from hashlib import sha256
from math import fsum, sqrt

from src.compare_live import _by_key
from src.live import TBILISI
from src.live.hourly import expected_slots
from src.score_live import _latest

CONVENTIONS = ("end", "start")


def provisional(records, days, now, convention):
    """{(day, hour): (mean, slot_digest, as_of)} for complete hours under `convention`.
    records: LIVE rows (kind, key, received_utc, values); a slot received before its own time is
    invalid (as in compare_live.actuals)."""
    by_key, out = _by_key(records), {}
    for day in days:
        for hour in range(1, 25):
            slots = expected_slots(day, hour, convention)
            if datetime.fromisoformat(slots[-1]).replace(tzinfo=TBILISI) > now:
                continue
            samples = [_latest(by_key["actual", s], now, 1) for s in slots]
            if all(e is not None and e[0] >= datetime.fromisoformat(s).replace(tzinfo=TBILISI)
                   for s, e in zip(slots, samples)):
                vals = [e[1][0] for e in samples]
                digest = sha256(repr([repr(v) for v in vals]).encode()).hexdigest()
                out[day, hour] = (fsum(vals) / len(vals), digest, max(e[0] for e in samples))
    return out


def canonical(finals, prov):
    """{(day, hour): (value, 'final'|'provisional')}: a final value always wins."""
    out = {k: (v[0], "provisional") for k, v in prov.items()}
    out.update({k: (v, "final") for k, v in finals.items()})
    return out


def overlap(finals, prov):
    """Differences provisional - final on hours present in both (MW as stored; unit UNCONFIRMED)."""
    keys = sorted(set(finals) & set(prov))
    d = [prov[k][0] - float(finals[k]) for k in keys]
    if not d:
        return {"hours": 0}
    mean_final = fsum(float(finals[k]) for k in keys) / len(keys)
    return {"hours": len(d), "days": len({k[0] for k in keys}), "mean_diff": fsum(d) / len(d),
            "mae": fsum(abs(x) for x in d) / len(d), "rmse": sqrt(fsum(x * x for x in d) / len(d)),
            "max_abs": max(abs(x) for x in d), "mae_pct_of_mean": fsum(abs(x) for x in d) / len(d) / mean_final * 100,
            "exact_equal": sum(1 for x in d if x == 0)}


def report(finals, provs):
    """Text: per convention, overlap statistics; final-only and provisional-only hour counts.
    Interpretation (which convention, whether perimeters match) is left to the owner."""
    lines = ["Final vs provisional overlap (aggregate only; units and conventions UNCONFIRMED).", ""]
    lines.append("| convention | overlap h | days | mean diff | MAE | RMSE | max abs | MAE % of mean | exactly equal |")
    lines.append("|---|---|---|---|---|---|---|---|---|")
    for c in CONVENTIONS:
        o = overlap(finals, provs[c])
        if not o["hours"]:
            lines.append(f"| {c} | 0 | 0 | - | - | - | - | - | - |")
            continue
        lines.append(f"| {c} | {o['hours']} | {o['days']} | {o['mean_diff']:+.3f} | {o['mae']:.3f} | {o['rmse']:.3f} | "
                     f"{o['max_abs']:.3f} | {o['mae_pct_of_mean']:.3f} | {o['exact_equal']} |")
    for c in CONVENTIONS:
        lines.append(f"- {c}: provisional-only hours {len(set(provs[c]) - set(finals))}, "
                     f"final-only hours {len(set(finals) - set(provs[c]))}")
    lines.append("- Canonical series uses the final value wherever one exists; no threshold or quarantine "
                 "rule is applied automatically (owner decision).")
    return "\n".join(lines)


def store(conn, prov, convention):
    """Insert provisional rows; an identical derivation (same slot digest) is a no-op. Returns new rows."""
    n = 0
    for (day, hour), (value, digest, as_of) in sorted(prov.items()):
        cur = conn.execute("INSERT INTO demandcast.provisional_hourly(source_date,hour_label,convention,value,slots,slot_digest,as_of) "
                           "VALUES(%s,%s,%s,%s,20,%s,%s) ON CONFLICT DO NOTHING",
                           (day, hour, convention, repr(value), digest, as_of))
        n += cur.rowcount
    return n


def main(argv=None):
    """python -m src.reconcile report DAYS   (owner console; reads PostgreSQL, prints aggregates)."""
    argv = sys.argv[1:] if argv is None else argv
    if not argv or argv[0] != "report":
        raise SystemExit(main.__doc__)
    from src import pgstore
    from src.compare_live import days_between
    from src.score_live import LIVE
    back = int(argv[1]) if len(argv) > 1 else 30
    with pgstore.connect() as conn:
        now = conn.execute("SELECT clock_timestamp()").fetchone()[0]
        today = now.astimezone(TBILISI).date()
        days = days_between(today - timedelta(days=back), today)
        end = (datetime.fromisoformat(days[-1]) + timedelta(days=1)).strftime("%Y-%m-%dT00:30")
        records = conn.execute(LIVE, (days[0], end)).fetchall()
        finals = {(str(d), h): v for d, h, v in conn.execute(
            "SELECT source_date, hour_label, value FROM demandcast.observations_current "
            "WHERE dataset='historical' AND source_date >= %s", (days[0],))}
    provs = {c: provisional(records, days, now, c) for c in CONVENTIONS}
    print(report(finals, provs))


if __name__ == "__main__":
    main()
