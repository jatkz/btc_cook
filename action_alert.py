#!/usr/bin/env python3
"""
Evaluate high-conviction BTC action alerts from the locally saved snapshots.
"""

from __future__ import annotations

import argparse
import json
import os
from dataclasses import asdict, dataclass
from datetime import datetime, timedelta, timezone
from pathlib import Path
from typing import Dict, List, Optional, Sequence, Tuple

import requests

from config import DATA_DIR, TRADING_PAIR
from signal_report import (
    EMA_PERIODS,
    FAST_EMA_NAME,
    MID_EMA_NAME,
    SLOW_EMA_NAME,
    Zone,
    atr,
    cluster_levels,
    is_finite,
    load_snapshot,
    pivot_levels,
)


TIMEFRAME_SECONDS = {
    "1m": 60,
    "5m": 300,
    "15m": 900,
    "1h": 3600,
    "6h": 21600,
}
ACTION_THRESHOLD = 9.0
SETUP_THRESHOLD = 7.0
RESET_THRESHOLD = 6.0
STATE_FILE = Path(DATA_DIR) / "alert_state.json"
MIN_ROWS_REQUIRED = {
    "1m": 2,
    "5m": 2,
    "15m": 21,
    "1h": 5,
    "6h": 2,
}


@dataclass
class ActionAlert:
    """Normalized alert evaluation."""

    alert_type: str
    direction: str
    candle_timestamp: str
    current_close: float
    status: str
    score: float
    max_score: float
    score_breakdown: Dict[str, float]
    hard_filters_passed: bool
    hard_filter_failures: List[str]
    reasons: List[str]
    entry_zone: Optional[Dict[str, float]]
    stop: Optional[float]
    target_1: Optional[float]
    target_2: Optional[float]
    rvol20: Optional[float]
    atr14_15m: float
    telegram_message: Optional[str]

    def to_dict(self) -> Dict:
        """Serialize the evaluation."""
        return asdict(self)


def parse_timestamp(value: str) -> datetime:
    """Parse naive UTC timestamps stored in JSON snapshots."""
    return datetime.fromisoformat(value).replace(tzinfo=timezone.utc)


def closed_candles(
    rows: Sequence[Dict],
    timeframe_seconds: int,
    now_utc: datetime,
) -> List[Dict]:
    """Return only fully closed candles."""
    closed: List[Dict] = []

    for row in rows:
        candle_end = parse_timestamp(row["timestamp"]) + timedelta(
            seconds=timeframe_seconds
        )
        if candle_end <= now_utc:
            closed.append(row)

    return closed


def ema_above(candle: Dict, ema_name: str) -> bool:
    """Check whether price is above the requested EMA."""
    return is_finite(candle.get(ema_name)) and candle["close"] > candle[ema_name]


def ema_below(candle: Dict, ema_name: str) -> bool:
    """Check whether price is below the requested EMA."""
    return is_finite(candle.get(ema_name)) and candle["close"] < candle[ema_name]


def zone_to_level(zone: Zone) -> float:
    """Use zone midpoint as a representative price."""
    return zone.midpoint


def mean(values: Sequence[float]) -> float:
    """Calculate the arithmetic mean."""
    return sum(values) / len(values)


def rvol20(rows: Sequence[Dict]) -> Optional[float]:
    """Relative volume against the previous 20 closed 15m candles."""
    if len(rows) < 21:
        return None

    baseline = mean([row["volume"] for row in rows[-21:-1]])
    if baseline <= 0:
        return None
    return rows[-1]["volume"] / baseline


def close_in_top_third(candle: Dict) -> bool:
    """Return True when a candle closes in the top third of its range."""
    candle_range = candle["high"] - candle["low"]
    if candle_range <= 0:
        return False
    return candle["close"] >= candle["low"] + candle_range * (2 / 3)


def close_in_bottom_third(candle: Dict) -> bool:
    """Return True when a candle closes in the bottom third of its range."""
    candle_range = candle["high"] - candle["low"]
    if candle_range <= 0:
        return False
    return candle["close"] <= candle["low"] + candle_range * (1 / 3)


def micro_confirm_long(rows_5m: Sequence[Dict], rows_1m: Sequence[Dict]) -> Tuple[bool, str]:
    """Confirm long timing with micro timeframes."""
    last_5m = rows_5m[-1]
    prev_5m = rows_5m[-2]

    if (
        is_finite(last_5m.get("rsi"))
        and last_5m["rsi"] > 50
        and is_finite(last_5m.get("macd_hist"))
        and is_finite(prev_5m.get("macd_hist"))
        and last_5m["macd_hist"] >= prev_5m["macd_hist"]
    ):
        return True, "5m RSI is above 50 and MACD histogram is improving"

    if (
        is_finite(last_5m.get("macd_hist"))
        and is_finite(prev_5m.get("macd_hist"))
        and last_5m["macd_hist"] > prev_5m["macd_hist"]
    ):
        return True, "5m MACD histogram is improving"

    last_1m = rows_1m[-1]
    prev_1m = rows_1m[-2]
    if (
        is_finite(last_1m.get("rsi"))
        and last_1m["rsi"] > 50
        and is_finite(last_1m.get("macd_hist"))
        and is_finite(prev_1m.get("macd_hist"))
        and last_1m["macd_hist"] > prev_1m["macd_hist"]
    ):
        return True, "1m confirms a bullish turn while 5m is still catching up"

    return False, "5m and 1m do not yet confirm bullish timing"


def micro_confirm_short(
    rows_5m: Sequence[Dict],
    rows_1m: Sequence[Dict],
) -> Tuple[bool, str]:
    """Confirm short timing with micro timeframes."""
    last_5m = rows_5m[-1]
    prev_5m = rows_5m[-2]

    if (
        is_finite(last_5m.get("rsi"))
        and last_5m["rsi"] < 50
        and is_finite(last_5m.get("macd_hist"))
        and is_finite(prev_5m.get("macd_hist"))
        and last_5m["macd_hist"] <= prev_5m["macd_hist"]
    ):
        return True, "5m RSI is below 50 and MACD histogram is weakening"

    if (
        is_finite(last_5m.get("macd_hist"))
        and is_finite(prev_5m.get("macd_hist"))
        and last_5m["macd_hist"] < prev_5m["macd_hist"]
    ):
        return True, "5m MACD histogram is weakening"

    last_1m = rows_1m[-1]
    prev_1m = rows_1m[-2]
    if (
        is_finite(last_1m.get("rsi"))
        and last_1m["rsi"] < 50
        and is_finite(last_1m.get("macd_hist"))
        and is_finite(prev_1m.get("macd_hist"))
        and last_1m["macd_hist"] < prev_1m["macd_hist"]
    ):
        return True, "1m confirms a bearish turn while 5m is still catching up"

    return False, "5m and 1m do not yet confirm bearish timing"


def structural_zones(
    rows_15m: Sequence[Dict],
    rows_1h: Sequence[Dict],
    atr_15m: float,
) -> Tuple[List[Zone], List[Zone]]:
    """Create structural support and resistance zones from pivots."""
    tolerance = max(40.0, atr_15m * 0.25)
    support_levels: List[Tuple[float, str]] = []
    resistance_levels: List[Tuple[float, str]] = []

    for timestamp, level in pivot_levels(rows_15m[-36:], "low")[-10:]:
        support_levels.append((level, f"15m pivot low {timestamp}"))
    for timestamp, level in pivot_levels(rows_15m[-36:], "high")[-10:]:
        resistance_levels.append((level, f"15m pivot high {timestamp}"))

    for timestamp, level in pivot_levels(rows_1h[-18:], "low")[-6:]:
        support_levels.append((level, f"1h pivot low {timestamp}"))
    for timestamp, level in pivot_levels(rows_1h[-18:], "high")[-6:]:
        resistance_levels.append((level, f"1h pivot high {timestamp}"))

    return (
        cluster_levels(support_levels, tolerance),
        cluster_levels(resistance_levels, tolerance),
    )


def find_broken_resistance(
    zones: Sequence[Zone],
    previous_close: float,
    current_close: float,
    buffer_size: float,
) -> Optional[Zone]:
    """Find the structural resistance freshly broken by the current candle."""
    candidates = [
        zone
        for zone in zones
        if previous_close <= zone.high and current_close > zone.high + buffer_size
    ]
    return max(candidates, key=zone_to_level) if candidates else None


def find_broken_support(
    zones: Sequence[Zone],
    previous_close: float,
    current_close: float,
    buffer_size: float,
) -> Optional[Zone]:
    """Find the structural support freshly lost by the current candle."""
    candidates = [
        zone
        for zone in zones
        if previous_close >= zone.low and current_close < zone.low - buffer_size
    ]
    return max(candidates, key=zone_to_level) if candidates else None


def nearest_support_level(
    current_price: float,
    support_zones: Sequence[Zone],
    candle_15m: Dict,
    candle_1h: Dict,
) -> Optional[float]:
    """Select the nearest meaningful support below price."""
    candidates = [
        zone_to_level(zone)
        for zone in support_zones
        if zone.high < current_price
    ]

    for candle, label in ((candle_15m, "15m"), (candle_1h, "1h")):
        for period in EMA_PERIODS[1:]:
            ema_name = f"ema_{period}"
            ema_value = candle.get(ema_name)
            if is_finite(ema_value) and ema_value < current_price:
                candidates.append(ema_value)

    return max(candidates) if candidates else None


def nearest_resistance_level(
    current_price: float,
    resistance_zones: Sequence[Zone],
    candle_15m: Dict,
    candle_1h: Dict,
) -> Optional[float]:
    """Select the nearest meaningful resistance above price."""
    candidates = [
        zone_to_level(zone)
        for zone in resistance_zones
        if zone.low > current_price
    ]

    for candle, label in ((candle_15m, "15m"), (candle_1h, "1h")):
        for period in EMA_PERIODS[1:]:
            ema_name = f"ema_{period}"
            ema_value = candle.get(ema_name)
            if is_finite(ema_value) and ema_value > current_price:
                candidates.append(ema_value)

    return min(candidates) if candidates else None


def resistance_targets(current_price: float, resistance_zones: Sequence[Zone]) -> List[float]:
    """Return structural resistance targets above price."""
    return [
        zone_to_level(zone)
        for zone in resistance_zones
        if zone.low > current_price
    ]


def support_targets(current_price: float, support_zones: Sequence[Zone]) -> List[float]:
    """Return structural support targets below price."""
    return [
        zone_to_level(zone)
        for zone in reversed(support_zones)
        if zone.high < current_price
    ]


def entry_zone(low: float, high: float) -> Dict[str, float]:
    """Serialize an entry zone."""
    zone_low = min(low, high)
    zone_high = max(low, high)
    return {
        "low": round(zone_low, 2),
        "high": round(zone_high, 2),
    }


def rr(entry: float, stop: Optional[float], target: Optional[float], direction: str) -> float:
    """Calculate risk/reward ratio for the given direction."""
    if stop is None or target is None:
        return 0.0

    if direction == "long":
        risk = entry - stop
        reward = target - entry
    else:
        risk = stop - entry
        reward = entry - target

    if risk <= 0 or reward <= 0:
        return 0.0

    return reward / risk


def round_score(value: float) -> float:
    """Round scores consistently for display and state."""
    return round(value, 1)


def build_long_breakout(
    rows_15m: Sequence[Dict],
    rows_1h: Sequence[Dict],
    rows_6h: Sequence[Dict],
    rows_5m: Sequence[Dict],
    rows_1m: Sequence[Dict],
) -> ActionAlert:
    """Evaluate a long breakout alert."""
    current = rows_15m[-1]
    previous = rows_15m[-2]
    candle_1h = rows_1h[-1]
    candle_6h = rows_6h[-1]
    atr_15m = atr(rows_15m)
    buffer_size = atr_15m * 0.10
    rvol = rvol20(rows_15m)
    support_zones, resistance_zones = structural_zones(rows_15m, rows_1h, atr_15m)
    broken_zone = find_broken_resistance(
        resistance_zones,
        previous["close"],
        current["close"],
        buffer_size,
    )
    micro_ok, micro_reason = micro_confirm_long(rows_5m, rows_1m)

    trend_score = 0.0
    if ema_above(candle_6h, MID_EMA_NAME) and ema_above(candle_6h, SLOW_EMA_NAME):
        trend_score += 1
    if ema_above(candle_1h, MID_EMA_NAME) and ema_above(candle_1h, SLOW_EMA_NAME):
        trend_score += 1

    momentum_score = 0.0
    if is_finite(current.get("rsi")) and 52 <= current["rsi"] <= 68:
        momentum_score += 1
    if (
        is_finite(current.get("macd_hist"))
        and is_finite(previous.get("macd_hist"))
        and current["macd_hist"] > previous["macd_hist"]
    ):
        momentum_score += 1 if current["macd_hist"] > 0 else 0.5
    if (
        is_finite(current.get("stochrsi_k"))
        and is_finite(current.get("stochrsi_d"))
        and is_finite(previous.get("stochrsi_k"))
        and is_finite(previous.get("stochrsi_d"))
        and previous["stochrsi_k"] <= previous["stochrsi_d"]
        and current["stochrsi_k"] > current["stochrsi_d"]
        and max(previous["stochrsi_k"], previous["stochrsi_d"]) < 40
    ):
        momentum_score += 1
    elif (
        is_finite(current.get("stochrsi_k"))
        and is_finite(current.get("stochrsi_d"))
        and current["stochrsi_k"] > current["stochrsi_d"]
    ):
        momentum_score += 0.5

    structure_score = 0.0
    if broken_zone is not None:
        structure_score += 1
    if (
        ema_above(current, FAST_EMA_NAME)
        and ema_above(current, MID_EMA_NAME)
        and ema_above(current, SLOW_EMA_NAME)
    ):
        structure_score += 1
    if broken_zone is not None and (
        close_in_top_third(current) or current["close"] > broken_zone.high + buffer_size
    ):
        structure_score += 1

    if rvol is None:
        volume_score = 0.0
    elif rvol >= 1.5:
        volume_score = 2.0
    elif rvol >= 1.2:
        volume_score = 1.0
    else:
        volume_score = 0.0

    support_level = nearest_support_level(
        current["close"],
        support_zones,
        current,
        candle_1h,
    )
    stop = support_level - atr_15m * 0.15 if support_level is not None else None
    targets = resistance_targets(current["close"], resistance_zones)
    target_1 = targets[0] if len(targets) > 0 else None
    target_2 = targets[1] if len(targets) > 1 else None

    rr1 = rr(current["close"], stop, target_1, "long")
    rr2 = rr(current["close"], stop, target_2, "long")
    risk_reward_score = 0.0
    if rr1 >= 1.0:
        risk_reward_score += 1
    if rr2 >= 2.0:
        risk_reward_score += 1

    hard_filter_failures: List[str] = []
    if not ema_above(candle_6h, SLOW_EMA_NAME):
        hard_filter_failures.append(f"6h close is not above {SLOW_EMA_NAME}")
    if not (ema_above(candle_1h, MID_EMA_NAME) and ema_above(candle_1h, SLOW_EMA_NAME)):
        hard_filter_failures.append(f"1h close is not above {MID_EMA_NAME} and {SLOW_EMA_NAME}")
    if broken_zone is None:
        hard_filter_failures.append("15m did not break a confirmed resistance zone")
    if not (
        ema_above(current, FAST_EMA_NAME)
        and ema_above(current, MID_EMA_NAME)
        and ema_above(current, SLOW_EMA_NAME)
    ):
        hard_filter_failures.append(f"15m close is not above {FAST_EMA_NAME}, {MID_EMA_NAME}, and {SLOW_EMA_NAME}")
    if rvol is None or rvol < 1.2:
        hard_filter_failures.append("15m RVOL20 is below 1.2")
    if not micro_ok:
        hard_filter_failures.append(micro_reason)
    if rr1 < 1.0:
        hard_filter_failures.append("reward to target 1 is below 1R")

    score_breakdown = {
        "trend_alignment": round_score(trend_score),
        "momentum": round_score(momentum_score),
        "structure_location": round_score(structure_score),
        "volume_participation": round_score(volume_score),
        "risk_reward": round_score(risk_reward_score),
    }
    score = round_score(sum(score_breakdown.values()))
    hard_filters_passed = not hard_filter_failures

    if hard_filters_passed and score >= ACTION_THRESHOLD:
        status = "action_alert"
    elif score >= SETUP_THRESHOLD:
        status = "setup_only"
    else:
        status = "inactive"

    reasons = [
        f"6h close is {'above' if ema_above(candle_6h, SLOW_EMA_NAME) else 'below'} {SLOW_EMA_NAME}",
        f"1h close is {'above' if ema_above(candle_1h, MID_EMA_NAME) and ema_above(candle_1h, SLOW_EMA_NAME) else 'not above'} the 1h trend EMAs",
        f"Micro confirmation: {micro_reason}",
    ]
    if broken_zone is not None:
        reasons.append(
            f"15m closed above broken resistance near {zone_to_level(broken_zone):,.0f}"
        )
    if rvol is not None:
        reasons.append(f"15m RVOL20 is {rvol:.2f}")
    if stop is not None and target_1 is not None:
        reasons.append(f"Target 1 offers {rr1:.2f}R with stop at {stop:,.0f}")

    telegram_message = None
    if status == "action_alert":
        telegram_message = "\n".join(
            [
                "BTC Cook ACTION ALERT",
                "Type: Long Breakout",
                f"Score: {score:.1f}/12",
                f"Pair: {TRADING_PAIR}",
                f"15m Close: {current['close']:,.2f}",
                (
                    "Entry Zone: "
                    f"{zone_to_level(broken_zone):,.0f}-{current['close']:,.0f}"
                    if broken_zone is not None
                    else f"{current['close']:,.0f}"
                ),
                f"Stop: {stop:,.0f}" if stop is not None else "Stop: n/a",
                f"Target 1: {target_1:,.0f}" if target_1 is not None else "Target 1: n/a",
                f"Target 2: {target_2:,.0f}" if target_2 is not None else "Target 2: n/a",
                f"RVOL20: {rvol:.2f}" if rvol is not None else "RVOL20: n/a",
                "Why: 1h trend aligned, 15m broke resistance, and lower timeframes confirm",
            ]
        )

    return ActionAlert(
        alert_type="long_breakout",
        direction="long",
        candle_timestamp=current["timestamp"],
        current_close=round(current["close"], 2),
        status=status,
        score=score,
        max_score=12.0,
        score_breakdown=score_breakdown,
        hard_filters_passed=hard_filters_passed,
        hard_filter_failures=hard_filter_failures,
        reasons=reasons,
        entry_zone=(
            entry_zone(zone_to_level(broken_zone), current["close"])
            if broken_zone is not None
            else None
        ),
        stop=round(stop, 2) if stop is not None else None,
        target_1=round(target_1, 2) if target_1 is not None else None,
        target_2=round(target_2, 2) if target_2 is not None else None,
        rvol20=round(rvol, 2) if rvol is not None else None,
        atr14_15m=round(atr_15m, 2),
        telegram_message=telegram_message,
    )


def build_short_breakdown(
    rows_15m: Sequence[Dict],
    rows_1h: Sequence[Dict],
    rows_6h: Sequence[Dict],
    rows_5m: Sequence[Dict],
    rows_1m: Sequence[Dict],
) -> ActionAlert:
    """Evaluate a short breakdown alert."""
    current = rows_15m[-1]
    previous = rows_15m[-2]
    candle_1h = rows_1h[-1]
    candle_6h = rows_6h[-1]
    atr_15m = atr(rows_15m)
    buffer_size = atr_15m * 0.10
    rvol = rvol20(rows_15m)
    support_zones, resistance_zones = structural_zones(rows_15m, rows_1h, atr_15m)
    broken_zone = find_broken_support(
        support_zones,
        previous["close"],
        current["close"],
        buffer_size,
    )
    micro_ok, micro_reason = micro_confirm_short(rows_5m, rows_1m)

    trend_score = 0.0
    if ema_below(candle_6h, MID_EMA_NAME) and ema_below(candle_6h, SLOW_EMA_NAME):
        trend_score += 1
    elif is_finite(candle_6h.get("macd_hist")) and candle_6h["macd_hist"] < 0:
        trend_score += 0.5
    if ema_below(candle_1h, MID_EMA_NAME) and ema_below(candle_1h, SLOW_EMA_NAME):
        trend_score += 1

    momentum_score = 0.0
    if is_finite(current.get("rsi")) and 32 <= current["rsi"] <= 48:
        momentum_score += 1
    if (
        is_finite(current.get("macd_hist"))
        and is_finite(previous.get("macd_hist"))
        and current["macd_hist"] < previous["macd_hist"]
    ):
        momentum_score += 1 if current["macd_hist"] < 0 else 0.5
    if (
        is_finite(current.get("stochrsi_k"))
        and is_finite(current.get("stochrsi_d"))
        and is_finite(previous.get("stochrsi_k"))
        and is_finite(previous.get("stochrsi_d"))
        and previous["stochrsi_k"] >= previous["stochrsi_d"]
        and current["stochrsi_k"] < current["stochrsi_d"]
        and min(previous["stochrsi_k"], previous["stochrsi_d"]) > 60
    ):
        momentum_score += 1
    elif (
        is_finite(current.get("stochrsi_k"))
        and is_finite(current.get("stochrsi_d"))
        and current["stochrsi_k"] < current["stochrsi_d"]
    ):
        momentum_score += 0.5

    structure_score = 0.0
    if broken_zone is not None:
        structure_score += 1
    if (
        ema_below(current, FAST_EMA_NAME)
        and ema_below(current, MID_EMA_NAME)
        and ema_below(current, SLOW_EMA_NAME)
    ):
        structure_score += 1
    if broken_zone is not None and (
        close_in_bottom_third(current) or current["close"] < broken_zone.low - buffer_size
    ):
        structure_score += 1

    if rvol is None:
        volume_score = 0.0
    elif rvol >= 1.5:
        volume_score = 2.0
    elif rvol >= 1.2:
        volume_score = 1.0
    else:
        volume_score = 0.0

    resistance_level = nearest_resistance_level(
        current["close"],
        resistance_zones,
        current,
        candle_1h,
    )
    stop = resistance_level + atr_15m * 0.15 if resistance_level is not None else None
    targets = support_targets(current["close"], support_zones)
    target_1 = targets[0] if len(targets) > 0 else None
    target_2 = targets[1] if len(targets) > 1 else None

    rr1 = rr(current["close"], stop, target_1, "short")
    rr2 = rr(current["close"], stop, target_2, "short")
    risk_reward_score = 0.0
    if rr1 >= 1.0:
        risk_reward_score += 1
    if rr2 >= 2.0:
        risk_reward_score += 1

    hard_filter_failures: List[str] = []
    six_hour_bearish = ema_below(candle_6h, SLOW_EMA_NAME) or (
        is_finite(candle_6h.get("macd_hist")) and candle_6h["macd_hist"] < 0
    )
    if not six_hour_bearish:
        hard_filter_failures.append(f"6h is not bearish against {SLOW_EMA_NAME}")
    if not (ema_below(candle_1h, MID_EMA_NAME) and ema_below(candle_1h, SLOW_EMA_NAME)):
        hard_filter_failures.append(f"1h close is not below {MID_EMA_NAME} and {SLOW_EMA_NAME}")
    if broken_zone is None:
        hard_filter_failures.append("15m did not lose a confirmed support zone")
    if not (
        ema_below(current, FAST_EMA_NAME)
        and ema_below(current, MID_EMA_NAME)
        and ema_below(current, SLOW_EMA_NAME)
    ):
        hard_filter_failures.append(f"15m close is not below {FAST_EMA_NAME}, {MID_EMA_NAME}, and {SLOW_EMA_NAME}")
    if rvol is None or rvol < 1.2:
        hard_filter_failures.append("15m RVOL20 is below 1.2")
    if not micro_ok:
        hard_filter_failures.append(micro_reason)
    if rr1 < 1.0:
        hard_filter_failures.append("reward to target 1 is below 1R")

    score_breakdown = {
        "trend_alignment": round_score(trend_score),
        "momentum": round_score(momentum_score),
        "structure_location": round_score(structure_score),
        "volume_participation": round_score(volume_score),
        "risk_reward": round_score(risk_reward_score),
    }
    score = round_score(sum(score_breakdown.values()))
    hard_filters_passed = not hard_filter_failures

    if hard_filters_passed and score >= ACTION_THRESHOLD:
        status = "action_alert"
    elif score >= SETUP_THRESHOLD:
        status = "setup_only"
    else:
        status = "inactive"

    reasons = [
        f"6h bearish filter is {'on' if six_hour_bearish else 'off'}",
        f"1h close is {'below' if ema_below(candle_1h, MID_EMA_NAME) and ema_below(candle_1h, SLOW_EMA_NAME) else 'not below'} the 1h trend EMAs",
        f"Micro confirmation: {micro_reason}",
    ]
    if broken_zone is not None:
        reasons.append(
            f"15m closed below broken support near {zone_to_level(broken_zone):,.0f}"
        )
    if rvol is not None:
        reasons.append(f"15m RVOL20 is {rvol:.2f}")
    if stop is not None and target_1 is not None:
        reasons.append(f"Target 1 offers {rr1:.2f}R with stop at {stop:,.0f}")

    telegram_message = None
    if status == "action_alert":
        telegram_message = "\n".join(
            [
                "BTC Cook ACTION ALERT",
                "Type: Short Breakdown",
                f"Score: {score:.1f}/12",
                f"Pair: {TRADING_PAIR}",
                f"15m Close: {current['close']:,.2f}",
                (
                    "Entry Zone: "
                    f"{current['close']:,.0f}-{zone_to_level(broken_zone):,.0f}"
                    if broken_zone is not None
                    else f"{current['close']:,.0f}"
                ),
                f"Stop: {stop:,.0f}" if stop is not None else "Stop: n/a",
                f"Target 1: {target_1:,.0f}" if target_1 is not None else "Target 1: n/a",
                f"Target 2: {target_2:,.0f}" if target_2 is not None else "Target 2: n/a",
                f"RVOL20: {rvol:.2f}" if rvol is not None else "RVOL20: n/a",
                "Why: 1h trend aligned lower, 15m broke support, and lower timeframes confirm",
            ]
        )

    return ActionAlert(
        alert_type="short_breakdown",
        direction="short",
        candle_timestamp=current["timestamp"],
        current_close=round(current["close"], 2),
        status=status,
        score=score,
        max_score=12.0,
        score_breakdown=score_breakdown,
        hard_filters_passed=hard_filters_passed,
        hard_filter_failures=hard_filter_failures,
        reasons=reasons,
        entry_zone=(
            entry_zone(current["close"], zone_to_level(broken_zone))
            if broken_zone is not None
            else None
        ),
        stop=round(stop, 2) if stop is not None else None,
        target_1=round(target_1, 2) if target_1 is not None else None,
        target_2=round(target_2, 2) if target_2 is not None else None,
        rvol20=round(rvol, 2) if rvol is not None else None,
        atr14_15m=round(atr_15m, 2),
        telegram_message=telegram_message,
    )


def default_state() -> Dict:
    """Create an empty alert state."""
    return {
        "last_evaluated_15m": None,
        "alerts": {
            "long_breakout": {
                "active": False,
                "below_reset_count": 0,
                "candle_timestamp": None,
                "stop": None,
                "target_2": None,
                "direction": "long",
            },
            "short_breakdown": {
                "active": False,
                "below_reset_count": 0,
                "candle_timestamp": None,
                "stop": None,
                "target_2": None,
                "direction": "short",
            },
        },
    }


def load_state(path: Path) -> Dict:
    """Load persisted alert state."""
    if not path.exists():
        return default_state()
    return json.loads(path.read_text())


def save_state(path: Path, state: Dict) -> None:
    """Persist alert state to disk."""
    path.write_text(json.dumps(state, indent=2))


def update_alert_state(
    state: Dict,
    evaluation: ActionAlert,
    current_price: float,
) -> Tuple[Dict, Optional[str]]:
    """Update stored state for one alert and return an event note when needed."""
    entry = state["alerts"][evaluation.alert_type]
    event_note = None

    if evaluation.status == "action_alert":
        if not entry["active"]:
            event_note = "new_action_alert"
        entry.update(
            {
                "active": True,
                "below_reset_count": 0,
                "candle_timestamp": evaluation.candle_timestamp,
                "stop": evaluation.stop,
                "target_2": evaluation.target_2,
                "score": evaluation.score,
            }
        )
        return state, event_note

    if not entry["active"]:
        return state, None

    stop_hit = False
    target_hit = False
    if entry["direction"] == "long":
        stop_hit = entry["stop"] is not None and current_price <= entry["stop"]
        target_hit = entry["target_2"] is not None and current_price >= entry["target_2"]
    else:
        stop_hit = entry["stop"] is not None and current_price >= entry["stop"]
        target_hit = entry["target_2"] is not None and current_price <= entry["target_2"]

    if stop_hit:
        state["alerts"][evaluation.alert_type] = default_state()["alerts"][evaluation.alert_type]
        return state, "reset_stop_hit"

    if target_hit:
        state["alerts"][evaluation.alert_type] = default_state()["alerts"][evaluation.alert_type]
        return state, "reset_target_hit"

    if evaluation.score < RESET_THRESHOLD:
        entry["below_reset_count"] += 1
    else:
        entry["below_reset_count"] = 0

    if entry["below_reset_count"] >= 2:
        state["alerts"][evaluation.alert_type] = default_state()["alerts"][evaluation.alert_type]
        return state, "reset_score_decay"

    return state, None


def deactivate_opposite_alert(state: Dict, evaluation: ActionAlert) -> None:
    """Deactivate the opposing alert when a new action alert appears."""
    if evaluation.alert_type == "long_breakout":
        opposite = "short_breakdown"
    else:
        opposite = "long_breakout"
    state["alerts"][opposite] = default_state()["alerts"][opposite]


def send_telegram_message(message: str) -> str:
    """Send a Telegram message using bot credentials from the environment."""
    token = os.getenv("TELEGRAM_BOT_TOKEN")
    chat_id = os.getenv("TELEGRAM_CHAT_ID")

    if not token or not chat_id:
        raise RuntimeError(
            "TELEGRAM_BOT_TOKEN and TELEGRAM_CHAT_ID must be set to send alerts."
        )

    response = requests.post(
        f"https://api.telegram.org/bot{token}/sendMessage",
        data={"chat_id": chat_id, "text": message},
        timeout=10,
    )
    response.raise_for_status()
    return "sent"


def evaluate_alerts(data_dir: Path) -> Dict[str, object]:
    """Evaluate alerts using the current local snapshots."""
    now_utc = datetime.now(timezone.utc)
    snapshots = {
        frame: load_snapshot(frame, data_dir)
        for frame in ("1m", "5m", "15m", "1h", "6h")
    }

    closed = {
        frame: closed_candles(
            snapshots[frame]["candles"],
            TIMEFRAME_SECONDS[frame],
            now_utc,
        )
        for frame in snapshots
    }
    return evaluate_alerts_from_rows(closed)


def evaluate_alerts_from_rows(closed: Dict[str, Sequence[Dict]]) -> Dict[str, object]:
    """Evaluate alerts from already-aligned closed candle rows."""

    for frame, rows in closed.items():
        required = MIN_ROWS_REQUIRED[frame]
        if len(rows) < required:
            raise RuntimeError(
                f"Not enough closed candles available for {frame}. "
                f"Need at least {required}, found {len(rows)}."
            )

    long_alert = build_long_breakout(
        closed["15m"],
        closed["1h"],
        closed["6h"],
        closed["5m"],
        closed["1m"],
    )
    short_alert = build_short_breakdown(
        closed["15m"],
        closed["1h"],
        closed["6h"],
        closed["5m"],
        closed["1m"],
    )

    return {
        "pair": TRADING_PAIR,
        "evaluated_15m_candle": closed["15m"][-1]["timestamp"],
        "alerts": {
            long_alert.alert_type: long_alert,
            short_alert.alert_type: short_alert,
        },
    }


def format_level(value: Optional[float]) -> str:
    """Format a price level."""
    if value is None:
        return "n/a"
    return f"{value:,.0f}"


def format_entry_zone(zone: Optional[Dict[str, float]]) -> str:
    """Format an entry zone for output."""
    if zone is None:
        return "n/a"
    if abs(zone["high"] - zone["low"]) < 15:
        return f"{zone['low']:,.0f}"
    return f"{zone['low']:,.0f}-{zone['high']:,.0f}"


def format_output(result: Dict[str, object], notes: Dict[str, Optional[str]]) -> str:
    """Format the alert engine output for terminal use."""
    lines = [
        "BTC Cook Action Alert Engine",
        f"Pair: {result['pair']}",
        f"Evaluated closed 15m candle: {result['evaluated_15m_candle']}",
    ]

    for alert_name, evaluation in result["alerts"].items():
        lines.extend(
            [
                "",
                f"{alert_name}: {evaluation.status} ({evaluation.score:.1f}/{evaluation.max_score:.0f})",
                f"- Entry zone: {format_entry_zone(evaluation.entry_zone)}",
                f"- Stop: {format_level(evaluation.stop)}",
                f"- Target 1: {format_level(evaluation.target_1)}",
                f"- Target 2: {format_level(evaluation.target_2)}",
                f"- RVOL20: {evaluation.rvol20 if evaluation.rvol20 is not None else 'n/a'}",
                (
                    f"- Hard filters: pass"
                    if evaluation.hard_filters_passed
                    else f"- Hard filters: fail ({'; '.join(evaluation.hard_filter_failures)})"
                ),
                f"- Score breakdown: {evaluation.score_breakdown}",
            ]
        )
        for reason in evaluation.reasons:
            lines.append(f"- Note: {reason}")

        if notes.get(alert_name):
            lines.append(f"- State event: {notes[alert_name]}")

    return "\n".join(lines)


def parse_args() -> argparse.Namespace:
    """Parse command-line arguments."""
    parser = argparse.ArgumentParser(
        description="Evaluate high-conviction BTC action alerts.",
    )
    parser.add_argument(
        "--data-dir",
        default=DATA_DIR,
        help="Directory containing btc_<timeframe>.json snapshots.",
    )
    parser.add_argument(
        "--state-file",
        default=str(STATE_FILE),
        help="Path to the persistent alert state file.",
    )
    parser.add_argument(
        "--json",
        action="store_true",
        help="Print full evaluation output as JSON.",
    )
    parser.add_argument(
        "--send-telegram",
        action="store_true",
        help="Send Telegram only when a new action alert appears.",
    )
    parser.add_argument(
        "--force",
        action="store_true",
        help="Re-evaluate even if the current closed 15m candle was already processed.",
    )
    return parser.parse_args()


def main() -> int:
    """Entry point."""
    args = parse_args()
    result = evaluate_alerts(Path(args.data_dir))
    state_path = Path(args.state_file)
    state = load_state(state_path)
    candle_timestamp = result["evaluated_15m_candle"]

    notes: Dict[str, Optional[str]] = {}
    telegram_sent = False

    if state["last_evaluated_15m"] == candle_timestamp and not args.force:
        if args.json:
            print(
                json.dumps(
                    {
                        "pair": result["pair"],
                        "evaluated_15m_candle": candle_timestamp,
                        "skipped": True,
                        "reason": "This 15m candle was already evaluated.",
                    },
                    indent=2,
                )
            )
        else:
            print(
                "BTC Cook Action Alert Engine\n"
                f"Evaluated closed 15m candle: {candle_timestamp}\n"
                "Skipped: this candle was already evaluated. Use --force to re-run it."
            )
        return 0

    for alert_name, evaluation in result["alerts"].items():
        state, note = update_alert_state(state, evaluation, evaluation.current_close)
        notes[alert_name] = note
        if note == "new_action_alert":
            deactivate_opposite_alert(state, evaluation)
            if args.send_telegram and evaluation.telegram_message:
                send_telegram_message(evaluation.telegram_message)
                telegram_sent = True

    state["last_evaluated_15m"] = candle_timestamp
    save_state(state_path, state)

    if args.json:
        print(
            json.dumps(
                {
                    "pair": result["pair"],
                    "evaluated_15m_candle": candle_timestamp,
                    "telegram_sent": telegram_sent,
                    "alerts": {
                        name: evaluation.to_dict()
                        for name, evaluation in result["alerts"].items()
                    },
                    "notes": notes,
                },
                indent=2,
            )
        )
    else:
        print(format_output(result, notes))
        if args.send_telegram:
            print(f"\nTelegram: {'sent' if telegram_sent else 'no new action alert sent'}")

    return 0


if __name__ == "__main__":
    raise SystemExit(main())
