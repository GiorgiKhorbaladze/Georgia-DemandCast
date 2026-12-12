"""Synthetic GSE data only. Never make network calls in CI."""
from datetime import datetime, timedelta, timezone
from unittest import TestCase
from unittest.mock import patch

from src.live import gse
from src.live.direct import load_direct, REQUEST_TIMEOUT
from src.live.http import Response

NOW = datetime(2026, 1, 1, 20, 1, tzinfo=timezone.utc)
MIDNIGHT = datetime(2026, 1, 2)


def xml(stamp):
    return (f"<Export Time='{stamp:%d.%m.%Y %H:%M:%S}' Period='03M'/>"
            "<BLOCK_AREA Name='TOTAL CONSUMPTION'><TA B3='' EL='P' IN='MvAvr03m' "
            "VALUE='1350.123456' QUALITY='SUB'/></BLOCK_AREA>").encode()


class Direct(TestCase):
    def test_midnight_partial_slot_and_two_forecasts(self):
        calls = []
        last = MIDNIGHT - timedelta(minutes=3)

        def fake(url, timeout):
            calls.append((url, timeout))
            if url == gse.slot_url(last):
                return Response(url, 200, body=xml(last))
            if 'FORECAST-' in url:
                return Response(url, 200, body=url[-12:-4].encode())
            return Response(url, 404)

        def forecast(body):
            date = datetime.strptime(body.decode(), '%Y%m%d').date()
            return {"target_serial": (date - gse.EXCEL_EPOCH).days,
                    "rows": {"Total Consumption": [1200.] * 24}, "daily": {"Total Consumption": 28800.}}

        with patch.object(gse, 'parse_forecast', forecast):
            live, da = load_direct(http=fake, clock=lambda: NOW)
        self.assertEqual(len(calls), 6)
        self.assertTrue(all(url.startswith(gse.BASE + "/") and t == REQUEST_TIMEOUT for url, t in calls))
        self.assertEqual(live['latest_slot'], '2026-01-01T23:57')
        self.assertEqual(live['latest_value'], 1350.123456)
        self.assertEqual(live['latest_quality'], 'SUB')
        self.assertEqual(live['state'], 'degraded')
        self.assertEqual(live['hours'][0]['slots'], 1)
        self.assertEqual(len(live['hours'][0]['missing_slots']), 19)
        self.assertEqual(live['latest_received_utc'], '2026-01-01T20:01:00Z')
        self.assertEqual(da['state'], 'ok')
        self.assertEqual([d['date'] for d in da['days']], ['2026-01-02', '2026-01-03'])
        self.assertEqual(len(da['provenance']['2026-01-02']['payload_sha256']), 64)

    def test_identity_and_period_rejected(self):
        for body in (xml(MIDNIGHT + timedelta(minutes=3)), xml(MIDNIGHT).replace(b'03M', b'15M')):
            live, da = load_direct(http=lambda url, timeout: Response(url, 200, body=body), clock=lambda: NOW)
            self.assertEqual(live['state'], 'unreadable')
            self.assertNotIn('latest_slot', live)
            self.assertEqual(da['days'], [])

    def test_unavailable_and_unpublished_are_distinct(self):
        def fake(url, timeout):
            if 'FORECAST-' in url:
                raise TimeoutError('hidden detail')
            return Response(url, 404)
        live, da = load_direct(http=fake, clock=lambda: NOW)
        self.assertEqual(live['state'], 'empty')
        self.assertEqual(da['state'], 'unreadable')
        self.assertNotIn('hidden detail', str(da))
