from os import environ
from pathlib import Path
import streamlit as st

from src.archive import ArchiveError, load, year_lines
from src.live import status_view

st.set_page_config(page_title="Georgia DemandCast", layout="wide")
ka = st.sidebar.radio("Language / ენა", ["ქართული", "English"]) == "ქართული"
st.title("Georgia DemandCast")
st.caption("ისტორიული საათური არქივი • პირადი სამუშაო ვერსია" if ka else "Historical hourly archive • private working version")
status_view.render(st, environ.get("DEMANDCAST_LIVE_STATUS", Path(__file__).parent / "data/live/status.json"), ka)
source = Path(environ.get("DEMANDCAST_ARCHIVE", Path(__file__).parent / "data/processed/demand.csv"))
if not source.exists():
    st.info("ჯერ გაუშვი python src/ingest.py" if ka else "Run python src/ingest.py first.")
    st.stop()
try:
    frame = load(source)
except ArchiveError as error:
    messages = {
        "empty": ("არქივი ცარიელია: დაკვირვებები არ მოიძებნა. გაუშვი python src/ingest.py", "The archive is empty: no observations found. Run python src/ingest.py"),
        "schema": ("არქივის სტრუქტურა არასწორია. გაუშვი python src/ingest.py", "The archive has an unexpected structure. Run python src/ingest.py"),
    }
    st.error(messages[error.reason][0 if ka else 1])
    st.stop()
years = sorted(frame.source_date.dt.year.unique(), reverse=True)
year = st.sidebar.selectbox("წელი" if ka else "Year", years)
selected = frame[frame.source_date.dt.year == year]
daily = selected.groupby("source_date").source_value.agg(["mean", "min", "max"])
st.metric("საათური ჩანაწერები" if ka else "Hourly observations", f"{len(selected):,}")
st.subheader("დღიური დატვირთვა" if ka else "Daily load")
st.line_chart(daily.rename(columns={"mean":"საშუალო","max":"მაქსიმუმი","min":"მინიმუმი"}) if ka else daily)
day = st.date_input("დღე" if ka else "Day", value=daily.index[-1].date(), min_value=daily.index[0].date(), max_value=daily.index[-1].date())
profile = selected[selected.source_date.dt.date == day].set_index("source_hour")
st.line_chart(profile["source_value"])
st.caption("საათები 1-24 ასახავს წყაროს ნიშნულებს. ერთეული და ინტერვალის საზღვარი დასადასტურებელია." if ka else "Hours 1-24 retain source labels. Unit and interval boundary await confirmation.")
# The archive's own lines for the year, byte for byte: values are not re-formatted.
st.download_button("CSV", year_lines(source, year), file_name=f"demand-{year}.csv", mime="text/csv")
