"""Stage checksum-verified BTC-Analysis 1m data in runner-local scratch."""
from pathlib import Path
import hashlib
import json
import os
import sys
import pandas as pd

root = Path(__file__).resolve().parent
archive = Path(os.environ["GITHUB_WORKSPACE"]) / "data/delta_india/BTCUSD/1m"
manifest = json.loads((archive / "manifest.json").read_text())
assert manifest["symbol"] == "BTCUSD" and manifest["resolution"] == "1m"
out = root / "data/btc"
out.mkdir(parents=True, exist_ok=True)
parts = {p["file"]: p for p in manifest["partitions"]}
for month in range(1, 10):
    name = f"2026-{month:02d}.csv.gz"
    meta = parts[name]
    path = archive / name
    assert hashlib.sha256(path.read_bytes()).hexdigest() == meta["sha256_gzip"], name
    df = pd.read_csv(path)
    assert len(df) == meta["observed_candles"] == meta["expected_minutes"], name
    assert meta["missing_minutes"] == 0
    ts = pd.to_datetime(df.pop("time"), unit="s", utc=True)
    expected = pd.date_range(meta["utc_start"], pd.Timestamp(meta["utc_end_exclusive"]) - pd.Timedelta(minutes=1), freq="1min")
    assert pd.DatetimeIndex(ts).equals(expected), name
    df.index = pd.DatetimeIndex(ts, name="timestamp")
    cols = ["open","high","low","close","volume"]
    df = df[cols].apply(pd.to_numeric, errors="raise")
    assert not df.isna().any().any() and (df.volume >= 0).all()
    bars = df.resample("5min", label="left", closed="left").agg({"open":"first","high":"max","low":"min","close":"last","volume":"sum"})
    assert (df.close.resample("5min").count() == 5).all()
    assert len(bars) * 5 == len(df)
    bars.to_csv(out / f"btc_5m_2026-{month:02d}.csv")
    print(f"{name}: verified {len(df)} native 1m -> {len(bars)} complete 5m", flush=True)
print("Research assumption: API timestamps treated as candle opens, matching original strategy. Not independently attested.")
