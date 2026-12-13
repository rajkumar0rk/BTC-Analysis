from __future__ import annotations

import argparse
from decimal import Decimal
from pathlib import Path

import pandas as pd

from nautilus_trader.backtest import BacktestEngine
from nautilus_trader.common import LogLevel
from nautilus_trader.config import BacktestEngineConfig, LoggerConfig
from nautilus_trader.model import (
    AccountType,
    Bar,
    BarType,
    CryptoPerpetual,
    Currency,
    InstrumentId,
    Money,
    OmsType,
    Price,
    Quantity,
    Symbol,
    Venue,
)

from btc_options.stoch_rsi_strategy import (
    BTCStochRSIConfig,
    BTCStochRSIStrategy,
)


# ============================================================
# PROJECT PATHS
# ============================================================

PROJECT_ROOT = Path(__file__).resolve().parent.parent

DEFAULT_CSV_PATH = (
    PROJECT_ROOT
    / "data"
    / "btc"
    / "btc_5m.csv"
)

DEFAULT_OUTPUT_PATH = (
    PROJECT_ROOT
    / "backtests"
    / "stoch_rsi_signals.csv"
)



# ============================================================
# DATA SETTINGS
# ============================================================

BAR_MINUTES = 5

# Delta historical timestamps are treated as candle OPEN time.
# Example:
#   CSV timestamp 10:00
#   candle        10:00 -> 10:05
#   Nautilus sees completed candle at 10:05
CSV_TIMESTAMP_IS_OPEN = True


# ============================================================
# STOCH RSI STRATEGY SETTINGS
# ============================================================

MINIMUM_CANDLES = 60

STOCH_OVERSOLD = 20.0
STOCH_OVERBOUGHT = 80.0

BULLISH_RSI_MIN = 50.0
BULLISH_RSI_MAX = 70.0

BEARISH_RSI_MIN = 30.0
BEARISH_RSI_MAX = 50.0


# ============================================================
# DELTA VENUE / CURRENCIES
# ============================================================

DELTA = Venue("DELTA")

BTC = Currency.from_str("BTC")
USD = Currency.from_str("USD")
INR = Currency.from_str("INR")


# ============================================================
# DELTA BTCUSD PERPETUAL
# ============================================================

BTCUSD = CryptoPerpetual(
    instrument_id=InstrumentId.from_str(
        "BTCUSD.DELTA"
    ),
    raw_symbol=Symbol(
        "BTCUSD"
    ),
    base_currency=BTC,
    quote_currency=USD,
    settlement_currency=INR,
    is_inverse=False,

    price_precision=1,
    size_precision=3,

    price_increment=Price.from_str(
        "0.5"
    ),
    size_increment=Quantity.from_str(
        "0.001"
    ),
    multiplier=Quantity.from_str(
        "1"
    ),
    lot_size=Quantity.from_str(
        "0.001"
    ),

    margin_init=Decimal(
        "0.005"
    ),
    margin_maint=Decimal(
        "0.0025"
    ),

    maker_fee=Decimal(
        "0.0002"
    ),
    taker_fee=Decimal(
        "0.0005"
    ),

    ts_event=0,
    ts_init=0,
)


# ============================================================
# NAUTILUS BAR TYPE
# ============================================================

BAR_TYPE = BarType.from_str(
    "BTCUSD.DELTA-5-MINUTE-LAST-EXTERNAL"
)


# ============================================================
# LOAD DELTA CSV
# ============================================================

def load_delta_csv(csv_path: Path) -> pd.DataFrame:
    if not csv_path.exists():
        raise FileNotFoundError(
            "\nDelta BTC CSV not found.\n\n"
            f"Expected:\n{csv_path}\n"
        )

    print()
    print("=" * 72)
    print("LOADING DELTA BTCUSD 5-MINUTE DATA")
    print("=" * 72)
    print(f"File: {csv_path}")

    df = pd.read_csv(
        csv_path
    )

    df.columns = [
        column.strip().lower()
        for column in df.columns
    ]

    required_columns = {
        "timestamp",
        "open",
        "high",
        "low",
        "close",
        "volume",
    }

    missing_columns = (
        required_columns
        - set(df.columns)
    )

    if missing_columns:
        raise ValueError(
            "CSV is missing columns: "
            f"{sorted(missing_columns)}"
        )

    df["timestamp"] = pd.to_datetime(
        df["timestamp"],
        utc=True,
        errors="raise",
    )

    df = df.set_index(
        "timestamp"
    )

    numeric_columns = [
        "open",
        "high",
        "low",
        "close",
        "volume",
    ]

    for column in numeric_columns:
        df[column] = pd.to_numeric(
            df[column],
            errors="raise",
        )

    df = df.sort_index()

    duplicates = int(
        df.index.duplicated().sum()
    )

    if duplicates > 0:
        print(
            f"Removing {duplicates} duplicate candles"
        )

        df = df[
            ~df.index.duplicated(
                keep="last"
            )
        ]

    before = len(df)

    df = df.dropna(
        subset=numeric_columns
    )

    removed = (
        before - len(df)
    )

    if removed > 0:
        print(
            f"Removed {removed} invalid rows"
        )

    if len(df) < MINIMUM_CANDLES:
        raise ValueError(
            f"At least {MINIMUM_CANDLES} BTC candles are required. "
            f"Found only {len(df)}."
        )

    invalid_high = (
        df["high"]
        < df[
            [
                "open",
                "close",
                "low",
            ]
        ].max(axis=1)
    )

    invalid_low = (
        df["low"]
        > df[
            [
                "open",
                "close",
                "high",
            ]
        ].min(axis=1)
    )

    if invalid_high.any():
        raise ValueError(
            "CSV contains invalid HIGH values"
        )

    if invalid_low.any():
        raise ValueError(
            "CSV contains invalid LOW values"
        )

    if (
        df["volume"] < 0
    ).any():
        raise ValueError(
            "CSV contains negative volume"
        )

    print(f"Candles : {len(df)}")
    print(f"Start   : {df.index[0]}")
    print(f"End     : {df.index[-1]}")
    print("=" * 72)

    return df


# ============================================================
# CHECK DATA GAPS
# ============================================================

def check_data_gaps(
    df: pd.DataFrame,
) -> int:
    if len(df) < 2:
        return 0

    expected = pd.Timedelta(
        minutes=BAR_MINUTES
    )

    differences = (
        df.index.to_series().diff()
    )

    gaps = differences[
        differences.notna()
        & (
            differences != expected
        )
    ]

    if len(gaps) == 0:
        print("Data gaps: 0")
        return 0

    print()
    print(
        f"WARNING: {len(gaps)} data gaps found"
    )

    for timestamp, difference in gaps.head(
        10
    ).items():
        print(
            f"Gap ending at {timestamp}: {difference}"
        )

    return len(gaps)


# ============================================================
# DATAFRAME -> NAUTILUS BARS
# ============================================================

def dataframe_to_bars(
    df: pd.DataFrame,
) -> list[Bar]:
    bars: list[Bar] = []

    for timestamp, row in df.iterrows():
        bar_timestamp = timestamp

        if CSV_TIMESTAMP_IS_OPEN:
            bar_timestamp = (
                timestamp
                + pd.Timedelta(
                    minutes=BAR_MINUTES
                )
            )

        ts_ns = int(
            bar_timestamp.value
        )

        bar = Bar(
            bar_type=BAR_TYPE,
            open=Price(
                float(row["open"]),
                precision=BTCUSD.price_precision,
            ),
            high=Price(
                float(row["high"]),
                precision=BTCUSD.price_precision,
            ),
            low=Price(
                float(row["low"]),
                precision=BTCUSD.price_precision,
            ),
            close=Price(
                float(row["close"]),
                precision=BTCUSD.price_precision,
            ),
            volume=Quantity(
                float(row["volume"]),
                precision=BTCUSD.size_precision,
            ),
            ts_event=ts_ns,
            ts_init=ts_ns,
        )

        bars.append(
            bar
        )

    if not bars:
        raise RuntimeError(
            "No Nautilus bars were created"
        )

    return bars


# ============================================================
# EXPORT SIGNALS
# ============================================================

def export_signals(
    strategy: BTCStochRSIStrategy,
    output_path: Path,
) -> None:
    rows = strategy.signal_history

    if not rows:
        print()
        print(
            "No CALL/PUT signals were generated, "
            "so no signal CSV was written."
        )
        return

    output_df = pd.DataFrame(
        rows
    )

    output_path.parent.mkdir(
        parents=True,
        exist_ok=True,
    )

    output_df.to_csv(
        output_path,
        index=False,
    )

    print()
    print(
        f"Signals CSV       : {output_path}"
    )


# ============================================================
# PRINT CONFIG
# ============================================================

def print_configuration() -> None:
    print()
    print("=" * 72)
    print("BTC STOCH RSI BACKTEST CONFIGURATION")
    print("=" * 72)

    print("Exchange          : Delta Exchange India")
    print("Signal instrument : BTCUSD")
    print("Timeframe         : 5 minutes")
    print("Orders            : DISABLED")
    print()

    print("Stoch RSI         : 14, 14, 3, 3")
    print(
        f"Oversold / Bought : "
        f"{STOCH_OVERSOLD:.0f} / "
        f"{STOCH_OVERBOUGHT:.0f}"
    )

    print(
        f"Bull RSI filter   : "
        f"{BULLISH_RSI_MIN:.0f} - "
        f"{BULLISH_RSI_MAX:.0f}"
    )

    print(
        f"Bear RSI filter   : "
        f"{BEARISH_RSI_MIN:.0f} - "
        f"{BEARISH_RSI_MAX:.0f}"
    )

    print()
    print(
        "CALL              : "
        "Price > VWAP, EMA9 > EMA20 > EMA50, "
        "RSI bullish, Stoch RSI cross up"
    )

    print(
        "PUT               : "
        "Price < VWAP, EMA9 < EMA20 < EMA50, "
        "RSI bearish, Stoch RSI cross down"
    )

    print("=" * 72)


# ============================================================
# RUN BACKTEST
# ============================================================

def run_backtest(
    *,
    csv_path: Path,
    output_path: Path,
    dataset_tag: str,
) -> None:
    print_configuration()

    print()
    print(f"Dataset tag       : {dataset_tag}")
    print(f"BTC input         : {csv_path}")
    print(f"Signal output     : {output_path}")

    df = load_delta_csv(
        csv_path
    )

    check_data_gaps(
        df
    )

    print()
    print(
        "Converting Delta candles to Nautilus bars..."
    )

    bars = dataframe_to_bars(
        df
    )

    print(
        f"Nautilus bars created: {len(bars)}"
    )

    engine = BacktestEngine(
        config=BacktestEngineConfig(
            logging=LoggerConfig(
                stdout_level=LogLevel.INFO,
            ),
        ),
    )

    try:
        engine.add_venue(
            venue=DELTA,
            oms_type=OmsType.NETTING,
            account_type=AccountType.MARGIN,
            base_currency=INR,
            starting_balances=[
                Money.from_str(
                    "1000000 INR"
                )
            ],
        )

        engine.add_instrument(
            BTCUSD
        )

        engine.add_data(
            bars
        )

        strategy = BTCStochRSIStrategy(
            config=BTCStochRSIConfig(
                instrument_id=BTCUSD.id,
                bar_type=BAR_TYPE,
                minimum_candles=MINIMUM_CANDLES,
                oversold=STOCH_OVERSOLD,
                overbought=STOCH_OVERBOUGHT,
                bullish_rsi_min=BULLISH_RSI_MIN,
                bullish_rsi_max=BULLISH_RSI_MAX,
                bearish_rsi_min=BEARISH_RSI_MIN,
                bearish_rsi_max=BEARISH_RSI_MAX,
            )
        )

        engine.add_strategy(
            strategy
        )

        print()
        print("=" * 72)
        print("STARTING BTC STOCH RSI NAUTILUS BACKTEST")
        print("=" * 72)
        print()

        engine.run()

        evaluated_bars = (
            strategy.call_signals
            + strategy.put_signals
            + strategy.no_trade_bars
        )

        print()
        print("=" * 72)
        print("BTC STOCH RSI SIGNAL RESULTS")
        print("=" * 72)

        print(
            f"Total Bars        : {strategy.total_bars}"
        )

        print(
            f"Evaluated Bars    : {evaluated_bars}"
        )

        print(
            f"CALL Signals      : {strategy.call_signals}"
        )

        print(
            f"PUT Signals       : {strategy.put_signals}"
        )

        print(
            f"No Trade Bars     : {strategy.no_trade_bars}"
        )

        total_signals = (
            strategy.call_signals
            + strategy.put_signals
        )

        print(
            f"Total Entries     : {total_signals}"
        )

        if evaluated_bars > 0:
            signal_rate = (
                total_signals
                / evaluated_bars
                * 100.0
            )

            print(
                f"Signal Rate       : {signal_rate:.4f}%"
            )

        if total_signals > 0:
            call_pct = (
                strategy.call_signals
                / total_signals
                * 100.0
            )

            put_pct = (
                strategy.put_signals
                / total_signals
                * 100.0
            )

            print(
                f"CALL Share        : {call_pct:.2f}%"
            )

            print(
                f"PUT Share         : {put_pct:.2f}%"
            )

        print("=" * 72)

        export_signals(
            strategy,
            output_path,
        )

        print()
        print(
            "NOTE: This runner tests ENTRY SIGNALS only."
        )

        print(
            "It does not yet buy historical option contracts "
            "or calculate option P&L."
        )

    finally:
        engine.dispose()


# ============================================================
# CLI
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


def parse_args() -> argparse.Namespace:
    parser = argparse.ArgumentParser(
        description=(
            "Generate frozen BTC Stoch RSI entry signals "
            "from any BTC 5-minute CSV."
        )
    )

    parser.add_argument(
        "--btc",
        default=str(
            DEFAULT_CSV_PATH
        ),
        help=(
            "BTC 5-minute CSV. Required columns: "
            "timestamp, open, high, low, close, volume."
        ),
    )

    parser.add_argument(
        "--output",
        default=str(
            DEFAULT_OUTPUT_PATH
        ),
        help=(
            "Destination CSV for generated CALL/PUT signals."
        ),
    )

    parser.add_argument(
        "--tag",
        default="current",
        help=(
            "Human-readable dataset label, e.g. 2026-07."
        ),
    )

    return parser.parse_args()


# ============================================================
# MAIN
# ============================================================

if __name__ == "__main__":
    args = parse_args()

    run_backtest(
        csv_path=resolve_project_path(
            args.btc
        ),
        output_path=resolve_project_path(
            args.output
        ),
        dataset_tag=args.tag,
    )
