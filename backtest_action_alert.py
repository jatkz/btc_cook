#!/usr/bin/env python3
"""
Backtest the BTC action-alert engine against locally saved snapshots.
"""

from __future__ import annotations

import argparse
import json
from dataclasses import asdict, dataclass
from datetime import timedelta
from pathlib import Path
from typing import Dict, List, Optional, Sequence, Tuple

from action_alert import (
    MIN_ROWS_REQUIRED,
    TIMEFRAME_SECONDS,
    ActionAlert,
    deactivate_opposite_alert,
    default_state,
    evaluate_alerts_from_rows,
    load_snapshot,
    parse_timestamp,
    update_alert_state,
)
from config import DATA_DIR, TRADING_PAIR


@dataclass
class Trade:
    """One simulated trade."""

    alert_type: str
    direction: str
    score: float
    signal_timestamp: str
    entry_timestamp: str
    exit_timestamp: str
    entry_price: float
    exit_price: float
    stop: float
    target_1: Optional[float]
    target_2: Optional[float]
    exit_reason: str
    return_pct: float
    r_multiple: float

    def to_dict(self) -> Dict:
        """Serialize the trade."""
        return asdict(self)


def candle_end(timestamp: str, timeframe_seconds: int) -> object:
    """Return the candle end time for the given timeframe."""
    return parse_timestamp(timestamp) + timedelta(seconds=timeframe_seconds)


def load_rows(data_dir: Path) -> Dict[str, List[Dict]]:
    """Load all timeframe rows from the stable JSON snapshots."""
    frames = ("1m", "5m", "15m", "1h", "6h")
    return {
        frame: load_snapshot(frame, data_dir)["candles"]
        for frame in frames
    }


def slice_closed_rows(
    all_rows: Dict[str, Sequence[Dict]],
    eval_end,
) -> Optional[Dict[str, List[Dict]]]:
    """Slice each timeframe to the candles that were closed by eval_end."""
    closed: Dict[str, List[Dict]] = {}

    for frame, rows in all_rows.items():
        subset = [
            row
            for row in rows
            if candle_end(row["timestamp"], TIMEFRAME_SECONDS[frame]) <= eval_end
        ]
        if len(subset) < MIN_ROWS_REQUIRED[frame]:
            return None
        closed[frame] = subset

    return closed


def exit_trade_on_candle(
    trade: Trade,
    candle: Dict,
    exit_model: str,
    same_candle_policy: str,
) -> Optional[Tuple[float, str]]:
    """Check whether the open trade exits on this candle."""
    target = trade.target_1 if exit_model == "target1" else trade.target_2
    if target is None:
        return None

    if trade.direction == "long":
        stop_hit = candle["low"] <= trade.stop
        target_hit = candle["high"] >= target
    else:
        stop_hit = candle["high"] >= trade.stop
        target_hit = candle["low"] <= target

    if stop_hit and target_hit:
        if same_candle_policy == "target_first":
            return target, exit_model
        return trade.stop, "stop"

    if stop_hit:
        return trade.stop, "stop"
    if target_hit:
        return target, exit_model
    return None


def close_trade(
    trade: Trade,
    exit_timestamp: str,
    exit_price: float,
    exit_reason: str,
) -> Trade:
    """Finalize the trade with realized return metrics."""
    if trade.direction == "long":
        ret = (exit_price - trade.entry_price) / trade.entry_price
        risk = trade.entry_price - trade.stop
        reward = exit_price - trade.entry_price
    else:
        ret = (trade.entry_price - exit_price) / trade.entry_price
        risk = trade.stop - trade.entry_price
        reward = trade.entry_price - exit_price

    r_multiple = reward / risk if risk > 0 else 0.0
    trade.exit_timestamp = exit_timestamp
    trade.exit_price = round(exit_price, 2)
    trade.exit_reason = exit_reason
    trade.return_pct = round(ret * 100, 3)
    trade.r_multiple = round(r_multiple, 3)
    return trade


def open_trade_from_alert(
    evaluation: ActionAlert,
    entry_row: Dict,
) -> Trade:
    """Create a trade from a newly triggered action alert."""
    return Trade(
        alert_type=evaluation.alert_type,
        direction=evaluation.direction,
        score=evaluation.score,
        signal_timestamp=evaluation.candle_timestamp,
        entry_timestamp=entry_row["timestamp"],
        exit_timestamp="",
        entry_price=round(entry_row["open"], 2),
        exit_price=0.0,
        stop=evaluation.stop if evaluation.stop is not None else entry_row["open"],
        target_1=evaluation.target_1,
        target_2=evaluation.target_2,
        exit_reason="",
        return_pct=0.0,
        r_multiple=0.0,
    )


def summarize_trades(trades: Sequence[Trade]) -> Dict[str, object]:
    """Build summary stats from the completed trades."""
    if not trades:
        return {
            "trade_count": 0,
            "win_rate_pct": 0.0,
            "total_return_pct": 0.0,
            "average_return_pct": 0.0,
            "average_r_multiple": 0.0,
            "compounded_return_pct": 0.0,
        }

    wins = [trade for trade in trades if trade.return_pct > 0]
    total_return = sum(trade.return_pct for trade in trades)
    avg_return = total_return / len(trades)
    avg_r = sum(trade.r_multiple for trade in trades) / len(trades)

    capital = 1.0
    for trade in trades:
        capital *= 1 + (trade.return_pct / 100)

    return {
        "trade_count": len(trades),
        "win_rate_pct": round((len(wins) / len(trades)) * 100, 2),
        "total_return_pct": round(total_return, 3),
        "average_return_pct": round(avg_return, 3),
        "average_r_multiple": round(avg_r, 3),
        "compounded_return_pct": round((capital - 1) * 100, 3),
    }


def backtest(
    data_dir: Path,
    exit_model: str,
    same_candle_policy: str,
) -> Dict[str, object]:
    """Run the historical backtest using the locally available snapshots."""
    all_rows = load_rows(data_dir)
    rows_15m = all_rows["15m"]
    state = default_state()
    open_trade: Optional[Trade] = None
    entry_index: Optional[int] = None
    trades: List[Trade] = []
    action_signals: List[Dict[str, object]] = []
    earliest_eval_timestamp: Optional[str] = None
    evaluable_candle_count = 0
    skipped_for_open_trade = 0

    for idx, candle_15m in enumerate(rows_15m):
        if open_trade is not None and entry_index is not None and idx >= entry_index:
            exit_result = exit_trade_on_candle(
                open_trade,
                candle_15m,
                exit_model,
                same_candle_policy,
            )
            if exit_result is not None:
                exit_price, exit_reason = exit_result
                trades.append(
                    close_trade(
                        open_trade,
                        candle_15m["timestamp"],
                        exit_price,
                        exit_reason,
                    )
                )
                open_trade = None
                entry_index = None

        eval_end = candle_end(candle_15m["timestamp"], TIMEFRAME_SECONDS["15m"])
        closed = slice_closed_rows(all_rows, eval_end)
        if closed is None:
            continue

        evaluable_candle_count += 1
        if earliest_eval_timestamp is None:
            earliest_eval_timestamp = candle_15m["timestamp"]

        result = evaluate_alerts_from_rows(closed)
        candidate_alerts: List[ActionAlert] = []

        for alert_name, evaluation in result["alerts"].items():
            state, note = update_alert_state(state, evaluation, evaluation.current_close)
            if note == "new_action_alert":
                candidate_alerts.append(evaluation)

        if candidate_alerts:
            chosen = max(candidate_alerts, key=lambda alert: alert.score)
            deactivate_opposite_alert(state, chosen)
            action_signals.append(
                {
                    "timestamp": chosen.candle_timestamp,
                    "alert_type": chosen.alert_type,
                    "direction": chosen.direction,
                    "score": chosen.score,
                    "status": chosen.status,
                }
            )

            if open_trade is None and idx + 1 < len(rows_15m):
                entry_row = rows_15m[idx + 1]
                open_trade = open_trade_from_alert(chosen, entry_row)
                entry_index = idx + 1
            elif open_trade is not None:
                skipped_for_open_trade += 1

        state["last_evaluated_15m"] = candle_15m["timestamp"]

    if open_trade is not None:
        final_candle = rows_15m[-1]
        trades.append(
            close_trade(
                open_trade,
                final_candle["timestamp"],
                final_candle["close"],
                "end_of_data",
            )
        )

    latest_timestamp = rows_15m[-1]["timestamp"] if rows_15m else None
    range_note = None
    if earliest_eval_timestamp is not None and latest_timestamp is not None:
        start = parse_timestamp(earliest_eval_timestamp)
        end = parse_timestamp(latest_timestamp)
        hours = (end - start).total_seconds() / 3600
        if hours < 24:
            range_note = (
                "Backtest window is limited by the shared timeframe overlap. "
                f"Current evaluable range is only about {hours:.2f} hours."
            )

    return {
        "pair": TRADING_PAIR,
        "exit_model": exit_model,
        "same_candle_policy": same_candle_policy,
        "evaluable_15m_candles": evaluable_candle_count,
        "earliest_evaluable_15m": earliest_eval_timestamp,
        "latest_15m": latest_timestamp,
        "range_note": range_note,
        "action_signal_count": len(action_signals),
        "skipped_signals_while_trade_open": skipped_for_open_trade,
        "summary": summarize_trades(trades),
        "action_signals": action_signals,
        "trades": [trade.to_dict() for trade in trades],
    }


def format_output(result: Dict[str, object]) -> str:
    """Format the backtest result for terminal output."""
    summary = result["summary"]
    lines = [
        "BTC Cook Action Alert Backtest",
        f"Pair: {result['pair']}",
        f"Exit model: {result['exit_model']}",
        f"Evaluable 15m candles: {result['evaluable_15m_candles']}",
        f"Action signals found: {result['action_signal_count']}",
        f"Trades taken: {summary['trade_count']}",
        f"Win rate: {summary['win_rate_pct']}%",
        f"Total return: {summary['total_return_pct']}%",
        f"Compounded return: {summary['compounded_return_pct']}%",
        f"Average return: {summary['average_return_pct']}%",
        f"Average R: {summary['average_r_multiple']}",
    ]

    if result["range_note"]:
        lines.extend(["", f"Note: {result['range_note']}"])

    if result["action_signals"]:
        lines.extend(["", "Signals:"])
        for signal in result["action_signals"]:
            lines.append(
                f"- {signal['timestamp']} | {signal['alert_type']} | "
                f"{signal['direction']} | score {signal['score']}"
            )

    if result["trades"]:
        lines.extend(["", "Trades:"])
        for trade in result["trades"]:
            lines.append(
                f"- {trade['signal_timestamp']} -> {trade['exit_timestamp']} | "
                f"{trade['alert_type']} | {trade['return_pct']}% | "
                f"{trade['r_multiple']}R | {trade['exit_reason']}"
            )

    return "\n".join(lines)


def parse_args() -> argparse.Namespace:
    """Parse command-line arguments."""
    parser = argparse.ArgumentParser(
        description="Backtest the BTC action alert engine on local JSON snapshots.",
    )
    parser.add_argument(
        "--data-dir",
        default=DATA_DIR,
        help="Directory containing btc_<timeframe>.json snapshots.",
    )
    parser.add_argument(
        "--exit-model",
        choices=("target1", "target2"),
        default="target1",
        help="Exit trades at target 1 or target 2.",
    )
    parser.add_argument(
        "--same-candle-policy",
        choices=("stop_first", "target_first"),
        default="stop_first",
        help="How to resolve candles that hit both stop and target.",
    )
    parser.add_argument(
        "--json",
        action="store_true",
        help="Print the full backtest result as JSON.",
    )
    return parser.parse_args()


def main() -> int:
    """Entry point."""
    args = parse_args()
    result = backtest(
        Path(args.data_dir),
        exit_model=args.exit_model,
        same_candle_policy=args.same_candle_policy,
    )

    if args.json:
        print(json.dumps(result, indent=2))
    else:
        print(format_output(result))

    return 0


if __name__ == "__main__":
    raise SystemExit(main())
