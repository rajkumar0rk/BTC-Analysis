# BTCUSD 1h VWAP + VWMA crossover — novelty and test scope

- Separate 1h timeframe study; does not overwrite the existing 5m study.
- Source: BTCUSD Delta Exchange India 1m OHLCV history in the BTC-Analysis repository; aggregate completed 1m rows into complete 1h candles.
- Hour bars are aligned to IST clock hours, so the IST daily VWAP reset at 00:00 occurs on an hourly boundary.
- Signal periods: VWMA 20 and VWMA 50 completed 1h bars (20h and 50h rolling windows).
- VWAP: cumulative typical-price × volume divided by cumulative volume, reset at each IST calendar day. This is an OHLCV approximation, not tick VWAP.
- Entry: after a completed 1h VWMA/VWAP cross with close confirmation, execute at the first 1m open of the next hour.
- Exit: opposite completed 1h cross, executed at the first 1m open after that signal; flatten at every raw-data gap and archive end.
- One position per variant; no pyramiding, no optimization, no stops or targets.
- Fixed quantity 0.001 BTC; assumed 0.05% taker fee per side plus 18% GST on fees and 5 BTC-price points adverse slippage per side.
- Data policy: split at every missing 1m timestamp, omit incomplete 1h bars, never synthesize candles.
- Timestamp convention is assumed candle-open and is not independently attested by the source manifest.
- Excludes funding, bid/ask spread, order-book queue, market impact, leverage, margin and liquidation.
- 2026 is not a virgin out-of-sample period because it was inspected in prior repository research.
