FROM python:3.12-slim

WORKDIR /app
ENV PYTHONUNBUFFERED=1

COPY requirements.txt .
RUN pip install --no-cache-dir -r requirements.txt

COPY connection_test.py .
COPY option_chain_probe.py .
COPY option_quote_collector.py .
COPY unified_data_collector.py .
COPY database.py .
COPY database_sync.py .
COPY signal_scanner.py .
COPY analytics.py .
COPY tests/ ./tests/
COPY daily_watchlist_collector.py .
COPY daily_report.py .
COPY market_brief_scheduler.py .
COPY liquidity_dashboard.py .
COPY market_brief.py .
COPY config/ ./config/


CMD ["python", "connection_test.py"]
