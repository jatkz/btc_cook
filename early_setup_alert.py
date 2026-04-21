#!/usr/bin/env python3
"""
Evaluate earlier 5m heads-up alerts from the locally saved snapshots.
"""

from __future__ import annotations

import argparse
import json
import os
from dataclasses import asdict, dataclass
from datetime import datetime, timezone
from pathlib import Path
from typing import Dict, List, Optional, Sequence, Tuple

import requests

from action_alert import (
    FAST_EMA_NAME,
    MID_EMA_NAME,
    SLOW_EMA_NAME,
    TIMEFRAME_SECONDS,
    closed_candles,
    ema_above,
    ema_below,
    load_snapshot,
    nearest_resistance_level,
    nearest_support_level,
    parse_timestamp,
    resistance_targets,
    round_score,
    rvol20,
    rr,
    structural_zones,
    support_targets,
)
from config import DATA_DIR, TRADING_PAIR
from signal_report import atr, is_finite


STATE_FILE = Path(DATA_DIR) / "early_setup_state.json"
EARLY_THRESHOLD = 8.0
RESET_THRESHOLD = 5.0
MIN_ROWS_REQUIRED = {
    "1m": 2,
    "5m": 21,
    "15m": 2,
    "1h": 1,
    "6h": 1,
}


@dataclass
class EarlySetupAlert:
    """Normalized early-setup evaluation."""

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
    rvol20_5m: Optional[float]
    atr14_15m: float
    telegram_message: Optional[str]

    def to_dict(self) -> Dict:
        """Serialize the evaluation."""
        return asdict(self)


def default_state() -> Dict:
    """Create an empty early-setup state."""
    return {
        "last_evaluated_5m": None,
        "alerts": {
            "long_early_setup": {
                "active": False,
                "below_reset_count": 0,
                "candle_timestamp": None,
                "stop": None,
                "target_2": None,
                "direction": "long",
            },
            "short_early_setup": {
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
    """Load persisted state."""
    if not path.exists():
        return default_state()
    return json.loads(path.read_text())


def save_state(path: Path, state: Dict) -> None:
    """Persist state."""
    path.write_text(json.dumps(state, indent=2))


def ema_reclaim_long(candle_5m: Dict) -> bool:
    """Check for a basic bullish EMA reclaim."""
    return ema_above(candle_5m, FAST_EMA_NAME) and ema_above(candle_5m, MID_EMA_NAME)


def ema_reclaim_short(candle_5m: Dict) -> bool:
    """Check for a basic bearish EMA loss."""
    return ema_below(candle_5m, FAST_EMA_NAME) and ema_below(candle_5m, MID_EMA_NAME)


def one_minute_confirm_long(rows_1m: Sequence[Dict]) -> Tuple[bool, str]:
    """Confirm early long timing with the 1m chart."""
    current = rows_1m[-1]
    previous = rows_1m[-2]

    if (
        is_finite(current.get("rsi"))
        and current["rsi"] > 50
        and is_finite(current.get("macd_hist"))
        and is_finite(previous.get("macd_hist"))
        and current["macd_hist"] > previous["macd_hist"]
    ):
        return True, "1m RSI is above 50 and MACD histogram is improving"

    return False, "1m confirmation is not yet bullish"


def one_minute_confirm_short(rows_1m: Sequence[Dict]) -> Tuple[bool, str]:
    """Confirm early short timing with the 1m chart."""
    current = rows_1m[-1]
    previous = rows_1m[-2]

    if (
        is_finite(current.get("rsi"))
        and current["rsi"] < 50
        and is_finite(current.get("macd_hist"))
        and is_finite(previous.get("macd_hist"))
        and current["macd_hist"] < previous["macd_hist"]
    ):
        return True, "1m RSI is below 50 and MACD histogram is weakening"

    return False, "1m confirmation is not yet bearish"


def within_support_reclaim_distance(
    current_5m: Dict,
    support_level: Optional[float],
    atr_15m: float,
) -> bool:
    """Check whether the 5m candle is reclaiming from nearby support."""
    if support_level is None:
        return False
    return (
        current_5m["low"] <= support_level + atr_15m * 0.25
        and current_5m["close"] > support_level
    )


def within_resistance_reject_distance(
    current_5m: Dict,
    resistance_level: Optional[float],
    atr_15m: float,
) -> bool:
    """Check whether the 5m candle is rejecting from nearby resistance."""
    if resistance_level is None:
        return False
    return (
        current_5m["high"] >= resistance_level - atr_15m * 0.25
        and current_5m["close"] < resistance_level
    )


def entry_zone(low: float, high: float) -> Dict[str, float]:
    """Serialize an entry zone."""
    zone_low = min(low, high)
    zone_high = max(low, high)
    return {"low": round(zone_low, 2), "high": round(zone_high, 2)}


def build_long_early_setup(
    rows_5m: Sequence[Dict],
    rows_15m: Sequence[Dict],
    rows_1h: Sequence[Dict],
    rows_6h: Sequence[Dict],
    rows_1m: Sequence[Dict],
) -> EarlySetupAlert:
    """Evaluate a bullish early heads-up alert."""
    current_5m = rows_5m[-1]
    previous_5m = rows_5m[-2]
    current_15m = rows_15m[-1]
    previous_15m = rows_15m[-2]
    current_1h = rows_1h[-1]
    current_6h = rows_6h[-1]

    atr_15m = atr(rows_15m)
    rvol_5m = rvol20(rows_5m)
    support_zones, resistance_zones = structural_zones(rows_15m, rows_1h, atr_15m)
    support_level = nearest_support_level(
        current_5m["close"], support_zones, current_15m, current_1h
    )
    targets = resistance_targets(current_5m["close"], resistance_zones)
    target_1 = targets[0] if len(targets) > 0 else None
    target_2 = targets[1] if len(targets) > 1 else None
    stop = support_level - atr_15m * 0.10 if support_level is not None else None
    rr1 = rr(current_5m["close"], stop, target_1, "long")
    rr2 = rr(current_5m["close"], stop, target_2, "long")
    one_minute_ok, one_minute_reason = one_minute_confirm_long(rows_1m)

    trend_score = 0.0
    if ema_above(current_6h, SLOW_EMA_NAME):
        trend_score += 1
    if ema_above(current_1h, MID_EMA_NAME) and ema_above(current_1h, SLOW_EMA_NAME):
        trend_score += 1

    momentum_score = 0.0
    if is_finite(current_5m.get("rsi")) and 48 <= current_5m["rsi"] <= 68:
        momentum_score += 1
    if (
        is_finite(current_5m.get("macd_hist"))
        and is_finite(previous_5m.get("macd_hist"))
        and current_5m["macd_hist"] > previous_5m["macd_hist"]
    ):
        momentum_score += 1 if current_5m["macd_hist"] > 0 else 0.5
    if (
        is_finite(current_5m.get("stochrsi_k"))
        and is_finite(current_5m.get("stochrsi_d"))
        and current_5m["stochrsi_k"] > current_5m["stochrsi_d"]
    ):
        momentum_score += 1

    structure_score = 0.0
    if (
        ema_above(current_15m, SLOW_EMA_NAME)
        or (
            is_finite(current_15m.get("macd_hist"))
            and is_finite(previous_15m.get("macd_hist"))
            and current_15m["macd_hist"] > previous_15m["macd_hist"]
        )
    ):
        structure_score += 1
    if ema_reclaim_long(current_5m):
        structure_score += 1
    if within_support_reclaim_distance(current_5m, support_level, atr_15m):
        structure_score += 1

    if rvol_5m is None:
        volume_score = 0.0
    elif rvol_5m >= 1.4:
        volume_score = 2.0
    elif rvol_5m >= 1.1:
        volume_score = 1.0
    else:
        volume_score = 0.0

    risk_reward_score = 0.0
    if rr1 >= 1.0:
        risk_reward_score += 1
    if rr2 >= 1.5:
        risk_reward_score += 1

    hard_filter_failures: List[str] = []
    if not (ema_above(current_1h, MID_EMA_NAME) and ema_above(current_1h, SLOW_EMA_NAME)):
        hard_filter_failures.append(f"1h close is not above {MID_EMA_NAME} and {SLOW_EMA_NAME}")
    if not (
        ema_above(current_15m, SLOW_EMA_NAME)
        or (
            is_finite(current_15m.get("macd_hist"))
            and is_finite(previous_15m.get("macd_hist"))
            and current_15m["macd_hist"] > previous_15m["macd_hist"]
        )
    ):
        hard_filter_failures.append("15m context is not supportive enough")
    if not ema_reclaim_long(current_5m):
        hard_filter_failures.append(f"5m close is not above {FAST_EMA_NAME} and {MID_EMA_NAME}")
    if not (
        is_finite(current_5m.get("macd_hist"))
        and is_finite(previous_5m.get("macd_hist"))
        and current_5m["macd_hist"] > previous_5m["macd_hist"]
    ):
        hard_filter_failures.append("5m MACD histogram is not improving")
    if rvol_5m is None or rvol_5m < 0.9:
        hard_filter_failures.append("5m RVOL20 is below 0.9")
    if not one_minute_ok:
        hard_filter_failures.append(one_minute_reason)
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
    status = (
        "early_setup_alert"
        if hard_filters_passed and score >= EARLY_THRESHOLD
        else "inactive"
    )

    reasons = [
        f"1h close is {'above' if ema_above(current_1h, MID_EMA_NAME) and ema_above(current_1h, SLOW_EMA_NAME) else 'not above'} the trend EMAs",
        f"15m context is {'supportive' if structure_score >= 1 else 'not supportive'}",
        f"1m confirmation: {one_minute_reason}",
    ]
    if support_level is not None:
        reasons.append(f"Nearby support sits near {support_level:,.0f}")
    if rvol_5m is not None:
        reasons.append(f"5m RVOL20 is {rvol_5m:.2f}")

    telegram_message = None
    if status == "early_setup_alert":
        telegram_message = "\n".join(
            [
                "BTC Cook EARLY SETUP",
                "Type: Long Early Setup",
                f"Score: {score:.1f}/12",
                f"Pair: {TRADING_PAIR}",
                f"5m Close: {current_5m['close']:,.2f}",
                (
                    f"Watch Zone: {support_level:,.0f}-{current_5m['close']:,.0f}"
                    if support_level is not None
                    else f"Watch Zone: {current_5m['close']:,.0f}"
                ),
                f"Stop Guide: {stop:,.0f}" if stop is not None else "Stop Guide: n/a",
                f"Target 1: {target_1:,.0f}" if target_1 is not None else "Target 1: n/a",
                f"Target 2: {target_2:,.0f}" if target_2 is not None else "Target 2: n/a",
                f"5m RVOL20: {rvol_5m:.2f}" if rvol_5m is not None else "5m RVOL20: n/a",
                "Heads-up only: wait for stronger 15m confirmation before treating this like an action alert.",
            ]
        )

    return EarlySetupAlert(
        alert_type="long_early_setup",
        direction="long",
        candle_timestamp=current_5m["timestamp"],
        current_close=round(current_5m["close"], 2),
        status=status,
        score=score,
        max_score=12.0,
        score_breakdown=score_breakdown,
        hard_filters_passed=hard_filters_passed,
        hard_filter_failures=hard_filter_failures,
        reasons=reasons,
        entry_zone=(
            entry_zone(support_level, current_5m["close"])
            if support_level is not None
            else None
        ),
        stop=round(stop, 2) if stop is not None else None,
        target_1=round(target_1, 2) if target_1 is not None else None,
        target_2=round(target_2, 2) if target_2 is not None else None,
        rvol20_5m=round(rvol_5m, 2) if rvol_5m is not None else None,
        atr14_15m=round(atr_15m, 2),
        telegram_message=telegram_message,
    )


def build_short_early_setup(
    rows_5m: Sequence[Dict],
    rows_15m: Sequence[Dict],
    rows_1h: Sequence[Dict],
    rows_6h: Sequence[Dict],
    rows_1m: Sequence[Dict],
) -> EarlySetupAlert:
    """Evaluate a bearish early heads-up alert."""
    current_5m = rows_5m[-1]
    previous_5m = rows_5m[-2]
    current_15m = rows_15m[-1]
    previous_15m = rows_15m[-2]
    current_1h = rows_1h[-1]
    current_6h = rows_6h[-1]

    atr_15m = atr(rows_15m)
    rvol_5m = rvol20(rows_5m)
    support_zones, resistance_zones = structural_zones(rows_15m, rows_1h, atr_15m)
    resistance_level = nearest_resistance_level(
        current_5m["close"], resistance_zones, current_15m, current_1h
    )
    targets = support_targets(current_5m["close"], support_zones)
    target_1 = targets[0] if len(targets) > 0 else None
    target_2 = targets[1] if len(targets) > 1 else None
    stop = resistance_level + atr_15m * 0.10 if resistance_level is not None else None
    rr1 = rr(current_5m["close"], stop, target_1, "short")
    rr2 = rr(current_5m["close"], stop, target_2, "short")
    one_minute_ok, one_minute_reason = one_minute_confirm_short(rows_1m)

    trend_score = 0.0
    if ema_below(current_6h, SLOW_EMA_NAME) or (
        is_finite(current_6h.get("macd_hist")) and current_6h["macd_hist"] < 0
    ):
        trend_score += 1
    if ema_below(current_1h, MID_EMA_NAME) and ema_below(current_1h, SLOW_EMA_NAME):
        trend_score += 1

    momentum_score = 0.0
    if is_finite(current_5m.get("rsi")) and 32 <= current_5m["rsi"] <= 52:
        momentum_score += 1
    if (
        is_finite(current_5m.get("macd_hist"))
        and is_finite(previous_5m.get("macd_hist"))
        and current_5m["macd_hist"] < previous_5m["macd_hist"]
    ):
        momentum_score += 1 if current_5m["macd_hist"] < 0 else 0.5
    if (
        is_finite(current_5m.get("stochrsi_k"))
        and is_finite(current_5m.get("stochrsi_d"))
        and current_5m["stochrsi_k"] < current_5m["stochrsi_d"]
    ):
        momentum_score += 1

    structure_score = 0.0
    if (
        ema_below(current_15m, SLOW_EMA_NAME)
        or (
            is_finite(current_15m.get("macd_hist"))
            and is_finite(previous_15m.get("macd_hist"))
            and current_15m["macd_hist"] < previous_15m["macd_hist"]
        )
    ):
        structure_score += 1
    if ema_reclaim_short(current_5m):
        structure_score += 1
    if within_resistance_reject_distance(current_5m, resistance_level, atr_15m):
        structure_score += 1

    if rvol_5m is None:
        volume_score = 0.0
    elif rvol_5m >= 1.4:
        volume_score = 2.0
    elif rvol_5m >= 1.1:
        volume_score = 1.0
    else:
        volume_score = 0.0

    risk_reward_score = 0.0
    if rr1 >= 1.0:
        risk_reward_score += 1
    if rr2 >= 1.5:
        risk_reward_score += 1

    hard_filter_failures: List[str] = []
    one_hour_bearish = ema_below(current_1h, MID_EMA_NAME) and ema_below(
        current_1h, SLOW_EMA_NAME
    )
    fifteen_bearish = ema_below(current_15m, SLOW_EMA_NAME) or (
        is_finite(current_15m.get("macd_hist"))
        and is_finite(previous_15m.get("macd_hist"))
        and current_15m["macd_hist"] < previous_15m["macd_hist"]
    )
    if not one_hour_bearish:
        hard_filter_failures.append(f"1h close is not below {MID_EMA_NAME} and {SLOW_EMA_NAME}")
    if not fifteen_bearish:
        hard_filter_failures.append("15m context is not bearish enough")
    if not ema_reclaim_short(current_5m):
        hard_filter_failures.append(f"5m close is not below {FAST_EMA_NAME} and {MID_EMA_NAME}")
    if not (
        is_finite(current_5m.get("macd_hist"))
        and is_finite(previous_5m.get("macd_hist"))
        and current_5m["macd_hist"] < previous_5m["macd_hist"]
    ):
        hard_filter_failures.append("5m MACD histogram is not weakening")
    if rvol_5m is None or rvol_5m < 0.9:
        hard_filter_failures.append("5m RVOL20 is below 0.9")
    if not one_minute_ok:
        hard_filter_failures.append(one_minute_reason)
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
    status = (
        "early_setup_alert"
        if hard_filters_passed and score >= EARLY_THRESHOLD
        else "inactive"
    )

    reasons = [
        f"1h close is {'below' if one_hour_bearish else 'not below'} the trend EMAs",
        f"15m context is {'bearish' if fifteen_bearish else 'not bearish enough'}",
        f"1m confirmation: {one_minute_reason}",
    ]
    if resistance_level is not None:
        reasons.append(f"Nearby resistance sits near {resistance_level:,.0f}")
    if rvol_5m is not None:
        reasons.append(f"5m RVOL20 is {rvol_5m:.2f}")

    telegram_message = None
    if status == "early_setup_alert":
        telegram_message = "\n".join(
            [
                "BTC Cook EARLY SETUP",
                "Type: Short Early Setup",
                f"Score: {score:.1f}/12",
                f"Pair: {TRADING_PAIR}",
                f"5m Close: {current_5m['close']:,.2f}",
                (
                    f"Watch Zone: {current_5m['close']:,.0f}-{resistance_level:,.0f}"
                    if resistance_level is not None
                    else f"Watch Zone: {current_5m['close']:,.0f}"
                ),
                f"Stop Guide: {stop:,.0f}" if stop is not None else "Stop Guide: n/a",
                f"Target 1: {target_1:,.0f}" if target_1 is not None else "Target 1: n/a",
                f"Target 2: {target_2:,.0f}" if target_2 is not None else "Target 2: n/a",
                f"5m RVOL20: {rvol_5m:.2f}" if rvol_5m is not None else "5m RVOL20: n/a",
                "Heads-up only: wait for stronger 15m confirmation before treating this like an action alert.",
            ]
        )

    return EarlySetupAlert(
        alert_type="short_early_setup",
        direction="short",
        candle_timestamp=current_5m["timestamp"],
        current_close=round(current_5m["close"], 2),
        status=status,
        score=score,
        max_score=12.0,
        score_breakdown=score_breakdown,
        hard_filters_passed=hard_filters_passed,
        hard_filter_failures=hard_filter_failures,
        reasons=reasons,
        entry_zone=(
            entry_zone(current_5m["close"], resistance_level)
            if resistance_level is not None
            else None
        ),
        stop=round(stop, 2) if stop is not None else None,
        target_1=round(target_1, 2) if target_1 is not None else None,
        target_2=round(target_2, 2) if target_2 is not None else None,
        rvol20_5m=round(rvol_5m, 2) if rvol_5m is not None else None,
        atr14_15m=round(atr_15m, 2),
        telegram_message=telegram_message,
    )


def update_state(
    state: Dict,
    evaluation: EarlySetupAlert,
    current_price: float,
) -> Tuple[Dict, Optional[str]]:
    """Update the persisted state for one early alert."""
    entry = state["alerts"][evaluation.alert_type]
    event_note = None

    if evaluation.status == "early_setup_alert":
        if not entry["active"]:
            event_note = "new_early_setup_alert"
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


def deactivate_opposite_alert(state: Dict, evaluation: EarlySetupAlert) -> None:
    """Deactivate the opposite-direction early alert."""
    opposite = "short_early_setup" if evaluation.alert_type == "long_early_setup" else "long_early_setup"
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


def evaluate_early_setups(data_dir: Path) -> Dict[str, object]:
    """Evaluate the early heads-up alerts."""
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

    for frame, rows in closed.items():
        if len(rows) < MIN_ROWS_REQUIRED[frame]:
            raise RuntimeError(
                f"Not enough closed candles available for {frame}. "
                f"Need at least {MIN_ROWS_REQUIRED[frame]}, found {len(rows)}."
            )

    return evaluate_early_setups_from_rows(closed)


def evaluate_early_setups_from_rows(closed: Dict[str, Sequence[Dict]]) -> Dict[str, object]:
    """Evaluate early setups from already-aligned rows."""
    latest_5m = closed["5m"][-1]
    minute = parse_timestamp(latest_5m["timestamp"]).minute
    five_minute_boundary_is_action_window = minute % 15 == 0

    long_alert = build_long_early_setup(
        closed["5m"], closed["15m"], closed["1h"], closed["6h"], closed["1m"]
    )
    short_alert = build_short_early_setup(
        closed["5m"], closed["15m"], closed["1h"], closed["6h"], closed["1m"]
    )

    if five_minute_boundary_is_action_window:
        if long_alert.status == "early_setup_alert":
            long_alert.status = "inactive"
            long_alert.hard_filter_failures.append(
                "5m candle aligns with a 15m close, so the 15m action alert should take precedence"
            )
        if short_alert.status == "early_setup_alert":
            short_alert.status = "inactive"
            short_alert.hard_filter_failures.append(
                "5m candle aligns with a 15m close, so the 15m action alert should take precedence"
            )

    return {
        "pair": TRADING_PAIR,
        "evaluated_5m_candle": latest_5m["timestamp"],
        "suppressed_for_15m_boundary": five_minute_boundary_is_action_window,
        "alerts": {
            long_alert.alert_type: long_alert,
            short_alert.alert_type: short_alert,
        },
    }


def format_level(value: Optional[float]) -> str:
    """Format a numeric level."""
    if value is None:
        return "n/a"
    return f"{value:,.0f}"


def format_zone(zone: Optional[Dict[str, float]]) -> str:
    """Format an entry zone."""
    if zone is None:
        return "n/a"
    if abs(zone["high"] - zone["low"]) < 15:
        return f"{zone['low']:,.0f}"
    return f"{zone['low']:,.0f}-{zone['high']:,.0f}"


def format_output(result: Dict[str, object], notes: Dict[str, Optional[str]]) -> str:
    """Format the early-setup output for terminal use."""
    lines = [
        "BTC Cook Early Setup Engine",
        f"Pair: {result['pair']}",
        f"Evaluated closed 5m candle: {result['evaluated_5m_candle']}",
    ]
    if result["suppressed_for_15m_boundary"]:
        lines.append("Note: This 5m candle aligns with a 15m close, so early alerts are suppressed.")

    for alert_name, evaluation in result["alerts"].items():
        lines.extend(
            [
                "",
                f"{alert_name}: {evaluation.status} ({evaluation.score:.1f}/{evaluation.max_score:.0f})",
                f"- Entry zone: {format_zone(evaluation.entry_zone)}",
                f"- Stop: {format_level(evaluation.stop)}",
                f"- Target 1: {format_level(evaluation.target_1)}",
                f"- Target 2: {format_level(evaluation.target_2)}",
                f"- 5m RVOL20: {evaluation.rvol20_5m if evaluation.rvol20_5m is not None else 'n/a'}",
                (
                    "- Hard filters: pass"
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
        description="Evaluate earlier 5m heads-up alerts.",
    )
    parser.add_argument(
        "--data-dir",
        default=DATA_DIR,
        help="Directory containing btc_<timeframe>.json snapshots.",
    )
    parser.add_argument(
        "--state-file",
        default=str(STATE_FILE),
        help="Path to the persistent early-setup state file.",
    )
    parser.add_argument(
        "--json",
        action="store_true",
        help="Print full evaluation output as JSON.",
    )
    parser.add_argument(
        "--send-telegram",
        action="store_true",
        help="Send Telegram only when a brand-new early setup appears.",
    )
    parser.add_argument(
        "--force",
        action="store_true",
        help="Re-evaluate even if the current closed 5m candle was already processed.",
    )
    return parser.parse_args()


def main() -> int:
    """Entry point."""
    args = parse_args()
    result = evaluate_early_setups(Path(args.data_dir))
    state_path = Path(args.state_file)
    state = load_state(state_path)
    candle_timestamp = result["evaluated_5m_candle"]
    notes: Dict[str, Optional[str]] = {}
    telegram_sent = False

    if state["last_evaluated_5m"] == candle_timestamp and not args.force:
        if args.json:
            print(
                json.dumps(
                    {
                        "pair": result["pair"],
                        "evaluated_5m_candle": candle_timestamp,
                        "skipped": True,
                        "reason": "This 5m candle was already evaluated.",
                    },
                    indent=2,
                )
            )
        else:
            print(
                "BTC Cook Early Setup Engine\n"
                f"Evaluated closed 5m candle: {candle_timestamp}\n"
                "Skipped: this candle was already evaluated. Use --force to re-run it."
            )
        return 0

    new_alerts: List[EarlySetupAlert] = []
    for alert_name, evaluation in result["alerts"].items():
        state, note = update_state(state, evaluation, evaluation.current_close)
        notes[alert_name] = note
        if note == "new_early_setup_alert":
            deactivate_opposite_alert(state, evaluation)
            new_alerts.append(evaluation)

    state["last_evaluated_5m"] = candle_timestamp
    save_state(state_path, state)

    chosen_alert = max(new_alerts, key=lambda alert: alert.score) if new_alerts else None
    if args.send_telegram and chosen_alert is not None and chosen_alert.telegram_message:
        send_telegram_message(chosen_alert.telegram_message)
        telegram_sent = True

    if args.json:
        print(
            json.dumps(
                {
                    "pair": result["pair"],
                    "evaluated_5m_candle": candle_timestamp,
                    "telegram_sent": telegram_sent,
                    "suppressed_for_15m_boundary": result["suppressed_for_15m_boundary"],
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
            print(f"\nTelegram: {'sent' if telegram_sent else 'no new early setup sent'}")

    return 0


if __name__ == "__main__":
    raise SystemExit(main())
