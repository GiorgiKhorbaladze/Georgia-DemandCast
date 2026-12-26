import hashlib
import json
import unittest
from datetime import datetime, timedelta, timezone
from unittest.mock import MagicMock, patch

from src import weather_live as wx


class Snapshots(unittest.TestCase):
    def setUp(self):
        self.origin = datetime.now(wx.TBILISI).replace(hour=0, minute=0, second=0, microsecond=0)
        self.day = self.origin.date().isoformat()
        self.rows = []
        for city in wx.CITIES:
            _, _, lat, lon = wx.REGIONS[city]
            times = [(self.origin.replace(tzinfo=None) + timedelta(hours=i)).isoformat(timespec="minutes")
                     for i in range(168)]
            self.rows.append(dict(latitude=lat, longitude=lon, utc_offset_seconds=14400,
                                  hourly_units={"temperature_2m": "°C", "relative_humidity_2m": "%",
                                                "shortwave_radiation": "W/m²"},
                                  hourly={"time": times, "temperature_2m": [10.] * 168,
                                          "relative_humidity_2m": [50] * 168,
                                          "shortwave_radiation": [0.] * 168}))

    def test_grid_and_units(self):
        wx.validate(self.rows, self.day)
        for rows in (self.rows[::-1], self.rows[:-1], [dict(self.rows[0], utc_offset_seconds=0)] + self.rows[1:]):
            with self.assertRaises(ValueError):
                wx.validate(rows, self.day)
        for key, value in (("time", self.day), ("temperature_2m", None), ("relative_humidity_2m", 101),
                           ("shortwave_radiation", -1.0)):
            old = self.rows[0]["hourly"][key][0]
            self.rows[0]["hourly"][key][0] = value
            with self.assertRaises(ValueError):
                wx.validate(self.rows, self.day)
            self.rows[0]["hourly"][key][0] = old

    def test_receipt_and_failure(self):
        conn = MagicMock()
        with patch.object(wx, "urlopen") as opener:
            opener.return_value.__enter__.return_value.read.return_value = json.dumps(self.rows)
            digest = wx.collect(conn)
            saved, raw = conn.execute.call_args.args[1]
            self.assertEqual(digest, saved)
            self.assertEqual(digest, hashlib.sha256(raw.encode()).hexdigest())
            self.assertEqual(json.loads(raw)["source"], wx.URL)
            opener.side_effect = TimeoutError
            self.assertIsNone(wx.collect(conn))
            conn.execute.assert_called_once()

    def test_render(self):
        conn = MagicMock()
        stamp = datetime.now(timezone.utc)
        conn.execute.return_value.fetchone.return_value = stamp, dict(data=self.rows, fetched_utc=stamp.isoformat())
        with patch("src.dashboard.theme.chart") as chart, patch("streamlit.markdown"), patch("streamlit.caption"), \
                patch("streamlit.radio", return_value="Temperature (°C)"):
            wx.render(conn, False)
            self.assertEqual(len(chart.call_args.args[0].data), 3)
