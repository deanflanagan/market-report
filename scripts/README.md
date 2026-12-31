# Scripts

Utility scripts for setup, testing, and troubleshooting.

## Available Scripts

### `run_comprehensive_test.sh`

Runs all test suites and validates the setup.

```bash
./scripts/run_comprehensive_test.sh
```

Checks:
- Docker Compose configuration
- Python dependencies
- IBKR API connectivity (if TWS running)
- Test suite execution
- File permissions

### `test_tws_connectivity.sh`

Tests connection to Interactive Brokers TWS or Gateway.

```bash
./scripts/test_tws_connectivity.sh
```

Useful for debugging connection issues before running collectors.

### `compose-with-gateway.sh`

Starts Docker Compose services with IBKR Gateway instead of local TWS.

```bash
./scripts/compose-with-gateway.sh
```

Assumes Gateway running on `gateway.example.com:7496` (edit script to change).

---

## Running Tests

### Docker

```bash
# Run all tests
docker compose run --rm --build --entrypoint python \
  ibkr-connection-test -m unittest discover -s tests -v
```

### Locally

```bash
# Requires Python 3.10+, dependencies installed
cd connection-test
python -m unittest discover -s tests -v
```

---

## Manual Workflow (Without Docker)

If you prefer to run directly:

```bash
# 1. Install dependencies
pip install -r requirements.txt

# 2. Set environment
export IBKR_HOST=localhost
export IBKR_PORT=7496

# 3. Run collector
python src/collectors/unified_data_collector.py

# 4. Generate report
python src/reports/daily_report.py

# 5. Find output
ls -la data/daily_market_options_brief_*.pdf
```

---

## Troubleshooting

### "Module not found"

Ensure you're in the `connection-test` directory:
```bash
cd /path/to/ibkr/connection-test
python src/collectors/unified_data_collector.py
```

### "Permission denied" on .sh files

Make executable:
```bash
chmod +x scripts/*.sh
```

### Docker build fails

Rebuild without cache:
```bash
docker compose build --no-cache
```

### No data collected

1. Verify TWS is running: `./scripts/test_tws_connectivity.sh`
2. Check `.env` file for correct `IBKR_HOST` and `IBKR_PORT`
3. Add container IP to TWS Trusted IPs
4. Check logs: `docker compose logs unified-data-collector`
