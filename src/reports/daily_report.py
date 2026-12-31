import argparse
import csv
import os
import subprocess
import sys
from datetime import date, datetime
from pathlib import Path
from zoneinfo import ZoneInfo


ET = ZoneInfo("America/New_York")
CORE_OPTION_SYMBOLS = {"QQQ", "SPY", "AVGO", "SOXX", "FCX", "NTR"}
OPTION_HISTORY = Path("data/skew_history.csv")


def captured_extra_symbols(path, report_day):
    if not path.exists():
        return ()
    symbols = set()
    with path.open(newline="", encoding="utf-8-sig") as source:
        for row in csv.DictReader(source):
            try:
                captured_at = datetime.fromisoformat(
                    row.get("captured_at_utc", "").replace("Z", "+00:00")
                )
            except (AttributeError, TypeError, ValueError):
                continue
            symbol = row.get("symbol", "").strip().upper()
            if (
                captured_at.tzinfo is not None
                and captured_at.astimezone(ET).date() == report_day
                and symbol
                and symbol not in CORE_OPTION_SYMBOLS
            ):
                symbols.add(symbol)
    return tuple(sorted(symbols))


def run_workflow(skip_watchlist_refresh=False, report_day=None):
    report_day = report_day or datetime.now(ET).date()
    
    # Prepare environment with PYTHONPATH for subprocess calls
    env = os.environ.copy()
    if "PYTHONPATH" not in env:
        env["PYTHONPATH"] = "/app"
    
    if not skip_watchlist_refresh:
        subprocess.run(
            [sys.executable, "src/collectors/daily_watchlist_collector.py", "--once"],
            check=True,
            env=env,
        )
    else:
        print(
            "Skipping live watchlist refresh; the report will use local history "
            "and its recorded freshness/status."
        )

    analytics_command = [sys.executable, "src/analytics/analytics.py"]
    extra_symbols = captured_extra_symbols(OPTION_HISTORY, report_day)
    if extra_symbols:
        analytics_command.extend(["--symbols", ",".join(extra_symbols)])
    subprocess.run(analytics_command, check=True, env=env)
    subprocess.run([sys.executable, "src/reports/market_brief.py"], check=True, env=env)


def parse_args():
    parser = argparse.ArgumentParser(
        description="Refresh local market data and generate the daily PDF brief."
    )
    parser.add_argument(
        "--skip-watchlist-refresh",
        action="store_true",
        help="build from local data without connecting to TWS",
    )
    return parser.parse_args()


def main():
    args = parse_args()
    try:
        run_workflow(skip_watchlist_refresh=args.skip_watchlist_refresh)
    except subprocess.CalledProcessError as exc:
        command = " ".join(str(part) for part in exc.cmd)
        print(
            f"Daily report stopped: command exited {exc.returncode}: {command}",
            file=sys.stderr,
        )
        return exc.returncode or 1
    return 0


if __name__ == "__main__":
    sys.exit(main())

