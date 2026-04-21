#!/usr/bin/env python3
"""
BTC Candle Monitor - Fetches candlestick data from Coinbase and calculates technical indicators.
"""

import json
import logging
from datetime import datetime
from typing import Dict, List, Optional
import time

import requests
import pandas as pd
import numpy as np

from config import (
    COINBASE_API_URL,
    TRADING_PAIR,
    GRANULARITIES,
    INDICATORS,
    DATA_DIR,
    CANDLES_TO_FETCH,
    APPEND_MODE,
)

# Setup logging
logging.basicConfig(
    level=logging.INFO,
    format="%(asctime)s - %(levelname)s - %(message)s",
    handlers=[
        logging.FileHandler("btc_monitor.log"),
        logging.StreamHandler(),
    ],
)
logger = logging.getLogger(__name__)


class CoinbaseCandles:
    """Fetch candles from Coinbase API without authentication."""

    def __init__(self, product_id: str = TRADING_PAIR):
        self.product_id = product_id
        self.base_url = COINBASE_API_URL

    def get_candles(
        self, granularity: int, limit: int = 300
    ) -> List[Dict]:
        """
        Fetch candles from Coinbase.

        Args:
            granularity: Time period in seconds supported by Coinbase Exchange
            limit: Number of most recent candles to retain after fetching

        Returns:
            List of candle data
        """
        url = f"{self.base_url}/products/{self.product_id}/candles"
        params = {
            "granularity": granularity,
        }

        try:
            response = requests.get(url, params=params, timeout=10)
            response.raise_for_status()
            candles = response.json()
            logger.info(
                f"Fetched {len(candles)} candles for {self.product_id} "
                f"at {granularity}s granularity"
            )
            return candles
        except requests.exceptions.RequestException as e:
            logger.error(f"Failed to fetch candles: {e}")
            return []


class IndicatorCalculator:
    """Calculate technical indicators using pandas and numpy."""

    def __init__(self):
        self.indicators = INDICATORS

    @staticmethod
    def _ema(series: pd.Series, period: int) -> pd.Series:
        """Calculate an exponential moving average."""
        return series.ewm(
            span=period,
            adjust=False,
            min_periods=period,
        ).mean()

    @staticmethod
    def _rsi(series: pd.Series, period: int) -> pd.Series:
        """Calculate RSI using Wilder's smoothing."""
        delta = series.diff()
        gains = delta.clip(lower=0)
        losses = -delta.clip(upper=0)

        avg_gain = gains.ewm(
            alpha=1 / period,
            adjust=False,
            min_periods=period,
        ).mean()
        avg_loss = losses.ewm(
            alpha=1 / period,
            adjust=False,
            min_periods=period,
        ).mean()

        rs = avg_gain / avg_loss.replace(0, np.nan)
        rsi = 100 - (100 / (1 + rs))

        rsi = rsi.where(avg_loss != 0, 100.0)
        rsi = rsi.where(~((avg_gain == 0) & (avg_loss == 0)), 50.0)
        return rsi

    def _macd(
        self,
        series: pd.Series,
        fast: int,
        slow: int,
        signal: int,
    ) -> pd.DataFrame:
        """Calculate MACD line, signal line, and histogram."""
        fast_ema = self._ema(series, fast)
        slow_ema = self._ema(series, slow)
        macd_line = fast_ema - slow_ema
        signal_line = macd_line.ewm(
            span=signal,
            adjust=False,
            min_periods=signal,
        ).mean()

        return pd.DataFrame(
            {
                "macd": macd_line,
                "macd_signal": signal_line,
                "macd_hist": macd_line - signal_line,
            }
        )

    def _stoch_rsi(
        self,
        series: pd.Series,
        period: int,
        rsi_length: int,
        smooth_k: int,
        smooth_d: int,
    ) -> pd.DataFrame:
        """Calculate Stochastic RSI."""
        rsi = self._rsi(series, rsi_length)
        lowest_rsi = rsi.rolling(window=period, min_periods=period).min()
        highest_rsi = rsi.rolling(window=period, min_periods=period).max()
        stoch_range = (highest_rsi - lowest_rsi).replace(0, np.nan)
        stoch = ((rsi - lowest_rsi) / stoch_range) * 100
        percent_k = stoch.rolling(window=smooth_k, min_periods=smooth_k).mean()
        percent_d = percent_k.rolling(
            window=smooth_d,
            min_periods=smooth_d,
        ).mean()

        return pd.DataFrame(
            {
                "stochrsi_k": percent_k,
                "stochrsi_d": percent_d,
            }
        )

    def calculate_indicators(self, df: pd.DataFrame) -> pd.DataFrame:
        """
        Calculate all technical indicators for the dataframe.

        Args:
            df: DataFrame with OHLCV data

        Returns:
            DataFrame with added indicator columns
        """
        if df.empty:
            logger.warning("Empty dataframe provided for indicator calculation")
            return df

        close = df["close"]

        # RSI
        rsi_period = self.indicators["rsi"]["period"]
        df["rsi"] = self._rsi(close, rsi_period)

        # MACD
        macd_config = self.indicators["macd"]
        macd_result = self._macd(
            close,
            fast=macd_config["fast"],
            slow=macd_config["slow"],
            signal=macd_config["signal"],
        )
        for col in macd_result.columns:
            df[col] = macd_result[col]

        # Stochastic RSI
        stoch_config = self.indicators["stoch_rsi"]
        stoch_rsi = self._stoch_rsi(
            close,
            period=stoch_config["period"],
            rsi_length=14,
            smooth_k=stoch_config["smooth_k"],
            smooth_d=stoch_config["smooth_d"],
        )
        for col in stoch_rsi.columns:
            df[col] = stoch_rsi[col]

        # EMAs
        ema_periods = self.indicators["ema"]["periods"]
        for period in ema_periods:
            df[f"ema_{period}"] = self._ema(close, period)

        return df


class CandleProcessor:
    """Process and save candle data with indicators."""

    def __init__(self):
        self.fetcher = CoinbaseCandles()
        self.calculator = IndicatorCalculator()

    def process_granularity(
        self, granularity_name: str, granularity_seconds: int
    ) -> Optional[pd.DataFrame]:
        """
        Fetch candles and calculate indicators for a specific granularity.

        Args:
            granularity_name: Name like "1m", "5m", etc.
            granularity_seconds: Granularity in seconds

        Returns:
            DataFrame with candles and indicators
        """
        logger.info(f"Processing {granularity_name} candles...")

        # Fetch candles
        candles = self.fetcher.get_candles(
            granularity_seconds, limit=CANDLES_TO_FETCH
        )

        if not candles:
            logger.warning(f"No candles returned for {granularity_name}")
            return None

        # Convert to DataFrame
        # Coinbase returns: [timestamp, low, high, open, close, volume]
        df = pd.DataFrame(
            candles,
            columns=["timestamp", "low", "high", "open", "close", "volume"],
        )

        # Convert timestamp to datetime
        df["timestamp"] = pd.to_datetime(df["timestamp"], unit="s")
        df = df.sort_values("timestamp").tail(CANDLES_TO_FETCH).reset_index(
            drop=True
        )

        # Convert price columns to float
        for col in ["open", "high", "low", "close", "volume"]:
            df[col] = pd.to_numeric(df[col], errors="coerce")

        # Calculate indicators
        df = self.calculator.calculate_indicators(df)

        logger.info(f"Calculated indicators for {granularity_name}")
        return df

    def save_data(
        self, data: Dict[str, pd.DataFrame], timestamp: Optional[str] = None
    ) -> None:
        """
        Save processed data to JSON files.

        Args:
            data: Dictionary mapping granularity names to DataFrames
            timestamp: Optional timestamp for file naming
        """
        if timestamp is None:
            timestamp = datetime.now().strftime("%Y%m%d_%H%M%S")

        for granularity_name, df in data.items():
            if df is None:
                continue

            if APPEND_MODE:
                filename = f"btc_{granularity_name}_{timestamp}.json"
            else:
                filename = f"btc_{granularity_name}.json"
            filepath = f"{DATA_DIR}/{filename}"

            # Convert DataFrame to JSON-serializable format
            output = {
                "pair": TRADING_PAIR,
                "granularity": granularity_name,
                "timestamp_generated": datetime.now().isoformat(),
                "candles": df.to_dict(orient="records"),
            }

            # Convert timestamps and numeric values to serializable format
            for candle in output["candles"]:
                candle["timestamp"] = candle["timestamp"].isoformat()
                for key in candle:
                    if isinstance(candle[key], (np.floating, np.integer)):
                        candle[key] = float(candle[key])

            try:
                with open(filepath, "w") as f:
                    json.dump(output, f, indent=2)
                logger.info(f"Saved data to {filepath}")
            except IOError as e:
                logger.error(f"Failed to save data to {filepath}: {e}")

    def run(self) -> None:
        """Main execution function."""
        logger.info("=" * 60)
        logger.info("Starting BTC Candle Monitor")
        logger.info("=" * 60)

        data = {}
        for granularity_name, granularity_seconds in GRANULARITIES.items():
            df = self.process_granularity(granularity_name, granularity_seconds)
            data[granularity_name] = df
            # Add small delay between API calls to avoid rate limiting
            time.sleep(0.5)

        # Save all data
        self.save_data(data)

        logger.info("=" * 60)
        logger.info("BTC Candle Monitor completed successfully")
        logger.info("=" * 60)


if __name__ == "__main__":
    processor = CandleProcessor()
    processor.run()
