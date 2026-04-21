#!/usr/bin/env bash
set -euo pipefail

SCRIPT_DIR="$(cd "$(dirname "${BASH_SOURCE[0]}")/.." && pwd)"
cd "$SCRIPT_DIR"

if ! command -v python3 >/dev/null 2>&1; then
  echo "python3 is not installed on this system." >&2
  exit 1
fi

rm -rf venv
if ! python3 -m venv venv; then
  echo >&2
  echo "Failed to create the virtual environment." >&2
  if [[ -f /etc/debian_version ]]; then
    echo "On Raspberry Pi OS / Debian, install the venv package with:" >&2
    echo "  sudo apt-get update" >&2
    echo "  sudo apt-get install -y python3-venv" >&2
  fi
  echo "Then rerun ./deploy/install_on_pi.sh" >&2
  exit 1
fi

./venv/bin/python -m pip install --upgrade pip
./venv/bin/python -m pip install -r requirements.txt

mkdir -p data

if [[ ! -f .env && -f .env.example ]]; then
  cp .env.example .env
  echo "Created .env from .env.example. Update it with your Telegram credentials before scheduling."
fi

echo
echo "Install complete."
echo "Test with:"
echo "  ./run_btc_cook_cycle.sh"
echo
echo "Then install the systemd timer with:"
echo "  ./deploy/install_systemd.sh"
