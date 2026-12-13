from __future__ import annotations

from dataclasses import dataclass
from datetime import datetime, timezone
from enum import Enum
from typing import Sequence


from btc_options.indicators import (
    IndicatorValues,
    calculate_indicators,
)


# ============================================================
# STOCH RSI MODELS
# ============================================================

@dataclass(frozen=True)
class StochRSIValues:
    raw: float
    k: float
    d: float
    previous_k: float
    previous_d: float


class StochRSISignal(str, Enum):
    CALL = "CALL"
    PUT = "PUT"
    NO_TRADE = "NO_TRADE"


@dataclass(frozen=True)
class StochRSIDecision:
    signal: StochRSISignal
    reason: str
    price: float
    indicators: IndicatorValues
    stoch_rsi: StochRSIValues


# ============================================================
# RSI SERIES - WILDER
# ============================================================

def calculate_rsi_series(
    closes: Sequence[float],
    period: int = 14,
) -> list[float]:
    """
    Return the valid Wilder RSI values.

    The first returned value corresponds to close index `period`.
    """

    if period <= 0:
        raise ValueError("RSI period must be greater than zero")

    if len(closes) < period + 1:
        raise ValueError(
            f"Need at least {period + 1} closes for RSI series"
        )

    gains: list[float] = []
    losses: list[float] = []

    for i in range(1, period + 1):
        change = float(closes[i]) - float(closes[i - 1])
        gains.append(max(change, 0.0))
        losses.append(max(-change, 0.0))

    average_gain = sum(gains) / period
    average_loss = sum(losses) / period

    def to_rsi(avg_gain: float, avg_loss: float) -> float:
        if avg_gain == 0.0 and avg_loss == 0.0:
            return 50.0

        if avg_loss == 0.0:
            return 100.0

        relative_strength = avg_gain / avg_loss

        return 100.0 - (
            100.0 / (1.0 + relative_strength)
        )

    values: list[float] = [
        to_rsi(average_gain, average_loss)
    ]

    for i in range(period + 1, len(closes)):
        change = float(closes[i]) - float(closes[i - 1])

        gain = max(change, 0.0)
        loss = max(-change, 0.0)

        average_gain = (
            (average_gain * (period - 1)) + gain
        ) / period

        average_loss = (
            (average_loss * (period - 1)) + loss
        ) / period

        values.append(
            to_rsi(average_gain, average_loss)
        )

    return values


# ============================================================
# STOCH RSI
# ============================================================

def calculate_stoch_rsi(
    closes: Sequence[float],
    *,
    rsi_period: int = 14,
    stoch_period: int = 14,
    k_smoothing: int = 3,
    d_smoothing: int = 3,
) -> StochRSIValues:
    """
    Standard Stochastic RSI:

        RSI period   = 14
        Stoch period = 14
        K smoothing  = 3
        D smoothing  = 3

    Values are returned on a 0..100 scale.

    This function returns both the current and previous K/D values
    so a true crossover can be detected without look-ahead.
    """

    for name, value in (
        ("rsi_period", rsi_period),
        ("stoch_period", stoch_period),
        ("k_smoothing", k_smoothing),
        ("d_smoothing", d_smoothing),
    ):
        if value <= 0:
            raise ValueError(f"{name} must be greater than zero")

    rsi_values = calculate_rsi_series(
        closes,
        period=rsi_period,
    )

    minimum_rsi_values = (
        stoch_period
        + k_smoothing
        + d_smoothing
    )

    if len(rsi_values) < minimum_rsi_values:
        raise ValueError(
            "Not enough completed candles for Stoch RSI "
            f"(have {len(closes)} closes)"
        )

    raw_values: list[float] = []

    for i in range(stoch_period - 1, len(rsi_values)):
        window = rsi_values[
            i - stoch_period + 1:
            i + 1
        ]

        lowest = min(window)
        highest = max(window)
        current_rsi = rsi_values[i]

        if highest == lowest:
            raw = 50.0
        else:
            raw = (
                (current_rsi - lowest)
                / (highest - lowest)
                * 100.0
            )

        raw_values.append(raw)

    k_values: list[float] = []

    for i in range(k_smoothing - 1, len(raw_values)):
        window = raw_values[
            i - k_smoothing + 1:
            i + 1
        ]

        k_values.append(
            sum(window) / k_smoothing
        )

    d_values: list[float] = []

    for i in range(d_smoothing - 1, len(k_values)):
        window = k_values[
            i - d_smoothing + 1:
            i + 1
        ]

        d_values.append(
            sum(window) / d_smoothing
        )

    if len(d_values) < 2:
        raise ValueError(
            "Need at least two completed Stoch RSI D values "
            "to detect a crossover"
        )

    # Align K with D.
    current_k = k_values[-1]
    previous_k = k_values[-2]

    current_d = d_values[-1]
    previous_d = d_values[-2]

    return StochRSIValues(
        raw=raw_values[-1],
        k=current_k,
        d=current_d,
        previous_k=previous_k,
        previous_d=previous_d,
    )


# ============================================================
# STRATEGY LOGIC
# ============================================================

def evaluate_stoch_rsi_strategy(
    *,
    highs: Sequence[float],
    lows: Sequence[float],
    closes: Sequence[float],
    volumes: Sequence[float],
    timestamps: Sequence[datetime | int | float],
    oversold: float = 20.0,
    overbought: float = 80.0,
    bullish_rsi_min: float = 50.0,
    bullish_rsi_max: float = 70.0,
    bearish_rsi_min: float = 30.0,
    bearish_rsi_max: float = 50.0,
) -> StochRSIDecision:
    """
    Entry-timing strategy using the existing BTC indicators plus Stoch RSI.

    CALL:
        Close > daily UTC VWAP
        EMA9 > EMA20 > EMA50
        RSI in bullish range
        previous K < oversold
        K crosses above D

    PUT:
        Close < daily UTC VWAP
        EMA9 < EMA20 < EMA50
        RSI in bearish range
        previous K > overbought
        K crosses below D

    Otherwise:
        NO_TRADE
    """

    candle_count = len(closes)

    if not (
        len(highs)
        == len(lows)
        == len(volumes)
        == len(timestamps)
        == candle_count
    ):
        raise ValueError(
            "OHLCV and timestamps must have equal lengths"
        )

    if candle_count < 60:
        raise ValueError(
            "Need at least 60 completed candles before evaluation"
        )

    indicators = calculate_indicators(
        highs=highs,
        lows=lows,
        closes=closes,
        volumes=volumes,
        timestamps=timestamps,
    )

    stoch = calculate_stoch_rsi(
        closes,
        rsi_period=14,
        stoch_period=14,
        k_smoothing=3,
        d_smoothing=3,
    )

    price = float(closes[-1])

    bullish_trend = (
        price > indicators.vwap
        and indicators.ema9 > indicators.ema20 > indicators.ema50
        and bullish_rsi_min <= indicators.rsi14 <= bullish_rsi_max
    )

    bearish_trend = (
        price < indicators.vwap
        and indicators.ema9 < indicators.ema20 < indicators.ema50
        and bearish_rsi_min <= indicators.rsi14 <= bearish_rsi_max
    )

    bullish_cross = (
        stoch.previous_k < oversold
        and stoch.previous_k <= stoch.previous_d
        and stoch.k > stoch.d
    )

    bearish_cross = (
        stoch.previous_k > overbought
        and stoch.previous_k >= stoch.previous_d
        and stoch.k < stoch.d
    )

    if bullish_trend and bullish_cross:
        return StochRSIDecision(
            signal=StochRSISignal.CALL,
            reason="BULL_TREND_STOCH_RSI_CROSS_UP",
            price=price,
            indicators=indicators,
            stoch_rsi=stoch,
        )

    if bearish_trend and bearish_cross:
        return StochRSIDecision(
            signal=StochRSISignal.PUT,
            reason="BEAR_TREND_STOCH_RSI_CROSS_DOWN",
            price=price,
            indicators=indicators,
            stoch_rsi=stoch,
        )

    return StochRSIDecision(
        signal=StochRSISignal.NO_TRADE,
        reason="ENTRY_FILTERS_NOT_CONFIRMED",
        price=price,
        indicators=indicators,
        stoch_rsi=stoch,
    )
