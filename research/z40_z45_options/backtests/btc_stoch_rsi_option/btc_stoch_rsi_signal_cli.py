from __future__ import annotations

"""Completed-bar signal replay for the isolated options research job.
Uses the original frozen evaluate_stoch_rsi_strategy and identical prefix
history. No simulated futures orders or dependency on Nautilus APIs.
"""
from decimal import Decimal, ROUND_HALF_UP
from pathlib import Path
import math
import pandas as pd
from btc_options.stoch_rsi_strategy import (
    calculate_rsi_series, evaluate_stoch_rsi_strategy, StochRSISignal,
)

STOCH_OVERSOLD = 30.0
STOCH_OVERBOUGHT = 70.0
MINIMUM_CANDLES = 60
COLUMNS = ["timestamp", "signal", "price", "vwap", "ema9", "ema20", "ema50",
           "rsi14", "stoch_raw", "stoch_k", "stoch_d", "previous_k",
           "previous_d", "reason"]


def quantize(value, places):
    # Match the original positive-price/volume precision: 1dp and 3dp.
    return float(Decimal(str(value)).quantize(Decimal(1).scaleb(-places),
                                              rounding=ROUND_HALF_UP))


def prepare(csv_path):
    df = pd.read_csv(csv_path)
    df["timestamp"] = pd.to_datetime(df["timestamp"], utc=True, errors="raise")
    df = df.sort_values("timestamp", kind="stable").reset_index(drop=True)
    assert not df.timestamp.duplicated().any()
    assert (df.timestamp.diff().dropna() == pd.Timedelta(minutes=5)).all()
    for col in ("open", "high", "low", "close", "volume"):
        df[col] = pd.to_numeric(df[col], errors="raise")
        assert all(math.isfinite(v) for v in df[col])
    assert (df.volume >= 0).all()
    assert (df.low > 0).all()
    assert (df.high >= df[["open","close","low"]].max(axis=1)).all()
    assert (df.low <= df[["open","close","high"]].min(axis=1)).all()
    # Original signal CLI treats source timestamps as opens and publishes at close.
    ts = [(t + pd.Timedelta(minutes=5)).to_pydatetime() for t in df.timestamp]
    return (
        [quantize(v, 1) for v in df.high],
        [quantize(v, 1) for v in df.low],
        [quantize(v, 1) for v in df.close],
        [quantize(v, 3) for v in df.volume],
        ts,
    )


def candidate_indices(closes):
    """Exact necessary crossover prefilter; identical Wilder and window sums.
    This computes each prefix's K/D once rather than reevaluating all history
    for every non-crossing candle. Final acceptance is the original evaluator.
    """
    rsi = calculate_rsi_series(closes, period=14)
    raw = []
    for i in range(13, len(rsi)):
        window = rsi[i-13:i+1]
        lo, hi = min(window), max(window)
        raw.append(50.0 if hi == lo else (rsi[i] - lo) / (hi - lo) * 100.0)
    k = [sum(raw[i-2:i+1]) / 3 for i in range(2, len(raw))]
    d = [sum(k[i-2:i+1]) / 3 for i in range(2, len(k))]
    # RSI index 0 = close index 14, first raw index = 27, K index 0 = 29,
    # D index 0 = 31. D index j aligns with K index j+2.
    for j in range(1, len(d)):
        index = j + 31
        if index + 1 < MINIMUM_CANDLES:
            continue
        pk, ck = k[j+1], k[j+2]
        pd_, cd = d[j-1], d[j]
        if ((pk < STOCH_OVERSOLD and pk <= pd_ and ck > cd)
            or (pk > STOCH_OVERBOUGHT and pk >= pd_ and ck < cd)):
            yield index


def replay(data, *, prefilter=True):
    highs, lows, closes, volumes, timestamps = data
    if len(closes) < MINIMUM_CANDLES:
        return []
    indices = candidate_indices(closes) if prefilter else range(MINIMUM_CANDLES-1, len(closes))
    rows = []
    for i in indices:
        stop = i + 1
        result = evaluate_stoch_rsi_strategy(
            highs=highs[:stop], lows=lows[:stop], closes=closes[:stop],
            volumes=volumes[:stop], timestamps=timestamps[:stop],
            oversold=STOCH_OVERSOLD, overbought=STOCH_OVERBOUGHT,
            bullish_rsi_min=50.0, bullish_rsi_max=70.0,
            bearish_rsi_min=30.0, bearish_rsi_max=50.0,
        )
        if result.signal == StochRSISignal.NO_TRADE:
            continue
        v, st = result.indicators, result.stoch_rsi
        rows.append(dict(timestamp=timestamps[i].isoformat(), signal=result.signal.value,
                         price=result.price, vwap=v.vwap, ema9=v.ema9, ema20=v.ema20,
                         ema50=v.ema50, rsi14=v.rsi14, stoch_raw=st.raw, stoch_k=st.k,
                         stoch_d=st.d, previous_k=st.previous_k, previous_d=st.previous_d,
                         reason=result.reason))
    return rows


def run_backtest(*, csv_path: Path, output_path: Path, dataset_tag: str):
    data = prepare(csv_path)
    rows = replay(data)
    if output_path.exists():
        raise FileExistsError(output_path)
    output_path.parent.mkdir(parents=True, exist_ok=True)
    pd.DataFrame(rows, columns=COLUMNS).to_csv(output_path, index=False)
    print(f"{dataset_tag}: {len(data[2])} completed 5m bars -> {len(rows)} frozen signals")
