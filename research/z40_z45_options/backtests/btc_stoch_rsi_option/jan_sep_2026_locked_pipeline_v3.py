from __future__ import annotations

"""
JANUARY–SEPTEMBER 2026 — REUSE-FIRST DOWNLOAD + LOCKED FA125 Z40/Z45 BACKTEST (V2)
========================================================================

Locked configurations:

Candidate A
    B + F1 + FA125/H6 + M30 + Z40
    B + F1 + FA150/H6 + M30 + Z40
    B + F1 + FA200/H6 + M30 + Z40

Candidate B
    B + F1 + FA125/H6 + M30 + Z45
    B + F1 + FA150/H6 + M30 + Z45
    B + F1 + FA200/H6 + M30 + Z45

Default period:
    2026-01 through 2026-09

Reuse policy:
- Existing BTC monthly CSVs are inspected and reused when complete.
- Partial BTC months are completed by downloading ONLY missing 5-minute ranges,
  then saved as a NEW file. Existing BTC files are never overwritten.
- Existing option product-cache JSON files are reused.
- Missing product-cache months are downloaded in ONE products pagination pass.
- Existing option MARK candle CSVs are reused. Missing coverage is merged into
  the existing candle files using the project's existing recovery helper.
- Frozen 30/70 signals are regenerated from the selected complete BTC file for
  consistency across all nine months. Same-label signal files are reused.
- Existing source/result files are never overwritten.
- Same-label completed frozen-engine runs are reused, allowing resume after an
  interrupted multi-month run.

Required project file:
    backtests/btc_stoch_rsi_option/
        btc_stoch_rsi_may_fa_no_m30_z40_z45_v2_fixed.py

Existing project helpers reused:
    btc_stoch_rsi_signal_cli.py
    diagnose_stoch_rsi_atm_selection_cli.py
    download_stoch_rsi_true_atm_candles_cli.py

Data/API model:
- Delta Exchange India BTCUSD 5m underlying OHLC.
- Nearest-expiry ATM BTC options.
- Historical option MARK OHLC, not executable bid/ask.
- Delta fee + GST included in post-processing.
- Spread/slippage/income tax excluded.
"""

import argparse
import contextlib
import importlib
import importlib.util
import json
import re
import sys
import time
from datetime import datetime, timedelta, timezone
from pathlib import Path
from typing import Any, Iterable
from urllib.error import HTTPError, URLError
from urllib.parse import urlencode
from urllib.request import Request, urlopen

import pandas as pd


# =============================================================================
# PATHS / CORE
# =============================================================================

MODULE_DIR = Path(__file__).resolve().parent
PROJECT_ROOT = Path(__file__).resolve().parents[2]
BACKTEST_DIR = PROJECT_ROOT / "backtests"
DATA_DIR = PROJECT_ROOT / "data"
BTC_DIR = DATA_DIR / "btc"
PRODUCT_CACHE_DIR = DATA_DIR / "options" / "product_cache"
OPTION_CANDLE_DIR = DATA_DIR / "options" / "candles"

CORE_NAME = (
    "backtests.btc_stoch_rsi_option."
    "btc_stoch_rsi_may_fa_no_m30_z40_z45_v2_fixed"
)

try:
    core = importlib.import_module(CORE_NAME)
except Exception as exc:
    raise ImportError(
        "\nCould not import the required compatibility core:\n"
        f"  {CORE_NAME}\n\n"
        "Make sure this file exists:\n"
        "  backtests\\btc_stoch_rsi_option\\"
        "btc_stoch_rsi_may_fa_no_m30_z40_z45_v2_fixed.py\n"
    ) from exc

baseline = core.baseline
frozen = core.frozen

baseline.PROJECT_ROOT = PROJECT_ROOT
baseline.PRODUCT_CACHE_DIR = PRODUCT_CACHE_DIR
baseline.OPTION_CANDLE_DIR = OPTION_CANDLE_DIR
baseline.SIGNALS_PATH = BACKTEST_DIR / "stoch_rsi_signals.csv"
baseline.TRADES_OUTPUT_PATH = BACKTEST_DIR / "stoch_rsi_option_trades.csv"
baseline.SKIPS_OUTPUT_PATH = BACKTEST_DIR / "stoch_rsi_option_skips.csv"

frozen.PROJECT_ROOT = PROJECT_ROOT

GATES = ("FA125",)
CASE_ORDER = ("Z40", "Z45")

START_MONTH = 1
END_MONTH = 9
YEAR = 2026


# =============================================================================
# DELTA PUBLIC API
# =============================================================================

BASE_URL = "https://api.india.delta.exchange"
CANDLES_URL = f"{BASE_URL}/v2/history/candles"

RESOLUTION = "5m"
MAX_CANDLES_PER_REQUEST = 2000
CANDLE_SECONDS = 300
MAX_WINDOW_SECONDS = MAX_CANDLES_PER_REQUEST * CANDLE_SECONDS
REQUEST_DELAY_SECONDS = 0.20
HTTP_TIMEOUT_SECONDS = 60
MAX_RETRIES = 5


def safe_label(value: str) -> str:
    cleaned = re.sub(r"[^A-Za-z0-9._-]+", "-", value.strip()).strip("-._")
    if not cleaned:
        raise ValueError("Label becomes empty after sanitization")
    return cleaned


def month_key(month: int) -> str:
    return f"{month:02d}"


def period_name(month: int) -> str:
    return f"{YEAR}-{month:02d}"


def month_bounds(month: int) -> tuple[datetime, datetime]:
    start = datetime(YEAR, month, 1, tzinfo=timezone.utc)
    if month == 12:
        end = datetime(YEAR + 1, 1, 1, tzinfo=timezone.utc)
    else:
        end = datetime(YEAR, month + 1, 1, tzinfo=timezone.utc)
    return start, end


def get_json(url: str, params: dict[str, object]) -> dict[str, Any]:
    request = Request(
        f"{url}?{urlencode(params)}",
        headers={
            "Accept": "application/json",
            "User-Agent": "nautilus-jan-sep-2026-validation/1.0",
        },
    )

    last_error: Exception | None = None

    for attempt in range(1, MAX_RETRIES + 1):
        try:
            with urlopen(request, timeout=HTTP_TIMEOUT_SECONDS) as response:
                payload = json.loads(response.read().decode("utf-8"))

            if not isinstance(payload, dict) or payload.get("success") is not True:
                raise RuntimeError(f"Delta API failure: {payload}")

            return payload

        except (TimeoutError, URLError) as exc:
            last_error = exc
            print(f"Network error {attempt}/{MAX_RETRIES}: {exc}")

        except HTTPError as exc:
            last_error = exc
            try:
                body = exc.read().decode("utf-8")
            except Exception:
                body = ""
            print(f"HTTP {exc.code}: {body}")
            if exc.code != 429 and not (500 <= exc.code <= 599):
                raise

        if attempt < MAX_RETRIES:
            delay = min(attempt * 3, 15)
            print(f"Retrying in {delay}s...")
            time.sleep(delay)

    raise RuntimeError("Delta API request failed after retries") from last_error


def fetch_candles(symbol: str, start: int, end: int) -> list[dict[str, Any]]:
    rows: list[dict[str, Any]] = []
    cursor = start

    while cursor <= end:
        chunk_end = min(cursor + MAX_WINDOW_SECONDS - 1, end)
        payload = get_json(
            CANDLES_URL,
            {
                "resolution": RESOLUTION,
                "symbol": symbol,
                "start": cursor,
                "end": chunk_end,
            },
        )
        result = payload.get("result", [])
        if isinstance(result, list):
            rows.extend(item for item in result if isinstance(item, dict))

        cursor = chunk_end + 1
        time.sleep(REQUEST_DELAY_SECONDS)

    unique: dict[int, dict[str, Any]] = {}
    for row in rows:
        if "time" in row:
            unique[int(row["time"])] = row

    return [unique[key] for key in sorted(unique)]


# =============================================================================
# BTC MONTHLY DATA — REUSE + FILL ONLY MISSING RANGES
# =============================================================================

KNOWN_BTC_ALIASES: dict[int, tuple[str, ...]] = {
    1: (
        "btc_5m_jan_2026_validation.csv",
        "btc_5m_january_validation.csv",
    ),
    2: (
        "btc_5m_feb_2026_validation.csv",
        "btc_5m_february_validation.csv",
    ),
    3: (
        "btc_5m_mar_2026_validation.csv",
        "btc_5m_march_validation.csv",
    ),
    4: (
        "btc_5m_apr_2026_validation.csv",
        "btc_5m_april_validation.csv",
    ),
    5: (
        "btc_5m_may_validation.csv",
        "btc_5m_may_2026_validation.csv",
    ),
    6: (
        "btc_5m_june_stoch_validation.csv",
        "btc_5m_june_validation.csv",
    ),
    7: (
        "btc_5m_july_validation.csv",
        "btc_5m_july_stoch_validation.csv",
    ),
    8: (
        "btc_5m.csv",
        "btc_5m_august_validation.csv",
    ),
    9: (
        "btc_5m_sep_validation.csv",
        "btc_5m_september_validation.csv",
    ),
}


def btc_candidates(month: int, label: str) -> list[Path]:
    candidates = [
        BTC_DIR / f"btc_5m_2026-{month:02d}_reuse_complete_{label}.csv",
        BTC_DIR / f"btc_5m_2026-{month:02d}.csv",
    ]
    candidates.extend(BTC_DIR / name for name in KNOWN_BTC_ALIASES.get(month, ()))

    # Include other obviously month-tagged CSVs, without blindly using unrelated data.
    tokens = {
        f"2026-{month:02d}",
        f"2026_{month:02d}",
    }
    if month == 1:
        tokens.update({"jan", "january"})
    elif month == 2:
        tokens.update({"feb", "february"})
    elif month == 3:
        tokens.update({"mar", "march"})
    elif month == 4:
        tokens.update({"apr", "april"})
    elif month == 5:
        tokens.update({"may"})
    elif month == 6:
        tokens.update({"jun", "june"})
    elif month == 7:
        tokens.update({"jul", "july"})
    elif month == 8:
        tokens.update({"aug", "august"})
    elif month == 9:
        tokens.update({"sep", "sept", "september"})

    if BTC_DIR.exists():
        for path in BTC_DIR.glob("*.csv"):
            name = path.name.lower()
            if any(token in name for token in tokens):
                candidates.append(path)

    deduped: list[Path] = []
    seen: set[Path] = set()
    for path in candidates:
        path = path.resolve()
        if path not in seen:
            deduped.append(path)
            seen.add(path)
    return deduped


def normalize_btc_frame_to_5m(
    df: pd.DataFrame,
    *,
    source_name: str,
) -> pd.DataFrame:
    """
    Normalize an underlying BTC OHLC frame to real 5-minute candles.

    Why:
    Delta history responses/files may contain 1-minute rows even when the
    surrounding experiment expects 5-minute bars. January 2026 showed exactly
    44,640 rows (= one row/minute for 31 days). Feeding those directly into the
    Stoch-RSI signal engine would be wrong.

    Behavior:
    - already-5m data: preserve it as one candle per 5m timestamp;
    - 1m data: aggregate 5 consecutive 1m candles into OHLCV 5m bars;
    - no forward fill / synthetic prices.
    """
    if df.empty:
        return pd.DataFrame(
            columns=["timestamp", "open", "high", "low", "close", "volume"]
        )

    work = df.copy()
    work["timestamp"] = pd.to_datetime(
        work["timestamp"], utc=True, errors="raise"
    )

    for col in ("open", "high", "low", "close"):
        work[col] = pd.to_numeric(work[col], errors="raise")

    if "volume" not in work.columns:
        work["volume"] = 0.0

    work["volume"] = pd.to_numeric(
        work["volume"], errors="coerce"
    ).fillna(0.0)

    work = (
        work[["timestamp", "open", "high", "low", "close", "volume"]]
        .sort_values("timestamp", kind="stable")
        .drop_duplicates(subset=["timestamp"], keep="last")
        .reset_index(drop=True)
    )

    diffs = (
        work["timestamp"]
        .diff()
        .dropna()
        .dt.total_seconds()
    )
    positive_diffs = diffs[diffs > 0]

    median_seconds = (
        float(positive_diffs.median())
        if not positive_diffs.empty
        else 300.0
    )

    # If cadence is materially below 5m, treat rows as sub-5m source data and
    # construct true OHLC 5m bars. For native 5m data, resampling is identity.
    sub_5m_source = median_seconds < 240.0

    indexed = work.set_index("timestamp")

    agg = indexed.resample(
        "5min",
        label="left",
        closed="left",
    ).agg(
        open=("open", "first"),
        high=("high", "max"),
        low=("low", "min"),
        close=("close", "last"),
        volume=("volume", "sum"),
    )

    counts = indexed["close"].resample(
        "5min",
        label="left",
        closed="left",
    ).count()

    if sub_5m_source:
        # For a normal 1m source, require all 5 constituent candles so we do
        # not silently create a partial 5m OHLC bar.
        expected_subbars = max(
            1,
            int(round(300.0 / max(median_seconds, 1.0))),
        )
        valid = counts >= expected_subbars
        agg = agg.loc[valid]

        print(
            f"NORMALIZE BTC {source_name}: "
            f"detected ~{median_seconds:.0f}s cadence -> "
            f"aggregating to 5m; source_rows={len(work)} "
            f"output_rows={len(agg)}"
        )

    agg = agg.dropna(
        subset=["open", "high", "low", "close"]
    )

    return agg.reset_index()


def load_btc_rows_for_month(path: Path, month: int) -> pd.DataFrame:
    df = pd.read_csv(path)
    required = {"timestamp", "open", "high", "low", "close"}
    missing = required - set(df.columns)
    if missing:
        raise ValueError(f"{path} missing BTC columns: {sorted(missing)}")

    df = df.copy()
    df["timestamp"] = pd.to_datetime(df["timestamp"], utc=True, errors="raise")

    start, end = month_bounds(month)
    start_ts = pd.Timestamp(start)
    end_ts = pd.Timestamp(end)

    df = df[
        (df["timestamp"] >= start_ts)
        & (df["timestamp"] < end_ts)
    ].copy()

    return normalize_btc_frame_to_5m(
        df,
        source_name=path.name,
    )


def expected_btc_index(month: int) -> pd.DatetimeIndex:
    start, end = month_bounds(month)
    return pd.date_range(
        start=pd.Timestamp(start),
        end=pd.Timestamp(end) - pd.Timedelta(minutes=5),
        freq="5min",
        tz="UTC",
    )


def missing_ranges(missing: pd.DatetimeIndex) -> list[tuple[pd.Timestamp, pd.Timestamp]]:
    if len(missing) == 0:
        return []

    values = sorted(pd.Timestamp(x) for x in missing)
    ranges: list[tuple[pd.Timestamp, pd.Timestamp]] = []
    start = values[0]
    prev = values[0]

    for current in values[1:]:
        if current - prev == pd.Timedelta(minutes=5):
            prev = current
            continue
        ranges.append((start, prev))
        start = current
        prev = current

    ranges.append((start, prev))
    return ranges


def normalize_api_candles(rows: Iterable[dict[str, Any]]) -> pd.DataFrame:
    normalized: list[dict[str, Any]] = []

    for row in rows:
        if "time" not in row:
            continue
        ts = datetime.fromtimestamp(int(row["time"]), tz=timezone.utc)
        normalized.append(
            {
                "timestamp": pd.Timestamp(ts),
                "open": row.get("open"),
                "high": row.get("high"),
                "low": row.get("low"),
                "close": row.get("close"),
                "volume": row.get("volume", 0.0),
            }
        )

    if not normalized:
        return pd.DataFrame(
            columns=["timestamp", "open", "high", "low", "close", "volume"]
        )

    return normalize_btc_frame_to_5m(
        pd.DataFrame(normalized),
        source_name="Delta API response",
    )


def choose_best_existing_btc(month: int, label: str) -> tuple[Path | None, pd.DataFrame]:
    best_path: Path | None = None
    best_df = pd.DataFrame()
    best_rows = -1

    for path in btc_candidates(month, label):
        if not path.exists():
            continue
        try:
            df = load_btc_rows_for_month(path, month)
        except Exception as exc:
            print(f"SKIP BTC candidate {path.name}: {exc}")
            continue
        if len(df) > best_rows:
            best_rows = len(df)
            best_path = path
            best_df = df

    return best_path, best_df


def ensure_btc_month(month: int, label: str) -> Path:
    expected = expected_btc_index(month)
    best_path, existing = choose_best_existing_btc(month, label)

    have = pd.DatetimeIndex(existing["timestamp"]) if not existing.empty else pd.DatetimeIndex([])
    missing = expected.difference(have)

    if best_path is not None and len(missing) == 0:
        print(
            f"REUSE BTC {period_name(month)}: {best_path} "
            f"normalized_5m_rows={len(existing)} complete=100%"
        )

        # If the existing source was sub-5m, write a NEW normalized 5m copy so
        # downstream signal generation receives true 5m candles. Never overwrite
        # the user's original source file.
        raw_rows = len(pd.read_csv(best_path))
        if raw_rows != len(existing):
            normalized_out = (
                BTC_DIR
                / f"btc_5m_2026-{month:02d}_normalized5m_{label}.csv"
            )

            if normalized_out.exists():
                print(
                    f"REUSE normalized BTC {period_name(month)}: "
                    f"{normalized_out}"
                )
                return normalized_out

            save = existing.copy()
            save["timestamp"] = save["timestamp"].map(
                lambda x: pd.Timestamp(x).isoformat()
            )
            save.to_csv(normalized_out, index=False)

            print(
                f"SAVED normalized BTC {period_name(month)}: "
                f"{normalized_out} rows={len(save)}"
            )
            return normalized_out

        return best_path

    if best_path is not None:
        print(
            f"PARTIAL BTC {period_name(month)}: {best_path} "
            f"rows={len(existing)} missing_5m={len(missing)}"
        )
    else:
        print(
            f"MISSING BTC {period_name(month)}: "
            f"need {len(expected)} x 5m candles"
        )

    downloaded_parts: list[pd.DataFrame] = []

    for i, (gap_start, gap_end) in enumerate(missing_ranges(missing), 1):
        # Request through the end of the final missing 5m candle.
        start_seconds = int(gap_start.timestamp())
        end_seconds = int((gap_end + pd.Timedelta(minutes=5) - pd.Timedelta(seconds=1)).timestamp())

        print(
            f"  BTC gap {i}: {gap_start} -> {gap_end} "
            f"({int((gap_end - gap_start) / pd.Timedelta(minutes=5)) + 1} bars)"
        )

        rows = fetch_candles("BTCUSD", start_seconds, end_seconds)
        downloaded_parts.append(normalize_api_candles(rows))

    combined_parts = [existing] if not existing.empty else []
    combined_parts.extend(df for df in downloaded_parts if not df.empty)

    if not combined_parts:
        raise RuntimeError(f"No BTC data available for {period_name(month)}")

    combined = (
        pd.concat(combined_parts, ignore_index=True)
        .sort_values("timestamp", kind="stable")
        .drop_duplicates(subset=["timestamp"], keep="last")
        .reset_index(drop=True)
    )

    start, end = month_bounds(month)
    combined = combined[
        (combined["timestamp"] >= pd.Timestamp(start))
        & (combined["timestamp"] < pd.Timestamp(end))
    ].copy()

    final_missing = expected.difference(pd.DatetimeIndex(combined["timestamp"]))

    if len(final_missing) > 0:
        raise RuntimeError(
            f"BTC {period_name(month)} still has {len(final_missing)} missing 5m bars "
            "after recovery."
        )

    out = BTC_DIR / f"btc_5m_2026-{month:02d}_reuse_complete_{label}.csv"
    if out.exists():
        # A same-label complete file should have been selected above.
        raise FileExistsError(f"Refusing to overwrite existing BTC output: {out}")

    BTC_DIR.mkdir(parents=True, exist_ok=True)
    save = combined.copy()
    save["timestamp"] = save["timestamp"].map(lambda x: pd.Timestamp(x).isoformat())
    save.to_csv(out, index=False)

    print(
        f"SAVED BTC {period_name(month)}: {out} "
        f"rows={len(save)} complete=100%"
    )
    return out


# =============================================================================
# PRODUCT CACHE — REUSE EXISTING; FETCH ALL MISSING MONTHS IN ONE PASS
# =============================================================================

def product_cache_path(month: int) -> Path:
    return PRODUCT_CACHE_DIR / f"btc_options_expired_2026-{month:02d}.json"


def load_product_downloader():
    candidates = (
        DATA_DIR / "download_delta_expired_btc_option_products.py",
        MODULE_DIR / "download_delta_expired_btc_option_products.py",
        BACKTEST_DIR / "download_delta_expired_btc_option_products.py",
    )

    script = next((p for p in candidates if p.exists()), None)
    if script is None:
        raise FileNotFoundError(
            "Could not find download_delta_expired_btc_option_products.py"
        )

    spec = importlib.util.spec_from_file_location(
        "delta_expired_product_downloader_reuse",
        script,
    )
    if spec is None or spec.loader is None:
        raise RuntimeError(f"Could not load product downloader: {script}")

    module = importlib.util.module_from_spec(spec)
    sys.modules[spec.name] = module
    spec.loader.exec_module(module)
    return module


def product_count(path: Path) -> int:
    try:
        payload = json.loads(path.read_text(encoding="utf-8"))
        result = payload.get("result", [])
        return len(result) if isinstance(result, list) else 0
    except Exception:
        return 0


def ensure_product_caches(main_months: list[int]) -> None:
    # Add October metadata because a late-September signal can legitimately
    # need the next calendar month's nearest eligible expiry.
    needed = sorted(set(main_months + [min(max(main_months) + 1, 12)]))

    PRODUCT_CACHE_DIR.mkdir(parents=True, exist_ok=True)

    missing: list[int] = []

    for month in needed:
        path = product_cache_path(month)
        if path.exists():
            print(
                f"REUSE products 2026-{month:02d}: "
                f"{path} products={product_count(path)}"
            )
        else:
            missing.append(month)

    if not missing:
        return

    downloader = load_product_downloader()

    print()
    print(
        "Downloading Delta expired/settled option catalog ONCE "
        f"for missing months: {', '.join(f'2026-{m:02d}' for m in missing)}"
    )

    all_products = downloader.fetch_expired_options()

    for month in missing:
        path = product_cache_path(month)
        start, end = downloader.parse_month(f"2026-{month:02d}")
        selected = downloader.filter_month(
            all_products,
            start=start,
            end=end,
        )

        if not selected:
            if month in main_months:
                raise RuntimeError(
                    f"No expired/settled BTC option products found for 2026-{month:02d}"
                )
            print(
                f"WARNING: no products found for optional next month 2026-{month:02d}; "
                "continuing."
            )
            continue

        payload = {
            "success": True,
            "result": selected,
            "meta": {
                "source": str(getattr(downloader, "PRODUCTS_URL", "")),
                "states": ["expired", "settled"],
                "contract_types": ["call_options", "put_options"],
                "underlying": "BTC",
                "settlement_month": f"2026-{month:02d}",
                "generated_at": datetime.now(timezone.utc).isoformat(),
                "reuse_pipeline": True,
            },
        }

        if path.exists():
            raise FileExistsError(f"Refusing to overwrite product cache: {path}")

        path.write_text(
            json.dumps(payload, indent=2, ensure_ascii=False),
            encoding="utf-8",
        )
        print(
            f"SAVED products 2026-{month:02d}: "
            f"{path} products={len(selected)}"
        )


# =============================================================================
# SIGNALS — CONSISTENT FROZEN 30/70
# =============================================================================

_signal_cli = None


def signal_cli_module():
    global _signal_cli
    if _signal_cli is None:
        _signal_cli = core.import_legacy_backtest_module("btc_stoch_rsi_signal_cli")
        if hasattr(_signal_cli, "PROJECT_ROOT"):
            _signal_cli.PROJECT_ROOT = PROJECT_ROOT
        _signal_cli.STOCH_OVERSOLD = 30.0
        _signal_cli.STOCH_OVERBOUGHT = 70.0
    return _signal_cli


def signal_path(month: int, label: str) -> Path:
    return MODULE_DIR / f"stoch_rsi_signals_2026-{month:02d}_30_70_{label}.csv"


def ensure_signals(month: int, btc_path: Path, label: str) -> Path:
    out = signal_path(month, label)

    if out.exists():
        print(
            f"REUSE signals {period_name(month)}: "
            f"{out} rows={len(pd.read_csv(out))}"
        )
        return out

    cli = signal_cli_module()
    print(f"Generating frozen B 30/70 signals for {period_name(month)}...")

    # Keep verbose Nautilus signal-generation output out of the main terminal.
    log_path = BACKTEST_DIR / f"signal_generation_2026-{month:02d}_{label}.log"
    if log_path.exists():
        raise FileExistsError(f"Refusing to overwrite signal log: {log_path}")

    with log_path.open("w", encoding="utf-8") as log:
        with contextlib.redirect_stdout(log):
            cli.run_backtest(
                csv_path=btc_path.resolve(),
                output_path=out.resolve(),
                dataset_tag=f"2026-{month:02d}-30-70-{label}",
            )

    if not out.exists():
        raise RuntimeError(
            f"Signal generation produced no CSV for {period_name(month)}. "
            f"Inspect {log_path}"
        )

    print(
        f"SAVED signals {period_name(month)}: "
        f"{out} rows={len(pd.read_csv(out))}"
    )
    return out


def load_signals(path: Path) -> pd.DataFrame:
    df = pd.read_csv(path)
    required = {"timestamp", "signal", "price"}
    missing = required - set(df.columns)
    if missing:
        raise ValueError(f"{path} missing signal columns: {sorted(missing)}")

    df = df.copy()
    df["timestamp"] = pd.to_datetime(df["timestamp"], utc=True, errors="raise")
    df["signal"] = df["signal"].astype(str).str.upper().str.strip()
    df["price"] = pd.to_numeric(df["price"], errors="raise")

    return (
        df[df["signal"].isin(["CALL", "PUT"])]
        .sort_values("timestamp", kind="stable")
        .drop_duplicates(subset=["timestamp", "signal"], keep="first")
        .reset_index(drop=True)
    )


def apply_f1(df: pd.DataFrame) -> pd.DataFrame:
    ts = pd.to_datetime(df["timestamp"], utc=True, errors="raise")
    return df.loc[ts.dt.hour < 16].copy().reset_index(drop=True)


def load_btc_for_m30(path: Path) -> pd.DataFrame:
    btc = pd.read_csv(path)
    btc["timestamp"] = pd.to_datetime(btc["timestamp"], utc=True, errors="raise")
    btc["close"] = pd.to_numeric(btc["close"], errors="raise")
    return (
        btc.sort_values("timestamp", kind="stable")
        .drop_duplicates(subset=["timestamp"], keep="last")
        .reset_index(drop=True)
    )


def apply_m30(
    df: pd.DataFrame,
    btc: pd.DataFrame,
) -> tuple[pd.DataFrame, pd.DataFrame]:
    kept: list[int] = []
    diag: list[dict[str, object]] = []

    for idx, row in df.iterrows():
        signal_time = pd.Timestamp(row["timestamp"])
        side = str(row["signal"]).upper()
        hist = btc[btc["timestamp"] < signal_time]

        if len(hist) < 7:
            m30_pct = None
            accepted = False
            reason = "INSUFFICIENT_BTC_HISTORY"
        else:
            last = hist.iloc[-1]
            old = hist.iloc[-7]
            m30_pct = (
                float(last["close"]) / float(old["close"]) - 1.0
            ) * 100.0
            direction = 1.0 if side == "CALL" else -1.0
            accepted = direction * m30_pct > 0.0
            reason = "PASS" if accepted else "M30_NOT_ALIGNED"

        diag.append(
            {
                "signal_index": idx,
                "signal_time": signal_time,
                "signal": side,
                "m30_pct": m30_pct,
                "accepted": accepted,
                "reason": reason,
            }
        )

        if accepted:
            kept.append(idx)

    return df.loc[kept].copy().reset_index(drop=True), pd.DataFrame(diag)


# =============================================================================
# OPTION ATM COVERAGE — REUSE EXISTING / RECOVER MISSING
# =============================================================================

_audit_module = None
_recovery_module = None


def patch_helper_paths(module: object) -> None:
    if hasattr(module, "PROJECT_ROOT"):
        module.PROJECT_ROOT = PROJECT_ROOT
    if hasattr(module, "CANDLES_DIR"):
        module.CANDLES_DIR = OPTION_CANDLE_DIR


def audit_module():
    global _audit_module
    if _audit_module is None:
        _audit_module = core.import_legacy_backtest_module(
            "diagnose_stoch_rsi_atm_selection_cli"
        )
        patch_helper_paths(_audit_module)
    return _audit_module


def recovery_module():
    global _recovery_module
    if _recovery_module is None:
        _recovery_module = core.import_legacy_backtest_module(
            "download_stoch_rsi_true_atm_candles_cli"
        )
        patch_helper_paths(_recovery_module)
        _recovery_module.PRE_ENTRY_MINUTES = 40
        _recovery_module.CANDLES_DIR = OPTION_CANDLE_DIR
    return _recovery_module


def save_f1_audit_signals(
    month: int,
    signals: pd.DataFrame,
    label: str,
) -> Path:
    path = MODULE_DIR / f"stoch_rsi_signals_2026-{month:02d}_30_70_F1_{label}.csv"
    if path.exists():
        return path

    save = signals.copy()
    save["timestamp"] = pd.to_datetime(
        save["timestamp"], utc=True, errors="raise"
    ).map(lambda x: pd.Timestamp(x).isoformat())
    save.to_csv(path, index=False)
    return path


def run_or_reuse_audit(signals_path: Path, tag: str) -> Path:
    output = BACKTEST_DIR / f"stoch_rsi_atm_selection_audit_{tag}.csv"
    if output.exists():
        print(f"REUSE ATM audit: {output}")
        return output

    audit = audit_module()
    audit.run(signals_path=signals_path.resolve(), tag=tag)

    if not output.exists():
        raise RuntimeError(f"ATM audit did not create: {output}")
    return output


def recover_missing_exact_atm(audit_path: Path) -> None:
    recovery = recovery_module()
    windows = recovery.load_recovery_windows(audit_path)

    if not windows:
        print("REUSE option candles: no missing exact-ATM symbols in audit")
        return

    print(f"Recovering missing exact-ATM option candles: symbols={len(windows)}")
    total_added = 0

    for i, (symbol, (start, end, signal_count, _statuses)) in enumerate(
        sorted(windows.items()),
        1,
    ):
        rows = recovery.fetch_option_candles(symbol, start, end)
        before, added, after = recovery.merge_save_option_candles(symbol, rows)
        total_added += added

        if i <= 5 or i % 20 == 0 or i == len(windows):
            print(
                f"  [{i}/{len(windows)}] {symbol} "
                f"signals={signal_count} downloaded={len(rows)} "
                f"added={added} total={after}"
            )

    print(f"Exact-ATM recovery complete: new rows added={total_added}")

    # The first ATM audit caches missing symbols as None. After downloading
    # their CSVs, clear the cache so the next audit reads the new files.
    if hasattr(baseline, "_candle_cache"):
        baseline._candle_cache.clear()
        print("Cleared baseline option-candle cache after ATM recovery")


def local_candle_bounds(symbol: str) -> tuple[pd.Timestamp | None, pd.Timestamp | None]:
    path = OPTION_CANDLE_DIR / f"{symbol}.csv"
    if not path.exists():
        return None, None

    try:
        df = pd.read_csv(path, usecols=["timestamp"])
        if df.empty:
            return None, None
        ts = pd.to_datetime(df["timestamp"], utc=True, errors="raise")
        return ts.min(), ts.max()
    except Exception:
        return None, None


def ensure_h6_safe_windows(exact_audit: pd.DataFrame) -> None:
    """
    The exact-ATM audit proves the entry candle exists, but H6 additionally needs
    pre-entry history. Ensure each selected exact-ATM symbol spans at least:
        first signal - 40m
        through last signal + 65m

    Existing complete windows are reused without an API call.
    """
    if exact_audit.empty:
        return

    recovery = recovery_module()
    working = exact_audit[
        exact_audit["status"].astype(str) == "EXACT_ATM_SELECTED"
    ].copy()

    if working.empty:
        return

    working["signal_time"] = pd.to_datetime(
        working["signal_time"], utc=True, errors="raise"
    )

    working["symbol"] = working["selected_symbol"].fillna(
        working["expected_atm_symbol"]
    )

    groups = working.groupby("symbol", dropna=True)
    to_fetch: list[tuple[str, datetime, datetime, int]] = []

    for symbol, frame in groups:
        symbol = str(symbol)
        first_signal = frame["signal_time"].min()
        last_signal = frame["signal_time"].max()

        desired_start = first_signal - pd.Timedelta(minutes=40)
        desired_end = last_signal + pd.Timedelta(minutes=65)

        local_start, local_end = local_candle_bounds(symbol)

        if (
            local_start is not None
            and local_end is not None
            and local_start <= desired_start
            and local_end >= desired_end
        ):
            continue

        to_fetch.append(
            (
                symbol,
                desired_start.to_pydatetime(),
                desired_end.to_pydatetime(),
                len(frame),
            )
        )

    if not to_fetch:
        print("REUSE option candle H6 windows: all local ranges already sufficient")
        return

    print(f"Extending H6-safe option windows: symbols={len(to_fetch)}")
    total_added = 0

    for i, (symbol, start, end, signal_count) in enumerate(to_fetch, 1):
        rows = recovery.fetch_option_candles(symbol, start, end)
        before, added, after = recovery.merge_save_option_candles(symbol, rows)
        total_added += added

        if i <= 5 or i % 20 == 0 or i == len(to_fetch):
            print(
                f"  [{i}/{len(to_fetch)}] {symbol} "
                f"signals={signal_count} downloaded={len(rows)} "
                f"added={added} total={after}"
            )

    print(f"H6 window extension complete: new rows added={total_added}")

    # H6 recovery can extend already-cached candle DataFrames, so refresh them.
    if hasattr(baseline, "_candle_cache"):
        baseline._candle_cache.clear()
        print("Cleared baseline option-candle cache after H6 extension")


def ensure_option_coverage(
    month: int,
    f1: pd.DataFrame,
    label: str,
) -> None:
    audit_signals = save_f1_audit_signals(month, f1, label)

    # Use fresh audit filenames for the cache-fix run. This lets the same
    # strategy label reuse already-generated BTC/signals without reusing the
    # stale pre-fix audit CSVs.
    before_tag = f"jansep-2026-{month:02d}-{label}-cachefix-before"
    before = run_or_reuse_audit(audit_signals, before_tag)
    recover_missing_exact_atm(before)

    if hasattr(baseline, "_candle_cache"):
        baseline._candle_cache.clear()

    after_tag = f"jansep-2026-{month:02d}-{label}-cachefix-after"
    after = run_or_reuse_audit(audit_signals, after_tag)

    audit_df = pd.read_csv(after)
    exact = int((audit_df["status"] == "EXACT_ATM_SELECTED").sum())

    if exact != len(audit_df):
        counts = audit_df["status"].value_counts(dropna=False).to_dict()
        raise RuntimeError(
            f"{period_name(month)} exact ATM coverage incomplete: "
            f"{exact}/{len(audit_df)} statuses={counts}. Inspect {after}"
        )

    print(
        f"{period_name(month)} exact ATM coverage: "
        f"{exact}/{len(audit_df)} (100%)"
    )

    ensure_h6_safe_windows(audit_df)


# =============================================================================
# LOCKED FA125 Z40/Z45 BACKTEST
# =============================================================================

def configure_core(
    month: int,
    btc_path: Path,
    signals_path: Path,
) -> None:
    core.PERIOD = period_name(month)
    core.MONTH = month_key(month)
    core.MAY_BTC = btc_path
    core.MAY_SIGNALS = signals_path
    core.QUALITY_FILTER = "M30"

    baseline.PROJECT_ROOT = PROJECT_ROOT
    baseline.PRODUCT_CACHE_DIR = PRODUCT_CACHE_DIR
    baseline.OPTION_CANDLE_DIR = OPTION_CANDLE_DIR

    frozen.PROJECT_ROOT = PROJECT_ROOT
    core.install_locked_exits()


def run_month_backtest(
    month: int,
    btc_path: Path,
    signals_path: Path,
    label: str,
    contracts: list[Any],
) -> tuple[pd.DataFrame, pd.DataFrame, pd.DataFrame, pd.DataFrame]:
    configure_core(month, btc_path, signals_path)

    raw_signals = load_signals(signals_path)
    f1 = apply_f1(raw_signals)
    btc = load_btc_for_m30(btc_path)

    print()
    print("=" * 190)
    print(f"{period_name(month)} — LOCKED FA125 Z40/Z45")
    print("=" * 190)
    print(f"BTC source         : {btc_path}")
    print(f"30/70 signals      : {signals_path}")
    print(f"Raw signals        : {len(raw_signals)}")
    print(f"F1 signals         : {len(f1)}")
    print("Gates              : FA125 + canonical H6")
    print("Quality            : M30")
    print("Candidate A        : Z40")
    print("Candidate B        : Z45")
    print("Fees               : Delta fee + GST included")
    print("Model              : MARK OHLC; spread/slippage/income tax excluded")
    print("=" * 190)

    all_trades: list[pd.DataFrame] = []
    all_gate_diag: list[pd.DataFrame] = []
    all_m30_diag: list[pd.DataFrame] = []
    summaries: list[dict[str, object]] = []

    for gate in GATES:
        canonical, gate_diag = core.apply_gate_canonical(
            df=f1,
            gate=gate,
            contracts=contracts,
        )

        m30, m30_diag = apply_m30(canonical, btc)

        all_gate_diag.append(
            gate_diag.assign(
                validation_gate=gate,
                validation_period=period_name(month),
            )
        )
        all_m30_diag.append(
            m30_diag.assign(
                validation_gate=gate,
                validation_period=period_name(month),
            )
        )

        print(
            f"{gate}: raw={len(raw_signals)} -> F1={len(f1)} "
            f"-> {gate}/H6={len(canonical)} -> M30={len(m30)}"
        )

        filtered_signal_path = (
            BACKTEST_DIR
            / (
                f"signals_2026-{month:02d}_locked_b_{gate.lower()}_"
                f"h6_m30_z40_z45_{label}.csv"
            )
        )

        if filtered_signal_path.exists():
            print(f"  REUSE filtered signals: {filtered_signal_path.name}")
        else:
            m30.to_csv(filtered_signal_path, index=False)

        tag = (
            f"jansep-2026-{month:02d}-locked-b-{gate.lower()}-"
            f"h6-m30-z40-z45-{label}"
        )
        paths = core.output_paths(tag)
        log_path = BACKTEST_DIR / f"{tag}.log"

        complete_existing = all(path.exists() for path in paths.values())
        partial_existing = any(path.exists() for path in paths.values())

        if complete_existing:
            print(f"  REUSE frozen-engine run: {tag}")
        elif partial_existing:
            existing = [str(path) for path in paths.values() if path.exists()]
            raise FileExistsError(
                "Partial same-label backtest outputs exist; refusing to overwrite:\n"
                + "\n".join(existing)
                + "\nUse a new --label."
            )
        else:
            if log_path.exists():
                raise FileExistsError(
                    f"Log exists without complete outputs: {log_path}. "
                    "Use a new --label."
                )

            with log_path.open("w", encoding="utf-8") as log:
                with contextlib.redirect_stdout(log):
                    frozen.run(
                        signals_path=filtered_signal_path,
                        btc_path=btc_path,
                        dataset_tag=tag,
                    )

        raw = pd.read_csv(paths["trades"])
        adjusted = core.fee_adjust(raw, gate)
        adjusted["validation_period"] = period_name(month)
        all_trades.append(adjusted)

        for exit_family in CASE_ORDER:
            subset = adjusted[
                adjusted["exit_family"] == exit_family
            ].copy()
            row = core.summarize(
                subset,
                gate=gate,
                exit_family=exit_family,
            )
            row["validation_period"] = period_name(month)
            summaries.append(row)

        counts = (
            adjusted.groupby("exit_family")
            .size()
            .reindex(CASE_ORDER, fill_value=0)
        )
        print(
            f"  trade rows: Z40={int(counts['Z40'])}, "
            f"Z45={int(counts['Z45'])}"
        )

    summary = pd.DataFrame(summaries)
    trades = (
        pd.concat(all_trades, ignore_index=True)
        if all_trades
        else pd.DataFrame()
    )
    gate_diag = (
        pd.concat(all_gate_diag, ignore_index=True)
        if all_gate_diag
        else pd.DataFrame()
    )
    m30_diag = (
        pd.concat(all_m30_diag, ignore_index=True)
        if all_m30_diag
        else pd.DataFrame()
    )

    return summary, trades, gate_diag, m30_diag


def aggregate_summary(all_trades: pd.DataFrame) -> pd.DataFrame:
    old_period = core.PERIOD
    core.PERIOD = "2026-01_to_09"

    rows: list[dict[str, object]] = []

    try:
        for gate in GATES:
            for exit_family in CASE_ORDER:
                subset = all_trades[
                    (all_trades["gate"] == gate)
                    & (all_trades["exit_family"] == exit_family)
                ].copy()

                row = core.summarize(
                    subset,
                    gate=gate,
                    exit_family=exit_family,
                )
                row["validation_period"] = "2026-01_to_09"
                rows.append(row)
    finally:
        core.PERIOD = old_period

    return pd.DataFrame(rows)


def print_aggregate(summary: pd.DataFrame) -> None:
    if summary.empty:
        print("No aggregate summary rows.")
        return

    cols = [
        "candidate",
        "gate",
        "exit_family",
        "trades",
        "wins_after_fee",
        "losses_after_fee",
        "win_rate_after_fee_pct",
        "gross_pnl_usd",
        "fees_inc_gst_usd",
        "net_pnl_after_fee_usd",
        "profit_factor_after_fee",
        "max_drawdown_after_fee_usd",
        "avg_net_pnl_per_trade_usd",
        "call_trades",
        "call_net_pnl_after_fee_usd",
        "put_trades",
        "put_net_pnl_after_fee_usd",
    ]

    shown = summary[cols].copy()

    print()
    print("=" * 220)
    print("JANUARY–SEPTEMBER 2026 — LOCKED FA125 Z40/Z45 — AGGREGATE")
    print("=" * 220)
    with pd.option_context("display.max_columns", None, "display.width", 500):
        print(shown.to_string(index=False))
    print("=" * 220)


def print_monthly_net(monthly: pd.DataFrame) -> None:
    if monthly.empty:
        return

    frame = monthly[
        [
            "validation_period",
            "candidate",
            "gate",
            "exit_family",
            "net_pnl_after_fee_usd",
        ]
    ].copy()

    pivot = frame.pivot_table(
        index="validation_period",
        columns=["candidate", "gate", "exit_family"],
        values="net_pnl_after_fee_usd",
        aggfunc="sum",
    )

    print()
    print("=" * 180)
    print("MONTHLY NET P&L AFTER FEES")
    print("=" * 180)
    with pd.option_context("display.max_columns", None, "display.width", 500):
        print(pivot.to_string())
    print("=" * 180)


# =============================================================================
# CLI
# =============================================================================

def parse_months(raw: str) -> list[int]:
    text = raw.strip()

    if "-" in text and "," not in text:
        left, right = text.split("-", 1)
        start = int(left)
        end = int(right)
        months = list(range(start, end + 1))
    else:
        months = [int(x.strip()) for x in text.split(",") if x.strip()]

    if not months:
        raise ValueError("No months selected")

    bad = [m for m in months if not 1 <= m <= 9]
    if bad:
        raise ValueError(
            f"This 2026 Jan–Sep pipeline accepts months 1..9 only; invalid={bad}"
        )

    return sorted(set(months))


def main() -> None:
    parser = argparse.ArgumentParser(
        description=(
            "Reuse existing Delta BTC/options data, download only missing "
            "Jan-Sep 2026 coverage, and backtest the frozen six configurations."
        )
    )
    parser.add_argument(
        "--label",
        default="jan-sep-2026-locked-v1",
        help="Unique/resumable output label.",
    )
    parser.add_argument(
        "--months",
        default="1-9",
        help="Months to process, default 1-9. Example: 1-4 or 1,2,3,4.",
    )
    args = parser.parse_args()

    label = safe_label(args.label)
    months = parse_months(args.months)

    print("=" * 110)
    print("JAN–SEP 2026 — REUSE-FIRST DATA + LOCKED STOCH-RSI BACKTEST — V3 CACHE FIX")
    print("=" * 110)
    print(f"Project root       : {PROJECT_ROOT}")
    print(f"Strategy folder    : {MODULE_DIR}")
    print(f"Months             : {', '.join(period_name(m) for m in months)}")
    print(f"Label              : {label}")
    print("Locked candidates  :")
    print("  A = B + F1 + FA125/H6 + M30 + Z40")
    print("  B = B + F1 + FA125/H6 + M30 + Z45")
    print("Reuse policy       : existing market/product/option data first")
    print("Overwrite policy   : existing source/result files are NOT overwritten")
    print("=" * 110)

    # 1) Reuse/download option product metadata. Do this once before audits.
    ensure_product_caches(months)

    # 2) Reuse/fill BTC monthly data and generate consistent frozen signals.
    btc_by_month: dict[int, Path] = {}
    signals_by_month: dict[int, Path] = {}

    for month in months:
        print()
        print("#" * 110)
        print(f"DATA PREP {period_name(month)}")
        print("#" * 110)

        btc_path = ensure_btc_month(month, label)
        signal_file = ensure_signals(month, btc_path, label)

        btc_by_month[month] = btc_path
        signals_by_month[month] = signal_file

    # Product catalog can now be built once and reused across all months.
    contracts = baseline.build_product_catalog()
    print(f"\nContracts indexed from product cache: {len(contracts)}")

    # 3) Ensure exact ATM / H6-safe option MARK candle coverage, month by month.
    for month in months:
        print()
        print("#" * 110)
        print(f"OPTION COVERAGE {period_name(month)}")
        print("#" * 110)

        raw = load_signals(signals_by_month[month])
        f1 = apply_f1(raw)
        ensure_option_coverage(month, f1, label)

    # 4) Run locked six configurations.
    monthly_parts: list[pd.DataFrame] = []
    trade_parts: list[pd.DataFrame] = []
    gate_parts: list[pd.DataFrame] = []
    m30_parts: list[pd.DataFrame] = []

    for month in months:
        summary, trades, gate_diag, m30_diag = run_month_backtest(
            month=month,
            btc_path=btc_by_month[month],
            signals_path=signals_by_month[month],
            label=label,
            contracts=contracts,
        )
        monthly_parts.append(summary)
        trade_parts.append(trades)
        gate_parts.append(gate_diag)
        m30_parts.append(m30_diag)

    monthly = (
        pd.concat(monthly_parts, ignore_index=True)
        if monthly_parts
        else pd.DataFrame()
    )
    all_trades = (
        pd.concat(trade_parts, ignore_index=True)
        if trade_parts
        else pd.DataFrame()
    )
    all_gate = (
        pd.concat(gate_parts, ignore_index=True)
        if gate_parts
        else pd.DataFrame()
    )
    all_m30 = (
        pd.concat(m30_parts, ignore_index=True)
        if m30_parts
        else pd.DataFrame()
    )

    aggregate = aggregate_summary(all_trades)

    # 5) Save NEW consolidated outputs.
    prefix = BACKTEST_DIR / f"jan_sep_2026_locked_6configs_{label}"

    output_map = {
        "monthly_summary": Path(f"{prefix}_monthly_summary.csv"),
        "aggregate_summary": Path(f"{prefix}_aggregate_summary.csv"),
        "trades_after_fee": Path(f"{prefix}_trades_after_fee.csv"),
        "gate_diagnostics": Path(f"{prefix}_canonical_gate_diagnostics.csv"),
        "m30_diagnostics": Path(f"{prefix}_m30_diagnostics.csv"),
    }

    existing = [path for path in output_map.values() if path.exists()]
    if existing:
        raise FileExistsError(
            "Refusing to overwrite consolidated output(s):\n"
            + "\n".join(f"  - {path}" for path in existing)
            + "\nUse a new --label."
        )

    monthly.to_csv(output_map["monthly_summary"], index=False)
    aggregate.to_csv(output_map["aggregate_summary"], index=False)
    all_trades.to_csv(output_map["trades_after_fee"], index=False)
    all_gate.to_csv(output_map["gate_diagnostics"], index=False)
    all_m30.to_csv(output_map["m30_diagnostics"], index=False)

    print_monthly_net(monthly)
    print_aggregate(aggregate)

    print()
    print("CONSOLIDATED OUTPUTS")
    for name, path in output_map.items():
        print(f"  {name:20s}: {path}")

    print()
    print("=" * 110)
    print("JAN–SEP 2026 PIPELINE COMPLETE")
    print("=" * 110)


if __name__ == "__main__":
    main()
