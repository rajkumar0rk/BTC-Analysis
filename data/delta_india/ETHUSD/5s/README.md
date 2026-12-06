# Delta India ETHUSD perpetual, 5-second candles

Source: [Delta Exchange India candles API](https://api.india.delta.exchange/v2/history/candles), `symbol=ETHUSD`, `resolution=5s`.

- UTC coverage: 2026-11-05T00:00:00+00:00 through 2026-12-06T12:01:45+00:00 (interval open timestamps).
- Candles: 544,339; missing 5-second slots: 3.
- One gzip CSV per UTC day; columns match the BTC archive: `time,open,high,low,close,volume`.
- `time` is Unix seconds. Volume is as returned by Delta.
- No missing intervals were fabricated. The manifest records gaps, counts and SHA-256 hashes.
- Candles are based on trades; they do not prove bid/ask prices, quote order or maker fills.
