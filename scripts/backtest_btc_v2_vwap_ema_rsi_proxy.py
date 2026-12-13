#!/usr/bin/env python3
"""Backtest the OpenAlgo V2 VWAP + EMA9/21 + RSI + ATR signal engine on BTCUSD.

FUTURES PROXY, not an options backtest:
- Genuine Delta Exchange India BTCUSD perpetual 1-minute OHLCV.
- Signal timeframe: 5 minutes, completed candles only.
- Execution: next 1-minute open after the 5-minute signal/reversal candle.
- Costs: 0.05% taker fee/side + 18% GST on fees + 5 BTC points adverse slippage/side.
- Quantity: 0.001 BTC, used only to express USD P&L.
- No option-chain selection, option premium stop, option Greeks, theta or IV are simulated.

Two portability variants are reported without choosing between them:
1) exact_session: original 09:25-14:45 IST entry window, forced exit 15:10 IST.
2) btc_24h: same signal engine continuously on BTC; exits only on V2 trend invalidation/end of data.
"""
from __future__ import annotations

from pathlib import Path
import json
import math
import numpy as np
import pandas as pd

ROOT = Path("data/delta_india/BTCUSD/1m")
OUT = Path("analysis/btc_v2_vwap_ema_rsi_proxy")

QTY_BTC = 0.001
TAKER_GST_RATE = 0.0005 * 1.18
SLIPPAGE_POINTS = 5.0

EMA_FAST = 9
EMA_SLOW = 21
RSI_PERIOD = 14
ATR_PERIOD = 14
CE_RSI_MIN = 55.0
CE_RSI_MAX = 70.0
PE_RSI_MIN = 30.0
PE_RSI_MAX = 45.0
MIN_EMA_DISTANCE_PCT = 0.03
VWAP_CROSS_LOOKBACK = 6
MAX_VWAP_CROSSES = 3
MAX_CANDLE_ATR_MULTIPLE = 1.50
MAX_VWAP_DISTANCE_ATR = 1.00
CONTINUATION_MAX_VWAP_DISTANCE_ATR = 1.75
CONTINUATION_CE_RSI_MIN = 55.0
CONTINUATION_CE_RSI_MAX = 72.0
CONTINUATION_PE_RSI_MIN = 28.0
CONTINUATION_PE_RSI_MAX = 45.0
CONTINUATION_TREND_BARS = 3
EMA9_PULLBACK_ATR_TOLERANCE = 0.20
CONTINUATION_BREAKOUT_LOOKBACK = 3
MAX_CONSOLIDATION_RANGE_ATR = 1.60
MAX_TRADES_PER_DAY = 3
MAX_CONSECUTIVE_LOSSES = 2
COOLDOWN_MINUTES_AFTER_LOSS = 15
IST = "Asia/Kolkata"


def load_minutes():
    paths = sorted(ROOT.glob("20??-??.csv.gz"))
    if not paths:
        raise RuntimeError(f"No BTCUSD 1m files under {ROOT}")
    frames = []
    for path in paths:
        d = pd.read_csv(path, compression="gzip",
            usecols=["time", "open", "high", "low", "close", "volume"])
        d["time"] = pd.to_datetime(d["time"].astype("int64"), unit="s", utc=True)
        for col in ["open", "high", "low", "close", "volume"]:
            d[col] = pd.to_numeric(d[col], errors="raise")
        frames.append(d)
    raw = pd.concat(frames, ignore_index=True).set_index("time").sort_index()
    if raw.index.has_duplicates:
        raise ValueError("Duplicate BTCUSD minute timestamps")
    if raw[["open","high","low","close","volume"]].isna().any().any():
        raise ValueError("NaN in BTCUSD raw OHLCV")
    diffs = raw.index.to_series().diff().iloc[1:]
    bad = diffs[diffs != pd.Timedelta(minutes=1)]
    truncation = None
    if len(bad):
        first_after_gap = bad.index[0]
        last_before_gap = first_after_gap - bad.iloc[0]
        original_rows = len(raw)
        raw = raw.loc[:last_before_gap].copy()
        truncation = {
            "first_after_gap": str(first_after_gap),
            "last_before_gap": str(last_before_gap),
            "gap": str(bad.iloc[0]),
            "rows_before_truncation": int(original_rows),
            "rows_used": int(len(raw)),
            "policy": "truncate at first discontinuity; never synthesize missing candles",
        }
    return raw, [p.name for p in paths], truncation


def rsi_wilder(close, period):
    delta = close.diff()
    gains = delta.clip(lower=0.0)
    losses = -delta.clip(upper=0.0)
    avg_gain = gains.ewm(alpha=1/period, adjust=False, min_periods=period).mean()
    avg_loss = losses.ewm(alpha=1/period, adjust=False, min_periods=period).mean()
    rs = avg_gain / avg_loss.replace(0.0, np.nan)
    out = 100.0 - (100.0 / (1.0 + rs))
    out.loc[(avg_loss == 0) & avg_gain.notna()] = 100.0
    return out


def build_5m(raw):
    d = raw.resample("5min", label="left", closed="left").agg(
        open=("open","first"), high=("high","max"), low=("low","min"),
        close=("close","last"), volume=("volume","sum"))
    if d.isna().any().any():
        raise ValueError("5m resample produced missing candles")
    d["ema_fast"] = d["close"].ewm(span=EMA_FAST, adjust=False).mean()
    d["ema_slow"] = d["close"].ewm(span=EMA_SLOW, adjust=False).mean()
    d["rsi"] = rsi_wilder(d["close"], RSI_PERIOD)
    prev_close = d["close"].shift(1)
    tr = pd.concat([
        d["high"]-d["low"],
        (d["high"]-prev_close).abs(),
        (d["low"]-prev_close).abs()], axis=1).max(axis=1)
    d["atr"] = tr.ewm(alpha=1/ATR_PERIOD, adjust=False, min_periods=ATR_PERIOD).mean()

    typical = (d["high"] + d["low"] + d["close"]) / 3.0
    session = pd.Series(d.index.tz_convert(IST).date, index=d.index)
    pv = typical * d["volume"]
    d["vwap"] = pv.groupby(session).cumsum() / d["volume"].groupby(session).cumsum().replace(0.0, np.nan)
    d["ema_distance_pct"] = (d["ema_fast"]-d["ema_slow"]).abs()/d["close"]*100.0
    d["candle_range"] = d["high"]-d["low"]
    d["vwap_distance_atr"] = (d["close"]-d["vwap"]).abs()/d["atr"]

    sign = np.sign(d["close"]-d["vwap"]).replace(0,np.nan).ffill()
    crosses = (sign != sign.shift(1)) & sign.notna() & sign.shift(1).notna()
    d["vwap_crosses"] = crosses.rolling(VWAP_CROSS_LOOKBACK,min_periods=1).sum()

    trend_bull = (d["close"]>d["vwap"]) & (d["ema_fast"]>d["ema_slow"])
    trend_bear = (d["close"]<d["vwap"]) & (d["ema_fast"]<d["ema_slow"])
    d["bull_established"] = trend_bull.rolling(CONTINUATION_TREND_BARS).sum() == CONTINUATION_TREND_BARS
    d["bear_established"] = trend_bear.rolling(CONTINUATION_TREND_BARS).sum() == CONTINUATION_TREND_BARS

    prior_high = d["high"].shift(1).rolling(CONTINUATION_BREAKOUT_LOOKBACK).max()
    prior_low = d["low"].shift(1).rolling(CONTINUATION_BREAKOUT_LOOKBACK).min()
    prior_range = prior_high-prior_low
    d["compact_consolidation"] = prior_range <= MAX_CONSOLIDATION_RANGE_ATR*d["atr"]
    d["bull_breakout"] = d["compact_consolidation"] & (d["close"]>prior_high) & (d["close"]>=d["open"])
    d["bear_breakout"] = d["compact_consolidation"] & (d["close"]<prior_low) & (d["close"]<=d["open"])
    d["bull_ema9_pullback"] = (
        (d["low"] <= d["ema_fast"] + EMA9_PULLBACK_ATR_TOLERANCE*d["atr"])
        & (d["close"]>=d["ema_fast"]) & (d["close"]>=d["open"]))
    d["bear_ema9_pullback"] = (
        (d["high"] >= d["ema_fast"] - EMA9_PULLBACK_ATR_TOLERANCE*d["atr"])
        & (d["close"]<=d["ema_fast"]) & (d["close"]<=d["open"]))
    return d


def add_signals(x):
    x = x.copy()
    prev = x.shift(1)
    ready = x[["vwap","ema_fast","ema_slow","rsi","atr"]].notna().all(axis=1)
    safe = (ready
        & (x["ema_distance_pct"]>=MIN_EMA_DISTANCE_PCT)
        & (x["vwap_crosses"]<MAX_VWAP_CROSSES)
        & (x["candle_range"]<=MAX_CANDLE_ATR_MULTIPLE*x["atr"]))
    bull_base = ((x["close"]>x["vwap"]) & (x["ema_fast"]>x["ema_slow"])
        & (x["close"]>x["ema_fast"]) & (x["ema_fast"]>prev["ema_fast"])
        & (x["ema_slow"]>prev["ema_slow"]))
    bear_base = ((x["close"]<x["vwap"]) & (x["ema_fast"]<x["ema_slow"])
        & (x["close"]<x["ema_fast"]) & (x["ema_fast"]<prev["ema_fast"])
        & (x["ema_slow"]<prev["ema_slow"]))

    vwap_ce = (safe & bull_base & (x["vwap_distance_atr"]<=MAX_VWAP_DISTANCE_ATR)
        & x["rsi"].between(CE_RSI_MIN,CE_RSI_MAX,inclusive="both"))
    vwap_pe = (safe & bear_base & (x["vwap_distance_atr"]<=MAX_VWAP_DISTANCE_ATR)
        & x["rsi"].between(PE_RSI_MIN,PE_RSI_MAX,inclusive="both"))
    cont_distance = x["vwap_distance_atr"]<=CONTINUATION_MAX_VWAP_DISTANCE_ATR
    cont_ce = (safe & cont_distance & bull_base & x["bull_established"]
        & x["rsi"].between(CONTINUATION_CE_RSI_MIN,CONTINUATION_CE_RSI_MAX,inclusive="both")
        & (x["bull_ema9_pullback"]|x["bull_breakout"]))
    cont_pe = (safe & cont_distance & bear_base & x["bear_established"]
        & x["rsi"].between(CONTINUATION_PE_RSI_MIN,CONTINUATION_PE_RSI_MAX,inclusive="both")
        & (x["bear_ema9_pullback"]|x["bear_breakout"]))

    x["signal"] = 0
    x["family"] = ""
    x["trigger"] = ""
    x.loc[vwap_ce,["signal","family","trigger"]] = [1,"VWAP_PULLBACK","VWAP"]
    x.loc[vwap_pe,["signal","family","trigger"]] = [-1,"VWAP_PULLBACK","VWAP"]
    use_ce = cont_ce & ~vwap_ce & ~vwap_pe
    use_pe = cont_pe & ~vwap_ce & ~vwap_pe
    x.loc[use_ce,"signal"] = 1
    x.loc[use_ce,"family"] = "TREND_CONTINUATION"
    x.loc[use_ce & x["bull_ema9_pullback"],"trigger"] = "EMA9_PULLBACK"
    x.loc[use_ce & ~x["bull_ema9_pullback"] & x["bull_breakout"],"trigger"] = "CONSOLIDATION_BREAKOUT"
    x.loc[use_pe,"signal"] = -1
    x.loc[use_pe,"family"] = "TREND_CONTINUATION"
    x.loc[use_pe & x["bear_ema9_pullback"],"trigger"] = "EMA9_PULLBACK"
    x.loc[use_pe & ~x["bear_ema9_pullback"] & x["bear_breakout"],"trigger"] = "CONSOLIDATION_BREAKOUT"
    return x


def minute_open_at(raw, ts):
    try:
        return float(raw.at[ts,"open"])
    except KeyError:
        raise RuntimeError(f"Required execution minute missing: {ts}")


def adverse_fill(raw_price, side, is_entry):
    if side > 0:
        return raw_price+SLIPPAGE_POINTS if is_entry else raw_price-SLIPPAGE_POINTS
    return raw_price-SLIPPAGE_POINTS if is_entry else raw_price+SLIPPAGE_POINTS


def trade_pnl(side, entry_fill, exit_fill):
    gross_points = side*(exit_fill-entry_fill)
    fee_usd = TAKER_GST_RATE*QTY_BTC*(entry_fill+exit_fill)
    net_usd = gross_points*QTY_BTC-fee_usd
    return gross_points, net_usd/QTY_BTC, net_usd


def run_mode(raw, bars, mode):
    rows=[]
    position=None
    day_key=None
    trades_today=0
    consecutive_losses=0
    cooldown_until=None

    def settle(exit_time, raw_exit, reason):
        nonlocal position, consecutive_losses, cooldown_until
        exit_fill=adverse_fill(raw_exit,position["side"],False)
        gross_pts,net_pts,net_usd=trade_pnl(position["side"],position["entry_fill"],exit_fill)
        held=int((exit_time-position["entry_time"]).total_seconds()//60)
        rows.append(dict(
            mode=mode,side="LONG" if position["side"]>0 else "SHORT",
            entry_signal_time_utc=str(position["signal_time"]),entry_time_utc=str(position["entry_time"]),
            exit_time_utc=str(exit_time),entry_time_ist=str(position["entry_time"].tz_convert(IST)),
            exit_time_ist=str(exit_time.tz_convert(IST)),family=position["family"],trigger=position["trigger"],
            entry_raw=round(position["entry_raw"],2),entry_fill=round(position["entry_fill"],2),
            exit_raw=round(raw_exit,2),exit_fill=round(exit_fill,2),
            gross_points_after_slippage=round(gross_pts,3),
            net_points_after_fee_gst_slippage=round(net_pts,3),
            net_usd_0p001btc=round(net_usd,6),held_minutes=held,exit_reason=reason))
        if net_usd<0:
            consecutive_losses+=1
            cooldown_until=exit_time+pd.Timedelta(minutes=COOLDOWN_MINUTES_AFTER_LOSS)
        else:
            consecutive_losses=0
            cooldown_until=None
        position=None

    for ts,row in bars.iterrows():
        decision_time=ts+pd.Timedelta(minutes=5)
        if decision_time>raw.index[-1]: break
        ist=decision_time.tz_convert(IST)
        this_day=ist.date()
        if day_key is None:
            day_key=this_day
        elif this_day!=day_key and position is None:
            day_key=this_day;trades_today=0;consecutive_losses=0;cooldown_until=None

        if position is not None:
            force=False
            if mode=="exact_session" and (ist.hour*60+ist.minute)>=15*60+10:
                force=True
            reverse=((position["side"]>0 and row["close"]<row["vwap"] and row["ema_fast"]<row["ema_slow"])
                or (position["side"]<0 and row["close"]>row["vwap"] and row["ema_fast"]>row["ema_slow"]))
            if force or reverse:
                settle(decision_time,minute_open_at(raw,decision_time),
                    "FORCE_1510" if force else "TREND_INVALIDATION")
        if position is not None: continue
        if int(row["signal"])==0: continue
        if trades_today>=MAX_TRADES_PER_DAY or consecutive_losses>=MAX_CONSECUTIVE_LOSSES: continue
        if cooldown_until is not None and decision_time<cooldown_until: continue
        if mode=="exact_session":
            hm=ist.hour*60+ist.minute
            if hm<9*60+25 or hm>14*60+45: continue
        raw_entry=minute_open_at(raw,decision_time)
        side=int(row["signal"])
        position=dict(side=side,signal_time=ts,entry_time=decision_time,entry_raw=raw_entry,
            entry_fill=adverse_fill(raw_entry,side,True),family=str(row["family"]),trigger=str(row["trigger"]))
        trades_today+=1

    if position is not None:
        settle(raw.index[-1],float(raw.iloc[-1]["close"]),"END_OF_DATA")
    return pd.DataFrame(rows)


def safe_pf(values):
    wins=float(values[values>0].sum());losses=float(-values[values<0].sum())
    if losses==0:return None if wins==0 else float("inf")
    return wins/losses


def max_drawdown(values):
    if values.empty:return 0.0
    equity=values.cumsum();peak=equity.cummax().clip(lower=0.0)
    return float((equity-peak).min())


def summarize(trades):
    if trades.empty:
        return dict(trades=0,wins=0,losses=0,win_rate_pct=0.0,net_usd_0p001btc=0.0,
            net_points=0.0,profit_factor=None,max_drawdown_usd=0.0,avg_trade_usd=0.0,avg_hold_minutes=0.0)
    p=trades["net_usd_0p001btc"];pf=safe_pf(p)
    return dict(trades=int(len(trades)),wins=int((p>0).sum()),losses=int((p<0).sum()),
        breakeven=int((p==0).sum()),win_rate_pct=round(float((p>0).mean()*100),2),
        net_usd_0p001btc=round(float(p.sum()),4),
        net_points=round(float(trades["net_points_after_fee_gst_slippage"].sum()),2),
        profit_factor=None if pf is None else ("inf" if math.isinf(pf) else round(float(pf),3)),
        max_drawdown_usd=round(max_drawdown(p),4),avg_trade_usd=round(float(p.mean()),6),
        median_trade_usd=round(float(p.median()),6),
        avg_hold_minutes=round(float(trades["held_minutes"].mean()),1),
        long_trades=int((trades["side"]=="LONG").sum()),short_trades=int((trades["side"]=="SHORT").sum()))


def grouped_table(trades,cols):
    if trades.empty:return pd.DataFrame()
    out=trades.groupby(cols,dropna=False,observed=True)["net_usd_0p001btc"].agg(
        trades="size",net_usd="sum",avg_usd="mean",win_rate=lambda s:(s>0).mean()*100).reset_index()
    out["net_usd"]=out["net_usd"].round(4);out["avg_usd"]=out["avg_usd"].round(6);out["win_rate"]=out["win_rate"].round(2)
    return out


def main():
    OUT.mkdir(parents=True,exist_ok=True)
    raw,files,truncation=load_minutes()
    bars=add_signals(build_5m(raw))
    summaries={}
    for mode in ("exact_session","btc_24h"):
        tr=run_mode(raw,bars,mode)
        tr.to_csv(OUT/f"trades_{mode}.csv",index=False)
        summaries[mode]=summarize(tr)
        if not tr.empty:
            tr2=tr.copy();et=pd.to_datetime(tr2["entry_time_utc"],utc=True)
            tr2["year"]=et.dt.year;tr2["month"]=et.dt.to_period("M").astype(str)
            grouped_table(tr2,["year"]).to_csv(OUT/f"yearly_{mode}.csv",index=False)
            grouped_table(tr2,["month"]).to_csv(OUT/f"monthly_{mode}.csv",index=False)
            grouped_table(tr2,["family","trigger"]).to_csv(OUT/f"entry_family_{mode}.csv",index=False)

    signal_counts=(bars[bars["signal"]!=0].groupby(["family","trigger"],observed=True).size()
        .reset_index(name="raw_signal_count"))
    signal_counts.to_csv(OUT/"raw_signal_counts.csv",index=False)
    quality=dict(
        source="Delta Exchange India BTCUSD perpetual genuine 1m OHLCV",
        files_available=files,month_count_available=len(files),minute_candles_used=int(len(raw)),five_minute_candles=int(len(bars)),
        utc_start=str(raw.index.min()),utc_end=str(raw.index.max()),missing_minutes_within_used_range=0,
        source_gap_truncation=truncation,
        signal_model="OpenAlgo NIFTY_VWAP_EMA_RSI_V2 adapted to BTCUSD underlying",
        execution="completed 5m signal/reversal -> next 1m open",
        costs=dict(taker_fee_each_side=0.0005,gst_on_fee=0.18,effective_fee_each_side=TAKER_GST_RATE,
            adverse_slippage_points_each_side=SLIPPAGE_POINTS,quantity_btc_for_usd_reporting=QTY_BTC),
        excluded_as_unavailable_or_not_transferable=[
            "option premium history","option-chain delta/liquidity selection","option premium 20% stop",
            "option premium +1R breakeven/trailing","theta/IV/Greeks","funding",
            "bid/ask spread beyond fixed slippage","margin/liquidation"],
        summaries=summaries)
    (OUT/"summary.json").write_text(json.dumps(quality,indent=2)+"\n",encoding="utf-8")

    lines=["# BTCUSD proxy backtest — OpenAlgo V2 VWAP + EMA9/21 + RSI","",
        "## Scope",
        "This is an **underlying futures proxy** for the V2 signal engine, not an options-P&L backtest.",
        "BTC-Analysis contains genuine Delta India BTCUSD perpetual 1-minute OHLCV but no matching historical option premium series.","",
        "Signals use completed 5-minute BTCUSD candles and execute at the next 1-minute open.",
        f"Costs: taker 0.05%/side + 18% GST on fees + {SLIPPAGE_POINTS:g} BTC points adverse slippage/side.",
        f"USD P&L shown at fixed {QTY_BTC:g} BTC quantity.","",
        "## Data quality","~~~json",
        json.dumps({k:quality[k] for k in ["month_count_available","minute_candles_used","five_minute_candles","utc_start","utc_end","missing_minutes_within_used_range","source_gap_truncation"]},indent=2),
        "~~~","", "## Results"]
    for mode in ("exact_session","btc_24h"):
        lines += [f"### {mode}","~~~json",json.dumps(summaries[mode],indent=2),"~~~",""]
        fam_path=OUT/f"entry_family_{mode}.csv"
        if fam_path.exists():
            fam=pd.read_csv(fam_path)
            if not fam.empty: lines += ["Entry family breakdown:","",fam.to_markdown(index=False),""]
    lines += ["## Interpretation guardrail",
        "A positive futures-proxy result means only that the **underlying timing/direction signals** had historical edge under this replay.",
        "It does NOT prove the option strategy is profitable because option premium path, spread, delta, IV, theta and the V2 premium-based stop/trailing are absent.",
        "","No parameters were optimized from these results; both session variants are reported."]
    (OUT/"REPORT.md").write_text("\n".join(lines)+"\n",encoding="utf-8")
    print("BTC_V2_PROXY_COMPLETE")
    print(json.dumps(quality,indent=2))
    print("RAW_SIGNAL_COUNTS")
    print(signal_counts.to_string(index=False))


if __name__=="__main__":
    main()
