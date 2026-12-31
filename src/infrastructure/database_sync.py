import argparse
import csv
from pathlib import Path

from src.infrastructure.database import TABLE_KEYS, database_enabled, persist_rows


CSV_TABLES = (
    ("skew_history.csv", "option_quotes"),
    ("skew_summary.csv", "skew_summary"),
    ("skew_daily_summary.csv", "skew_daily_summary"),
    ("watchlist_daily.csv", "watchlist_daily"),
    ("breadth_daily_members.csv", "breadth_daily_members"),
    ("watchlist_intraday.csv", "watchlist_intraday"),
    ("breadth_daily_summary.csv", "breadth_daily_summary"),
    ("liquidity_stress_daily.csv", "liquidity_stress_daily"),
)


def sync_csv_directory(data_dir):
    if not database_enabled():
        raise RuntimeError("Database writes are disabled; set IBKR_DATABASE_ENABLED=true")

    total = 0
    for filename, table_name in CSV_TABLES:
        path = data_dir / filename
        if not path.exists():
            continue
        with path.open(newline="", encoding="utf-8") as source:
            reader = csv.DictReader(source)
            fields = reader.fieldnames or []
            if not fields:
                continue
            rows = list(reader)
        count = persist_rows(table_name, rows, fields, TABLE_KEYS[table_name])
        total += count
        print(f"Imported {count} rows from {path}")
    return total


def main():
    parser = argparse.ArgumentParser(description="Import existing collector CSVs into PostgreSQL.")
    parser.add_argument("--data-dir", type=Path, default=Path("data"))
    args = parser.parse_args()
    total = sync_csv_directory(args.data_dir)
    print(f"CSV import complete: {total} rows upserted.")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
