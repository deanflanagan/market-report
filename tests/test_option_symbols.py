import argparse
import unittest
from datetime import date, timedelta
from types import SimpleNamespace

from src.collectors.option_quote_collector import (
    QuoteCollector,
    new_market_data,
    parse_symbol_list,
    quote_row,
)


class OptionSymbolTests(unittest.TestCase):
    def test_symbol_list_is_normalized_and_deduplicated(self):
        self.assertEqual(parse_symbol_list("nke, FCX, NKE"), ("NKE", "FCX"))

    def test_symbol_list_rejects_empty_or_invalid_values(self):
        for value in (" , ", "NKE;rm"):
            with self.subTest(value=value):
                with self.assertRaises(argparse.ArgumentTypeError):
                    parse_symbol_list(value)

    def test_option_volume_and_open_interest_ticks_are_saved(self):
        client = QuoteCollector.__new__(QuoteCollector)
        client.market_data = {1: new_market_data()}
        client.request_errors = {}
        client.tickSize(1, 27, 500)
        client.tickSize(1, 28, 400)
        client.tickSize(1, 29, 120)
        client.tickSize(1, 30, 80)

        candidate = {
            "symbol": "NKE",
            "underlying": SimpleNamespace(conId=123),
            "spot": 100,
            "underlying_quote": {"market_data_type": 1, "generic": {}},
            "expiration": date.today() + timedelta(days=30),
            "strike": 100,
            "right": "C",
            "trading_class": "NKE",
            "multiplier": "100",
        }
        row = quote_row(client, 1, candidate, "2026-12-18T14:30:00+00:00")

        self.assertEqual(row["call_open_interest"], 500)
        self.assertEqual(row["put_open_interest"], 400)
        self.assertEqual(row["call_volume"], 120)
        self.assertEqual(row["put_volume"], 80)
        self.assertEqual(row["volume"], 120)


if __name__ == "__main__":
    unittest.main()
