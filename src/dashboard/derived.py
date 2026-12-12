"""Cached analytic tables for the dashboard, keyed by the archive's SHA-256.

Everything is computed from the validated archive with src/analytics.py; nothing is
rounded except for display. Public holidays are not applied unless the user switches
on the UNVERIFIED bundled list.
"""
import pandas as pd
import streamlit as st

from src import analytics
from src.calendar_ge import holiday_dates


def _session_cached(name, compute, sha256, *args):
    """Owner uploads stay in their own session: their derived tables go to session_state,
    never to st.cache_data (which every session shares)."""
    store = st.session_state.setdefault("_derived_upload", {})
    key = (name, sha256, *args)
    if key not in store:
        store.clear()  # one upload at a time
        store[key] = compute()
    return store[key]


def tables(sha256, frame, use_holidays=False, origin=None):
    if origin == "upload":
        return _session_cached("tables", lambda: compute_tables(frame, use_holidays), sha256, use_holidays)
    return _tables(sha256, frame, use_holidays)


def quality(sha256, frame, origin=None):
    if origin == "upload":
        return _session_cached("quality", lambda: compute_quality(frame), sha256)
    return _quality(sha256, frame)


@st.cache_data(show_spinner=False, max_entries=4)
def _tables(sha256, _frame, use_holidays=False):
    return compute_tables(_frame, use_holidays)


def compute_tables(_frame, use_holidays=False):
    years = sorted(_frame.source_date.dt.year.unique())
    holidays = holiday_dates(years) if use_holidays else ()
    data = analytics.prepare(_frame, holidays)
    days = analytics.daily(data)
    curves = analytics.duration_curves(data)
    out = {
        "data": data, "days": days, "annual": analytics.annual(data), "monthly": analytics.monthly(data),
        "seasonality": analytics.seasonality(data), "weekly_profile": analytics.weekly_profile(data),
        "profile_season": analytics.hourly_profile(data, "season"), "profile_month": analytics.hourly_profile(data, "month"),
        "profile_year": analytics.hourly_profile(data, "year"), "day_types": analytics.day_types(data),
        "day_types_by_year": analytics.day_types_by_year(data), "curves": curves,
        "duration_summary": analytics.duration_summary(curves), "peak_timing": analytics.peak_timing(days),
        "min_timing": analytics.peak_timing(days, "min_hour_label"), "monthly_yoy": analytics.monthly_yoy(data),
        "unusual_days": analytics.unusual_days(days), "precision": analytics.precision_profile(data),
    }
    out["cagr_mean"] = analytics.cagr(out["annual"], "mean")
    if holidays:
        out["holiday_impact"] = analytics.holiday_impact(days, holidays)
    return out


@st.cache_data(show_spinner=False, max_entries=4)
def _quality(sha256, _frame):
    return compute_quality(_frame)


def compute_quality(_frame):
    """Completeness and plausibility checks. Flags are for review: nothing is removed."""
    frame = _frame
    first, last = frame.source_date.min(), frame.source_date.max()
    calendar = pd.date_range(first, last, freq="D")
    expected = pd.MultiIndex.from_product([calendar, range(1, 25)], names=["source_date", "source_hour"])
    keys = pd.MultiIndex.from_frame(frame[["source_date", "source_hour"]])
    duplicated = keys.duplicated(keep=False)
    missing = expected.difference(keys)
    by_year = pd.DataFrame({
        "expected_hours": pd.Series(expected.get_level_values(0).year).value_counts().sort_index(),
        "observed_hours": frame.source_date.dt.year.value_counts().sort_index(),
    }).fillna(0).astype(int).rename_axis("year")
    by_year["missing_hours"] = pd.Series(missing.get_level_values(0).year).value_counts().reindex(by_year.index, fill_value=0)
    by_year["completeness_pct"] = (by_year.expected_hours - by_year.missing_hours) / by_year.expected_hours * 100
    month_counts = frame.groupby([frame.source_date.dt.year.rename("year"), frame.source_date.dt.month.rename("month")]).size()
    month_expected = pd.Series(1, index=calendar).groupby([calendar.year.rename("year"), calendar.month.rename("month")]).size() * 24
    completeness_month = (month_counts.reindex(month_expected.index, fill_value=0) / month_expected * 100).unstack("month")
    data = analytics.prepare(frame)
    return {
        "first": first, "last": last, "rows": len(frame), "expected": len(expected), "missing": len(missing),
        "duplicates": int(duplicated.sum()), "bad_hour_labels": int((~frame.source_hour.between(1, 24)).sum()),
        "non_positive": int((frame.source_value <= 0).sum()), "by_year": by_year,
        "completeness_month": completeness_month, "missing_list": missing.to_frame(index=False).head(500),
        "flat_runs": analytics.flat_runs(data), "identical_days": analytics.identical_days(frame), "hourly_anomalies": analytics.hourly_anomalies(data),
        "fractional_share": float(data.fractional.mean() * 100), "workbooks": frame.workbook_sha256.nunique(),
    }
