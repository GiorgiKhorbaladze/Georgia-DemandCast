"""Public read-only views of experimental issues, separate from historical replay."""
import pandas as pd
import streamlit as st
import plotly.graph_objects as go
import psycopg
from src.dashboard.theme import T, chart, style
from src.live import TBILISI

SQL = """
WITH newest AS (SELECT DISTINCT ON (horizon, model) horizon, model, run_id
    FROM demandcast.issued WHERE position=0 ORDER BY horizon,model,issued_at DESC,run_id)
SELECT i.horizon,i.model,i.model_version,i.issued_at,i.target,i.timing,i.value::float8,i.run_id::text
FROM demandcast.issued i JOIN newest USING(run_id)
ORDER BY i.horizon,i.model,i.position
"""


def connection(dsn):
    return psycopg.connect(dsn, connect_timeout=6)


@st.cache_data(ttl=180, max_entries=2, show_spinner=False)
def read(dsn, scoring=False):
    with connection(dsn) as conn:
        if scoring:
            from src.score_live import score
            return score(conn)
        cur = conn.execute(SQL)
        return pd.DataFrame(cur.fetchall(), columns=[c.name for c in cur.description])


def show(dsn, ka, page):
    def t(a, b):
        return T(ka, a, b)
    try:
        if page == "weather":
            from src.weather_live import render
            with connection(dsn) as conn:
                render(conn, ka)
            return
        df = read(dsn, page == "models")
    except Exception:
        st.warning(t("ბაზასთან დაკავშირება ვერ მოხერხდა.", "Database connection unavailable."))
        return
    if page == "models":
        st.markdown("#### DemandCast · GSE")
        st.caption(t("დღით ადრე გაცემული პროგნოზები. სსე-ის ვერსია მიღებული უნდა იყოს DemandCast-ის გაცემამდე. თითო საათისთვის საჭიროა 20 ჩანაწერი. საათის დასასრულის წესი პირობითია.",
                     "Day-ahead only. GSE must be received by issuance. Each hour requires 20 observations. Hour-ending convention is provisional."))
        if df.empty:
            st.info(t("შესადარებელი საათები ჯერ არ დაგროვილა.", "No matched hours yet."))
        else:
            report = df.groupby(["model","model_version"]).agg(hours=("hour","size"),DemandCast_MAE_MW=("demandcast_ae","mean"),GSE_MAE_MW=("gse_ae","mean"))
            st.dataframe(report.round(2))
            st.download_button("CSV · DemandCast / GSE", df.to_csv(index=False), "matched.csv")
        return
    if df.empty:
        st.info(t("გაცემული პროგნოზები ჯერ არ არის.", "No recorded forecasts yet."))
        return
    latest = df.issued_at.max().astimezone(TBILISI)
    st.caption(t("Supabase · ბოლო საცდელი გაცემა ", "Supabase · latest experimental issue ") + latest.strftime("%Y-%m-%d %H:%M UTC+4"))
    if pd.Timestamp.now(tz=TBILISI) - latest > pd.Timedelta(hours=2):
        st.warning(t("ბოლო გაცემიდან ორ საათზე მეტი გავიდა.", "Latest issue is over two hours old."))
    if page != "forecasts":
        return
    from src.dashboard.pages import HORIZON_NAMES
    h = st.selectbox(t("ჰორიზონტი","Horizon"),list(HORIZON_NAMES),format_func=lambda k:HORIZON_NAMES[k][0 if ka else 1])
    data = df[df.horizon == h]
    if data.empty:
        st.info(t("ამ ჰორიზონტზე გაცემას ველოდებით. დღით ადრე გაცემა თბილისის დროით 08:00-17:00 შუალედშია (ზღვარი D-1 17:00).",
                  "Awaiting issuance. Day-ahead window is 08:00-17:00 Tbilisi time (decision time D-1 17:00)."))
        return
    choices = data.model.unique().tolist()
    picked = st.multiselect(t("საცდელი მოდელები","Experimental models"),choices,default=choices,key="issued_"+h)
    data = data[data.model.isin(picked)]
    if data.empty:
        return
    unit = "MWh" if h=="m12" else "MW"
    st.caption(t("მოდელები იყენებენ მხოლოდ საათობრივ არქივს. მიმდინარე ინტერვალი (nowcast) სიზუსტის შეფასებიდან გამორიცხულია.",
                 "Archive-only models. Current intervals (nowcasts) are excluded from scoring."))
    fig=go.Figure()
    for name, block in data.groupby("model"):
        stamp=block.issued_at.iloc[0].astimezone(TBILISI).strftime("%Y-%m-%d %H:%M")
        vintage=block.model_version.iloc[0].split("/")[1]
        st.caption(f"{name} · {stamp} UTC+4 · "+t("არქივი","Archive")+f" ≤ {vintage}")
        fig.add_scatter(x=block.target,y=block.value,name=name,mode="lines+markers",text=block.timing)
    fig.update_xaxes(type="category",nticks=8)
    fig.update_yaxes(title_text=unit)
    fig.update_layout(hovermode="x unified")
    chart(style(fig,None,400),"issued_plot")
    st.download_button("CSV · "+unit,data.to_csv(index=False),"issued-"+h+".csv")
