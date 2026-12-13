from __future__ import annotations

import argparse
import math
from dataclasses import dataclass
from pathlib import Path
from typing import Any

import pandas as pd

from backtests import btc_stoch_rsi_option_pnl_backtest as baseline
from btc_options.stoch_rsi_strategy import calculate_rsi_series


# ============================================================
# PURPOSE
# ============================================================
#
# Compare FOUR EXIT SCENARIOS using the SAME frozen Stoch RSI
# entry signals, option-selection logic, and historical option
# MARK candles.
#
# Entry logic stays unchanged:
#   Stoch RSI 14,14,3,3
#   Oversold / overbought = 20 / 80
#   CALL:
#       Price > VWAP
#       EMA9 > EMA20 > EMA50
#       RSI 50..70
#       previous K < 20
#       previous K <= previous D
#       current K > current D
#   PUT:
#       Price < VWAP
#       EMA9 < EMA20 < EMA50
#       RSI 30..50
#       previous K > 80
#       previous K >= previous D
#       current K < current D
#
# Scenarios:
#   A: +30% target / -15% hard stop + dynamic protection
#   B: +20% target / -10% hard stop + dynamic protection
#   C: +15% target / -10% stop, unchanged control
#   D: no fixed target / -15% hard stop + dynamic protection /
#      opposite Stoch RSI K/D crossover / 60m timeout
#   E: no fixed target / -15% hard stop + dynamic protection only /
#      no Stoch exit / 60m timeout
#
# Profit protection:
#   +10% peak -> breakeven
#   +15% peak -> lock 50% of best open profit
#
# D/E have no +30% TP trigger.
# Once peak profit reaches +30%:
#   5-point version  -> lock 55% of peak profit
#   10-point version -> lock 60% of peak profit
#
# No additional protection tiers are used after that.
#
# Protected stop can only move upward, never backward.
# Because source data is 5-minute OHLC, each protection update
# calculated from a candle HIGH becomes active on the NEXT
# option candle. This avoids assuming unknown intrabar order.
#
# Scenario D reversal:
#   CALL exits when K crosses BELOW D.
#   PUT  exits when K crosses ABOVE D.
#
# The reversal crossover does NOT require 20/80. It is simply
# an opposite K/D momentum crossover on a COMPLETED BTC candle.
#
# This file does NOT modify any existing project file.
# Dataset paths are CLI inputs; strategy rules remain frozen.
# ============================================================


# ============================================================
# PATHS
# ============================================================

PROJECT_ROOT = (
    Path(__file__)
    .resolve()
    .parent
    .parent
)

BTC_5M_PATH = (
    PROJECT_ROOT
    / "data"
    / "btc"
    / "btc_5m.csv"
)

DEFAULT_SIGNALS_PATH = (
    PROJECT_ROOT
    / "backtests"
    / "stoch_rsi_signals.csv"
)

SUMMARY_OUTPUT = (
    PROJECT_ROOT
    / "backtests"
    / "stoch_rsi_fixed_comparison_cli_summary.csv"
)

TRADES_OUTPUT = (
    PROJECT_ROOT
    / "backtests"
    / "stoch_rsi_fixed_comparison_cli_trades.csv"
)

SKIPS_OUTPUT = (
    PROJECT_ROOT
    / "backtests"
    / "stoch_rsi_fixed_comparison_cli_skips.csv"
)

RANKED_OUTPUT = (
    PROJECT_ROOT
    / "backtests"
    / "stoch_rsi_fixed_comparison_cli_ranking.csv"
)



# ============================================================
# SETTINGS
# ============================================================

BAR_MINUTES = 5
CSV_TIMESTAMP_IS_OPEN = True

MAX_HOLD_MINUTES = baseline.MAX_HOLD_MINUTES
CONTRACT_QUANTITY = baseline.CONTRACT_QUANTITY
ONE_POSITION_AT_A_TIME = baseline.ONE_POSITION_AT_A_TIME

INTRABAR_COLLISION_POLICY = "STOP_FIRST"

# Historical option candles are MARK-price OHLC.
# Keep fees OFF to isolate exit-rule behavior.
APPLY_FEES = False

# Profit protection is deliberately deterministic.
#
# Base protection:
#   +10% peak -> stop moves to breakeven.
#   +15% peak -> lock 50% of the highest observed open profit.
#
# Dynamic protection for large runners:
#   +50% peak  -> lock 60% of highest open profit.
#   +100% peak -> lock 75% of highest open profit.
#   +200% peak -> lock 100% of highest open profit.
#
# The lock percentage is a FRACTION OF THE HIGHEST OPEN PROFIT,
# not a percentage of the option premium itself.
#
# Examples:
#   Highest open return +50%  -> protect about +30%
#   Highest open return +100% -> protect about +75%
#   Highest open return +200% -> protect about +200%
#
# The 60% / 75% / 100% lock fractions represent increases of
# +10 / +15 / +25 percentage points after the prior tier.
#
# IMPORTANT:
# The updated protected stop becomes active only from the NEXT
# 5-minute option candle. This avoids assuming the unknown
# intrabar order of HIGH and LOW inside one OHLC candle.
PROFIT_PROTECTION_ACTIVATE_PCT = 10.0
PROFIT_TRAIL_START_PCT = 15.0

BASE_PROFIT_LOCK_FRACTION = 0.50

# Fixed benchmark protection rules used for every future comparison:
#
# Base protection (all A/D/E):
#   +10% peak -> stop moves to breakeven.
#   +15% peak -> lock 50% of highest observed open profit.
#
# A:
#   fixed +30% take-profit target.
#
# D/E:
#   NO fixed +30% take-profit.
#   after +30% peak, lock the scenario-specific percentage of
#   highest observed open profit:
#
#       80% = less aggressive
#       90% = aggressive
#       95% = very aggressive
#
# D additionally exits on the first opposite Stoch RSI K/D
# crossover on a completed BTC 5-minute candle.
#
# E has no Stoch reversal exit.
#
# All protection updates become active from the NEXT 5-minute
# option candle to avoid assuming unknown intrabar sequencing.
POST_30_PROFIT_THRESHOLD_PCT = 30.0


def profit_lock_fraction(
    highest_return_pct: float,
    post30_lock_fraction: float,
) -> float:
    """
    Before +30% peak:
        lock 50% of highest open profit.

    At/after +30% peak:
        lock the scenario-specific 80%, 90%, or 95%.
    """
    if (
        highest_return_pct
        >= POST_30_PROFIT_THRESHOLD_PCT
    ):
        return min(
            max(
                post30_lock_fraction,
                BASE_PROFIT_LOCK_FRACTION,
            ),
            1.0,
        )

    return BASE_PROFIT_LOCK_FRACTION



# ============================================================
# SCENARIOS
# ============================================================

@dataclass(frozen=True)
class Scenario:
    key: str
    label: str
    target_pct: float | None
    stop_pct: float
    stoch_reversal_exit: bool
    profit_protection: bool
    post30_lock_fraction: float = 0.90


SCENARIOS = (
    # Fixed control.
    Scenario(
        key="A_30TP_15SL_PROTECTED_CONTROL",
        label="A | 30% TP / 15% SL + base profit protection",
        target_pct=30.0,
        stop_pct=15.0,
        stoch_reversal_exit=False,
        profit_protection=True,
        post30_lock_fraction=0.90,
    ),

    # Less aggressive = 80% lock after +30% peak.
    Scenario(
        key="D80_STOCH_15SL_POST30",
        label="D80 | Stoch exit / 15% SL / no TP / 80% protection after 30%",
        target_pct=None,
        stop_pct=15.0,
        stoch_reversal_exit=True,
        profit_protection=True,
        post30_lock_fraction=0.80,
    ),
    Scenario(
        key="E80_RUNNER_15SL_POST30",
        label="E80 | No TP / no Stoch exit / 15% SL / 80% protection after 30%",
        target_pct=None,
        stop_pct=15.0,
        stoch_reversal_exit=False,
        profit_protection=True,
        post30_lock_fraction=0.80,
    ),

    # 90% lock after +30% peak.
    Scenario(
        key="D90_STOCH_15SL_POST30",
        label="D90 | Stoch exit / 15% SL / no TP / 90% protection after 30%",
        target_pct=None,
        stop_pct=15.0,
        stoch_reversal_exit=True,
        profit_protection=True,
        post30_lock_fraction=0.90,
    ),
    Scenario(
        key="E90_RUNNER_15SL_POST30",
        label="E90 | No TP / no Stoch exit / 15% SL / 90% protection after 30%",
        target_pct=None,
        stop_pct=15.0,
        stoch_reversal_exit=False,
        profit_protection=True,
        post30_lock_fraction=0.90,
    ),

    # 95% lock after +30% peak.
    Scenario(
        key="D95_STOCH_15SL_POST30",
        label="D95 | Stoch exit / 15% SL / no TP / 95% protection after 30%",
        target_pct=None,
        stop_pct=15.0,
        stoch_reversal_exit=True,
        profit_protection=True,
        post30_lock_fraction=0.95,
    ),
    Scenario(
        key="E95_RUNNER_15SL_POST30",
        label="E95 | No TP / no Stoch exit / 15% SL / 95% protection after 30%",
        target_pct=None,
        stop_pct=15.0,
        stoch_reversal_exit=False,
        profit_protection=True,
        post30_lock_fraction=0.95,
    ),
)


# ============================================================
# MODELS
# ============================================================

@dataclass(frozen=True)
class ExitResult:
    exit_time: pd.Timestamp
    exit_price: float
    exit_reason: str
    reversal_time: pd.Timestamp | None = None
    protection_activated: bool = False
    final_protected_stop: float | None = None
    highest_price_seen: float | None = None


# ============================================================
# CLI / DATASET HELPERS
# ============================================================

def resolve_project_path(
    raw_path: str,
) -> Path:
    path = Path(
        raw_path
    )

    if path.is_absolute():
        return path

    return (
        PROJECT_ROOT
        / path
    ).resolve()


def sanitize_tag(
    tag: str,
) -> str:
    cleaned = "".join(
        character
        if (
            character.isalnum()
            or character in {
                "-",
                "_",
            }
        )
        else "_"
        for character in tag.strip()
    )

    return (
        cleaned
        or "dataset"
    )


def load_signals_from_path(
    path: Path,
) -> pd.DataFrame:
    if not path.exists():
        raise FileNotFoundError(
            "\nSignal CSV not found:\n"
            f"{path}\n"
        )

    frame = pd.read_csv(
        path
    )

    required = {
        "timestamp",
        "signal",
        "price",
    }

    missing = (
        required
        - set(
            frame.columns
        )
    )

    if missing:
        raise ValueError(
            "Signal CSV missing required columns: "
            + ", ".join(
                sorted(
                    missing
                )
            )
        )

    frame = (
        frame.copy()
        .reset_index(
            drop=True
        )
    )

    # Validate timestamps now, while preserving the original column
    # representation expected by the frozen runner.
    parsed = pd.to_datetime(
        frame[
            "timestamp"
        ],
        utc=True,
        errors="coerce",
    )

    if parsed.isna().any():
        bad_rows = int(
            parsed.isna().sum()
        )
        raise ValueError(
            f"Signal CSV contains {bad_rows} invalid timestamp(s)."
        )

    frame[
        "_parsed_timestamp"
    ] = parsed

    frame = (
        frame
        .sort_values(
            "_parsed_timestamp"
        )
        .drop(
            columns=[
                "_parsed_timestamp",
            ]
        )
        .reset_index(
            drop=True
        )
    )

    return frame


def configure_dataset_outputs(
    *,
    tag: str,
) -> None:
    global SUMMARY_OUTPUT
    global TRADES_OUTPUT
    global SKIPS_OUTPUT
    global RANKED_OUTPUT

    safe_tag = sanitize_tag(
        tag
    )

    output_root = (
        PROJECT_ROOT
        / "backtests"
    )

    prefix = (
        f"stoch_rsi_fixed_comparison_v2_"
        f"{safe_tag}"
    )

    SUMMARY_OUTPUT = (
        output_root
        / f"{prefix}_summary.csv"
    )

    TRADES_OUTPUT = (
        output_root
        / f"{prefix}_trades.csv"
    )

    SKIPS_OUTPUT = (
        output_root
        / f"{prefix}_skips.csv"
    )

    RANKED_OUTPUT = (
        output_root
        / f"{prefix}_ranking.csv"
    )


def parse_args() -> argparse.Namespace:
    parser = argparse.ArgumentParser(
        description=(
            "Run the frozen BTC Stoch RSI exit benchmark "
            "A/D80/E80/D90/E90/D95/E95 against a chosen dataset."
        )
    )

    parser.add_argument(
        "--signals",
        default=str(
            DEFAULT_SIGNALS_PATH
        ),
        help=(
            "Signal CSV path. Required columns: "
            "timestamp, signal, price."
        ),
    )

    parser.add_argument(
        "--btc",
        default=str(
            BTC_5M_PATH
        ),
        help=(
            "BTC 5-minute OHLCV CSV path."
        ),
    )

    parser.add_argument(
        "--tag",
        default="current",
        help=(
            "Dataset label used only for output filenames, "
            "for example 2026-07 or 2026-08."
        ),
    )

    return parser.parse_args()



# ============================================================
# BTC DATA
# ============================================================

def load_btc_5m() -> pd.DataFrame:
    if not BTC_5M_PATH.exists():
        raise FileNotFoundError(
            "\nBTC 5-minute CSV not found:\n"
            f"{BTC_5M_PATH}\n"
        )

    df = pd.read_csv(
        BTC_5M_PATH
    )

    df.columns = [
        str(column).strip().lower()
        for column in df.columns
    ]

    timestamp_column = None

    for candidate in (
        "timestamp",
        "time",
        "datetime",
        "date",
    ):
        if candidate in df.columns:
            timestamp_column = candidate
            break

    if timestamp_column is None:
        raise ValueError(
            "BTC CSV must contain one timestamp column: "
            "timestamp, time, datetime, or date"
        )

    required = {
        "close",
    }

    missing = (
        required
        - set(df.columns)
    )

    if missing:
        raise ValueError(
            "BTC CSV missing columns: "
            f"{sorted(missing)}"
        )

    timestamps = pd.to_datetime(
        df[timestamp_column],
        utc=True,
        errors="raise",
    )

    # Delta source timestamps are treated as candle OPEN times
    # by the existing Stoch RSI backtest. Signals become known
    # only when the 5-minute candle closes.
    if CSV_TIMESTAMP_IS_OPEN:
        completed_times = (
            timestamps
            + pd.Timedelta(
                minutes=BAR_MINUTES
            )
        )
    else:
        completed_times = timestamps

    result = pd.DataFrame(
        {
            "timestamp": completed_times,
            "close": pd.to_numeric(
                df["close"],
                errors="raise",
            ),
        }
    )

    result = (
        result
        .sort_values("timestamp")
        .drop_duplicates(
            subset=["timestamp"],
            keep="last",
        )
        .reset_index(drop=True)
    )

    if len(result) < 60:
        raise ValueError(
            "BTC dataset is too short for Stoch RSI"
        )

    return result


# ============================================================
# STOCH RSI SERIES
# ============================================================

def build_stoch_series(
    btc: pd.DataFrame,
) -> pd.DataFrame:
    """
    Build 14,14,3,3 Stoch RSI aligned to COMPLETED BTC candles.

    Uses the same Wilder RSI implementation as
    btc_options.stoch_rsi_strategy.
    """

    closes = (
        btc["close"]
        .astype(float)
        .tolist()
    )

    rsi_period = 14
    stoch_period = 14
    k_smoothing = 3
    d_smoothing = 3

    rsi_values = calculate_rsi_series(
        closes,
        period=rsi_period,
    )

    # Align the first RSI result to close index 14.
    rsi = pd.Series(
        [math.nan] * len(closes),
        dtype=float,
    )

    for offset, value in enumerate(
        rsi_values
    ):
        close_index = (
            rsi_period
            + offset
        )
        rsi.iloc[
            close_index
        ] = float(value)

    raw = pd.Series(
        [math.nan] * len(closes),
        dtype=float,
    )

    for i in range(
        rsi_period
        + stoch_period
        - 1,
        len(closes),
    ):
        window = rsi.iloc[
            i - stoch_period + 1:
            i + 1
        ]

        if window.isna().any():
            continue

        lowest = float(
            window.min()
        )
        highest = float(
            window.max()
        )
        current_rsi = float(
            rsi.iloc[i]
        )

        if highest == lowest:
            raw.iloc[i] = 50.0
        else:
            raw.iloc[i] = (
                (
                    current_rsi
                    - lowest
                )
                / (
                    highest
                    - lowest
                )
                * 100.0
            )

    k = raw.rolling(
        window=k_smoothing,
        min_periods=k_smoothing,
    ).mean()

    d = k.rolling(
        window=d_smoothing,
        min_periods=d_smoothing,
    ).mean()

    result = btc.copy()

    result["stoch_k"] = k
    result["stoch_d"] = d

    result["previous_k"] = (
        result["stoch_k"].shift(1)
    )
    result["previous_d"] = (
        result["stoch_d"].shift(1)
    )

    result["cross_up"] = (
        (
            result["previous_k"]
            <= result["previous_d"]
        )
        & (
            result["stoch_k"]
            > result["stoch_d"]
        )
    )

    result["cross_down"] = (
        (
            result["previous_k"]
            >= result["previous_d"]
        )
        & (
            result["stoch_k"]
            < result["stoch_d"]
        )
    )

    result = result[
        result["stoch_k"].notna()
        & result["stoch_d"].notna()
        & result["previous_k"].notna()
        & result["previous_d"].notna()
    ].reset_index(
        drop=True
    )

    return result


def find_opposite_cross(
    *,
    stoch: pd.DataFrame,
    signal: str,
    signal_time: pd.Timestamp,
    entry_time: pd.Timestamp,
    timeout: pd.Timestamp,
) -> pd.Timestamp | None:
    """
    Find the first COMPLETED BTC candle after the original entry
    signal which produces the opposite K/D crossover.

    CALL -> cross_down
    PUT  -> cross_up

    A crossover at the delayed option entry time is allowed if
    it occurred after the original signal. In that rare case the
    reversal scenario exits immediately at the option entry open.
    """

    if signal == "CALL":
        mask = stoch[
            "cross_down"
        ]
    elif signal == "PUT":
        mask = stoch[
            "cross_up"
        ]
    else:
        raise ValueError(
            f"Unsupported signal: {signal}"
        )

    candidates = stoch[
        mask
        & (
            stoch["timestamp"]
            > signal_time
        )
        & (
            stoch["timestamp"]
            >= entry_time
        )
        & (
            stoch["timestamp"]
            <= timeout
        )
    ]

    if candidates.empty:
        return None

    return baseline.utc_timestamp(
        candidates.iloc[0][
            "timestamp"
        ]
    )


# ============================================================
# PARAMETERIZED EXIT ENGINE
# ============================================================

def evaluate_exit(
    *,
    scenario: Scenario,
    signal: str,
    signal_time: pd.Timestamp,
    candles: pd.DataFrame,
    entry_index: int,
    entry_time: pd.Timestamp,
    entry_price: float,
    stoch: pd.DataFrame,
) -> ExitResult | None:
    target_price = (
        entry_price
        * (
            1.0
            + scenario.target_pct / 100.0
        )
        if scenario.target_pct
        is not None
        else None
    )

    hard_stop_price = (
        entry_price
        * (
            1.0
            - scenario.stop_pct / 100.0
        )
    )

    # This is the stop actually active for the CURRENT option
    # candle. Profit-protection changes are calculated only after
    # that candle completes and therefore take effect next bar.
    effective_stop = hard_stop_price

    highest_price_seen = entry_price
    protection_activated = False

    timeout = (
        entry_time
        + pd.Timedelta(
            minutes=MAX_HOLD_MINUTES
        )
    )

    reversal_time = None

    if scenario.stoch_reversal_exit:
        reversal_time = (
            find_opposite_cross(
                stoch=stoch,
                signal=signal,
                signal_time=signal_time,
                entry_time=entry_time,
                timeout=timeout,
            )
        )

        if (
            reversal_time is not None
            and reversal_time
            <= entry_time
        ):
            return ExitResult(
                exit_time=entry_time,
                exit_price=entry_price,
                exit_reason=(
                    "STOCH_REVERSAL_AT_ENTRY"
                ),
                reversal_time=reversal_time,
                protection_activated=False,
                final_protected_stop=effective_stop,
                highest_price_seen=highest_price_seen,
            )

    for i in range(
        entry_index,
        len(candles),
    ):
        row = candles.iloc[i]

        candle_time = (
            baseline.utc_timestamp(
                row["timestamp"]
            )
        )

        if candle_time >= timeout:
            break

        open_price = float(
            row["open"]
        )
        high_price = float(
            row["high"]
        )
        low_price = float(
            row["low"]
        )

        protected_now = (
            scenario.profit_protection
            and protection_activated
            and effective_stop
            >= entry_price
        )

        # ----------------------------------------------------
        # OPEN / GAP EVENTS
        # ----------------------------------------------------
        if i > entry_index:
            if (
                open_price
                <= effective_stop
            ):
                return ExitResult(
                    exit_time=candle_time,
                    exit_price=open_price,
                    exit_reason=(
                        "PROFIT_PROTECTION_GAP"
                        if protected_now
                        else "STOP_GAP"
                    ),
                    reversal_time=reversal_time,
                    protection_activated=(
                        protection_activated
                    ),
                    final_protected_stop=(
                        effective_stop
                    ),
                    highest_price_seen=(
                        highest_price_seen
                    ),
                )

            if (
                target_price
                is not None
                and open_price
                >= target_price
            ):
                return ExitResult(
                    exit_time=candle_time,
                    exit_price=open_price,
                    exit_reason="TARGET_GAP",
                    reversal_time=reversal_time,
                    protection_activated=(
                        protection_activated
                    ),
                    final_protected_stop=(
                        effective_stop
                    ),
                    highest_price_seen=(
                        highest_price_seen
                    ),
                )

            # Opposite Stoch crossover is known when the BTC
            # 5-minute candle closes, aligned with this option
            # candle open.
            if (
                reversal_time
                is not None
                and candle_time
                >= reversal_time
            ):
                return ExitResult(
                    exit_time=candle_time,
                    exit_price=open_price,
                    exit_reason="STOCH_REVERSAL",
                    reversal_time=reversal_time,
                    protection_activated=(
                        protection_activated
                    ),
                    final_protected_stop=(
                        effective_stop
                    ),
                    highest_price_seen=(
                        highest_price_seen
                    ),
                )

        # ----------------------------------------------------
        # INTRABAR EVENTS USING THE STOP THAT WAS ALREADY
        # ACTIVE AT THIS CANDLE'S OPEN.
        # ----------------------------------------------------
        hit_stop = (
            low_price
            <= effective_stop
        )

        hit_target = (
            target_price
            is not None
            and high_price
            >= target_price
        )

        if (
            hit_stop
            and hit_target
        ):
            if (
                INTRABAR_COLLISION_POLICY
                == "STOP_FIRST"
            ):
                return ExitResult(
                    exit_time=candle_time,
                    exit_price=effective_stop,
                    exit_reason=(
                        "PROFIT_PROTECTION"
                        if protected_now
                        else "BOTH_HIT_STOP_FIRST"
                    ),
                    reversal_time=reversal_time,
                    protection_activated=(
                        protection_activated
                    ),
                    final_protected_stop=(
                        effective_stop
                    ),
                    highest_price_seen=(
                        highest_price_seen
                    ),
                )

            assert target_price is not None

            return ExitResult(
                exit_time=candle_time,
                exit_price=target_price,
                exit_reason=(
                    "BOTH_HIT_TARGET_FIRST"
                ),
                reversal_time=reversal_time,
                protection_activated=(
                    protection_activated
                ),
                final_protected_stop=(
                    effective_stop
                ),
                highest_price_seen=(
                    highest_price_seen
                ),
            )

        if hit_stop:
            return ExitResult(
                exit_time=candle_time,
                exit_price=effective_stop,
                exit_reason=(
                    "PROFIT_PROTECTION"
                    if protected_now
                    else "STOP"
                ),
                reversal_time=reversal_time,
                protection_activated=(
                    protection_activated
                ),
                final_protected_stop=(
                    effective_stop
                ),
                highest_price_seen=(
                    highest_price_seen
                ),
            )

        if hit_target:
            assert (
                target_price
                is not None
            )

            return ExitResult(
                exit_time=candle_time,
                exit_price=target_price,
                exit_reason="TARGET",
                reversal_time=reversal_time,
                protection_activated=(
                    protection_activated
                ),
                final_protected_stop=(
                    effective_stop
                ),
                highest_price_seen=(
                    highest_price_seen
                ),
            )

        # ----------------------------------------------------
        # PROFIT PROTECTION UPDATE
        #
        # We use the completed candle's HIGH only after all exits
        # for this candle have been evaluated. The new stop is
        # therefore active starting from the NEXT option candle.
        # This avoids look-ahead/intrabar-path assumptions.
        # ----------------------------------------------------
        if scenario.profit_protection:
            highest_price_seen = max(
                highest_price_seen,
                high_price,
            )

            highest_return_pct = (
                (
                    highest_price_seen
                    - entry_price
                )
                / entry_price
                * 100.0
            )

            candidate_stop = (
                effective_stop
            )

            # Stage 1: protect capital.
            if (
                highest_return_pct
                >= PROFIT_PROTECTION_ACTIVATE_PCT
            ):
                protection_activated = True
                candidate_stop = max(
                    candidate_stop,
                    entry_price,
                )

            # Stage 2+: dynamically lock more of the best
            # open profit as the runner becomes larger.
            #
            # 15%+  -> 50% of peak profit
            # 50%+  -> 60%
            # 100%+ -> 75%
            # 200%+ -> 100%
            if (
                highest_return_pct
                >= PROFIT_TRAIL_START_PCT
            ):
                active_lock_fraction = (
                    profit_lock_fraction(
                        highest_return_pct,
                        scenario.post30_lock_fraction,
                    )
                )

                locked_stop = (
                    entry_price
                    + active_lock_fraction
                    * (
                        highest_price_seen
                        - entry_price
                    )
                )

                candidate_stop = max(
                    candidate_stop,
                    locked_stop,
                )

            # Never loosen the stop.
            effective_stop = max(
                effective_stop,
                candidate_stop,
            )

    timeout_candidates = candles[
        (
            candles["timestamp"]
            >= entry_time
        )
        & (
            candles["timestamp"]
            < timeout
        )
    ]

    if timeout_candidates.empty:
        return None

    last = (
        timeout_candidates
        .iloc[-1]
    )

    return ExitResult(
        exit_time=timeout,
        exit_price=float(
            last["close"]
        ),
        exit_reason="TIMEOUT",
        reversal_time=reversal_time,
        protection_activated=(
            protection_activated
        ),
        final_protected_stop=(
            effective_stop
        ),
        highest_price_seen=(
            highest_price_seen
        ),
    )


# ============================================================
# ONE SCENARIO
# ============================================================

def run_scenario(
    *,
    scenario: Scenario,
    signals: pd.DataFrame,
    contracts: list[Any],
    stoch: pd.DataFrame,
) -> tuple[
    pd.DataFrame,
    pd.DataFrame,
]:
    trade_rows: list[
        dict[str, Any]
    ] = []

    skip_rows: list[
        dict[str, Any]
    ] = []

    position_block_until: (
        pd.Timestamp | None
    ) = None

    for _, signal_row in (
        signals.iterrows()
    ):
        signal_time = (
            baseline.utc_timestamp(
                signal_row[
                    "timestamp"
                ]
            )
        )

        signal = str(
            signal_row["signal"]
        )

        btc_price = float(
            signal_row["price"]
        )

        if (
            ONE_POSITION_AT_A_TIME
            and position_block_until
            is not None
            and signal_time
            < position_block_until
        ):
            skip_rows.append(
                {
                    "scenario": (
                        scenario.key
                    ),
                    "signal_time": (
                        signal_time
                    ),
                    "signal": signal,
                    "btc_price": (
                        btc_price
                    ),
                    "reason": (
                        "POSITION_ALREADY_OPEN"
                    ),
                }
            )
            continue

        selection = (
            baseline
            .select_contract_and_entry(
                contracts=contracts,
                signal=signal,
                signal_time=signal_time,
                btc_price=btc_price,
            )
        )

        if selection is None:
            skip_rows.append(
                {
                    "scenario": (
                        scenario.key
                    ),
                    "signal_time": (
                        signal_time
                    ),
                    "signal": signal,
                    "btc_price": (
                        btc_price
                    ),
                    "reason": (
                        "NO_ELIGIBLE_CONTRACT_WITH_ENTRY_CANDLE"
                    ),
                }
            )
            continue

        (
            contract,
            option_candles,
            entry_row,
        ) = selection

        entry_time = (
            baseline.utc_timestamp(
                entry_row[
                    "timestamp"
                ]
            )
        )

        entry_price = float(
            entry_row["open"]
        )

        if entry_price <= 0:
            skip_rows.append(
                {
                    "scenario": (
                        scenario.key
                    ),
                    "signal_time": (
                        signal_time
                    ),
                    "signal": signal,
                    "btc_price": (
                        btc_price
                    ),
                    "reason": (
                        "INVALID_ENTRY_PRICE"
                    ),
                    "symbol": (
                        contract.symbol
                    ),
                }
            )
            continue

        entry_matches = (
            option_candles.index[
                option_candles[
                    "timestamp"
                ]
                == entry_row[
                    "timestamp"
                ]
            ]
        )

        if len(
            entry_matches
        ) == 0:
            skip_rows.append(
                {
                    "scenario": (
                        scenario.key
                    ),
                    "signal_time": (
                        signal_time
                    ),
                    "signal": signal,
                    "btc_price": (
                        btc_price
                    ),
                    "reason": (
                        "ENTRY_INDEX_NOT_FOUND"
                    ),
                    "symbol": (
                        contract.symbol
                    ),
                }
            )
            continue

        entry_index = int(
            entry_matches[0]
        )

        exit_result = (
            evaluate_exit(
                scenario=scenario,
                signal=signal,
                signal_time=signal_time,
                candles=option_candles,
                entry_index=entry_index,
                entry_time=entry_time,
                entry_price=entry_price,
                stoch=stoch,
            )
        )

        if exit_result is None:
            skip_rows.append(
                {
                    "scenario": (
                        scenario.key
                    ),
                    "signal_time": (
                        signal_time
                    ),
                    "signal": signal,
                    "btc_price": (
                        btc_price
                    ),
                    "reason": (
                        "INSUFFICIENT_EXIT_DATA"
                    ),
                    "symbol": (
                        contract.symbol
                    ),
                }
            )
            continue

        exit_price = float(
            exit_result.exit_price
        )

        premium_change = (
            exit_price
            - entry_price
        )

        return_pct = (
            premium_change
            / entry_price
            * 100.0
        )

        premium_paid_usd = (
            entry_price
            * contract.contract_value
            * CONTRACT_QUANTITY
        )

        gross_pnl_usd = (
            premium_change
            * contract.contract_value
            * CONTRACT_QUANTITY
        )

        fees_usd = 0.0

        net_pnl_usd = (
            gross_pnl_usd
            - fees_usd
        )

        holding_minutes = (
            exit_result.exit_time
            - entry_time
        ).total_seconds() / 60.0

        outcome = (
            "WIN"
            if net_pnl_usd > 0
            else (
                "LOSS"
                if net_pnl_usd < 0
                else "BREAKEVEN"
            )
        )

        trade_rows.append(
            {
                "scenario": (
                    scenario.key
                ),
                "scenario_label": (
                    scenario.label
                ),

                "signal_time": (
                    signal_time
                ),
                "signal": signal,
                "btc_price": (
                    btc_price
                ),

                "symbol": (
                    contract.symbol
                ),
                "strike": (
                    contract.strike
                ),
                "expiry": (
                    contract.settlement_time
                ),

                "entry_time": (
                    entry_time
                ),
                "entry_price": (
                    entry_price
                ),

                "target_pct": (
                    scenario.target_pct
                ),
                "stop_pct": (
                    scenario.stop_pct
                ),

                "target_price": (
                    entry_price
                    * (
                        1.0
                        + (
                            scenario.target_pct
                            or 0.0
                        )
                        / 100.0
                    )
                    if scenario.target_pct
                    is not None
                    else None
                ),

                "stop_price": (
                    entry_price
                    * (
                        1.0
                        - scenario.stop_pct
                        / 100.0
                    )
                ),

                "stoch_reversal_time": (
                    exit_result.reversal_time
                ),

                "profit_protection_enabled": (
                    scenario.profit_protection
                ),
                "profit_protection_activated": (
                    exit_result.protection_activated
                ),
                "final_protected_stop": (
                    exit_result.final_protected_stop
                ),
                "highest_price_seen": (
                    exit_result.highest_price_seen
                ),

                "exit_time": (
                    exit_result.exit_time
                ),
                "exit_price": (
                    exit_price
                ),
                "exit_reason": (
                    exit_result.exit_reason
                ),

                "holding_minutes": (
                    holding_minutes
                ),

                "premium_change_points": (
                    premium_change
                ),
                "return_pct": (
                    return_pct
                ),

                "contract_value": (
                    contract.contract_value
                ),
                "quantity": (
                    CONTRACT_QUANTITY
                ),

                "premium_paid_usd": (
                    premium_paid_usd
                ),
                "gross_pnl_usd": (
                    gross_pnl_usd
                ),
                "fees_usd": (
                    fees_usd
                ),
                "net_pnl_usd": (
                    net_pnl_usd
                ),

                "outcome": (
                    outcome
                ),
            }
        )

        if ONE_POSITION_AT_A_TIME:
            position_block_until = (
                exit_result.exit_time
            )

    return (
        pd.DataFrame(
            trade_rows
        ),
        pd.DataFrame(
            skip_rows
        ),
    )


# ============================================================
# SUMMARY
# ============================================================

def summarize_scenario(
    *,
    scenario: Scenario,
    signals: pd.DataFrame,
    trades: pd.DataFrame,
    skips: pd.DataFrame,
) -> dict[str, Any]:
    if trades.empty:
        return {
            "scenario": scenario.key,
            "label": scenario.label,
            "target_pct": scenario.target_pct,
            "stop_pct": scenario.stop_pct,
            "stoch_reversal_exit": scenario.stoch_reversal_exit,
            "post30_lock_pct": (
                scenario.post30_lock_fraction
                * 100.0
            ),
            "profit_protection": scenario.profit_protection,
            "signals": len(signals),
            "trades": 0,
            "skips": len(skips),
            "wins": 0,
            "losses": 0,
            "breakeven": 0,
            "win_rate_pct": 0.0,
            "net_pnl_usd": 0.0,
            "profit_factor": 0.0,
            "max_drawdown_usd": 0.0,
            "average_return_pct": 0.0,
            "average_win_usd": 0.0,
            "average_loss_usd": 0.0,
            "call_trades": 0,
            "call_win_rate_pct": 0.0,
            "call_net_pnl_usd": 0.0,
            "put_trades": 0,
            "put_win_rate_pct": 0.0,
            "put_net_pnl_usd": 0.0,
            "target_exits": 0,
            "stop_exits": 0,
            "protection_exits": 0,
            "stoch_exits": 0,
            "timeout_exits": 0,
            "protection_activated_trades": 0,
        }

    wins = trades[
        trades[
            "net_pnl_usd"
        ] > 0
    ]

    losses = trades[
        trades[
            "net_pnl_usd"
        ] < 0
    ]

    breakeven = trades[
        trades[
            "net_pnl_usd"
        ] == 0
    ]

    calls = trades[
        trades[
            "signal"
        ] == "CALL"
    ]

    puts = trades[
        trades[
            "signal"
        ] == "PUT"
    ]

    def side_win_rate(
        frame: pd.DataFrame,
    ) -> float:
        if frame.empty:
            return 0.0

        return (
            (
                frame[
                    "net_pnl_usd"
                ] > 0
            ).sum()
            / len(frame)
            * 100.0
        )

    def side_pnl(
        frame: pd.DataFrame,
    ) -> float:
        if frame.empty:
            return 0.0

        return float(
            frame[
                "net_pnl_usd"
            ].sum()
        )

    exits = (
        trades[
            "exit_reason"
        ]
        .value_counts()
    )

    return {
        "scenario": (
            scenario.key
        ),
        "label": (
            scenario.label
        ),
        "target_pct": (
            scenario.target_pct
        ),
        "stop_pct": (
            scenario.stop_pct
        ),
        "stoch_reversal_exit": (
            scenario.stoch_reversal_exit
        ),
        "post30_lock_pct": (
            scenario.post30_lock_fraction
            * 100.0
        ),
        "profit_protection": (
            scenario.profit_protection
        ),

        "signals": (
            len(signals)
        ),
        "trades": (
            len(trades)
        ),
        "skips": (
            len(skips)
        ),

        "wins": (
            len(wins)
        ),
        "losses": (
            len(losses)
        ),
        "breakeven": (
            len(breakeven)
        ),

        "win_rate_pct": (
            len(wins)
            / len(trades)
            * 100.0
        ),

        "net_pnl_usd": float(
            trades[
                "net_pnl_usd"
            ].sum()
        ),

        "profit_factor": (
            baseline.profit_factor(
                trades[
                    "net_pnl_usd"
                ]
            )
        ),

        "max_drawdown_usd": (
            baseline.max_drawdown(
                trades[
                    "net_pnl_usd"
                ]
            )
        ),

        "average_return_pct": float(
            trades[
                "return_pct"
            ].mean()
        ),

        "average_win_usd": (
            float(
                wins[
                    "net_pnl_usd"
                ].mean()
            )
            if not wins.empty
            else 0.0
        ),

        "average_loss_usd": (
            float(
                losses[
                    "net_pnl_usd"
                ].mean()
            )
            if not losses.empty
            else 0.0
        ),

        "average_holding_minutes": (
            float(
                trades[
                    "holding_minutes"
                ].mean()
            )
        ),

        "call_trades": (
            len(calls)
        ),
        "call_win_rate_pct": (
            side_win_rate(
                calls
            )
        ),
        "call_net_pnl_usd": (
            side_pnl(
                calls
            )
        ),

        "put_trades": (
            len(puts)
        ),
        "put_win_rate_pct": (
            side_win_rate(
                puts
            )
        ),
        "put_net_pnl_usd": (
            side_pnl(
                puts
            )
        ),

        "target_exits": int(
            exits.get(
                "TARGET",
                0,
            )
            + exits.get(
                "TARGET_GAP",
                0,
            )
        ),

        "stop_exits": int(
            exits.get(
                "STOP",
                0,
            )
            + exits.get(
                "STOP_GAP",
                0,
            )
            + exits.get(
                "BOTH_HIT_STOP_FIRST",
                0,
            )
        ),

        "stoch_reversal_exits": int(
            exits.get(
                "STOCH_REVERSAL",
                0,
            )
            + exits.get(
                "STOCH_REVERSAL_AT_ENTRY",
                0,
            )
        ),

        "profit_protection_exits": int(
            exits.get(
                "PROFIT_PROTECTION",
                0,
            )
            + exits.get(
                "PROFIT_PROTECTION_GAP",
                0,
            )
        ),

        "protection_activated_trades": int(
            trades[
                "profit_protection_activated"
            ].fillna(False).sum()
        ),

        "timeout_exits": int(
            exits.get(
                "TIMEOUT",
                0,
            )
        ),
    }


# ============================================================
# DISPLAY
# ============================================================

def print_summary(
    summary: pd.DataFrame,
) -> None:
    print()
    print("=" * 112)
    print("BTC STOCH RSI - FIXED EXIT COMPARISON SET")
    print("=" * 112)
    print(
        "Entries are FROZEN: Stoch RSI 14,14,3,3 | zones 20/80 | "
        "same signals | same nearest-expiry ATM selection"
    )
    print(
        "Price model: MARK OHLC (LOW FIDELITY) | fees OFF | "
        "one position at a time | timeout 60m"
    )
    print(
        "Base protection (same as 30/15): +10% -> BE | +15% -> lock 50% of peak profit"
    )
    print(
        "Fixed comparison set: A, D80, E80, D90, E90, D95, E95"
    )
    print(
        "D/E after +30% peak: protect 80%, 90%, or 95% "
        "of highest observed open profit"
    )
    print(
        "Protection updates become active on the NEXT option bar"
    )
    print("=" * 112)

    for _, row in (
        summary.iterrows()
    ):
        pf = float(
            row.get(
                "profit_factor",
                0.0,
            )
            or 0.0
        )

        print()
        print(
            f"{row['scenario']}  |  "
            f"{row['label']}"
        )
        print("-" * 112)
        print(
            f"Trades {int(row.get('trades', 0)):>4} | "
            f"Skipped {int(row.get('skips', 0)):>3} | "
            f"Wins {int(row.get('wins', 0)):>3} | "
            f"Losses {int(row.get('losses', 0)):>3} | "
            f"Win rate {float(row.get('win_rate_pct', 0.0)):>6.2f}%"
        )
        print(
            f"Net P&L ${float(row.get('net_pnl_usd', 0.0)):>9.4f} | "
            f"PF {pf:>6.3f} | "
            f"Avg return {float(row.get('average_return_pct', 0.0)):>7.2f}% | "
            f"Max DD ${float(row.get('max_drawdown_usd', 0.0)):>8.4f}"
        )
        print(
            f"CALL {int(row.get('call_trades', 0)):>3} "
            f"WR {float(row.get('call_win_rate_pct', 0.0)):>6.2f}% "
            f"P&L ${float(row.get('call_net_pnl_usd', 0.0)):>8.4f} | "
            f"PUT {int(row.get('put_trades', 0)):>3} "
            f"WR {float(row.get('put_win_rate_pct', 0.0)):>6.2f}% "
            f"P&L ${float(row.get('put_net_pnl_usd', 0.0)):>8.4f}"
        )
        print(
            f"Exits: target={int(row.get('target_exits', 0))}, "
            f"stop={int(row.get('stop_exits', 0))}, "
            f"protect={int(row.get('profit_protection_exits', 0))}, "
            f"stoch={int(row.get('stoch_reversal_exits', 0))}, "
            f"timeout={int(row.get('timeout_exits', 0))}"
        )
        print(
            f"Protection activated in "
            f"{int(row.get('protection_activated_trades', 0))} trades"
        )

    print()
    print("=" * 112)
    print("IMPORTANT")
    print("=" * 112)
    print(
        "A is the protected 30/15 control."
    )
    print(
        "D has NO fixed target: 15% hard stop + profit protection + "
        "the first OPPOSITE K/D crossover."
    )
    print(
        "E has NO fixed target and NO Stoch exit: 15% hard stop + "
        "profit protection + 60-minute timeout only."
    )
    print(
        "For D/E, protection is identical to A until +30% peak; then "
        "the scenario locks 80%, 90%, or 95% of peak open profit."
    )
    print(
        "CALL reversal -> K crosses below D | PUT reversal -> K crosses above D."
    )
    print(
        "The reversal does not require Stoch RSI to reach 80/20."
    )
    print()
    print(
        "Profit-protection updates are applied from the next option candle "
        "to avoid assuming unknown intrabar sequencing from 5-minute OHLC."
    )
    print()
    print(
        "This remains a MARK-price research backtest. Spread, slippage and "
        "actual Delta fees are not included."
    )
    print("=" * 112)


# ============================================================
# SKIP DIAGNOSTICS
# ============================================================

def print_skip_diagnostics(
    skips: pd.DataFrame,
) -> None:
    print()
    print("=" * 112)
    print("SKIP DIAGNOSTICS")
    print("=" * 112)

    if skips.empty:
        print("No skipped signals.")
        print("=" * 112)
        return

    if "reason" not in skips.columns:
        print("Skip rows exist, but no reason column was found.")
        print("=" * 112)
        return

    overall = (
        skips["reason"]
        .value_counts()
    )

    print("Overall skip reasons:")
    for reason, count in overall.items():
        print(
            f"  {reason:<45} {int(count):>6}"
        )

    if (
        "scenario" in skips.columns
    ):
        print()
        print("By scenario:")
        grouped = (
            skips
            .groupby(
                [
                    "scenario",
                    "reason",
                ]
            )
            .size()
        )

        for (
            scenario,
            reason,
        ), count in grouped.items():
            print(
                f"  {scenario:<34} "
                f"{reason:<42} "
                f"{int(count):>5}"
            )

    print("=" * 112)



# ============================================================
# COMPACT RANKING
# ============================================================

def build_ranking(
    summary: pd.DataFrame,
) -> pd.DataFrame:
    if summary.empty:
        return summary.copy()

    ranking_source = summary.copy()

    for column in (
        "net_pnl_usd",
        "profit_factor",
    ):
        if column not in ranking_source.columns:
            ranking_source[column] = 0.0

    ranking = (
        ranking_source
        .sort_values(
            by=[
                "net_pnl_usd",
                "profit_factor",
            ],
            ascending=[
                False,
                False,
            ],
        )
        .reset_index(drop=True)
    )

    ranking.insert(
        0,
        "rank",
        range(
            1,
            len(ranking) + 1,
        ),
    )

    return ranking


def print_ranking_table(
    ranking: pd.DataFrame,
) -> None:
    print()
    print("=" * 126)
    print("FIXED COMPARISON - COMPACT RANKING")
    print("=" * 126)

    if ranking.empty:
        print("No scenario results available.")
        print("=" * 126)
        return

    print(
        f"{'Rank':<5} "
        f"{'Case':<8} "
        f"{'Trades':>6} "
        f"{'Win%':>7} "
        f"{'Net P&L':>11} "
        f"{'PF':>7} "
        f"{'Max DD':>10} "
        f"{'AvgRet%':>9} "
        f"{'CALL P&L':>11} "
        f"{'PUT P&L':>11}"
    )
    print("-" * 126)

    for _, row in ranking.iterrows():
        scenario_key = str(
            row.get(
                "scenario",
                "",
            )
        )

        case = (
            scenario_key.split(
                "_",
                1,
            )[0]
        )

        print(
            f"{int(row['rank']):<5} "
            f"{case:<8} "
            f"{int(row.get('trades', 0)):>6} "
            f"{float(row.get('win_rate_pct', 0.0)):>6.2f}% "
            f"${float(row.get('net_pnl_usd', 0.0)):>9.4f} "
            f"{float(row.get('profit_factor', 0.0)):>7.3f} "
            f"${float(row.get('max_drawdown_usd', 0.0)):>8.4f} "
            f"{float(row.get('average_return_pct', 0.0)):>8.2f}% "
            f"${float(row.get('call_net_pnl_usd', 0.0)):>9.4f} "
            f"${float(row.get('put_net_pnl_usd', 0.0)):>9.4f}"
        )

    print("=" * 126)
    print(
        "Ranking order is by Net P&L, then Profit Factor. "
        "Use the full summary for drawdown and exit-behavior comparison."
    )
    print("=" * 126)



# ============================================================
# RUN
# ============================================================

def run(
    *,
    signals_path: Path,
    btc_path: Path,
    dataset_tag: str,
) -> None:
    global BTC_5M_PATH

    BTC_5M_PATH = btc_path

    configure_dataset_outputs(
        tag=dataset_tag
    )

    signals = (
        load_signals_from_path(
            signals_path
        )
    )

    contracts = (
        baseline.build_product_catalog()
    )

    btc = load_btc_5m()

    stoch = build_stoch_series(
        btc
    )

    print()
    print(
        f"Dataset tag          : "
        f"{dataset_tag}"
    )
    print(
        f"Signals file         : "
        f"{signals_path}"
    )
    print(
        f"BTC file             : "
        f"{BTC_5M_PATH}"
    )
    if not signals.empty:
        signal_times = pd.to_datetime(
            signals["timestamp"],
            utc=True,
            errors="coerce",
        )
        print(
            f"Signal range UTC     : "
            f"{signal_times.min()} -> "
            f"{signal_times.max()}"
        )
    if not btc.empty:
        print(
            f"BTC range UTC        : "
            f"{btc['timestamp'].min()} -> "
            f"{btc['timestamp'].max()}"
        )
    print()
    print(
        f"Signals loaded       : "
        f"{len(signals)}"
    )
    print(
        f"Contracts indexed    : "
        f"{len(contracts)}"
    )
    print(
        f"BTC bars             : "
        f"{len(btc)}"
    )
    print(
        f"Stoch rows available : "
        f"{len(stoch)}"
    )

    all_trades: list[
        pd.DataFrame
    ] = []

    all_skips: list[
        pd.DataFrame
    ] = []

    summary_rows: list[
        dict[str, Any]
    ] = []

    for scenario in SCENARIOS:
        print()
        print(
            f"Running {scenario.key}: "
            f"{scenario.label}"
        )

        (
            trades,
            skips,
        ) = run_scenario(
            scenario=scenario,
            signals=signals,
            contracts=contracts,
            stoch=stoch,
        )

        all_trades.append(
            trades
        )

        all_skips.append(
            skips
        )

        summary_rows.append(
            summarize_scenario(
                scenario=scenario,
                signals=signals,
                trades=trades,
                skips=skips,
            )
        )

    trades_output = (
        pd.concat(
            all_trades,
            ignore_index=True,
        )
        if all_trades
        else pd.DataFrame()
    )

    skips_output = (
        pd.concat(
            all_skips,
            ignore_index=True,
        )
        if all_skips
        else pd.DataFrame()
    )

    summary = pd.DataFrame(
        summary_rows
    )

    SUMMARY_OUTPUT.parent.mkdir(
        parents=True,
        exist_ok=True,
    )

    summary.to_csv(
        SUMMARY_OUTPUT,
        index=False,
    )

    trades_output.to_csv(
        TRADES_OUTPUT,
        index=False,
    )

    skips_output.to_csv(
        SKIPS_OUTPUT,
        index=False,
    )

    print_summary(
        summary
    )

    print_skip_diagnostics(
        skips_output
    )

    ranking = build_ranking(
        summary
    )

    ranking.to_csv(
        RANKED_OUTPUT,
        index=False,
    )

    print_ranking_table(
        ranking
    )

    print()
    print(
        f"Summary CSV : {SUMMARY_OUTPUT}"
    )
    print(
        f"Trades CSV  : {TRADES_OUTPUT}"
    )
    print(
        f"Skips CSV   : {SKIPS_OUTPUT}"
    )
    print(
        f"Ranking CSV : {RANKED_OUTPUT}"
    )


if __name__ == "__main__":
    args = parse_args()

    run(
        signals_path=resolve_project_path(
            args.signals
        ),
        btc_path=resolve_project_path(
            args.btc
        ),
        dataset_tag=args.tag,
    )
