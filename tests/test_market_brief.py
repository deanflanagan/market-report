import unittest
from datetime import date

import market_brief


class MarketBriefTests(unittest.TestCase):
    def test_breadth_percentages_are_reported_in_percentage_points(self):
        self.assertEqual(market_brief.percent_value("43.537"), "43.5%")

    def test_latest_trade_date_ignores_undated_rows(self):
        latest, rows = market_brief.latest_trade_date(
            [
                {"trade_date": "", "symbol": "OLD"},
                {"trade_date": "2026-12-15", "symbol": "SPY"},
                {"trade_date": "2026-12-16", "symbol": "QQQ"},
            ]
        )

        self.assertEqual(latest, date(2026, 12, 16))
        self.assertEqual(rows, [{"trade_date": "2026-12-16", "symbol": "QQQ"}])

    def test_option_summary_uses_mid_only_when_both_sides_are_quoted(self):
        rows = [
            self.option_row("2026-12-16T14:29:00+00:00", "C", bid="1.00", ask="1.20"),
            self.option_row("2026-12-16T14:30:00+00:00", "P", bid="0.80", ask="1.00"),
        ]

        summary = market_brief.option_rows_from_rows(
            rows, date(2026, 12, 16), symbols=("SPY",)
        )

        self.assertEqual(summary[0][5], "$2.00")
        self.assertEqual(summary[0][6], "0.3%")
        self.assertIn("live ATM pair", summary[0][-1])

    def test_option_summary_marks_model_only_premium_as_unquoted(self):
        capture = "2026-12-16T14:30:00+00:00"
        rows = [
            self.option_row(capture, "C", bid="", ask=""),
            self.option_row(capture, "P", bid="", ask=""),
        ]

        summary = market_brief.option_rows_from_rows(
            rows, date(2026, 12, 16), symbols=("SPY",)
        )

        self.assertEqual(summary[0][5], "—")
        self.assertIn("ATM unquoted", summary[0][-1])

    def test_option_summary_does_not_call_delayed_quotes_live(self):
        capture = "2026-12-16T14:30:00+00:00"
        rows = [
            self.option_row(capture, "C", bid="1.00", ask="1.20"),
            self.option_row(capture, "P", bid="0.80", ask="1.00"),
        ]
        for row in rows:
            row["market_data_type"] = "3"

        summary = market_brief.option_rows_from_rows(
            rows, date(2026, 12, 16), symbols=("SPY",)
        )

        self.assertIn("delayed ATM pair", summary[0][-1])

    def test_option_summary_calls_out_missing_chain_for_requested_ticker(self):
        summary = market_brief.option_rows_from_rows(
            [], date(2026, 12, 16), symbols=("NKE",)
        )

        self.assertEqual(summary[0][0], "NKE")
        self.assertEqual(summary[0][-1], "no local chain rows")

    @staticmethod
    def option_row(captured_at, right, bid, ask):
        return {
            "symbol": "SPY",
            "captured_at_utc": captured_at,
            "underlying_price": "600",
            "expiration": "20261218",
            "strike": "600",
            "right": right,
            "bid": bid,
            "ask": ask,
            "model_implied_volatility": "0.25",
            "quote_implied_volatility": "",
            "market_data_type": "1",
        }


if __name__ == "__main__":
    unittest.main()
