import unittest
from datetime import date
from unittest.mock import patch
from mitra import alpha_data

class HistoricalTests(unittest.TestCase):
    def test_cutoff_and_invalid_values(self):
        payload = {"Time Series (Daily)": {
            "2026-11-29": {"4. close": "999"},
            "2026-10-31": {"4. close": "110"},
            "2026-10-30": {"4. close": "100"},
            "2026-10-29": {"4. close": "NaN"},
        }}
        self.assertEqual(alpha_data.parse_daily(payload, date(2026,11,30)), [
            {"date":"2026-10-30","close":100.0},
            {"date":"2026-10-31","close":110.0}])
    def test_quota_response(self):
        with self.assertRaises(ValueError):
            alpha_data.parse_daily({"Note":"Quota exceeded"})
    def test_permission_gate(self):
        with patch.dict("os.environ", {"MITRA_HISTORICAL_DISPLAY_ALLOWED":"0"}):
            with self.assertRaises(PermissionError):
                alpha_data.daily("IBM")
    def test_unsupported_symbol(self):
        with self.assertRaises(ValueError):
            alpha_data.daily("UNKNOWN")
if __name__ == "__main__":
    unittest.main()
