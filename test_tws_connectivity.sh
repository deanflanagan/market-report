#!/bin/bash
# Test if TWS is reachable from Docker

set -e

GATEWAY_IP="$(ip -4 route show default | awk '{print $3; exit}')"
echo "WSL Gateway IP: $GATEWAY_IP"

# Test if we can reach it
timeout 3 bash -c "</dev/tcp/$GATEWAY_IP/7496" 2>/dev/null && echo "✓ Port 7496 is reachable on $GATEWAY_IP" || echo "✗ Cannot reach port 7496 on $GATEWAY_IP"

# Try the connection test
echo ""
echo "Running TWS connection test..."
export IBKR_HOST="$GATEWAY_IP"
docker compose run --rm --build ibkr-connection-test
