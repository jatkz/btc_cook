#!/usr/bin/env bash
set -euo pipefail

SCRIPT_DIR="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)"
cd "$SCRIPT_DIR"

if [[ -x "$SCRIPT_DIR/venv/bin/python" ]]; then
  PYTHON_BIN="$SCRIPT_DIR/venv/bin/python"
else
  echo "Python virtual environment not found at $SCRIPT_DIR/venv/bin/python" >&2
  echo "Run ./deploy/install_on_pi.sh first." >&2
  exit 1
fi

if ! "$PYTHON_BIN" -c "import requests, pandas, numpy, dotenv" >/dev/null 2>&1; then
  echo "Python environment is not ready. Required packages are missing." >&2
  echo "Run ./deploy/install_on_pi.sh after installing python3-venv on the Pi." >&2
  exit 1
fi

echo "[$(date --iso-8601=seconds)] Starting BTC Cook cycle"
"$PYTHON_BIN" candle_fetcher.py
"$PYTHON_BIN" early_setup_alert.py --send-telegram
"$PYTHON_BIN" action_alert.py --send-telegram
echo "[$(date --iso-8601=seconds)] BTC Cook cycle complete"
