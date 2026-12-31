import math
import os
from datetime import date, datetime, timezone

import psycopg
from psycopg import sql


TABLE_KEYS = {
    "option_quotes": (
        "captured_at_utc",
        "symbol",
        "expiration",
        "strike",
        "right",
        "trading_class",
        "exchange",
    ),
    "skew_summary": ("sweep_id", "symbol", "expiration", "dte"),
    "skew_daily_summary": ("trade_date", "symbol", "expiration", "dte"),
    "watchlist_daily": ("trade_date", "symbol"),
    "breadth_daily_members": ("trade_date", "symbol"),
    "watchlist_intraday": ("captured_at_utc", "symbol"),
    "breadth_daily_summary": ("trade_date",),
    "liquidity_stress_daily": ("trade_date",),
}

DATE_FIELDS = {"trade_date", "expiration"}
TIMESTAMP_FIELDS = {"captured_at_utc", "quote_updated_at_utc", "sweep_at_utc"}
BOOLEAN_FIELDS = {
    "is_benchmark",
    "near_1y_iv_high",
    "near_1y_iv_low",
    "above_200dma",
}
TEXT_FIELDS = {
    "sweep_id",
    "latest_sweep_id",
    "symbol",
    "right",
    "trading_class",
    "multiplier",
    "exchange",
    "underlying_market_data_type",
    "market_data_type",
    "status",
    "error",
    "tenor_bucket",
    "benchmark_symbol",
    "underlying_iv_source",
    "historical_volatility_source",
    "liquidity_flag",
    "basket",
    "iv_history_status",
    "price_history_status",
    "credit_vs_equity_tone",
    "rates_duration_tone",
    "dollar_funding_tone",
    "liquidity_stress_flag",
    "upcoming_liquidity_events",
}


def database_enabled():
    value = os.getenv("IBKR_DATABASE_ENABLED", "false").strip().lower()
    if value not in {"true", "false", "1", "0", "yes", "no"}:
        raise ValueError("IBKR_DATABASE_ENABLED must be true or false")
    return value in {"true", "1", "yes"}


def _column_type(field):
    if field in DATE_FIELDS:
        return "DATE"
    if field in TIMESTAMP_FIELDS:
        return "TIMESTAMPTZ"
    if field in BOOLEAN_FIELDS:
        return "BOOLEAN"
    if field in TEXT_FIELDS:
        return "TEXT"
    return "DOUBLE PRECISION"


def _empty_as_none(value):
    if value is None:
        return None
    if isinstance(value, str) and value.strip().lower() in {"", "na", "n/a", "null", "none"}:
        return None
    return value


def _normalise_value(field, value):
    value = _empty_as_none(value)
    if value is None:
        return None
    if field in DATE_FIELDS:
        if isinstance(value, date) and not isinstance(value, datetime):
            return value
        text = str(value).strip()
        if len(text) == 8 and text.isdigit():
            return date(int(text[:4]), int(text[4:6]), int(text[6:8]))
        return date.fromisoformat(text)
    if field in TIMESTAMP_FIELDS:
        if isinstance(value, datetime):
            parsed = value
        else:
            parsed = datetime.fromisoformat(str(value).strip().replace("Z", "+00:00"))
        return parsed if parsed.tzinfo else parsed.replace(tzinfo=timezone.utc)
    if field in BOOLEAN_FIELDS:
        if isinstance(value, bool):
            return value
        normalized = str(value).strip().lower()
        if normalized in {"true", "1", "yes"}:
            return True
        if normalized in {"false", "0", "no"}:
            return False
        raise ValueError(f"Invalid boolean value for {field}: {value!r}")
    if field in TEXT_FIELDS:
        return str(value)
    try:
        number = float(value)
    except (TypeError, ValueError) as exc:
        raise ValueError(f"Invalid numeric value for {field}: {value!r}") from exc
    return number if math.isfinite(number) else None


def _connect():
    try:
        port = int(os.getenv("IBKR_DB_PORT", "5432"))
        timeout = int(os.getenv("IBKR_DB_CONNECT_TIMEOUT", "10"))
    except ValueError as exc:
        raise ValueError("IBKR_DB_PORT and IBKR_DB_CONNECT_TIMEOUT must be integers") from exc
    if not 1 <= port <= 65535 or timeout <= 0:
        raise ValueError("IBKR_DB_PORT must be 1-65535 and DB connect timeout must be positive")
    return psycopg.connect(
        host=os.getenv("IBKR_DB_HOST", "localhost"),
        port=port,
        dbname=os.getenv("IBKR_DB_NAME", "ibkr"),
        user=os.getenv("IBKR_DB_USER", "ibkr"),
        password=os.getenv("IBKR_DB_PASSWORD", "ibkr_local_dev_only"),
        connect_timeout=timeout,
    )


def persist_rows(table_name, rows, fields, key_fields=None):
    if table_name not in TABLE_KEYS:
        raise ValueError(f"Unsupported database table: {table_name}")
    if not database_enabled() or not rows:
        return 0

    fields = tuple(dict.fromkeys(fields))
    keys = tuple(key_fields or TABLE_KEYS[table_name])
    if keys != TABLE_KEYS[table_name]:
        raise ValueError(f"Unexpected conflict keys for {table_name}: {keys}")
    if not set(keys).issubset(fields):
        raise ValueError(f"Database fields for {table_name} must include keys {keys}")
    if any(not field.isidentifier() for field in fields):
        raise ValueError(f"Invalid database field name in {table_name}")

    definitions = [
        sql.SQL("{} {}{}").format(
            sql.Identifier(field),
            sql.SQL(_column_type(field)),
            sql.SQL(" NOT NULL" if field in keys else ""),
        )
        for field in fields
    ]
    primary_key = sql.SQL(", ").join(map(sql.Identifier, keys))
    create_table = sql.SQL("CREATE TABLE IF NOT EXISTS {} ({}, PRIMARY KEY ({}))").format(
        sql.Identifier(table_name),
        sql.SQL(", ").join(definitions),
        primary_key,
    )
    add_columns = [
        sql.SQL("ALTER TABLE {} ADD COLUMN IF NOT EXISTS {} {}").format(
            sql.Identifier(table_name),
            sql.Identifier(field),
            sql.SQL(_column_type(field)),
        )
        for field in fields
    ]
    column_sql = sql.SQL(", ").join(map(sql.Identifier, fields))
    placeholders = sql.SQL(", ").join(sql.Placeholder() for _ in fields)
    conflict_keys = sql.SQL(", ").join(map(sql.Identifier, keys))
    updates = [field for field in fields if field not in keys]
    if updates:
        conflict_action = sql.SQL("DO UPDATE SET {}").format(
            sql.SQL(", ").join(
                sql.SQL("{} = EXCLUDED.{}").format(sql.Identifier(field), sql.Identifier(field))
                for field in updates
            )
        )
    else:
        conflict_action = sql.SQL("DO NOTHING")
    insert = sql.SQL(
        "INSERT INTO {} ({}) VALUES ({}) ON CONFLICT ({}) {}"
    ).format(
        sql.Identifier(table_name),
        column_sql,
        placeholders,
        conflict_keys,
        conflict_action,
    )
    values = [
        tuple(_normalise_value(field, row.get(field)) for field in fields)
        for row in rows
    ]

    with _connect() as connection:
        with connection.cursor() as cursor:
            cursor.execute(create_table)
            for statement in add_columns:
                cursor.execute(statement)
            cursor.executemany(insert, values)
            # Create indexes for faster report queries
            _create_indexes_if_needed(cursor, table_name, keys)
    return len(values)


def _create_indexes_if_needed(cursor, table_name, keys):
    """Create performance indexes for watchlist and breadth queries"""
    # Indexes for fast lookups on (symbol, trade_date) for reports
    if table_name in {"watchlist_daily", "breadth_daily_members"}:
        # Index: (trade_date, symbol) for quick daily report filtering
        index_name = f"idx_{table_name}_date_symbol"
        create_index = sql.SQL(
            "CREATE INDEX IF NOT EXISTS {} ON {} (trade_date DESC, symbol)"
        ).format(sql.Identifier(index_name), sql.Identifier(table_name))
        cursor.execute(create_index)
    
    # Index for skew data: (symbol, captured_at_utc) for time-series queries
    if table_name == "option_quotes":
        index_name = "idx_option_quotes_symbol_time"
        create_index = sql.SQL(
            "CREATE INDEX IF NOT EXISTS {} ON {} (symbol, captured_at_utc DESC)"
        ).format(sql.Identifier(index_name), sql.Identifier(table_name))
        cursor.execute(create_index)
