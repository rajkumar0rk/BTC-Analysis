from __future__ import annotations

import argparse
import csv
import json
import socket
import time
from collections import defaultdict
from datetime import datetime, timedelta, timezone
from pathlib import Path
from typing import Any
from urllib.error import HTTPError, URLError
from urllib.parse import urlencode
from urllib.request import Request, urlopen


PROJECT_ROOT = Path(__file__).resolve().parent.parent.parent

BASE_URL = "https://api.india.delta.exchange"
CANDLES_URL = f"{BASE_URL}/v2/history/candles"

RESOLUTION = "5m"
USE_MARK_PRICE = True

PRE_ENTRY_MINUTES = 5
MAX_HOLD_MINUTES = 60
POST_HOLD_BUFFER_MINUTES = 5

MAX_CANDLES_PER_REQUEST = 2000
CANDLE_SECONDS = 300
MAX_REQUEST_SECONDS = MAX_CANDLES_PER_REQUEST * CANDLE_SECONDS

REQUEST_DELAY_SECONDS = 0.20
MAX_RETRIES = 5
HTTP_TIMEOUT_SECONDS = 60

CANDLES_DIR = PROJECT_ROOT / "data" / "options" / "candles"

RECOVERABLE_STATUSES = {
    "FALLBACK_EXPECTED_ATM_FILE_MISSING",
    "FALLBACK_EXPECTED_ATM_NO_TIMELY_ENTRY",
    "NO_SELECTION_EXPECTED_ATM_FILE_MISSING",
    "NO_SELECTION_EXPECTED_ATM_NO_TIMELY_ENTRY",
}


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


def parse_dt(value: str) -> datetime:
    dt = datetime.fromisoformat(value.replace("Z", "+00:00"))
    if dt.tzinfo is None:
        dt = dt.replace(tzinfo=timezone.utc)
    return dt.astimezone(timezone.utc)


def get_json(url: str, params: dict[str, Any]) -> dict[str, Any]:
    request = Request(
        f"{url}?{urlencode(params)}",
        headers={
            "Accept": "application/json",
            "User-Agent": "nautilus-stoch-rsi-atm-recovery/1.0",
        },
    )

    last_error: Exception | None = None

    for attempt in range(1, MAX_RETRIES + 1):
        try:
            with urlopen(request, timeout=HTTP_TIMEOUT_SECONDS) as response:
                payload = json.loads(response.read().decode("utf-8"))

            if not isinstance(payload, dict):
                raise RuntimeError("Delta returned invalid JSON")

            if payload.get("success") is not True:
                raise RuntimeError(f"Delta API failure: {payload}")

            return payload

        except (TimeoutError, socket.timeout, URLError) as exc:
            last_error = exc
            print(
                f"Network/timeout error "
                f"(attempt {attempt}/{MAX_RETRIES}): {exc}"
            )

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

    raise RuntimeError("Delta request failed after retries") from last_error


def load_recovery_windows(
    audit_path: Path,
) -> dict[str, tuple[datetime, datetime, int, set[str]]]:
    if not audit_path.exists():
        raise FileNotFoundError(f"ATM audit CSV not found: {audit_path}")

    grouped: dict[str, list[tuple[datetime, str]]] = defaultdict(list)

    with audit_path.open("r", newline="", encoding="utf-8") as file:
        reader = csv.DictReader(file)

        required = {
            "signal_time",
            "expected_atm_symbol",
            "status",
        }

        missing = required - set(reader.fieldnames or [])
        if missing:
            raise ValueError(
                f"ATM audit CSV missing required columns: {sorted(missing)}"
            )

        for row in reader:
            status = (row.get("status") or "").strip()

            if status not in RECOVERABLE_STATUSES:
                continue

            symbol = (row.get("expected_atm_symbol") or "").strip()
            signal_time_text = (row.get("signal_time") or "").strip()

            if not symbol or not signal_time_text:
                continue

            grouped[symbol].append(
                (parse_dt(signal_time_text), status)
            )

    windows: dict[str, tuple[datetime, datetime, int, set[str]]] = {}

    for symbol, items in grouped.items():
        times = [item[0] for item in items]
        statuses = {item[1] for item in items}

        first_signal = min(times)
        last_signal = max(times)

        start = first_signal - timedelta(minutes=PRE_ENTRY_MINUTES)
        end = last_signal + timedelta(
            minutes=MAX_HOLD_MINUTES + POST_HOLD_BUFFER_MINUTES
        )

        windows[symbol] = (
            start,
            end,
            len(items),
            statuses,
        )

    return windows


def fetch_option_candles(
    symbol: str,
    start: datetime,
    end: datetime,
) -> list[dict[str, Any]]:
    api_symbol = f"MARK:{symbol}" if USE_MARK_PRICE else symbol

    start_seconds = int(start.timestamp())
    end_seconds = int(end.timestamp())

    rows: list[dict[str, Any]] = []
    current = start_seconds

    while current <= end_seconds:
        chunk_end = min(
            current + MAX_REQUEST_SECONDS - 1,
            end_seconds,
        )

        payload = get_json(
            CANDLES_URL,
            {
                "resolution": RESOLUTION,
                "symbol": api_symbol,
                "start": current,
                "end": chunk_end,
            },
        )

        result = payload.get("result", [])

        if isinstance(result, list):
            rows.extend(result)

        current = chunk_end + 1
        time.sleep(REQUEST_DELAY_SECONDS)

    unique: dict[int, dict[str, Any]] = {}

    for row in rows:
        if "time" not in row:
            continue
        unique[int(row["time"])] = row

    return [unique[key] for key in sorted(unique)]


def load_existing_rows(path: Path) -> dict[int, dict[str, str]]:
    if not path.exists():
        return {}

    existing: dict[int, dict[str, str]] = {}

    with path.open("r", newline="", encoding="utf-8") as file:
        reader = csv.DictReader(file)

        if not reader.fieldnames:
            return {}

        for row in reader:
            timestamp_text = (row.get("timestamp") or "").strip()
            if not timestamp_text:
                continue

            try:
                dt = parse_dt(timestamp_text)
            except Exception:
                continue

            timestamp = int(dt.timestamp())

            existing[timestamp] = {
                "timestamp": dt.isoformat(),
                "open": row.get("open") or "",
                "high": row.get("high") or "",
                "low": row.get("low") or "",
                "close": row.get("close") or "",
                "volume": row.get("volume") or "",
                "price_source": (
                    row.get("price_source")
                    or ("MARK" if USE_MARK_PRICE else "TRADED")
                ),
            }

    return existing


def merge_save_option_candles(
    symbol: str,
    downloaded_rows: list[dict[str, Any]],
) -> tuple[int, int, int]:
    CANDLES_DIR.mkdir(parents=True, exist_ok=True)

    path = CANDLES_DIR / f"{symbol}.csv"
    merged = load_existing_rows(path)
    before = len(merged)

    for row in downloaded_rows:
        if "time" not in row:
            continue

        ts = int(row["time"])
        dt = datetime.fromtimestamp(ts, tz=timezone.utc)

        merged[ts] = {
            "timestamp": dt.isoformat(),
            "open": row.get("open") or "",
            "high": row.get("high") or "",
            "low": row.get("low") or "",
            "close": row.get("close") or "",
            "volume": row.get("volume", ""),
            "price_source": "MARK" if USE_MARK_PRICE else "TRADED",
        }

    after = len(merged)
    added = after - before

    with path.open("w", newline="", encoding="utf-8") as file:
        writer = csv.DictWriter(
            file,
            fieldnames=[
                "timestamp",
                "open",
                "high",
                "low",
                "close",
                "volume",
                "price_source",
            ],
        )

        writer.writeheader()

        for ts in sorted(merged):
            writer.writerow(merged[ts])

    return before, added, after


def main() -> None:
    parser = argparse.ArgumentParser(
        description=(
            "Recover 5-minute MARK candles for the true nearest-expiry ATM "
            "contracts identified by diagnose_stoch_rsi_atm_selection_cli."
        )
    )

    parser.add_argument(
        "--audit",
        required=True,
        help="ATM-selection audit CSV.",
    )

    parser.add_argument(
        "--tag",
        default="dataset",
        help="Dataset tag used for the recovery report.",
    )

    args = parser.parse_args()

    audit_path = resolve_project_path(args.audit)
    safe_tag = sanitize_tag(args.tag)

    report_path = (
        PROJECT_ROOT
        / "backtests"
        / f"stoch_rsi_atm_candle_recovery_{safe_tag}.csv"
    )

    windows = load_recovery_windows(audit_path)

    print()
    print("=" * 88)
    print("STOCH RSI TRUE-ATM OPTION CANDLE RECOVERY")
    print("=" * 88)
    print(f"Audit source     : {audit_path}")
    print(f"Dataset tag      : {safe_tag}")
    print(f"Resolution       : {RESOLUTION}")
    print(f"Price source     : {'MARK' if USE_MARK_PRICE else 'TRADED'}")
    print(f"Unique symbols   : {len(windows)}")
    print("Existing CSVs    : MERGED, not replaced")
    print("=" * 88)

    report_rows: list[dict[str, Any]] = []
    total_downloaded = 0
    total_added = 0

    for index, (
        symbol,
        (start, end, signal_count, statuses),
    ) in enumerate(sorted(windows.items()), start=1):
        print()
        print(f"[{index}/{len(windows)}] {symbol}")
        print(f"  signals : {signal_count}")
        print(f"  status  : {', '.join(sorted(statuses))}")
        print(f"  window  : {start.isoformat()} -> {end.isoformat()}")

        status = "OK"
        error = ""
        rows: list[dict[str, Any]] = []

        try:
            rows = fetch_option_candles(symbol, start, end)

            existing_count, added_count, final_count = (
                merge_save_option_candles(symbol, rows)
            )

            total_downloaded += len(rows)
            total_added += added_count

            if not rows:
                status = "NO_DATA_RETURNED"

            print(f"  API rows : {len(rows)}")
            print(f"  existing : {existing_count}")
            print(f"  added    : {added_count}")
            print(f"  final    : {final_count}")

        except Exception as exc:
            status = "ERROR"
            error = str(exc)

            existing_count = 0
            added_count = 0
            final_count = 0

            print(f"  ERROR    : {exc}")

        report_rows.append(
            {
                "symbol": symbol,
                "signal_count": signal_count,
                "source_statuses": "|".join(sorted(statuses)),
                "start": start.isoformat(),
                "end": end.isoformat(),
                "status": status,
                "api_rows": len(rows) if status != "ERROR" else 0,
                "existing_rows": existing_count,
                "added_rows": added_count,
                "final_rows": final_count,
                "error": error,
            }
        )

        time.sleep(REQUEST_DELAY_SECONDS)

    report_path.parent.mkdir(parents=True, exist_ok=True)

    with report_path.open(
        "w",
        newline="",
        encoding="utf-8",
    ) as file:
        writer = csv.DictWriter(
            file,
            fieldnames=[
                "symbol",
                "signal_count",
                "source_statuses",
                "start",
                "end",
                "status",
                "api_rows",
                "existing_rows",
                "added_rows",
                "final_rows",
                "error",
            ],
        )
        writer.writeheader()
        writer.writerows(report_rows)

    print()
    print("=" * 88)
    print("RECOVERY COMPLETE")
    print("=" * 88)
    print(f"Symbols processed : {len(windows)}")
    print(f"API rows          : {total_downloaded}")
    print(f"New candle rows   : {total_added}")
    print(f"Report            : {report_path}")
    print()
    print(
        "Next: rerun diagnose_stoch_rsi_atm_selection_cli. "
        "Target = 225/225 EXACT_ATM_SELECTED for August."
    )
    print("=" * 88)


if __name__ == "__main__":
    main()
