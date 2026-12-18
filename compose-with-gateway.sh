#!/bin/bash
# Set the correct gateway IP for IBKR_HOST
export IBKR_HOST="$(ip -4 route show default | awk '{print $3; exit}')"
export IBKR_PORT=7496

echo "Using IBKR_HOST=$IBKR_HOST"
docker compose "$@"
