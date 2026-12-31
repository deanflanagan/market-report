import argparse
import csv
import fcntl
import math
import os
import statistics
import sys
from collections import defaultdict
from datetime import date, datetime, timedelta, timezone
from pathlib import Path
from zoneinfo import ZoneInfo

import matplotlib

matplotlib.use("Agg")
import matplotlib.dates as mdates
import matplotlib.pyplot as plt

from src.infrastructure.database import persist_rows
from src.analytics.signal_scanner import (
    add_rolling_iv_rank,
    add_rolling_call_skew_stats,
    add_put_skew_percentile_60d,
    add_vrp_metrics,
    classify_signal,
)


SYMBOLS = ("QQQ", "SPY", "AVGO", "SOXX", "FCX", "NTR", "HYG", "LQD", "TLT", "IWM", "UUP")
BENCHMARKS = {"QQQ": "SPY", "AVGO": "SOXX"}
MIN_HISTORY_DAYS = 20
ET = ZoneInfo("America/New_York")
DEFAULT_RAW = Path("data/skew_history.csv")
DEFAULT_OUTPUT = Path("data")
SUMMARY_FIELDS = [
    "sweep_id",
    "sweep_at_utc",
    "trade_date",
    "symbol",
    "expiration",
    "dte",
    "tenor_bucket",
    "spot",
    "atm_strike",
    "atm_iv_pct",
    "put_25d_iv_pct",
    "put_25d_strike",
    "put_25d_delta",
    "call_25d_iv_pct",
    "call_25d_strike",
    "call_25d_delta",
    "put_skew_pts",
    "call_skew_pts",
    "rr_25d_pts",
    "benchmark_symbol",
    "benchmark_put_skew_pts",
    "excess_put_skew_pts",
    "underlying_iv_pct",
    "underlying_iv_source",
    "historical_volatility_pct",
    "historical_volatility_source",
    "iv_hv_spread_pts",
    "iv_hv_ratio",
    "chain_median_spread_pct",
    "wing_median_spread_pct",
    "liquidity_flag",
    "contracts_deduplicated",
    "atm_iv_35d_pct",
    "atm_iv_70d_pct",
    "term_slope_atm_iv_pts",
    "put_skew_35d_pts",
    "put_skew_70d_pts",
    "term_slope_put_skew_pts",
]
DAILY_FIELDS = [
    "trade_date",
    "symbol",
    "expiration",
    "dte",
    "tenor_bucket",
    "latest_sweep_id",
    "sweeps_in_day",
    *SUMMARY_FIELDS[7:],
    "put_skew_rank_20d",
    "put_skew_zscore_20d",
    "iv_rank_60d",
    "iv_rank_60d_days_available",
    "call_skew_rank_60d",
    "call_skew_percentile_60d",
    "call_skew_60d_days_available",
    "put_skew_percentile_60d",
    "put_skew_60d_days_available",
    "realized_vol_20d_pct",
    "vrp_pts",
]
def number(value):
    if value is None or value == "":
        return None
    try:
        result = float(value)
    except (TypeError, ValueError):
        return None
    return result if math.isfinite(result) else None


def parse_symbol_list(value):
    symbols = tuple(
        dict.fromkeys(
            symbol.strip().upper()
            for symbol in value.split(",")
            if symbol.strip()
        )
    )
    if not symbols:
        raise argparse.ArgumentTypeError("provide at least one ticker symbol")
    if any(
        not all(char.isalnum() or char in ".-" for char in symbol)
        for symbol in symbols
    ):
        raise argparse.ArgumentTypeError(
            "ticker symbols may contain only letters, numbers, periods, and hyphens"
        )
    return symbols


def parse_datetime(value):
    if not value:
        return None
    try:
        parsed = datetime.fromisoformat(value.replace("Z", "+00:00"))
    except ValueError:
        return None
    if parsed.tzinfo is None:
        return parsed.replace(tzinfo=timezone.utc)
    return parsed


def is_missing(value):
    return value is None or value == "" or value in ("NA", "N/A", "null", "None")


def read_raw_rows(path):
    if not path.exists():
        raise FileNotFoundError(f"Raw quote CSV does not exist: {path}")
    with path.open(newline="", encoding="utf-8") as source:
        fcntl.flock(source.fileno(), fcntl.LOCK_SH)
        rows = list(csv.DictReader(source))
        fcntl.flock(source.fileno(), fcntl.LOCK_UN)
    return rows


def read_raw_rows_from_db():
    """Read latest option quotes from PostgreSQL (option_quotes table)"""
    try:
        from src.infrastructure.database import _connect
    except ImportError:
        return []
    
    try:
        with _connect() as conn:
            with conn.cursor() as cursor:
                # Get all option_quotes records, ordered by capture time (latest first)
                # Dynamically fetch all columns from the table
                cursor.execute("""
                    SELECT *
                    FROM option_quotes
                    ORDER BY captured_at_utc DESC
                """)
                
                # Get column names from cursor description
                column_names = [desc[0] for desc in cursor.description]
                
                # Convert rows to dictionaries
                rows = []
                for record in cursor.fetchall():
                    row = dict(zip(column_names, record))
                    # Normalize datetime/date fields to ISO format strings
                    for key, value in row.items():
                        if hasattr(value, 'isoformat'):
                            row[key] = value.isoformat()
                    rows.append(row)
                return rows
    except Exception as exc:
        print(f"Warning: Failed to read from database: {exc}", file=sys.stderr)
        return []


def assign_sweeps(raw_rows, gap_minutes):
    eligible = []
    timestamps = set()
    skipped = 0
    for raw in raw_rows:
        if raw.get("symbol") not in SYMBOLS:
            continue
        captured_at = parse_datetime(raw.get("captured_at_utc"))
        if captured_at is None:
            skipped += 1
            continue
        if raw.get("status") not in ("", "ok", None):
            continue
        if raw.get("error"):
            continue
        timestamps.add(captured_at)
        eligible.append((raw, captured_at))

    sweep_for_time = {}
    previous = None
    sweep_index = 0
    sweep_start = None
    gap = timedelta(minutes=gap_minutes)
    for captured_at in sorted(timestamps):
        if previous is None or captured_at - previous > gap:
            sweep_index += 1
            sweep_start = captured_at
        sweep_for_time[captured_at] = (f"{sweep_start.isoformat()}#{sweep_index}", sweep_start)
        previous = captured_at

    decorated = []
    for raw, captured_at in eligible:
        sweep_id, sweep_start = sweep_for_time[captured_at]
        quote_at = parse_datetime(raw.get("quote_updated_at_utc")) or captured_at
        trade_date = captured_at.astimezone(ET).date().isoformat()
        decorated.append(
            {
                **raw,
                "_capture_at": captured_at,
                "_quote_at": quote_at,
                "_sweep_id": sweep_id,
                "_sweep_start": sweep_start,
                "_trade_date": trade_date,
            }
        )
    return decorated, skipped


def deduplicate_rows(rows):
    grouped = defaultdict(list)
    for row in rows:
        strike = number(row.get("strike"))
        dte = number(row.get("dte"))
        if strike is None:
            continue
        expiration = (row.get("expiration") or "").strip()
        if not expiration:
            continue
        if dte is None:
            expiry_date = datetime.strptime(expiration, "%Y%m%d").date()
            dte = (expiry_date - datetime.fromisoformat(row["_trade_date"]).date()).days
        key = (
            row["_sweep_id"],
            row["symbol"],
            expiration,
            int(dte),
            row.get("right", "").upper(),
            strike,
        )
        grouped[key].append(row)

    deduplicated = []
    for key, duplicates in grouped.items():
        duplicates.sort(key=lambda row: row["_quote_at"])
        latest = dict(duplicates[-1])
        for field in duplicates[-1]:
            if field.startswith("_") or not is_missing(latest.get(field)):
                continue
            for older in reversed(duplicates[:-1]):
                if not is_missing(older.get(field)):
                    latest[field] = older[field]
                    break
        latest["_dte"] = key[3]
        deduplicated.append(latest)
    return deduplicated


def row_iv(row):
    model_iv = number(row.get("model_implied_volatility"))
    if model_iv is not None and model_iv > 0:
        return model_iv
    quote_iv = number(row.get("quote_implied_volatility"))
    if quote_iv is not None and quote_iv > 0:
        return quote_iv
    bid_iv = number(row.get("bid_implied_volatility"))
    ask_iv = number(row.get("ask_implied_volatility"))
    if bid_iv is not None and ask_iv is not None and bid_iv > 0 and ask_iv > 0:
        return (bid_iv + ask_iv) / 2
    last_iv = number(row.get("last_implied_volatility"))
    if last_iv is not None and last_iv > 0:
        return last_iv
    return None


def row_delta(row):
    model_delta = number(row.get("model_delta"))
    if model_delta is not None:
        return model_delta
    last_delta = number(row.get("last_delta"))
    if last_delta is not None:
        return last_delta
    bid_delta = number(row.get("bid_delta"))
    ask_delta = number(row.get("ask_delta"))
    if bid_delta is not None and ask_delta is not None:
        return (bid_delta + ask_delta) / 2
    return bid_delta if bid_delta is not None else ask_delta


def relative_spread(row):
    bid = number(row.get("bid"))
    ask = number(row.get("ask"))
    if bid is None or ask is None or bid <= 0 or ask <= bid:
        return None
    midpoint = (bid + ask) / 2
    if midpoint <= 0:
        return None
    return (ask - bid) / midpoint * 100


def median_or_none(values):
    valid = [value for value in values if value is not None and math.isfinite(value)]
    return statistics.median(valid) if valid else None


def closest_delta(rows, right):
    eligible = []
    for row in rows:
        if row.get("right", "").upper() != right:
            continue
        iv = row_iv(row)
        delta = row_delta(row)
        if iv is None or delta is None:
            continue
        eligible.append((abs(abs(delta) - 0.25), row, iv, delta))
    return min(eligible, key=lambda item: item[0]) if eligible else None


def tenor_bucket(dte):
    if dte is None:
        return ""
    distances = [(abs(dte - target), target) for target in (35, 70)]
    distance, target = min(distances)
    return f"{target}DTE" if distance <= 10 else "other"


def summarize_chain(group, tight_spread, moderate_spread):
    first = group[0]
    symbol = first["symbol"]
    expiration = first["expiration"]
    dte = first["_dte"]
    spot = median_or_none([number(row.get("underlying_price")) for row in group])

    iv_rows = [(number(row.get("strike")), row_iv(row)) for row in group]
    iv_rows = [(strike, iv) for strike, iv in iv_rows if strike is not None and iv is not None]
    atm_strike = None
    atm_iv = None
    if spot is not None and iv_rows:
        atm_strike = min({strike for strike, _ in iv_rows}, key=lambda strike: abs(strike - spot))
        atm_iv = median_or_none([iv for strike, iv in iv_rows if strike == atm_strike])

    put_25d = closest_delta(group, "P")
    call_25d = closest_delta(group, "C")
    put_iv = put_25d[2] if put_25d else None
    call_iv = call_25d[2] if call_25d else None
    put_skew = (put_iv - atm_iv) * 100 if put_iv is not None and atm_iv is not None else None
    call_skew = (call_iv - atm_iv) * 100 if call_iv is not None and atm_iv is not None else None
    rr_25d = (call_iv - put_iv) * 100 if call_iv is not None and put_iv is not None else None

    underlying_iv = median_or_none(
        [number(row.get("underlying_implied_volatility")) for row in group]
    )
    underlying_iv_source = "underlying" if underlying_iv is not None else ""
    if underlying_iv is None:
        underlying_iv = atm_iv
        underlying_iv_source = "atm_fallback" if atm_iv is not None else ""

    historical_volatility = median_or_none(
        [number(row.get("underlying_historical_volatility")) for row in group]
    )
    historical_volatility_source = (
        "underlying" if historical_volatility is not None else ""
    )
    if historical_volatility is None:
        historical_volatility = median_or_none(
            [number(row.get("quote_historical_volatility")) for row in group]
        )
        historical_volatility_source = (
            "quote_fallback" if historical_volatility is not None else ""
        )

    iv_hv_spread = (
        (underlying_iv - historical_volatility) * 100
        if underlying_iv is not None and historical_volatility is not None
        else None
    )
    iv_hv_ratio = (
        underlying_iv / historical_volatility
        if underlying_iv is not None and historical_volatility not in (None, 0)
        else None
    )
    chain_spread = median_or_none([relative_spread(row) for row in group])
    wing_spread = median_or_none(
        [
            relative_spread(selection[1])
            for selection in (put_25d, call_25d)
            if selection is not None
        ]
    )
    flag_spread = chain_spread if chain_spread is not None else wing_spread
    if flag_spread is None:
        liquidity_flag = "NA"
    elif flag_spread <= tight_spread:
        liquidity_flag = "tight"
    elif flag_spread <= moderate_spread:
        liquidity_flag = "moderate"
    else:
        liquidity_flag = "wide"

    return {
        "sweep_id": first["_sweep_id"],
        "sweep_at_utc": first["_sweep_start"].isoformat(),
        "trade_date": first["_trade_date"],
        "symbol": symbol,
        "expiration": expiration,
        "dte": dte,
        "tenor_bucket": tenor_bucket(dte),
        "spot": spot,
        "atm_strike": atm_strike,
        "atm_iv_pct": atm_iv * 100 if atm_iv is not None else None,
        "put_25d_iv_pct": put_iv * 100 if put_iv is not None else None,
        "put_25d_strike": put_25d[1].get("strike") if put_25d else None,
        "put_25d_delta": put_25d[3] if put_25d else None,
        "call_25d_iv_pct": call_iv * 100 if call_iv is not None else None,
        "call_25d_strike": call_25d[1].get("strike") if call_25d else None,
        "call_25d_delta": call_25d[3] if call_25d else None,
        "put_skew_pts": put_skew,
        "call_skew_pts": call_skew,
        "rr_25d_pts": rr_25d,
        "benchmark_symbol": "",
        "benchmark_put_skew_pts": None,
        "excess_put_skew_pts": None,
        "underlying_iv_pct": underlying_iv * 100 if underlying_iv is not None else None,
        "underlying_iv_source": underlying_iv_source,
        "historical_volatility_pct": (
            historical_volatility * 100 if historical_volatility is not None else None
        ),
        "historical_volatility_source": historical_volatility_source,
        "iv_hv_spread_pts": iv_hv_spread,
        "iv_hv_ratio": iv_hv_ratio,
        "chain_median_spread_pct": chain_spread,
        "wing_median_spread_pct": wing_spread,
        "liquidity_flag": liquidity_flag,
        "contracts_deduplicated": len(group),
        "atm_iv_35d_pct": None,
        "atm_iv_70d_pct": None,
        "term_slope_atm_iv_pts": None,
        "put_skew_35d_pts": None,
        "put_skew_70d_pts": None,
        "term_slope_put_skew_pts": None,
    }


def add_benchmark_excess(rows, join_fields):
    lookup = {
        tuple(row.get(field) for field in join_fields) + (row["symbol"],): row
        for row in rows
    }
    for row in rows:
        benchmark = BENCHMARKS.get(row["symbol"])
        if benchmark is None:
            continue
        row["benchmark_symbol"] = benchmark
        other = lookup.get(
            tuple(row.get(field) for field in join_fields) + (benchmark,)
        )
        if other is not None:
            row["benchmark_put_skew_pts"] = other.get("put_skew_pts")
            if row.get("put_skew_pts") is not None and other.get("put_skew_pts") is not None:
                row["excess_put_skew_pts"] = (
                    row["put_skew_pts"] - other["put_skew_pts"]
                )


def add_term_slopes(rows, group_fields):
    grouped = defaultdict(list)
    for row in rows:
        grouped[tuple(row.get(field) for field in group_fields)].append(row)
    for group in grouped.values():
        selected = {}
        for target in (35, 70):
            options = [
                row
                for row in group
                if row.get("dte") is not None and abs(row["dte"] - target) <= 10
            ]
            if options:
                selected[target] = min(options, key=lambda row: abs(row["dte"] - target))
        row_35 = selected.get(35)
        row_70 = selected.get(70)
        for row in group:
            row["atm_iv_35d_pct"] = row_35.get("atm_iv_pct") if row_35 else None
            row["atm_iv_70d_pct"] = row_70.get("atm_iv_pct") if row_70 else None
            row["put_skew_35d_pts"] = row_35.get("put_skew_pts") if row_35 else None
            row["put_skew_70d_pts"] = row_70.get("put_skew_pts") if row_70 else None
            if row_35 and row_70:
                atm_35 = row_35.get("atm_iv_pct")
                atm_70 = row_70.get("atm_iv_pct")
                skew_35 = row_35.get("put_skew_pts")
                skew_70 = row_70.get("put_skew_pts")
                row["term_slope_atm_iv_pts"] = (
                    atm_70 - atm_35 if atm_35 is not None and atm_70 is not None else None
                )
                row["term_slope_put_skew_pts"] = (
                    skew_70 - skew_35
                    if skew_35 is not None and skew_70 is not None
                    else None
                )


def build_capture_summaries(rows, tight_spread, moderate_spread):
    grouped = defaultdict(list)
    for row in rows:
        expiration = (row.get("expiration") or "").strip()
        right = (row.get("right") or "").upper()
        if not expiration or right not in ("C", "P"):
            continue
        key = (row["_sweep_id"], row["symbol"], expiration, row["_dte"])
        grouped[key].append(row)

    summaries = [
        summarize_chain(group, tight_spread, moderate_spread)
        for group in grouped.values()
    ]
    summaries.sort(
        key=lambda row: (
            row["sweep_at_utc"],
            row["symbol"],
            row["expiration"],
            row["dte"],
        )
    )
    add_benchmark_excess(summaries, ("sweep_id", "expiration", "dte"))
    add_term_slopes(summaries, ("sweep_id", "symbol"))
    return summaries


def build_daily_summaries(capture_summaries):
    grouped = defaultdict(list)
    for row in capture_summaries:
        grouped[(row["trade_date"], row["symbol"], row["expiration"], row["dte"])].append(row)
    daily = []
    for (trade_date, symbol, expiration, dte), rows in grouped.items():
        latest = max(rows, key=lambda row: row["sweep_at_utc"])
        daily.append(
            {
                **latest,
                "latest_sweep_id": latest["sweep_id"],
                "sweeps_in_day": len({row["sweep_id"] for row in rows}),
            }
        )
    daily.sort(
        key=lambda row: (
            row["trade_date"],
            row["symbol"],
            row["expiration"],
            row["dte"],
        )
    )
    add_benchmark_excess(daily, ("trade_date", "expiration", "dte"))
    add_term_slopes(daily, ("trade_date", "symbol"))
    add_rolling_skew_stats(daily, MIN_HISTORY_DAYS)
    # Add new signal metrics (60-day history)
    add_rolling_iv_rank(daily, min_history_days=60, tenor_bucket="35DTE")
    add_rolling_call_skew_stats(daily, min_history_days=60, tenor_bucket="35DTE")
    add_put_skew_percentile_60d(daily, min_history_days=60, tenor_bucket="35DTE")
    return daily


def add_rolling_skew_stats(rows, min_history_days):
    groups = defaultdict(list)
    for row in rows:
        row["put_skew_rank_20d"] = None
        row["put_skew_zscore_20d"] = None
        bucket = row.get("tenor_bucket")
        if bucket in ("35DTE", "70DTE") and row.get("put_skew_pts") is not None:
            groups[(row["symbol"], bucket)].append(row)

    for grouped_rows in groups.values():
        by_date = defaultdict(list)
        for row in grouped_rows:
            by_date[row["trade_date"]].append(row)
        observations = []
        for trade_date, same_day_rows in by_date.items():
            target = 35 if same_day_rows[0]["tenor_bucket"] == "35DTE" else 70
            chosen = min(same_day_rows, key=lambda row: abs(row["dte"] - target))
            observations.append(chosen)
        observations.sort(key=lambda row: row["trade_date"])

        for index, row in enumerate(observations):
            window = observations[max(0, index - min_history_days + 1) : index + 1]
            if len(window) < min_history_days:
                continue
            values = [item["put_skew_pts"] for item in window]
            current = row["put_skew_pts"]
            row["put_skew_rank_20d"] = (
                sum(value <= current for value in values) / len(values) * 100
            )
            deviation = statistics.pstdev(values)
            row["put_skew_zscore_20d"] = (
                (current - statistics.mean(values)) / deviation if deviation else 0.0
            )


def write_csv(path, rows, fields):
    path.parent.mkdir(parents=True, exist_ok=True)
    temporary = path.with_suffix(path.suffix + ".tmp")
    with temporary.open("w", newline="", encoding="utf-8") as output:
        writer = csv.DictWriter(output, fieldnames=fields, extrasaction="ignore")
        writer.writeheader()
        writer.writerows(rows)
        output.flush()
        os.fsync(output.fileno())
    temporary.replace(path)


def choose_tenor_rows(rows, target):
    choices = defaultdict(list)
    for row in rows:
        if row.get("dte") is not None and abs(row["dte"] - target) <= 10:
            choices[(row["trade_date"], row["symbol"])].append(row)
    return [
        min(options, key=lambda row: abs(row["dte"] - target))
        for options in choices.values()
    ]


def plot_benchmark_comparisons(daily_rows, output_dir):
    fig, axes = plt.subplots(1, 2, figsize=(13, 5), sharey=True)
    for axis, (target, benchmark) in zip(axes, (("QQQ", "SPY"), ("AVGO", "SOXX"))):
        rows = choose_tenor_rows(daily_rows, 35)
        for symbol in (target, benchmark):
            series = sorted(
                (row for row in rows if row["symbol"] == symbol),
                key=lambda row: row["trade_date"],
            )
            values = [row for row in series if row.get("put_skew_pts") is not None]
            if values:
                axis.plot(
                    [datetime.fromisoformat(row["trade_date"]) for row in values],
                    [row["put_skew_pts"] for row in values],
                    marker="o",
                    label=symbol,
                )
        axis.set_title(f"{target} vs {benchmark} — 35-DTE 25Δ put skew")
        axis.set_xlabel("Trading date")
        axis.grid(True, alpha=0.25)
        axis.legend()
        axis.xaxis.set_major_formatter(mdates.DateFormatter("%m-%d"))
    axes[0].set_ylabel("Put skew (IV points vs ATM)")
    fig.tight_layout()
    fig.savefig(output_dir / "skew_benchmarks.png", dpi=140)
    plt.close(fig)


def plot_standalone(daily_rows, output_dir):
    fig, axes = plt.subplots(1, 2, figsize=(13, 5), sharey=True)
    rows = choose_tenor_rows(daily_rows, 35)
    for axis, symbol in zip(axes, ("FCX", "NTR")):
        series = sorted(
            (row for row in rows if row["symbol"] == symbol),
            key=lambda row: row["trade_date"],
        )
        for field, label in (
            ("put_skew_pts", "25Δ put skew"),
            ("call_skew_pts", "25Δ call skew"),
        ):
            values = [row for row in series if row.get(field) is not None]
            if values:
                axis.plot(
                    [datetime.fromisoformat(row["trade_date"]) for row in values],
                    [row[field] for row in values],
                    marker="o",
                    label=label,
                )
        axis.set_title(f"{symbol} standalone skew — 35 DTE")
        axis.set_xlabel("Trading date")
        axis.grid(True, alpha=0.25)
        axis.legend()
        axis.xaxis.set_major_formatter(mdates.DateFormatter("%m-%d"))
    axes[0].set_ylabel("Skew (IV points vs ATM)")
    fig.tight_layout()
    fig.savefig(output_dir / "standalone_skew.png", dpi=140)
    plt.close(fig)


def plot_term_structure(daily_rows, output_dir):
    if not daily_rows:
        return
    latest_date = max(row["trade_date"] for row in daily_rows)
    latest_rows = [row for row in daily_rows if row["trade_date"] == latest_date]
    by_symbol = defaultdict(list)
    for row in latest_rows:
        by_symbol[row["symbol"]].append(row)

    symbols = [symbol for symbol in SYMBOLS if symbol in by_symbol]
    x = list(range(len(symbols)))
    width = 0.36
    fig, axes = plt.subplots(1, 2, figsize=(14, 5))
    for axis, field, title, ylabel in (
        (axes[0], "atm_iv_pct", "ATM implied volatility", "IV (%)"),
        (axes[1], "put_skew_pts", "25Δ put skew", "IV points vs ATM"),
    ):
        for offset, target in ((-width / 2, 35), (width / 2, 70)):
            values = []
            for symbol in symbols:
                options = [
                    row
                    for row in by_symbol[symbol]
                    if row.get("dte") is not None and abs(row["dte"] - target) <= 10
                ]
                chosen = (
                    min(options, key=lambda row: abs(row["dte"] - target))
                    if options
                    else None
                )
                values.append(chosen.get(field) if chosen else None)
            axis.bar(
                [position + offset for position in x],
                [value if value is not None else 0 for value in values],
                width,
                label=f"{target} DTE",
            )
            for position, value in zip(x, values):
                if value is None:
                    axis.text(position + offset, 0, "NA", ha="center", va="bottom", fontsize=8)
        axis.set_title(title)
        axis.set_ylabel(ylabel)
        axis.set_xticks(x, symbols)
        axis.grid(True, axis="y", alpha=0.25)
        axis.legend()
    fig.suptitle(f"Monthly term comparison — {latest_date}")
    fig.tight_layout()
    fig.savefig(output_dir / "term_structure.png", dpi=140)
    plt.close(fig)


def plot_sweep_trends(capture_rows, output_dir):
    column_count = 3
    row_count = math.ceil(len(SYMBOLS) / column_count)
    fig, axes = plt.subplots(
        row_count,
        column_count,
        figsize=(15, 4 * row_count),
        sharex=True,
        squeeze=False,
    )
    rows = [row for row in capture_rows if row.get("dte") is not None]
    for axis, symbol in zip(axes.flat, SYMBOLS):
        candidates = [
            row
            for row in rows
            if row["symbol"] == symbol
            and abs(row["dte"] - 35) <= 10
            and row.get("put_skew_pts") is not None
        ]
        candidates.sort(key=lambda row: row["sweep_at_utc"])
        if candidates:
            axis.plot(
                [parse_datetime(row["sweep_at_utc"]).astimezone(ET) for row in candidates],
                [row["put_skew_pts"] for row in candidates],
                marker=".",
                linewidth=1,
            )
        axis.set_title(f"{symbol} 35-DTE put skew")
        axis.set_ylabel("IV pts")
        axis.grid(True, alpha=0.25)
        axis.xaxis.set_major_formatter(mdates.DateFormatter("%m-%d %H:%M", tz=ET))
    for axis in list(axes.flat)[len(SYMBOLS):]:
        axis.set_visible(False)
    for axis in axes[-1, :]:
        axis.set_xlabel("Eastern time")
    fig.tight_layout()
    fig.savefig(output_dir / "skew_trends.png", dpi=140)
    plt.close(fig)


def plot_iv_percentile_heatmap(daily_rows, output_dir):
    """
    Plot IV Percentile (60-day) as a heatmap: tickers (y-axis) vs trading dates (x-axis).
    """
    if not daily_rows:
        return
    
    rows_35dte = [
        r for r in daily_rows 
        if r.get("tenor_bucket") == "35DTE" and r.get("iv_rank_60d") is not None
    ]
    if not rows_35dte:
        return
    
    by_symbol = defaultdict(lambda: defaultdict(lambda: None))
    dates_set = set()
    
    for row in rows_35dte:
        symbol = row["symbol"]
        trade_date = row["trade_date"]
        iv_rank = row["iv_rank_60d"]
        dates_set.add(trade_date)
        by_symbol[symbol][trade_date] = iv_rank
    
    dates_sorted = sorted(dates_set)
    symbols_to_plot = sorted([s for s in by_symbol.keys() if by_symbol[s]])
    
    if not dates_sorted or not symbols_to_plot:
        return
    
    data = []
    for symbol in symbols_to_plot:
        row_data = [by_symbol[symbol].get(d, None) for d in dates_sorted]
        data.append(row_data)
    
    fig, axis = plt.subplots(figsize=(14, 6))
    im = axis.imshow(
        data, cmap="RdYlGn", aspect="auto", vmin=0, vmax=100, interpolation="nearest"
    )
    
    axis.set_xticks(range(len(dates_sorted)))
    axis.set_xticklabels(
        [datetime.fromisoformat(d).strftime("%m-%d") for d in dates_sorted],
        rotation=45, ha="right"
    )
    axis.set_yticks(range(len(symbols_to_plot)))
    axis.set_yticklabels(symbols_to_plot)
    
    axis.set_title("IV Percentile Rank (60-day) — 35 DTE", fontsize=12, fontweight="bold")
    axis.set_xlabel("Trading Date")
    axis.set_ylabel("Symbol")
    
    cbar = plt.colorbar(im, ax=axis)
    cbar.set_label("IV Percentile (0-100)", rotation=270, labelpad=20)
    
    for i, symbol in enumerate(symbols_to_plot):
        for j, date in enumerate(dates_sorted):
            value = data[i][j]
            if value is not None:
                text_color = "white" if value < 50 else "black"
                axis.text(j, i, f"{value:.0f}", ha="center", va="center", 
                         color=text_color, fontsize=8, fontweight="bold")
    
    fig.tight_layout()
    fig.savefig(output_dir / "iv_percentile_heatmap.png", dpi=140)
    plt.close(fig)


def plot_volatility_cone(daily_rows, output_dir):
    """
    Plot Volatility Cone: IV distribution vs current IV for each symbol (35 DTE).
    """
    if not daily_rows:
        return
    
    rows_35dte = [
        r for r in daily_rows 
        if r.get("tenor_bucket") == "35DTE" and r.get("atm_iv_pct") is not None
    ]
    if not rows_35dte:
        return
    
    symbols_to_plot = sorted(list({r["symbol"] for r in rows_35dte}))
    if not symbols_to_plot:
        return
    
    num_subplots = len(symbols_to_plot)
    num_cols = 3
    num_rows = math.ceil(num_subplots / num_cols)
    fig, axes = plt.subplots(num_rows, num_cols, figsize=(15, 4 * num_rows))
    
    # Flatten axes properly
    if num_rows == 1 and num_cols == 1:
        axes_flat = [axes]
    elif num_rows == 1 or num_cols == 1:
        axes_flat = list(axes.flat)
    else:
        axes_flat = list(axes.flat)
    
    for axis, symbol in zip(axes_flat, symbols_to_plot):
        symbol_rows = sorted(
            [r for r in rows_35dte if r["symbol"] == symbol],
            key=lambda r: r.get("trade_date", "")
        )
        
        if not symbol_rows or len(symbol_rows) < 20:
            axis.text(0.5, 0.5, f"{symbol}\nInsuff data (<20d)",
                     ha="center", va="center", fontsize=10, color="red")
            axis.set_title(f"{symbol}", fontweight="bold")
            axis.set_xlim(0, 1)
            axis.set_ylim(0, 1)
            axis.axis("off")
            continue
        
        iv_values = [r.get("atm_iv_pct") for r in symbol_rows if r.get("atm_iv_pct") is not None]
        if not iv_values or len(iv_values) < 5:
            axis.text(0.5, 0.5, f"{symbol}\nNo IV data", ha="center", va="center", fontsize=10)
            axis.set_title(f"{symbol}", fontweight="bold")
            axis.axis("off")
            continue
        
        iv_sorted = sorted(iv_values)
        pcts = [
            iv_sorted[int(0.10 * len(iv_sorted))],
            iv_sorted[int(0.25 * len(iv_sorted))],
            iv_sorted[int(0.50 * len(iv_sorted))],
            iv_sorted[int(0.75 * len(iv_sorted))],
            iv_sorted[int(0.90 * len(iv_sorted))],
        ]
        
        current_iv = symbol_rows[-1].get("atm_iv_pct")
        x_pos = 0.5
        
        axis.plot([x_pos] * 2, [pcts[0], pcts[4]], "b-", linewidth=2, label="10-90%ile")
        axis.plot([x_pos] * 2, [pcts[1], pcts[3]], "g-", linewidth=4, label="25-75%ile")
        axis.plot(x_pos, pcts[2], "ko", markersize=8, label="Median")
        
        if current_iv is not None:
            axis.plot(x_pos, current_iv, "r*", markersize=20, label="Current IV")
            pct_rank = sum(v <= current_iv for v in iv_sorted) / len(iv_sorted) * 100
            axis.text(0.75, current_iv, f"{pct_rank:.0f}%", fontsize=9, color="red", fontweight="bold")
        
        axis.set_xlim(0, 1)
        axis.set_ylim(min(iv_sorted) * 0.9, max(iv_sorted) * 1.1)
        axis.set_xticks([])
        axis.set_ylabel("IV (%)")
        axis.set_title(f"{symbol} — IV Cone (35 DTE, {len(symbol_rows)}d)", fontweight="bold")
        axis.grid(True, alpha=0.3)
        axis.legend(fontsize=8, loc="upper left")
    
    # Hide unused subplots
    for axis in axes_flat[len(symbols_to_plot):]:
        axis.axis("off")
    
    fig.tight_layout()
    fig.savefig(output_dir / "volatility_cone.png", dpi=140)
    plt.close(fig)




def generate_charts(capture_rows, daily_rows, output_dir):
    output_dir.mkdir(parents=True, exist_ok=True)
    plot_benchmark_comparisons(daily_rows, output_dir)
    plot_standalone(daily_rows, output_dir)
    plot_term_structure(daily_rows, output_dir)
    plot_sweep_trends(capture_rows, output_dir)
    plot_iv_percentile_heatmap(daily_rows, output_dir)
    plot_volatility_cone(daily_rows, output_dir)


def display_number(value, decimals=2):
    return f"{value:.{decimals}f}" if isinstance(value, (int, float)) else "NA"


def print_latest_table(rows):
    if not rows:
        print("No active-symbol summaries to display.")
        return
    latest_sweep = max(row["sweep_at_utc"] for row in rows)
    latest_rows = sorted(
        (row for row in rows if row["sweep_at_utc"] == latest_sweep),
        key=lambda row: (row["symbol"], row["dte"]),
    )
    print(f"\nLatest capture sweep: {latest_sweep}")
    header = (
        f"{'Symbol':<6} {'Exp':<10} {'DTE':>3} {'Spot':>9} {'ATM IV%':>8} "
        f"{'P25 IV%':>8} {'P Skew':>8} {'C Skew':>8} {'RR25':>8} "
        f"{'ExcessP':>8} {'IV-HV':>8} {'Sprd%':>7} {'Liq':>9}"
    )
    print(header)
    print("-" * len(header))
    for row in latest_rows:
        print(
            f"{row['symbol']:<6} {row['expiration']:<10} {row['dte']:>3} "
            f"{display_number(row['spot']):>9} "
            f"{display_number(row['atm_iv_pct']):>8} "
            f"{display_number(row['put_25d_iv_pct']):>8} "
            f"{display_number(row['put_skew_pts']):>8} "
            f"{display_number(row['call_skew_pts']):>8} "
            f"{display_number(row['rr_25d_pts']):>8} "
            f"{display_number(row['excess_put_skew_pts']):>8} "
            f"{display_number(row['iv_hv_spread_pts']):>8} "
            f"{display_number(row['chain_median_spread_pct']):>7} "
            f"{row['liquidity_flag']:>9}"
        )


def run(args):
    # Try to read from database first (always latest data), fall back to CSV
    raw_rows = read_raw_rows_from_db()
    if not raw_rows:
        print("Reading from CSV file (database not available)", file=sys.stderr)
        raw_rows = read_raw_rows(args.input)
    
    decorated, skipped_timestamps = assign_sweeps(raw_rows, args.sweep_gap_minutes)
    deduplicated = deduplicate_rows(decorated)
    capture_rows = build_capture_summaries(
        deduplicated,
        args.tight_spread_pct,
        args.moderate_spread_pct,
    )
    daily_rows = build_daily_summaries(capture_rows)
    write_csv(args.output_dir / "skew_summary.csv", capture_rows, SUMMARY_FIELDS)
    write_csv(args.output_dir / "skew_daily_summary.csv", daily_rows, DAILY_FIELDS)
    persist_rows("skew_summary", capture_rows, SUMMARY_FIELDS)
    persist_rows("skew_daily_summary", daily_rows, DAILY_FIELDS)
    generate_charts(capture_rows, daily_rows, args.output_dir)
    print_latest_table(capture_rows)
    print(
        f"\nAnalytics complete: {len(capture_rows)} per-sweep rows, "
        f"{len(daily_rows)} daily rows, {len(deduplicated)} deduplicated contracts."
    )
    print(
        f"Skipped {skipped_timestamps} active-symbol rows without capture timestamps; "
        f"ignored raw symbols outside {', '.join(SYMBOLS)}."
    )
    print(
        f"Wrote {args.output_dir / 'skew_summary.csv'}, "
        f"{args.output_dir / 'skew_daily_summary.csv'}, and charts."
    )


def parse_args():
    parser = argparse.ArgumentParser(description="Summarize IBKR option skew captures.")
    parser.add_argument("--input", type=Path, default=DEFAULT_RAW)
    parser.add_argument("--output-dir", type=Path, default=DEFAULT_OUTPUT)
    parser.add_argument(
        "--symbols",
        type=parse_symbol_list,
        default=(),
        help="additional comma-separated tickers to include beyond the configured core list",
    )
    parser.add_argument(
        "--sweep-gap-minutes",
        type=float,
        default=2.0,
        help="start a new capture sweep after this gap between batch timestamps",
    )
    parser.add_argument("--tight-spread-pct", type=float, default=2.0)
    parser.add_argument("--moderate-spread-pct", type=float, default=5.0)
    args = parser.parse_args()
    if args.sweep_gap_minutes <= 0:
        parser.error("--sweep-gap-minutes must be positive")
    if args.tight_spread_pct < 0 or args.moderate_spread_pct < args.tight_spread_pct:
        parser.error("spread thresholds must be non-negative and moderate >= tight")
    return args


def main():
    args = parse_args()
    global SYMBOLS
    SYMBOLS = tuple(dict.fromkeys((*SYMBOLS, *args.symbols)))
    try:
        run(args)
    except (OSError, ValueError, csv.Error) as exc:
        print(f"Analytics failed: {exc}", file=sys.stderr)
        return 1
    return 0


if __name__ == "__main__":
    sys.exit(main())
