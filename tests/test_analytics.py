import unittest
from datetime import datetime, timedelta, timezone

import analytics


class AnalyticsTests(unittest.TestCase):
    def test_sweep_grouping_ignores_removed_symbols_and_deduplicates_latest_non_null(self):
        start = datetime(2026, 12, 11, 15, 0, tzinfo=timezone.utc)
        raw = [
            self.raw_row(start, bid="1.00", model_implied_volatility="0.20"),
            self.raw_row(
                start + timedelta(seconds=10),
                bid="",
                model_implied_volatility="",
                quote_updated_at_utc=(start + timedelta(seconds=9)).isoformat(),
            ),
            self.raw_row(
                start + timedelta(minutes=4),
                symbol="MOO",
                quote_updated_at_utc=(start + timedelta(minutes=4)).isoformat(),
            ),
        ]
        decorated, skipped = analytics.assign_sweeps(raw, gap_minutes=2)
        deduplicated = analytics.deduplicate_rows(decorated)

        self.assertEqual(skipped, 0)
        self.assertEqual(len(decorated), 2)
        self.assertEqual(len(deduplicated), 1)
        self.assertEqual(deduplicated[0]["bid"], "1.00")
        self.assertEqual(deduplicated[0]["model_implied_volatility"], "0.20")

    def test_sweep_gap_starts_a_new_sweep(self):
        start = datetime(2026, 12, 11, 15, 0, tzinfo=timezone.utc)
        raw = [
            self.raw_row(start),
            self.raw_row(
                start + timedelta(minutes=3),
                quote_updated_at_utc=(start + timedelta(minutes=3)).isoformat(),
            ),
        ]
        decorated, _ = analytics.assign_sweeps(raw, gap_minutes=2)
        self.assertNotEqual(decorated[0]["_sweep_id"], decorated[1]["_sweep_id"])

    def test_skew_metrics_use_model_iv_and_absolute_25_delta(self):
        group = [
            self.contract_row("C", 100, 0.20, 0.50),
            self.contract_row("P", 100, 0.22, -0.50),
            self.contract_row("C", 105, 0.25, 0.25),
            self.contract_row("P", 95, 0.30, -0.25),
        ]
        summary = analytics.summarize_chain(group, tight_spread=2, moderate_spread=5)

        self.assertAlmostEqual(summary["atm_iv_pct"], 21)
        self.assertEqual(summary["atm_strike"], 100)
        self.assertAlmostEqual(summary["put_25d_iv_pct"], 30)
        self.assertAlmostEqual(summary["call_25d_iv_pct"], 25)
        self.assertAlmostEqual(summary["put_skew_pts"], 9)
        self.assertAlmostEqual(summary["call_skew_pts"], 4)
        self.assertAlmostEqual(summary["rr_25d_pts"], -5)
        self.assertEqual(summary["liquidity_flag"], "tight")

    def test_benchmark_and_term_slopes_are_only_attached_to_configured_pairs(self):
        rows = [
            self.summary_row("QQQ", 35, atm=20, put=5),
            self.summary_row("QQQ", 70, atm=24, put=8),
            self.summary_row("SPY", 35, atm=18, put=3),
            self.summary_row("SPY", 70, atm=21, put=4),
            self.summary_row("FCX", 35, atm=30, put=7),
        ]
        analytics.add_benchmark_excess(rows, ("sweep_id", "expiration", "dte"))
        analytics.add_term_slopes(rows, ("sweep_id", "symbol"))

        qqq_35 = next(row for row in rows if row["symbol"] == "QQQ" and row["dte"] == 35)
        fcx_35 = next(row for row in rows if row["symbol"] == "FCX")
        self.assertEqual(qqq_35["excess_put_skew_pts"], 2)
        self.assertEqual(qqq_35["term_slope_atm_iv_pts"], 4)
        self.assertEqual(qqq_35["term_slope_put_skew_pts"], 3)
        self.assertEqual(fcx_35["benchmark_symbol"], "")
        self.assertIsNone(fcx_35["excess_put_skew_pts"])

    def test_rolling_rank_and_zscore_wait_for_minimum_history(self):
        rows = []
        start = datetime(2026, 1, 1).date()
        for index in range(20):
            rows.append(
                {
                    "symbol": "QQQ",
                    "trade_date": (start + timedelta(days=index)).isoformat(),
                    "tenor_bucket": "35DTE",
                    "dte": 35,
                    "put_skew_pts": float(index),
                }
            )
        analytics.add_rolling_skew_stats(rows, min_history_days=20)
        self.assertTrue(all(row["put_skew_rank_20d"] is None for row in rows[:19]))
        self.assertEqual(rows[-1]["put_skew_rank_20d"], 100)
        self.assertGreater(rows[-1]["put_skew_zscore_20d"], 0)

    def test_additional_symbol_list_is_normalized_and_deduplicated(self):
        self.assertEqual(
            analytics.parse_symbol_list("nke, FCX, NKE"),
            ("NKE", "FCX"),
        )

    @staticmethod
    def raw_row(captured_at, **overrides):
        row = {
            "captured_at_utc": captured_at.isoformat(),
            "quote_updated_at_utc": captured_at.isoformat(),
            "symbol": "QQQ",
            "expiration": "20270115",
            "dte": "35",
            "right": "C",
            "strike": "100",
            "status": "ok",
            "bid": "1.00",
            "model_implied_volatility": "0.20",
        }
        row.update(overrides)
        return row

    @staticmethod
    def contract_row(right, strike, iv, delta):
        return {
            "_sweep_id": "sweep",
            "_sweep_start": datetime(2026, 12, 11, tzinfo=timezone.utc),
            "_trade_date": "2026-12-11",
            "_dte": 35,
            "symbol": "QQQ",
            "expiration": "20270115",
            "right": right,
            "strike": str(strike),
            "underlying_price": "100",
            "model_implied_volatility": str(iv),
            "model_delta": str(delta),
            "bid": "1.00",
            "ask": "1.01",
        }

    @staticmethod
    def summary_row(symbol, dte, atm, put):
        return {
            "sweep_id": "sweep",
            "sweep_at_utc": "2026-12-11T15:00:00+00:00",
            "trade_date": "2026-12-11",
            "symbol": symbol,
            "expiration": "20270115",
            "dte": dte,
            "atm_iv_pct": atm,
            "put_skew_pts": put,
            "benchmark_symbol": "",
            "benchmark_put_skew_pts": None,
            "excess_put_skew_pts": None,
        }


if __name__ == "__main__":
    unittest.main()
