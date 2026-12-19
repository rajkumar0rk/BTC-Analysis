# src/btc_analysis/strategies/rsi_reversal.py
from decimal import Decimal as D
from btc_analysis.contracts import Timeframe
from btc_analysis.indicators import spec
from btc_analysis.strategy import PythonStrategy


class RSIReversalScalp(PythonStrategy):
    """Deep‑RSI reversal scalp (1m or 5m) – illustrative, not a validated strategy."""

    def __init__(self, timeframe=Timeframe(60)):  # 60 seconds = 1m
        super().__init__()
        self.tf = timeframe

    def indicators(self):
        return (
            spec("rsi", self.tf, period=14),
            spec("atr", self.tf, period=14),
            # Optional trend filter for 5m – uncomment if you want it.
            # spec("ema", self.tf, period=200),
        )

    def on_signal(self, ctx):
        rsi_now = ctx.indicator("rsi", self.tf, {"period": 14})
        rsi_prev = ctx.indicator_history("rsi", self.tf, {"period": 14}, 2)
        atr = ctx.indicator("atr", self.tf, {"period": 14})

        # Warmup: indicators can be None during the first bars.
        if rsi_now is None or atr is None or len(rsi_prev) < 2:
            return

        rsi_prev_1 = rsi_prev[-2]  # the bar before the current completed bar

        # ---- Long condition ----
        oversold_extreme = rsi_prev_1 is not None and rsi_prev_1 <= 30
        rsi_turning_up = rsi_prev_1 is not None and rsi_now > rsi_prev_1

        if oversold_extreme and rsi_turning_up:
            price = ctx.close
            stop = price - atr * D("1.5")
            target = price + atr * D("2.5")
            qty = ctx.quantity_for_notional(ctx.equity * D("0.5"), price)
            if qty > 0:
                self.buy(ctx, qty, "rsi_long")
                self.stop_loss(ctx, stop, "long_sl")
                self.take_profit(ctx, target, "long_tp")

        # ---- Short condition ----
        overbought_extreme = rsi_prev_1 is not None and rsi_prev_1 >= 70
        rsi_turning_down = rsi_prev_1 is not None and rsi_now < rsi_prev_1

        if overbought_extreme and rsi_turning_down:
            price = ctx.close
            stop = price + atr * D("1.5")
            target = price - atr * D("2.5")
            qty = ctx.quantity_for_notional(ctx.equity * D("0.5"), price)
            if qty > 0:
                self.sell(ctx, qty, "rsi_short")
                self.stop_loss(ctx, stop, "short_sl")
                self.take_profit(ctx, target, "short_tp")
