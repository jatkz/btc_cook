#!/usr/bin/env bash
set -euo pipefail

SCRIPT_DIR="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)"
OUTPUT_DIR="$SCRIPT_DIR/dist"
ARCHIVE_PATH="$OUTPUT_DIR/btc_cook_pi.tar.gz"
INCLUDE_ENV=0

if [[ "${1:-}" == "--with-env" ]]; then
  INCLUDE_ENV=1
fi

mkdir -p "$OUTPUT_DIR"

FILES=(
  README.md
  requirements.txt
  config.py
  candle_fetcher.py
  signal_report.py
  early_setup_alert.py
  action_alert.py
  backtest_action_alert.py
  setup_cron.py
  .env.example
  run_btc_cook_cycle.sh
  deploy/install_on_pi.sh
  deploy/install_systemd.sh
  deploy/systemd/btc-cook.service
  deploy/systemd/btc-cook.timer
)

if [[ "$INCLUDE_ENV" -eq 1 && -f "$SCRIPT_DIR/.env" ]]; then
  FILES+=(.env)
fi

tar -czf "$ARCHIVE_PATH" -C "$SCRIPT_DIR" "${FILES[@]}"
echo "Created $ARCHIVE_PATH"
if [[ "$INCLUDE_ENV" -eq 0 ]]; then
  echo ".env was not included. Copy it separately or rerun with --with-env."
fi
