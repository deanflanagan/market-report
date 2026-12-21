import argparse
import csv
import fcntl
import math
import os
import statistics
import sys
from collections import defaultdict
from datetime import date, datetime, timedelta
from pathlib import Path
from zoneinfo import ZoneInfo

import matplotlib

matplotlib.use("Agg")
import matplotlib.dates as mdates
import matplotlib.pyplot as plt


ET = ZoneInfo("America/New_York")
WATCHLIST = ("IWM", "HYG", "LQD", "TLT", "UUP")
BENCHMARK = "SPY"
DEFAULT_OUTPUT = Path("data")
DEFAULT_CALENDAR = Path("config/liquidity_calendar.csv")
HISTORY_WINDOW = 252
MIN_IV_HISTORY = 252
STRESS_FIELDS = [
    "trade_date",
    "captured_at_utc",
    "stress_signal_count",
    "liquidity_stress_flag",
    "credit_vs_equity_tone",
    "rates_duration_tone",
    "dollar_funding_tone",
    "median_watchlist_spread_pct",
    "upcoming_liquidity_events",
]
BREADTH_SUMMARY_FIELDS = [
    "trade_date",
    "captured_at_utc",
    "member_count",
    "iv_history_ready_count",
    "pct_near_1y_iv_high",
    "pct_near_1y_iv_low",
    "pct_near_1y_iv_high_5session_avg",
    "pct_near_1y_iv_low_5session_avg",
    "pct_above_200dma",
    "above_200dma_coverage",
    "spy_spot",
    "status",
]


def number(value):
    if value is None or value == "":
        return None
    try:
        result = float(value)
    except (ValueError, TypeError):
        return None
    return result if math.isfinite(result) else None


def is_true(value):
    return value is True or str(value).strip().lower() in ("true", "1", "yes")


def read_csv(path):
    if not path.exists():
        return []
    with path.open(newline="", encoding="utf-8") as source:
        fcntl.flock(source.fileno(), fcntl.LOCK_SH)
        try:
            return list(csv.DictReader(source))
        finally:
            fcntl.flock(source.fileno(), fcntl.LOCK_UN)


def upsert_csv(path, rows, fields, keys, overwrite_fields=()):
    if not rows:
        return
    path.parent.mkdir(parents=True, exist_ok=True)
    lock_path = path.with_suffix(path.suffix + ".lock")
    with lock_path.open("a", encoding="utf-8") as lock_file:
        fcntl.flock(lock_file.fileno(), fcntl.LOCK_EX)
        existing = read_csv(path)
        merged = {
            tuple(row.get(field, "") for field in keys): {
                field: row.get(field, "") for field in fields
            }
            for row in existing
        }
        for row in rows:
            key = tuple(str(row.get(field, "")) for field in keys)
            current = merged.setdefault(key, {field: "" for field in fields})
            for field in fields:
                value = row.get(field)
                if field in overwrite_fields:
                    current[field] = "" if value is None else value
                elif value is not None and value != "":
                    current[field] = value
        temporary = path.with_suffix(path.suffix + ".tmp")
        with temporary.open("w", newline="", encoding="utf-8") as output:
            writer = csv.DictWriter(output, fieldnames=fields, extrasaction="ignore")
            writer.writeheader()
            writer.writerows(merged.values())
            output.flush()
            os.fsync(output.fileno())
        temporary.replace(path)
        fcntl.flock(lock_file.fileno(), fcntl.LOCK_UN)


def csv_fields(path, required_fields):
    existing = []
    if path.exists():
        with path.open(newline="", encoding="utf-8") as source:
            header = next(csv.reader(source), [])
            existing = header
    return list(dict.fromkeys([*existing, *required_fields]))


def member_metrics(member_rows, iv_high_threshold_pct=10.0, iv_low_threshold_pct=10.0):
    by_symbol = defaultdict(list)

    def valid_observation(row):
        status = row.get("status", "")
        return status in ("historical", "ok", "partial") or (
            not status
            and (
                number(row.get("implied_volatility")) is not None
                or number(row.get("spot")) is not None
            )
        )

    trading_dates = sorted(
        {
            row.get("trade_date")
            for row in member_rows
            if row.get("trade_date")
            and row.get("basket", "breadth") == "breadth"
            and valid_observation(row)
        }
    )
    date_indexes = {trade_date: index for index, trade_date in enumerate(trading_dates)}
    for row in member_rows:
        if row.get("symbol") and row.get("basket", "breadth") == "breadth":
            by_symbol[row["symbol"]].append(row)

    updated = []
    for symbol, rows in by_symbol.items():
        rows.sort(key=lambda row: row.get("trade_date", ""))
        by_date = {row.get("trade_date"): row for row in rows}
        for row in rows:
            if row.get("trade_date") not in date_indexes:
                row["iv_history_count"] = 0
                row["near_1y_iv_high"] = None
                row["near_1y_iv_low"] = None
                row["above_200dma"] = None
                updated.append(row)
        for trade_date in trading_dates:
            row = by_date.get(trade_date)
            if row is None:
                continue
            iv = number(row.get("implied_volatility"))
            date_index = date_indexes[trade_date]
            window_dates = trading_dates[max(0, date_index - HISTORY_WINDOW + 1) : date_index + 1]
            window = [
                value
                for day in window_dates
                if (value := number(by_date.get(day, {}).get("implied_volatility"))) is not None
                and value > 0
            ]
            row["iv_history_count"] = len(window)
            row["near_1y_iv_high"] = None
            row["near_1y_iv_low"] = None
            if (
                len(window_dates) >= MIN_IV_HISTORY
                and len(window) >= MIN_IV_HISTORY
                and iv is not None
                and iv > 0
            ):
                high = max(window)
                low = min(window)
                row["near_1y_iv_high"] = iv >= high * (1 - iv_high_threshold_pct / 100)
                row["near_1y_iv_low"] = iv <= low * (1 + iv_low_threshold_pct / 100)
            spot = number(row.get("spot"))
            sma_200 = number(row.get("sma_200"))
            row["above_200dma"] = spot > sma_200 if spot is not None and sma_200 is not None else None
            updated.append(row)
    add_history_metrics(updated)
    return updated


def build_breadth_summaries(member_rows, watch_rows):
    by_date = defaultdict(list)
    for row in member_rows:
        if row.get("basket", "breadth") != "breadth" or row.get("is_benchmark") in ("true", "True", "1"):
            continue
        if row.get("trade_date") and row.get("symbol"):
            by_date[row["trade_date"]].append(row)
    watch_by_key = {
        (row.get("trade_date"), row.get("symbol")): row
        for row in watch_rows
        if row.get("symbol")
    }

    summaries = []
    for trade_date, rows in sorted(by_date.items()):
        iv_ready = [row for row in rows if isinstance(row.get("near_1y_iv_high"), bool)]
        above_ready = [row for row in rows if isinstance(row.get("above_200dma"), bool)]
        pct_high = (
            sum(row["near_1y_iv_high"] for row in iv_ready) / len(iv_ready) * 100
            if iv_ready
            else None
        )
        pct_low = (
            sum(row["near_1y_iv_low"] for row in iv_ready) / len(iv_ready) * 100
            if iv_ready
            else None
        )
        pct_above = (
            sum(row["above_200dma"] for row in above_ready) / len(above_ready) * 100
            if above_ready
            else None
        )
        captured_at = max((row.get("captured_at_utc", "") for row in rows), default="")
        spy = watch_by_key.get((trade_date, BENCHMARK), {})
        summaries.append(
            {
                "trade_date": trade_date,
                "captured_at_utc": captured_at,
                "member_count": len({row["symbol"] for row in rows}),
                "iv_history_ready_count": len(iv_ready),
                "pct_near_1y_iv_high": pct_high,
                "pct_near_1y_iv_low": pct_low,
                "pct_near_1y_iv_high_5session_avg": None,
                "pct_near_1y_iv_low_5session_avg": None,
                "pct_above_200dma": pct_above,
                "above_200dma_coverage": len(above_ready),
                "spy_spot": number(spy.get("spot")),
                "status": "ok" if iv_ready else "insufficient_history",
            }
        )
    for index, row in enumerate(summaries):
        high_values = [
            item["pct_near_1y_iv_high"]
            for item in summaries[max(0, index - 4) : index + 1]
            if item["pct_near_1y_iv_high"] is not None
        ]
        low_values = [
            item["pct_near_1y_iv_low"]
            for item in summaries[max(0, index - 4) : index + 1]
            if item["pct_near_1y_iv_low"] is not None
        ]
        if len(high_values) >= 5:
            row["pct_near_1y_iv_high_5session_avg"] = statistics.mean(high_values)
        if len(low_values) >= 5:
            row["pct_near_1y_iv_low_5session_avg"] = statistics.mean(low_values)
    return summaries


def moving_mean(rows, field, periods):
    values = [
        number(row.get(field))
        for row in rows
        if number(row.get(field)) is not None
    ]
    return statistics.mean(values[-periods:]) if len(values) >= periods else None


def pct_change(current, previous):
    if current is None or previous in (None, 0):
        return None
    return (current / previous - 1) * 100


def _usable_price_row(row):
    return (
        row.get("status", "historical") not in ("stale", "no_ticks", "error")
        and number(row.get("spot")) is not None
    )


def _usable_iv_row(row):
    return (
        row.get("status", "historical") not in ("stale", "no_ticks", "error")
        and number(row.get("implied_volatility")) is not None
        and number(row.get("implied_volatility")) > 0
    )


def _rsi_by_date(rows, period=14):
    observations = [
        (row, number(row.get("spot")))
        for row in rows
        if _usable_price_row(row) and row.get("trade_date")
    ]
    values = {}
    if len(observations) <= period:
        return values

    changes = [
        current - previous
        for (_, previous), (_, current) in zip(observations, observations[1:])
    ]
    gains = [max(change, 0) for change in changes]
    losses = [max(-change, 0) for change in changes]
    average_gain = statistics.mean(gains[:period])
    average_loss = statistics.mean(losses[:period])

    def rsi(gain, loss):
        if gain == 0 and loss == 0:
            return 50.0
        if loss == 0:
            return 100.0
        return 100 - 100 / (1 + gain / loss)

    row, _ = observations[period]
    values[row.get("trade_date")] = rsi(average_gain, average_loss)
    for index in range(period, len(changes)):
        average_gain = (average_gain * (period - 1) + gains[index]) / period
        average_loss = (average_loss * (period - 1) + losses[index]) / period
        row, _ = observations[index + 1]
        values[row.get("trade_date")] = rsi(average_gain, average_loss)
    return values


def add_history_metrics(rows):
    by_symbol = defaultdict(list)
    for row in rows:
        if row.get("symbol") and row.get("trade_date"):
            by_symbol[row["symbol"]].append(row)

    for symbol_rows in by_symbol.values():
        symbol_rows.sort(key=lambda row: row.get("trade_date", ""))
        rsi_by_date = _rsi_by_date(symbol_rows)
        dates = sorted({row["trade_date"] for row in symbol_rows})
        by_date = {row["trade_date"]: row for row in symbol_rows}
        date_indexes = {trade_date: index for index, trade_date in enumerate(dates)}

        for row in symbol_rows:
            row["rsi_14"] = (
                rsi_by_date.get(row["trade_date"])
                if _usable_price_row(row)
                else None
            )
            row["iv_rank_1y"] = None
            row["iv_percentile_1y"] = None
            row["iv_history_days"] = 0  # Track available history for display
            index = date_indexes[row["trade_date"]]
            window_dates = dates[max(0, index - HISTORY_WINDOW + 1) : index + 1]
            window = [
                number(by_date[day].get("implied_volatility"))
                for day in window_dates
                if _usable_iv_row(by_date[day])
            ]
            current_iv = (
                number(row.get("implied_volatility")) if _usable_iv_row(row) else None
            )
            row["iv_history_days"] = len(window)  # Store count for reference
            
            if current_iv is not None and current_iv > 0 and len(window) > 0:
                # Full calculation when we have full history
                if (
                    len(window_dates) == HISTORY_WINDOW
                    and len(window) == HISTORY_WINDOW
                ):
                    low, high = min(window), max(window)
                    if high > low:
                        row["iv_rank_1y"] = (current_iv - low) / (high - low) * 100
                    row["iv_percentile_1y"] = (
                        sum(value < current_iv for value in window) / len(window) * 100
                    )
                # Extrapolated calculation when we have partial history (minimum 20 days)
                elif len(window) >= 20:
                    low, high = min(window), max(window)
                    if high > low:
                        row["iv_rank_1y"] = (current_iv - low) / (high - low) * 100
                    row["iv_percentile_1y"] = (
                        sum(value < current_iv for value in window) / len(window) * 100
                    )
                    # Mark as extrapolated by using special suffix in display
                    # (market_brief.py will show this differently)


def calculate_watchlist_rows(rows, credit_divergence_pct=1.0, rates_move_pct=1.5,
                             dollar_bid_pct=0.75, spread_stress_pct=1.0,
                             iv_stress_pct=35.0, min_history=5):
    by_symbol = defaultdict(list)
    for row in rows:
        if row.get("symbol"):
            by_symbol[row["symbol"]].append(row)
    for symbol_rows in by_symbol.values():
        symbol_rows.sort(key=lambda row: row.get("trade_date", ""))

    dates = sorted({row.get("trade_date") for row in rows if row.get("trade_date")})
    for trade_date in dates:
        current = {
            symbol: next(
                (row for row in reversed(symbol_rows) if row.get("trade_date") == trade_date),
                None,
            )
            for symbol, symbol_rows in by_symbol.items()
        }
        current = {symbol: row for symbol, row in current.items() if row is not None}
        for symbol, row in current.items():
            history = [
                item for item in by_symbol[symbol]
                if item.get("trade_date", "") <= trade_date and _usable_price_row(item)
            ]
            spot = number(row.get("spot"))
            current_price_valid = _usable_price_row(row)
            previous = (
                number(history[-2].get("spot"))
                if current_price_valid and len(history) >= 2
                else None
            )
            row["daily_change_pct"] = (
                pct_change(spot, previous) if current_price_valid else None
            )
            iv = number(row.get("implied_volatility"))
            hv = number(row.get("historical_volatility"))
            row["iv_hv_spread_pts"] = (iv - hv) * 100 if iv is not None and hv is not None else None
            row["iv_hv_ratio"] = iv / hv if iv is not None and hv else None
            for periods, field in ((20, "distance_ma20_pct"), (50, "distance_ma50_pct")):
                average = moving_mean(history, "spot", periods)
                row[field] = (
                    (spot / average - 1) * 100
                    if current_price_valid and spot is not None and average
                    else None
                )
            tail = [number(item.get("spot")) for item in history[-20:]]
            tail = [value for value in tail if value is not None]
            high = max(tail) if tail else None
            low = min(tail) if tail else None
            row["distance_high20_pct"] = (spot / high - 1) * 100 if current_price_valid and spot is not None and high else None
            row["distance_low20_pct"] = (spot / low - 1) * 100 if current_price_valid and spot is not None and low else None
            row["credit_vs_equity_tone"] = ""
            row["rates_duration_tone"] = ""
            row["dollar_funding_tone"] = ""
            row["stress_signal_count"] = None
            row["liquidity_stress_flag"] = "NA"

        hyg, iwm = current.get("HYG"), current.get("IWM")
        credit_tone = ""
        if hyg and iwm and hyg.get("daily_change_pct") is not None and iwm.get("daily_change_pct") is not None:
            difference = hyg["daily_change_pct"] - iwm["daily_change_pct"]
            credit_tone = "credit lag" if difference <= -credit_divergence_pct else "credit firm" if difference >= credit_divergence_pct else "aligned"
            hyg["credit_vs_equity_tone"] = iwm["credit_vs_equity_tone"] = credit_tone
        tlt, uup = current.get("TLT"), current.get("UUP")
        if tlt:
            move = tlt.get("daily_change_pct")
            tlt["rates_duration_tone"] = "sharp move" if move is not None and abs(move) >= rates_move_pct else "steady" if move is not None else "NA"
        if uup:
            move = uup.get("daily_change_pct")
            uup["dollar_funding_tone"] = "dollar bid" if move is not None and move >= dollar_bid_pct else "dollar offered" if move is not None and move <= -dollar_bid_pct else "steady" if move is not None else "NA"

        core_ready = all(
            symbol in current
            and _usable_price_row(current[symbol])
            and len(
                {
                    item.get("trade_date")
                    for item in by_symbol[symbol]
                    if item.get("trade_date", "") <= trade_date
                    and number(item.get("spot")) is not None
                    and _usable_price_row(item)
                }
            ) >= min_history
            for symbol in WATCHLIST
        )
        if not core_ready:
            continue
        signals = []
        if hyg and iwm:
            signals.append(
                hyg.get("daily_change_pct") is not None
                and iwm.get("daily_change_pct") is not None
                and hyg["daily_change_pct"] - iwm["daily_change_pct"] <= -credit_divergence_pct
            )
        if tlt:
            signals.append(tlt.get("daily_change_pct") is not None and abs(tlt["daily_change_pct"]) >= rates_move_pct)
        if uup:
            signals.append(uup.get("daily_change_pct") is not None and uup["daily_change_pct"] >= dollar_bid_pct)
        spreads = [
            number(current[symbol].get("spread_pct"))
            for symbol in ("HYG", "LQD")
            if symbol in current
        ]
        signals.append(any(value is not None and value >= spread_stress_pct for value in spreads))
        iv_values = [
            number(current[symbol].get("implied_volatility"))
            for symbol in ("IWM", "HYG", "LQD", "TLT")
            if symbol in current
        ]
        signals.append(any(value is not None and value * 100 >= iv_stress_pct for value in iv_values))
        signal_count = sum(signals)
        flag = "elevated" if signal_count >= 2 else "watch" if signal_count == 1 else "calm"
        for row in current.values():
            row["stress_signal_count"] = signal_count
            row["liquidity_stress_flag"] = flag
    add_history_metrics(rows)
    return rows


def read_upcoming_events(path, as_of=None, days=14):
    if not path.exists():
        return [], "Calendar file missing; create config/liquidity_calendar.csv."
    with path.open(newline="", encoding="utf-8") as source:
        rows = list(csv.DictReader(source))
    if not rows:
        return [], "Calendar is empty; add confirmed events to config/liquidity_calendar.csv."
    today = as_of or datetime.now(ET).date()
    confirmed = []
    placeholders = 0
    invalid = 0
    for row in rows:
        status = (row.get("status") or "").strip().lower()
        notes = (row.get("notes") or "").strip()
        if status in ("placeholder", "sample", "example") or "placeholder" in notes.lower():
            placeholders += 1
            continue
        try:
            event_date = date.fromisoformat((row.get("date") or "").strip())
        except ValueError:
            invalid += 1
            continue
        if today <= event_date <= today + timedelta(days=days):
            confirmed.append(
                {
                    "date": event_date.isoformat(),
                    "event_type": (row.get("event_type") or "Event").strip(),
                    "notes": notes,
                }
            )
    confirmed.sort(key=lambda item: (item["date"], item["event_type"]))
    if confirmed:
        message = ""
    elif placeholders and invalid == 0:
        message = "Example placeholders only; replace with confirmed dates. No confirmed events listed."
    elif invalid:
        message = f"No confirmed events in the next {days} days; {invalid} invalid calendar row(s) ignored."
    else:
        message = f"No confirmed events in the next {days} days."
    return confirmed, message


def build_analytics(member_rows, watch_rows, iv_high_threshold_pct=10.0, iv_low_threshold_pct=10.0,
                    thresholds=None, min_history=5):
    member_rows = member_metrics(
        member_rows,
        iv_high_threshold_pct=iv_high_threshold_pct,
        iv_low_threshold_pct=iv_low_threshold_pct,
    )
    watch_rows = calculate_watchlist_rows(watch_rows, min_history=min_history, **(thresholds or {}))
    summaries = build_breadth_summaries(member_rows, watch_rows)
    return {
        "member_rows": member_rows,
        "watchlist_rows": watch_rows,
        "breadth_summaries": summaries,
        "breadth_fields": BREADTH_SUMMARY_FIELDS,
    }


def build_stress_summaries(watch_rows, events, event_message, latest_date):
    by_date = defaultdict(dict)
    for row in watch_rows:
        if row.get("trade_date") and row.get("symbol"):
            by_date[row["trade_date"]][row["symbol"]] = row
    summaries = []
    for trade_date, rows in sorted(by_date.items()):
        core_rows = [rows[symbol] for symbol in WATCHLIST if symbol in rows]
        hyg = rows.get("HYG", {})
        tlt = rows.get("TLT", {})
        uup = rows.get("UUP", {})
        spreads = [
            number(rows[symbol].get("spread_pct"))
            for symbol in WATCHLIST
            if symbol in rows and number(rows[symbol].get("spread_pct")) is not None
        ]
        summaries.append(
            {
                "trade_date": trade_date,
                "captured_at_utc": hyg.get("captured_at_utc", ""),
                "stress_signal_count": hyg.get("stress_signal_count"),
                "liquidity_stress_flag": hyg.get("liquidity_stress_flag", "NA"),
                "credit_vs_equity_tone": hyg.get("credit_vs_equity_tone", ""),
                "rates_duration_tone": tlt.get("rates_duration_tone", ""),
                "dollar_funding_tone": uup.get("dollar_funding_tone", ""),
                "median_watchlist_spread_pct": statistics.median(spreads) if spreads else None,
                "upcoming_liquidity_events": (
                    " | ".join(f"{item['date']} {item['event_type']}" for item in events)
                    or event_message
                )
                if trade_date == latest_date
                else "",
            }
        )
    return summaries




def _series(rows, symbol, field, limit=120):
    values = [
        (row.get("trade_date"), number(row.get(field)))
        for row in rows
        if row.get("symbol") == symbol and number(row.get(field)) is not None
    ]
    values.sort(key=lambda item: item[0])
    return values[-limit:]


def _dates(values):
    return [datetime.fromisoformat(day) for day, _ in values]


def _save_liquidity_snapshot(watch_rows, output_dir):
    fig, axes = plt.subplots(2, 1, figsize=(14, 9), sharex=True, gridspec_kw={"height_ratios": [2, 1]})
    for symbol in WATCHLIST:
        series = _series(watch_rows, symbol, "spot")
        if len(series) < 2:
            continue
        base = series[0][1]
        axes[0].plot(_dates(series), [value / base * 100 for _, value in series], label=symbol, linewidth=1.5)
        spreads = _series(watch_rows, symbol, "spread_pct")
        if spreads:
            axes[1].plot(_dates(spreads), [value for _, value in spreads], label=f"{symbol} spread")
        volumes = _series(watch_rows, symbol, "volume")
        if volumes:
            recent = [value for _, value in volumes[-20:]]
            baseline = statistics.median([value for value in recent if value is not None]) if recent else 0
            if baseline > 0:
                axes[1].plot(
                    _dates(volumes),
                    [value / baseline for _, value in volumes],
                    linestyle=":",
                    alpha=0.55,
                    label=f"{symbol} volume / 20d median",
                )
    axes[0].axhline(100, color="gray", linewidth=0.7, alpha=0.5)
    axes[0].set_ylabel("Normalized price (first = 100)")
    axes[0].set_title("Cross-Asset Liquidity & Risk Snapshot")
    if axes[0].get_legend_handles_labels()[0]:
        axes[0].legend(ncol=5, fontsize=8)
    else:
        axes[0].text(0.5, 0.5, "No watchlist price history yet", ha="center", va="center", transform=axes[0].transAxes)
    axes[0].grid(True, alpha=0.25)
    axes[1].set_ylabel("Spread (%) / volume multiple")
    axes[1].set_xlabel("Trading date")
    if axes[1].get_legend_handles_labels()[0]:
        axes[1].legend(ncol=3, fontsize=7)
    else:
        axes[1].text(0.5, 0.5, "No spread or volume history yet", ha="center", va="center", transform=axes[1].transAxes)
    axes[1].grid(True, alpha=0.25)
    axes[1].xaxis.set_major_formatter(mdates.DateFormatter("%m-%d"))
    fig.text(
        0.5,
        0.01,
        "IBKR price, volatility and quote-spread proxies; not Fed or Treasury balance-sheet flow data.",
        ha="center",
        fontsize=9,
        color="dimgray",
    )
    fig.tight_layout(rect=(0, 0.03, 1, 1))
    fig.savefig(output_dir / "liquidity_snapshot.png", dpi=140)
    plt.close(fig)


def _save_breadth_chart(summaries, output_dir):
    fig, axis = plt.subplots(figsize=(13, 6))
    valid_high = [row for row in summaries if number(row.get("pct_near_1y_iv_high_5session_avg")) is not None]
    valid_low = [row for row in summaries if number(row.get("pct_near_1y_iv_low_5session_avg")) is not None]
    if valid_high:
        axis.plot(
            [datetime.fromisoformat(row["trade_date"]) for row in valid_high],
            [number(row["pct_near_1y_iv_high_5session_avg"]) for row in valid_high],
            color="#b33b2e",
            label="Near 1-year IV highs (5-session avg)",
        )
    if valid_low:
        axis.plot(
            [datetime.fromisoformat(row["trade_date"]) for row in valid_low],
            [number(row["pct_near_1y_iv_low_5session_avg"]) for row in valid_low],
            color="#2b7c45",
            label="Near 1-year IV lows (5-session avg)",
        )
    if not valid_high and not valid_low:
        axis.text(
            0.5,
            0.5,
            "Insufficient history: waiting for 252 daily IV observations per member\n"
            "and five valid daily breadth readings",
            ha="center",
            va="center",
            transform=axis.transAxes,
        )
    axis.set_ylim(0, 100)
    axis.set_ylabel("Share of breadth basket (%)")
    axis.set_xlabel("Trading date")
    axis.grid(True, alpha=0.25)
    axis.xaxis.set_major_formatter(mdates.DateFormatter("%Y-%m"))
    axis.set_title("Vol Breadth & Trend")
    if axis.get_legend_handles_labels()[0]:
        axis.legend(loc="upper left")
    spy_rows = [row for row in summaries if number(row.get("spy_spot")) is not None]
    if spy_rows:
        right = axis.twinx()
        right.plot(
            [datetime.fromisoformat(row["trade_date"]) for row in spy_rows],
            [number(row["spy_spot"]) for row in spy_rows],
            color="gray",
            alpha=0.65,
            label="SPY spot",
        )
        right.set_ylabel("SPY price")
        right.legend(loc="upper right")
    fig.tight_layout()
    fig.savefig(output_dir / "vol_breadth_tracker.png", dpi=140)
    plt.close(fig)


def _save_combined_dashboard(watch_rows, intraday_rows, summaries, events, event_message, output_dir):
    today = max((row.get("trade_date", "") for row in watch_rows), default="")
    today_rows = {row["symbol"]: row for row in watch_rows if row.get("trade_date") == today}
    intraday_date = max((row.get("trade_date", "") for row in intraday_rows), default="")
    latest_intraday = {}
    for row in intraday_rows:
        if row.get("trade_date") == intraday_date:
            previous = latest_intraday.get(row.get("symbol"))
            if previous is None or row.get("captured_at_utc", "") > previous.get("captured_at_utc", ""):
                latest_intraday[row["symbol"]] = row
    latest_breadth = next((row for row in reversed(summaries) if row["trade_date"] == today), {})
    fig = plt.figure(figsize=(16, 10))
    grid = fig.add_gridspec(2, 2, height_ratios=(1.15, 1))
    price_axis = fig.add_subplot(grid[0, 0])
    for symbol in WATCHLIST:
        series = _series(watch_rows, symbol, "spot", limit=60)
        if len(series) >= 2:
            base = series[0][1]
            price_axis.plot(_dates(series), [value / base * 100 for _, value in series], label=symbol)
    if price_axis.get_legend_handles_labels()[0]:
        price_axis.legend(ncol=3, fontsize=8)
    else:
        price_axis.text(0.5, 0.5, "No watchlist price history yet", ha="center", va="center", transform=price_axis.transAxes)
    price_axis.axhline(100, color="gray", linewidth=0.7)
    price_axis.set_title("Watchlist performance (last 60 observations)")
    price_axis.set_ylabel("Normalized price")
    price_axis.grid(True, alpha=0.25)
    price_axis.xaxis.set_major_formatter(mdates.DateFormatter("%m-%d"))

    table_axis = fig.add_subplot(grid[0, 1])
    table_axis.axis("off")
    columns = ["Symbol", "Spot", "Chg%", "Intra%", "IV%", "Sprd%", "Stress"]
    table = []
    for symbol in WATCHLIST:
        row = today_rows.get(symbol, {})
        def display(field, scale=1):
            value = number(row.get(field))
            return f"{value * scale:.2f}" if value is not None else "NA"
        table.append(
            [
                symbol,
                display("spot"),
                display("daily_change_pct"),
                (
                    f"{number(latest_intraday.get(symbol, {}).get('change_from_previous_snapshot_pct')):.2f}"
                    if number(latest_intraday.get(symbol, {}).get("change_from_previous_snapshot_pct")) is not None
                    else "NA"
                ),
                display("implied_volatility", 100),
                display("spread_pct"),
                str(row.get("liquidity_stress_flag", "NA")),
            ]
        )
    table_axis.table(cellText=table, colLabels=columns, loc="center", cellLoc="center")
    table_axis.set_title("Daily watchlist & stress indicators")
    latest_flag = next(
        (row.get("liquidity_stress_flag") for row in today_rows.values() if row.get("liquidity_stress_flag") != "NA"),
        "NA",
    )
    signal_count = next(
        (row.get("stress_signal_count") for row in today_rows.values() if row.get("stress_signal_count") is not None),
        None,
    )
    table_axis.text(
        0.5,
        0.12,
        f"Composite: {latest_flag.upper()} ({signal_count if signal_count is not None else 'NA'} signals)\n"
        f"Credit: {today_rows.get('HYG', {}).get('credit_vs_equity_tone', 'NA')}   "
        f"Rates: {today_rows.get('TLT', {}).get('rates_duration_tone', 'NA')}   "
        f"Dollar: {today_rows.get('UUP', {}).get('dollar_funding_tone', 'NA')}\n"
        "Market-price/IV/spread proxies; not direct cash-flow schedules.",
        ha="center",
        va="center",
        transform=table_axis.transAxes,
        fontsize=9,
    )

    breadth_axis = fig.add_subplot(grid[1, 0])
    dates = [
        datetime.fromisoformat(row["trade_date"])
        for row in summaries
        if number(row.get("pct_near_1y_iv_high_5session_avg")) is not None
    ]
    high_rows = [row for row in summaries if number(row.get("pct_near_1y_iv_high_5session_avg")) is not None]
    low_rows = [row for row in summaries if number(row.get("pct_near_1y_iv_low_5session_avg")) is not None]
    if dates:
        breadth_axis.plot(
            dates,
            [number(row["pct_near_1y_iv_high_5session_avg"]) for row in high_rows],
            color="#b33b2e",
            label="IV near highs",
        )
        breadth_axis.plot(
            [datetime.fromisoformat(row["trade_date"]) for row in low_rows],
            [number(row["pct_near_1y_iv_low_5session_avg"]) for row in low_rows],
            color="#2b7c45",
            label="IV near lows",
        )
    else:
        breadth_axis.text(0.5, 0.5, "Insufficient 252-session IV history", ha="center", va="center", transform=breadth_axis.transAxes)
    breadth_axis.set_ylim(0, 100)
    breadth_axis.set_ylabel("Breadth (%)")
    breadth_axis.set_title("Volatility breadth (5-session average)")
    breadth_axis.grid(True, alpha=0.25)
    if breadth_axis.get_legend_handles_labels()[0]:
        breadth_axis.legend(loc="upper left")
    if number(latest_breadth.get("spy_spot")) is not None:
        breadth_axis.text(
            0.98,
            0.05,
            f"SPY {number(latest_breadth['spy_spot']):.2f}",
            ha="right",
            transform=breadth_axis.transAxes,
            color="gray",
        )

    calendar_axis = fig.add_subplot(grid[1, 1])
    calendar_axis.axis("off")
    calendar_lines = ["Next 14 Days Scheduled Liquidity/Catalyst Events"]
    if events:
        calendar_lines.extend(
            f"{item['date']}  {item['event_type']} — {item['notes']}".strip()
            for item in events[:8]
        )
    else:
        calendar_lines.append(event_message)
    calendar_axis.text(
        0.02,
        0.95,
        "\n\n".join(calendar_lines),
        va="top",
        ha="left",
        wrap=True,
        transform=calendar_axis.transAxes,
        fontsize=11,
    )
    fig.suptitle(f"Watchlist Liquidity-Stress Snapshot — {today or 'No data'}", fontsize=16)
    fig.text(
        0.5,
        0.01,
        "IBKR tracks market price, volatility and spread proxies; it does not provide direct Fed/Treasury flow schedules.",
        ha="center",
        color="dimgray",
        fontsize=9,
    )
    fig.tight_layout(rect=(0, 0.03, 1, 0.96))
    fig.savefig(output_dir / "watchlist_liquidity_drain_snapshot.png", dpi=140)
    plt.close(fig)


def print_summary(watch_rows, intraday_rows, summaries, events, event_message):
    trade_date = max((row.get("trade_date", "") for row in watch_rows), default="")
    today = {row["symbol"]: row for row in watch_rows if row.get("trade_date") == trade_date}
    print(f"\nWatchlist snapshot: {trade_date or 'no data'}")
    latest_intraday = {}
    intraday_date = max((row.get("trade_date", "") for row in intraday_rows), default="")
    for row in intraday_rows:
        if row.get("trade_date") == intraday_date:
            previous = latest_intraday.get(row.get("symbol"))
            if previous is None or row.get("captured_at_utc", "") > previous.get("captured_at_utc", ""):
                latest_intraday[row["symbol"]] = row
    print(f"{'Symbol':<7} {'Spot':>10} {'Day%':>8} {'Intra%':>8} {'IV%':>8} {'Sprd%':>8} {'Status':>10}")
    print("-" * 70)
    for symbol in WATCHLIST:
        row = today.get(symbol, {})
        def formatted(field, scale=1):
            value = number(row.get(field))
            return f"{value * scale:.2f}" if value is not None else "NA"
        print(
            f"{symbol:<7} {formatted('spot'):>10} {formatted('daily_change_pct'):>8} "
            f"{_fmt(latest_intraday.get(symbol, {}).get('change_from_previous_snapshot_pct')):>8} "
            f"{formatted('implied_volatility', 100):>8} {formatted('spread_pct'):>8} "
            f"{row.get('liquidity_stress_flag', 'NA'):>10}"
        )
    latest = next((row for row in reversed(summaries) if row.get("trade_date") == trade_date), {})
    print("\nBreadth snapshot:")
    print(
        f"  members={latest.get('member_count', 'NA')} IV-ready={latest.get('iv_history_ready_count', 0)} "
        f"near 1y highs={_fmt(latest.get('pct_near_1y_iv_high'))}% "
        f"near 1y lows={_fmt(latest.get('pct_near_1y_iv_low'))}% "
        f"above 200DMA={_fmt(latest.get('pct_above_200dma'))}%"
    )
    if events:
        print("Upcoming calendar:")
        for event in events[:5]:
            print(f"  {event['date']} {event['event_type']}: {event['notes']}")
    else:
        print(f"Upcoming calendar: {event_message}")
    hyg, tlt, uup = today.get("HYG", {}), today.get("TLT", {}), today.get("UUP", {})
    flag = today.get("HYG", {}).get("liquidity_stress_flag", "NA")
    signals = today.get("HYG", {}).get("stress_signal_count")
    print(
        "Cross-asset: "
        f"credit={hyg.get('credit_vs_equity_tone') or 'NA'}, "
        f"rates={tlt.get('rates_duration_tone') or 'NA'}, "
        f"dollar={uup.get('dollar_funding_tone') or 'NA'}; "
        f"composite={flag} ({signals if signals is not None else 'NA'} signals)"
    )


def _fmt(value):
    value = number(value)
    return f"{value:.1f}" if value is not None else "NA"


def run_dashboard(watch_rows=None, breadth_summaries=None, calendar_path=DEFAULT_CALENDAR,
                  output_dir=DEFAULT_OUTPUT, thresholds=None, intraday_rows=None):
    if watch_rows is None:
        watch_rows = read_csv(output_dir / "watchlist_daily.csv")
    if breadth_summaries is None:
        member_rows = member_metrics(read_csv(output_dir / "breadth_daily_members.csv"))
        watch_rows = calculate_watchlist_rows(watch_rows, **(thresholds or {}))
        breadth_summaries = build_breadth_summaries(member_rows, watch_rows)
        upsert_csv(
            output_dir / "breadth_daily_members.csv",
            member_rows,
            [
                "trade_date", "captured_at_utc", "symbol", "basket", "is_benchmark",
                "spot", "implied_volatility", "historical_volatility", "sma_200",
                "bid", "ask", "spread_pct", "volume", "iv_history_count",
                "iv_history_status", "price_history_status", "near_1y_iv_high",
                "near_1y_iv_low", "above_200dma", "status", "error",
            ],
            ("trade_date", "symbol"),
            overwrite_fields=("iv_history_count", "near_1y_iv_high", "near_1y_iv_low", "above_200dma"),
        )
        upsert_csv(
            output_dir / "breadth_daily_summary.csv",
            breadth_summaries,
            BREADTH_SUMMARY_FIELDS,
            ("trade_date",),
            overwrite_fields=BREADTH_SUMMARY_FIELDS[1:],
        )
    if intraday_rows is None:
        intraday_rows = read_csv(output_dir / "watchlist_intraday.csv")
    watch_rows = calculate_watchlist_rows(watch_rows, **(thresholds or {}))
    events, event_message = read_upcoming_events(calendar_path)
    trade_date = max((row.get("trade_date", "") for row in watch_rows), default="")
    stress_summaries = build_stress_summaries(
        watch_rows,
        events,
        event_message,
        trade_date,
    )
    upsert_csv(
        output_dir / "liquidity_stress_daily.csv",
        stress_summaries,
        STRESS_FIELDS,
        ("trade_date",),
        overwrite_fields=STRESS_FIELDS[1:],
    )
    metric_fields = (
        "daily_change_pct",
        "iv_hv_spread_pts",
        "iv_hv_ratio",
        "distance_ma20_pct",
        "distance_ma50_pct",
        "distance_high20_pct",
        "distance_low20_pct",
        "credit_vs_equity_tone",
        "rates_duration_tone",
        "dollar_funding_tone",
        "stress_signal_count",
        "liquidity_stress_flag",
    )
    upsert_csv(
        output_dir / "watchlist_daily.csv",
        watch_rows,
        csv_fields(output_dir / "watchlist_daily.csv", metric_fields),
        ("trade_date", "symbol"),
        overwrite_fields=metric_fields,
    )
    output_dir.mkdir(parents=True, exist_ok=True)
    _save_liquidity_snapshot(watch_rows, output_dir)
    _save_breadth_chart(breadth_summaries, output_dir)
    _save_combined_dashboard(
        watch_rows,
        intraday_rows,
        breadth_summaries,
        events,
        event_message,
        output_dir,
    )
    print_summary(watch_rows, intraday_rows, breadth_summaries, events, event_message)
    return {
        "watch_rows": watch_rows,
        "stress_rows": stress_summaries,
        "stress_fields": STRESS_FIELDS,
        "events": events,
        "event_message": event_message,
    }


def main():
    parser = argparse.ArgumentParser(description="Build liquidity and volatility-breadth charts from collected data.")
    parser.add_argument("--data-dir", type=Path, default=DEFAULT_OUTPUT)
    parser.add_argument("--calendar", type=Path, default=DEFAULT_CALENDAR)
    parser.add_argument("--credit-divergence-pct", type=float, default=1.0)
    parser.add_argument("--rates-move-pct", type=float, default=1.5)
    parser.add_argument("--dollar-bid-pct", type=float, default=0.75)
    parser.add_argument("--spread-stress-pct", type=float, default=1.0)
    parser.add_argument("--iv-stress-pct", type=float, default=35.0)
    args = parser.parse_args()
    threshold_values = (
        args.credit_divergence_pct,
        args.rates_move_pct,
        args.dollar_bid_pct,
        args.spread_stress_pct,
        args.iv_stress_pct,
    )
    if any(not math.isfinite(value) or value < 0 for value in threshold_values):
        parser.error("stress thresholds must be finite and non-negative")
    try:
        run_dashboard(
            calendar_path=args.calendar,
            output_dir=args.data_dir,
            thresholds={
                "credit_divergence_pct": args.credit_divergence_pct,
                "rates_move_pct": args.rates_move_pct,
                "dollar_bid_pct": args.dollar_bid_pct,
                "spread_stress_pct": args.spread_stress_pct,
                "iv_stress_pct": args.iv_stress_pct,
            },
        )
        return 0
    except (OSError, ValueError, csv.Error) as exc:
        print(f"Dashboard failed: {exc}", file=sys.stderr)
        return 1


if __name__ == "__main__":
    sys.exit(main())
