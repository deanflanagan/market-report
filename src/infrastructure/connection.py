import math
import os
import socket
import sys
import threading
import time

from ibapi.client import EClient
from ibapi.wrapper import EWrapper


class ConnectionTest(EWrapper, EClient):
    def __init__(self):
        EClient.__init__(self, self)
        self.next_valid_id = threading.Event()
        self.managed_accounts = threading.Event()
        self.run_error = None
        self.connection_error = None
        self.client_id_error = None

    def nextValidId(self, order_id):
        print(f"nextValidId: {order_id}", flush=True)
        self.next_valid_id.set()

    def managedAccounts(self, accounts_list):
        print(f"managedAccounts: {accounts_list}", flush=True)
        self.managed_accounts.set()

    def error(self, req_id, error_code, error_string, *args):
        print(
            f"IBKR API message (request {req_id}, code {error_code}): "
            f"{error_string}",
            file=sys.stderr,
            flush=True,
        )
        if error_code in (502, 504):
            self.connection_error = (error_code, error_string)
        elif error_code == 326:
            self.client_id_error = error_string

    def run_api(self):
        try:
            self.run()
        except (OSError, RuntimeError, ValueError) as exc:
            self.run_error = exc


def read_config():
    try:
        host = os.getenv("IBKR_HOST", "host.docker.internal")
        port = int(os.getenv("IBKR_PORT", "7496"))
        client_id = int(os.getenv("IBKR_CLIENT_ID", "101"))
        timeout = float(os.getenv("IBKR_CONNECT_TIMEOUT", "10"))
    except ValueError as exc:
        raise ValueError("IBKR_PORT, IBKR_CLIENT_ID, and IBKR_CONNECT_TIMEOUT must be numeric") from exc

    if not host:
        raise ValueError("IBKR_HOST must not be empty")
    if not 1 <= port <= 65535:
        raise ValueError("IBKR_PORT must be between 1 and 65535")
    if client_id < 0:
        raise ValueError("IBKR_CLIENT_ID must not be negative")
    if not math.isfinite(timeout) or timeout <= 0:
        raise ValueError("IBKR_CONNECT_TIMEOUT must be a finite number greater than zero")

    return host, port, client_id, timeout


def connection_hint(exc, host, port):
    if isinstance(exc, socket.gaierror):
        return (
            f"Could not resolve IBKR_HOST={host!r}. Check Docker DNS and "
            "the host.docker.internal host-gateway mapping."
        )
    if isinstance(exc, ConnectionRefusedError):
        return (
            f"Connection refused by {host}:{port}. Verify TWS is running, "
            "API socket clients are enabled, and the configured socket port is correct."
        )
    if isinstance(exc, (socket.timeout, TimeoutError)):
        return (
            f"Timed out connecting to {host}:{port}. Check Windows firewall/network "
            "routing, disable TWS's localhost-only restriction for Docker, allow the "
            "container source IP in Trusted IPs, and approve any TWS trust prompt."
        )
    if isinstance(exc, OSError):
        return (
            f"Could not reach {host}:{port}: {exc}. Check the host address, "
            "Windows firewall, and TWS API socket settings."
        )
    return str(exc)


def wait_for_handshake(client, timeout):
    deadline = time.monotonic() + timeout
    while not (client.next_valid_id.is_set() and client.managed_accounts.is_set()):
        if client.client_id_error:
            raise RuntimeError(
                f"IBKR client ID {client.clientId} is already in use. "
                "Choose a different IBKR_CLIENT_ID or close the other API session."
            )
        if client.connection_error:
            code, message = client.connection_error
            raise RuntimeError(f"TWS API connection error {code}: {message}")
        if client.run_error:
            raise RuntimeError(f"IBKR API reader stopped: {client.run_error}")
        if not client.isConnected():
            raise RuntimeError("TWS closed the socket before completing the API handshake")
        if time.monotonic() >= deadline:
            raise TimeoutError(
                "TCP connected, but the API handshake did not finish in time. "
                "Check that API socket clients are enabled, approve any TWS trust "
                "prompt, and allow the Docker client's source IP in Trusted IPs. "
                "If 'Allow connections from localhost only' is enabled, disable it "
                "for this container connection."
            )
        time.sleep(0.05)


def main():
    try:
        host, port, client_id, timeout = read_config()
    except ValueError as exc:
        print(f"Configuration error: {exc}", file=sys.stderr)
        return 2

    client = ConnectionTest()
    api_thread = None
    print(
        f"Connecting to TWS socket at {host}:{port} (client ID {client_id})...",
        flush=True,
    )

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
        if client.connection_error:
            code, message = client.connection_error
            print(
                f"Connection failed: TWS API error {code}: {message}. "
                "Verify API socket clients are enabled, the port is correct, "
                "and the Docker client's source IP is trusted.",
                file=sys.stderr,
            )
            return 1
        if not client.isConnected():
            print(
                "Connection failed: TWS did not establish the API socket. "
                "Verify that TWS is running and that its API socket port is correct.",
                file=sys.stderr,
            )
            return 1
        client.conn.socket.settimeout(min(timeout, 1.0))
        print(f"Connected. serverVersion: {client.serverVersion()}", flush=True)
        api_thread = threading.Thread(target=client.run_api, daemon=True)
        api_thread.start()
        wait_for_handshake(client, timeout)
        print("TWS API connection test passed.", flush=True)
        return 0
    except TimeoutError as exc:
        print(f"Handshake failed: {exc}", file=sys.stderr)
        return 1
    except RuntimeError as exc:
        print(f"Handshake failed: {exc}", file=sys.stderr)
        return 1
    finally:
        if client.isConnected():
            client.disconnect()
        if api_thread is not None:
            api_thread.join(timeout=1)


if __name__ == "__main__":
    sys.exit(main())
