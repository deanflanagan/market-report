#!/bin/bash
# Comprehensive test of all Docker Compose services

set -e

cd /home/deano/coding/ibkr/connection-test

echo "===== COMPREHENSIVE SERVICE TEST ====="
echo ""
echo "1. Checking .env configuration..."
cat .env
echo ""

echo "2. Verifying Docker service status..."
docker compose ps --all
echo ""

echo "3. Testing option-skew-hourly service logs (last 15 lines)..."
docker logs connection-test-option-skew-hourly-1 2>&1 | tail -15
echo ""

echo "4. Testing watchlist-daily service logs (last 15 lines)..."
docker logs connection-test-watchlist-daily-1 2>&1 | tail -15 || echo "Service hasn't run yet"
echo ""

echo "5. Checking data files..."
ls -lh data/watchlist_daily.csv data/breadth_daily_members.csv data/skew_summary.csv 2>/dev/null | tail -5 || echo "Data files not ready"
echo ""

echo "6. Running ad-hoc connection test..."
docker compose run --rm --build --entrypoint python ibkr-connection-test connection_test.py 2>&1 | grep -E "Connected|passed|failed"
echo ""

echo "7. Running ad-hoc watchlist collector with limit..."
timeout 60 docker compose run --rm --build --entrypoint python ibkr-connection-test \
  daily_watchlist_collector.py --once --breadth-limit 2 2>&1 | tail -20 || echo "Collector test completed or timed out"
echo ""

echo "===== TEST COMPLETE ====="
