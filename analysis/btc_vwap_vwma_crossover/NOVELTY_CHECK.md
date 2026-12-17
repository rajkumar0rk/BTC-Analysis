# BTC VWAP / VWMA crossover — novelty and pre-run record

Decision: PARTIAL OVERLAP — approved differential.

## Closest prior research inspected

1. \`scripts/research_selective_big_moves.py\` and
   \`analysis/selective_big_move_research/RESEARCH_REPORT.md\` tested session VWAP reclaim/continuation
   patterns with price action and higher-timeframe EMA context. They did not use a rolling VWMA
   crossing session VWAP as the entry/exit event.
2. Branch \`research/btc-v2-vwap-ema-rsi-proxy-20261213\`:
   \`scripts/backtest_btc_v2_vwap_ema_rsi_proxy.py\` tested 5m VWAP + EMA9/21 + RSI signals,
   next-1m-open execution, and Delta BTCUSD 1m history. It did not use VWMA.
   Its recorded results were 452 trades / -$38.7077 (exact session) and
   1,496 trades / -$204.0122 (24h), at 0.001 BTC with modeled taker fee, GST and 5-point
   adverse slippage per side.
3. Branch \`research/btc-orb-vwap-ema-adx-scalper-20261213\`:
   \`scripts/backtest_btc_orb_vwap_ema_adx_scalper.py\` tested an IST opening-range breakout with
   session VWAP, EMA9/21, ADX and relative-volume filters, ATR stop and 1.5R target. The
   successful workflow artifact (run 49113538868) reported 590 trades, 23.05% wins,
   PF 0.134 and -$316.887 at 0.005 BTC. It did not use VWMA.
4. The archived retired-research tree was checked for VWAP/VWMA-named research paths and had
   no matching paths. The proposed setup is not a Stage24 15m structure breakout or Stage25
   hourly trend setup.

## Incremental hypothesis

The distinct variable is the relationship between:
- session VWAP: cumulative typical-price × volume / cumulative volume, reset each IST calendar day;
- VWMA: rolling close × volume / rolling volume over a fixed number of completed 5m candles.

A long event occurs only when VWMA crosses above session VWAP and the completed 5m close is
above both. A short event is the symmetric cross below with close below both. An open position
exits on the opposite VWMA/VWAP cross. No EMA, RSI, ADX, opening-range, volume-ratio or other
filters are added.

## Frozen test specification

- Instrument/source: Delta Exchange India BTCUSD perpetual 1m OHLCV from this repository's main branch.
- Signal bars: completed 5m candles, built only from five consecutive 1m observations.
- Execution: next 1m candle open after signal confirmation.
- VWMA lengths: 20 and 50 completed 5m bars, reported as two independent predeclared sensitivity
  variants; neither is selected after seeing results.
- VWAP anchor: IST calendar day; typical price is (high + low + close) / 3.
- Position limit: one net position per variant; no pyramiding.
- Exit: opposite VWMA/VWAP cross; force-flat at the end of every contiguous data segment.
- Size: fixed 0.001 BTC, only to express comparable USD P&L; no account-return or leverage claim.
- Costs: 0.05% taker fee per side plus 18% GST on fees; 5 BTC price points adverse slippage per side.
- No stop, target, funding, spread, order-book, market-impact, margin or liquidation simulation.
- No parameter optimization; report 2025 and 2026 separately and preserve monthly results.
- All BTC historical periods have been inspected in previous research; 2026 is not a virgin holdout.
  This run is a differential exploratory test, not independent validation.

## Data caveats

The main-branch manifest says timestamps are "as_returned_by_API" and does not independently
attest candle-open versus candle-close labels. The script explicitly assumes 1m timestamps are
candle opens to aggregate 5m bars and execute at the next 1m open. It must not be represented as
verified exchange fill replay.

The current manifest records 1,440 missing 1m observations in November 2026. The script splits
the dataset at every discontinuity, omits incomplete 5m bars, and never fabricates candles.
IST months not fully covered by the observed minute index are marked incomplete. December 2026
is partial at the current archive endpoint.

Outputs belong only under \`analysis/btc_vwap_vwma_crossover/\`; do not modify older reports.
