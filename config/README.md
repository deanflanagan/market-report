# Configuration

Configuration files and reference data for the IBKR Market Brief system.

## Environment Variables

Create a `.env` file in the root (or set in Docker Compose) with:

```bash
# IBKR TWS Connection
IBKR_HOST=host.docker.internal        # TWS machine (Docker uses this by default)
IBKR_PORT=7496                         # TWS API socket port
IBKR_CLIENT_ID=101                     # Client ID (avoid conflicts with other connections)
IBKR_CONNECT_TIMEOUT=10                # Seconds to wait for connection

# PostgreSQL Database (Optional)
IBKR_DATABASE_ENABLED=false            # Set to true to persist data to PostgreSQL
IBKR_DB_HOST=localhost                 # PostgreSQL hostname
IBKR_DB_PORT=5432                      # PostgreSQL port
IBKR_DB_NAME=ibkr                      # Database name
IBKR_DB_USER=ibkr                      # Database user
IBKR_DB_PASSWORD=ibkr_local_dev_only   # Database password (dev only!)
IBKR_DB_CONNECT_TIMEOUT=10             # Seconds to wait for DB connection
```

## Configuration Files

### `breadth_basket.csv`

List of symbols for breadth analysis (typically large-cap US equities, sector ETFs, bond/FX proxies).

Format:
```
symbol,basket_name
SPY,liquidity
IWM,breadth
QQQ,tech
...
```

Add/remove symbols to track different market segments.

### `liquidity_calendar.csv`

Market events and holidays that impact liquidity (holidays, macro events, options expirations).

Format:
```
event_date,event_name,type
2024-01-15,MLK Day,holiday
2024-01-17,FOMC Decision,macro
2024-02-16,Presidents Day,holiday
```

Used by liquidity stress signals to flag potential disruptions.

---

## Customization

### Adding New Symbols to Collectors

Edit `src/collectors/option_quote_collector.py`:
```python
CORE_OPTION_SYMBOLS = ("QQQ", "SPY", "AVGO", "SOXX", "FCX", "NTR")  # Add here
LIQUIDITY_BASKET = ("IWM", "HYG", "LQD", "TLT", "UUP")               # Add here
```

Or pass on command line:
```bash
docker compose run --rm market-brief --symbols TSLA,NVDA,AAPL
```

### Changing Report Generation Time

Edit `src/reports/market_brief_scheduler.py`:
```python
CronTrigger(hour=10, minute=0, day_of_week='mon-fri')  # Change to your preferred time (ET)
```

### Adjusting Volatility Thresholds

Edit `src/analytics/analytics.py`:
```python
TIGHT_SPREAD_PCT = 2.0      # Option bid-ask spread threshold
MODERATE_SPREAD_PCT = 5.0   # Option bid-ask spread threshold
```

Affects `liquidity_flag` in analytics output.

---

## Troubleshooting Configuration

| Issue | Solution |
|-------|----------|
| "Could not resolve IBKR_HOST" | Check DNS; Docker on Windows may need `host.docker.internal` |
| "Connection refused" | TWS not running; verify port 7496 is open |
| "API client already in use" | Another connection is using `IBKR_CLIENT_ID`; change it |
| "Cannot connect to database" | PostgreSQL not running; set `IBKR_DATABASE_ENABLED=false` or start DB |
| "Permission denied" accessing data files | Run as same user; check file permissions in `data/` |

---

## Security Notes

- **Local development only**: `.env` contains default passwords
- **Production deployment**: Use secrets management (AWS Secrets, Vault, etc.)
- **TWS API**: Restrict trusted IPs to your container IP range
- **.env file**: Never commit to version control; add to `.gitignore`

See main [`README.md`](../README_NEW.md) for deployment guidance.
