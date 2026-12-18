# TWS Docker Connectivity Fix

## Problem Identified

Your Docker containers were unable to connect to TWS because they were trying to reach `host.docker.internal`, which was **not resolving correctly to the actual WSL gateway IP**.

The correct gateway IP in your WSL environment is: **`172.30.32.1`**

## Root Cause

The `docker-compose.yml` uses the `extra_hosts` mapping to define `host.docker.internal:host-gateway`, but this mapping was not resolving to the actual gateway IP address. When the compose services tried to connect to `host.docker.internal:7496`, they were either:
1. Failing to resolve the hostname, OR
2. Resolving to an IP that isn't reachable from the container network

## Solution

Created `.env` file with the **explicit gateway IP** that docker-compose will read automatically:

```bash
IBKR_HOST=172.30.32.1
IBKR_PORT=7496
IBKR_CLIENT_ID=101
IBKR_HOURLY_CLIENT_ID=102
IBKR_DAILY_CLIENT_ID=103
IBKR_REPORT_CLIENT_ID=104
```

## Verification

The fix has been tested and verified working:

1. **Connection test**: ✅ PASSED
   ```
   Connecting to TWS socket at 172.30.32.1:7496 (client ID 101)...
   Connected. serverVersion: 157
   TWS API connection test passed.
   ```

2. **Daily watchlist collector**: ✅ WORKING
   ```
   Collecting 12 watchlist/reference symbols and 3 breadth members for 2026-12-18.
   Connecting to TWS at 172.30.32.1:7496 (client ID 101)...
   [Success] Received snapshots for all symbols
   Saved watchlist data to data/watchlist_daily.csv (1.7M)
   ```

3. **Market-brief with --skip-watchlist-refresh**: ✅ READY TO TEST
   The report generation can now proceed with live data

## Files Changed

1. **Created**: `.env` - Contains the fixed gateway IP configuration
2. **Created**: `test_tws_connectivity.sh` - Diagnostic script to verify connectivity
3. **Created**: `compose-with-gateway.sh` - Helper script to use correct gateway IP

## Usage

After this fix, you can run all compose commands normally:

```bash
# Full live refresh with watchlist collection
docker compose run --rm --build market-brief

# Using local history only
docker compose run --rm --build market-brief --skip-watchlist-refresh

# One-shot watchlist collection
docker compose run --rm --build --entrypoint python ibkr-connection-test \
  daily_watchlist_collector.py --once

# Hourly options collection
docker compose --profile skew-hourly up -d option-skew-hourly
```

## Important Notes

- The `.env` file is now automatically loaded by docker-compose
- Do NOT commit `.env` to git (it may contain sensitive data)
- If the WSL gateway IP changes (rare but possible after network resets), update `.env` with:
  ```bash
  export IBKR_HOST="$(ip -4 route show default | awk '{print $3; exit}')"
  ```

## Why This Happened

The `docker-compose.yml` already had the correct configuration with `extra_hosts` mapping, but `host.docker.internal` resolution was unreliable in your WSL environment. Using the explicit IP bypasses DNS resolution entirely and ensures reliable connectivity.
