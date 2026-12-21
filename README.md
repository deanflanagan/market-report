# Daily market & options brief

## Overview

This system generates a unified daily market and options brief with:
- **Market snapshot table** with spot, technicals, IV rank, and stress signals
- **All 7 analytics charts** (liquidity, breadth, skew, term structure)
- **Options activity and positioning** from latest captures
- **Upcoming catalysts** from local data
- **Data freshness and quality notes**

### Data Sufficiency & Extrapolation

**IV Rank and Percentile** normally require 252 trading days of history. When you have fewer than 252 days available:
- The metrics are calculated from available data with an asterisk (*) in the report
- Full calculation will be available once 252 days are recorded (~1 year of trading days)
- Example: "65* / 72*" means extrapolated from ~60 days of history

**Put skew metrics** (20-day rank/z-score) show similar extrapolation when fewer than 20 days are available.

---

## Architecture (Consolidated)

### Data Collection Pipeline

**Unified Hourly Collector** (`unified_data_collector.py`)
- Runs hourly during market hours (9:30 AM - 4:00 PM ET)
- **Options collection**: 6 symbols (QQQ, SPY, AVGO, SOXX, FCX, NTR) → Greeks/skew → `data/skew_history.csv`
- **Watchlist collection**: Liquidity basket (IWM, HYG, LQD, TLT, UUP, SPY) + all breadth symbols from config → `data/watchlist_daily.csv` + `data/breadth_daily_members.csv`
- Writes to PostgreSQL if `IBKR_DATABASE_ENABLED=true`
- Uses separate API connections to avoid TWS session conflicts

**Scheduled Report Generator** (`market_brief_scheduler.py`)
- Runs daily at **10:00 AM ET** on trading days
- Calls `daily_report.py` with live data collected so far
- Generates PDF to `data/daily_market_options_brief_YYYY-MM-DD.pdf`

### Data Flow

```
9:30 AM - 4:00 PM ET: unified_data_collector (hourly)
  ├─ option_quote_collector.capture_once() → skew_history.csv + PostgreSQL
  └─ daily_watchlist_collector.collect_once() → watchlist_daily.csv + breadth_daily_members.csv + PostgreSQL

10:00 AM ET: market_brief_scheduler.generate_brief()
  └─ daily_report.py
     ├─ liquidity_dashboard.py (reads breadth_daily_members.csv)
     ├─ analytics.py (reads skew_history.csv)
     └─ market_brief.py (generates PDF)
```

---


1. Start TWS before 9:45 a.m. ET and enable its API on port `7496`. Confirm the
   WSL gateway IP is reachable from WSL. After Rancher/WSL networking changes,
   refresh the TWS host value in this shell:

   ```sh
   export IBKR_HOST="$(ip -4 route show default | awk '{print $3; exit}')"
   ```

2. Confirm the scheduled collectors are up and check the morning capture:

   ```sh
   docker compose ps
   docker compose logs --tail 50 option-skew-hourly watchlist-daily
   ```

   The watchlist collector runs at 9:45 a.m. and 3:45 p.m. ET on trading days.
   This Compose project pins TWS clients to stable Docker addresses:
   `172.23.0.2` (scheduled watchlist), `172.23.0.4` (hourly options),
   `172.23.0.5` (one-shot collector), and `172.23.0.6` (report-time refresh).
   Add these client addresses to TWS API Trusted IPs. The TWS destination
   (`IBKR_HOST`) is separate from these client addresses.

   A running container is not proof of a successful capture. Check for a
   completed options capture after TWS came online. If the scheduled run missed
   TWS, the report command below performs its own watchlist refresh. You can
   also take a one-shot options snapshot:

   ```sh
   docker compose run --rm --build --entrypoint python ibkr-connection-test \
     option_quote_collector.py --once
   ```

   If they are stopped or using an old gateway IP, start/recreate them:

   ```sh
   docker compose --profile skew-hourly --profile watchlist-daily \
     up -d --build --force-recreate option-skew-hourly watchlist-daily
   ```

3. In Copilot, invoke the workspace skill
   [daily-market-options-brief](.github/skills/daily-market-options-brief/SKILL.md).
   It reviews the shared Gemini catalyst chats, updates
   [`data/catalysts.csv`](data/catalysts.csv), checks data freshness, and
   identifies catalyst tickers needing an extra options capture. Gemini access
   stays in Copilot; Compose only processes local files. Keep events marked
   `unverified` unless confirmed against an authoritative source.

4. For catalyst tickers outside the scheduled option set
   (`QQQ,SPY,AVGO,SOXX,FCX,NTR`), capture their chains after TWS is available:

   ```sh
   docker compose run --rm --build --entrypoint python ibkr-connection-test \
     option_quote_collector.py --once --symbols NKE,CRM
   ```

   Replace the example symbols with the current extras. The report workflow
   analyzes any extra symbols captured that day automatically.

5. Generate the PDF. This refreshes the 140-name watchlist/breadth data from
   TWS, updates option analytics, and builds the report in sequence:

   ```sh
   docker compose run --rm --build market-brief
   ```

   For a premarket or offline report using only local history, skip the live
   refresh explicitly:

   ```sh
   docker compose run --rm --build market-brief --skip-watchlist-refresh
   ```

   A failed live refresh stops the default workflow rather than silently
   producing a report that looks current. The historical-only option records
   the actual input dates and snapshot status in the PDF.

   Output: `data/daily_market_options_brief_YYYY-MM-DD.pdf`. Check the report’s
   freshness and quote-quality notes before relying on any figures. Model-only
   prices are not executable quotes; the report does not place orders or give
   position sizes. The daily watchlist/breadth snapshot is normally from the
   previous close; options can be from the current morning capture.

## Local data and tests

Collectors and reports use `data/` for local CSVs, charts, catalysts, and PDFs.
That directory is git-ignored; keep source history and generated reports local.

The unified data collector and market brief scheduler run as default Compose 
services:

```sh
# Start all services
docker compose up -d

# Or specific services
docker compose up -d unified-data-collector market-brief-scheduler
```

Run the test suite with:

```sh
docker compose run --rm --build --entrypoint python ibkr-connection-test \
  -m unittest discover -s tests -v
```

---

## Quick Reference

### Ad-hoc market brief generation

Run any time to build a report from local data:

```sh
# Full report with live TWS refresh
docker compose run --rm --build market-brief

# Offline/premarket using local data only
docker compose run --rm --build market-brief --skip-watchlist-refresh
```

### Automated hourly collection

The unified data collector runs automatically. View logs:

```sh
# Real-time logs
docker compose logs -f unified-data-collector

# Last 50 lines
docker compose logs --tail 50 unified-data-collector
```

Stop/restart:

```sh
docker compose stop unified-data-collector
docker compose start unified-data-collector
```

### Automated market brief scheduler

The scheduler auto-generates reports at 10:00 AM ET on trading days:

```sh
# View scheduler logs
docker compose logs -f market-brief-scheduler

# Stop scheduler
docker compose stop market-brief-scheduler
```

**What it does:**
- Waits for 10:00 AM ET every weekday (Mon-Fri)
- Runs `daily_report.py` using collected data
- Generates PDF to `data/daily_market_options_brief_YYYY-MM-DD.pdf`
- Uses data collected by unified collector (no live TWS refresh needed)
- Logs all activity for debugging

### Data sufficiency notes

When you have fewer than 252 trading days of IV history:
- IV Rank/Percentile show with an asterisk (*) marking them as extrapolated
- Example: "65* / 72*" = extrapolated from ~60 days of history
- Full calculation becomes available after recording 252 trading days (~1 year)



```
