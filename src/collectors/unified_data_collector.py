#!/usr/bin/env python3
"""
Unified data collector: Runs hourly during market hours.
Collects both options (Greeks/skew) and watchlist (market data/breadth) in one pass.
Replaces: option_quote_collector.py --hourly and daily_watchlist_collector.py --daily
"""

import sys
import time
from datetime import datetime
from pathlib import Path
from zoneinfo import ZoneInfo

ET = ZoneInfo("America/New_York")
DATA_DIR = Path("data")


def run_collection_once(timeout):
    """
    Run a single unified collection cycle:
    1. Collect options data (Greeks/skew) → skew_history.csv
    2. Collect watchlist data (market + breadth) → watchlist_daily.csv + breadth_daily_members.csv
    
    Uses separate API connections to avoid TWS session conflicts.
    """
    print(f"\n[{datetime.now(ET).isoformat()}] Starting unified data collection...")
    
    try:
        # Collect options (Greeks/skew for core 6 symbols + liquidity basket)
        print(f"  → Collecting options (Greeks/skew) ...")
        from src.collectors.option_quote_collector import capture_once as capture_options
        capture_options(timeout, symbols=("QQQ", "SPY", "AVGO", "SOXX", "FCX", "NTR", "HYG", "LQD", "TLT", "IWM", "UUP"))
        print(f"  ✓ Options collected → data/skew_history.csv")
        
    except Exception as exc:
        print(f"  ✗ Options collection failed: {exc}", file=sys.stderr, flush=True)
    
    try:
        # Collect watchlist (market data + breadth for all symbols)
        # This includes taking snapshots for watchlist + all breadth symbols
        print(f"  → Collecting watchlist/breadth (market data)...")
        from src.collectors.daily_watchlist_collector import collect_once
        import argparse
        
        # Create minimal args object with defaults for watchlist collection
        from src.infrastructure.connection import read_config
        _, _, _, configured_timeout = read_config()
        
        args = argparse.Namespace(
            data_dir=DATA_DIR,
            breadth_file=Path("config/breadth_basket.csv"),
            watchlist_extra=[],
            breadth_limit=None,
            history_only=False,
            iv_high_threshold_pct=100.0,
            iv_low_threshold_pct=0.0,
            credit_divergence_pct=10.0,
            rates_move_pct=10.0,
            dollar_bid_pct=5.0,
            spread_stress_pct=10.0,
            iv_stress_pct=50.0,
            calendar=Path("config/holidays_ny.csv"),
            timeout=configured_timeout,
            history_timeout=60.0,
            skip_history=False,
            refresh_history=False,
        )
        collect_once(args)
        print(f"  ✓ Watchlist/breadth collected → data/watchlist_daily.csv + data/breadth_daily_members.csv")
        
    except Exception as exc:
        print(f"  ✗ Watchlist collection failed: {exc}", file=sys.stderr, flush=True)
    
    print(f"  ✓ Unified collection complete")


def market_is_open(dt):
    """Check if market is open (simplistic version)"""
    from src.collectors.option_quote_collector import market_is_open as check_market_is_open
    return check_market_is_open(dt)


def next_hourly_session_time(dt):
    """Get next hourly session time"""
    from src.collectors.option_quote_collector import next_hourly_session_time as get_next_time
    return get_next_time(dt)


def main():
    """Entry point"""
    from src.infrastructure.connection import read_config
    
    # Read IBKR connection config
    try:
        _, _, _, timeout = read_config()
    except ValueError as exc:
        print(f"Configuration error: {exc}", file=sys.stderr)
        return 2
    
    print(f"Starting unified data collector")
    print(f"  Options symbols: QQQ, SPY, AVGO, SOXX, FCX, NTR")
    print(f"  Watchlist symbols: IWM, HYG, LQD, TLT, UUP, SPY")
    print(f"  Breadth symbols: Loaded from config/breadth_basket.csv")
    print(f"  Schedule: Hourly during market hours")
    print()
    
    # Run hourly collection loop
    try:
        while True:
            now = datetime.now(ET)
            if market_is_open(now):
                try:
                    run_collection_once(timeout)
                except (OSError, RuntimeError, TimeoutError) as exc:
                    print(f"Collection cycle failed: {exc}", file=sys.stderr, flush=True)
            
            now = datetime.now(ET)
            next_run = next_hourly_session_time(now)
            wait_seconds = max(1, (next_run - now).total_seconds())
            print(f"Next collection at {next_run.isoformat()} (in {wait_seconds:.0f}s)")
            time.sleep(wait_seconds)
            
        return 0
    except KeyboardInterrupt:
        print("\nStopped by user")
        return 0
    except Exception as exc:
        print(f"Fatal error: {exc}", file=sys.stderr)
        return 1


if __name__ == "__main__":
    sys.exit(main())
