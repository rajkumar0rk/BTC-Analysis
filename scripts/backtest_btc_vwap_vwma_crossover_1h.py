#!/usr/bin/env python3
"""Research-only BTCUSD VWAP/VWMA crossover test on completed 1h candles.

1h completed-bar signal, next 1m open execution (the first minute of the next
hour). Hour bars are aligned to IST clock hours so session VWAP resets at IST
midnight without assigning a bar spanning midnight to the wrong session.
Source timestamps are assumed candle opens; the manifest does not independently
attest this.
"""
from __future__ import annotations

from pathlib import Path
import json
import math
import numpy as np
import pandas as pd

DATA = Path("data/delta_india/BTCUSD/1m")
OUT = Path("analysis/btc_vwap_vwma_crossover_1h")
IST = "Asia/Kolkata"
SIGNAL_MINUTES = 60
VWMA_PERIODS = (20, 50)
QTY_BTC = 0.001
TAKER_FEE = 0.0005
GST_ON_FEE = 0.18
EFFECTIVE_FEE = TAKER_FEE * (1.0 + GST_ON_FEE)
SLIPPAGE_POINTS_PER_SIDE = 5.0
ONE_MINUTE_NS = 60_000_000_000


def load_minutes():
    paths = sorted(DATA.glob("20??-??.csv.gz"))
    if not paths:
        raise RuntimeError(f"No BTC 1m archive found at {DATA}")
    frames = []
    for path in paths:
        d = pd.read_csv(
            path,
            compression="gzip",
            usecols=["time", "open", "high", "low", "close", "volume"],
        )
        epoch = pd.to_numeric(d["time"], errors="raise").astype("int64")
        d["time"] = pd.to_datetime(epoch, unit="s", utc=True)
        for col in ["open", "high", "low", "close", "volume"]:
            d[col] = pd.to_numeric(d[col], errors="raise")
        frames.append(d.set_index("time").sort_index())

    raw = pd.concat(frames).sort_index()
    if raw.index.has_duplicates:
        dupes = int(raw.index.duplicated().sum())
        raise ValueError(f"Duplicate BTC minute timestamps: {dupes}")
    if raw.isna().any().any():
        raise ValueError("Null OHLCV values in source archive")
    if (raw["high"] < raw[["open", "close", "low"]].max(axis=1)).any():
        raise ValueError("Invalid OHLC high values")
    if (raw["low"] > raw[["open", "close", "high"]].min(axis=1)).any():
        raise ValueError("Invalid OHLC low values")
    if (raw["volume"] < 0).any():
        raise ValueError("Negative volume in source archive")
    return raw, [p.name for p in paths]


def contiguous_segments(raw):
    """Split on every missing or non-minute timestamp; never bridge a gap."""
    if len(raw) == 0:
        return []
    # pandas 3+ may retain datetime64[s] for Unix-second inputs; normalize before comparing nanoseconds.
    ns = raw.index.as_unit("ns").view("int64")
    cuts = np.where(np.diff(ns) != ONE_MINUTE_NS)[0] + 1
    bounds = np.r_[0, cuts, len(raw)]
    return [raw.iloc[int(a):int(b)].copy() for a, b in zip(bounds[:-1], bounds[1:]) if b > a]


def build_signal_bars(segment, period):
    # Resample in IST, not UTC: 1h candles align to local clock hours and
    # the session boundary at 00:00 IST is an exact bar boundary.
    local_segment = segment.tz_convert(IST)
    resampled = local_segment.resample(
        f"{SIGNAL_MINUTES}min", label="left", closed="left"
    )
    bars = resampled.agg(
        open=("open", "first"),
        high=("high", "max"),
        low=("low", "min"),
        close=("close", "last"),
        volume=("volume", "sum"),
    )
    counts = resampled["close"].count()
    bars = bars.loc[counts.eq(SIGNAL_MINUTES)].copy()
    if bars.empty:
        return bars

    typical = (bars["high"] + bars["low"] + bars["close"]) / 3.0
    ist_day = pd.Series(
        bars.index.strftime("%Y-%m-%d"),
        index=bars.index,
    )

    # Approximate session VWAP from 1h OHLCV; not tick/transaction VWAP.
    pv = typical * bars["volume"]
    cum_pv = pv.groupby(ist_day).cumsum()
    cum_volume = bars["volume"].groupby(ist_day).cumsum()
    bars["vwap"] = cum_pv / cum_volume.where(cum_volume > 0)

    # Rolling close-based VWMA on completed 1h candles.
    rolling_pv = (bars["close"] * bars["volume"]).rolling(
        period, min_periods=period
    ).sum()
    rolling_volume = bars["volume"].rolling(period, min_periods=period).sum()
    bars["vwma"] = rolling_pv / rolling_volume.where(rolling_volume > 0)

    delta = bars["vwma"] - bars["vwap"]
    previous_delta = delta.groupby(ist_day).shift(1)
    bars["cross_up"] = ((previous_delta <= 0) & (delta > 0)).fillna(False)
    bars["cross_down"] = ((previous_delta >= 0) & (delta < 0)).fillna(False)

    bars["long_entry"] = (
        bars["cross_up"]
        & (bars["close"] > bars["vwap"])
        & (bars["close"] > bars["vwma"])
    ).fillna(False)
    bars["short_entry"] = (
        bars["cross_down"]
        & (bars["close"] < bars["vwap"])
        & (bars["close"] < bars["vwma"])
    ).fillna(False)

    # Execution loop consumes UTC 1m source timestamps.
    bars.index = bars.index.tz_convert("UTC")
    return bars


def adverse_fill(raw_price, side, is_entry):
    # side: +1 long, -1 short.
    return raw_price + side * SLIPPAGE_POINTS_PER_SIDE if is_entry else raw_price - side * SLIPPAGE_POINTS_PER_SIDE


def settle(position, exit_time, raw_exit, reason, exit_signal_bar_open):
    side = position["side"]
    exit_fill = adverse_fill(raw_exit, side, is_entry=False)
    gross_points = side * (exit_fill - position["entry_fill"])
    gross_usd = gross_points * QTY_BTC
    fee_usd = EFFECTIVE_FEE * QTY_BTC * (
        abs(position["entry_fill"]) + abs(exit_fill)
    )
    net_usd = gross_usd - fee_usd
    hold_minutes = max(
        0.0, (exit_time - position["entry_time"]).total_seconds() / 60.0
    )
    return {
        "vwma_period_bars": position["vwma_period_bars"],
        "side": "LONG" if side > 0 else "SHORT",
        "signal_bar_open_utc": str(position["signal_bar_open"]),
        "signal_confirmed_utc": str(position["entry_time"]),
        "entry_time_utc": str(position["entry_time"]),
        "exit_signal_bar_open_utc": (
            str(exit_signal_bar_open) if exit_signal_bar_open is not None else ""
        ),
        "exit_time_utc": str(exit_time),
        "entry_raw": round(position["entry_raw"], 4),
        "entry_fill": round(position["entry_fill"], 4),
        "exit_raw": round(raw_exit, 4),
        "exit_fill": round(exit_fill, 4),
        "gross_points": round(gross_points, 4),
        "fee_usd": round(fee_usd, 8),
        "gross_usd": round(gross_usd, 8),
        "net_usd": round(net_usd, 8),
        "net_points_after_costs": round(net_usd / QTY_BTC, 4),
        "hold_minutes": round(hold_minutes, 2),
        "exit_reason": reason,
    }


def run_variant(raw, segments, period):
    trades = []
    total_bars = 0
    long_signals = 0
    short_signals = 0
    processed_segments = 0

    for segment_number, segment in enumerate(segments, start=1):
        bars = build_signal_bars(segment, period)
        if bars.empty:
            continue
        processed_segments += 1
        total_bars += len(bars)
        long_signals += int(bars["long_entry"].sum())
        short_signals += int(bars["short_entry"].sum())

        position = None
        for bar_open, row in bars.iterrows():
            decision_time = bar_open + pd.Timedelta(minutes=SIGNAL_MINUTES)

            # This is the first 1m candle after the completed 1h signal candle.
            if decision_time not in segment.index:
                continue
            execution_open = float(segment.at[decision_time, "open"])

            cross_up = bool(row["cross_up"])
            cross_down = bool(row["cross_down"])
            long_entry = bool(row["long_entry"])
            short_entry = bool(row["short_entry"])

            if position is not None:
                opposite_cross = (
                    (position["side"] > 0 and cross_down)
                    or (position["side"] < 0 and cross_up)
                )
                if opposite_cross:
                    trades.append(
                        settle(
                            position,
                            decision_time,
                            execution_open,
                            "OPPOSITE_VWMA_VWAP_CROSS",
                            bar_open,
                        )
                    )
                    position = None

            # Reversals can enter at the same next-minute open after the exit.
            if position is None:
                side = 1 if long_entry else (-1 if short_entry else 0)
                if side:
                    entry_fill = adverse_fill(execution_open, side, is_entry=True)
                    position = {
                        "side": side,
                        "vwma_period_bars": period,
                        "signal_bar_open": bar_open,
                        "entry_time": decision_time,
                        "entry_raw": execution_open,
                        "entry_fill": entry_fill,
                    }

        # Never hold a modeled position through a data gap or beyond the archive.
        if position is not None:
            last_minute = segment.index[-1]
            trades.append(
                settle(
                    position,
                    last_minute + pd.Timedelta(minutes=1),
                    float(segment.iloc[-1]["close"]),
                    "DATA_GAP_OR_ARCHIVE_END",
                    None,
                )
            )

    trade_frame = pd.DataFrame(trades)
    stats = summarize(trade_frame)
    stats.update(
        {
            "vwma_period_bars": period,
            "vwma_window_minutes": period * SIGNAL_MINUTES,
            "vwma_window_hours": period,
            "completed_1h_bars": int(total_bars),
            "raw_long_entry_signals": int(long_signals),
            "raw_short_entry_signals": int(short_signals),
            "segments_with_signal_bars": int(processed_segments),
        }
    )
    return trade_frame, stats


def summarize(trades):
    if trades.empty:
        return {
            "trades": 0,
            "wins": 0,
            "losses": 0,
            "win_rate_pct": 0.0,
            "net_usd": 0.0,
            "net_points_after_costs": 0.0,
            "profit_factor": None,
            "max_drawdown_usd": 0.0,
            "avg_trade_usd": 0.0,
            "avg_hold_minutes": 0.0,
            "long_trades": 0,
            "short_trades": 0,
        }

    p = trades["net_usd"].astype(float)
    wins = p[p > 0]
    losses = p[p < 0]
    gross_win = float(wins.sum())
    gross_loss = float(-losses.sum())
    pf = None if gross_loss == 0 else gross_win / gross_loss

    equity = np.r_[0.0, p.cumsum().to_numpy(dtype=float)]
    peak = np.maximum.accumulate(equity)
    max_dd = float(np.max(peak - equity)) if len(equity) else 0.0

    return {
        "trades": int(len(trades)),
        "wins": int((p > 0).sum()),
        "losses": int((p < 0).sum()),
        "breakeven": int((p == 0).sum()),
        "win_rate_pct": round(float((p > 0).mean() * 100.0), 2),
        "net_usd": round(float(p.sum()), 6),
        "net_points_after_costs": round(float(trades["net_points_after_costs"].sum()), 3),
        "profit_factor": None if pf is None else round(float(pf), 4),
        "max_drawdown_usd": round(max_dd, 6),
        "avg_trade_usd": round(float(p.mean()), 8),
        "median_trade_usd": round(float(p.median()), 8),
        "avg_hold_minutes": round(float(trades["hold_minutes"].mean()), 2),
        "long_trades": int((trades["side"] == "LONG").sum()),
        "short_trades": int((trades["side"] == "SHORT").sum()),
        "total_fees_usd": round(float(trades["fee_usd"].sum()), 6),
        "data_gap_or_end_exits": int(
            (trades["exit_reason"] == "DATA_GAP_OR_ARCHIVE_END").sum()
        ),
    }


def month_completeness(raw, month):
    """Return whether every minute of this IST calendar month exists in the source."""
    start_ist = pd.Timestamp(f"{month}-01 00:00:00", tz=IST)
    end_ist = start_ist + pd.offsets.MonthBegin(1)
    start_utc = start_ist.tz_convert("UTC")
    end_utc = end_ist.tz_convert("UTC")
    expected = int((end_utc - start_utc).total_seconds() // 60)
    observed = int(((raw.index >= start_utc) & (raw.index < end_utc)).sum())
    return observed == expected, observed, expected


def monthly_table(trades, raw):
    if trades.empty:
        return pd.DataFrame()
    entry = pd.to_datetime(trades["entry_time_utc"], utc=True).dt.tz_convert(IST)
    work = trades.copy()
    work["ist_month"] = entry.dt.strftime("%Y-%m")
    rows = []
    for month, group in work.groupby("ist_month", sort=True):
        complete, observed, expected = month_completeness(raw, month)
        pnl = group["net_usd"].astype(float)
        rows.append(
            {
                "ist_month": month,
                "trades": int(len(group)),
                "wins": int((pnl > 0).sum()),
                "win_rate_pct": round(float((pnl > 0).mean() * 100.0), 2),
                "net_usd": round(float(pnl.sum()), 6),
                "avg_trade_usd": round(float(pnl.mean()), 8),
                "complete_ist_month": bool(complete),
                "minutes_present": observed,
                "minutes_expected": expected,
            }
        )
    return pd.DataFrame(rows)


def yearly_table(trades):
    if trades.empty:
        return pd.DataFrame()
    entry = pd.to_datetime(trades["entry_time_utc"], utc=True).dt.tz_convert(IST)
    work = trades.copy()
    work["ist_year"] = entry.dt.year
    rows = []
    for year, group in work.groupby("ist_year", sort=True):
        pnl = group["net_usd"].astype(float)
        rows.append(
            {
                "ist_year": int(year),
                "trades": int(len(group)),
                "wins": int((pnl > 0).sum()),
                "win_rate_pct": round(float((pnl > 0).mean() * 100.0), 2),
                "net_usd": round(float(pnl.sum()), 6),
                "avg_trade_usd": round(float(pnl.mean()), 8),
            }
        )
    return pd.DataFrame(rows)


def main():
    OUT.mkdir(parents=True, exist_ok=True)
    raw, files = load_minutes()
    segments = contiguous_segments(raw)
    manifest_path = DATA / "manifest.json"
    manifest = json.loads(manifest_path.read_text(encoding="utf-8"))
    manifest_gaps = [
        {
            "file": p.get("file"),
            "missing_minutes": int(p.get("missing_minutes", 0)),
            "utc_start": p.get("utc_start"),
            "utc_end_exclusive": p.get("utc_end_exclusive"),
        }
        for p in manifest.get("partitions", [])
        if int(p.get("missing_minutes", 0)) > 0
    ]

    summaries = {}
    all_trades = {}
    all_monthly = {}
    all_yearly = {}
    for period in VWMA_PERIODS:
        trades, stats = run_variant(raw, segments, period)
        all_trades[period] = trades
        all_monthly[period] = monthly_table(trades, raw)
        all_yearly[period] = yearly_table(trades)
        summaries[str(period)] = stats

        trades.to_csv(OUT / f"trades_vwma{period}.csv", index=False)
        all_monthly[period].to_csv(OUT / f"monthly_vwma{period}.csv", index=False)
        all_yearly[period].to_csv(OUT / f"yearly_vwma{period}.csv", index=False)
        (OUT / f"summary_vwma{period}.json").write_text(
            json.dumps(stats, indent=2) + "\n", encoding="utf-8"
        )

    quality = {
        "source": "Delta Exchange India BTCUSD perpetual 1m OHLCV in BTC-Analysis main",
        "files": files,
        "minute_candles": int(len(raw)),
        "first_utc": str(raw.index.min()),
        "last_utc": str(raw.index.max()),
        "contiguous_1m_segments": int(len(segments)),
        "manifest_timestamp_label": manifest.get("timestamp_label"),
        "timestamp_assumption": "Assumed candle-open timestamps; not independently attested",
        "manifest_missing_partitions": manifest_gaps,
        "signal": "completed 1h VWMA-vs-session-VWAP crossover with close confirmation",
        "hour_bar_alignment": "IST clock hours; 00:00 IST boundary aligned to session VWAP reset",
        "execution": "next 1m open after signal confirmation",
        "vwap": "IST calendar-day cumulative typical-price*volume / cumulative volume",
        "vwma": "rolling close*volume / rolling volume on completed 1h bars",
        "vwma_periods": list(VWMA_PERIODS),
        "fixed_quantity_btc": QTY_BTC,
        "costs": {
            "taker_fee_per_side": TAKER_FEE,
            "gst_on_fee": GST_ON_FEE,
            "effective_fee_per_side": EFFECTIVE_FEE,
            "adverse_slippage_points_per_side": SLIPPAGE_POINTS_PER_SIDE,
        },
        "data_gap_policy": "split on every missing minute; omit incomplete 1h bars; force flat at each segment end; never fill gaps",
        "limitations": [
            "OHLCV session VWAP is an approximation, not tick/transaction VWAP",
            "source timestamp open/close convention is not independently verified",
            "no bid/ask spread, order-book queue, market impact or funding",
            "no stop-loss, take-profit, leverage, margin or liquidation modeling",
            "fixed quantity P&L is not an account-return or capital-efficiency claim",
            "2026 was previously inspected in other repository research and is not a virgin holdout",
        ],
        "summaries": summaries,
    }
    (OUT / "quality.json").write_text(
        json.dumps(quality, indent=2) + "\n", encoding="utf-8"
    )
    (OUT / "summary.json").write_text(
        json.dumps(summaries, indent=2) + "\n", encoding="utf-8"
    )

    compare_rows = []
    for period in VWMA_PERIODS:
        s = summaries[str(period)]
        compare_rows.append(
            {
                "VWMA bars": period,
                "window hours": period,
                "window minutes": period * SIGNAL_MINUTES,
                "trades": s["trades"],
                "win rate %": s["win_rate_pct"],
                "net USD": s["net_usd"],
                "profit factor": s["profit_factor"],
                "max drawdown USD": s["max_drawdown_usd"],
                "avg hold min": s["avg_hold_minutes"],
            }
        )
    compare = pd.DataFrame(compare_rows)

    lines = [
        "# BTCUSD 1h session VWAP + rolling VWMA crossover",
        "",
        "## Frozen rules",
        "- Signal: completed 1h candle where VWMA crosses session VWAP and close confirms above/below both.",
        "- VWAP resets at each IST calendar day and uses 1h typical price.",
        "- VWMA is rolling close-volume weighted average; 20 and 50 completed 1h bars are reported separately.",
        "- Entry/exit execution is the next 1m open after a completed 1h signal.",
        "- Exit: opposite VWMA/VWAP crossover. No stop, target, pyramiding or parameter optimization.",
        "- Fixed size: 0.001 BTC. Costs: 0.05% taker fee/side + 18% GST on fee + 5 points adverse slippage/side.",
        "",
        "## Overall comparison",
        "",
        compare.to_markdown(index=False),
        "",
        "## Data quality",
        "",
        f"- 1m observations: {len(raw):,}; first: {raw.index.min()}; last: {raw.index.max()}",
        f"- Contiguous 1m segments: {len(segments)}; manifest gap partitions: {len(manifest_gaps)}",
        f"- Timestamp label in manifest: {manifest.get('timestamp_label')}; open-label execution is an explicit assumption.",
        "- Incomplete 1h bars were omitted; no missing minute was synthesized; positions were flattened at segment ends.",
        "",
        "## Monthly and yearly results",
        "",
    ]
    for period in VWMA_PERIODS:
        lines += [
            f"### VWMA {period} bars ({period * SIGNAL_MINUTES} minutes)",
            "",
            "Yearly:",
            "",
            all_yearly[period].to_markdown(index=False) if not all_yearly[period].empty else "No trades.",
            "",
            "Monthly (months flagged incomplete are not full-month evidence):",
            "",
            all_monthly[period].to_markdown(index=False) if not all_monthly[period].empty else "No trades.",
            "",
        ]
    lines += [
        "## Limitations",
        "",
        "This is a research-only OHLCV replay. The source does not independently attest that timestamps are candle opens. Session VWAP is calculated from 1h typical-price bars, not ticks or transactions. Funding, spread, impact, order-book queue, margin and liquidation are unavailable. Fixed-quantity USD P&L is not an account-return claim. 2026 is not an untouched out-of-sample period.",
        "",
    ]
    (OUT / "REPORT.md").write_text("\n".join(lines), encoding="utf-8")
    print("BTC_VWAP_VWMA_CROSSOVER_DONE")
    print(json.dumps(summaries, indent=2))


if __name__ == "__main__":
    main()
