"""
Tests for the OHLCV Extractor module.
"""

import os
import sys
import unittest
from datetime import datetime, timezone

sys.path.insert(0, os.path.abspath(os.path.join(os.path.dirname(__file__), "..", "..")))

from jingscraper.ohlcv_extractor import OHLCVExtractor, get_ohlcv_json


class TestOHLCVExtractor(unittest.TestCase):

    def _skip_if_unavailable(self, result):
        if result["success"]:
            return
        error = (result.get("metadata") or {}).get("error") or ""
        self.skipTest(f"Historical OHLCV unavailable: {error}")

    def test_single_symbol_daily(self):
        """Test fetching daily data for a single symbol."""
        result = get_ohlcv_json(
            symbol="ICEENDEX:ECFZ2026",
            timeframe="1D",
            bars_count=5,
            debug=False,
        )
        self._skip_if_unavailable(result)
        self.assertTrue(result["success"])
        self.assertEqual(result["bars_received"], 5)
        self.assertEqual(result["timeframe"], "1D")
        self.assertTrue(len(result["data"]) > 0)
        print(result)

    def test_intraday_timeframe_conversion(self):
        """Test that intraday timeframes are converted and work correctly."""
        result = get_ohlcv_json(
            symbol="ICEENDEX:ECFZ2026",
            timeframe="1h",
            bars_count=3,
            debug=False,
        )
        self._skip_if_unavailable(result)
        self.assertTrue(result["success"])
        self.assertEqual(result["bars_received"], 3)
        self.assertEqual(result["timeframe"], "1h")
        print(result)

    def test_class_instantiation(self):
        """Test direct class instantiation."""
        extractor = OHLCVExtractor(debug_mode=False)
        self.assertIsInstance(extractor, OHLCVExtractor)
        self.assertIn("wss://data.tradingview.com", extractor.ws_url)

    def test_cookie_auth_values_are_parsed_without_exposing_other_cookies(self):
        raw = "analytics=ignored; sessionid=session-value; sessionid_sign=signed=value"
        header = OHLCVExtractor._session_cookie_header(raw)

        self.assertEqual(
            header, "sessionid=session-value; sessionid_sign=signed=value"
        )
        self.assertNotIn("analytics", header)

    def test_open_interest_is_merged_by_utc_date(self):
        timestamp = int(datetime(2024, 1, 2, 7, tzinfo=timezone.utc).timestamp())
        price_result = {
            "data": [{"timestamp": timestamp, "close": 75.96}],
            "metadata": {},
        }
        oi_result = {
            "success": True,
            "symbol": "ICEENDEX:ECFZ2024_OI",
            "bars_received": 1,
            "data": [{"timestamp": timestamp, "close": 246427}],
            "metadata": {"error": None},
        }

        OHLCVExtractor._merge_open_interest_result(price_result, oi_result)

        self.assertEqual(price_result["data"][0]["oi"], 246427)
        self.assertEqual(
            price_result["metadata"]["open_interest"]["bars_matched"], 1
        )

    def test_open_interest_failure_keeps_price_bars(self):
        price_result = {"data": [{"timestamp": 1, "close": 75.96}], "metadata": {}}
        oi_result = {
            "success": False,
            "symbol": "ICEENDEX:ECFZ2024_OI",
            "bars_received": 0,
            "data": [],
            "metadata": {"error": "unavailable"},
        }

        OHLCVExtractor._merge_open_interest_result(price_result, oi_result)

        self.assertIsNone(price_result["data"][0]["oi"])
        self.assertEqual(
            price_result["metadata"]["open_interest"]["error"], "unavailable"
        )

    def test_zero_open_interest_is_treated_as_missing(self):
        price_result = {"data": [{"timestamp": 1, "close": 75.96}], "metadata": {}}
        oi_result = {
            "success": True,
            "symbol": "ICEENDEX:ECFZ2024_OI",
            "bars_received": 1,
            "data": [{"timestamp": 1, "close": 0.0}],
            "metadata": {"error": None},
        }

        OHLCVExtractor._merge_open_interest_result(price_result, oi_result)

        self.assertIsNone(price_result["data"][0]["oi"])
        self.assertEqual(
            price_result["metadata"]["open_interest"]["bars_matched"], 0
        )


if __name__ == "__main__":
    unittest.main()
