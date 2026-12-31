#!/usr/bin/env python3
"""
Scheduled market brief generator.
Runs at 10:00 AM ET on trading days (after data collection).
Uses local data with --skip-watchlist-refresh to avoid duplicate fetches.
"""

import logging
import subprocess
import sys
from datetime import datetime, time
from pathlib import Path
from zoneinfo import ZoneInfo

from apscheduler.schedulers.blocking import BlockingScheduler
from apscheduler.triggers.cron import CronTrigger

# Configure logging
logging.basicConfig(
    level=logging.INFO,
    format="%(asctime)s - %(levelname)s - %(message)s"
)
logger = logging.getLogger(__name__)

ET = ZoneInfo("America/New_York")
PROJECT_ROOT = Path(__file__).resolve().parent.parent  # /app (from /app/src/reports/)


def is_trading_day():
    """Check if today is a trading day (Mon-Fri)"""
    today = datetime.now(ET)
    # 0=Monday, 6=Sunday
    return today.weekday() < 5


def generate_brief():
    """Generate daily market brief using local data"""
    try:
        logger.info("Starting market brief generation...")
        
        if not is_trading_day():
            logger.info("Not a trading day, skipping market brief generation")
            return
        
        result = subprocess.run(
            [
                sys.executable,
                str(PROJECT_ROOT / "src/reports/daily_report.py"),
                "--skip-watchlist-refresh"
            ],
            cwd=str(PROJECT_ROOT),
            capture_output=True,
            text=True,
            timeout=300  # 5 minute timeout
        )
        
        if result.returncode == 0:
            logger.info("✓ Market brief generation successful")
            if result.stdout:
                logger.info(result.stdout)
        else:
            logger.error(f"✗ Market brief generation failed (exit code {result.returncode})")
            if result.stderr:
                logger.error("STDERR:")
                logger.error(result.stderr)
            if result.stdout:
                logger.error("STDOUT:")
                logger.error(result.stdout)
            return 1
        
        return 0
    
    except subprocess.TimeoutExpired:
        logger.error("✗ Market brief generation timed out (>5 min)")
        return 1
    except Exception as e:
        logger.error(f"✗ Error generating brief: {e}")
        return 1


def main():
    """Start scheduler for 10:00 AM ET daily"""
    logger.info("=" * 60)
    logger.info("Market Brief Scheduler Starting")
    logger.info(f"Timezone: {ET}")
    logger.info("Schedule: 10:00 AM ET (trading days only)")
    logger.info("=" * 60)
    
    scheduler = BlockingScheduler()
    
    # Schedule for 10:00 AM ET every weekday
    # cron format: minute hour day_of_week
    # 00 10 mon-fri = 10:00 AM Mon-Fri
    scheduler.add_job(
        generate_brief,
        CronTrigger(hour=10, minute=0, day_of_week='mon-fri', timezone=str(ET)),
        id='market_brief_10_am',
        name='Daily market brief at 10:00 AM ET'
    )
    
    logger.info("Scheduler started. Waiting for 10:00 AM ET...")
    
    try:
        scheduler.start()
    except KeyboardInterrupt:
        logger.info("Scheduler stopped by user")
        scheduler.shutdown()
        return 0
    except Exception as e:
        logger.error(f"Scheduler error: {e}")
        return 1



if __name__ == "__main__":
    sys.exit(main())

