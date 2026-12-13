from __future__ import annotations

import argparse
from collections import Counter, defaultdict
from pathlib import Path

import pandas as pd

from backtests import btc_stoch_rsi_option_pnl_backtest as baseline


PROJECT_ROOT = Path(__file__).resolve().parent.parent


def resolve_project_path(raw_path: str) -> Path:
    path = Path(raw_path)
    if path.is_absolute():
        return path
    return (PROJECT_ROOT / path).resolve()


def sanitize_tag(tag: str) -> str:
    cleaned = "".join(
        ch if (ch.isalnum() or ch in {"-", "_"}) else "_"
        for ch in tag.strip()
    )
    return cleaned or "dataset"


def load_signals(path: Path) -> pd.DataFrame:
    if not path.exists():
        raise FileNotFoundError(f"Signal CSV not found: {path}")

    df = pd.read_csv(path)
    required = {"timestamp", "signal", "price"}
    missing = required - set(df.columns)
    if missing:
        raise ValueError(f"Signal CSV missing required columns: {sorted(missing)}")

    df["timestamp"] = pd.to_datetime(df["timestamp"], utc=True, errors="raise")
    df["signal"] = df["signal"].astype(str).str.upper().str.strip()
    df["price"] = pd.to_numeric(df["price"], errors="raise")

    return (
        df[df["signal"].isin(["CALL", "PUT"])]
        .sort_values("timestamp")
        .drop_duplicates(subset=["timestamp", "signal"], keep="first")
        .reset_index(drop=True)
    )


def nearest_expiry_contracts(*, contracts, signal: str, signal_time: pd.Timestamp):
    desired_type = baseline.option_side_for_signal(signal)
    minimum_settlement = signal_time + pd.Timedelta(
        minutes=baseline.MAX_HOLD_MINUTES
    )

    eligible = [
        c for c in contracts
        if (
            c.contract_type == desired_type
            and c.settlement_time >= minimum_settlement
            and (c.launch_time is None or c.launch_time <= signal_time)
        )
    ]
    if not eligible:
        return []

    nearest_expiry = min(c.settlement_time for c in eligible)
    return [c for c in eligible if c.settlement_time == nearest_expiry]


def expected_atm(*, contracts, signal: str, signal_time: pd.Timestamp, btc_price: float):
    candidates = nearest_expiry_contracts(
        contracts=contracts,
        signal=signal,
        signal_time=signal_time,
    )
    if not candidates:
        return None

    candidates.sort(
        key=lambda c: (abs(c.strike - btc_price), c.strike)
    )
    return candidates[0]


def classify(*, expected, expected_candles, expected_entry, selected):
    if expected is None:
        return "NO_ELIGIBLE_CONTRACT"

    if selected is None:
        if expected_candles is None:
            return "NO_SELECTION_EXPECTED_ATM_FILE_MISSING"
        if expected_entry is None:
            return "NO_SELECTION_EXPECTED_ATM_NO_TIMELY_ENTRY"
        return "NO_SELECTION_DESPITE_EXPECTED_ATM_ENTRY_AVAILABLE"

    selected_contract, _, _ = selected

    if selected_contract.symbol == expected.symbol:
        return "EXACT_ATM_SELECTED"

    if expected_candles is None:
        return "FALLBACK_EXPECTED_ATM_FILE_MISSING"

    if expected_entry is None:
        return "FALLBACK_EXPECTED_ATM_NO_TIMELY_ENTRY"

    return "FALLBACK_DESPITE_EXPECTED_ATM_ENTRY_AVAILABLE"


def run(signals_path: Path, tag: str) -> None:
    signals = load_signals(signals_path)
    contracts = baseline.build_product_catalog()

    rows = []
    missing_symbol_times = defaultdict(list)

    for _, row in signals.iterrows():
        signal_time = pd.Timestamp(row["timestamp"])
        signal = str(row["signal"])
        btc_price = float(row["price"])

        expected = expected_atm(
            contracts=contracts,
            signal=signal,
            signal_time=signal_time,
            btc_price=btc_price,
        )

        expected_candles = None
        expected_entry = None
        if expected is not None:
            expected_candles = baseline.load_option_candles(expected.symbol)
            if expected_candles is not None:
                expected_entry = baseline.find_entry_row(
                    expected_candles,
                    signal_time,
                )

        selected = baseline.select_contract_and_entry(
            contracts=contracts,
            signal=signal,
            signal_time=signal_time,
            btc_price=btc_price,
        )

        selected_symbol = None
        selected_strike = None
        selected_expiry = None
        selected_entry_time = None
        selected_distance = None

        if selected is not None:
            sc, _, se = selected
            selected_symbol = sc.symbol
            selected_strike = sc.strike
            selected_expiry = sc.settlement_time
            selected_entry_time = pd.Timestamp(se["timestamp"])
            selected_distance = abs(sc.strike - btc_price)

        expected_symbol = None
        expected_strike = None
        expected_expiry = None
        expected_distance = None

        if expected is not None:
            expected_symbol = expected.symbol
            expected_strike = expected.strike
            expected_expiry = expected.settlement_time
            expected_distance = abs(expected.strike - btc_price)

        status = classify(
            expected=expected,
            expected_candles=expected_candles,
            expected_entry=expected_entry,
            selected=selected,
        )

        if (
            expected is not None
            and status in {
                "FALLBACK_EXPECTED_ATM_FILE_MISSING",
                "NO_SELECTION_EXPECTED_ATM_FILE_MISSING",
            }
        ):
            missing_symbol_times[expected.symbol].append(signal_time)

        rows.append({
            "signal_time": signal_time,
            "signal": signal,
            "btc_price": btc_price,
            "expected_atm_symbol": expected_symbol,
            "expected_atm_strike": expected_strike,
            "expected_expiry": expected_expiry,
            "expected_atm_distance": expected_distance,
            "expected_atm_file_available": expected_candles is not None,
            "expected_atm_entry_available": expected_entry is not None,
            "selected_symbol": selected_symbol,
            "selected_strike": selected_strike,
            "selected_expiry": selected_expiry,
            "selected_entry_time": selected_entry_time,
            "selected_distance": selected_distance,
            "extra_distance_vs_atm": (
                selected_distance - expected_distance
                if selected_distance is not None and expected_distance is not None
                else None
            ),
            "status": status,
        })

    result = pd.DataFrame(rows)
    safe_tag = sanitize_tag(tag)

    output_path = (
        PROJECT_ROOT / "backtests" / f"stoch_rsi_atm_selection_audit_{safe_tag}.csv"
    )
    missing_path = (
        PROJECT_ROOT / "backtests" / f"stoch_rsi_atm_missing_files_{safe_tag}.csv"
    )

    result.to_csv(output_path, index=False)

    missing_rows = []
    for symbol, times in sorted(missing_symbol_times.items()):
        missing_rows.append({
            "symbol": symbol,
            "signal_count": len(times),
            "first_signal_time": min(times),
            "last_signal_time": max(times),
            "suggested_start_time": min(times) - pd.Timedelta(minutes=5),
            "suggested_end_time": max(times) + pd.Timedelta(
                minutes=baseline.MAX_HOLD_MINUTES + 5
            ),
        })

    pd.DataFrame(
        missing_rows,
        columns=[
            "symbol",
            "signal_count",
            "first_signal_time",
            "last_signal_time",
            "suggested_start_time",
            "suggested_end_time",
        ],
    ).to_csv(missing_path, index=False)

    counts = Counter(result["status"].astype(str))
    exact = int((result["status"] == "EXACT_ATM_SELECTED").sum())
    fallback = int(result["status"].str.startswith("FALLBACK_").sum())
    no_selection = int(result["status"].str.startswith("NO_SELECTION_").sum())

    print()
    print("=" * 92)
    print("BTC STOCH RSI - TRUE ATM SELECTION AUDIT")
    print("=" * 92)
    print(f"Dataset tag               : {safe_tag}")
    print(f"Signals                    : {len(result)}")
    print(f"Contracts indexed          : {len(contracts)}")
    print(f"Exact nearest-expiry ATM   : {exact}")
    print(f"Fallback selections        : {fallback}")
    print(f"No current selection       : {no_selection}")
    print()

    print("Status breakdown:")
    for status, count in sorted(counts.items()):
        pct = count / len(result) * 100.0 if len(result) else 0.0
        print(f"  {status:<52} {count:>4} ({pct:6.2f}%)")

    expected_distances = pd.to_numeric(
        result["expected_atm_distance"], errors="coerce"
    ).dropna()
    selected_distances = pd.to_numeric(
        result["selected_distance"], errors="coerce"
    ).dropna()

    if not expected_distances.empty:
        print()
        print("Expected true-ATM distance:")
        print(f"  median : ${expected_distances.median():.2f}")
        print(f"  max    : ${expected_distances.max():.2f}")

    if not selected_distances.empty:
        print()
        print("Actually selected distance:")
        print(f"  median : ${selected_distances.median():.2f}")
        print(f"  max    : ${selected_distances.max():.2f}")
        print(f"  > $100 : {int((selected_distances > 100).sum())}")
        print(f"  > $200 : {int((selected_distances > 200).sum())}")
        print(f"  > $500 : {int((selected_distances > 500).sum())}")

    print()
    print(
        "Missing expected-ATM symbols requiring candles: "
        f"{len(missing_rows)}"
    )
    print()
    print(f"Audit CSV        : {output_path}")
    print(f"Missing-file CSV : {missing_path}")
    print("=" * 92)


def parse_args() -> argparse.Namespace:
    parser = argparse.ArgumentParser(
        description=(
            "Audit whether each signal uses the true nearest-expiry ATM option "
            "or a farther-strike fallback because historical candle data is missing."
        )
    )
    parser.add_argument("--signals", required=True)
    parser.add_argument("--tag", default="dataset")
    return parser.parse_args()


if __name__ == "__main__":
    args = parse_args()
    run(
        signals_path=resolve_project_path(args.signals),
        tag=args.tag,
    )
