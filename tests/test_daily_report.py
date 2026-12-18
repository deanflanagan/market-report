import csv
import tempfile
import unittest
from datetime import date
from pathlib import Path
from unittest.mock import patch

import daily_report


class DailyReportTests(unittest.TestCase):
    def test_workflow_refreshes_watchlist_then_analyzes_current_extra_symbols(self):
        with tempfile.TemporaryDirectory() as directory:
            path = Path(directory) / "skew_history.csv"
            with path.open("w", newline="", encoding="utf-8") as output:
                writer = csv.DictWriter(
                    output,
                    fieldnames=("captured_at_utc", "symbol"),
                )
                writer.writeheader()
                writer.writerows(
                    (
                        {
                            "captured_at_utc": "2026-12-18T14:00:00+00:00",
                            "symbol": "NKE",
                        },
                        {
                            "captured_at_utc": "2026-12-17T14:00:00+00:00",
                            "symbol": "CRM",
                        },
                        {
                            "captured_at_utc": "2026-12-18T14:00:00+00:00",
                            "symbol": "SPY",
                        },
                    )
                )

            with (
                patch.object(daily_report, "OPTION_HISTORY", path),
                patch.object(daily_report.subprocess, "run") as run,
            ):
                daily_report.run_workflow(report_day=date(2026, 12, 18))

        commands = [call.args[0] for call in run.call_args_list]
        self.assertEqual(commands[0][-2:], ["daily_watchlist_collector.py", "--once"])
        self.assertEqual(commands[1][-2:], ["--symbols", "NKE"])
        self.assertEqual(commands[2][-1], "market_brief.py")
        self.assertTrue(all(call.kwargs["check"] for call in run.call_args_list))

    def test_historical_only_workflow_skips_live_collector(self):
        with patch.object(daily_report.subprocess, "run") as run:
            daily_report.run_workflow(
                skip_watchlist_refresh=True,
                report_day=date(2026, 12, 18),
            )

        commands = [call.args[0] for call in run.call_args_list]
        self.assertEqual(len(commands), 2)
        self.assertEqual(commands[0][-1], "analytics.py")
        self.assertEqual(commands[1][-1], "market_brief.py")


if __name__ == "__main__":
    unittest.main()
