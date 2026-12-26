"""Hourly Open-Meteo snapshots (non-commercial use, CC BY 4.0). Each snapshot keeps its receipt time,
so a model may use only the forecast vintage received before its issue. Owner decision 2026-12-26:
snapshots may become model inputs; shortwave radiation is collected for a later, separately flagged
rooftop-solar estimate. No model uses them yet."""
from datetime import datetime, timezone, timedelta
from hashlib import sha256
import json
from math import isfinite
from urllib.parse import urlencode
from urllib.request import urlopen

from src.weather.openmeteo import REGIONS, TZ, VARIABLES
from src.live import TBILISI

CITIES = ("tbilisi", "kutaisi", "batumi")
LIVE_VARIABLES = VARIABLES + ("shortwave_radiation",)
UNITS = {"temperature_2m": ("°C", -100, 75), "relative_humidity_2m": ("%", 0, 100),
         "shortwave_radiation": ("W/m²", 0, 1500)}
URL = "https://api.open-meteo.com/v1/forecast?" + urlencode({
    "latitude": ",".join(str(REGIONS[c][2]) for c in CITIES),
    "longitude": ",".join(str(REGIONS[c][3]) for c in CITIES),
    "hourly": ",".join(LIVE_VARIABLES), "timezone": TZ, "forecast_days": 7,
}, safe=",")


def validate(data, day):
    if not isinstance(data, list) or len(data) != len(CITIES):
        raise ValueError("Missing location")
    origin = datetime.fromisoformat(day)
    times = [(origin + timedelta(hours=i)).isoformat(timespec="minutes") for i in range(168)]
    for city, row in zip(CITIES, data):
        _, _, lat, lon = REGIONS[city]
        if not (abs(row["latitude"] - lat) < .25 and abs(row["longitude"] - lon) < .25):
            raise ValueError("Wrong city")
        if row["utc_offset_seconds"] != 14400 or row["hourly"]["time"] != times:
            raise ValueError("Unexpected local grid")
        for key in LIVE_VARIABLES:
            unit, low, high = UNITS[key]
            values = row["hourly"][key]
            if row["hourly_units"][key] != unit or len(values) != len(times) or not all(
                type(v) in (float, int) and isfinite(v) and low <= v <= high for v in values
            ):
                raise ValueError("Incomplete or invalid weather data")


def fetch():
    with urlopen(URL, timeout=15) as response:
        data = json.load(response)
    now = datetime.now(timezone.utc)
    validate(data, now.astimezone(TBILISI).date().isoformat())
    return {"source": URL, "fetched_utc": now.isoformat(), "data": data}


def collect(conn):
    """Failed fetch leaves all prior snapshots untouched. Don't log connection details."""
    try:
        raw = json.dumps(fetch(), sort_keys=True, separators=(",", ":"), allow_nan=False)
        digest = sha256(raw.encode()).hexdigest()
        with conn.transaction():
            conn.execute("INSERT INTO demandcast.weather_snapshots(digest,payload) VALUES (%s,%s::jsonb)"
                         " ON CONFLICT DO NOTHING", (digest, raw))
        return digest
    except Exception as exc:
        print("Weather unavailable:", type(exc).__name__)
        return None


def render(conn, ka):
    import plotly.graph_objects as go
    import streamlit as st
    from src.dashboard.theme import T, chart, style

    st.markdown("#### " + T(ka, "ამინდის საათობრივი პროგნოზი", "Hourly weather forecast"))
    st.caption("[Open-Meteo](https://open-meteo.com/) · [CC BY 4.0](https://creativecommons.org/licenses/by/4.0/) · "
               + T(ka, "თბილისის დრო (UTC+4)", "Tbilisi time (UTC+4)"))
    try:
        stamp, payload = conn.execute(
            "SELECT received_utc,payload FROM demandcast.weather_snapshots ORDER BY received_utc DESC LIMIT 1"
        ).fetchone()
        data = payload["data"]
        start = datetime.fromisoformat(payload["fetched_utc"]).astimezone(TBILISI)
        validate(data, start.date().isoformat())
    except Exception:
        st.info(T(ka, "ამინდის პროგნოზი მიუწვდომელია.", "Weather forecast unavailable."))
        return
    now = datetime.now(TBILISI)
    st.caption(T(ka, "ბაზაში მიღებულია ", "Stored ") + stamp.astimezone(TBILISI).strftime("%Y-%m-%d %H:%M") +
               T(ka, " · მოდელები ამ მონაცემებს ჯერ არ იყენებენ.", " · Not used by the current demand models."))
    start_index = next((i for i, t in enumerate(data[0]["hourly"]["time"])
                        if datetime.fromisoformat(t).replace(tzinfo=TBILISI) > now), None)
    if start_index is None:
        st.warning(T(ka, "ბოლო პროგნოზის პერიოდი დასრულდა.", "The latest forecast has expired."))
        return
    if now - start > timedelta(hours=3):
        st.warning(T(ka, "ბოლო განახლებიდან 3 საათზე მეტი გავიდა.", "Last update over 3 hours ago."))
    labels = [T(ka, "ტემპერატურა (°C)", "Temperature (°C)"),
              T(ka, "ფარდობითი ტენიანობა (%)", "Relative humidity (%)")]
    choice = st.radio(T(ka, "მაჩვენებელი", "Variable"), labels, horizontal=True, key="wx_hour")
    field = VARIABLES[labels.index(choice)]
    fig = go.Figure()
    for city, row in zip(CITIES, data):
        hourly = row["hourly"]
        fig.add_scatter(x=hourly["time"][start_index:], y=hourly[field][start_index:],
                        name=REGIONS[city][1 if ka else 0], mode="lines")
    fig.update_yaxes(title_text=choice)
    fig.update_layout(hovermode="x unified")
    chart(style(fig, None, 370), "weather_latest")
