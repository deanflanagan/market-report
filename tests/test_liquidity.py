import csv
import tempfile
import unittest
from datetime import date, datetime, timedelta
from pathlib import Path
from zoneinfo import ZoneInfo

from src.collectors.daily_watchlist_collector import (
    build_intraday_rows,
    next_daily_run,
    spread_pct,
    take_snapshots,
)
from src.analytics.liquidity_dashboard import (
    WATCHLIST,
    build_breadth_summaries,
    calculate_watchlist_rows,
    member_metrics,
    read_upcoming_events,
    run_dashboard,
)


class LiquidityTests(unittest.TestCase):
    def test_generic_ticks_use_short_lived_streaming_requests(self):
        class FakeClient:
            def __init__(self):
                self.snapshots = {}
                self.request_errors = {}
                self.connection_error = None
                self.run_error = None
                self.requests = []
                self.cancelled = []

            def reqMktData(self, req_id, contract, generic_ticks, snapshot, regulatory, options):
                self.requests.append((generic_ticks, snapshot))
                self.snapshots[req_id].update(
                    last=100.0,
                    implied_volatility=0.2,
                    historical_volatility=0.15,
                )

            def cancelMktData(self, req_id):
                self.cancelled.append(req_id)

            def isConnected(self):
                return True

        client = FakeClient()
        snapshots = take_snapshots(client, ["IWM"], collection_seconds=0)

        self.assertEqual(client.requests, [("104,106", False)])
        self.assertEqual(client.cancelled, [1000])
        self.assertEqual(snapshots["IWM"]["status"], "ok")
        self.assertEqual(snapshots["IWM"]["spot"], 100)

    def test_iv_breadth_requires_full_252_session_window(self):
        rows = []
        first_day = date(2025, 1, 1)
        for index in range(252):
            rows.append(
                {
                    "trade_date": (first_day + timedelta(days=index)).isoformat(),
                    "symbol": "AAA",
                    "basket": "breadth",
                    "spot": "100",
                    "implied_volatility": "0.30" if index == 251 else "0.20",
                    "sma_200": "99",
                }
            )

        updated = member_metrics(rows)

        self.assertIsNone(updated[250]["near_1y_iv_high"])
        self.assertIsNone(updated[250]["near_1y_iv_low"])
        self.assertTrue(updated[251]["near_1y_iv_high"])
        self.assertFalse(updated[251]["near_1y_iv_low"])
        self.assertTrue(updated[251]["above_200dma"])
        self.assertAlmostEqual(updated[251]["iv_rank_1y"], 100)
        self.assertAlmostEqual(updated[251]["iv_percentile_1y"], 251 / 252 * 100)
        self.assertIsNone(updated[250]["iv_rank_1y"])

    def test_rsi_14_uses_wilder_smoothing_and_requires_15_prices(self):
        rows = [
            {
                "trade_date": (date(2026, 1, 1) + timedelta(days=index)).isoformat(),
                "symbol": "AAA",
                "status": "historical",
                "spot": str(100 + index),
            }
            for index in range(15)
        ]

        calculated = calculate_watchlist_rows(rows)

        self.assertTrue(all(row["rsi_14"] is None for row in calculated[:14]))
        self.assertEqual(calculated[14]["rsi_14"], 100)

    def test_watchlist_scheduler_runs_at_945_and_1545_et(self):
        eastern = ZoneInfo("America/New_York")

        self.assertEqual(
            next_daily_run(datetime(2026, 12, 21, 9, 40, tzinfo=eastern)),
            datetime(2026, 12, 21, 9, 45, tzinfo=eastern),
        )
        self.assertEqual(
            next_daily_run(datetime(2026, 12, 21, 10, 0, tzinfo=eastern)),
            datetime(2026, 12, 21, 15, 45, tzinfo=eastern),
        )
        self.assertEqual(
            next_daily_run(datetime(2026, 12, 21, 16, 0, tzinfo=eastern)),
            datetime(2026, 12, 22, 9, 45, tzinfo=eastern),
        )

    def test_watchlist_stress_is_na_until_five_sessions_then_uses_balanced_signals(self):
        rows = []
        first_day = date(2026, 1, 1)
        for index in range(5):
            day = (first_day + timedelta(days=index)).isoformat()
            for symbol in WATCHLIST:
                spot = 100.0
                if index == 4:
                    spot = {"IWM": 100.2, "HYG": 98.0, "LQD": 100.0, "TLT": 98.0, "UUP": 101.0}[symbol]
                rows.append(
                    {
                        "trade_date": day,
                        "symbol": symbol,
                        "spot": str(spot),
                        "implied_volatility": "0.20",
                        "historical_volatility": "0.15",
                        "bid": "99.95",
                        "ask": "100.05",
                        "spread_pct": "0.1",
                    }
                )

        calculated = calculate_watchlist_rows(rows)
        day_four = [row for row in calculated if row["trade_date"] == "2026-01-04"]
        day_five = [row for row in calculated if row["trade_date"] == "2026-01-05"]

        self.assertTrue(all(row["liquidity_stress_flag"] == "NA" for row in day_four))
        self.assertTrue(all(row["liquidity_stress_flag"] == "elevated" for row in day_five))
        self.assertEqual(next(row for row in day_five if row["symbol"] == "HYG")["credit_vs_equity_tone"], "credit lag")
        self.assertEqual(next(row for row in day_five if row["symbol"] == "TLT")["rates_duration_tone"], "sharp move")
        self.assertEqual(next(row for row in day_five if row["symbol"] == "UUP")["dollar_funding_tone"], "dollar bid")

    def test_breadth_summary_uses_valid_member_flags_and_spy_benchmark(self):
        members = [
            {
                "trade_date": "2026-01-01",
                "captured_at_utc": "",
                "symbol": "AAA",
                "basket": "breadth",
                "near_1y_iv_high": True,
                "near_1y_iv_low": False,
                "above_200dma": True,
            },
            {
                "trade_date": "2026-01-01",
                "captured_at_utc": "",
                "symbol": "BBB",
                "basket": "breadth",
                "near_1y_iv_high": False,
                "near_1y_iv_low": True,
                "above_200dma": False,
            },
        ]
        watch = [{"trade_date": "2026-01-01", "symbol": "SPY", "spot": "500"}]

        summary = build_breadth_summaries(members, watch)[0]

        self.assertEqual(summary["pct_near_1y_iv_high"], 50)
        self.assertEqual(summary["pct_near_1y_iv_low"], 50)
        self.assertEqual(summary["pct_above_200dma"], 50)
        self.assertEqual(summary["spy_spot"], 500)

    def test_calendar_excludes_placeholders_and_lists_confirmed_events(self):
        with tempfile.TemporaryDirectory() as directory:
            path = Path(directory) / "calendar.csv"
            with path.open("w", newline="", encoding="utf-8") as output:
                writer = csv.DictWriter(output, fieldnames=("date", "event_type", "notes", "status"))
                writer.writeheader()
                writer.writerow(
                    {
                        "date": "2026-06-02",
                        "event_type": "FOMC",
                        "notes": "PLACEHOLDER: sample date",
                        "status": "placeholder",
                    }
                )
                writer.writerow(
                    {
                        "date": "2026-06-05",
                        "event_type": "CPI",
                        "notes": "Confirmed release",
                        "status": "confirmed",
                    }
                )
            events, message = read_upcoming_events(path, as_of=date(2026, 6, 1))

        self.assertEqual([event["event_type"] for event in events], ["CPI"])
        self.assertEqual(events[0]["date"], "2026-06-05")
        self.assertEqual(message, "")

    def test_intraday_change_only_compares_snapshots_from_same_trade_date(self):
        current = [
            {
                "trade_date": "2026-06-02",
                "captured_at_utc": "2026-06-02T15:00:00+00:00",
                "symbol": "IWM",
                "spot": 102,
                "status": "ok",
            }
        ]
        previous = [
            {
                "trade_date": "2026-06-01",
                "captured_at_utc": "2026-06-01T15:00:00+00:00",
                "symbol": "IWM",
                "spot": 100,
            }
        ]

        first = build_intraday_rows(current, previous)
        second = build_intraday_rows(
            current,
            [
                *previous,
                {
                    "trade_date": "2026-06-02",
                    "captured_at_utc": "2026-06-02T14:00:00+00:00",
                    "symbol": "IWM",
                    "spot": 101,
                },
            ],
        )

        self.assertIsNone(first[0]["change_from_previous_snapshot_pct"])
        self.assertAlmostEqual(second[0]["change_from_previous_snapshot_pct"], (102 / 101 - 1) * 100)

    def test_relative_spread_requires_a_valid_two_sided_market(self):
        self.assertAlmostEqual(spread_pct(99, 101), 2)
        self.assertIsNone(spread_pct(0, 1))
        self.assertIsNone(spread_pct(2, 1))

    def test_stale_core_quote_keeps_composite_na(self):
        rows = []
        first_day = date(2026, 1, 1)
        for index in range(5):
            for symbol in WATCHLIST:
                rows.append(
                    {
                        "trade_date": (first_day + timedelta(days=index)).isoformat(),
                        "symbol": symbol,
                        "spot": "100",
                        "status": "historical" if index < 4 else "ok",
                    }
                )
        rows[-1]["status"] = "stale"

        calculated = calculate_watchlist_rows(rows)

        latest = [row for row in calculated if row["trade_date"] == "2026-01-05"]
        self.assertTrue(all(row["liquidity_stress_flag"] == "NA" for row in latest))

    def test_dashboard_writes_visual_and_daily_summary_outputs(self):
        with tempfile.TemporaryDirectory() as directory:
            output_dir = Path(directory) / "data"
            calendar = Path(directory) / "calendar.csv"
            calendar.write_text(
                "date,event_type,notes,status\n2099-01-01,FOMC,PLACEHOLDER,placeholder\n",
                encoding="utf-8",
            )
            watch = []
            first_day = date(2026, 6, 1)
            for index in range(5):
                for symbol_index, symbol in enumerate(WATCHLIST):
                    watch.append(
                        {
                            "trade_date": (first_day + timedelta(days=index)).isoformat(),
                            "captured_at_utc": f"2026-06-{index + 1:02d}T20:00:00+00:00",
                            "symbol": symbol,
                            "spot": str(100 + index + symbol_index),
                            "implied_volatility": "0.20",
                            "historical_volatility": "0.15",
                            "bid": "99.95",
                            "ask": "100.05",
                            "spread_pct": "0.1",
                            "volume": "1000",
                            "status": "historical" if index < 4 else "ok",
                        }
                    )
                watch.append(
                    {
                        "trade_date": (first_day + timedelta(days=index)).isoformat(),
                        "symbol": "SPY",
                        "spot": str(500 + index),
                        "status": "historical",
                    }
                )
            summaries = [
                {
                    "trade_date": (first_day + timedelta(days=index)).isoformat(),
                    "pct_near_1y_iv_high_5session_avg": 20 + index,
                    "pct_near_1y_iv_low_5session_avg": 10 + index,
                    "spy_spot": 500 + index,
                }
                for index in range(5)
            ]

            run_dashboard(
                watch_rows=watch,
                breadth_summaries=summaries,
                calendar_path=calendar,
                output_dir=output_dir,
            )

            for chart in (
                "liquidity_snapshot.png",
                "vol_breadth_tracker.png",
                "watchlist_liquidity_drain_snapshot.png",
            ):
                self.assertGreater((output_dir / chart).stat().st_size, 0)
            with (output_dir / "liquidity_stress_daily.csv").open(newline="") as source:
                daily = list(csv.DictReader(source))
            self.assertEqual(len(daily), 5)


if __name__ == "__main__":
    unittest.main()
