"""Historical demand analytics on the validated hourly archive (experimental).

Methodological status, repeated in every output:
- UNITS (owner decision, docs/Source-Discovery.md section 4b): hourly values are MW, used
  exactly as stored. "Sum" is the sum of the observed hourly values of a day: it equals MWh
  only for a day with all 24 hours present and is otherwise not an energy total.
- HOUR LABELS 1-24: label h = GSE index h-1, the hour starting at (h-1):00 Asia/Tbilisi
  (owner rule). Labels are still kept as source labels here; no clock timestamps are built.
- Series composition and GSE QUALITY code meanings are UNCONFIRMED.
- DAY TYPES: weekday = Monday-Friday, weekend = Saturday-Sunday, from the calendar
  only. Public holidays are applied only with --holidays bundled, which uses the
  owner-confirmed list in src/calendar_ge.py; every output names it.
- Values are never rounded here; rounding happens only for display.

Outputs are private derived observations: write them under data/ (ignored by Git).

Usage:
    python -m src.analytics                      # data/processed/demand.csv -> data/analytics/
    python -m src.analytics --archive PATH --out DIR [--holidays bundled]
"""
import argparse
from pathlib import Path

import pandas as pd

from src.archive import load
from src.calendar_ge import SOURCE, holiday_dates

ROOT = Path(__file__).resolve().parents[1]
SEASONS = {12: "DJF", 1: "DJF", 2: "DJF", 3: "MAM", 4: "MAM", 5: "MAM",
           6: "JJA", 7: "JJA", 8: "JJA", 9: "SON", 10: "SON", 11: "SON"}
WEEKDAYS = ["Mon", "Tue", "Wed", "Thu", "Fri", "Sat", "Sun"]
STATUS = ("MW hourly values as stored (owner-specified unit); daily sum = MWh only for complete days; "
          "hour label h = hour starting (h-1):00 Asia/Tbilisi (owner rule); series composition UNCONFIRMED; "
          "weekend = Sat-Sun; public holidays not applied")


def prepare(frame, holidays=()):
    """Add calendar columns. holidays: iterable of dates from a VERIFIED list only."""
    out = frame[["source_date", "source_hour", "source_value"]].copy()
    out["year"] = out.source_date.dt.year
    out["month"] = out.source_date.dt.month
    out["weekday"] = out.source_date.dt.day_of_week
    out["season"] = out.month.map(SEASONS)
    holiday_dates = set(pd.to_datetime(list(holidays)).normalize())
    out["holiday"] = out.source_date.isin(holiday_dates)
    out["day_type"] = "weekday"
    out.loc[out.weekday >= 5, "day_type"] = "weekend"
    out.loc[out.holiday, "day_type"] = "holiday"
    out["fractional"] = out.source_value % 1 != 0
    return out


def _extreme(group, how):
    row = group.loc[group.source_value.idxmax() if how == "max" else group.source_value.idxmin()]
    return pd.Series({"value": row.source_value, "date": row.source_date.date(), "hour_label": int(row.source_hour)})


def annual(data):
    """Per year: hours, sum, mean, peak and minimum with their labels, load factor,
    and growth rates of the sum and of the mean per hour (leap-year neutral)."""
    grouped = data.groupby("year")
    result = grouped.source_value.agg(hours="size", sum="sum", mean="mean")
    peak = grouped.apply(_extreme, "max", include_groups=False)
    low = grouped.apply(_extreme, "min", include_groups=False)
    result["peak"], result["peak_date"], result["peak_hour_label"] = peak.value, peak.date, peak.hour_label
    result["min"], result["min_date"], result["min_hour_label"] = low.value, low.date, low.hour_label
    result["load_factor"] = result["mean"] / result["peak"]
    calendar_hours = pd.Series([pd.Timestamp(y, 12, 31).day_of_year * 24 for y in result.index], index=result.index)
    result["coverage_pct"] = result["hours"] / calendar_hours * 100
    result["complete"] = result["hours"] == calendar_hours
    # growth only between two complete consecutive years: a partial year (e.g. 2026 to October)
    # is never compared with a full year; use same_period() for that
    both = result["complete"] & result["complete"].shift(1, fill_value=False) & (pd.Series(result.index, index=result.index).diff() == 1)
    for column in ("sum", "mean", "peak"):
        result[f"growth_{column}_pct"] = (result[column].pct_change() * 100).where(both)
    return result


def same_period(data, until=None):
    """Each year over the same calendar window, 1 January to `until` (month, day; default: the
    last observed date). Years that do not cover the window in full are left out. Growth is
    against the previous year in the table (same window)."""
    last = data.source_date.max()
    month, day = until or (last.month, last.day)
    key = data.source_date.dt.month * 100 + data.source_date.dt.day
    part = data[key <= month * 100 + day]
    grouped = part.groupby("year")
    result = grouped.source_value.agg(hours="size", sum="sum", mean="mean", peak="max", min="min")
    expected = pd.Series({y: int(((pd.date_range(f"{y}-01-01", f"{y}-12-31").month * 100
                                   + pd.date_range(f"{y}-01-01", f"{y}-12-31").day) <= month * 100 + day).sum()) * 24
                          for y in result.index})
    result = result[result.hours == expected]
    for column in ("mean", "peak", "min"):
        result[f"growth_{column}_pct"] = result[column].pct_change() * 100
    result.attrs["window"] = f"01-01..{month:02}-{day:02}"
    return result


def monthly(data):
    """Per year and month: sum, mean, peak, minimum and the seasonal index
    (monthly mean / annual mean of the same year)."""
    result = data.groupby(["year", "month"]).source_value.agg(hours="size", sum="sum", mean="mean", peak="max", min="min")
    result["seasonal_index"] = result["mean"] / data.groupby("year").source_value.mean().reindex(
        result.index.get_level_values("year")).to_numpy()
    return result


def seasonality(data):
    """Mean seasonal index per calendar month across years, with spread."""
    index = monthly(data).seasonal_index.unstack("month")
    return pd.DataFrame({"mean": index.mean(), "min": index.min(), "max": index.max(), "years": index.count()})


def weekly_profile(data):
    """Mean by weekday (rows Mon..Sun) and hour label (columns 1..24)."""
    table = data.pivot_table(index="weekday", columns="source_hour", values="source_value", aggfunc="mean")
    table.index = [WEEKDAYS[i] for i in table.index]
    return table


def hourly_profile(data, by="season"):
    """Mean by hour label for each season (or month, year)."""
    return data.pivot_table(index="source_hour", columns=by, values="source_value", aggfunc="mean")


def day_types(data):
    """Mean by hour label for each day type, and weekend/weekday ratio."""
    table = data.pivot_table(index="source_hour", columns="day_type", values="source_value", aggfunc="mean")
    if {"weekday", "weekend"} <= set(table.columns):
        table["weekend_to_weekday"] = table["weekend"] / table["weekday"]
    return table


def day_types_by_year(data):
    """Daily-mean level per day type and year, and weekend/weekday ratio."""
    table = data.pivot_table(index="year", columns="day_type", values="source_value", aggfunc="mean")
    if {"weekday", "weekend"} <= set(table.columns):
        table["weekend_to_weekday"] = table["weekend"] / table["weekday"]
    return table


def duration_curves(data):
    """Load duration curve per year: values sorted descending, with the share of
    hours (0-100 %) at which each value is equalled or exceeded."""
    curves = {}
    for year, values in data.groupby("year").source_value:
        ordered = values.sort_values(ascending=False, ignore_index=True)
        curves[year] = pd.DataFrame({"exceedance_pct": (ordered.index + 1) / len(ordered) * 100, "value": ordered})
    return curves


def duration_summary(curves, points=(0.1, 1, 5, 10, 50, 90, 99, 100)):
    """Value equalled or exceeded during p % of the hours of each year."""
    rows = {}
    for year, curve in curves.items():
        rows[year] = {f"P{p:g}": curve.value.iloc[max(int(len(curve) * p / 100 + 0.5) - 1, 0)] for p in points}
    return pd.DataFrame(rows).T


def precision_profile(data):
    """Count of integer and fractional source values per year and month: shows
    where stored precision changes (see docs/Source-Discovery.md, Q6)."""
    return data.groupby(["year", "month"]).fractional.agg(hours="size", fractional="sum")


def daily(data):
    """One row per date: hours, sum, mean, peak and minimum with their hour labels."""
    grouped = data.groupby("source_date")
    table = grouped.source_value.agg(hours="size", sum="sum", mean="mean", peak="max", minimum="min")
    table["peak_hour_label"] = data.loc[grouped.source_value.idxmax(), "source_hour"].to_numpy()
    table["min_hour_label"] = data.loc[grouped.source_value.idxmin(), "source_hour"].to_numpy()
    first = grouped.first()
    for column in ("year", "month", "weekday", "season", "day_type"):
        table[column] = first[column]
    return table


def peak_timing(days, column="peak_hour_label"):
    """How often the daily peak (or minimum) falls on each hour label, by month.
    Ties take the first hour label in the day. Label h = the hour starting (h-1):00 (owner rule)."""
    return days.pivot_table(index="month", columns=column, values="sum", aggfunc="size", fill_value=0)


def unusual_days(days, weeks=4, threshold=3.5):
    """Days whose mean departs from the same weekday in the surrounding +/- `weeks` weeks.

    Robust score: (mean - median of the neighbours) / (1.4826 * their MAD). Neighbours are
    the same weekday only, the day itself excluded. |score| >= threshold is listed for
    review; no cause is assumed (event, substitution, holiday, data issue)."""
    means = days["mean"]
    rows = []
    for day, value in means.items():
        neighbours = [means.get(day + pd.Timedelta(weeks=k)) for k in range(-weeks, weeks + 1) if k]
        neighbours = pd.Series([v for v in neighbours if v is not None and pd.notna(v)])
        if len(neighbours) < weeks:
            continue
        median = neighbours.median()
        mad = (neighbours - median).abs().median()
        if mad == 0:
            continue
        score = (value - median) / (1.4826 * mad)
        if abs(score) >= threshold:
            rows.append({"date": day.date(), "weekday": WEEKDAYS[day.day_of_week], "mean": value,
                         "neighbour_median": median, "ratio": value / median, "robust_score": score,
                         "neighbours": len(neighbours)})
    return pd.DataFrame(rows, columns=["date", "weekday", "mean", "neighbour_median", "ratio", "robust_score",
                                       "neighbours"]).set_index("date")


def monthly_yoy(data):
    """Same month across years: mean per hour and its change against the same month of the
    previous year (%). Mean per hour, so month length and leap years do not bias it."""
    mean = data.groupby(["year", "month"]).source_value.mean().unstack("month")
    change = mean.pct_change(fill_method=None) * 100
    return pd.concat({"mean": mean, "change_pct": change}, axis=1)


def cagr(annual_table, column="mean"):
    """Compound annual growth rate (%) of a column between the first and last full year."""
    table = annual_table[annual_table["complete"]] if "complete" in annual_table else annual_table
    series = table[column].dropna()
    if len(series) < 2 or series.iloc[0] <= 0:
        return None
    years = series.index[-1] - series.index[0]
    return ((series.iloc[-1] / series.iloc[0]) ** (1 / years) - 1) * 100


def compare_periods(data, first, second):
    """Compare two periods, each a year (2024) or a (year, month) pair: hours, sum, mean,
    peak and minimum, with the absolute and relative difference second - first."""
    def pick(period):
        if isinstance(period, tuple):
            return data[(data.year == period[0]) & (data.month == period[1])]
        return data[data.year == period]
    rows = {}
    for name, period in (("first", first), ("second", second)):
        values = pick(period).source_value
        if values.empty:
            raise ValueError(f"No data for {period}")
        rows[name] = {"hours": len(values), "sum": values.sum(), "mean": values.mean(),
                      "peak": values.max(), "min": values.min()}
    table = pd.DataFrame(rows)
    table["difference"] = table["second"] - table["first"]
    table["difference_pct"] = table["difference"] / table["first"] * 100
    return table


def holiday_impact(days, holidays, weeks=4):
    """For each listed holiday in the data: daily mean against the median of the same weekday
    in the surrounding +/- `weeks` weeks (holidays excluded from the neighbours)."""
    holiday_set = set(pd.to_datetime(list(holidays)).normalize())
    means = days["mean"]
    rows = []
    for day in sorted(holiday_set):
        if day not in means.index:
            continue
        neighbours = [means.get(day + pd.Timedelta(weeks=k)) for k in range(-weeks, weeks + 1) if k]
        neighbours = [v for k, v in zip([k for k in range(-weeks, weeks + 1) if k], neighbours)
                      if v is not None and day + pd.Timedelta(weeks=k) not in holiday_set]
        if not neighbours:
            continue
        median = pd.Series(neighbours).median()
        rows.append({"date": day.date(), "weekday": WEEKDAYS[day.day_of_week], "mean": means[day],
                     "neighbour_median": median, "ratio": means[day] / median})
    return pd.DataFrame(rows, columns=["date", "weekday", "mean", "neighbour_median", "ratio"]).set_index("date")


def hourly_anomalies(data, days=7, threshold=6.0):
    """Hours far from the same hour label on the surrounding +/- `days` days.

    Robust score: (value - median of neighbours) / (1.4826 * MAD), the hour itself excluded.
    Listed for review only: no cause is assumed and nothing is removed or corrected."""
    table = data.pivot_table(index="source_date", columns="source_hour", values="source_value")
    rows = []
    for hour in table.columns:
        series = table[hour]
        shifted = pd.concat([series.shift(k) for k in range(-days, days + 1) if k], axis=1)
        median = shifted.median(axis=1)
        mad = shifted.sub(median, axis=0).abs().median(axis=1)
        score = (series - median) / (1.4826 * mad)
        hits = score[(score.abs() >= threshold) & (mad > 0) & (shifted.count(axis=1) >= days)]
        for day, value in hits.items():
            rows.append({"date": day.date(), "hour_label": int(hour), "value": series[day],
                         "neighbour_median": median[day], "robust_score": value})
    return pd.DataFrame(rows, columns=["date", "hour_label", "value", "neighbour_median", "robust_score"]
                        ).sort_values(["date", "hour_label"]).reset_index(drop=True)


def flat_runs(data, min_hours=3):
    """Runs of at least `min_hours` consecutive hours with exactly the same stored value
    (in date and hour-label order): possible substitution or frozen telemetry, for review."""
    ordered = data.sort_values(["source_date", "source_hour"]).reset_index(drop=True)
    change = ordered.source_value.ne(ordered.source_value.shift())
    run_id = change.cumsum()
    rows = []
    for _, run in ordered.groupby(run_id):
        if len(run) >= min_hours:
            first, last = run.iloc[0], run.iloc[-1]
            rows.append({"start_date": first.source_date.date(), "start_hour_label": int(first.source_hour),
                         "end_date": last.source_date.date(), "end_hour_label": int(last.source_hour),
                         "hours": len(run), "value": first.source_value})
    return pd.DataFrame(rows, columns=["start_date", "start_hour_label", "end_date", "end_hour_label", "hours", "value"])


def build(archive, out, holidays=()):
    data = prepare(load(archive), holidays)
    out = Path(out)
    out.mkdir(parents=True, exist_ok=True)
    curves = duration_curves(data)
    tables = {
        "annual": annual(data), "monthly": monthly(data), "seasonality": seasonality(data),
        "weekly_profile": weekly_profile(data), "hourly_profile_season": hourly_profile(data, "season"),
        "hourly_profile_month": hourly_profile(data, "month"), "day_types": day_types(data),
        "day_types_by_year": day_types_by_year(data), "duration_summary": duration_summary(curves),
        "precision_profile": precision_profile(data),
    }
    days = daily(data)
    tables.update({"peak_timing": peak_timing(days), "minimum_timing": peak_timing(days, "min_hour_label"),
                   "unusual_days": unusual_days(days), "monthly_yoy": monthly_yoy(data),
                   "hourly_anomalies": hourly_anomalies(data), "flat_runs": flat_runs(data)})
    if holidays:
        tables["holiday_impact"] = holiday_impact(days, holidays)
    status = STATUS if not holidays else STATUS.replace("public holidays not applied",
                                                        f"public holidays from {SOURCE}")
    for name, table in tables.items():
        with open(out / f"{name}.csv", "w", newline="") as handle:
            handle.write(f"# {status}\n")
            table.to_csv(handle)
    pd.concat({year: c.set_index("exceedance_pct").value for year, c in curves.items()}, axis=1).to_csv(out / "duration_curves.csv")
    try:
        from src.analytics_report import write_report
    except ImportError:  # plotly is optional for the tables
        print("plotly not installed: report.html skipped")
        return tables
    write_report(data, tables, curves, out / "report.html", status)
    return tables


def main(argv=None):
    parser = argparse.ArgumentParser(description="Historical demand analytics (experimental)")
    parser.add_argument("--archive", type=Path, default=ROOT / "data/processed/demand.csv")
    parser.add_argument("--out", type=Path, default=ROOT / "data/analytics")
    parser.add_argument("--holidays", choices=["none", "bundled"], default="none",
                        help="bundled: apply the owner-confirmed list in src/calendar_ge.py")
    args = parser.parse_args(argv)
    tables = build(args.archive, args.out, holiday_dates() if args.holidays == "bundled" else ())
    label = f"public holidays from {SOURCE}" if args.holidays == "bundled" else "public holidays not applied"
    print(f"Wrote {len(tables)} tables to {args.out}. {STATUS.replace('public holidays not applied', label)}.")


if __name__ == "__main__":
    main()


def identical_days(frame):
    """Groups of complete days whose 24 hourly source values are exactly identical (a possible
    copied profile). For review only: values are never changed. Columns: profile, dates, days."""
    full = frame[frame.groupby("source_date").source_hour.transform("size") == 24]
    if full.empty:
        return pd.DataFrame(columns=["profile", "dates", "days"])
    keyed = full.sort_values(["source_date", "source_hour"]).groupby("source_date").source_value.agg(lambda s: tuple(s.tolist()))
    groups = [sorted(d.date().isoformat() for d in dates) for dates in keyed.groupby(keyed).groups.values() if len(dates) > 1]
    groups.sort()
    return pd.DataFrame({"profile": range(1, len(groups) + 1), "dates": [", ".join(g) for g in groups],
                         "days": [len(g) for g in groups]})
