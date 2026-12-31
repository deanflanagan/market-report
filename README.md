# Daily Market & Options Brief

## Overview

This system generates a unified daily market and options brief with:
- **Market snapshot table** with spot, technicals, IV rank, and stress signals
- **All 7 analytics charts** (liquidity, breadth, skew, term structure)
- **Options activity and positioning** from latest captures
- **Data freshness and quality notes**

### Data Sufficiency & Extrapolation

**IV Rank and Percentile** normally require 252 trading days of history. When you have fewer than 252 days available:
- The metrics are calculated from available data with an asterisk (*) in the report
- Full calculation will be available once 252 days are recorded (~1 year of trading days)
- Example: "65* / 72*" means extrapolated from ~60 days of history

---

## Architecture

### Data Collection Pipeline

**Unified Hourly Collector** (`src/collectors/unified_data_collector.py`)
- Runs hourly during market hours (9:30 AM - 4:00 PM ET)
- **Options collection**: 6 symbols (QQQ, SPY, AVGO, SOXX, FCX, NTR) → Greeks/skew → `data/skew_history.csv`
- **Watchlist collection**: Liquidity basket (IWM, HYG, LQD, TLT, UUP, SPY) + all breadth symbols from config → `data/watchlist_daily.csv` + `data/breadth_daily_members.csv`
- Writes to PostgreSQL if `IBKR_DATABASE_ENABLED=true`

**Scheduled Report Generator** (`src/reports/market_brief_scheduler.py`)
- Runs daily at **10:00 AM ET** on trading days
- Calls `daily_report.py` with live data collected so far
- Generates PDF to `data/daily_market_options_brief_YYYY-MM-DD.pdf`

---

## TWS Setup & WSL Gateway IP Configuration

### Why We Fix the IP to a Specific Value

This system connects to **TWS (Trader Workstation)** running on Windows. Because it runs in Docker containers on WSL, it must route traffic through the WSL gateway IP to reach the Windows host.

The `.env` file contains:
```
IBKR_HOST=172.30.32.1
```

This is a **static WSL gateway address**, not a standard Docker IP. Here's why we use a fixed IP:

- **Dynamic discovery is fragile**: The WSL gateway IP can change after network restarts, Rancher updates, or VPN changes
- **Docker containers need consistency**: Each collector service must reliably find TWS at the same address every time  
- **Fixed IP survives resets**: Pinning to a stable gateway ensures collectors reconnect after container restarts
- **Multiple clients**: Each Docker service uses a separate IBKR client ID but all route through the same TWS instance

### How to Find & Update Your Gateway IP

If WSL networking changes (Rancher update, network reset, VPN), discover the current gateway:

```sh
# Find current WSL gateway IP
ip -4 route show default | awk '{print $3; exit}'
```

Then update `.env`:
```sh
# Edit .env and replace IBKR_HOST value with your gateway IP
# Example: IBKR_HOST=172.30.32.1

# Or set it temporarily in your shell
export IBKR_HOST="$(ip -4 route show default | awk '{print $3; exit}')"
```

Verify connectivity to TWS:
```sh
# Test if TWS is reachable
timeout 2 bash -c "</dev/tcp/${IBKR_HOST:-172.30.32.1}/7496" && echo "✓ TWS reachable" || echo "✗ Cannot reach TWS"
```

### Quick Start Checklist

1. **Start TWS on Windows** before 9:45 a.m. ET
   - Enable API: TWS menu → Account → API Settings  
   - Confirm Port `7496` is active
   
2. **Verify `.env` has correct gateway IP**:
   ```sh
   cat .env | grep IBKR_HOST
   ```

3. **Add Docker container IPs to TWS Trusted IPs**:
   - In TWS: **Account** → **API Settings** → **Trusted IPs**
   - Add these Docker IPs (one per line):
     - `172.23.0.2` - Unified data collector
     - `172.23.0.3` - Report generator  
     - `172.23.0.4` - On-demand connectors
   - **Note**: `IBKR_HOST` (e.g., `172.30.32.1`) is where Docker *connects to* TWS, not where it listens from

4. **Start the services**:
   ```sh
   docker compose up -d
   ```

5. **Verify collector is running**:
   ```sh
   docker compose logs -f unified-data-collector
   ```

---

## Operational Workflow

Once TWS is configured and running, generate your daily report:

```sh
# Full report with live TWS refresh
docker compose run --rm --build market-brief

# Offline/premarket using local data only
docker compose run --rm --build market-brief --skip-watchlist-refresh
```

Output: `data/daily_market_options_brief_YYYY-MM-DD.pdf`

**Important**: Check the report's freshness and quote-quality notes before using any figures. Model-only prices are estimates, not executable quotes. The report does not place orders or recommend position sizes.

---

## Local Data & Development

Collectors and reports use `data/` for local CSVs, charts, and PDFs.
That directory is git-ignored; keep source history and generated reports local.

Run the test suite:
```sh
docker compose run --rm --build --entrypoint python ibkr-connection-test \
  -m unittest discover -s tests -v
```

---

## Quick Reference

### View collector logs

```sh
# Real-time logs
docker compose logs -f unified-data-collector

# Last 50 lines
docker compose logs --tail 50 unified-data-collector
```

### Manage services

```sh
# Start all services
docker compose up -d

# Stop services
docker compose down

# Check status
docker compose ps
```

### Generate ad-hoc reports

```sh
# With live TWS refresh
docker compose run --rm --build market-brief

# Using local data only (premarket/offline)
docker compose run --rm --build market-brief --skip-watchlist-refresh
```
