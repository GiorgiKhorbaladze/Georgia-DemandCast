"""Historical day-ahead comparisons for the published archive."""
from io import BytesIO

import plotly.graph_objects as go
import streamlit as st
import pandas as pd

from src import comparison
from src.dashboard.theme import T, chart, style, TEAL, AMBER

NAMES = {"weekly_naive": "Seasonal Naive", "moving_average": "Moving Average",
         "ridge": "Ridge", "extra_trees": "Extra Trees", "hist_gbm": "Histogram GBM",
         "ensemble": "Weighted Ensemble"}


def render(ctx, key):
    ka = ctx.ka
    st.markdown("#### " + T(ka, "მოდელების რეიტინგი · ისტორიული ტესტი", "Model leaderboard · historical backtest"))
    st.caption(T(ka, "სამიზნე დღის 24 საათი შეფასებულია ორი დღით ადრე დასრულებული დღის ჩათვლით არსებული მონაცემებით. ეს შედეგები წინასწარ გაცემულ პროგნოზებს არ ასახავს.",
                 "Each target day uses observations through the end of D−2. Retrospective estimates only. No record of prior issuance."))
    try:
        frame = comparison.load()
    except (ValueError, OSError):
        st.error(T(ka, "შედეგების გადამოწმება ვერ მოხერხდა.", "Results could not be verified."))
        return
    days = st.radio(T(ka, "პერიოდი (დღე)", "Window (days)"), [7, 30, 90, 365], index=1,
                    horizontal=True, key=key+"_window")
    rank = comparison.leaderboard(frame, days)
    window = frame.sort_values(["date", "hour"]).tail(24 * days)
    first, last = window.date.min().date(), window.date.max().date()
    names = rank.Model.tolist()
    title = T(ka, "ყველაზე დაბალი MAE", "Lowest MAE")
    st.markdown(f"**{title} · {NAMES[names[0]]}** · {rank.MAE.iloc[0]:.2f}" + T(ka, " (ერთეული დაუდასტურებელია)", " (unit unconfirmed)"))
    st.caption(f"{first} - {last} · {len(window):,} " + T(ka, "საერთო საათი", "common hours"))
    if key == "mo":
        display = rank.replace({"Model": NAMES})
        st.dataframe(display.round(2), hide_index=True)
        st.caption(T(ka, "MAE, RMSE, Bias და პიკის ცდომილება მოცემულია წყაროს ერთეულში (დაუდასტურებელია), პიკის დროის ცდომილება საათებში, დანარჩენი მაჩვენებლები პროცენტებში. დადებითი Bias გადაჭარბებულ შეფასებას ნიშნავს.",
                     "MAE, RMSE, bias and peak error in source units (unconfirmed), peak timing in hours, other metrics in %. Positive bias indicates overprediction."))
    chosen = st.multiselect(T(ka, "შეადარე მოდელები", "Compare models"), names, default=names[:2],
                            format_func=NAMES.get, key=f"{key}_{days}_models")
    day = st.date_input(T(ka, "სამიზნე დღე", "Target date"), value=last, min_value=first,
                        max_value=last, key=f"{key}_{days}_date")
    rows = window[window.date.dt.date == day]
    fig = go.Figure()
    for i, col in enumerate(["actual", *chosen]):
        fig.add_scatter(x=rows.hour, y=rows[col], name=NAMES.get(col, T(ka, "ფაქტი", "Actual")),
                        mode="lines+markers", line=dict(width=3 if i == 0 else 2, color=([TEAL, AMBER, "#85A7FF", "#ED82BE", "#B496FA", "#92CF84", "#E67669"])[i]))
    fig.update_xaxes(dtick=2, title_text=T(ka, "საათის ნიშნული", "Hour label"))
    fig.update_yaxes(title_text=T(ka, "ერთეული დაუდასტურებელია", "Unit unconfirmed"))
    fig.update_layout(hovermode="x unified")
    chart(style(fig, None, 440), key+"_history_compare")
    buf = BytesIO()
    with pd.ExcelWriter(buf, engine="openpyxl") as writer:
        rank.to_excel(writer, sheet_name="Historical ranking", index=False)
        window[["date", "hour", "actual", *chosen]].to_excel(writer, sheet_name="Backtest", index=False)
    st.download_button(T(ka, "შედეგები Excel-ში", "Download Excel"), buf.getvalue(),
                       file_name=f"DemandCast-backtest-{days}d-{last}.xlsx", key=key+"_xlsx")
