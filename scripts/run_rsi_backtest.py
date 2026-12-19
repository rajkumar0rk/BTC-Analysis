# scripts/run_rsi_backtest.py
from datetime import datetime, timezone
from decimal import Decimal as D
from pathlib import Path
import hashlib
import json

from btc_analysis.contracts import (
    BacktestConfig,
    StrategyRef,
    Instrument,
    DatasetRef,
    CostModel,
    IntrabarPolicy,
    MarginMode,
    AssetClass,
    Timeframe,
)
from btc_analysis.backtest import run_backtest
from btc_analysis.strategies.rsi_reversal import RSIReversalScalp

# ---- 1. Instrument ----
instrument = Instrument(
    venue="BINANCE",
    symbol="BTCUSD",
    asset_class=AssetClass.CRYPTO_PERPETUAL,
    quote_currency="USD",
    settlement_currency="USD",
    tick_size=D("0.01"),
    lot_size=D("0.001"),
    contract_multiplier=D("1"),
)

# ---- 2. Dataset reference (point to your pinned manifest) ----
# For a quick local test you can use the repo’s bundled data, but for CI
# you should pin a manifest with a verified digest.
manifest_path = Path("data/manifest_btcusd_1m.json")
manifest = json.loads(manifest_path.read_text())
dataset = DatasetRef(
    dataset_id=manifest["dataset_id"],
    instrument=instrument,
    kind=manifest["kind"],                 # e.g. DataKind.OHLCV
    timeframe=Timeframe(60),               # 1 minute
    start_utc=datetime.fromisoformat(manifest["start_utc"]),
    end_utc=datetime.fromisoformat(manifest["end_utc"]),
    manifest_sha256=manifest["manifest_sha256"],
    coverage_verified=True,
    gap_count=0,
)

# ---- 3. Strategy reference (code + parameter hashes) ----
strategy_code = Path("src/btc_analysis/strategies/rsi_reversal.py").read_bytes()
strategy_ref = StrategyRef(
    strategy_id="RSIReversalScalp",
    version="0.1.0",
    code_sha256=hashlib.sha256(strategy_code).hexdigest(),
    parameters_sha256=hashlib.sha256(b"{}").hexdigest(),
)

# ---- 4. Backtest configuration ----
config = BacktestConfig(
    strategy=strategy_ref,
    instrument=instrument,
    datasets=(dataset,),
    start_utc=datetime(2025, 1, 1, tzinfo=timezone.utc),
    end_utc=datetime(2025, 12, 31, tzinfo=timezone.utc),
    signal_timeframe=Timeframe(60),
    execution_timeframe=Timeframe(60),
    initial_equity=D("10000"),
    account_currency="USD",
    leverage=D("1"),
    margin_mode=MarginMode.CASH,
    costs=CostModel(),                     # zero fees for a first smoke test
    intrabar_policy=IntrabarPolicy.BOTH_PATHS,
    reporting_timezone="UTC",
    calendar_id="24/7",
    allow_data_gaps=False,
)

# ---- 5. Candle factories ----
def candle_factory():
    """Yield Candle objects from your Parquet/CSV store."""
    # Replace with your actual loader.
    from btc_analysis.data.loaders import iter_candles
    yield from iter_candles(dataset, start=config.start_utc, end=config.end_utc)

def warmup_factory():
    """Yield candles covering the warmup period (RSI+ATR need ~200 bars)."""
    from btc_analysis.data.loaders import iter_candles
    yield from iter_candles(dataset, start=datetime(2024, 12, 25, tzinfo=timezone.utc),
                            end=config.start_utc)

# ---- 6. Run ----
result = run_backtest(
    config=config,
    strategy_factory=lambda: RSIReversalScalp(Timeframe(60)),
    candle_factory=candle_factory,
    linear_contract=True,
    dataset_manifest_sha256=dataset.manifest_sha256,
    warmup_start_utc=datetime(2024, 12, 25, tzinfo=timezone.utc),
    warmup_factory=warmup_factory,
)

# ---- 7. Print a compact summary ----
for scenario in result.scenarios:
    print(f"Scenario: {scenario.path}")
    print(f"  Final equity: {scenario.final_equity}")
    print(f"  Net PnL: {scenario.net_pnl}")
    print(f"  Max drawdown: {scenario.max_event_drawdown_pct}%")
    print(f"  Closed trades: {len(scenario.closed_trades)}")
