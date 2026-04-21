#!/usr/bin/env bash
set -euo pipefail

PROJECT_DIR="$(cd "$(dirname "${BASH_SOURCE[0]}")/.." && pwd)"
SERVICE_TEMPLATE="$PROJECT_DIR/deploy/systemd/btc-cook.service"
TIMER_TEMPLATE="$PROJECT_DIR/deploy/systemd/btc-cook.timer"
SERVICE_NAME="btc-cook"
RUN_USER="${SUDO_USER:-$USER}"

if [[ ! -x "$PROJECT_DIR/venv/bin/python" ]]; then
  echo "Virtual environment is missing at $PROJECT_DIR/venv/bin/python" >&2
  echo "Run ./deploy/install_on_pi.sh before installing the timer." >&2
  exit 1
fi

if ! "$PROJECT_DIR/venv/bin/python" -c "import requests, pandas, numpy, dotenv" >/dev/null 2>&1; then
  echo "Virtual environment exists but required packages are not installed." >&2
  echo "Run ./deploy/install_on_pi.sh before installing the timer." >&2
  exit 1
fi

TMP_SERVICE="$(mktemp)"
TMP_TIMER="$(mktemp)"
trap 'rm -f "$TMP_SERVICE" "$TMP_TIMER"' EXIT

sed \
  -e "s|__PROJECT_DIR__|$PROJECT_DIR|g" \
  -e "s|__RUN_USER__|$RUN_USER|g" \
  "$SERVICE_TEMPLATE" > "$TMP_SERVICE"

cp "$TIMER_TEMPLATE" "$TMP_TIMER"

sudo install -m 644 "$TMP_SERVICE" "/etc/systemd/system/${SERVICE_NAME}.service"
sudo install -m 644 "$TMP_TIMER" "/etc/systemd/system/${SERVICE_NAME}.timer"
sudo systemctl daemon-reload
sudo systemctl enable --now "${SERVICE_NAME}.timer"

echo "Installed ${SERVICE_NAME}.service and ${SERVICE_NAME}.timer"
echo "Check status with:"
echo "  sudo systemctl status ${SERVICE_NAME}.timer"
echo "  sudo journalctl -u ${SERVICE_NAME}.service -n 100 --no-pager"
