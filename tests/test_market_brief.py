import csv
import tempfile
import unittest
from datetime import date, timedelta
from pathlib import Path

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

    def test_breadth_screens_use_latest_date_at_or_before_report_day(self):
        with tempfile.TemporaryDirectory() as directory:
            path = Path(directory) / "breadth_daily_members.csv"
            with path.open("w", newline="", encoding="utf-8") as output:
                writer = csv.DictWriter(
                    output,
                    fieldnames=(
                        "trade_date",
                        "basket",
                        "symbol",
                        "spot",
                        "implied_volatility",
                        "iv_rank_1y",
                        "iv_percentile_1y",
                        "rsi_14",
                    ),
                )
                writer.writeheader()
                rows = []
                last_day = date(2026, 12, 17)
                for symbol in ("AAA", "BBB"):
                    for index in range(252):
                        iv = 0.1 + index / 1000
                        rows.append(
                            {
                                "trade_date": (last_day - timedelta(days=251 - index)).isoformat(),
                                "basket": "breadth",
                                "symbol": symbol,
                                "spot": str(100 + index),
                                "implied_volatility": str(iv if symbol == "AAA" else 0.4 - iv),
                            }
                        )
                rows.append(
                    {
                        "trade_date": "2026-12-19",
                        "basket": "breadth",
                        "symbol": "FUTURE",
                        "spot": "200",
                        "implied_volatility": "0.5",
                    }
                )
                writer.writerows(rows)

            screen_day, screens, iv_coverage, rsi_coverage = market_brief.breadth_screen_rows(
                Path(directory), date(2026, 12, 18)
            )

        self.assertEqual(screen_day, date(2026, 12, 17))
        self.assertEqual(iv_coverage, 2)
        self.assertEqual(rsi_coverage, 2)
        self.assertIn("AAA (100/100)", screens[0][1])
        self.assertNotIn("FUTURE", str(screens))

    def test_data_status_reports_capture_time_and_snapshot_failures(self):
        with tempfile.TemporaryDirectory() as directory:
            path = Path(directory) / "watchlist_daily.csv"
            with path.open("w", newline="", encoding="utf-8") as output:
                writer = csv.DictWriter(
                    output,
                    fieldnames=("trade_date", "captured_at_utc", "symbol", "status"),
                )
                writer.writeheader()
                writer.writerows(
                    (
                        {
                            "trade_date": "2026-12-18",
                            "captured_at_utc": "2026-12-18T14:45:00+00:00",
                            "symbol": "SPY",
                            "status": "ok",
                        },
                        {
                            "trade_date": "2026-12-18",
                            "captured_at_utc": "2026-12-18T14:45:00+00:00",
                            "symbol": "QQQ",
                            "status": "stale",
                        },
                    )
                )

            status = market_brief.data_status(Path(directory), date(2026, 12, 18))

        watchlist_status = next(line for line in status if line.startswith("watchlist_daily.csv"))
        self.assertIn("captured 09:45 ET", watchlist_status)
        self.assertIn("1 ok", watchlist_status)
        self.assertIn("1 stale", watchlist_status)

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

    def test_option_activity_lists_high_volume_contracts_without_claiming_direction(self):
        capture = "2026-12-16T14:30:00+00:00"
        rows = [
            self.option_row(capture, "C", bid="1.00", ask="1.20"),
            self.option_row(capture, "P", bid="0.80", ask="1.00"),
        ]
        rows[0].update(volume="120", open_interest="60", market_data_type="1")
        rows[1].update(volume="300", open_interest="0", market_data_type="3")

        activity = market_brief.option_activity_rows(rows, limit=2)

        self.assertEqual(activity[0][3:7], ["P", "300", "0", "—"])
        self.assertEqual(activity[0][7], "delayed")
        self.assertEqual(activity[1][3:7], ["C", "120", "60", "2.00x"])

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
