from __future__ import annotations

"""
MAY 2026 — B + F1 + FA/H6 + Z40/Z45 — NO M30
SINGLE-FILE COMPATIBILITY RUNNER FOR:
    backtests/btc_stoch_rsi_option/

Purpose
-------
Run exactly:
    Candidate A:
        B + F1 + FA125/H6 + Z40
        B + F1 + FA150/H6 + Z40
        B + F1 + FA200/H6 + Z40

    Candidate B:
        B + F1 + FA125/H6 + Z45
        B + F1 + FA150/H6 + Z45
        B + F1 + FA200/H6 + Z45

M30 is NOT used.

Why this file exists
--------------------
The Stoch-RSI Python modules were moved from:
    backtests/
to:
    backtests/btc_stoch_rsi_option/

Older modules still contain imports such as:
    from backtests import btc_stoch_rsi_...

This runner adds the new folder to the existing `backtests` package search path,
so those old internal imports continue to resolve without editing every source file.

To avoid the long moved-module dependency chain, this file contains the frozen
FA125/FA150/FA200 gate and Z40/Z45 exit logic directly. It imports only:
    - btc_stoch_rsi_option_pnl_backtest
    - btc_stoch_rsi_fixed_comparison_cli_v2

Existing source/result files are never overwritten.
"""

import argparse
import contextlib
import importlib
import math
import re
from pathlib import Path
from typing import Any

import pandas as pd
import backtests


# =============================================================================
# NEW FOLDER COMPATIBILITY
# =============================================================================

MODULE_DIR = Path(__file__).resolve().parent
PROJECT_ROOT = Path(__file__).resolve().parents[2]
BACKTEST_DIR = PROJECT_ROOT / "backtests"

# Make files physically located in:
#   backtests/btc_stoch_rsi_option/
# importable through legacy names such as:
#   backtests.btc_stoch_rsi_option_pnl_backtest
#
# This lets old internal `from backtests import ...` imports keep working.
existing_backtests_paths = {str(Path(p).resolve()) for p in backtests.__path__}
if str(MODULE_DIR.resolve()) not in existing_backtests_paths:
    backtests.__path__.append(str(MODULE_DIR.resolve()))


def import_legacy_backtest_module(name: str):
    """
    Import a moved module under its OLD canonical module name.

    This is intentional. It prevents two copies of the same module from being
    loaded under both:
        backtests.<name>
    and:
        backtests.btc_stoch_rsi_option.<name>
    """
    return importlib.import_module(f"backtests.{name}")


# Only two project modules are required.
baseline = import_legacy_backtest_module("btc_stoch_rsi_option_pnl_backtest")


# =============================================================================
# PATCH PATHS CREATED BEFORE THE FILE MOVE
# =============================================================================

# btc_stoch_rsi_option_pnl_backtest.py used parent.parent when it lived directly
# in backtests/. After the move that points one directory too shallow.
baseline.PROJECT_ROOT = PROJECT_ROOT
baseline.SIGNALS_PATH = BACKTEST_DIR / "stoch_rsi_signals.csv"
baseline.PRODUCT_CACHE_DIR = PROJECT_ROOT / "data" / "options" / "product_cache"
baseline.OPTION_CANDLE_DIR = PROJECT_ROOT / "data" / "options" / "candles"
baseline.TRADES_OUTPUT_PATH = BACKTEST_DIR / "stoch_rsi_option_trades.csv"
baseline.SKIPS_OUTPUT_PATH = BACKTEST_DIR / "stoch_rsi_option_skips.csv"

# Import frozen engine AFTER baseline is loaded/patched so the engine reuses
# the same baseline module object.
frozen = import_legacy_backtest_module("btc_stoch_rsi_fixed_comparison_cli_v2")

frozen.PROJECT_ROOT = PROJECT_ROOT
frozen.BTC_5M_PATH = PROJECT_ROOT / "data" / "btc" / "btc_5m.csv"
frozen.DEFAULT_SIGNALS_PATH = BACKTEST_DIR / "stoch_rsi_signals.csv"
frozen.SUMMARY_OUTPUT = BACKTEST_DIR / "stoch_rsi_fixed_comparison_cli_summary.csv"
frozen.TRADES_OUTPUT = BACKTEST_DIR / "stoch_rsi_fixed_comparison_cli_trades.csv"
frozen.SKIPS_OUTPUT = BACKTEST_DIR / "stoch_rsi_fixed_comparison_cli_skips.csv"
frozen.RANKED_OUTPUT = BACKTEST_DIR / "stoch_rsi_fixed_comparison_cli_ranking.csv"


# =============================================================================
# MAY INPUTS
# =============================================================================

MONTH = "05"
PERIOD = "2026-05"
ENTRY_FAMILY = "B"
QUALITY_FILTER = "NONE"

MAY_BTC = PROJECT_ROOT / "data" / "btc" / "btc_5m_may_validation.csv"
SIGNAL_FILE_NAME = "stoch_rsi_signals_2026-05_30_70_frozen.csv"

# Accept the May signal CSV from either the NEW folder or the old backtests root.
# Prefer the new folder because the project was reorganized there.
MAY_SIGNAL_CANDIDATES = (
    MODULE_DIR / SIGNAL_FILE_NAME,
    BACKTEST_DIR / SIGNAL_FILE_NAME,
)

MAY_SIGNALS = next(
    (path for path in MAY_SIGNAL_CANDIDATES if path.exists()),
    MODULE_DIR / SIGNAL_FILE_NAME,
)

GATES = ("FA125", "FA150", "FA200")
GATE_MULTIPLIER = {
    "FA125": 1.25,
    "FA150": 1.50,
    "FA200": 2.00,
}


# =============================================================================
# FROZEN FA/H6 SETTINGS
# =============================================================================

BAR_MINUTES = 5
ATR_LOOKBACK_BARS = 12
MIN_HISTORY_BARS = 6

FEE_RATE = 0.0001          # 0.010% notional/order
PREMIUM_CAP_RATE = 0.035   # 3.5% option premium cap/order
GST_RATE = 0.18            # 18% GST on trading fee


# =============================================================================
# FROZEN Z40 / Z45 SETTINGS
# =============================================================================

def z_key(level: int) -> str:
    return f"Z{level}_D_Y50_CURRENT_PROFIT_LOCK_M30SWEEP"


Z40_KEY = z_key(40)
Z45_KEY = z_key(45)

CASE_MAP = {
    Z40_KEY: "Z40",
    Z45_KEY: "Z45",
}

CASE_ORDER = ("Z40", "Z45")

CANDIDATE_MAP = {
    "Z40": "A",
    "Z45": "B",
}

SCENARIOS = (
    frozen.Scenario(
        key=Z40_KEY,
        label=(
            "Z40 | D + Y50 hybrid | qualifying profitable crossover "
            "protects 40% CURRENT open profit | 15% SL"
        ),
        target_pct=None,
        stop_pct=15.0,
        stoch_reversal_exit=True,
        profit_protection=False,
        post30_lock_fraction=0.40,
    ),
    frozen.Scenario(
        key=Z45_KEY,
        label=(
            "Z45 | D + Y50 hybrid | qualifying profitable crossover "
            "protects 45% CURRENT open profit | 15% SL"
        ),
        target_pct=None,
        stop_pct=15.0,
        stoch_reversal_exit=True,
        profit_protection=False,
        post30_lock_fraction=0.45,
    ),
)


# =============================================================================
# GENERAL HELPERS
# =============================================================================

def safe_label(value: str) -> str:
    cleaned = re.sub(r"[^A-Za-z0-9._-]+", "-", value.strip()).strip("-._")
    if not cleaned:
        raise ValueError("Label becomes empty after sanitization")
    return cleaned


def write_new(df: pd.DataFrame, path: Path) -> None:
    if path.exists():
        raise FileExistsError(
            f"Refusing to overwrite existing output: {path}\n"
            "Run again with a new --label."
        )
    df.to_csv(path, index=False)


def output_paths(tag: str) -> dict[str, Path]:
    prefix = BACKTEST_DIR / f"stoch_rsi_fixed_comparison_v2_{tag}"
    return {
        "summary": Path(f"{prefix}_summary.csv"),
        "trades": Path(f"{prefix}_trades.csv"),
        "skips": Path(f"{prefix}_skips.csv"),
        "ranking": Path(f"{prefix}_ranking.csv"),
    }


# =============================================================================
# F1
# =============================================================================

def load_f1_source() -> pd.DataFrame:
    if not MAY_SIGNALS.exists():
        raise FileNotFoundError(
            f"Missing frozen May 30/70 signals: {MAY_SIGNALS}"
        )

    df = pd.read_csv(MAY_SIGNALS)

    required = {"timestamp", "signal", "price"}
    missing = sorted(required - set(df.columns))
    if missing:
        raise ValueError(
            f"May signal CSV missing required columns: {missing}"
        )

    ts = pd.to_datetime(df["timestamp"], utc=True, errors="raise")

    # F1: 00:00 through 15:59 UTC.
    return (
        df.loc[ts.dt.hour < 16]
        .copy()
        .reset_index(drop=True)
    )


# =============================================================================
# CANONICAL FA125 / FA150 / FA200 + H6
# =============================================================================

def side_fee_points(
    *,
    spot: float,
    option_price: float,
) -> float:
    raw_points = min(
        float(spot) * FEE_RATE,
        float(option_price) * PREMIUM_CAP_RATE,
    )
    return raw_points * (1.0 + GST_RATE)


def estimated_round_trip_fee_points(
    *,
    spot: float,
    entry_price: float,
) -> float:
    # Canonical gate estimates both sides at entry premium.
    return (
        side_fee_points(spot=spot, option_price=entry_price)
        + side_fee_points(spot=spot, option_price=entry_price)
    )


def recent_expected_move_points(
    *,
    candles: pd.DataFrame,
    entry_time: pd.Timestamp,
) -> tuple[float | None, int, float | None]:
    """
    Canonical causal movement-capacity estimate.

    - only option candles strictly before entry
    - up to last 12 completed 5m true ranges
    - H6 requires >= 6 valid TR observations
    - first raw candle supplies prior close, so >=7 raw candles are needed
    - scale mean 5m TR to 60m by sqrt(time)
    """
    hist = candles[candles["timestamp"] < entry_time].copy()

    if len(hist) < MIN_HISTORY_BARS + 1:
        return None, max(0, len(hist) - 1), None

    hist = hist.tail(ATR_LOOKBACK_BARS + 1).copy()

    prev_close = pd.to_numeric(
        hist["close"], errors="coerce"
    ).shift(1)
    high = pd.to_numeric(hist["high"], errors="coerce")
    low = pd.to_numeric(hist["low"], errors="coerce")

    tr = pd.concat(
        [
            high - low,
            (high - prev_close).abs(),
            (low - prev_close).abs(),
        ],
        axis=1,
    ).max(axis=1).dropna()

    if len(tr) < MIN_HISTORY_BARS:
        return None, int(len(tr)), None

    tr = tr.tail(ATR_LOOKBACK_BARS)

    atr_5m = float(tr.mean())
    horizon_scale = math.sqrt(
        float(frozen.MAX_HOLD_MINUTES) / BAR_MINUTES
    )
    expected_60m = atr_5m * horizon_scale

    return expected_60m, int(len(tr)), atr_5m


def apply_gate_canonical(
    *,
    df: pd.DataFrame,
    gate: str,
    contracts: list[Any],
) -> tuple[pd.DataFrame, pd.DataFrame]:
    multiplier = GATE_MULTIPLIER[gate]

    kept_indices: list[int] = []
    diagnostics_rows: list[dict[str, Any]] = []

    for idx, row in df.iterrows():
        signal_time = baseline.utc_timestamp(row["timestamp"])
        signal = str(row["signal"])
        btc_price = float(row["price"])

        selection = baseline.select_contract_and_entry(
            contracts=contracts,
            signal=signal,
            signal_time=signal_time,
            btc_price=btc_price,
        )

        diag: dict[str, Any] = {
            "entry_family": ENTRY_FAMILY,
            "gate": gate,
            "month": PERIOD,
            "signal_time": signal_time,
            "signal": signal,
            "btc_price": btc_price,
            "multiplier": multiplier,
        }

        if selection is None:
            diag.update(
                {
                    "accepted": False,
                    "reason": "NO_ELIGIBLE_CONTRACT_WITH_ENTRY_CANDLE",
                }
            )
            diagnostics_rows.append(diag)
            continue

        contract, option_candles, entry_row = selection

        entry_time = baseline.utc_timestamp(
            entry_row["timestamp"]
        )
        entry_price = float(entry_row["open"])

        expected_move, history_bars, atr_5m = (
            recent_expected_move_points(
                candles=option_candles,
                entry_time=entry_time,
            )
        )

        fee_points = estimated_round_trip_fee_points(
            spot=btc_price,
            entry_price=entry_price,
        )

        required_move = fee_points * multiplier

        accepted = (
            expected_move is not None
            and float(expected_move) >= float(required_move)
        )

        diag.update(
            {
                "symbol": contract.symbol,
                "entry_time": entry_time,
                "entry_price": entry_price,
                "history_bars": history_bars,
                "atr_5m_points": atr_5m,
                "expected_move_points": expected_move,
                "estimated_round_trip_fee_points": fee_points,
                "required_move_points": required_move,
                "expected_move_to_fee_ratio": (
                    float(expected_move) / float(fee_points)
                    if expected_move is not None and fee_points > 0
                    else None
                ),
                "accepted": accepted,
                "reason": (
                    "ACCEPTED"
                    if accepted
                    else (
                        "INSUFFICIENT_PREENTRY_HISTORY"
                        if expected_move is None
                        else "EXPECTED_MOVE_BELOW_FEE_THRESHOLD"
                    )
                ),
            }
        )

        diagnostics_rows.append(diag)

        if accepted:
            kept_indices.append(idx)

    filtered = (
        df.loc[kept_indices]
        .copy()
        .reset_index(drop=True)
    )

    return filtered, pd.DataFrame(diagnostics_rows)


# =============================================================================
# EXACT FROZEN Z40 / Z45 EXIT
# =============================================================================

def adverse_crosses(
    *,
    stoch: pd.DataFrame,
    signal: str,
    signal_time: pd.Timestamp,
    entry_time: pd.Timestamp,
    timeout: pd.Timestamp,
) -> pd.DataFrame:
    side = str(signal).upper()

    valid_time = (
        (stoch["timestamp"] > signal_time)
        & (stoch["timestamp"] > entry_time)
        & (stoch["timestamp"] <= timeout)
    )

    if side == "CALL":
        mask = (
            stoch["cross_down"]
            .fillna(False)
            .astype(bool)
            & valid_time
        )
    elif side == "PUT":
        mask = (
            stoch["cross_up"]
            .fillna(False)
            .astype(bool)
            & valid_time
        )
    else:
        raise ValueError(
            f"Unsupported signal side: {signal}"
        )

    rows = stoch.loc[
        mask,
        ["timestamp", "stoch_k", "stoch_d"],
    ].copy()

    if rows.empty:
        return rows

    rows["timestamp"] = pd.to_datetime(
        rows["timestamp"],
        utc=True,
        errors="raise",
    )

    return (
        rows.sort_values(
            "timestamp",
            kind="stable",
        )
        .reset_index(drop=True)
    )


def is_y50_qualifying(
    *,
    signal: str,
    k: float,
    d: float,
) -> bool:
    side = str(signal).upper()

    if side == "CALL":
        return k > 50.0 and d > 50.0

    if side == "PUT":
        return k < 50.0 and d < 50.0

    raise ValueError(
        f"Unsupported signal side: {signal}"
    )


def evaluate_exit_z(
    *,
    scenario: frozen.Scenario,
    signal: str,
    signal_time: pd.Timestamp,
    candles: pd.DataFrame,
    entry_index: int,
    entry_time: pd.Timestamp,
    entry_price: float,
    stoch: pd.DataFrame,
) -> frozen.ExitResult | None:
    """
    Frozen Z-family semantics.

    No +10% BE.
    No +15% base lock.
    No automatic post-30 trail.

    On qualifying profitable Y50 adverse crossover:
      protect scenario.post30_lock_fraction of CURRENT open profit.

    Otherwise:
      D-style immediate adverse-crossover exit.
    """
    lock_fraction = float(
        scenario.post30_lock_fraction
    )

    hard_stop = (
        entry_price
        * (1.0 - scenario.stop_pct / 100.0)
    )

    effective_stop = hard_stop
    highest_price_seen = entry_price
    protection_activated = False

    timeout = (
        entry_time
        + pd.Timedelta(
            minutes=frozen.MAX_HOLD_MINUTES
        )
    )

    events = adverse_crosses(
        stoch=stoch,
        signal=signal,
        signal_time=signal_time,
        entry_time=entry_time,
        timeout=timeout,
    )

    event_index = 0
    first_adverse_time: pd.Timestamp | None = None

    for i in range(entry_index, len(candles)):
        row = candles.iloc[i]

        candle_time = baseline.utc_timestamp(
            row["timestamp"]
        )

        if candle_time >= timeout:
            break

        open_price = float(row["open"])
        high_price = float(row["high"])
        low_price = float(row["low"])

        protected_now = (
            protection_activated
            and effective_stop >= entry_price
        )

        # Previously armed stop gets gap priority.
        if (
            i > entry_index
            and open_price <= effective_stop
        ):
            return frozen.ExitResult(
                exit_time=candle_time,
                exit_price=open_price,
                exit_reason=(
                    "PROFIT_PROTECTION_GAP"
                    if protected_now
                    else "STOP_GAP"
                ),
                reversal_time=first_adverse_time,
                protection_activated=protection_activated,
                final_protected_stop=effective_stop,
                highest_price_seen=highest_price_seen,
            )

        # Process completed adverse Stoch events known by this option candle.
        while event_index < len(events):
            event = events.iloc[event_index]

            event_time = baseline.utc_timestamp(
                event["timestamp"]
            )

            if event_time > candle_time:
                break

            if first_adverse_time is None:
                first_adverse_time = event_time

            k = float(event["stoch_k"])
            d = float(event["stoch_d"])

            qualifies = is_y50_qualifying(
                signal=signal,
                k=k,
                d=d,
            )

            profitable_now = (
                open_price > entry_price
            )

            if qualifies and profitable_now:
                candidate_stop = (
                    entry_price
                    + lock_fraction
                    * (open_price - entry_price)
                )

                effective_stop = max(
                    effective_stop,
                    candidate_stop,
                )

                protection_activated = True
                event_index += 1
                continue

            # D-style exit for non-qualifying or non-profitable adverse event.
            return frozen.ExitResult(
                exit_time=candle_time,
                exit_price=open_price,
                exit_reason="STOCH_REVERSAL",
                reversal_time=event_time,
                protection_activated=protection_activated,
                final_protected_stop=effective_stop,
                highest_price_seen=highest_price_seen,
            )

        protected_now = (
            protection_activated
            and effective_stop >= entry_price
        )

        # Newly armed Z protection may work on the crossover candle.
        if low_price <= effective_stop:
            return frozen.ExitResult(
                exit_time=candle_time,
                exit_price=effective_stop,
                exit_reason=(
                    "PROFIT_PROTECTION"
                    if protected_now
                    else "STOP"
                ),
                reversal_time=first_adverse_time,
                protection_activated=protection_activated,
                final_protected_stop=effective_stop,
                highest_price_seen=highest_price_seen,
            )

        # Diagnostic only. Z does not trail from highs.
        highest_price_seen = max(
            highest_price_seen,
            high_price,
        )

    timeout_candidates = candles[
        (candles["timestamp"] >= entry_time)
        & (candles["timestamp"] < timeout)
    ]

    if timeout_candidates.empty:
        return None

    last = timeout_candidates.iloc[-1]

    return frozen.ExitResult(
        exit_time=timeout,
        exit_price=float(last["close"]),
        exit_reason="TIMEOUT",
        reversal_time=first_adverse_time,
        protection_activated=protection_activated,
        final_protected_stop=effective_stop,
        highest_price_seen=highest_price_seen,
    )


def evaluate_exit_dispatch(
    *,
    scenario: frozen.Scenario,
    signal: str,
    signal_time: pd.Timestamp,
    candles: pd.DataFrame,
    entry_index: int,
    entry_time: pd.Timestamp,
    entry_price: float,
    stoch: pd.DataFrame,
) -> frozen.ExitResult | None:
    return evaluate_exit_z(
        scenario=scenario,
        signal=signal,
        signal_time=signal_time,
        candles=candles,
        entry_index=entry_index,
        entry_time=entry_time,
        entry_price=entry_price,
        stoch=stoch,
    )


def install_locked_exits() -> None:
    frozen.SCENARIOS = SCENARIOS
    frozen.evaluate_exit = evaluate_exit_dispatch


# =============================================================================
# FEE ADJUSTMENT
# =============================================================================

def fee_adjust(
    trades: pd.DataFrame,
    gate: str,
) -> pd.DataFrame:
    out = trades[
        trades["scenario"].isin(CASE_MAP)
    ].copy()

    if out.empty:
        return out

    out["candidate"] = out["scenario"].map(
        lambda key: CANDIDATE_MAP[
            CASE_MAP[key]
        ]
    )

    out["exit_family"] = out[
        "scenario"
    ].map(CASE_MAP)

    out["entry_family"] = ENTRY_FAMILY
    out["gate"] = gate
    out["quality_filter"] = QUALITY_FILTER
    out["month"] = PERIOD

    entry_price = pd.to_numeric(
        out["entry_price"],
        errors="raise",
    ).astype(float)

    exit_price = pd.to_numeric(
        out["exit_price"],
        errors="raise",
    ).astype(float)

    btc_price = pd.to_numeric(
        out["btc_price"],
        errors="raise",
    ).astype(float)

    quantity = pd.to_numeric(
        out["quantity"],
        errors="raise",
    ).astype(float)

    contract_value = pd.to_numeric(
        out["contract_value"],
        errors="raise",
    ).astype(float)

    contracts_btc = (
        quantity * contract_value
    )

    entry_fee = pd.concat(
        [
            btc_price
            * contracts_btc
            * FEE_RATE,

            entry_price
            * contracts_btc
            * PREMIUM_CAP_RATE,
        ],
        axis=1,
    ).min(axis=1)

    exit_fee = pd.concat(
        [
            btc_price
            * contracts_btc
            * FEE_RATE,

            exit_price
            * contracts_btc
            * PREMIUM_CAP_RATE,
        ],
        axis=1,
    ).min(axis=1)

    trading_fee = entry_fee + exit_fee
    gst = trading_fee * GST_RATE
    total_cost = trading_fee + gst

    gross = pd.to_numeric(
        out["gross_pnl_usd"],
        errors="raise",
    ).astype(float)

    net = gross - total_cost

    out["round_trip_trading_fee_usd"] = trading_fee
    out["round_trip_gst_usd"] = gst
    out["round_trip_total_cost_usd"] = total_cost
    out["net_pnl_after_fee_usd"] = net

    out["outcome_after_fee"] = net.map(
        lambda x: (
            "WIN"
            if x > 0
            else (
                "LOSS"
                if x < 0
                else "BREAKEVEN"
            )
        )
    )

    return out


# =============================================================================
# SUMMARY
# =============================================================================

def profit_factor(
    pnl: pd.Series,
) -> float:
    gross_profit = float(
        pnl[pnl > 0].sum()
    )

    gross_loss = abs(
        float(
            pnl[pnl < 0].sum()
        )
    )

    if gross_loss == 0.0:
        return (
            float("inf")
            if gross_profit > 0.0
            else 0.0
        )

    return gross_profit / gross_loss


def max_drawdown(
    frame: pd.DataFrame,
) -> float:
    if frame.empty:
        return 0.0

    x = frame.copy()

    x["_entry_time"] = pd.to_datetime(
        x["entry_time"],
        utc=True,
        errors="raise",
    )

    x = x.sort_values(
        "_entry_time",
        kind="stable",
    )

    pnl = pd.to_numeric(
        x["net_pnl_after_fee_usd"],
        errors="raise",
    ).reset_index(drop=True)

    equity = pd.concat(
        [
            pd.Series([0.0]),
            pnl.cumsum(),
        ],
        ignore_index=True,
    )

    return float(
        (
            equity.cummax()
            - equity
        ).max()
    )


def summarize(
    frame: pd.DataFrame,
    *,
    gate: str,
    exit_family: str,
) -> dict[str, Any]:
    pnl = pd.to_numeric(
        frame["net_pnl_after_fee_usd"],
        errors="raise",
    )

    gross = pd.to_numeric(
        frame["gross_pnl_usd"],
        errors="raise",
    )

    fees = pd.to_numeric(
        frame["round_trip_total_cost_usd"],
        errors="raise",
    )

    call = frame[
        frame["signal"]
        .astype(str)
        .str.upper()
        == "CALL"
    ]

    put = frame[
        frame["signal"]
        .astype(str)
        .str.upper()
        == "PUT"
    ]

    n = len(frame)

    wins = int(
        (pnl > 0).sum()
    )

    losses = int(
        (pnl < 0).sum()
    )

    return {
        "period": PERIOD,
        "candidate": CANDIDATE_MAP[exit_family],
        "entry_family": ENTRY_FAMILY,
        "gate": gate,
        "quality_filter": QUALITY_FILTER,
        "exit_family": exit_family,
        "trades": n,
        "wins_after_fee": wins,
        "losses_after_fee": losses,
        "win_rate_after_fee_pct": (
            wins / n * 100.0
            if n
            else 0.0
        ),
        "gross_pnl_usd": (
            float(gross.sum())
            if n
            else 0.0
        ),
        "fees_inc_gst_usd": (
            float(fees.sum())
            if n
            else 0.0
        ),
        "net_pnl_after_fee_usd": (
            float(pnl.sum())
            if n
            else 0.0
        ),
        "profit_factor_after_fee": (
            profit_factor(pnl)
            if n
            else 0.0
        ),
        "max_drawdown_after_fee_usd": (
            max_drawdown(frame)
            if n
            else 0.0
        ),
        "avg_net_pnl_per_trade_usd": (
            float(pnl.mean())
            if n
            else 0.0
        ),
        "call_trades": len(call),
        "call_net_pnl_after_fee_usd": float(
            pd.to_numeric(
                call["net_pnl_after_fee_usd"],
                errors="raise",
            ).sum()
        ),
        "put_trades": len(put),
        "put_net_pnl_after_fee_usd": float(
            pd.to_numeric(
                put["net_pnl_after_fee_usd"],
                errors="raise",
            ).sum()
        ),
    }


def print_summary(
    summary: pd.DataFrame,
) -> None:
    shown = summary[
        [
            "candidate",
            "gate",
            "exit_family",
            "trades",
            "wins_after_fee",
            "losses_after_fee",
            "win_rate_after_fee_pct",
            "gross_pnl_usd",
            "fees_inc_gst_usd",
            "net_pnl_after_fee_usd",
            "profit_factor_after_fee",
            "max_drawdown_after_fee_usd",
            "avg_net_pnl_per_trade_usd",
            "call_trades",
            "call_net_pnl_after_fee_usd",
            "put_trades",
            "put_net_pnl_after_fee_usd",
        ]
    ].copy()

    gate_order = {
        gate: i
        for i, gate
        in enumerate(GATES)
    }

    exit_order = {
        "Z40": 0,
        "Z45": 1,
    }

    shown["_gate"] = shown[
        "gate"
    ].map(gate_order)

    shown["_exit"] = shown[
        "exit_family"
    ].map(exit_order)

    shown = (
        shown.sort_values(
            ["_exit", "_gate"]
        )
        .drop(
            columns=[
                "_gate",
                "_exit",
            ]
        )
    )

    shown[
        "win_rate_after_fee_pct"
    ] = shown[
        "win_rate_after_fee_pct"
    ].map(
        lambda x: f"{x:.2f}%"
    )

    for col in (
        "gross_pnl_usd",
        "fees_inc_gst_usd",
        "net_pnl_after_fee_usd",
        "max_drawdown_after_fee_usd",
        "avg_net_pnl_per_trade_usd",
        "call_net_pnl_after_fee_usd",
        "put_net_pnl_after_fee_usd",
    ):
        shown[col] = shown[col].map(
            lambda x: f"{x:+.4f}"
        )

    shown[
        "profit_factor_after_fee"
    ] = shown[
        "profit_factor_after_fee"
    ].map(
        lambda x: (
            "inf"
            if x == float("inf")
            else f"{x:.3f}"
        )
    )

    print()
    print("=" * 210)
    print(
        "MAY 2026 — B + F1 + FA/H6 — "
        "NO M30 — Z40 vs Z45"
    )
    print("=" * 210)

    with pd.option_context(
        "display.max_columns",
        None,
        "display.width",
        460,
    ):
        print(
            shown.to_string(
                index=False
            )
        )

    print("=" * 210)


# =============================================================================
# MAIN
# =============================================================================

def main() -> None:
    parser = argparse.ArgumentParser(
        description=(
            "May 2026 isolation test for "
            "B+F1+FA/H6 with no M30, "
            "A=Z40 and B=Z45 "
            "across FA125/150/200."
        )
    )

    parser.add_argument(
        "--label",
        default="may-fa-no-m30-z40-z45-fixed-v1",
        help=(
            "Unique label for NEW outputs."
        ),
    )

    args = parser.parse_args()
    label = safe_label(args.label)

    required = [
        MAY_BTC,
        baseline.PRODUCT_CACHE_DIR,
        baseline.OPTION_CANDLE_DIR,
    ]

    missing = [
        path
        for path in required
        if not path.exists()
    ]

    if not MAY_SIGNALS.exists():
        searched = "\n".join(
            f"  - {path}"
            for path in MAY_SIGNAL_CANDIDATES
        )
        raise FileNotFoundError(
            "May signal CSV was not found. Searched:\n"
            + searched
        )

    if missing:
        raise FileNotFoundError(
            "Missing required input path(s):\n"
            + "\n".join(
                f"  - {path}"
                for path in missing
            )
        )

    install_locked_exits()

    contracts = (
        baseline.build_product_catalog()
    )

    source = load_f1_source()

    print("=" * 190)
    print(
        "MAY 2026 — B + F1 + FA/H6 "
        "+ Z40/Z45 — NO M30"
    )
    print("=" * 190)
    print(
        f"Runner folder          : {MODULE_DIR}"
    )
    print(
        f"Project root           : {PROJECT_ROOT}"
    )
    print(
        f"May signal CSV        : {MAY_SIGNALS}"
    )
    print(
        f"Raw May 30/70 signals : "
        f"{len(pd.read_csv(MAY_SIGNALS))}"
    )
    print(
        f"F1 source signals     : "
        f"{len(source)}"
    )
    print(
        "Gates                 : "
        "FA125 / FA150 / FA200, canonical H6"
    )
    print(
        "M30                   : NONE"
    )
    print(
        "Candidate A           : Z40"
    )
    print(
        "Candidate B           : Z45"
    )
    print(
        f"Product cache         : "
        f"{baseline.PRODUCT_CACHE_DIR}"
    )
    print(
        f"Option candles        : "
        f"{baseline.OPTION_CANDLE_DIR}"
    )
    print(
        "Qty                   : "
        f"{frozen.CONTRACT_QUANTITY}"
    )
    print(
        "Fees                  : "
        "Delta fee + GST included"
    )
    print(
        "Model                 : "
        "MARK OHLC; spread/slippage/"
        "income tax excluded"
    )
    print(
        "Files                 : "
        "existing files are NEVER overwritten"
    )
    print("=" * 190)

    all_trades: list[pd.DataFrame] = []
    all_gate_diag: list[pd.DataFrame] = []
    summary_rows: list[
        dict[str, Any]
    ] = []

    raw_signal_count = len(
        pd.read_csv(MAY_SIGNALS)
    )

    for gate in GATES:
        canonical, gate_diag = (
            apply_gate_canonical(
                df=source,
                gate=gate,
                contracts=contracts,
            )
        )

        all_gate_diag.append(
            gate_diag.assign(
                validation_gate=gate
            )
        )

        print(
            f"\n{gate}: "
            f"raw30/70={raw_signal_count} "
            f"-> F1={len(source)} "
            f"-> {gate}/H6={len(canonical)}"
        )

        signal_path = (
            BACKTEST_DIR
            / (
                "signals_may_b_"
                f"{gate.lower()}_h6_"
                "no_m30_z40_z45_"
                f"{label}.csv"
            )
        )

        if signal_path.exists():
            raise FileExistsError(
                "Refusing to overwrite "
                f"signal file: {signal_path}"
            )

        canonical.to_csv(
            signal_path,
            index=False,
        )

        tag = (
            "may-b-"
            f"{gate.lower()}-h6-"
            "no-m30-z40-z45-"
            f"{label}"
        )

        paths = output_paths(tag)

        existing = [
            path
            for path in paths.values()
            if path.exists()
        ]

        if existing:
            raise FileExistsError(
                "Refusing to overwrite "
                "existing backtest output(s):\n"
                + "\n".join(
                    f"  - {path}"
                    for path in existing
                )
            )

        log_path = (
            BACKTEST_DIR
            / f"{tag}.log"
        )

        if log_path.exists():
            raise FileExistsError(
                "Refusing to overwrite "
                f"log: {log_path}"
            )

        with log_path.open(
            "w",
            encoding="utf-8",
        ) as log:
            with contextlib.redirect_stdout(
                log
            ):
                frozen.run(
                    signals_path=signal_path,
                    btc_path=MAY_BTC,
                    dataset_tag=tag,
                )

        raw = pd.read_csv(
            paths["trades"]
        )

        adjusted = fee_adjust(
            raw,
            gate,
        )

        all_trades.append(
            adjusted
        )

        for exit_family in CASE_ORDER:
            subset = adjusted[
                adjusted["exit_family"]
                == exit_family
            ].copy()

            summary_rows.append(
                summarize(
                    subset,
                    gate=gate,
                    exit_family=exit_family,
                )
            )

        counts = (
            adjusted.groupby(
                "exit_family"
            )
            .size()
            .reindex(
                CASE_ORDER,
                fill_value=0,
            )
        )

        print(
            "  trade rows: "
            f"Z40={int(counts['Z40'])}, "
            f"Z45={int(counts['Z45'])}"
        )

    trades = (
        pd.concat(
            all_trades,
            ignore_index=True,
        )
        if all_trades
        else pd.DataFrame()
    )

    gate_diag = (
        pd.concat(
            all_gate_diag,
            ignore_index=True,
        )
        if all_gate_diag
        else pd.DataFrame()
    )

    summary = pd.DataFrame(
        summary_rows
    )

    prefix = (
        BACKTEST_DIR
        / (
            "may_fa_no_m30_"
            "z40_z45_"
            f"{label}"
        )
    )

    trades_path = Path(
        f"{prefix}_trades_after_fee.csv"
    )

    summary_path = Path(
        f"{prefix}_summary.csv"
    )

    gate_diag_path = Path(
        f"{prefix}_canonical_gate_diagnostics.csv"
    )

    write_new(
        trades,
        trades_path,
    )

    write_new(
        summary,
        summary_path,
    )

    write_new(
        gate_diag,
        gate_diag_path,
    )

    print_summary(
        summary
    )

    print()
    print("Outputs:")
    print(
        f"  summary   : {summary_path}"
    )
    print(
        f"  trades    : {trades_path}"
    )
    print(
        f"  gate diag : {gate_diag_path}"
    )
    print()
    print(
        "NOTE: FA/H6 is isolated here. "
        "M30 is not used."
    )


if __name__ == "__main__":
    main()
