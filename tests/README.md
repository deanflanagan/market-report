# Tests

This directory contains the test suite for the IBKR Market Brief system.

## Running Tests

### From Docker

```bash
# Run all tests
docker compose run --rm --build --entrypoint python \
  ibkr-connection-test -m unittest discover -s tests -v

# Run specific test module
docker compose run --rm --build --entrypoint python \
  ibkr-connection-test -m unittest tests.test_analytics -v

# Run with coverage
docker compose run --rm --build --entrypoint python \
  ibkr-connection-test -m pytest tests/ --cov=src --cov-report=term-missing
```

### Locally

```bash
python -m unittest discover -s tests -v
```

## Test Modules

| Module | Coverage |
|--------|----------|
| `test_analytics.py` | IV rank, skew metrics, signal classification |
| `test_daily_report.py` | Report orchestration, data refresh workflows |
| `test_database.py` | PostgreSQL persistence, field normalization |
| `test_liquidity.py` | Liquidity stress signals, breadth calculations |
| `test_market_brief.py` | PDF report generation, table rendering |
| `test_option_symbols.py` | Option symbol validation, chain probes |

## Writing New Tests

1. **Place in `tests/`** with `test_` prefix
2. **Use unittest** framework (or pytest if added to requirements)
3. **Mock IBKR connections** to avoid live TWS dependency
4. **Test data fixtures** in `tests/fixtures/` (if needed)

Example:

```python
import unittest
from src.analytics import signal_scanner

class TestSignalClassification(unittest.TestCase):
    def test_rich_vol_signal(self):
        signal, setups, notes = signal_scanner.classify_signal(
            iv_rank=75,
            term_slope_pts=2.5,
            put_skew_percentile=45,
            call_skew_percentile=50,
            vrp_pts=3.0
        )
        self.assertEqual(signal, "RICH VOL")
        self.assertIn("Short Strangles", setups)
```

## CI/CD Integration

Tests are automatically run on commits via GitHub Actions (if configured). Check `.github/workflows/` for details.

## Known Limitations

- **No live TWS testing**: All connection tests are mocked
- **Database tests**: Use in-memory SQLite where possible, or require `IBKR_DATABASE_ENABLED=true` and valid PostgreSQL connection
- **Chart generation**: PNG/PDF output tests verify file creation but not visual accuracy

## Troubleshooting

| Issue | Solution |
|-------|----------|
| Tests hang | TWS connection timeout; mocking not working |
| Import errors | Ensure `src/` is in Python path; run from repo root |
| Database tests fail | Set `IBKR_DATABASE_ENABLED=false` or provide valid `IBKR_DB_*` env vars |
| File not found | Test data paths are relative; run tests from repo root |
