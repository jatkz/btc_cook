"""Configuration file for BTC candle monitoring."""

import os
from dotenv import load_dotenv

load_dotenv()

# Coinbase API Configuration
COINBASE_API_KEY = os.getenv("COINBASE_API_KEY", "")
COINBASE_API_SECRET = os.getenv("COINBASE_API_SECRET", "")
COINBASE_API_PASSPHRASE = os.getenv("COINBASE_API_PASSPHRASE", "")

# API endpoints
COINBASE_API_URL = "https://api.exchange.coinbase.com"

# Trading pair to monitor
TRADING_PAIR = "BTC-USD"

# Candle granularities (in seconds)
GRANULARITIES = {
    "1m": 60,
    "5m": 300,
    "15m": 900,
    "1h": 3600,
    "6h": 21600,
}

# Indicator settings
INDICATORS = {
    "rsi": {"period": 14},
    "macd": {"fast": 12, "slow": 26, "signal": 9},
    "stoch_rsi": {"period": 14, "smooth_k": 3, "smooth_d": 3},
    "ema": {"periods": [9, 30, 50]},
}

# Data storage
DATA_DIR = os.path.join(os.path.dirname(__file__), "data")
os.makedirs(DATA_DIR, exist_ok=True)

# Number of candles to fetch for each timeframe (max 300 per API call)
CANDLES_TO_FETCH = 100

# Whether to keep timestamped files or overwrite one file per timeframe
APPEND_MODE = False
