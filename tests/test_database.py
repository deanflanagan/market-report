import os
import unittest
from datetime import date, datetime, timezone
from unittest.mock import patch

import database


class DatabaseTests(unittest.TestCase):
    def test_database_output_is_opt_in_outside_compose(self):
        with patch.dict(os.environ, {"IBKR_DATABASE_ENABLED": "false"}):
            with patch("database.psycopg.connect") as connect:
                self.assertEqual(
                    database.persist_rows(
                        "watchlist_daily",
                        [{"trade_date": "2026-12-13", "symbol": "IWM"}],
                        ["trade_date", "symbol"],
                    ),
                    0,
                )
                connect.assert_not_called()

    def test_normalizes_csv_dates_timestamps_booleans_and_na(self):
        self.assertEqual(database._normalise_value("expiration", "20270115"), date(2027, 1, 15))
        self.assertEqual(
            database._normalise_value("captured_at_utc", "2026-12-13T21:00:00Z"),
            datetime(2026, 12, 13, 21, 0, tzinfo=timezone.utc),
        )
        self.assertIs(database._normalise_value("near_1y_iv_high", "false"), False)
        self.assertIsNone(database._normalise_value("spot", "NA"))

    def test_invalid_database_toggle_is_reported(self):
        with patch.dict(os.environ, {"IBKR_DATABASE_ENABLED": "sometimes"}):
            with self.assertRaisesRegex(ValueError, "IBKR_DATABASE_ENABLED"):
                database.database_enabled()


if __name__ == "__main__":
    unittest.main()
