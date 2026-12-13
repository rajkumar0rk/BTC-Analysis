from __future__ import annotations

from dataclasses import dataclass
from datetime import datetime, timezone
from typing import Sequence


# ============================================================
# RESULT MODEL
# ============================================================

@dataclass(frozen=True)
class IndicatorValues:
    ema9: float
    ema20: float
    ema50: float

    rsi14: float

    atr14: float
    previous_atr: float

    vwap: float

    ema20_slope: float
    ema50_slope: float

    vwap_crosses: int


# ============================================================
# EMA
# ============================================================

def calculate_ema(
    values: Sequence[float],
    period: int,
) -> float:

    if len(values) < period:
        raise ValueError(
            f"Need at least {period} values for EMA"
        )

    # SMA seed
    ema = (
        sum(values[:period])
        / period
    )

    multiplier = (
        2.0
        / (period + 1)
    )

    for value in values[period:]:

        ema = (
            value * multiplier
            + ema * (1.0 - multiplier)
        )

    return ema


# ============================================================
# EMA SLOPE
# ============================================================

def calculate_ema_slope(
    values: Sequence[float],
    period: int,
    lookback: int = 3,
) -> float:

    required = (
        period + lookback
    )

    if len(values) < required:
        raise ValueError(
            f"Need at least {required} values "
            f"for EMA{period} slope"
        )

    current_ema = calculate_ema(
        values,
        period,
    )

    previous_ema = calculate_ema(
        values[:-lookback],
        period,
    )

    return (
        current_ema
        - previous_ema
    )


# ============================================================
# RSI - WILDER
# ============================================================

def calculate_rsi(
    closes: Sequence[float],
    period: int = 14,
) -> float:

    if len(closes) < period + 1:
        raise ValueError(
            f"Need at least {period + 1} "
            "closes for RSI"
        )

    gains: list[float] = []
    losses: list[float] = []

    for i in range(
        1,
        period + 1,
    ):

        change = (
            closes[i]
            - closes[i - 1]
        )

        gains.append(
            max(
                change,
                0.0,
            )
        )

        losses.append(
            max(
                -change,
                0.0,
            )
        )

    average_gain = (
        sum(gains)
        / period
    )

    average_loss = (
        sum(losses)
        / period
    )

    # Wilder smoothing
    for i in range(
        period + 1,
        len(closes),
    ):

        change = (
            closes[i]
            - closes[i - 1]
        )

        gain = max(
            change,
            0.0,
        )

        loss = max(
            -change,
            0.0,
        )

        average_gain = (
            (
                average_gain
                * (period - 1)
            )
            + gain
        ) / period

        average_loss = (
            (
                average_loss
                * (period - 1)
            )
            + loss
        ) / period

    # Completely flat market
    if (
        average_gain == 0.0
        and average_loss == 0.0
    ):
        return 50.0

    # Only gains
    if average_loss == 0.0:
        return 100.0

    relative_strength = (
        average_gain
        / average_loss
    )

    return (
        100.0
        - (
            100.0
            / (
                1.0
                + relative_strength
            )
        )
    )


# ============================================================
# ATR - WILDER
# ============================================================

def calculate_atr_series(
    highs: Sequence[float],
    lows: Sequence[float],
    closes: Sequence[float],
    period: int = 14,
) -> list[float]:

    if not (
        len(highs)
        == len(lows)
        == len(closes)
    ):
        raise ValueError(
            "highs, lows and closes "
            "must have equal lengths"
        )

    if len(closes) < period + 1:
        raise ValueError(
            f"Need at least {period + 1} "
            "candles for ATR"
        )

    true_ranges: list[float] = []

    for i in range(
        1,
        len(closes),
    ):

        high = highs[i]
        low = lows[i]

        previous_close = (
            closes[i - 1]
        )

        true_range = max(
            high - low,

            abs(
                high
                - previous_close
            ),

            abs(
                low
                - previous_close
            ),
        )

        true_ranges.append(
            true_range
        )

    # Initial ATR = SMA
    first_atr = (
        sum(
            true_ranges[:period]
        )
        / period
    )

    atr_values: list[float] = [
        first_atr
    ]

    previous_atr = (
        first_atr
    )

    # Wilder smoothing
    for true_range in true_ranges[
        period:
    ]:

        current_atr = (
            (
                previous_atr
                * (period - 1)
            )
            + true_range
        ) / period

        atr_values.append(
            current_atr
        )

        previous_atr = (
            current_atr
        )

    return atr_values


# ============================================================
# TIMESTAMP HELPERS
# ============================================================

def timestamp_to_datetime(
    timestamp: datetime | int | float,
) -> datetime:
    """
    Convert timestamp into timezone-aware UTC datetime.

    Supports:

    datetime

    Unix seconds

    Unix milliseconds

    Unix microseconds

    Unix nanoseconds
    """

    if isinstance(
        timestamp,
        datetime,
    ):

        if timestamp.tzinfo is None:

            return timestamp.replace(
                tzinfo=timezone.utc
            )

        return timestamp.astimezone(
            timezone.utc
        )

    value = float(
        timestamp
    )

    # Nanoseconds
    if value > 1e17:
        value /= 1_000_000_000

    # Microseconds
    elif value > 1e14:
        value /= 1_000_000

    # Milliseconds
    elif value > 1e11:
        value /= 1_000

    return datetime.fromtimestamp(
        value,
        tz=timezone.utc,
    )


# ============================================================
# STANDARD VWAP
# ============================================================

def calculate_vwap(
    highs: Sequence[float],
    lows: Sequence[float],
    closes: Sequence[float],
    volumes: Sequence[float],
) -> float:
    """
    Calculate VWAP using all supplied candles.

    Normally the strategy should instead use
    calculate_daily_vwap().
    """

    if not (
        len(highs)
        == len(lows)
        == len(closes)
        == len(volumes)
    ):
        raise ValueError(
            "OHLCV data must have equal lengths"
        )

    price_volume = 0.0
    total_volume = 0.0

    for (
        high,
        low,
        close,
        volume,
    ) in zip(
        highs,
        lows,
        closes,
        volumes,
    ):

        typical_price = (
            high
            + low
            + close
        ) / 3.0

        price_volume += (
            typical_price
            * volume
        )

        total_volume += (
            volume
        )

    if total_volume <= 0.0:
        raise ValueError(
            "Cannot calculate VWAP "
            "with zero volume"
        )

    return (
        price_volume
        / total_volume
    )


# ============================================================
# DAILY UTC VWAP
# ============================================================

def calculate_daily_vwap(
    highs: Sequence[float],
    lows: Sequence[float],
    closes: Sequence[float],
    volumes: Sequence[float],
    timestamps: Sequence[
        datetime | int | float
    ],
) -> float:
    """
    Calculate BTC VWAP for the CURRENT UTC day.

    Example:

        2026-08-10 00:00 UTC
                    ↓
              VWAP RESET

        00:05
        00:10
        ...
        23:55

        2026-08-11 00:00 UTC
                    ↓
              VWAP RESET
    """

    if not (
        len(highs)
        == len(lows)
        == len(closes)
        == len(volumes)
        == len(timestamps)
    ):
        raise ValueError(
            "OHLCV and timestamps must "
            "have equal lengths"
        )

    if not timestamps:
        raise ValueError(
            "No timestamps supplied"
        )

    current_datetime = (
        timestamp_to_datetime(
            timestamps[-1]
        )
    )

    current_date = (
        current_datetime.date()
    )

    price_volume = 0.0
    total_volume = 0.0

    for (
        high,
        low,
        close,
        volume,
        timestamp,
    ) in zip(
        highs,
        lows,
        closes,
        volumes,
        timestamps,
    ):

        candle_datetime = (
            timestamp_to_datetime(
                timestamp
            )
        )

        if (
            candle_datetime.date()
            != current_date
        ):
            continue

        typical_price = (
            high
            + low
            + close
        ) / 3.0

        price_volume += (
            typical_price
            * volume
        )

        total_volume += (
            volume
        )

    if total_volume <= 0.0:
        raise ValueError(
            "Cannot calculate daily VWAP "
            "with zero volume"
        )

    return (
        price_volume
        / total_volume
    )


# ============================================================
# ROLLING 24-HOUR FALLBACK VWAP
# ============================================================

def calculate_recent_vwap(
    highs: Sequence[float],
    lows: Sequence[float],
    closes: Sequence[float],
    volumes: Sequence[float],
    candles: int = 288,
) -> float:
    """
    Fallback when timestamps have not yet been provided.

    288 x 5-minute candles = approximately 24 hours.

    This is NOT the final preferred calculation.

    Once Nautilus timestamps are passed, daily UTC VWAP
    will be used automatically.
    """

    start = max(
        0,
        len(closes) - candles,
    )

    return calculate_vwap(
        highs[start:],
        lows[start:],
        closes[start:],
        volumes[start:],
    )


# ============================================================
# DAILY VWAP SERIES
# ============================================================

def build_daily_vwap_series(
    highs: Sequence[float],
    lows: Sequence[float],
    closes: Sequence[float],
    volumes: Sequence[float],
    timestamps: Sequence[
        datetime | int | float
    ],
) -> list[float]:
    """
    Build VWAP for every candle with a UTC reset at midnight.

    Used primarily for detecting VWAP crosses.
    """

    if not (
        len(highs)
        == len(lows)
        == len(closes)
        == len(volumes)
        == len(timestamps)
    ):
        raise ValueError(
            "OHLCV and timestamps must "
            "have equal lengths"
        )

    results: list[float] = []

    current_date = None

    cumulative_price_volume = 0.0
    cumulative_volume = 0.0

    for (
        high,
        low,
        close,
        volume,
        timestamp,
    ) in zip(
        highs,
        lows,
        closes,
        volumes,
        timestamps,
    ):

        candle_datetime = (
            timestamp_to_datetime(
                timestamp
            )
        )

        candle_date = (
            candle_datetime.date()
        )

        # -----------------------------------------------
        # UTC daily VWAP reset
        # -----------------------------------------------

        if candle_date != current_date:

            current_date = (
                candle_date
            )

            cumulative_price_volume = (
                0.0
            )

            cumulative_volume = (
                0.0
            )

        typical_price = (
            high
            + low
            + close
        ) / 3.0

        cumulative_price_volume += (
            typical_price
            * volume
        )

        cumulative_volume += (
            volume
        )

        if cumulative_volume <= 0.0:

            results.append(
                typical_price
            )

        else:

            results.append(
                cumulative_price_volume
                / cumulative_volume
            )

    return results


# ============================================================
# VWAP CROSS COUNT - DAILY
# ============================================================

def count_daily_vwap_crosses(
    closes: Sequence[float],
    highs: Sequence[float],
    lows: Sequence[float],
    volumes: Sequence[float],
    timestamps: Sequence[
        datetime | int | float
    ],
    lookback: int = 10,
) -> int:
    """
    Count how often price crossed DAILY UTC VWAP
    during recent candles.

    Crosses from the previous UTC session are ignored.
    """

    if not (
        len(highs)
        == len(lows)
        == len(closes)
        == len(volumes)
        == len(timestamps)
    ):
        raise ValueError(
            "OHLCV and timestamps must "
            "have equal lengths"
        )

    if len(closes) < 2:
        return 0

    vwap_series = (
        build_daily_vwap_series(
            highs=highs,
            lows=lows,
            closes=closes,
            volumes=volumes,
            timestamps=timestamps,
        )
    )

    current_date = (
        timestamp_to_datetime(
            timestamps[-1]
        ).date()
    )

    # Only current UTC session
    session_indexes: list[int] = []

    for i, timestamp in enumerate(
        timestamps
    ):

        candle_date = (
            timestamp_to_datetime(
                timestamp
            ).date()
        )

        if candle_date == current_date:

            session_indexes.append(
                i
            )

    if len(session_indexes) < 2:
        return 0

    session_indexes = (
        session_indexes[-lookback:]
    )

    previous_side: bool | None = None

    crosses = 0

    for index in session_indexes:

        close = closes[index]

        vwap = (
            vwap_series[index]
        )

        current_side = (
            close > vwap
        )

        if previous_side is not None:

            if (
                current_side
                != previous_side
            ):
                crosses += 1

        previous_side = (
            current_side
        )

    return crosses


# ============================================================
# FALLBACK VWAP CROSS COUNT
# ============================================================

def count_recent_vwap_crosses(
    closes: Sequence[float],
    highs: Sequence[float],
    lows: Sequence[float],
    volumes: Sequence[float],
    lookback: int = 10,
) -> int:
    """
    Used only until timestamps are wired into Nautilus.

    This prevents using the entire month-long VWAP.
    """

    if len(closes) < 2:
        return 0

    start = max(
        0,
        len(closes) - lookback,
    )

    previous_side: bool | None = None

    crosses = 0

    for i in range(
        start,
        len(closes),
    ):

        history_start = max(
            0,
            i - 287,
        )

        vwap = calculate_vwap(
            highs[
                history_start:
                i + 1
            ],
            lows[
                history_start:
                i + 1
            ],
            closes[
                history_start:
                i + 1
            ],
            volumes[
                history_start:
                i + 1
            ],
        )

        current_side = (
            closes[i] > vwap
        )

        if previous_side is not None:

            if (
                current_side
                != previous_side
            ):
                crosses += 1

        previous_side = (
            current_side
        )

    return crosses


# ============================================================
# MAIN INDICATOR FUNCTION
# ============================================================

def calculate_indicators(
    highs: Sequence[float],
    lows: Sequence[float],
    closes: Sequence[float],
    volumes: Sequence[float],
    timestamps: Sequence[
        datetime | int | float
    ]
    | None = None,
) -> IndicatorValues:

    if not (
        len(highs)
        == len(lows)
        == len(closes)
        == len(volumes)
    ):
        raise ValueError(
            "OHLCV lists must have "
            "equal lengths"
        )

    if len(closes) < 60:
        raise ValueError(
            "Need at least 60 completed "
            "candles before indicators"
        )

    # ========================================================
    # EMA
    # ========================================================

    ema9 = calculate_ema(
        closes,
        9,
    )

    ema20 = calculate_ema(
        closes,
        20,
    )

    ema50 = calculate_ema(
        closes,
        50,
    )

    # ========================================================
    # RSI
    # ========================================================

    rsi14 = calculate_rsi(
        closes,
        14,
    )

    # ========================================================
    # ATR
    # ========================================================

    atr_values = (
        calculate_atr_series(
            highs,
            lows,
            closes,
            14,
        )
    )

    atr14 = (
        atr_values[-1]
    )

    if len(atr_values) >= 2:

        previous_atr = (
            atr_values[-2]
        )

    else:

        previous_atr = (
            atr14
        )

    # ========================================================
    # VWAP
    # ========================================================

    if timestamps is not None:

        if len(timestamps) != len(
            closes
        ):
            raise ValueError(
                "timestamps and candles "
                "must have equal lengths"
            )

        # True UTC daily reset
        vwap = calculate_daily_vwap(
            highs=highs,
            lows=lows,
            closes=closes,
            volumes=volumes,
            timestamps=timestamps,
        )

        vwap_crosses = (
            count_daily_vwap_crosses(
                highs=highs,
                lows=lows,
                closes=closes,
                volumes=volumes,
                timestamps=timestamps,
                lookback=10,
            )
        )

    else:

        # Temporary backward-compatible fallback.
        #
        # Much better than month-long cumulative VWAP,
        # but next file will provide timestamps.
        vwap = calculate_recent_vwap(
            highs=highs,
            lows=lows,
            closes=closes,
            volumes=volumes,
            candles=288,
        )

        vwap_crosses = (
            count_recent_vwap_crosses(
                highs=highs,
                lows=lows,
                closes=closes,
                volumes=volumes,
                lookback=10,
            )
        )

    # ========================================================
    # EMA SLOPES
    # ========================================================

    ema20_slope = (
        calculate_ema_slope(
            closes,
            20,
            3,
        )
    )

    ema50_slope = (
        calculate_ema_slope(
            closes,
            50,
            3,
        )
    )

    # ========================================================
    # RESULT
    # ========================================================

    return IndicatorValues(
        ema9=ema9,
        ema20=ema20,
        ema50=ema50,

        rsi14=rsi14,

        atr14=atr14,
        previous_atr=previous_atr,

        vwap=vwap,

        ema20_slope=ema20_slope,
        ema50_slope=ema50_slope,

        vwap_crosses=vwap_crosses,
    )


# ============================================================
# TEST
# ============================================================

if __name__ == "__main__":

    candle_count = 100

    # Start near midnight so the test includes
    # a UTC daily reset.
    start_timestamp = datetime(
        2026,
        8,
        1,
        20,
        0,
        tzinfo=timezone.utc,
    )

    timestamps = [
        start_timestamp.timestamp()
        + (
            i
            * 5
            * 60
        )
        for i in range(
            candle_count
        )
    ]

    closes = [
        100_000.0
        + (
            i * 40.0
        )
        for i in range(
            candle_count
        )
    ]

    highs = [
        close + 150.0
        for close in closes
    ]

    lows = [
        close - 150.0
        for close in closes
    ]

    volumes = [
        100.0
        + (i % 10)
        for i in range(
            candle_count
        )
    ]

    result = calculate_indicators(
        highs=highs,
        lows=lows,
        closes=closes,
        volumes=volumes,
        timestamps=timestamps,
    )

    print()
    print(
        "========================================"
    )

    print(
        "BTC INDICATOR TEST"
    )

    print(
        "========================================"
    )

    print(
        f"EMA9          : {result.ema9:.2f}"
    )

    print(
        f"EMA20         : {result.ema20:.2f}"
    )

    print(
        f"EMA50         : {result.ema50:.2f}"
    )

    print(
        f"RSI14         : {result.rsi14:.2f}"
    )

    print(
        f"ATR14         : {result.atr14:.2f}"
    )

    print(
        f"Previous ATR  : "
        f"{result.previous_atr:.2f}"
    )

    print(
        f"Daily VWAP    : {result.vwap:.2f}"
    )

    print(
        f"EMA20 slope   : "
        f"{result.ema20_slope:.2f}"
    )

    print(
        f"EMA50 slope   : "
        f"{result.ema50_slope:.2f}"
    )

    print(
        f"VWAP crosses  : "
        f"{result.vwap_crosses}"
    )

    print(
        "========================================"
    )
