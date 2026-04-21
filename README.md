# BTC Cook - Bitcoin Candle Monitor

A Python script that monitors Bitcoin candlestick data from the Coinbase API and calculates technical indicators for multiple timeframes.

## Features

- **Real-time BTC/USD candle data** from Coinbase API (no authentication required for public data)
- **Multiple timeframes**: 1m, 5m, 15m, 1h, 6h
- **Technical Indicators**:
  - RSI (Relative Strength Index)
  - MACD (Moving Average Convergence Divergence)
  - Stochastic RSI
  - EMA (Exponential Moving Averages): 9, 30, 50
- **Automated scheduling** with cron jobs
- **JSON data export** for analysis and integration

## Installation

### 1. Clone and Setup

```bash
cd /path/to/btc_cook
python3 -m venv venv
source venv/bin/activate
python -m pip install -r requirements.txt
```

The current dependency pins support Python 3.13.
They also include a compatibility fallback for Raspberry Pi OS Bullseye / Python 3.9 by using a slightly older NumPy build on that platform.

### 2. Configuration (Optional)

Copy `.env.example` to `.env` if you want to use authenticated API calls:

```bash
cp .env.example .env
# Edit .env with your Coinbase API credentials (optional)
```

## Usage

### Manual Run

Fetch candles and calculate indicators once:

```bash
python candle_fetcher.py
```

This will create one JSON file per timeframe in the `data/` directory and overwrite it on each run.

### Analyze The Current Setup

Generate a `15m`-focused trade report using the local `1m`, `5m`, `15m`, `1h`, and `6h` JSON snapshots:

```bash
python signal_report.py
```

Print the same analysis as JSON:

```bash
python signal_report.py --json
```

Print only the Telegram-ready summary text:

```bash
python signal_report.py --telegram
```

### Evaluate High-Conviction Action Alerts

Evaluate the stricter action-alert engine from the latest closed `15m` candle:

```bash
python action_alert.py
```

Send Telegram only when a brand-new `Action Alert` appears:

```bash
python action_alert.py --send-telegram
```

Print the full alert evaluation as JSON:

```bash
python action_alert.py --json
```

### Evaluate Earlier 5m Heads-Up Alerts

Evaluate the separate early-setup engine from the latest closed `5m` candle:

```bash
python early_setup_alert.py
```

Send Telegram only when a brand-new early setup appears:

```bash
python early_setup_alert.py --send-telegram
```

Print the full early-setup evaluation as JSON:

```bash
python early_setup_alert.py --json
```

### Backtest The Action Alerts

Run the existing action-alert rules over the locally saved snapshot history:

```bash
python backtest_action_alert.py
```

Use target 2 instead of target 1 for exits:

```bash
python backtest_action_alert.py --exit-model target2
```

Print the backtest as JSON:

```bash
python backtest_action_alert.py --json
```

Notes:
- the backtest reuses the current `Long Breakout` and `Short Breakdown` rules
- trades enter on the next `15m` candle open after a signal
- if a candle hits both stop and target, the default is conservative: `stop_first`
- meaningful results require enough overlapping history across `1m`, `5m`, `15m`, `1h`, and `6h`

Version 1 currently evaluates:
- `Long Breakout`
- `Short Breakdown`

The action-alert engine uses:
- higher-timeframe trend filters from `1h` and `6h`
- `15m` trigger conditions
- `5m` and `1m` timing confirmation
- `15m` relative volume (`RVOL20`)
- persistent state in `data/alert_state.json` so the same alert is not resent every run

The early-setup engine uses:
- `5m` trigger conditions for earlier heads-up
- `15m`, `1h`, and `6h` context filters
- `1m` timing confirmation
- `5m` relative volume (`RVOL20`)
- persistent state in `data/early_setup_state.json` so the same heads-up is not resent every run
- suppression on `15m` boundary candles so the stricter `15m` action alert can take priority

### Automated Monitoring with Cron

#### Add a Cron Job

Run the monitor every 5 minutes (default):

```bash
python setup_cron.py add
```

Or specify a custom interval:

```bash
# Every 1 minute
python setup_cron.py add "*/1"

# Every 15 minutes
python setup_cron.py add "*/15"

# Every 4 hours
python setup_cron.py add "0 */4 * * *"

# Every hour at minute 0
python setup_cron.py add "0 * * * *"
```

#### List Cron Jobs

```bash
python setup_cron.py list
```

#### Remove Cron Job

```bash
python setup_cron.py remove
```

## Raspberry Pi Deployment

You do not need to compile these Python programs for a Raspberry Pi. The simplest and most reliable approach is:
- copy the project files to the Pi
- create a virtual environment on the Pi
- install requirements on the Pi
- run the wrapper script on a schedule with `systemd`

### 1. Build A Transfer Archive On Your Main Machine

Create a tarball with the files the Pi needs:

```bash
./package_for_pi.sh
```

If you want to include your current `.env` in the archive:

```bash
./package_for_pi.sh --with-env
```

This creates:

```bash
dist/btc_cook_pi.tar.gz
```

### 2. Copy It To The Pi

Example using `scp`:

```bash
scp dist/btc_cook_pi.tar.gz pi@raspberrypi.local:~
```

### 3. Extract And Install On The Pi

On the Raspberry Pi:

```bash
mkdir -p ~/btc_cook
tar -xzf ~/btc_cook_pi.tar.gz -C ~/btc_cook
cd ~/btc_cook
./deploy/install_on_pi.sh
```

If you did not include `.env`, create or copy it on the Pi before scheduling.

### 4. Test One Full Cycle On The Pi

```bash
./run_btc_cook_cycle.sh
```

This runs:
- `candle_fetcher.py`
- `early_setup_alert.py --send-telegram`
- `action_alert.py --send-telegram`

### 5. Install The 3-Minute Scheduler On The Pi

```bash
./deploy/install_systemd.sh
```

That installs a `systemd` timer that runs every 3 minutes so the project can catch new `5m` heads-up setups shortly after they close.

Useful checks:

```bash
sudo systemctl status btc-cook.timer
sudo systemctl list-timers --all | grep btc-cook
sudo journalctl -u btc-cook.service -n 100 --no-pager
```

### Notes

- The scheduled wrapper uses the project `venv` automatically if it exists.
- `systemd` is preferred over cron on the Pi for this project because it gives cleaner logs and better restart visibility.
- If you truly want a single executable binary later, that is possible with tools like `PyInstaller`, but it is more fragile across Raspberry Pi architectures and is not necessary here.

## Output Format

Data is saved as JSON files in the `data/` directory with stable names such as `btc_1m.json`, `btc_5m.json`, and `btc_1h.json`. Each run overwrites the previous file for that timeframe.

Each file uses the following structure:

```json
{
  "pair": "BTC-USD",
  "granularity": "1h",
  "timestamp_generated": "2026-04-20T14:30:45.123456",
  "candles": [
    {
      "timestamp": "2026-04-20T13:00:00",
      "open": 45000.50,
      "high": 45500.75,
      "low": 44900.25,
      "close": 45250.00,
      "volume": 1234.56,
      "rsi": 55.23,
      "macd": 125.45,
      "macd_signal": 120.10,
      "macd_hist": 5.35,
      "stochrsi_k": 81.42,
      "stochrsi_d": 77.08,
      "ema_9": 45150.00,
      "ema_30": 44920.00,
      "ema_50": 44800.00
    }
  ]
}
```

## Configuration

Edit `config.py` to customize:

- **CANDLES_TO_FETCH**: Number of historical candles to retrieve (default: 100)
- **INDICATORS**: Period settings for RSI, MACD, Stochastic RSI, and EMAs
- **DATA_DIR**: Directory for saving output files
- **APPEND_MODE**: `False` overwrites one file per timeframe, `True` keeps timestamped files

## Logs

- **btc_monitor.log**: Application logs from `candle_fetcher.py`
- **cron.log**: Cron job execution logs

## Troubleshooting

### `pip install -r requirements.txt` fails on Python 3.13

Older versions of this project pinned `pandas==2.1.3` and `numpy==1.24.3`, which do not install cleanly on Python 3.13. Make sure you're using the updated `requirements.txt`, then recreate the virtual environment:

```bash
rm -rf venv
python3 -m venv venv
source venv/bin/activate
python -m pip install -r requirements.txt
```

### Cron job not running

Check logs:
```bash
cat cron.log
```

Verify cron is running:
```bash
sudo service cron status
```

### API rate limiting

The script includes delays between API calls. If you hit rate limits, increase these delays in `candle_fetcher.py`.

## API Reference

The script uses the public Coinbase REST API:
- **Base URL**: `https://api.exchange.coinbase.com`
- **Endpoint**: `GET /products/{product_id}/candles`
- **No authentication required** for public market data

## Contributing

Feel free to extend this script with:
- Additional indicators
- Database storage (PostgreSQL, MongoDB)
- Real-time WebSocket feeds
- Alert systems
- Risk management features

## License

MIT

## Dependencies

- **requests**: HTTP client for API calls
- **pandas**: Data manipulation and analysis
- **numpy**: Numerical computing
- **python-dotenv**: Environment variable management
