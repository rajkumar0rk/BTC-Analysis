from __future__ import annotations

from dataclasses import dataclass
from datetime import datetime, timezone
from enum import Enum
from typing import Sequence

from nautilus_trader.config import StrategyConfig
from nautilus_trader.model import Bar, BarType, InstrumentId
from nautilus_trader.trading import Strategy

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


# ============================================================
# NAUTILUS CONFIG
# ============================================================

class BTCStochRSIConfig(StrategyConfig):

    def __init__(
        self,
        *,
        instrument_id: InstrumentId,
        bar_type: BarType,
        minimum_candles: int = 60,
        oversold: float = 20.0,
        overbought: float = 80.0,
        bullish_rsi_min: float = 50.0,
        bullish_rsi_max: float = 70.0,
        bearish_rsi_min: float = 30.0,
        bearish_rsi_max: float = 50.0,
        **_kwargs: object,
    ) -> None:
        super().__init__()

        self.instrument_id = instrument_id
        self.bar_type = bar_type
        self.minimum_candles = minimum_candles

        self.oversold = oversold
        self.overbought = overbought

        self.bullish_rsi_min = bullish_rsi_min
        self.bullish_rsi_max = bullish_rsi_max

        self.bearish_rsi_min = bearish_rsi_min
        self.bearish_rsi_max = bearish_rsi_max


# ============================================================
# NAUTILUS STRATEGY
# ============================================================

class BTCStochRSIStrategy(Strategy):
    """
    Signal-only Nautilus strategy.

    It DOES NOT submit live/paper orders.

    It uses completed BTC bars and records CALL / PUT entry signals.
    This keeps the new experiment isolated from your existing strategy.
    """

    def __init__(
        self,
        config: BTCStochRSIConfig,
    ) -> None:
        super().__init__(config)

        self.timestamps: list[datetime] = []
        self.highs: list[float] = []
        self.lows: list[float] = []
        self.closes: list[float] = []
        self.volumes: list[float] = []

        self.latest_decision: StochRSIDecision | None = None

        self.total_bars = 0
        self.call_signals = 0
        self.put_signals = 0
        self.no_trade_bars = 0

        # Useful for a backtest runner to export later.
        self.signal_history: list[dict[str, object]] = []

    def on_start(self) -> None:
        instrument = self.cache.instrument(
            self.config.instrument_id
        )

        if instrument is None:
            self.log.error(
                f"Instrument not found: {self.config.instrument_id}"
            )
            self.stop()
            return

        self.log.info(
            "========================================"
        )
        self.log.info(
            "BTC STOCH RSI STRATEGY STARTED"
        )
        self.log.info(
            f"Instrument : {self.config.instrument_id}"
        )
        self.log.info(
            f"Bar Type   : {self.config.bar_type}"
        )
        self.log.info(
            "Orders     : DISABLED"
        )
        self.log.info(
            "Stoch RSI  : 14,14,3,3"
        )
        self.log.info(
            f"Levels     : "
            f"{self.config.oversold:.0f}/"
            f"{self.config.overbought:.0f}"
        )
        self.log.info(
            "========================================"
        )

        self.subscribe_bars(
            self.config.bar_type
        )

    def on_bar(
        self,
        bar: Bar,
    ) -> None:
        self.total_bars += 1

        timestamp = datetime.fromtimestamp(
            bar.ts_event / 1_000_000_000,
            tz=timezone.utc,
        )

        self.timestamps.append(timestamp)
        self.highs.append(float(bar.high))
        self.lows.append(float(bar.low))
        self.closes.append(float(bar.close))
        self.volumes.append(float(bar.volume))

        if len(self.closes) < self.config.minimum_candles:
            return

        try:
            decision = evaluate_stoch_rsi_strategy(
                highs=self.highs,
                lows=self.lows,
                closes=self.closes,
                volumes=self.volumes,
                timestamps=self.timestamps,
                oversold=self.config.oversold,
                overbought=self.config.overbought,
                bullish_rsi_min=self.config.bullish_rsi_min,
                bullish_rsi_max=self.config.bullish_rsi_max,
                bearish_rsi_min=self.config.bearish_rsi_min,
                bearish_rsi_max=self.config.bearish_rsi_max,
            )
        except Exception as exc:
            self.log.error(
                f"Stoch RSI evaluation failed: {exc}"
            )
            return

        self.latest_decision = decision

        if decision.signal == StochRSISignal.CALL:
            self.call_signals += 1
            self._record_signal(
                timestamp=timestamp,
                decision=decision,
            )

        elif decision.signal == StochRSISignal.PUT:
            self.put_signals += 1
            self._record_signal(
                timestamp=timestamp,
                decision=decision,
            )

        else:
            self.no_trade_bars += 1

    def _record_signal(
        self,
        *,
        timestamp: datetime,
        decision: StochRSIDecision,
    ) -> None:
        indicators = decision.indicators
        stoch = decision.stoch_rsi

        self.signal_history.append(
            {
                "timestamp": timestamp.isoformat(),
                "signal": decision.signal.value,
                "price": decision.price,
                "vwap": indicators.vwap,
                "ema9": indicators.ema9,
                "ema20": indicators.ema20,
                "ema50": indicators.ema50,
                "rsi14": indicators.rsi14,
                "stoch_raw": stoch.raw,
                "stoch_k": stoch.k,
                "stoch_d": stoch.d,
                "previous_k": stoch.previous_k,
                "previous_d": stoch.previous_d,
                "reason": decision.reason,
            }
        )

        self.log.info("")
        self.log.info(
            "========================================"
        )
        self.log.info(
            f"STOCH RSI {decision.signal.value} SIGNAL"
        )
        self.log.info(
            "========================================"
        )
        self.log.info(
            f"Timestamp : {timestamp.isoformat()}"
        )
        self.log.info(
            f"BTC Price : {decision.price:.2f}"
        )
        self.log.info(
            f"VWAP      : {indicators.vwap:.2f}"
        )
        self.log.info(
            f"EMA       : "
            f"{indicators.ema9:.2f} / "
            f"{indicators.ema20:.2f} / "
            f"{indicators.ema50:.2f}"
        )
        self.log.info(
            f"RSI14     : {indicators.rsi14:.2f}"
        )
        self.log.info(
            f"Stoch K   : "
            f"{stoch.previous_k:.2f} -> {stoch.k:.2f}"
        )
        self.log.info(
            f"Stoch D   : "
            f"{stoch.previous_d:.2f} -> {stoch.d:.2f}"
        )
        self.log.info(
            f"Reason    : {decision.reason}"
        )
        self.log.info(
            "========================================"
        )

    def on_stop(self) -> None:
        self.log.info("")
        self.log.info(
            "========================================"
        )
        self.log.info(
            "BTC STOCH RSI BACKTEST FINISHED"
        )
        self.log.info(
            "========================================"
        )
        self.log.info(
            f"Total Bars   : {self.total_bars}"
        )
        self.log.info(
            f"CALL Signals : {self.call_signals}"
        )
        self.log.info(
            f"PUT Signals  : {self.put_signals}"
        )
        self.log.info(
            f"No Trade Bars: {self.no_trade_bars}"
        )
        self.log.info(
            "========================================"
        )

        self.unsubscribe_bars(
            self.config.bar_type
        )

    def on_reset(self) -> None:
        self.timestamps.clear()
        self.highs.clear()
        self.lows.clear()
        self.closes.clear()
        self.volumes.clear()

        self.latest_decision = None

        self.total_bars = 0
        self.call_signals = 0
        self.put_signals = 0
        self.no_trade_bars = 0

        self.signal_history.clear()
