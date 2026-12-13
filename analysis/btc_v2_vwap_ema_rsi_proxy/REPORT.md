# BTCUSD proxy backtest — OpenAlgo V2 VWAP + EMA9/21 + RSI

## Scope
This is an **underlying futures proxy** for the V2 signal engine, not an options-P&L backtest.
BTC-Analysis contains genuine Delta India BTCUSD perpetual 1-minute OHLCV but no matching historical option premium series.

Signals use completed 5-minute BTCUSD candles and execute at the next 1-minute open.
Costs: taker 0.05%/side + 18% GST on fees + 5 BTC points adverse slippage/side.
USD P&L shown at fixed 0.001 BTC quantity.

## Data quality
~~~json
{
  "month_count_available": 24,
  "minute_candles_used": 1005120,
  "five_minute_candles": 201024,
  "utc_start": "2025-01-01 00:00:00+00:00",
  "utc_end": "2026-11-29 23:59:00+00:00",
  "missing_minutes_within_used_range": 0,
  "source_gap_truncation": {
    "first_after_gap": "2026-12-01 00:00:00+00:00",
    "last_before_gap": "2026-11-29 23:59:00+00:00",
    "gap": "1 days 00:01:00",
    "rows_before_truncation": 1020960,
    "rows_used": 1005120,
    "policy": "truncate at first discontinuity; never synthesize missing candles"
  }
}
~~~

## Results
### exact_session
~~~json
{
  "trades": 452,
  "wins": 118,
  "losses": 334,
  "breakeven": 0,
  "win_rate_pct": 26.11,
  "net_usd_0p001btc": -38.7077,
  "net_points": -38707.75,
  "profit_factor": 0.615,
  "max_drawdown_usd": -40.4964,
  "avg_trade_usd": -0.085637,
  "median_trade_usd": -0.217736,
  "avg_hold_minutes": 116.1,
  "long_trades": 227,
  "short_trades": 225
}
~~~

Entry family breakdown:

| family             | trigger                |   trades |   net_usd |   avg_usd |   win_rate |
|:-------------------|:-----------------------|---------:|----------:|----------:|-----------:|
| TREND_CONTINUATION | CONSOLIDATION_BREAKOUT |       11 |   -1.0511 | -0.095556 |      36.36 |
| TREND_CONTINUATION | EMA9_PULLBACK          |       73 |   -5.9653 | -0.081717 |      27.4  |
| VWAP_PULLBACK      | VWAP                   |      368 |  -31.6913 | -0.086118 |      25.54 |

### btc_24h
~~~json
{
  "trades": 1496,
  "wins": 275,
  "losses": 1221,
  "breakeven": 0,
  "win_rate_pct": 18.38,
  "net_usd_0p001btc": -204.0122,
  "net_points": -204012.21,
  "profit_factor": 0.515,
  "max_drawdown_usd": -205.6757,
  "avg_trade_usd": -0.136372,
  "median_trade_usd": -0.249447,
  "avg_hold_minutes": 183.2,
  "long_trades": 749,
  "short_trades": 747
}
~~~

Entry family breakdown:

| family             | trigger                |   trades |   net_usd |   avg_usd |   win_rate |
|:-------------------|:-----------------------|---------:|----------:|----------:|-----------:|
| TREND_CONTINUATION | CONSOLIDATION_BREAKOUT |       45 |  -10.2368 | -0.227485 |      11.11 |
| TREND_CONTINUATION | EMA9_PULLBACK          |      309 |  -49.4198 | -0.159935 |      15.53 |
| VWAP_PULLBACK      | VWAP                   |     1142 | -144.356  | -0.126406 |      19.44 |

## Interpretation guardrail
A positive futures-proxy result means only that the **underlying timing/direction signals** had historical edge under this replay.
It does NOT prove the option strategy is profitable because option premium path, spread, delta, IV, theta and the V2 premium-based stop/trailing are absent.

No parameters were optimized from these results; both session variants are reported.
