"""Research-only Day-Ahead temperature planning candidate (Issue #55 Stage 3 preparation).

NOT a production path: no workflow calls this module, no model is selected, nothing is routed.
No uplift or superiority is claimed: that needs prospective vintages that do not exist yet.

Protocol (both arms share everything except the temperature term):
- Origin for target day D: the owner-confirmed decision time D-1 17:00:00 Asia/Tbilisi (13:00 UTC,
  inclusive). Load: GSE actual records RECEIVED by the origin only (compare_live.actuals), the same
  snapshot for both arms.
- Baseline (no weather): live_model.values, the live_week_ratio family (week-ago hour x recent level).
- Candidate: baseline x (1 + a + b*HDD + c*CDD), the coefficients fitted by least squares on EARLIER
  target days only, whose actuals were complete at this origin and which had their own eligible
  vintage at their own origin. Fewer than MIN_TRAIN such days: no candidate (reported, not filled).
- Weather: ONLY stored ECMWF IFS forecast vintages (src/weather/ecmwf_store.vintages() shape, #69).
  Eligible for D iff model ecmwf_ifs025, issued_uncertain is False, issued_utc <= origin,
  received_utc <= origin, the payload matches payload_sha256 and passes ecmwf.validate, the unit
  of temperature_2m is degC, and all 24 local hours of D are present and non-null for all 5 cities.
  The latest eligible run (issued, then received, then digest) is used. Never realised, reanalysis
  or retro-fetched weather: the caller must pass vintages from the append-only store.
- Temperature feature for hour label h of D (interval [h-1, h) Tbilisi): the forecast value at the
  interval start instant (local D (h-1):00), equal-weight mean over the 5 cities (population or
  consumption weights need verified data; none used). Asia/Tbilisi is fixed UTC+4 (no DST since
  2005); a payload with any other offset is refused by ecmwf.validate.
- HDD = max(0, 18 - T), CDD = max(0, T - 22) in degC: fixed assumptions, not tuned.
- Numeric safety, fail closed and never clipped: a baseline with a non-finite or non-positive
  value, non-finite coefficients, or an adjusted value that is non-finite or <= 0 MW excludes the
  arm for that day with an explicit reason.

Results are kept in three separate sections: historical backtest (replay of stored vintages),
prospective shadow (provenance-bound issues, #76), live operational (none: no weather model runs).
"""
import datetime as dt
import hashlib
import json
from math import isfinite

import numpy as np

from src.weather import ecmwf

TBILISI_OFFSET = dt.timedelta(hours=4)
DECISION_LOCAL = dt.time(17)
HDD_BASE, CDD_BASE = 18.0, 22.0
MIN_TRAIN = 14
CONFIG = {"family": "live_week_ratio", "candidate": "ratio x (1 + a + b*HDD + c*CDD)", "hdd_base_c": HDD_BASE,
          "cdd_base_c": CDD_BASE, "min_train_days": MIN_TRAIN, "temperature": "mean of 5 cities at interval start",
          "origin": "D-1 17:00:00 Asia/Tbilisi inclusive", "model": ecmwf.MODEL}
CODE_PATHS = ["src/forecast/wx_da.py", "src/live_model.py", "src/compare_live.py"]


def origin_utc(target_day):
    """D-1 17:00:00 Asia/Tbilisi as aware UTC."""
    local = dt.datetime.combine(target_day - dt.timedelta(days=1), DECISION_LOCAL)
    return (local - TBILISI_OFFSET).replace(tzinfo=dt.timezone.utc)


def _aware(text):
    t = dt.datetime.fromisoformat(text)
    if t.tzinfo is None:
        raise ValueError("naive time")
    return t.astimezone(dt.timezone.utc)


def _payload_ok(snap):
    raw = json.dumps(snap["data"], sort_keys=True, separators=(",", ":"), allow_nan=False)
    if hashlib.sha256(raw.encode()).hexdigest() != snap["payload_sha256"]:
        raise ValueError("payload does not match payload_sha256")
    ecmwf.validate(snap["data"], len(snap["data"][0]["hourly"]["time"]))


def temperatures(snap, target_day):
    """24 equal-weight city-mean temperatures (degC) for hour labels 1-24 of `target_day`, or raise."""
    want = [f"{target_day}T{h:02d}:00" for h in range(24)]
    out = []
    for i, t in enumerate(want):
        vals = []
        for row in snap["data"]:
            if row["hourly_units"].get("temperature_2m") != "°C":
                raise ValueError("temperature_2m is not in degC")
            grid = row["hourly"]["time"]
            if t not in grid:
                raise ValueError(f"vintage does not cover {t}")
            v = row["hourly"]["temperature_2m"][grid.index(t)]
            if v is None or not isfinite(v):
                raise ValueError(f"missing temperature at {t}")
            vals.append(float(v))
        out.append(sum(vals) / len(vals))
    return out


def _cut(day, cut):
    origin = origin_utc(day)
    if cut is None:
        return origin
    if cut.tzinfo is None or cut > origin:
        raise ValueError("cutoff must be aware and not after D-1 17:00 Tbilisi")
    return cut


def select_vintage(vintages, target_day, cut=None):
    """(snapshot, digest, temps) of the latest vintage eligible at `cut` (default and maximum: the
    origin), or (None, reason, None)."""
    cut = _cut(target_day, cut)
    reasons, best = [], None
    for s in vintages:
        try:
            if s.get("model") != ecmwf.MODEL or s.get("issued_uncertain") is not False:
                raise ValueError("wrong model or uncertain run")
            issued, received = _aware(s["issued_utc"]), _aware(s["received_utc"])
            if issued > cut:
                raise ValueError("issued after the origin")
            if received > cut:
                raise ValueError("received after the origin")
            _payload_ok(s)
            temps = temperatures(s, target_day)
        except (KeyError, TypeError, ValueError, IndexError) as exc:
            reasons.append(str(exc))
            continue
        digest = s.get("vintage_digest") or s["payload_sha256"]
        rank = (issued, received, digest)
        if best is None or rank > best[0]:
            best = (rank, s, digest, temps)
    if best is None:
        return None, ("no vintage" if not reasons else "no eligible vintage: " + "; ".join(sorted(set(reasons)))), None
    return best[1], best[2], best[3]


def degree_terms(temps):
    return np.array([[1.0, max(0.0, HDD_BASE - t), max(0.0, t - CDD_BASE)] for t in temps])


def _grid(day):
    return [(f"{day}/{h}", "forecast") for h in range(1, 25)]


def baseline(records, day, days, cut=None):
    """(24 values, hours known at `cut`) from load RECEIVED by `cut` (default and maximum: the origin
    D-1 17:00) only, or (None, hours)."""
    from src.compare_live import actuals
    from src.live_model import values
    cut = _cut(day, cut)
    hours = actuals(records, days, cut)
    local = (cut + TBILISI_OFFSET).replace(tzinfo=None)
    vals, _ = values(hours, _grid(day), local)
    return vals, hours


def fit(rows):
    """Least squares of actual/baseline - 1 on [1, HDD, CDD]; rows = [(baseline, actual, temp)]."""
    x = degree_terms([t for _, _, t in rows])
    y = np.array([a / b - 1.0 for b, a, _ in rows])
    coef, *_ = np.linalg.lstsq(x, y, rcond=None)
    return coef


def run_day(records, vintages, day, days, history, cut=None):
    """One origin (cutoff `cut`, default D-1 17:00). `history` = {earlier day: (baseline24, temps24)}
    built at THEIR own origins. Both arms; candidate None with a reason when not eligible."""
    cut = _cut(day, cut)
    base, hours = baseline(records, day, days, cut)
    out = {"day": day, "cutoff_utc": cut.isoformat(), "baseline": base, "candidate": None,
           "digest": None, "temps": None, "reason": None}
    if base is None:
        out["reason"] = "baseline: load incomplete at origin"
        return out
    if not all(isfinite(v) and v > 0 for v in base):
        out.update(baseline=None, reason="baseline invalid: non-finite or non-positive MW")
        return out
    snap, digest, temps = select_vintage(vintages, day, cut)
    if snap is None:
        out["reason"] = digest
        return out
    out.update(digest=digest, temps=temps)
    train, n_days = [], 0
    for d, (b, t) in sorted(history.items()):
        if d >= day:
            continue
        acts = [hours.get((str(d), h)) for h in range(1, 25)]   # actuals complete AT THIS cutoff only
        if None in acts:
            continue
        n_days += 1
        train += [(bv, av, tv) for bv, av, tv in zip(b, acts, t) if bv > 0]
    if n_days < MIN_TRAIN:
        out["reason"] = f"insufficient vintage history ({n_days} < {MIN_TRAIN} days)"
        return out
    coef = fit(train)
    out.update(coef=[float(c) for c in coef], train_days=n_days)
    if not all(isfinite(c) for c in out["coef"]):
        out["reason"] = "candidate invalid: non-finite coefficients"
        return out
    adjusted = [b * (1.0 + float(coef @ x)) for b, x in zip(base, degree_terms(temps))]
    # fail closed, never clip: a non-finite or non-positive MW value excludes the candidate for this day
    if not all(isfinite(v) and v > 0 for v in adjusted):
        out["reason"] = "candidate invalid: non-finite or non-positive adjusted MW"
        return out
    out["candidate"] = adjusted
    return out


def backtest(records, vintages, days_to_score, all_days):
    """HISTORICAL BACKTEST: replay of stored vintages and load as received by each origin."""
    results, history = [], {}
    for day in sorted(days_to_score):
        r = run_day(records, vintages, day, all_days, history)
        results.append(r)
        if r["baseline"] is not None and r["temps"] is not None:
            history[day] = (r["baseline"], r["temps"])        # both as known at THAT day's origin
    return results


def peak(values):
    return int(np.argmax(values)) + 1, float(max(values))


def score(results, truth):
    """Metrics on the COMMON sample only: days where both arms exist and all 24 actuals exist."""
    from src.compare_live import metrics
    common = [r for r in results if r["baseline"] is not None and r["candidate"] is not None
              and all((str(r["day"]), h) in truth for h in range(1, 25))]
    out = {"days_considered": len(results), "days_common": len(common), "hours_common": 24 * len(common),
           "excluded": {}, "arms": {}}
    for r in results:
        if r not in common:
            why = r["reason"] or "actuals incomplete"
            out["excluded"][why] = out["excluded"].get(why, 0) + 1
    acts = [truth[(str(r["day"]), h)] for r in common for h in range(1, 25)]
    for arm in ("baseline", "candidate"):
        pred = [v for r in common for v in r[arm]]
        m = metrics(pred, acts)
        if common:
            actual_peaks = [peak([truth[(str(r["day"]), h)] for h in range(1, 25)]) for r in common]
            hours_off = [abs(peak(r[arm])[0] - a[0]) for r, a in zip(common, actual_peaks)]
            # daily peak magnitude: forecast daily maximum minus actual daily maximum (MW), whatever their hours
            diff = [peak(r[arm])[1] - a[1] for r, a in zip(common, actual_peaks)]
            m.update({"peak_hour_abs_error_h": float(np.mean(hours_off)),
                      "peak_mw_mae": float(np.mean(np.abs(diff))),          # mean |forecast peak - actual peak|
                      "peak_mw_bias": float(np.mean(diff))})               # signed: > 0 = peak over-forecast
        out["arms"][arm] = m
    out["digests"] = {str(r["day"]): r["digest"] for r in common}
    return out


def report(backtest_score, prospective_score=None):
    """Three separate sections; never a superiority statement."""
    lines = ["Day-Ahead temperature candidate (research only; no uplift or superiority claimed)", "",
             "## Historical backtest (replay of stored ECMWF vintages received by each D-1 17:00 origin)"]
    lines += _section(backtest_score)
    lines += ["", "## Prospective shadow (provenance-bound issues, #76)"]
    lines += _section(prospective_score) if prospective_score else ["- no prospective shadow issues yet"]
    lines += ["", "## Live operational", "- none: no weather model is operational"]
    return "\n".join(lines)


def _section(s):
    out = [f"- common sample: {s['days_common']} days / {s['hours_common']} hours of {s['days_considered']} considered"]
    out += [f"- excluded: {k}: {v}" for k, v in sorted(s["excluded"].items())]
    for arm, m in s["arms"].items():
        if m.get("hours"):
            out.append(f"- {arm}: MAE {m['MAE']:.1f} MW, RMSE {m['RMSE']:.1f} MW, WAPE {m['WAPE %']:.2f} %, "
                       f"bias {m['bias']:.1f} MW, peak-hour abs error {m['peak_hour_abs_error_h']:.2f} h, "
                       f"daily-peak MAE {m['peak_mw_mae']:.1f} MW, daily-peak bias {m['peak_mw_bias']:+.1f} MW")
        else:
            out.append(f"- {arm}: no common sample")
    return out


PAIR_KEYS = ("load_sha256", "load_cutoff_utc", "config_sha256", "horizon", "input_cutoff")


def prospective(rows, truth):
    """PROSPECTIVE SHADOW: score provenance-bound issues (provenance.research_batches() rows plus
    'arm', 'input_target_day' and their 24 'values'). A pair for day D is scored only if there is
    EXACTLY one baseline and one candidate, both day_ahead, issued at or before D-1 17:00, with the
    same load snapshot (hash and cutoff), config hash and input cutoff, each with exactly 24 finite
    values; the candidate must cite weather and the baseline none. Anything else is excluded with a
    reason. Code identity remains caller-declared (execution_attested False)."""
    groups, excluded = {}, {}

    def drop(why):
        excluded[why] = excluded.get(why, 0) + 1

    for r in rows:
        if r.get("execution_attested") is not False or r.get("code_attestation") != "caller_declared":
            raise ValueError("unexpected attestation state")
        day = dt.date.fromisoformat(r["input_target_day"])
        if r.get("horizon") != "day_ahead":
            drop("not day_ahead")
        elif _aware(r["issued_at"]) > origin_utc(day):
            drop("issued after the D-1 17:00 decision time")
        else:
            groups.setdefault(day, []).append(r)
    results = []
    for day, rs in sorted(groups.items()):
        base = [r for r in rs if r["arm"] == "baseline"]
        cand = [r for r in rs if r["arm"] == "candidate"]
        if len(base) != 1 or len(cand) != 1 or len(rs) != 2:
            drop("not exactly one baseline and one candidate")
            continue
        b, c = base[0], cand[0]
        diff = [k for k in PAIR_KEYS if b.get(k) != c.get(k)]
        if diff:
            drop("arms differ in " + ", ".join(diff))
            continue
        if b.get("weather_digests") or not c.get("weather_digests"):
            drop("baseline cites weather or candidate cites none")
            continue
        vb, vc = b.get("values"), c.get("values")
        if not all(isinstance(v, list) and len(v) == 24 and all(isinstance(x, (int, float)) and isfinite(x) for x in v)
                   for v in (vb, vc)):
            drop("values are not exactly 24 finite numbers")
            continue
        results.append({"day": day, "baseline": [float(x) for x in vb], "candidate": [float(x) for x in vc],
                        "digest": ",".join(c["weather_digests"]), "reason": None})
    out = score(results, truth)
    for k, v in excluded.items():
        out["excluded"][k] = out["excluded"].get(k, 0) + v
    out["days_considered"] += sum(excluded.values())
    return out


def issue_shadow(conn, day, records_days, *, provenance_api=None, vintage_reader=None):
    """Issue both arms for D through the provenance API (#76) with the SAME load snapshot and config;
    the candidate also cites its exact vintage digest. Needs ecmwf_store (#69, on main) and #76 (provenance),
    and db/007 + db/009 applied by the owner. Not called by any workflow."""
    if provenance_api is None:
        try:
            from src.forecast import provenance as provenance_api
        except ImportError as exc:
            raise RuntimeError("requires #76 (src/forecast/provenance.py) and db/009") from exc
    if vintage_reader is None:
        try:
            from src.weather.ecmwf_store import vintages as vintage_reader
        except ImportError as exc:
            raise RuntimeError("requires src/weather/ecmwf_store.py (#69) and db/007") from exc
    now = conn.execute("SELECT clock_timestamp()").fetchone()[0].astimezone(dt.timezone.utc)
    if now > origin_utc(day):
        return {"status": "skipped", "reason": "after the D-1 17:00 decision time"}
    cut = now                              # the load and weather cutoff: what the database had at issue
    first = records_days[0]
    rows, sha = provenance_api.read_snapshot(conn, f"{first}T00:00", f"{day}T00:00", cut)
    records = [(kind, key, received, content) for kind, key, content, _sha, received in rows]
    vintages = vintage_reader(conn, cut)
    # training history: earlier days replayed at THEIR own origins from the same snapshot (every
    # earlier origin is before `cut`, so each sees only what had been received by then)
    history = {}
    for res in backtest(records, vintages, [d for d in map(dt.date.fromisoformat, records_days[:-1]) if d < day],
                        records_days):
        if res["baseline"] is not None and res["temps"] is not None:
            history[res["day"]] = (res["baseline"], res["temps"])
    r = run_day(records, vintages, day, records_days, history, cut)
    if r["baseline"] is None:
        return {"status": "skipped", "reason": r["reason"]}
    load = {"from_key": f"{first}T00:00", "to_key": f"{day}T00:00", "cutoff": cut, "sha256": sha}
    from src.pgstore import grid
    input_cutoff, _ = grid("day_ahead", now)
    common = dict(horizon="day_ahead", input_cutoff=input_cutoff, load=load, config=CONFIG, code_paths=CODE_PATHS)
    ids = {"baseline": provenance_api.issue(conn, model="wx_da_baseline", model_version="r1",
                                            values=_values(day, r["baseline"]), **common)}
    if r["candidate"] is not None:
        ids["candidate"] = provenance_api.issue(conn, model="wx_da_candidate", model_version="r1",
                                                values=_values(day, r["candidate"]), weather_digests=[r["digest"]],
                                                weather_cutoff=cut, **common)
    return {"status": "issued", "ids": ids, "reason": r["reason"], "digest": r["digest"]}


def _values(day, vals):
    return [{"target": t, "timing": k, "value": float(v)} for (t, k), v in zip(_grid(day), vals, strict=True)]

