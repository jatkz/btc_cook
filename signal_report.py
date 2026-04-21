#!/usr/bin/env python3
"""
Generate a short-term BTC trade report from the locally saved JSON snapshots.
"""

from __future__ import annotations

import argparse
import json
import math
from dataclasses import dataclass, field
from pathlib import Path
from typing import Dict, Iterable, List, Optional, Sequence, Tuple

from config import DATA_DIR, INDICATORS, TRADING_PAIR


TIMEFRAMES = ("1m", "5m", "15m", "1h", "6h")
EMA_PERIODS = sorted(INDICATORS["ema"]["periods"])
FAST_EMA_NAME = f"ema_{EMA_PERIODS[0]}"
MID_EMA_NAME = f"ema_{EMA_PERIODS[len(EMA_PERIODS) // 2]}"
SLOW_EMA_NAME = f"ema_{EMA_PERIODS[-1]}"


@dataclass
class Zone:
    """Clustered support or resistance zone."""

    low: float
    high: float
    labels: List[str] = field(default_factory=list)

    @property
    def midpoint(self) -> float:
        return (self.low + self.high) / 2

    def contains(self, value: float) -> bool:
        return self.low <= value <= self.high

    def as_text(self) -> str:
        if abs(self.high - self.low) < 15:
            return f"{self.midpoint:,.0f}"
        return f"{self.low:,.0f}-{self.high:,.0f}"


def is_finite(value: object) -> bool:
    """Return True for numeric, non-NaN values."""
    return isinstance(value, (int, float)) and math.isfinite(value)


def load_snapshot(frame: str, data_dir: Path) -> Dict:
    """Load a timeframe snapshot from disk."""
    path = data_dir / f"btc_{frame}.json"
    if not path.exists():
        raise FileNotFoundError(f"Missing snapshot: {path}")
    return json.loads(path.read_text())


def atr(rows: Sequence[Dict], period: int = 14) -> float:
    """Calculate a simple ATR over the last N candles."""
    true_ranges: List[float] = []
    prev_close: Optional[float] = None

    for row in rows:
        high = row["high"]
        low = row["low"]
        close = row["close"]

        if prev_close is None:
            current_tr = high - low
        else:
            current_tr = max(
                high - low,
                abs(high - prev_close),
                abs(low - prev_close),
            )

        true_ranges.append(current_tr)
        prev_close = close

    window = true_ranges[-period:] if len(true_ranges) >= period else true_ranges
    return sum(window) / len(window)


def pivot_levels(
    rows: Sequence[Dict],
    kind: str,
    left_right_window: int = 2,
) -> List[Tuple[str, float]]:
    """Find local pivot highs or lows."""
    levels: List[Tuple[str, float]] = []

    for idx in range(left_right_window, len(rows) - left_right_window):
        window = rows[idx - left_right_window : idx + left_right_window + 1]
        values = [row[kind] for row in window]
        current = rows[idx][kind]

        if current == max(values) and kind == "high":
            levels.append((rows[idx]["timestamp"], current))
        if current == min(values) and kind == "low":
            levels.append((rows[idx]["timestamp"], current))

    return levels


def cluster_levels(levels: Iterable[Tuple[float, str]], tolerance: float) -> List[Zone]:
    """Merge nearby price levels into zones."""
    sorted_levels = sorted(levels, key=lambda item: item[0])
    zones: List[Zone] = []

    for price, label in sorted_levels:
        if not zones or price - zones[-1].high > tolerance:
            zones.append(Zone(low=price, high=price, labels=[label]))
            continue

        zones[-1].low = min(zones[-1].low, price)
        zones[-1].high = max(zones[-1].high, price)
        zones[-1].labels.append(label)

    return zones


def latest(rows: Sequence[Dict]) -> Dict:
    """Return the latest candle."""
    return rows[-1]


def previous(rows: Sequence[Dict]) -> Dict:
    """Return the previous candle."""
    return rows[-2]


def ema_above(candle: Dict, ema_name: str) -> bool:
    """Check whether price is above an EMA."""
    return is_finite(candle.get(ema_name)) and candle["close"] > candle[ema_name]


def timeframe_score(rows: Sequence[Dict], mode: str) -> int:
    """Score trend and momentum for a timeframe."""
    current = latest(rows)
    prior = previous(rows)
    score = 0

    if ema_above(current, SLOW_EMA_NAME):
        score += 2 if mode in {"1h", "6h"} else 1
    else:
        score -= 1

    if ema_above(current, MID_EMA_NAME):
        score += 1
    elif is_finite(current.get(MID_EMA_NAME)):
        score -= 1

    if mode in {"15m", "5m", "1m"} and ema_above(current, FAST_EMA_NAME):
        score += 1
    elif mode in {"15m", "5m", "1m"} and is_finite(current.get(FAST_EMA_NAME)):
        score -= 1

    if is_finite(current.get("rsi")):
        if current["rsi"] >= 55:
            score += 1
        elif current["rsi"] <= 45:
            score -= 1

    if is_finite(current.get("macd_hist")) and is_finite(prior.get("macd_hist")):
        if current["macd_hist"] > 0:
            score += 1
        elif current["macd_hist"] > prior["macd_hist"]:
            score += 0
        else:
            score -= 1

    if mode == "15m":
        if (
            is_finite(current.get("stochrsi_k"))
            and is_finite(current.get("stochrsi_d"))
            and current["stochrsi_k"] > current["stochrsi_d"]
        ):
            score += 1
        elif (
            is_finite(current.get("stochrsi_k"))
            and is_finite(current.get("stochrsi_d"))
            and current["stochrsi_k"] < current["stochrsi_d"]
        ):
            score -= 1

    return score


def describe_high_timeframe(rows: Sequence[Dict], label: str) -> str:
    """Summarize the trend state for 1h/6h."""
    current = latest(rows)
    prior = previous(rows)

    above_emas = (
        ema_above(current, SLOW_EMA_NAME)
        and (not is_finite(current.get(MID_EMA_NAME)) or ema_above(current, MID_EMA_NAME))
    )
    hist_positive = is_finite(current.get("macd_hist")) and current["macd_hist"] > 0
    hist_rising = (
        is_finite(current.get("macd_hist"))
        and is_finite(prior.get("macd_hist"))
        and current["macd_hist"] > prior["macd_hist"]
    )
    rsi = current.get("rsi")

    if above_emas and hist_positive and is_finite(rsi) and rsi >= 55:
        state = "bullish trend"
    elif above_emas and is_finite(rsi) and rsi >= 50:
        state = "bullish but cooling"
    elif not above_emas and hist_rising:
        state = "recovering from pullback"
    else:
        state = "mixed"

    return (
        f"{label}: {state}; close {current['close']:,.2f}, "
        f"RSI {current.get('rsi', float('nan')):.1f}, "
        f"MACD hist {current.get('macd_hist', float('nan')):,.2f}"
    )


def describe_execution_timeframe(rows: Sequence[Dict]) -> str:
    """Summarize the 15m execution timeframe."""
    current = latest(rows)
    prior = previous(rows)

    above_fast = ema_above(current, FAST_EMA_NAME)
    above_mid = ema_above(current, MID_EMA_NAME)
    above_slow = ema_above(current, SLOW_EMA_NAME)
    macd_improving = (
        is_finite(current.get("macd_hist"))
        and is_finite(prior.get("macd_hist"))
        and current["macd_hist"] > prior["macd_hist"]
    )
    stoch_up = (
        is_finite(current.get("stochrsi_k"))
        and is_finite(current.get("stochrsi_d"))
        and current["stochrsi_k"] > current["stochrsi_d"]
    )

    if above_mid and above_slow and macd_improving and stoch_up:
        state = "rebound attempt with improving momentum"
    elif above_mid and above_slow:
        state = "holding trend support"
    elif above_fast and macd_improving:
        state = "recovering above the fast EMA"
    elif macd_improving:
        state = "trying to base after a pullback"
    else:
        state = "weak short-term structure"

    return (
        f"15m: {state}; close {current['close']:,.2f}, "
        f"RSI {current.get('rsi', float('nan')):.1f}, "
        f"MACD hist {current.get('macd_hist', float('nan')):,.2f}, "
        f"StochRSI {current.get('stochrsi_k', float('nan')):.1f}/"
        f"{current.get('stochrsi_d', float('nan')):.1f}"
    )


def describe_micro_timeframe(rows: Sequence[Dict], label: str) -> str:
    """Summarize 5m/1m confirmation."""
    current = latest(rows)
    prior = previous(rows)

    above_fast = ema_above(current, FAST_EMA_NAME)
    above_mid = ema_above(current, MID_EMA_NAME)
    above_slow = ema_above(current, SLOW_EMA_NAME)
    hist_positive = is_finite(current.get("macd_hist")) and current["macd_hist"] > 0
    hist_rising = (
        is_finite(current.get("macd_hist"))
        and is_finite(prior.get("macd_hist"))
        and current["macd_hist"] > prior["macd_hist"]
    )

    if above_fast and above_mid and hist_positive:
        state = "micro trend aligned higher"
    elif above_mid and above_slow and hist_positive:
        state = "holding bullish structure"
    elif hist_positive or hist_rising:
        state = "momentum improving"
    else:
        state = "not yet confirming"

    return (
        f"{label}: {state}; close {current['close']:,.2f}, "
        f"RSI {current.get('rsi', float('nan')):.1f}, "
        f"MACD hist {current.get('macd_hist', float('nan')):,.2f}"
    )


def overall_bias(score_6h: int, score_1h: int, score_15m: int) -> str:
    """Translate timeframe scores into a trade bias."""
    if score_6h >= 4 and score_1h >= 4 and score_15m >= 3:
        return "cautiously bullish"
    if score_6h >= 3 and score_1h >= 3 and score_15m >= 1:
        return "mildly bullish"
    if score_6h <= 1 and score_1h <= 1 and score_15m <= 1:
        return "bearish"
    return "mixed / range-bound"


def select_zones(
    rows_15m: Sequence[Dict],
    rows_1h: Sequence[Dict],
    rows_6h: Sequence[Dict],
) -> Tuple[List[Zone], List[Zone], float]:
    """Build support and resistance zones around the current 15m price."""
    current_price = latest(rows_15m)["close"]
    atr_15m = atr(rows_15m)
    tolerance = max(40.0, atr_15m * 0.25)

    support_levels: List[Tuple[float, str]] = []
    resistance_levels: List[Tuple[float, str]] = []

    for timestamp, level in pivot_levels(rows_15m, "low")[-12:]:
        support_levels.append((level, f"15m pivot low {timestamp}"))
    for timestamp, level in pivot_levels(rows_15m, "high")[-12:]:
        resistance_levels.append((level, f"15m pivot high {timestamp}"))

    for timestamp, level in pivot_levels(rows_1h, "low")[-6:]:
        support_levels.append((level, f"1h pivot low {timestamp}"))
    for timestamp, level in pivot_levels(rows_1h, "high")[-6:]:
        resistance_levels.append((level, f"1h pivot high {timestamp}"))

    for label, rows in (("15m", rows_15m), ("1h", rows_1h), ("6h", rows_6h)):
        candle = latest(rows)
        for ema_name in [f"ema_{period}" for period in EMA_PERIODS]:
            ema_value = candle.get(ema_name)
            if not is_finite(ema_value):
                continue
            entry = (ema_value, f"{label} {ema_name}")
            if ema_value <= current_price:
                support_levels.append(entry)
            else:
                resistance_levels.append(entry)

    support_zones = [
        zone
        for zone in reversed(cluster_levels(support_levels, tolerance))
        if zone.high <= current_price + tolerance
    ]
    resistance_zones = [
        zone
        for zone in cluster_levels(resistance_levels, tolerance)
        if zone.low >= current_price - tolerance
    ]

    return support_zones, resistance_zones, atr_15m


def zone_dict(zone: Optional[Zone]) -> Optional[Dict[str, object]]:
    """Serialize a zone for JSON output."""
    if zone is None:
        return None

    return {
        "low": round(zone.low, 2),
        "high": round(zone.high, 2),
        "midpoint": round(zone.midpoint, 2),
        "labels": zone.labels,
    }


def build_report(data_dir: Path) -> Dict[str, object]:
    """Generate the trade report from local snapshots."""
    snapshots = {frame: load_snapshot(frame, data_dir) for frame in TIMEFRAMES}
    candles = {frame: snapshots[frame]["candles"] for frame in TIMEFRAMES}

    last_15m = latest(candles["15m"])
    last_1h = latest(candles["1h"])
    last_6h = latest(candles["6h"])

    score_6h = timeframe_score(candles["6h"], "6h")
    score_1h = timeframe_score(candles["1h"], "1h")
    score_15m = timeframe_score(candles["15m"], "15m")
    bias = overall_bias(score_6h, score_1h, score_15m)

    support_zones, resistance_zones, atr_15m = select_zones(
        candles["15m"],
        candles["1h"],
        candles["6h"],
    )

    primary_buy = support_zones[0] if support_zones else None
    secondary_buy = support_zones[1] if len(support_zones) > 1 else None
    first_target = resistance_zones[0] if resistance_zones else None
    second_target = resistance_zones[1] if len(resistance_zones) > 1 else None
    third_target = resistance_zones[2] if len(resistance_zones) > 2 else None

    invalidation = (
        secondary_buy.low
        if secondary_buy is not None
        else (primary_buy.low - atr_15m * 0.35 if primary_buy is not None else None)
    )

    short_trigger = invalidation
    downside_targets: List[Zone] = support_zones[2:5] if len(support_zones) > 2 else []

    telegram_lines = [
        "BTC Cook Signal",
        f"Bias: {bias}",
        f"15m close: {last_15m['close']:,.2f}",
    ]

    if primary_buy is not None:
        telegram_lines.append(f"Buy zone 1: {primary_buy.as_text()}")
    if secondary_buy is not None:
        telegram_lines.append(f"Buy zone 2: {secondary_buy.as_text()}")
    if first_target is not None:
        telegram_lines.append(f"Sell target 1: {first_target.as_text()}")
    if second_target is not None:
        telegram_lines.append(f"Sell target 2: {second_target.as_text()}")
    if invalidation is not None:
        telegram_lines.append(f"Invalidation: 15m close below {invalidation:,.0f}")

    return {
        "pair": TRADING_PAIR,
        "analysis_timestamp": last_15m["timestamp"],
        "bias": bias,
        "scores": {
            "6h": score_6h,
            "1h": score_1h,
            "15m": score_15m,
        },
        "market_snapshot": {
            "15m_close": round(last_15m["close"], 2),
            "1h_close": round(last_1h["close"], 2),
            "6h_close": round(last_6h["close"], 2),
            "15m_atr": round(atr_15m, 2),
        },
        "reasons": [
            describe_high_timeframe(candles["6h"], "6h"),
            describe_high_timeframe(candles["1h"], "1h"),
            describe_execution_timeframe(candles["15m"]),
            describe_micro_timeframe(candles["5m"], "5m"),
            describe_micro_timeframe(candles["1m"], "1m"),
        ],
        "long_plan": {
            "buy_zone_primary": zone_dict(primary_buy),
            "buy_zone_secondary": zone_dict(secondary_buy),
            "sell_target_1": zone_dict(first_target),
            "sell_target_2": zone_dict(second_target),
            "sell_target_3": zone_dict(third_target),
            "invalidation_15m_close_below": (
                round(invalidation, 2) if invalidation is not None else None
            ),
        },
        "bearish_contingency": {
            "short_trigger_15m_close_below": (
                round(short_trigger, 2) if short_trigger is not None else None
            ),
            "downside_target_1": zone_dict(downside_targets[0]) if len(downside_targets) > 0 else None,
            "downside_target_2": zone_dict(downside_targets[1]) if len(downside_targets) > 1 else None,
            "downside_target_3": zone_dict(downside_targets[2]) if len(downside_targets) > 2 else None,
        },
        "telegram_message": "\n".join(telegram_lines),
    }


def format_report(report: Dict[str, object]) -> str:
    """Format the report for terminal output."""
    long_plan = report["long_plan"]
    bearish = report["bearish_contingency"]
    snapshot = report["market_snapshot"]

    lines = [
        "BTC Cook Signal Report",
        f"Pair: {report['pair']}",
        f"Analysis timestamp: {report['analysis_timestamp']}",
        f"Bias: {report['bias']}",
        (
            "Closes: "
            f"15m {snapshot['15m_close']:,.2f} | "
            f"1h {snapshot['1h_close']:,.2f} | "
            f"6h {snapshot['6h_close']:,.2f}"
        ),
        f"15m ATR: {snapshot['15m_atr']:,.2f}",
        "",
        "Why:",
    ]

    for reason in report["reasons"]:
        lines.append(f"- {reason}")

    lines.extend(
        [
            "",
            "Long plan:",
            f"- Buy zone 1: {format_zone(long_plan['buy_zone_primary'])}",
            f"- Buy zone 2: {format_zone(long_plan['buy_zone_secondary'])}",
            f"- Sell target 1: {format_zone(long_plan['sell_target_1'])}",
            f"- Sell target 2: {format_zone(long_plan['sell_target_2'])}",
            f"- Sell target 3: {format_zone(long_plan['sell_target_3'])}",
            (
                "- Invalidation: 15m close below "
                f"{format_number(long_plan['invalidation_15m_close_below'])}"
            ),
            "",
            "Bearish contingency:",
            (
                "- Short trigger: 15m close below "
                f"{format_number(bearish['short_trigger_15m_close_below'])}"
            ),
            f"- Downside target 1: {format_zone(bearish['downside_target_1'])}",
            f"- Downside target 2: {format_zone(bearish['downside_target_2'])}",
            f"- Downside target 3: {format_zone(bearish['downside_target_3'])}",
            "",
            "Telegram-ready message:",
            report["telegram_message"],
        ]
    )

    return "\n".join(lines)


def format_number(value: Optional[float]) -> str:
    """Format a numeric level."""
    if value is None:
        return "n/a"
    return f"{value:,.0f}"


def format_zone(zone: Optional[Dict[str, object]]) -> str:
    """Format a serialized zone for human output."""
    if zone is None:
        return "n/a"

    low = zone["low"]
    high = zone["high"]
    if abs(high - low) < 15:
        return f"{zone['midpoint']:,.0f}"
    return f"{low:,.0f}-{high:,.0f}"


def parse_args() -> argparse.Namespace:
    """Parse command-line arguments."""
    parser = argparse.ArgumentParser(
        description="Analyze BTC snapshots and generate a 15m trade plan.",
    )
    parser.add_argument(
        "--data-dir",
        default=DATA_DIR,
        help="Directory containing btc_<timeframe>.json files.",
    )
    parser.add_argument(
        "--json",
        action="store_true",
        help="Print the full report as JSON.",
    )
    parser.add_argument(
        "--telegram",
        action="store_true",
        help="Print only the Telegram-ready message.",
    )
    return parser.parse_args()


def main() -> int:
    """Entry point."""
    args = parse_args()
    report = build_report(Path(args.data_dir))

    if args.json:
        print(json.dumps(report, indent=2))
    elif args.telegram:
        print(report["telegram_message"])
    else:
        print(format_report(report))

    return 0


if __name__ == "__main__":
    raise SystemExit(main())
