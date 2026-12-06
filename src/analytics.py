"""Historical demand analytics on the validated hourly archive (experimental).

Methodological status, repeated in every output:
- UNIT UNCONFIRMED: values are summed and averaged exactly as stored; no unit is
  assigned. "Sum" is the sum of hourly source values, not a confirmed energy total.
- HOUR LABELS 1-24 are source labels; the interval convention is UNCONFIRMED, so
  no clock timestamps are built.
- DAY TYPES: weekday = Monday-Friday, weekend = Saturday-Sunday, from the calendar
  only. Public holidays are NOT applied unless a verified list is passed in.
- Values are never rounded here; rounding happens only for display.

Outputs are private derived observations: write them under data/ (ignored by Git).

Usage:
    python -m src.analytics                      # data/processed/demand.csv -> data/analytics/
    python -m src.analytics --archive PATH --out DIR
"""
import argparse
from pathlib import Path

import pandas as pd

from src.archive import load

ROOT = Path(__file__).resolve().parents[1]
SEASONS = {12: "DJF", 1: "DJF", 2: "DJF", 3: "MAM", 4: "MAM", 5: "MAM",
           6: "JJA", 7: "JJA", 8: "JJA", 9: "SON", 10: "SON", 11: "SON"}
WEEKDAYS = ["Mon", "Tue", "Wed", "Thu", "Fri", "Sat", "Sun"]
STATUS = ("UNIT UNCONFIRMED; hour labels 1-24 are source labels (interval convention "
          "UNCONFIRMED); weekend = Sat-Sun; public holidays not applied")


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
    result["growth_sum_pct"] = result["sum"].pct_change() * 100
    result["growth_mean_pct"] = result["mean"].pct_change() * 100
    result["growth_peak_pct"] = result["peak"].pct_change() * 100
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
    Ties take the first hour label in the day. Interval convention UNCONFIRMED."""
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
                   "unusual_days": unusual_days(days)})
    for name, table in tables.items():
        with open(out / f"{name}.csv", "w", newline="") as handle:
            handle.write(f"# {STATUS}\n")
            table.to_csv(handle)
    pd.concat({year: c.set_index("exceedance_pct").value for year, c in curves.items()}, axis=1).to_csv(out / "duration_curves.csv")
    try:
        from src.analytics_report import write_report
    except ImportError:  # plotly is optional for the tables
        print("plotly not installed: report.html skipped")
        return tables
    write_report(data, tables, curves, out / "report.html", STATUS)
    return tables


def main(argv=None):
    parser = argparse.ArgumentParser(description="Historical demand analytics (experimental)")
    parser.add_argument("--archive", type=Path, default=ROOT / "data/processed/demand.csv")
    parser.add_argument("--out", type=Path, default=ROOT / "data/analytics")
    args = parser.parse_args(argv)
    tables = build(args.archive, args.out)
    print(f"Wrote {len(tables)} tables to {args.out}. {STATUS}.")


if __name__ == "__main__":
    main()
