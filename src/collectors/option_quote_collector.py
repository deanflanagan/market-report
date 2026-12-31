import argparse
import csv
import fcntl
import math
import os
import socket
import sys
import threading
import time
from datetime import date, datetime, time as day_time, timedelta, timezone
from pathlib import Path
from zoneinfo import ZoneInfo

from ibapi.contract import Contract

from src.infrastructure.connection import ConnectionTest, connection_hint, read_config, wait_for_handshake
from src.infrastructure.database import persist_rows


SYMBOLS = ("QQQ", "SPY", "AVGO", "SOXX", "FCX", "NTR")
ET = ZoneInfo("America/New_York")
MAX_DTE = 75
MONEYNESS = 0.15
BATCH_SIZE = 40
REQUEST_INTERVAL = 0.05
QUOTE_COLLECTION_SECONDS = 3.0
DATA_FILE = Path("data/skew_history.csv")
FARM_STATUS_CODES = {2104, 2106, 2158}
GREEK_FIELDS = (
    "implied_volatility",
    "delta",
    "option_price",
    "pv_dividend",
    "gamma",
    "vega",
    "theta",
    "underlying_price",
)
GREEK_TICK_TYPES = {10: "bid", 11: "ask", 12: "last", 13: "model"}
PRICE_TICK_TYPES = {
    1: "bid",
    2: "ask",
    4: "last",
    6: "high",
    7: "low",
    9: "close",
    14: "open",
    66: "bid",
    67: "ask",
    68: "last",
    72: "high",
    73: "low",
    75: "close",
}
SIZE_TICK_TYPES = {
    0: "bid_size",
    3: "ask_size",
    5: "last_size",
    8: "volume",
    27: "call_open_interest",
    28: "put_open_interest",
    29: "call_volume",
    30: "put_volume",
}
GENERIC_TICK_TYPES = {
    23: "historical_volatility",
    24: "implied_volatility",
}
CSV_FIELDS = [
    "captured_at_utc",
    "quote_updated_at_utc",
    "symbol",
    "underlying_con_id",
    "underlying_price",
    "underlying_market_data_type",
    "underlying_historical_volatility",
    "underlying_implied_volatility",
    "expiration",
    "dte",
    "strike",
    "right",
    "trading_class",
    "multiplier",
    "exchange",
    "market_data_type",
    "bid",
    "ask",
    "last",
    "open",
    "high",
    "low",
    "close",
    "bid_size",
    "ask_size",
    "last_size",
    "volume",
    "call_volume",
    "put_volume",
    "open_interest",
    "call_open_interest",
    "put_open_interest",
    "quote_implied_volatility",
    "quote_historical_volatility",
    "status",
    "error",
]
for _greek_source in GREEK_TICK_TYPES.values():
    CSV_FIELDS.extend(f"{_greek_source}_{field}" for field in GREEK_FIELDS)


def new_market_data():
    return {
        "prices": {},
        "sizes": {},
        "generic": {},
        "greeks": {},
        "market_data_type": None,
        "updated_at": None,
    }


def valid_number(value, allow_negative=False):
    if not isinstance(value, (int, float)):
        return False
    if not math.isfinite(value) or abs(value) > 1e100 or value == -2:
        return False
    return allow_negative or value >= 0


class QuoteCollector(ConnectionTest):
    def __init__(self):
        super().__init__()
        self.contracts = {}
        self.contract_done = {}
        self.option_params = {}
        self.option_params_done = {}
        self.market_data = {}
        self.request_errors = {}

    def managedAccounts(self, accounts_list):
        self.managed_accounts.set()

    def nextValidId(self, order_id):
        self.next_valid_id.set()

    def contractDetails(self, req_id, details):
        self.contracts.setdefault(req_id, []).append(details.contract)

    def contractDetailsEnd(self, req_id):
        self.contract_done[req_id].set()

    def securityDefinitionOptionParameter(
        self,
        req_id,
        exchange,
        underlying_con_id,
        trading_class,
        multiplier,
        expirations,
        strikes,
    ):
        self.option_params.setdefault(req_id, []).append(
            (exchange, trading_class, multiplier, expirations, strikes)
        )

    def securityDefinitionOptionParameterEnd(self, req_id):
        self.option_params_done[req_id].set()

    def marketDataType(self, req_id, market_data_type):
        self.market_data[req_id]["market_data_type"] = market_data_type

    def tickPrice(self, req_id, tick_type, price, attrib):
        field = PRICE_TICK_TYPES.get(tick_type)
        if field and valid_number(price):
            quote = self.market_data[req_id]
            quote["prices"][field] = price
            quote["updated_at"] = datetime.now(timezone.utc).isoformat()

    def tickSize(self, req_id, tick_type, size):
        field = SIZE_TICK_TYPES.get(tick_type)
        if field and valid_number(size):
            self.market_data[req_id]["sizes"][field] = size

    def tickGeneric(self, req_id, tick_type, value):
        field = GENERIC_TICK_TYPES.get(tick_type)
        if field and valid_number(value):
            self.market_data[req_id]["generic"][field] = value
            self.market_data[req_id]["updated_at"] = datetime.now(timezone.utc).isoformat()

    def tickOptionComputation(
        self,
        req_id,
        tick_type,
        tick_attrib,
        implied_volatility,
        delta,
        option_price,
        pv_dividend,
        gamma,
        vega,
        theta,
        underlying_price,
    ):
        source = GREEK_TICK_TYPES.get(tick_type)
        if source is None:
            return
        raw_values = {
            "implied_volatility": implied_volatility,
            "delta": delta,
            "option_price": option_price,
            "pv_dividend": pv_dividend,
            "gamma": gamma,
            "vega": vega,
            "theta": theta,
            "underlying_price": underlying_price,
        }
        values = {}
        for field, value in raw_values.items():
            allow_negative = field in ("delta", "theta")
            if valid_number(value, allow_negative=allow_negative):
                values[field] = value
        self.market_data[req_id]["greeks"][source] = values
        self.market_data[req_id]["updated_at"] = datetime.now(timezone.utc).isoformat()

    def error(self, req_id, error_code, error_string, *args):
        if error_code in FARM_STATUS_CODES:
            return
        if error_code in (502, 504, 326):
            super().error(req_id, error_code, error_string, *args)
            return
        if req_id >= 0:
            self.request_errors[req_id] = f"{error_code}: {error_string}"
            if req_id in self.contract_done:
                self.contract_done[req_id].set()
            if req_id in self.option_params_done:
                self.option_params_done[req_id].set()


def wait_for_event(client, event, timeout, description):
    if not event.wait(timeout):
        raise TimeoutError(f"Timed out waiting for {description}")
    if client.run_error:
        raise RuntimeError(f"IBKR API reader stopped: {client.run_error}")


def resolve_underlying(client, req_id, symbol, timeout):
    contract = Contract()
    contract.symbol = symbol
    contract.secType = "STK"
    contract.exchange = "SMART"
    contract.currency = "USD"

    client.contracts[req_id] = []
    client.contract_done[req_id] = threading.Event()
    client.reqContractDetails(req_id, contract)
    wait_for_event(
        client,
        client.contract_done[req_id],
        timeout,
        f"{symbol} underlying contract",
    )
    by_con_id = {
        candidate.conId: candidate
        for candidate in client.contracts[req_id]
        if candidate.conId
    }
    if len(by_con_id) != 1:
        error = client.request_errors.get(req_id, "")
        found = ", ".join(str(con_id) for con_id in sorted(by_con_id)) or "none"
        raise RuntimeError(
            f"{symbol}: expected one underlying contract, found {found}"
            + (f" ({error})" if error else "")
        )
    return next(iter(by_con_id.values()))


def get_underlying_quote(client, req_id, contract):
    client.market_data[req_id] = new_market_data()
    client.reqMktData(req_id, contract, "104,106", False, False, [])
    deadline = time.monotonic() + 5.0
    quote = client.market_data[req_id]
    while time.monotonic() < deadline:
        prices = quote["prices"]
        if "last" in prices or ("bid" in prices and "ask" in prices):
            break
        time.sleep(0.05)
    client.cancelMktData(req_id)

    prices = quote["prices"]
    if "last" in prices:
        spot = prices["last"]
    elif "bid" in prices and "ask" in prices:
        spot = (prices["bid"] + prices["ask"]) / 2
    else:
        spot = prices.get("close")
    if spot is None or spot <= 0:
        error = client.request_errors.get(req_id, "no usable price tick received")
        raise RuntimeError(f"{contract.symbol}: unable to determine underlying price ({error})")
    return spot, quote


def get_option_parameters(client, req_id, symbol, underlying, timeout):
    client.option_params[req_id] = []
    client.option_params_done[req_id] = threading.Event()
    client.reqSecDefOptParams(
        req_id,
        symbol,
        "",
        underlying.secType,
        underlying.conId,
    )
    wait_for_event(
        client,
        client.option_params_done[req_id],
        timeout,
        f"{symbol} option parameters",
    )
    params = [
        param
        for param in client.option_params[req_id]
        if param[0] == "SMART" and param[1] == symbol
    ]
    if not params:
        raise RuntimeError(f"{symbol}: no SMART/{symbol} option parameter set returned")
    return params[0]


def is_monthly_expiration(expiration):
    if expiration.weekday() == 4 and 15 <= expiration.day <= 21:
        return True
    return (
        expiration.weekday() == 3
        and 14 <= expiration.day <= 20
        and expiration + timedelta(days=1) in market_holidays(expiration.year)
    )


def plan_contracts(client, timeout, symbols=SYMBOLS):
    today = datetime.now(ET).date()
    last_date = today + timedelta(days=MAX_DTE)
    candidates = []
    next_contract_req_id = 1
    next_quote_req_id = 3000
    next_chain_req_id = 1000

    for symbol in symbols:
        underlying = resolve_underlying(
            client,
            next_contract_req_id,
            symbol,
            timeout,
        )
        next_contract_req_id += 1
        spot, underlying_quote = get_underlying_quote(
            client,
            next_quote_req_id,
            underlying,
        )
        next_quote_req_id += 1
        exchange, trading_class, multiplier, expirations, strikes = get_option_parameters(
            client,
            next_chain_req_id,
            symbol,
            underlying,
            timeout,
        )
        next_chain_req_id += 1

        monthly_expirations = sorted(
            expiration
            for value in expirations
            if len(value) == 8
            for expiration in [date(int(value[:4]), int(value[4:6]), int(value[6:]))]
            if today <= expiration <= last_date and is_monthly_expiration(expiration)
        )
        min_strike = spot * (1 - MONEYNESS)
        max_strike = spot * (1 + MONEYNESS)
        selected_strikes = sorted(
            float(strike)
            for strike in strikes
            if math.isfinite(float(strike)) and min_strike <= float(strike) <= max_strike
        )
        for expiration in monthly_expirations:
            for strike in selected_strikes:
                for right in ("C", "P"):
                    option = Contract()
                    option.symbol = symbol
                    option.secType = "OPT"
                    option.exchange = "SMART"
                    option.currency = "USD"
                    option.lastTradeDateOrContractMonth = expiration.strftime("%Y%m%d")
                    option.strike = strike
                    option.right = right
                    option.multiplier = multiplier
                    option.tradingClass = trading_class
                    candidates.append(
                        {
                            "symbol": symbol,
                            "underlying": underlying,
                            "spot": spot,
                            "underlying_quote": underlying_quote,
                            "expiration": expiration,
                            "strike": strike,
                            "right": right,
                            "trading_class": trading_class,
                            "multiplier": multiplier,
                            "contract": option,
                        }
                    )

        expiry_text = ", ".join(
            f"{expiration:%Y-%m-%d} ({(expiration - today).days} DTE)"
            for expiration in monthly_expirations
        ) or "none"
        ticker_count = len(monthly_expirations) * len(selected_strikes) * 2
        print(
            f"{symbol}: spot={spot:.2f}, monthly expirations={expiry_text}, "
            f"strikes in +/-15%={len(selected_strikes)}, option contracts={ticker_count}"
        )

    candidates.sort(
        key=lambda item: (
            symbols.index(item["symbol"]),
            item["expiration"],
            abs(item["strike"] / item["spot"] - 1),
            item["strike"],
            item["right"],
        )
    )
    return candidates


def append_csv(rows):
    if not rows:
        return
    DATA_FILE.parent.mkdir(parents=True, exist_ok=True)
    with DATA_FILE.open("a", newline="", encoding="utf-8") as output:
        fcntl.flock(output.fileno(), fcntl.LOCK_EX)
        writer = csv.DictWriter(output, fieldnames=CSV_FIELDS, extrasaction="ignore")
        if os.fstat(output.fileno()).st_size == 0:
            writer.writeheader()
        writer.writerows(rows)
        output.flush()
        fcntl.flock(output.fileno(), fcntl.LOCK_UN)
    persist_rows(
        "option_quotes",
        rows,
        CSV_FIELDS,
    )


def quote_row(client, req_id, candidate, captured_at):
    quote = client.market_data[req_id]
    prices = quote["prices"]
    sizes = quote["sizes"]
    generic = quote["generic"]
    error = client.request_errors.get(req_id, "")
    row = {
        "captured_at_utc": captured_at,
        "quote_updated_at_utc": quote["updated_at"],
        "symbol": candidate["symbol"],
        "underlying_con_id": candidate["underlying"].conId,
        "underlying_price": candidate["spot"],
        "underlying_market_data_type": candidate["underlying_quote"]["market_data_type"],
        "underlying_historical_volatility": candidate["underlying_quote"]["generic"].get(
            "historical_volatility"
        ),
        "underlying_implied_volatility": candidate["underlying_quote"]["generic"].get(
            "implied_volatility"
        ),
        "expiration": candidate["expiration"].strftime("%Y%m%d"),
        "dte": (candidate["expiration"] - datetime.now(ET).date()).days,
        "strike": candidate["strike"],
        "right": candidate["right"],
        "trading_class": candidate["trading_class"],
        "multiplier": candidate["multiplier"],
        "exchange": "SMART",
        "market_data_type": quote["market_data_type"],
        "bid": prices.get("bid"),
        "ask": prices.get("ask"),
        "last": prices.get("last"),
        "open": prices.get("open"),
        "high": prices.get("high"),
        "low": prices.get("low"),
        "close": prices.get("close"),
        "bid_size": sizes.get("bid_size"),
        "ask_size": sizes.get("ask_size"),
        "last_size": sizes.get("last_size"),
        "call_volume": sizes.get("call_volume"),
        "put_volume": sizes.get("put_volume"),
        "call_open_interest": sizes.get("call_open_interest"),
        "put_open_interest": sizes.get("put_open_interest"),
        "quote_implied_volatility": generic.get("implied_volatility"),
        "quote_historical_volatility": generic.get("historical_volatility"),
        "status": (
            "api_error"
            if error
            else "ok"
            if prices or any(quote["greeks"].values())
            else "no_ticks"
        ),
        "error": error,
    }
    row["volume"] = sizes.get("volume")
    if row["volume"] is None:
        volume_field = "call_volume" if candidate["right"] == "C" else "put_volume"
        row["volume"] = sizes.get(volume_field)
    open_interest_field = (
        "call_open_interest" if candidate["right"] == "C" else "put_open_interest"
    )
    row["open_interest"] = sizes.get(open_interest_field)

    for source in GREEK_TICK_TYPES.values():
        greek_values = quote["greeks"].get(source, {})
        for field in GREEK_FIELDS:
            row[f"{source}_{field}"] = greek_values.get(field)
    return row


def capture_quotes(client, candidates, max_contracts=None):
    if max_contracts is not None:
        original_count = len(candidates)
        candidates = candidates[:max_contracts]
        print(f"Limited capture to {len(candidates)} of {original_count} option contracts")
    if not candidates:
        print("No monthly option contracts match the date and moneyness filters.")
        return 0

    print(f"Requesting market data for {len(candidates)} option contracts in batches...")
    saved_rows = 0
    unavailable_contracts = 0
    next_req_id = 5000
    for offset in range(0, len(candidates), BATCH_SIZE):
        batch = candidates[offset : offset + BATCH_SIZE]
        request_ids = []
        for candidate in batch:
            req_id = next_req_id
            next_req_id += 1
            candidate["req_id"] = req_id
            client.market_data[req_id] = new_market_data()
            client.reqMktData(
                req_id,
                candidate["contract"],
                "100,101",
                False,
                False,
                [],
            )
            request_ids.append(req_id)
            time.sleep(REQUEST_INTERVAL)

        time.sleep(QUOTE_COLLECTION_SECONDS)
        captured_at = datetime.now(timezone.utc).isoformat()
        rows = []
        for req_id, candidate in zip(request_ids, batch):
            client.cancelMktData(req_id)
            error = client.request_errors.get(req_id, "")
            if error.startswith("200:"):
                unavailable_contracts += 1
                continue
            rows.append(quote_row(client, req_id, candidate, captured_at))
        append_csv(rows)
        saved_rows += len(rows)
        print(
            f"Processed {offset + len(batch)}/{len(candidates)} contracts; "
            f"saved {saved_rows} rows, skipped {unavailable_contracts} unavailable "
            f"combinations (batch {offset // BATCH_SIZE + 1})"
        )
        if client.connection_error:
            code, message = client.connection_error
            raise RuntimeError(f"TWS API connection error {code}: {message}")
        if client.run_error or not client.isConnected():
            raise RuntimeError(
                f"TWS API disconnected during capture: {client.run_error or 'socket closed'}"
            )
        if offset + BATCH_SIZE < len(candidates):
            time.sleep(0.5)
    print(
        f"Capture complete: {saved_rows} rows saved; "
        f"{unavailable_contracts} unavailable option combinations skipped; "
        f"output={DATA_FILE}"
    )
    return saved_rows


def connect_api(timeout):
    host, port, client_id, _ = read_config()
    client = QuoteCollector()
    api_thread = None
    print(
        f"Connecting to TWS at {host}:{port} (client ID {client_id})...",
        flush=True,
    )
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
        if api_thread is not None:
            api_thread.join(timeout=1)
        raise


def capture_once(timeout, plan_only=False, max_contracts=None, symbols=SYMBOLS):
    client = None
    api_thread = None
    try:
        client, api_thread = connect_api(timeout)
        candidates = plan_contracts(client, timeout, symbols=symbols)
        print(f"Candidate option combinations to check: {len(candidates)}")
        if plan_only:
            return 0
        return capture_quotes(
            client,
            candidates,
            max_contracts=max_contracts,
        )
    finally:
        if client is not None and client.isConnected():
            client.disconnect()
        if api_thread is not None:
            api_thread.join(timeout=1)


def nth_weekday(year, month, weekday, occurrence):
    first = date(year, month, 1)
    return first + timedelta(days=(weekday - first.weekday()) % 7 + 7 * (occurrence - 1))


def last_weekday(year, month, weekday):
    if month == 12:
        next_month = date(year + 1, 1, 1)
    else:
        next_month = date(year, month + 1, 1)
    last_day = next_month - timedelta(days=1)
    return last_day - timedelta(days=(last_day.weekday() - weekday) % 7)


def observed(day):
    if day.weekday() == 5:
        return day - timedelta(days=1)
    if day.weekday() == 6:
        return day + timedelta(days=1)
    return day


def easter_sunday(year):
    a = year % 19
    b, c = divmod(year, 100)
    d, e = divmod(b, 4)
    f = (b + 8) // 25
    g = (b - f + 1) // 3
    h = (19 * a + b - d - g + 15) % 30
    i, k = divmod(c, 4)
    l = (32 + 2 * e + 2 * i - h - k) % 7
    m = (a + 11 * h + 22 * l) // 451
    month = (h + l - 7 * m + 114) // 31
    day = (h + l - 7 * m + 114) % 31 + 1
    return date(year, month, day)


def market_holidays(year):
    holidays = set()
    for holiday_year in (year - 1, year, year + 1):
        holidays.update(
            {
                observed(date(holiday_year, 1, 1)),
                nth_weekday(holiday_year, 1, 0, 3),
                nth_weekday(holiday_year, 2, 0, 3),
                easter_sunday(holiday_year) - timedelta(days=2),
                last_weekday(holiday_year, 5, 0),
                observed(date(holiday_year, 6, 19)),
                observed(date(holiday_year, 7, 4)),
                nth_weekday(holiday_year, 9, 0, 1),
                nth_weekday(holiday_year, 11, 3, 4),
                observed(date(holiday_year, 12, 25)),
            }
        )
    return holidays


def is_early_close(day):
    thanksgiving = nth_weekday(day.year, 11, 3, 4)
    if day == thanksgiving + timedelta(days=1):
        return True
    if day.month == 12 and day.day == 24 and day.weekday() < 5:
        return True
    july_fourth = date(day.year, 7, 4)
    return day in (july_fourth - timedelta(days=1), july_fourth - timedelta(days=2)) and day.weekday() < 5


def market_close(day):
    if day.weekday() >= 5 or day in market_holidays(day.year):
        return None
    return day_time(13, 0) if is_early_close(day) else day_time(16, 0)


def market_is_open(moment):
    close = market_close(moment.date())
    return close is not None and day_time(9, 30) <= moment.timetz().replace(tzinfo=None) < close


def next_hourly_session_time(moment):
    day = moment.date()
    for offset in range(11):
        candidate_day = day + timedelta(days=offset)
        close = market_close(candidate_day)
        if close is None:
            continue
        opening = datetime.combine(candidate_day, day_time(9, 30), tzinfo=ET)
        closing = datetime.combine(candidate_day, close, tzinfo=ET)
        slot = opening
        while slot < closing:
            if slot >= moment:
                return slot
            slot += timedelta(hours=1)
    raise RuntimeError("Could not find the next market session")


def hourly_loop(timeout, symbols=SYMBOLS):
    while True:
        now = datetime.now(ET)
        if market_is_open(now):
            print(f"Starting hourly capture at {now.isoformat()}")
            try:
                capture_once(timeout, symbols=symbols)
            except (OSError, RuntimeError, TimeoutError) as exc:
                print(f"Hourly capture failed: {exc}", file=sys.stderr, flush=True)
            now = datetime.now(ET)
        next_run = next_hourly_session_time(now)
        print(f"Next capture scheduled for {next_run.isoformat()}")
        time.sleep(max(1, (next_run - now).total_seconds()))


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
    invalid = [
        symbol
        for symbol in symbols
        if not all(char.isalnum() or char in ".-" for char in symbol)
    ]
    if invalid:
        raise argparse.ArgumentTypeError(
            "ticker symbols may contain only letters, numbers, periods, and hyphens"
        )
    return symbols


def parse_args():
    parser = argparse.ArgumentParser(description="Collect IBKR option quotes and Greeks.")
    modes = parser.add_mutually_exclusive_group()
    modes.add_argument("--once", action="store_true", help="collect one snapshot (the default)")
    modes.add_argument("--hourly", action="store_true", help="sample hourly during U.S. market hours")
    modes.add_argument("--plan", action="store_true", help="show the contract count without saving quotes")
    parser.add_argument(
        "--max-contracts",
        type=int,
        help="limit a one-shot capture to this many contracts (for a quick smoke test)",
    )
    parser.add_argument(
        "--symbols",
        type=parse_symbol_list,
        default=SYMBOLS,
        help="comma-separated ticker symbols (defaults to the configured core list)",
    )
    args = parser.parse_args()
    if args.max_contracts is not None and args.max_contracts < 1:
        parser.error("--max-contracts must be a positive integer")
    if args.hourly and args.max_contracts is not None:
        parser.error("--max-contracts cannot be used with --hourly")
    return args


def main():
    args = parse_args()
    try:
        _, _, _, timeout = read_config()
    except ValueError as exc:
        print(f"Configuration error: {exc}", file=sys.stderr)
        return 2
    if args.hourly:
        hourly_loop(timeout, symbols=args.symbols)
        return 0
    try:
        capture_once(
            timeout,
            plan_only=args.plan,
            max_contracts=args.max_contracts,
            symbols=args.symbols,
        )
        return 0
    except (OSError, RuntimeError, TimeoutError) as exc:
        print(f"Collection failed: {exc}", file=sys.stderr)
        return 1


if __name__ == "__main__":
    sys.exit(main())
