from __future__ import annotations

import argparse
import json
import socket
import time
from datetime import datetime, timezone
from pathlib import Path
from typing import Any
from urllib.error import HTTPError, URLError
from urllib.parse import urlencode
from urllib.request import Request, urlopen


PROJECT_ROOT = Path(__file__).resolve().parent.parent

BASE_URL = "https://api.india.delta.exchange"
PRODUCTS_URL = f"{BASE_URL}/v2/products"

PAGE_SIZE = 500
HTTP_TIMEOUT_SECONDS = 60
MAX_RETRIES = 5
REQUEST_DELAY_SECONDS = 0.20


def parse_utc(value: Any) -> datetime | None:
    if value is None:
        return None

    text = str(value).strip()
    if not text:
        return None

    try:
        dt = datetime.fromisoformat(
            text.replace("Z", "+00:00")
        )
    except ValueError:
        return None

    if dt.tzinfo is None:
        dt = dt.replace(tzinfo=timezone.utc)

    return dt.astimezone(timezone.utc)


def get_json(
    url: str,
    params: dict[str, str],
) -> dict[str, Any]:
    query = urlencode(params)
    request = Request(
        f"{url}?{query}",
        headers={
            "Accept": "application/json",
            "User-Agent": (
                "nautilus-btc-option-product-history/1.0"
            ),
        },
    )

    last_error: Exception | None = None

    for attempt in range(1, MAX_RETRIES + 1):
        try:
            with urlopen(
                request,
                timeout=HTTP_TIMEOUT_SECONDS,
            ) as response:
                payload = json.loads(
                    response.read().decode("utf-8")
                )

            if not isinstance(payload, dict):
                raise RuntimeError(
                    "Delta returned a non-object JSON response"
                )

            if payload.get("success") is not True:
                raise RuntimeError(
                    f"Delta API returned failure: {payload}"
                )

            return payload

        except (
            TimeoutError,
            socket.timeout,
            URLError,
        ) as exc:
            last_error = exc
            print(
                f"Network error "
                f"(attempt {attempt}/{MAX_RETRIES}): {exc}"
            )

        except HTTPError as exc:
            last_error = exc

            try:
                body = exc.read().decode("utf-8")
            except Exception:
                body = ""

            print(
                f"HTTP {exc.code}: {body}"
            )

            if (
                exc.code != 429
                and not 500 <= exc.code <= 599
            ):
                raise

        if attempt < MAX_RETRIES:
            delay = min(attempt * 3, 15)
            print(
                f"Retrying in {delay}s..."
            )
            time.sleep(delay)

    raise RuntimeError(
        "Delta products request failed after retries"
    ) from last_error


def fetch_expired_options() -> list[dict[str, Any]]:
    products: list[dict[str, Any]] = []
    after: str | None = None
    page = 0

    while True:
        page += 1

        params = {
            "contract_types": (
                "call_options,put_options"
            ),
            "states": "expired,settled",
            "page_size": str(PAGE_SIZE),
        }

        if after:
            params["after"] = after

        payload = get_json(
            PRODUCTS_URL,
            params,
        )

        result = payload.get("result") or []
        if not isinstance(result, list):
            raise RuntimeError(
                "Delta products result is not a list"
            )

        page_products = [
            item
            for item in result
            if isinstance(item, dict)
        ]

        products.extend(
            page_products
        )

        print(
            f"Page {page}: {len(page_products)} products "
            f"(total {len(products)})"
        )

        meta = payload.get("meta")
        next_after = (
            meta.get("after")
            if isinstance(meta, dict)
            else None
        )

        if not next_after:
            break

        if next_after == after:
            raise RuntimeError(
                "Pagination cursor did not advance"
            )

        after = str(next_after)

        time.sleep(
            REQUEST_DELAY_SECONDS
        )

    return products


def is_btc_option(
    product: dict[str, Any],
) -> bool:
    symbol = str(
        product.get("symbol") or ""
    ).upper()

    contract_type = str(
        product.get("contract_type") or ""
    ).lower()

    return (
        contract_type
        in {
            "call_options",
            "put_options",
        }
        and (
            symbol.startswith("C-BTC-")
            or symbol.startswith("P-BTC-")
        )
    )


def filter_month(
    products: list[dict[str, Any]],
    *,
    start: datetime,
    end: datetime,
) -> list[dict[str, Any]]:
    selected: list[dict[str, Any]] = []

    for product in products:
        if not is_btc_option(
            product
        ):
            continue

        settlement = parse_utc(
            product.get(
                "settlement_time"
            )
        )

        if settlement is None:
            continue

        if (
            start
            <= settlement
            < end
        ):
            selected.append(
                product
            )

    selected.sort(
        key=lambda item: (
            parse_utc(
                item.get(
                    "settlement_time"
                )
            )
            or datetime.max.replace(
                tzinfo=timezone.utc
            ),
            float(
                item.get(
                    "strike_price"
                )
                or 0.0
            ),
            str(
                item.get(
                    "symbol"
                )
                or ""
            ),
        )
    )

    return selected


def parse_month(
    month: str,
) -> tuple[
    datetime,
    datetime,
]:
    try:
        year_text, month_text = (
            month.split("-", 1)
        )
        year = int(year_text)
        month_number = int(month_text)
    except Exception as exc:
        raise ValueError(
            "--month must be YYYY-MM, "
            "for example 2026-07"
        ) from exc

    if not 1 <= month_number <= 12:
        raise ValueError(
            "Month must be between 01 and 12"
        )

    start = datetime(
        year,
        month_number,
        1,
        tzinfo=timezone.utc,
    )

    if month_number == 12:
        end = datetime(
            year + 1,
            1,
            1,
            tzinfo=timezone.utc,
        )
    else:
        end = datetime(
            year,
            month_number + 1,
            1,
            tzinfo=timezone.utc,
        )

    return start, end


def main() -> None:
    parser = argparse.ArgumentParser(
        description=(
            "Download expired/settled BTC option product metadata "
            "for one calendar month from Delta Exchange India."
        )
    )

    parser.add_argument(
        "--month",
        required=True,
        help=(
            "Settlement month in YYYY-MM format, "
            "for example 2026-07."
        ),
    )

    parser.add_argument(
        "--output",
        default=None,
        help=(
            "Optional output JSON path. By default writes a NEW "
            "file under data/options/product_cache."
        ),
    )

    args = parser.parse_args()

    start, end = parse_month(
        args.month
    )

    if args.output:
        output = Path(
            args.output
        )
        if not output.is_absolute():
            output = (
                PROJECT_ROOT
                / output
            ).resolve()
    else:
        output = (
            PROJECT_ROOT
            / "data"
            / "options"
            / "product_cache"
            / (
                "btc_options_expired_"
                f"{args.month}.json"
            )
        )

    if output.exists():
        raise FileExistsError(
            "\nRefusing to overwrite an existing file:\n"
            f"{output}\n\n"
            "Choose a new --output path or move the old file."
        )

    print()
    print("=" * 82)
    print("DELTA BTC EXPIRED OPTION PRODUCT DOWNLOADER")
    print("=" * 82)
    print(f"Settlement window : {start.isoformat()} -> {end.isoformat()}")
    print(f"Output            : {output}")
    print("Existing files    : NOT modified")
    print("=" * 82)

    all_products = fetch_expired_options()

    selected = filter_month(
        all_products,
        start=start,
        end=end,
    )

    print()
    print(
        f"All expired/settled option products fetched : "
        f"{len(all_products)}"
    )
    print(
        f"BTC options settling in {args.month}        : "
        f"{len(selected)}"
    )

    if not selected:
        raise RuntimeError(
            "No BTC option products were found for the requested month."
        )

    expiry_counts: dict[str, int] = {}

    for product in selected:
        settlement = parse_utc(
            product.get(
                "settlement_time"
            )
        )
        if settlement is None:
            continue

        expiry = settlement.strftime(
            "%Y-%m-%d"
        )
        expiry_counts[expiry] = (
            expiry_counts.get(
                expiry,
                0,
            )
            + 1
        )

    print()
    print("Expiry distribution:")
    for expiry, count in sorted(
        expiry_counts.items()
    ):
        print(
            f"  {expiry}: {count}"
        )

    output.parent.mkdir(
        parents=True,
        exist_ok=True,
    )

    payload = {
        "success": True,
        "result": selected,
        "meta": {
            "source": PRODUCTS_URL,
            "states": [
                "expired",
                "settled",
            ],
            "contract_types": [
                "call_options",
                "put_options",
            ],
            "underlying": "BTC",
            "settlement_month": (
                args.month
            ),
            "generated_at": datetime.now(
                timezone.utc
            ).isoformat(),
        },
    }

    output.write_text(
        json.dumps(
            payload,
            indent=2,
            ensure_ascii=False,
        ),
        encoding="utf-8",
    )

    print()
    print(
        f"Saved product cache: {output}"
    )
    print()
    print(
        "Next: rerun the expiry audit. "
        "The nearest expiries should now move into the requested month."
    )
    print("=" * 82)


if __name__ == "__main__":
    main()
