import math
import statistics
from collections import defaultdict
from datetime import date, datetime, timedelta


def number(value):
    """Convert value to float, return None if invalid."""
    if value is None or value == "":
        return None
    try:
        result = float(value)
    except (TypeError, ValueError):
        return None
    return result if math.isfinite(result) else None


def add_rolling_iv_rank(rows, min_history_days=60, tenor_bucket="35DTE"):
    """
    Add iv_rank_60d and iv_percentile_60d to each row.
    Groups by (symbol, tenor_bucket) and computes 60-day percentile rank.
    """
    groups = defaultdict(list)
    for row in rows:
        row["iv_rank_60d"] = None
        row["iv_percentile_60d"] = None
        row["iv_rank_60d_days_available"] = None
        bucket = row.get("tenor_bucket")
        if bucket == tenor_bucket and row.get("atm_iv_pct") is not None:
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
            days_available = len(window)
            row["iv_rank_60d_days_available"] = days_available
            if days_available < min_history_days:
                continue
            values = [item["atm_iv_pct"] for item in window]
            current = row["atm_iv_pct"]
            row["iv_rank_60d"] = (
                sum(value <= current for value in values) / len(values) * 100
            )
            row["iv_percentile_60d"] = row["iv_rank_60d"]


def add_rolling_call_skew_stats(rows, min_history_days=60, tenor_bucket="35DTE"):
    """
    Add call_skew_rank_60d and call_skew_percentile_60d.
    Mirrors put skew stats but for call side.
    """
    groups = defaultdict(list)
    for row in rows:
        row["call_skew_rank_60d"] = None
        row["call_skew_percentile_60d"] = None
        row["call_skew_60d_days_available"] = None
        bucket = row.get("tenor_bucket")
        if bucket == tenor_bucket and row.get("call_skew_pts") is not None:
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
            days_available = len(window)
            row["call_skew_60d_days_available"] = days_available
            if days_available < min_history_days:
                continue
            values = [item["call_skew_pts"] for item in window]
            current = row["call_skew_pts"]
            row["call_skew_rank_60d"] = (
                sum(value <= current for value in values) / len(values) * 100
            )
            row["call_skew_percentile_60d"] = row["call_skew_rank_60d"]


def add_put_skew_percentile_60d(rows, min_history_days=60, tenor_bucket="35DTE"):
    """
    Add put_skew_percentile_60d (extend existing put_skew_rank_20d).
    """
    groups = defaultdict(list)
    for row in rows:
        row["put_skew_percentile_60d"] = None
        row["put_skew_60d_days_available"] = None
        bucket = row.get("tenor_bucket")
        if bucket == tenor_bucket and row.get("put_skew_pts") is not None:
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
            days_available = len(window)
            row["put_skew_60d_days_available"] = days_available
            if days_available < min_history_days:
                continue
            values = [item["put_skew_pts"] for item in window]
            current = row["put_skew_pts"]
            row["put_skew_percentile_60d"] = (
                sum(value <= current for value in values) / len(values) * 100
            )


def compute_realized_volatility(daily_rows, ticker, periods=20):
    """
    Compute realized volatility using close-to-close returns.
    daily_rows: list of dicts with 'symbol', 'spot', 'trade_date'
    Returns: RV as percentage (0-100 scale like IV)
    """
    ticker_rows = sorted(
        [r for r in daily_rows if r.get("symbol") == ticker],
        key=lambda r: r.get("trade_date", ""),
    )
    if len(ticker_rows) < periods:
        return None

    closes = [number(r.get("spot")) for r in ticker_rows[-periods:]]
    closes = [c for c in closes if c is not None]
    if len(closes) < 2:
        return None

    returns = [math.log(closes[i] / closes[i - 1]) for i in range(1, len(closes))]
    if not returns:
        return None

    std_dev = statistics.stdev(returns) if len(returns) > 1 else 0
    rv_annual = std_dev * math.sqrt(252) * 100
    return rv_annual if rv_annual >= 0 else None


def add_vrp_metrics(option_rows, daily_rows):
    """
    Add VRP (Variance Risk Premium) = ATM IV - Realized Vol (20-day).
    """
    daily_by_symbol = defaultdict(list)
    for row in daily_rows:
        ticker = row.get("symbol")
        if ticker:
            daily_by_symbol[ticker].append(row)

    for row in option_rows:
        row["realized_vol_20d_pct"] = None
        row["vrp_pts"] = None

        ticker = row.get("symbol")
        if not ticker or row.get("atm_iv_pct") is None:
            continue

        daily_subset = sorted(
            daily_by_symbol.get(ticker, []), key=lambda r: r.get("trade_date", "")
        )
        rv20 = compute_realized_volatility(daily_subset, ticker, periods=20)
        if rv20 is None:
            continue

        row["realized_vol_20d_pct"] = rv20
        atm_iv = number(row.get("atm_iv_pct"))
        if atm_iv is not None:
            row["vrp_pts"] = atm_iv - rv20


def classify_signal(
    iv_rank, term_slope_pts, put_skew_percentile, call_skew_percentile, vrp_pts
):
    """
    Rules engine: classify ticker into signal label and favorable setups.
    Returns: (signal_label, [setup1, setup2, ...], notes)
    """
    signal_label = "NEUTRAL"
    setups = []
    notes = []

    if iv_rank is None:
        return signal_label, setups, ["No IV history yet"]

    has_rich_vol = iv_rank > 60
    has_cheap_vol = iv_rank < 25
    has_contango = term_slope_pts is not None and term_slope_pts > 0
    has_backwardation = term_slope_pts is not None and term_slope_pts < 0
    has_steep_put_skew = put_skew_percentile is not None and put_skew_percentile > 80
    has_steep_call_skew = (
        call_skew_percentile is not None and call_skew_percentile > 80
    )
    has_positive_vrp = vrp_pts is not None and vrp_pts > 1.5
    has_negative_vrp = vrp_pts is not None and vrp_pts < -1.5

    if has_rich_vol and has_contango and has_positive_vrp:
        signal_label = "RICH VOL"
        setups = ["Short Strangles", "Iron Condors", "Credit Spreads"]
        notes.append(f"IV {iv_rank:.0f}% | VRP +{vrp_pts:.1f}pts")

    elif has_cheap_vol and has_negative_vrp:
        signal_label = "CHEAP VOL"
        setups = ["Long Strangles", "Long Gamma", "Debit Spreads"]
        notes.append(f"IV {iv_rank:.0f}% | VRP {vrp_pts:.1f}pts")

    elif has_backwardation:
        signal_label = "EVENT KINK"
        setups = ["Calendar Spreads", "Diagonal Spreads"]
        notes.append("Front-month elevated; calendar opp")

    elif has_cheap_vol and has_contango:
        signal_label = "QUIET MKT"
        setups = ["ATM Calendars", "Debit Verticals"]
        notes.append(f"IV {iv_rank:.0f}% | Low-cost plays")

    elif has_steep_put_skew and not has_steep_call_skew:
        signal_label = "STEEP PUT SKEW"
        setups = ["Bull Put Spreads", "Skewed Strangles"]
        notes.append(f"Put skew {put_skew_percentile:.0f}% | Tail hedging pricey")

    elif has_steep_call_skew and not has_steep_put_skew:
        signal_label = "STEEP CALL SKEW"
        setups = ["Call Credit Spreads"]
        notes.append(f"Call skew {call_skew_percentile:.0f}% | Bullish bias")

    return signal_label, setups, notes
