import argparse
import csv
import fcntl
import math
import os
import socket
import statistics
import sys
import threading
import time
from collections import defaultdict
from datetime import date, datetime, timedelta, timezone
from pathlib import Path
from zoneinfo import ZoneInfo

from ibapi.contract import Contract

from src.infrastructure.connection import ConnectionTest, connection_hint, read_config, wait_for_handshake
from src.infrastructure.database import persist_rows
from src.collectors.option_quote_collector import market_close


ET = ZoneInfo("America/New_York")
WATCHLIST = ("IWM", "HYG", "LQD", "TLT", "UUP")
BENCHMARKS = ("SPY",)
DEFAULT_BREADTH_FILE = Path("config/breadth_basket.csv")
DATA_DIR = Path("data")
WATCHLIST_FILE = DATA_DIR / "watchlist_daily.csv"
BREADTH_FILE = DATA_DIR / "breadth_daily_members.csv"
INTRADAY_FILE = DATA_DIR / "watchlist_intraday.csv"
BOOTSTRAP_FILE = DATA_DIR / "daily_history_bootstrap.csv"
HISTORY_REFRESH_DAYS = 7
HISTORY_BATCH_SIZE = 15
SNAPSHOT_BATCH_SIZE = 25
SNAPSHOT_COLLECTION_SECONDS = 3.0
SNAPSHOT_FIELDS = [
    "trade_date",
    "captured_at_utc",
    "symbol",
    "basket",
    "is_benchmark",
    "spot",
    "implied_volatility",
    "historical_volatility",
    "sma_200",
    "bid",
    "ask",
    "spread_pct",
    "volume",
    "iv_history_count",
    "iv_rank_1y",
    "iv_percentile_1y",
    "rsi_14",
    "iv_history_status",
    "price_history_status",
    "near_1y_iv_high",
    "near_1y_iv_low",
    "above_200dma",
    "status",
    "error",
]
WATCHLIST_FIELDS = [
    *SNAPSHOT_FIELDS,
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
]
INTRADAY_FIELDS = [
    *SNAPSHOT_FIELDS,
    "change_from_previous_snapshot_pct",
    "seconds_since_previous_snapshot",
]
BREADTH_FIELDS = SNAPSHOT_FIELDS
BOOTSTRAP_FIELDS = ["symbol", "iv_last_attempt_utc", "price_last_attempt_utc"]
CORE_WATCHLIST_DISPLAY = set(WATCHLIST)


def parse_number(value):
    if value is None or value == "":
        return None
    try:
        result = float(value)
    except (ValueError, TypeError):
        return None
    return result if math.isfinite(result) else None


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
        merged = {}
        for row in existing:
            key = tuple(row.get(field, "") for field in keys)
            merged[key] = {field: row.get(field, "") for field in fields}
        for row in rows:
            key = tuple(str(row.get(field, "")) for field in keys)
            target = merged.setdefault(key, {field: "" for field in fields})
            for field in fields:
                value = row.get(field)
                if field in overwrite_fields:
                    target[field] = "" if value is None else value
                elif value is not None and value != "":
                    target[field] = value
        temporary = path.with_suffix(path.suffix + ".tmp")
        with temporary.open("w", newline="", encoding="utf-8") as output:
            writer = csv.DictWriter(output, fieldnames=fields, extrasaction="ignore")
            writer.writeheader()
            writer.writerows(merged.values())
            output.flush()
            os.fsync(output.fileno())
        temporary.replace(path)
        fcntl.flock(lock_file.fileno(), fcntl.LOCK_UN)


def read_breadth_symbols(path):
    if not path.exists():
        raise FileNotFoundError(
            f"Breadth ticker file not found: {path}. Create it with a 'symbol' column."
        )
    symbols = []
    with path.open(newline="", encoding="utf-8") as source:
        sample = source.read(2048)
        source.seek(0)
        if "," in sample:
            reader = csv.DictReader(source)
            if not reader.fieldnames or "symbol" not in reader.fieldnames:
                raise ValueError(f"{path} must have a 'symbol' column")
            values = (row.get("symbol", "") for row in reader)
        else:
            values = (line.strip() for line in source)
        for value in values:
            symbol = value.strip().upper()
            if symbol and not symbol.startswith("#") and symbol != "SYMBOL":
                symbols.append(symbol)
    return list(dict.fromkeys(symbols))


def csv_symbols(path):
    return {
        row.get("symbol", "").strip().upper()
        for row in read_csv(path)
        if row.get("symbol", "").strip()
    }


def resolve_symbols(breadth_path, extras):
    breadth = read_breadth_symbols(breadth_path)
    watchlist_extra = {symbol.upper() for symbol in extras if symbol.strip()}
    watchlist_extra.update(csv_symbols(WATCHLIST_FILE) - CORE_WATCHLIST_DISPLAY - set(BENCHMARKS))
    watchlist_extra.update(csv_symbols(DATA_DIR / "skew_summary.csv"))
    watch_symbols = list(dict.fromkeys([*WATCHLIST, *BENCHMARKS, *sorted(watchlist_extra)]))
    all_symbols = list(dict.fromkeys([*watch_symbols, *breadth]))
    return watch_symbols, breadth, all_symbols


def make_contract(symbol):
    contract = Contract()
    contract.symbol = symbol
    contract.secType = "STK"
    contract.exchange = "SMART"
    contract.currency = "USD"
    return contract


def valid_tick(value, allow_negative=False):
    return (
        isinstance(value, (int, float))
        and math.isfinite(value)
        and abs(value) < 1e100
        and value != -2
        and (allow_negative or value >= 0)
    )


class DailyCollector(ConnectionTest):
    def __init__(self):
        super().__init__()
        self.snapshots = {}
        self.history_bars = {}
        self.history_done = {}
        self.request_errors = {}

    def tickPrice(self, req_id, tick_type, price, attrib):
        if req_id not in self.snapshots:
            return
        field = {1: "bid", 2: "ask", 4: "last", 9: "close"}.get(tick_type)
        if field and valid_tick(price):
            self.snapshots[req_id][field] = price

    def tickSize(self, req_id, tick_type, size):
        if req_id in self.snapshots and tick_type == 8 and valid_tick(size):
            self.snapshots[req_id]["volume"] = size

    def tickGeneric(self, req_id, tick_type, value):
        if req_id not in self.snapshots or not valid_tick(value):
            return
        field = {23: "historical_volatility", 24: "implied_volatility"}.get(tick_type)
        if field:
            self.snapshots[req_id][field] = value

    def historicalData(self, req_id, bar):
        bars = self.history_bars.get(req_id)
        if bars is None:
            return
        try:
            bar_date = datetime.strptime(bar.date[:8], "%Y%m%d").date().isoformat()
        except (ValueError, TypeError):
            return
        bars.append(
            {
                "trade_date": bar_date,
                "open": parse_number(bar.open),
                "high": parse_number(bar.high),
                "low": parse_number(bar.low),
                "close": parse_number(bar.close),
                "volume": parse_number(bar.volume),
            }
        )

    def historicalDataEnd(self, req_id, start, end):
        event = self.history_done.get(req_id)
        if event:
            event.set()

    def error(self, req_id, error_code, error_string, *args):
        if error_code in (2104, 2106, 2158):
            return
        if req_id >= 0:
            self.request_errors[req_id] = f"{error_code}: {error_string}"
            if req_id in self.history_done:
                self.history_done[req_id].set()
        if error_code in (502, 504, 326):
            super().error(req_id, error_code, error_string, *args)


def connect_api(timeout):
    host, port, client_id, _ = read_config()
    client = DailyCollector()
    api_thread = None
    print(f"Connecting to TWS at {host}:{port} (client ID {client_id})...", flush=True)
    original_timeout = socket.getdefaulttimeout()
    try:
        socket.setdefaulttimeout(timeout)
        client.connect(host, port, client_id)
    except (OSError, socket.timeout) as exc:
        print(f"Connection failed: {connection_hint(exc, host, port)}", file=sys.stderr)
        raise
    finally:
        socket.setdefaulttimeout(original_timeout)
    try:
        if not client.isConnected():
            raise RuntimeError("TWS did not establish the API socket")
        client.conn.socket.settimeout(min(timeout, 1.0))
        api_thread = threading.Thread(target=client.run_api, daemon=True)
        api_thread.start()
        wait_for_handshake(client, timeout)
        return client, api_thread
    except (RuntimeError, TimeoutError):
        if client.isConnected():
            client.disconnect()
        if api_thread:
            api_thread.join(timeout=1)
        raise


def take_snapshots(
    client,
    symbols,
    batch_size=SNAPSHOT_BATCH_SIZE,
    collection_seconds=SNAPSHOT_COLLECTION_SECONDS,
):
    results = {}
    next_req_id = 1000
    for offset in range(0, len(symbols), batch_size):
        batch = symbols[offset : offset + batch_size]
        requests = []
        for symbol in batch:
            req_id = next_req_id
            next_req_id += 1
            client.snapshots[req_id] = {}
            client.reqMktData(req_id, make_contract(symbol), "104,106", False, False, [])
            requests.append((req_id, symbol))
            time.sleep(0.03)
        try:
            time.sleep(collection_seconds)
        finally:
            for req_id, _ in requests:
                client.cancelMktData(req_id)
        for req_id, symbol in requests:
            values = dict(client.snapshots[req_id])
            if "last" in values:
                spot = values["last"]
            elif values.get("bid") and values.get("ask") and values["ask"] >= values["bid"]:
                spot = (values["bid"] + values["ask"]) / 2
            else:
                spot = values.get("close")
            values["spot"] = spot
            values["error"] = client.request_errors.get(req_id, "")
            has_data = spot is not None or any(
                values.get(field) is not None
                for field in ("implied_volatility", "historical_volatility")
            )
            values["status"] = (
                "error"
                if not has_data and values["error"]
                else "no_ticks"
                if not has_data
                else "partial"
                if values["error"] or spot is None
                else "ok"
            )
            if values["error"]:
                print(f"{symbol} snapshot issue: {values['error']}", file=sys.stderr)
            results[symbol] = values
        print(f"Received snapshots for {min(offset + len(batch), len(symbols))}/{len(symbols)} symbols")
        if client.connection_error:
            code, message = client.connection_error
            raise RuntimeError(f"TWS API connection error {code}: {message}")
        if client.run_error or not client.isConnected():
            raise RuntimeError(f"TWS API disconnected during snapshots: {client.run_error or 'socket closed'}")
    return results


def request_history_batch(client, requests, timeout):
    active = []
    for req_id, symbol, what_to_show in requests:
        client.history_bars[req_id] = []
        client.history_done[req_id] = threading.Event()
        client.reqHistoricalData(
            req_id,
            make_contract(symbol),
            "",
            "2 Y",
            "1 day",
            what_to_show,
            1,
            1,
            False,
            [],
        )
        active.append((req_id, symbol, what_to_show))
        time.sleep(0.05)

    deadline = time.monotonic() + timeout
    responses = []
    for req_id, symbol, what_to_show in active:
        remaining = max(0.0, deadline - time.monotonic())
        completed = client.history_done[req_id].wait(remaining)
        responses.append(
            {
                "symbol": symbol,
                "what_to_show": what_to_show,
                "bars": client.history_bars[req_id],
                "error": client.request_errors.get(req_id, "")
                or ("" if completed else f"Timed out after {timeout:g}s"),
            }
        )
        client.cancelHistoricalData(req_id)
    return responses


def history_needs_bootstrap(symbol, basket, breadth_rows, watch_rows, force, bootstrap_state):
    table = (
        breadth_rows + watch_rows
        if basket == "both"
        else breadth_rows
        if basket == "breadth"
        else watch_rows
    )
    dated = [row for row in table if row.get("symbol") == symbol]
    iv_count = len({row.get("trade_date") for row in dated if parse_number(row.get("implied_volatility")) is not None})
    price_count = len({row.get("trade_date") for row in dated if parse_number(row.get("spot")) is not None})
    state = bootstrap_state.get(symbol, {})
    now = datetime.now(timezone.utc)
    def due(field, count):
        if force:
            return True
        if count >= 252:
            return False
        previous = state.get(field)
        if not previous:
            return True
        try:
            return now - datetime.fromisoformat(previous.replace("Z", "+00:00")) >= timedelta(days=HISTORY_REFRESH_DAYS)
        except ValueError:
            return True
    return due("iv_last_attempt_utc", iv_count), due("price_last_attempt_utc", price_count)


def load_bootstrap_state():
    return {row["symbol"]: row for row in read_csv(BOOTSTRAP_FILE) if row.get("symbol")}


def historical_rows(symbol, basket, responses):
    iv_bars = {}
    price_bars = {}
    iv_error = ""
    price_error = ""
    for response in responses:
        if response["symbol"] != symbol:
            continue
        if response["what_to_show"] == "OPTION_IMPLIED_VOLATILITY":
            iv_bars.update(
                (bar["trade_date"], bar["close"])
                for bar in response["bars"]
                if bar["close"] is not None and bar["close"] > 0
            )
            iv_error = response["error"]
        else:
            price_bars.update(
                (bar["trade_date"], bar)
                for bar in response["bars"]
                if bar["close"] is not None and bar["close"] > 0
            )
            price_error = response["error"]
    dates = sorted(set(iv_bars) | set(price_bars))
    closes = []
    for trade_date in dates:
        price_bar = price_bars.get(trade_date)
        if price_bar and price_bar["close"] is not None:
            closes.append(price_bar["close"])
        else:
            closes.append(None)
    returns = []
    historical_volatility = {}
    for index, close in enumerate(closes):
        if close is None or index == 0 or closes[index - 1] in (None, 0):
            returns.append(None)
        else:
            returns.append(math.log(close / closes[index - 1]))
        recent_returns = [value for value in returns[max(0, index - 19) : index + 1] if value is not None]
        if len(recent_returns) >= 20:
            historical_volatility[dates[index]] = statistics.pstdev(recent_returns) * math.sqrt(252)
    rows = []
    for index, trade_date in enumerate(dates):
        price_bar = price_bars.get(trade_date, {})
        preceding = [
            close for close in closes[max(0, index - 199) : index + 1] if close is not None
        ]
        sma_200 = statistics.mean(preceding) if len(preceding) >= 200 else None
        rows.append(
            {
                "trade_date": trade_date,
                "captured_at_utc": "",
                "symbol": symbol,
                "basket": basket,
                "is_benchmark": "true" if symbol in BENCHMARKS else "false",
                "spot": price_bar.get("close"),
                "implied_volatility": iv_bars.get(trade_date),
                "historical_volatility": historical_volatility.get(trade_date),
                "sma_200": sma_200,
                "iv_rank_1y": None,
                "iv_percentile_1y": None,
                "rsi_14": None,
                "bid": None,
                "ask": None,
                "spread_pct": None,
                "volume": price_bar.get("volume"),
                "iv_history_count": None,
                "iv_history_status": "ok" if iv_bars else (iv_error or "unavailable"),
                "price_history_status": "ok" if price_bars else (price_error or "unavailable"),
                "status": "historical",
                "error": "; ".join(error for error in (iv_error, price_error) if error),
            }
        )
    return rows, iv_error, price_error


def history_bootstrap_requests(client, symbols, breadth_symbols, watch_symbols, force, timeout):
    all_rows = []
    state_rows = load_bootstrap_state()
    now = datetime.now(timezone.utc).isoformat()
    next_req_id = 5000
    pending = []
    outcomes = defaultdict(dict)
    breadth_existing = read_csv(BREADTH_FILE)
    watch_existing = read_csv(WATCHLIST_FILE)
    for symbol in symbols:
        destinations = []
        if symbol in breadth_symbols:
            destinations.append("breadth")
        if symbol in watch_symbols:
            destinations.append("watchlist")
        basket = "both" if len(destinations) == 2 else destinations[0]
        need_iv, need_price = history_needs_bootstrap(
            symbol,
            basket,
            breadth_existing,
            watch_existing,
            force,
            state_rows,
        )
        for requested, field in (
            (need_iv, "OPTION_IMPLIED_VOLATILITY"),
            (need_price, "TRADES"),
        ):
            if not requested:
                continue
            req_id = next_req_id
            next_req_id += 1
            pending.append((req_id, symbol, field))
            outcomes[symbol][f"{field}_requested"] = now

    print(f"Bootstrapping daily bars for {len(pending)} data series...")
    all_responses = []
    for offset in range(0, len(pending), HISTORY_BATCH_SIZE):
        batch = pending[offset : offset + HISTORY_BATCH_SIZE]
        all_responses.extend(request_history_batch(client, batch, timeout))
        print(f"Completed history requests {min(offset + len(batch), len(pending))}/{len(pending)}")
        if client.connection_error:
            code, message = client.connection_error
            raise RuntimeError(f"TWS API connection error {code}: {message}")
        if client.run_error or not client.isConnected():
            raise RuntimeError(f"TWS API disconnected during history: {client.run_error or 'socket closed'}")

    for symbol in symbols:
        symbol_responses = [response for response in all_responses if response["symbol"] == symbol]
        if not symbol_responses:
            continue
        destinations = []
        if symbol in breadth_symbols:
            destinations.append("breadth")
        if symbol in watch_symbols:
            destinations.append("watchlist")
        for basket in destinations:
            rows, iv_error, price_error = historical_rows(symbol, basket, symbol_responses)
            all_rows.extend(rows)
        for field, error in (
            ("OPTION_IMPLIED_VOLATILITY", iv_error),
            ("TRADES", price_error),
        ):
            if f"{field}_requested" in outcomes[symbol]:
                state_field = "iv_last_attempt_utc" if field == "OPTION_IMPLIED_VOLATILITY" else "price_last_attempt_utc"
                previous = state_rows.get(symbol, {}).get(state_field, "")
                outcomes[symbol][state_field] = now if error or not previous else previous
        if iv_error:
            print(f"{symbol} historical IV unavailable: {iv_error}", file=sys.stderr)
        if price_error:
            print(f"{symbol} historical prices unavailable: {price_error}", file=sys.stderr)

    state_updates = []
    for symbol, values in outcomes.items():
        previous = state_rows.get(symbol, {})
        state_updates.append(
            {
                "symbol": symbol,
                "iv_last_attempt_utc": values.get("iv_last_attempt_utc", previous.get("iv_last_attempt_utc", "")),
                "price_last_attempt_utc": values.get("price_last_attempt_utc", previous.get("price_last_attempt_utc", "")),
            }
        )
    upsert_csv(BOOTSTRAP_FILE, state_updates, BOOTSTRAP_FIELDS, ("symbol",))
    return all_rows


def spread_pct(bid, ask):
    if bid is None or ask is None or bid <= 0 or ask <= bid:
        return None
    midpoint = (bid + ask) / 2
    return (ask - bid) / midpoint * 100


def build_snapshot_rows(symbols, snapshots, existing_rows, trade_date, captured_at, basket):
    prior_by_symbol = defaultdict(list)
    for row in existing_rows:
        if row.get("symbol") in symbols:
            prior_by_symbol[row["symbol"]].append(row)
    output = []
    for symbol in symbols:
        snapshot = snapshots.get(symbol, {})
        previous = max(
            (row for row in prior_by_symbol[symbol] if row.get("trade_date", "") < trade_date),
            key=lambda row: row.get("trade_date", ""),
            default={},
        )
        latest_spot = parse_number(snapshot.get("spot"))
        prior_spot = parse_number(previous.get("spot"))
        rows_with_iv = [
            row for row in prior_by_symbol[symbol]
            if parse_number(row.get("implied_volatility")) is not None
        ]
        iv_history_count = len({row.get("trade_date") for row in rows_with_iv})
        spot = latest_spot if latest_spot is not None else prior_spot
        bid = parse_number(snapshot.get("bid"))
        ask = parse_number(snapshot.get("ask"))
        current_iv = parse_number(snapshot.get("implied_volatility"))
        current_hv = parse_number(snapshot.get("historical_volatility"))
        prior_spots = [
            parse_number(row.get("spot"))
            for row in sorted(
                (item for item in prior_by_symbol[symbol] if item.get("trade_date", "") < trade_date),
                key=lambda item: item.get("trade_date", ""),
            )
        ]
        prior_spots = [value for value in prior_spots if value is not None]
        historical_sma = (
            statistics.mean([*prior_spots[-199:], spot])
            if spot is not None and len(prior_spots) >= 199
            else parse_number(previous.get("sma_200"))
        )
        if current_hv is None and len(prior_spots) >= 20 and spot is not None:
            closes = [*prior_spots[-20:], spot]
            returns = [
                math.log(current / prior)
                for prior, current in zip(closes, closes[1:])
                if prior > 0 and current > 0
            ]
            if len(returns) >= 20:
                current_hv = statistics.pstdev(returns[-20:]) * math.sqrt(252)
        # Snapshot IV is the current observation; historical bars are fallback only.
        status = snapshot.get("status", "no_ticks")
        error = snapshot.get("error", "")
        if latest_spot is None and prior_spot is not None:
            status = "stale"
            error = "; ".join(
                item for item in (error, "current snapshot unavailable; using prior close") if item
            )
        output.append(
            {
                "trade_date": trade_date,
                "captured_at_utc": captured_at,
                "symbol": symbol,
                "basket": basket,
                "is_benchmark": "true" if symbol in BENCHMARKS else "false",
                "spot": spot,
                "implied_volatility": current_iv,
                "historical_volatility": current_hv,
                "sma_200": historical_sma,
                "iv_rank_1y": None,
                "iv_percentile_1y": None,
                "rsi_14": None,
                "bid": bid,
                "ask": ask,
                "spread_pct": spread_pct(bid, ask),
                "volume": parse_number(snapshot.get("volume")),
                "iv_history_count": iv_history_count,
                "iv_history_status": "ok" if current_iv is not None else "unavailable",
                "price_history_status": "ok" if spot is not None else "unavailable",
                "status": status,
                "error": error,
            }
        )
    return output


def build_intraday_rows(snapshot_rows, prior_intraday):
    prior_by_symbol = defaultdict(list)
    for row in prior_intraday:
        if row.get("symbol"):
            prior_by_symbol[row["symbol"]].append(row)
    output = []
    for row in snapshot_rows:
        if parse_number(row.get("spot")) is None or row.get("status") not in ("ok", "partial"):
            continue
        history = sorted(
            prior_by_symbol[row["symbol"]],
            key=lambda item: item.get("captured_at_utc", ""),
        )
        previous = history[-1] if history else {}
        current_spot = parse_number(row.get("spot"))
        previous_spot = parse_number(previous.get("spot"))
        elapsed = None
        same_session = previous.get("trade_date") == row.get("trade_date")
        if same_session and previous.get("captured_at_utc") and row.get("captured_at_utc"):
            try:
                elapsed = (
                    datetime.fromisoformat(row["captured_at_utc"].replace("Z", "+00:00"))
                    - datetime.fromisoformat(previous["captured_at_utc"].replace("Z", "+00:00"))
                ).total_seconds()
            except ValueError:
                elapsed = None
        output.append(
            {
                **row,
                "change_from_previous_snapshot_pct": (
                    pct_change(current_spot, previous_spot) if same_session else None
                ),
                "seconds_since_previous_snapshot": elapsed,
            }
        )
    return output


def pct_change(current, previous):
    if current is None or previous in (None, 0):
        return None
    return (current / previous - 1) * 100


def collect_once(args):
    global DATA_DIR, WATCHLIST_FILE, BREADTH_FILE, INTRADAY_FILE, BOOTSTRAP_FILE
    DATA_DIR = args.data_dir
    WATCHLIST_FILE = DATA_DIR / "watchlist_daily.csv"
    BREADTH_FILE = DATA_DIR / "breadth_daily_members.csv"
    INTRADAY_FILE = DATA_DIR / "watchlist_intraday.csv"
    BOOTSTRAP_FILE = DATA_DIR / "daily_history_bootstrap.csv"

    if any(
        not math.isfinite(value) or value < 0
        for value in (args.iv_high_threshold_pct, args.iv_low_threshold_pct)
    ):
        raise ValueError("IV high/low thresholds must be finite and non-negative")
    threshold_values = (
        args.credit_divergence_pct,
        args.rates_move_pct,
        args.dollar_bid_pct,
        args.spread_stress_pct,
        args.iv_stress_pct,
    )
    if any(not math.isfinite(value) or value < 0 for value in threshold_values):
        raise ValueError("Stress thresholds must be finite and non-negative")
    watch_symbols, breadth_symbols, all_symbols = resolve_symbols(
        args.breadth_file, args.watchlist_extra
    )
    if args.breadth_limit is not None:
        breadth_symbols = breadth_symbols[: args.breadth_limit]
        watch_symbols, breadth_symbols, all_symbols = (
            watch_symbols,
            breadth_symbols,
            list(dict.fromkeys([*watch_symbols, *breadth_symbols])),
        )
    today = datetime.now(ET).date().isoformat()
    captured_at = datetime.now(timezone.utc).isoformat()
    operation = "Backfilling history for" if args.history_only else "Collecting"
    print(
        f"{operation} {len(watch_symbols)} watchlist/reference symbols and "
        f"{len(breadth_symbols)} breadth members"
        + ("" if args.history_only else f" for {today}")
        + "."
    )

    timeout = args.timeout
    client, api_thread = connect_api(timeout)
    try:
        if not args.skip_history:
            bootstrap_rows = history_bootstrap_requests(
                client,
                all_symbols,
                set(breadth_symbols),
                set(watch_symbols),
                args.refresh_history,
                args.history_timeout,
            )
            breadth_bootstrap = [
                row for row in bootstrap_rows if row["basket"] == "breadth"
            ]
            watch_bootstrap = [
                row for row in bootstrap_rows if row["basket"] == "watchlist"
            ]
            upsert_csv(BREADTH_FILE, breadth_bootstrap, BREADTH_FIELDS, ("trade_date", "symbol"))
            upsert_csv(WATCHLIST_FILE, watch_bootstrap, WATCHLIST_FIELDS, ("trade_date", "symbol"))
        snapshots = {} if args.history_only else take_snapshots(client, all_symbols)
    finally:
        if client.isConnected():
            client.disconnect()
        if api_thread:
            api_thread.join(timeout=1)

    new_breadth = []
    new_watch = []
    if not args.history_only:
        new_breadth = build_snapshot_rows(
            breadth_symbols,
            snapshots,
            read_csv(BREADTH_FILE),
            today,
            captured_at,
            "breadth",
        )
        new_watch = build_snapshot_rows(
            watch_symbols,
            snapshots,
            read_csv(WATCHLIST_FILE),
            today,
            captured_at,
            "watchlist",
        )
        new_intraday = build_intraday_rows(new_watch, read_csv(INTRADAY_FILE))
        upsert_csv(BREADTH_FILE, new_breadth, BREADTH_FIELDS, ("trade_date", "symbol"))
        upsert_csv(WATCHLIST_FILE, new_watch, WATCHLIST_FIELDS, ("trade_date", "symbol"))
        upsert_csv(
            INTRADAY_FILE,
            new_intraday,
            INTRADAY_FIELDS,
            ("captured_at_utc", "symbol"),
        )

    breadth_history = read_csv(BREADTH_FILE)
    from src.analytics.liquidity_dashboard import build_analytics, run_dashboard

    analytics = build_analytics(
        breadth_history,
        read_csv(WATCHLIST_FILE),
        iv_high_threshold_pct=args.iv_high_threshold_pct,
        iv_low_threshold_pct=args.iv_low_threshold_pct,
        thresholds={
            "credit_divergence_pct": args.credit_divergence_pct,
            "rates_move_pct": args.rates_move_pct,
            "dollar_bid_pct": args.dollar_bid_pct,
            "spread_stress_pct": args.spread_stress_pct,
            "iv_stress_pct": args.iv_stress_pct,
        },
    )
    upsert_csv(
        BREADTH_FILE,
        analytics["member_rows"],
        BREADTH_FIELDS,
        ("trade_date", "symbol"),
        overwrite_fields=(
            "iv_history_count",
            "iv_rank_1y",
            "iv_percentile_1y",
            "rsi_14",
            "near_1y_iv_high",
            "near_1y_iv_low",
            "above_200dma",
        ),
    )
    upsert_csv(
        WATCHLIST_FILE,
        analytics["watchlist_rows"],
        WATCHLIST_FIELDS,
        ("trade_date", "symbol"),
        overwrite_fields=(
            "daily_change_pct",
            "iv_hv_spread_pts",
            "iv_hv_ratio",
            "distance_ma20_pct",
            "distance_ma50_pct",
            "distance_high20_pct",
            "distance_low20_pct",
            "iv_rank_1y",
            "iv_percentile_1y",
            "rsi_14",
            "credit_vs_equity_tone",
            "rates_duration_tone",
            "dollar_funding_tone",
            "stress_signal_count",
            "liquidity_stress_flag",
        ),
    )
    upsert_csv(
        DATA_DIR / "breadth_daily_summary.csv",
        analytics["breadth_summaries"],
        analytics["breadth_fields"],
        ("trade_date",),
        overwrite_fields=analytics["breadth_fields"][1:],
    )
    dashboard = run_dashboard(
        watch_rows=analytics["watchlist_rows"],
        breadth_summaries=analytics["breadth_summaries"],
        intraday_rows=read_csv(INTRADAY_FILE),
        calendar_path=args.calendar,
        output_dir=DATA_DIR,
        thresholds={
            "credit_divergence_pct": args.credit_divergence_pct,
            "rates_move_pct": args.rates_move_pct,
            "dollar_bid_pct": args.dollar_bid_pct,
            "spread_stress_pct": args.spread_stress_pct,
            "iv_stress_pct": args.iv_stress_pct,
        },
    )
    persist_rows("watchlist_daily", dashboard["watch_rows"], WATCHLIST_FIELDS)
    persist_rows("breadth_daily_members", analytics["member_rows"], BREADTH_FIELDS)
    persist_rows(
        "watchlist_intraday",
        read_csv(INTRADAY_FILE),
        INTRADAY_FIELDS,
    )
    persist_rows(
        "breadth_daily_summary",
        analytics["breadth_summaries"],
        analytics["breadth_fields"],
    )
    persist_rows(
        "liquidity_stress_daily",
        dashboard["stress_rows"],
        dashboard["stress_fields"],
    )
    failures = sum(row.get("status") not in ("ok", "historical") for row in new_watch + new_breadth)
    print(
        f"Saved {len(new_watch)} watchlist/reference rows and {len(new_breadth)} breadth rows; "
        f"{failures} snapshots need attention."
    )
    if args.history_only:
        print("History-only mode did not create a current-date snapshot.")


def next_daily_run(now):
    for day_offset in range(14):
        candidate_day = now.date() + timedelta(days=day_offset)
        if market_close(candidate_day) is None:
            continue
        for hour, minute in ((9, 45), (15, 45)):
            candidate = datetime(
                candidate_day.year,
                candidate_day.month,
                candidate_day.day,
                hour,
                minute,
                tzinfo=ET,
            )
            if candidate > now:
                return candidate
    raise RuntimeError("Could not find a trading day to schedule")


def scheduled_loop(args):
    while True:
        now = datetime.now(ET)
        next_run = next_daily_run(now)
        print(f"Next daily watchlist capture scheduled for {next_run.isoformat()}", flush=True)
        time.sleep(max(1, (next_run - now).total_seconds()))
        try:
            collect_once(args)
        except (OSError, RuntimeError, TimeoutError, ValueError) as exc:
            print(f"Daily watchlist capture failed: {exc}", file=sys.stderr, flush=True)


def parse_args():
    parser = argparse.ArgumentParser(description="Collect daily IBKR watchlist and volatility breadth data.")
    modes = parser.add_mutually_exclusive_group()
    modes.add_argument("--once", action="store_true", help="collect a snapshot now (default)")
    modes.add_argument("--daily", action="store_true", help="schedule one snapshot at 15:45 ET on trading days")
    modes.add_argument(
        "--history-only",
        action="store_true",
        help="backfill daily IV and price bars without recording a current snapshot",
    )
    parser.add_argument("--breadth-file", type=Path, default=DEFAULT_BREADTH_FILE)
    parser.add_argument("--data-dir", type=Path, default=DATA_DIR)
    parser.add_argument(
        "--breadth-limit",
        type=int,
        help="limit breadth symbols for a small smoke test",
    )
    parser.add_argument(
        "--watchlist-extra",
        action="append",
        default=[],
        help="additional comma-separated watchlist symbols (also reads IBKR_WATCHLIST_EXTRA)",
    )
    parser.add_argument("--calendar", type=Path, default=Path("config/liquidity_calendar.csv"))
    parser.add_argument("--timeout", type=float, default=None)
    parser.add_argument("--history-timeout", type=float, default=60.0)
    parser.add_argument("--skip-history", action="store_true", help="skip IBKR historical bars")
    parser.add_argument("--refresh-history", action="store_true", help="force historical-bar refresh")
    parser.add_argument("--iv-high-threshold-pct", type=float, default=10.0)
    parser.add_argument("--iv-low-threshold-pct", type=float, default=10.0)
    parser.add_argument("--credit-divergence-pct", type=float, default=1.0)
    parser.add_argument("--rates-move-pct", type=float, default=1.5)
    parser.add_argument("--dollar-bid-pct", type=float, default=0.75)
    parser.add_argument("--spread-stress-pct", type=float, default=1.0)
    parser.add_argument("--iv-stress-pct", type=float, default=35.0)
    args = parser.parse_args()
    args.watchlist_extra = [
        item.strip().upper()
        for value in [os.getenv("IBKR_WATCHLIST_EXTRA", ""), *args.watchlist_extra]
        for item in value.split(",")
        if item.strip()
    ]
    try:
        _, _, _, configured_timeout = read_config()
    except ValueError as exc:
        parser.error(str(exc))
    args.timeout = args.timeout or configured_timeout
    if not math.isfinite(args.timeout) or args.timeout <= 0:
        parser.error("--timeout must be positive")
    if not math.isfinite(args.history_timeout) or args.history_timeout <= 0:
        parser.error("--history-timeout must be positive")
    if args.breadth_limit is not None and args.breadth_limit < 1:
        parser.error("--breadth-limit must be positive")
    if args.history_only and args.skip_history:
        parser.error("--history-only cannot be combined with --skip-history")
    return args


def main():
    args = parse_args()
    if args.daily:
        scheduled_loop(args)
        return 0
    try:
        collect_once(args)
        return 0
    except (OSError, RuntimeError, TimeoutError, ValueError, csv.Error) as exc:
        print(f"Daily collection failed: {exc}", file=sys.stderr)
        return 1


if __name__ == "__main__":
    sys.exit(main())
