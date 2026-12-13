from __future__ import annotations

import json
import math
import re
from dataclasses import dataclass
from datetime import timedelta
from pathlib import Path
from typing import Any

import pandas as pd


# ============================================================
# PROJECT PATHS
# ============================================================

PROJECT_ROOT = Path(__file__).resolve().parent.parent

SIGNALS_PATH = (
    PROJECT_ROOT
    / "backtests"
    / "stoch_rsi_signals.csv"
)

PRODUCT_CACHE_DIR = (
    PROJECT_ROOT
    / "data"
    / "options"
    / "product_cache"
)

OPTION_CANDLE_DIR = (
    PROJECT_ROOT
    / "data"
    / "options"
    / "candles"
)

TRADES_OUTPUT_PATH = (
    PROJECT_ROOT
    / "backtests"
    / "stoch_rsi_option_trades.csv"
)

SKIPS_OUTPUT_PATH = (
    PROJECT_ROOT
    / "backtests"
    / "stoch_rsi_option_skips.csv"
)


# ============================================================
# BASELINE BACKTEST SETTINGS
# ============================================================

TAKE_PROFIT_PCT = 30.0
STOP_LOSS_PCT = 15.0
MAX_HOLD_MINUTES = 60

# Only one option position may be open at a time.
ONE_POSITION_AT_A_TIME = True

# Contract quantity for USD P&L reporting.
# Delta BTC option contract_value is normally 0.001 BTC.
CONTRACT_QUANTITY = 10

# A signal is known at the close of the BTC signal candle.
# We enter at the OPEN of the first option candle whose timestamp
# is >= the signal timestamp.
MAX_ENTRY_DELAY_MINUTES = 5

# Historical option files supplied for this project use MARK-price
# OHLC, not executable bid/ask quotes.
#
# Therefore this is intentionally a LOW-FIDELITY P&L model.
# No fees or spread are applied in this first baseline.
APPLY_FEES = False

# If both target and stop occur inside the same 5-minute option
# candle, OHLC cannot tell us which happened first.
#
# Conservative choice: count the stop first.
INTRABAR_COLLISION_POLICY = "STOP_FIRST"


# ============================================================
# MODELS
# ============================================================

@dataclass(frozen=True)
class OptionContract:
    symbol: str
    contract_type: str
    strike: float
    settlement_time: pd.Timestamp
    launch_time: pd.Timestamp | None
    contract_value: float
    tick_size: float | None


@dataclass(frozen=True)
class ExitResult:
    exit_time: pd.Timestamp
    exit_price: float
    exit_reason: str


# ============================================================
# HELPERS
# ============================================================

OPTION_SYMBOL_RE = re.compile(
    r"^(?P<side>[CP])-BTC-(?P<strike>\d+(?:\.\d+)?)-(?P<expiry>\d{6})$"
)


def utc_timestamp(
    value: Any,
) -> pd.Timestamp:
    timestamp = pd.Timestamp(value)

    if timestamp.tzinfo is None:
        return timestamp.tz_localize("UTC")

    return timestamp.tz_convert("UTC")


def parse_optional_timestamp(
    value: Any,
) -> pd.Timestamp | None:
    if value is None:
        return None

    text = str(value).strip()

    if not text:
        return None

    try:
        return utc_timestamp(text)
    except Exception:
        return None


def safe_float(
    value: Any,
    default: float | None = None,
) -> float | None:
    try:
        if value is None:
            return default

        result = float(value)

        if math.isnan(result):
            return default

        return result
    except (TypeError, ValueError):
        return default


# ============================================================
# SIGNALS
# ============================================================

def load_signals() -> pd.DataFrame:
    if not SIGNALS_PATH.exists():
        raise FileNotFoundError(
            "\nStoch RSI signal file was not found.\n\n"
            f"Expected:\n{SIGNALS_PATH}\n\n"
            "Run the signal backtest first:\n\n"
            "uv run python -m backtests.btc_stoch_rsi_backtest\n"
        )

    df = pd.read_csv(
        SIGNALS_PATH
    )

    required = {
        "timestamp",
        "signal",
        "price",
    }

    missing = (
        required
        - set(df.columns)
    )

    if missing:
        raise ValueError(
            "Signal CSV is missing columns: "
            f"{sorted(missing)}"
        )

    df["timestamp"] = pd.to_datetime(
        df["timestamp"],
        utc=True,
        errors="raise",
    )

    df["signal"] = (
        df["signal"]
        .astype(str)
        .str.upper()
        .str.strip()
    )

    df["price"] = pd.to_numeric(
        df["price"],
        errors="raise",
    )

    df = (
        df[
            df["signal"].isin(
                ["CALL", "PUT"]
            )
        ]
        .sort_values("timestamp")
        .drop_duplicates(
            subset=["timestamp", "signal"],
            keep="first",
        )
        .reset_index(drop=True)
    )

    if df.empty:
        raise ValueError(
            "Signal CSV contains no CALL/PUT signals"
        )

    return df


# ============================================================
# PRODUCT CATALOG
# ============================================================

def build_product_catalog() -> list[OptionContract]:
    if not PRODUCT_CACHE_DIR.exists():
        raise FileNotFoundError(
            "\nProduct cache directory not found:\n"
            f"{PRODUCT_CACHE_DIR}"
        )

    files = sorted(
        PRODUCT_CACHE_DIR.glob("*.json")
    )

    if not files:
        raise FileNotFoundError(
            "\nNo product-cache JSON files found in:\n"
            f"{PRODUCT_CACHE_DIR}"
        )

    by_symbol: dict[str, OptionContract] = {}

    for path in files:
        try:
            with path.open(
                "r",
                encoding="utf-8",
            ) as file:
                payload = json.load(file)
        except Exception as exc:
            print(
                f"WARNING: could not read product cache "
                f"{path.name}: {exc}"
            )
            continue

        if isinstance(payload, dict):
            candidates = (
                payload.get("result")
                or payload.get("products")
                or payload.get("data")
                or []
            )
        else:
            candidates = payload

        if not isinstance(candidates, list):
            continue

        for item in candidates:
            if not isinstance(item, dict):
                continue

            symbol = str(
                item.get("symbol") or ""
            ).strip()

            contract_type = str(
                item.get("contract_type") or ""
            ).strip()

            if not symbol:
                continue

            if contract_type not in {
                "call_options",
                "put_options",
            }:
                continue

            strike = safe_float(
                item.get("strike_price")
            )

            settlement_time = (
                parse_optional_timestamp(
                    item.get("settlement_time")
                )
            )

            if (
                strike is None
                or settlement_time is None
            ):
                continue

            contract_value = safe_float(
                item.get("contract_value"),
                default=0.001,
            )

            if (
                contract_value is None
                or contract_value <= 0
            ):
                contract_value = 0.001

            tick_size = safe_float(
                item.get("tick_size")
            )

            launch_time = (
                parse_optional_timestamp(
                    item.get("launch_time")
                )
            )

            contract = OptionContract(
                symbol=symbol,
                contract_type=contract_type,
                strike=float(strike),
                settlement_time=settlement_time,
                launch_time=launch_time,
                contract_value=float(
                    contract_value
                ),
                tick_size=tick_size,
            )

            # The same contract may appear in multiple daily cache
            # files. One canonical record per symbol is enough.
            by_symbol[symbol] = contract

    contracts = sorted(
        by_symbol.values(),
        key=lambda contract: (
            contract.settlement_time,
            contract.strike,
            contract.symbol,
        ),
    )

    if not contracts:
        raise ValueError(
            "No BTC call/put option contracts were found "
            "in product-cache JSON files"
        )

    return contracts


# ============================================================
# OPTION CANDLE LOADER
# ============================================================

_candle_cache: dict[str, pd.DataFrame | None] = {}


def load_option_candles(
    symbol: str,
) -> pd.DataFrame | None:
    cached = _candle_cache.get(
        symbol
    )

    if symbol in _candle_cache:
        return cached

    path = (
        OPTION_CANDLE_DIR
        / f"{symbol}.csv"
    )

    if not path.exists():
        _candle_cache[symbol] = None
        return None

    try:
        df = pd.read_csv(
            path
        )
    except Exception:
        _candle_cache[symbol] = None
        return None

    df.columns = [
        str(column).strip().lower()
        for column in df.columns
    ]

    required = {
        "timestamp",
        "open",
        "high",
        "low",
        "close",
    }

    if not required.issubset(
        df.columns
    ):
        _candle_cache[symbol] = None
        return None

    df["timestamp"] = pd.to_datetime(
        df["timestamp"],
        utc=True,
        errors="coerce",
    )

    for column in [
        "open",
        "high",
        "low",
        "close",
    ]:
        df[column] = pd.to_numeric(
            df[column],
            errors="coerce",
        )

    df = (
        df.dropna(
            subset=[
                "timestamp",
                "open",
                "high",
                "low",
                "close",
            ]
        )
        .sort_values("timestamp")
        .drop_duplicates(
            subset=["timestamp"],
            keep="last",
        )
        .reset_index(drop=True)
    )

    if df.empty:
        _candle_cache[symbol] = None
        return None

    _candle_cache[symbol] = df
    return df


# ============================================================
# CONTRACT SELECTION
# ============================================================

def option_side_for_signal(
    signal: str,
) -> str:
    if signal == "CALL":
        return "call_options"

    if signal == "PUT":
        return "put_options"

    raise ValueError(
        f"Unsupported signal: {signal}"
    )


def find_entry_row(
    candles: pd.DataFrame,
    signal_time: pd.Timestamp,
) -> pd.Series | None:
    eligible = candles[
        candles["timestamp"]
        >= signal_time
    ]

    if eligible.empty:
        return None

    row = eligible.iloc[0]

    delay = (
        row["timestamp"]
        - signal_time
    )

    if delay > pd.Timedelta(
        minutes=MAX_ENTRY_DELAY_MINUTES
    ):
        return None

    return row


def select_contract_and_entry(
    *,
    contracts: list[OptionContract],
    signal: str,
    signal_time: pd.Timestamp,
    btc_price: float,
) -> tuple[
    OptionContract,
    pd.DataFrame,
    pd.Series,
] | None:
    desired_type = option_side_for_signal(
        signal
    )

    # Require the option to remain alive through the entire
    # maximum holding period.
    minimum_settlement = (
        signal_time
        + pd.Timedelta(
            minutes=MAX_HOLD_MINUTES
        )
    )

    eligible: list[OptionContract] = []

    for contract in contracts:
        if (
            contract.contract_type
            != desired_type
        ):
            continue

        if (
            contract.settlement_time
            < minimum_settlement
        ):
            continue

        if (
            contract.launch_time is not None
            and contract.launch_time
            > signal_time
        ):
            continue

        eligible.append(
            contract
        )

    if not eligible:
        return None

    # Nearest expiry first.
    nearest_expiry = min(
        contract.settlement_time
        for contract in eligible
    )

    expiry_contracts = [
        contract
        for contract in eligible
        if contract.settlement_time
        == nearest_expiry
    ]

    # ATM first, but if the exact ATM file is missing or has no
    # candle at the signal time, try the next-nearest strike.
    expiry_contracts.sort(
        key=lambda contract: (
            abs(
                contract.strike
                - btc_price
            ),
            contract.strike,
        )
    )

    for contract in expiry_contracts:
        candles = load_option_candles(
            contract.symbol
        )

        if candles is None:
            continue

        entry_row = find_entry_row(
            candles,
            signal_time,
        )

        if entry_row is None:
            continue

        return (
            contract,
            candles,
            entry_row,
        )

    return None


# ============================================================
# EXIT ENGINE
# ============================================================

def evaluate_exit(
    *,
    candles: pd.DataFrame,
    entry_index: int,
    entry_time: pd.Timestamp,
    entry_price: float,
) -> ExitResult | None:
    target_price = (
        entry_price
        * (
            1.0
            + TAKE_PROFIT_PCT / 100.0
        )
    )

    stop_price = (
        entry_price
        * (
            1.0
            - STOP_LOSS_PCT / 100.0
        )
    )

    timeout = (
        entry_time
        + pd.Timedelta(
            minutes=MAX_HOLD_MINUTES
        )
    )

    last_timeout_row: pd.Series | None = None

    for i in range(
        entry_index,
        len(candles),
    ):
        row = candles.iloc[i]

        candle_time = row["timestamp"]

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

        # For later candles, respect gaps at the candle open.
        if i > entry_index:
            if open_price <= stop_price:
                return ExitResult(
                    exit_time=candle_time,
                    exit_price=open_price,
                    exit_reason="STOP_GAP",
                )

            if open_price >= target_price:
                return ExitResult(
                    exit_time=candle_time,
                    exit_price=open_price,
                    exit_reason="TARGET_GAP",
                )

        hit_stop = (
            low_price
            <= stop_price
        )

        hit_target = (
            high_price
            >= target_price
        )

        if hit_stop and hit_target:
            if (
                INTRABAR_COLLISION_POLICY
                == "STOP_FIRST"
            ):
                return ExitResult(
                    exit_time=candle_time,
                    exit_price=stop_price,
                    exit_reason="BOTH_HIT_STOP_FIRST",
                )

            return ExitResult(
                exit_time=candle_time,
                exit_price=target_price,
                exit_reason="BOTH_HIT_TARGET_FIRST",
            )

        if hit_stop:
            return ExitResult(
                exit_time=candle_time,
                exit_price=stop_price,
                exit_reason="STOP",
            )

        if hit_target:
            return ExitResult(
                exit_time=candle_time,
                exit_price=target_price,
                exit_reason="TARGET",
            )

        last_timeout_row = row

    # Timeout occurs at entry + 60 minutes.
    # With 5-minute candle timestamps treated as OPEN time,
    # the candle beginning 5 minutes before timeout closes at timeout.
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

    last = timeout_candidates.iloc[-1]

    return ExitResult(
        exit_time=timeout,
        exit_price=float(
            last["close"]
        ),
        exit_reason="TIMEOUT",
    )


# ============================================================
# P&L
# ============================================================

def profit_factor(
    pnl_values: pd.Series,
) -> float:
    gross_profit = float(
        pnl_values[
            pnl_values > 0
        ].sum()
    )

    gross_loss = abs(
        float(
            pnl_values[
                pnl_values < 0
            ].sum()
        )
    )

    if gross_loss == 0.0:
        if gross_profit > 0.0:
            return math.inf

        return 0.0

    return (
        gross_profit
        / gross_loss
    )


def max_drawdown(
    pnl_values: pd.Series,
) -> float:
    if pnl_values.empty:
        return 0.0

    equity = pnl_values.cumsum()

    # Starting equity curve point = 0.
    equity = pd.concat(
        [
            pd.Series(
                [0.0]
            ),
            equity.reset_index(
                drop=True
            ),
        ],
        ignore_index=True,
    )

    running_peak = (
        equity.cummax()
    )

    drawdown = (
        running_peak
        - equity
    )

    return float(
        drawdown.max()
    )


# ============================================================
# BACKTEST
# ============================================================

def run_backtest() -> None:
    print()
    print("=" * 76)
    print("BTC STOCH RSI -> OPTION P&L BACKTEST")
    print("=" * 76)
    print(
        f"Target             : +{TAKE_PROFIT_PCT:.0f}%"
    )
    print(
        f"Stop               : -{STOP_LOSS_PCT:.0f}%"
    )
    print(
        f"Max hold           : {MAX_HOLD_MINUTES} minutes"
    )
    print(
        f"Quantity           : {CONTRACT_QUANTITY} contracts"
    )
    print(
        "Contract selection : nearest-expiry ATM"
    )
    print(
        "Entry              : first option candle open >= signal"
    )
    print(
        "Price model        : MARK OHLC (LOW FIDELITY)"
    )
    print(
        f"Fees               : {'ON' if APPLY_FEES else 'OFF'}"
    )
    print(
        f"Both TP+SL same bar: {INTRABAR_COLLISION_POLICY}"
    )
    print("=" * 76)

    signals = load_signals()
    contracts = build_product_catalog()

    print()
    print(
        f"Signals loaded      : {len(signals)}"
    )
    print(
        f"Contracts indexed   : {len(contracts)}"
    )

    trade_rows: list[
        dict[str, Any]
    ] = []

    skip_rows: list[
        dict[str, Any]
    ] = []

    position_block_until: (
        pd.Timestamp | None
    ) = None

    for _, signal_row in signals.iterrows():
        signal_time = utc_timestamp(
            signal_row["timestamp"]
        )

        signal = str(
            signal_row["signal"]
        )

        btc_price = float(
            signal_row["price"]
        )

        if (
            ONE_POSITION_AT_A_TIME
            and position_block_until is not None
            and signal_time
            < position_block_until
        ):
            skip_rows.append(
                {
                    "signal_time": signal_time,
                    "signal": signal,
                    "btc_price": btc_price,
                    "reason": "POSITION_ALREADY_OPEN",
                }
            )
            continue

        selection = (
            select_contract_and_entry(
                contracts=contracts,
                signal=signal,
                signal_time=signal_time,
                btc_price=btc_price,
            )
        )

        if selection is None:
            skip_rows.append(
                {
                    "signal_time": signal_time,
                    "signal": signal,
                    "btc_price": btc_price,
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

        entry_time = utc_timestamp(
            entry_row["timestamp"]
        )

        entry_price = float(
            entry_row["open"]
        )

        if entry_price <= 0:
            skip_rows.append(
                {
                    "signal_time": signal_time,
                    "signal": signal,
                    "btc_price": btc_price,
                    "reason": "INVALID_ENTRY_PRICE",
                    "symbol": contract.symbol,
                }
            )
            continue

        entry_matches = option_candles.index[
            option_candles["timestamp"]
            == entry_row["timestamp"]
        ]

        if len(entry_matches) == 0:
            skip_rows.append(
                {
                    "signal_time": signal_time,
                    "signal": signal,
                    "btc_price": btc_price,
                    "reason": "ENTRY_INDEX_NOT_FOUND",
                    "symbol": contract.symbol,
                }
            )
            continue

        entry_index = int(
            entry_matches[0]
        )

        exit_result = evaluate_exit(
            candles=option_candles,
            entry_index=entry_index,
            entry_time=entry_time,
            entry_price=entry_price,
        )

        if exit_result is None:
            skip_rows.append(
                {
                    "signal_time": signal_time,
                    "signal": signal,
                    "btc_price": btc_price,
                    "reason": "INSUFFICIENT_EXIT_DATA",
                    "symbol": contract.symbol,
                }
            )
            continue

        exit_price = (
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

        # Fees remain zero in this first baseline because the
        # sample option data is MARK price, not executable bid/ask.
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
                "signal_time": signal_time,
                "signal": signal,
                "btc_price": btc_price,

                "symbol": contract.symbol,
                "strike": contract.strike,
                "expiry": contract.settlement_time,

                "entry_time": entry_time,
                "entry_price": entry_price,

                "target_price": (
                    entry_price
                    * (
                        1.0
                        + TAKE_PROFIT_PCT / 100.0
                    )
                ),
                "stop_price": (
                    entry_price
                    * (
                        1.0
                        - STOP_LOSS_PCT / 100.0
                    )
                ),

                "exit_time": (
                    exit_result.exit_time
                ),
                "exit_price": exit_price,
                "exit_reason": (
                    exit_result.exit_reason
                ),

                "holding_minutes": (
                    holding_minutes
                ),

                "premium_change_points": (
                    premium_change
                ),
                "return_pct": return_pct,

                "contract_value": (
                    contract.contract_value
                ),
                "quantity": CONTRACT_QUANTITY,

                "premium_paid_usd": (
                    premium_paid_usd
                ),
                "gross_pnl_usd": (
                    gross_pnl_usd
                ),
                "fees_usd": fees_usd,
                "net_pnl_usd": (
                    net_pnl_usd
                ),

                "outcome": outcome,
            }
        )

        if ONE_POSITION_AT_A_TIME:
            position_block_until = (
                exit_result.exit_time
            )

    trades = pd.DataFrame(
        trade_rows
    )

    skips = pd.DataFrame(
        skip_rows
    )

    TRADES_OUTPUT_PATH.parent.mkdir(
        parents=True,
        exist_ok=True,
    )

    trades.to_csv(
        TRADES_OUTPUT_PATH,
        index=False,
    )

    skips.to_csv(
        SKIPS_OUTPUT_PATH,
        index=False,
    )

    print()
    print("=" * 76)
    print("RESULTS")
    print("=" * 76)

    print(
        f"Signals considered  : {len(signals)}"
    )
    print(
        f"Trades completed    : {len(trades)}"
    )
    print(
        f"Signals skipped     : {len(skips)}"
    )

    if trades.empty:
        print()
        print(
            "No completed trades."
        )
        print(
            "Check the skip CSV to see why contracts "
            "or candles could not be matched."
        )
        print(
            f"Skip file           : {SKIPS_OUTPUT_PATH}"
        )
        print("=" * 76)
        return

    wins = trades[
        trades["net_pnl_usd"] > 0
    ]

    losses = trades[
        trades["net_pnl_usd"] < 0
    ]

    breakeven = trades[
        trades["net_pnl_usd"] == 0
    ]

    win_rate = (
        len(wins)
        / len(trades)
        * 100.0
    )

    net_pnl = float(
        trades["net_pnl_usd"].sum()
    )

    pf = profit_factor(
        trades["net_pnl_usd"]
    )

    drawdown = max_drawdown(
        trades["net_pnl_usd"]
    )

    avg_win = (
        float(
            wins["net_pnl_usd"].mean()
        )
        if not wins.empty
        else 0.0
    )

    avg_loss = (
        float(
            losses["net_pnl_usd"].mean()
        )
        if not losses.empty
        else 0.0
    )

    avg_return = float(
        trades["return_pct"].mean()
    )

    print()
    print(
        f"Wins                : {len(wins)}"
    )
    print(
        f"Losses              : {len(losses)}"
    )
    print(
        f"Breakeven           : {len(breakeven)}"
    )
    print(
        f"Win rate            : {win_rate:.2f}%"
    )

    print()
    print(
        f"Net P&L USD         : ${net_pnl:.4f}"
    )
    print(
        f"Average return      : {avg_return:.2f}%"
    )

    if math.isinf(pf):
        print(
            "Profit factor       : INF"
        )
    else:
        print(
            f"Profit factor       : {pf:.3f}"
        )

    print(
        f"Max drawdown USD    : ${drawdown:.4f}"
    )
    print(
        f"Average win USD     : ${avg_win:.4f}"
    )
    print(
        f"Average loss USD    : ${avg_loss:.4f}"
    )

    print()
    print("Exit reasons:")
    for reason, count in (
        trades["exit_reason"]
        .value_counts()
        .items()
    ):
        print(
            f"  {reason:<24} {count}"
        )

    print()
    print("By signal:")
    for side in [
        "CALL",
        "PUT",
    ]:
        side_trades = trades[
            trades["signal"] == side
        ]

        if side_trades.empty:
            continue

        side_wins = side_trades[
            side_trades["net_pnl_usd"]
            > 0
        ]

        side_rate = (
            len(side_wins)
            / len(side_trades)
            * 100.0
        )

        side_pnl = float(
            side_trades[
                "net_pnl_usd"
            ].sum()
        )

        print(
            f"  {side:<4} "
            f"trades={len(side_trades):<4} "
            f"win_rate={side_rate:>6.2f}% "
            f"net_pnl=${side_pnl:.4f}"
        )

    if not skips.empty:
        print()
        print("Top skip reasons:")
        for reason, count in (
            skips["reason"]
            .value_counts()
            .head(10)
            .items()
        ):
            print(
                f"  {reason:<42} {count}"
            )

    print()
    print(
        f"Trade CSV           : {TRADES_OUTPUT_PATH}"
    )
    print(
        f"Skip CSV            : {SKIPS_OUTPUT_PATH}"
    )

    print()
    print(
        "IMPORTANT: option candles are MARK-price OHLC. "
        "This result is not an executable-fill backtest."
    )
    print(
        "Bid/ask spread, slippage and actual Delta fees "
        "must be added before treating the result as realistic."
    )

    print("=" * 76)


# ============================================================
# MAIN
# ============================================================

if __name__ == "__main__":
    run_backtest()
