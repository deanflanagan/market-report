import socket
import sys
import threading

from ibapi.contract import Contract

from src.infrastructure.connection import ConnectionTest, connection_hint, read_config, wait_for_handshake


SYMBOLS = ("QQQ", "SPY", "AVGO", "SOXX", "FCX", "NTR")
FARM_STATUS_CODES = {2104, 2106, 2158}


class OptionChainProbe(ConnectionTest):
    def __init__(self):
        super().__init__()
        self.contracts = {}
        self.contract_done = {}
        self.option_params = {}
        self.option_params_done = {}

    def managedAccounts(self, accounts_list):
        self.managed_accounts.set()

    def contractDetails(self, req_id, details):
        self.contracts.setdefault(req_id, []).append(details.contract)

    def contractDetailsEnd(self, req_id):
        self.contract_done[req_id].set()

    def securityDefinitionOptionParameter(
        self, req_id, exchange, underlying_con_id, trading_class, multiplier,
        expirations, strikes
    ):
        self.option_params.setdefault(req_id, []).append(
            (exchange, trading_class, multiplier, expirations, strikes)
        )

    def securityDefinitionOptionParameterEnd(self, req_id):
        self.option_params_done[req_id].set()

    def error(self, req_id, error_code, error_string, *args):
        if error_code not in FARM_STATUS_CODES:
            super().error(req_id, error_code, error_string, *args)


def resolve_underlying(client, req_id, symbol, timeout):
    contract = Contract()
    contract.symbol = symbol
    contract.secType = "STK"
    contract.exchange = "SMART"
    contract.currency = "USD"

    client.contracts[req_id] = []
    client.contract_done[req_id] = threading.Event()
    client.reqContractDetails(req_id, contract)
    if not client.contract_done[req_id].wait(timeout):
        print(f"{symbol}: timed out resolving underlying contract")
        return None

    by_con_id = {
        candidate.conId: candidate
        for candidate in client.contracts[req_id]
        if candidate.conId
    }
    if len(by_con_id) != 1:
        found = ", ".join(str(con_id) for con_id in sorted(by_con_id)) or "none"
        print(f"{symbol}: expected one underlying contract, found {found}")
        return None
    return next(iter(by_con_id.values()))


def print_chain_summary(symbol, contract, params):
    print(f"{symbol} (conId {contract.conId}):")
    if not params:
        print("  No option parameter sets returned")
        return

    matching = [
        param for param in params
        if param[0] == "SMART" and param[1] == symbol
    ]
    if not matching:
        matching = [param for param in params if param[0] == "SMART"]
    if not matching:
        print("  No SMART option parameter set returned")
        return

    for exchange, trading_class, multiplier, expirations, strikes in matching:
        jan_expirations = sorted(exp for exp in expirations if exp.startswith("202701"))
        has_feb_19 = "20270219" in expirations
        jan_summary = ",".join(jan_expirations) if jan_expirations else "none"
        print(
            f"  {exchange}/{trading_class} multiplier={multiplier}: "
            f"Jan-2027=[{jan_summary}], Feb-19-2027="
            f"{'yes' if has_feb_19 else 'no'}, "
            f"listed strikes={len(strikes)} across expirations"
        )


def main():
    try:
        host, port, client_id, timeout = read_config()
    except ValueError as exc:
        print(f"Configuration error: {exc}", file=sys.stderr)
        return 2

    client = OptionChainProbe()
    api_thread = None
    print(f"Connecting to TWS at {host}:{port} (client ID {client_id})...")

    original_timeout = socket.getdefaulttimeout()
    try:
        socket.setdefaulttimeout(timeout)
        client.connect(host, port, client_id)
    except (OSError, socket.timeout) as exc:
        print(f"Connection failed: {connection_hint(exc, host, port)}", file=sys.stderr)
        return 1
    finally:
        socket.setdefaulttimeout(original_timeout)

    try:
        if not client.isConnected():
            print("Connection failed: TWS did not establish the API socket.", file=sys.stderr)
            return 1
        client.conn.socket.settimeout(min(timeout, 1.0))
        api_thread = threading.Thread(target=client.run_api, daemon=True)
        api_thread.start()
        wait_for_handshake(client, timeout)

        resolved_count = 0
        for req_id, symbol in enumerate(SYMBOLS, start=1):
            contract = resolve_underlying(client, req_id, symbol, timeout)
            if contract is None:
                continue
            resolved_count += 1

            option_req_id = 1000 + req_id
            client.option_params[option_req_id] = []
            client.option_params_done[option_req_id] = threading.Event()
            client.reqSecDefOptParams(
                option_req_id,
                symbol,
                "",
                contract.secType,
                contract.conId,
            )
            if not client.option_params_done[option_req_id].wait(timeout):
                print(f"{symbol} (conId {contract.conId}): timed out loading option chains")
                continue
            print_chain_summary(
                symbol, contract, client.option_params[option_req_id]
            )

        return 0 if resolved_count else 1
    except (RuntimeError, TimeoutError) as exc:
        print(f"API probe failed: {exc}", file=sys.stderr)
        return 1
    finally:
        if client.isConnected():
            client.disconnect()
        if api_thread is not None:
            api_thread.join(timeout=1)


if __name__ == "__main__":
    sys.exit(main())
