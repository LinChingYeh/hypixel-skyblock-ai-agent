"""Async cache manager for Hypixel official SkyBlock Bazaar & Auction House APIs.

Features:
  - Direct connection to Hypixel v2 public endpoints (no API key required).
  - Concurrent paginated AH fetching with asyncio.Semaphore(10) and retry backoff.
  - CPU-bound Base64 + Gzip + nbtlib decoding offloaded to asyncio.to_thread().
  - Filters out shared-ID AH items (PET, ENCHANTED_BOOK, RUNE, POTION) to avoid
    mixing tiers/enchants in Lowest BIN calculations.
  - Atomic snapshot replacement so failed refreshes never corrupt live cache data.
"""

from __future__ import annotations

import asyncio
import base64
import gzip
import io
import logging
import time
from datetime import datetime, timezone
from typing import Any

import httpx
import nbtlib

logger = logging.getLogger(__name__)

BAZAAR_URL = "https://api.hypixel.net/v2/skyblock/bazaar"
AUCTIONS_URL = "https://api.hypixel.net/v2/skyblock/auctions"

EXCLUDED_SHARED_AH_IDS: frozenset[str] = frozenset(
    {"PET", "ENCHANTED_BOOK", "RUNE", "POTION"}
)

DEFAULT_TIMEOUT = httpx.Timeout(20.0)
DEFAULT_LIMITS = httpx.Limits(max_connections=20, max_keepalive_connections=10)
AH_CONCURRENCY = 10
MAX_RETRIES = 3


def _utc_now_iso() -> str:
    return datetime.now(timezone.utc).isoformat()


async def _fetch_json_with_retry(
    client: httpx.AsyncClient,
    url: str,
    params: dict[str, Any] | None = None,
    max_retries: int = MAX_RETRIES,
) -> dict[str, Any]:
    last_exc: Exception | None = None
    for attempt in range(max_retries):
        try:
            resp = await client.get(url, params=params)
            if resp.status_code == 429 or resp.status_code >= 500:
                raise httpx.HTTPStatusError(
                    f"Transient HTTP {resp.status_code} for {url}",
                    request=resp.request,
                    response=resp,
                )
            resp.raise_for_status()
            payload = resp.json()
            if not isinstance(payload, dict) or not payload.get("success", False):
                raise ValueError(
                    f"Hypixel API returned unsuccessful payload for {url}: {str(payload)[:200]}"
                )
            return payload
        except (httpx.HTTPError, ValueError) as exc:
            last_exc = exc
            if attempt + 1 < max_retries:
                await asyncio.sleep(0.5 * (2**attempt))
            else:
                break
    assert last_exc is not None
    raise last_exc


def _decode_auction_page(
    auctions: list[dict[str, Any]],
) -> tuple[dict[str, list[float]], dict[str, int], int, int]:
    """Decode all active BIN auctions on one AH page (CPU-bound; run in worker thread)."""
    page_prices: dict[str, list[float]] = {}
    filtered_counts: dict[str, int] = {}
    bin_count = 0
    decode_errors = 0

    for auction in auctions:
        if not auction.get("bin") or auction.get("claimed"):
            continue
        bin_count += 1
        item_bytes_b64 = auction.get("item_bytes")
        starting_bid = auction.get("starting_bid")
        if not item_bytes_b64 or starting_bid is None:
            decode_errors += 1
            continue

        try:
            raw_gz = base64.b64decode(item_bytes_b64)
            raw_nbt = gzip.decompress(raw_gz)
            nbt_file = nbtlib.File.parse(io.BytesIO(raw_nbt))
            root = nbt_file.get("") if ("" in nbt_file and "i" not in nbt_file) else nbt_file
            extra = root["i"][0]["tag"]["ExtraAttributes"]
            item_id = str(extra["id"])
        except Exception:
            decode_errors += 1
            continue

        if item_id in EXCLUDED_SHARED_AH_IDS:
            filtered_counts[item_id] = filtered_counts.get(item_id, 0) + 1
            continue

        price = float(starting_bid)
        if price <= 0:
            continue
        page_prices.setdefault(item_id, []).append(price)

    return page_prices, filtered_counts, bin_count, decode_errors


class SkyblockMarketCache:
    """Thread/async-safe in-memory snapshot cache for Hypixel SkyBlock market data."""

    def __init__(self) -> None:
        self._bazaar: dict[str, dict[str, Any]] = {}
        self._ah_lbin: dict[str, dict[str, Any]] = {}
        self._ah_stats: dict[str, Any] = {
            "total_pages": 0,
            "total_auctions_scanned": 0,
            "total_bin_auctions": 0,
            "valid_bin_items": 0,
            "filtered_shared_counts": {},
            "filtered_shared_total": 0,
            "decode_errors": 0,
        }
        self.bazaar_last_updated: str | None = None
        self.ah_last_updated: str | None = None
        self.bazaar_last_duration_s: float | None = None
        self.ah_last_duration_s: float | None = None
        self.last_error: str | None = None
        self.is_refreshing: bool = False
        self._refresh_lock = asyncio.Lock()

    async def refresh_bazaar(self, client: httpx.AsyncClient | None = None) -> bool:
        """Fetch and atomically replace Bazaar snapshot. Returns True on success."""
        start = time.perf_counter()
        owns_client = client is None
        active_client = (
            client
            if client is not None
            else httpx.AsyncClient(timeout=DEFAULT_TIMEOUT, limits=DEFAULT_LIMITS)
        )
        try:
            payload = await _fetch_json_with_retry(active_client, BAZAAR_URL)
            products = payload.get("products")
            if not isinstance(products, dict):
                raise ValueError("Bazaar API payload missing 'products' dict")

            new_bazaar: dict[str, dict[str, Any]] = {}
            for product_id, pdata in products.items():
                qs = pdata.get("quick_status") or {}
                buy_summary = pdata.get("buy_summary") or []
                sell_summary = pdata.get("sell_summary") or []

                insta_buy = float(qs.get("buyPrice", 0.0) or 0.0)
                insta_sell = float(qs.get("sellPrice", 0.0) or 0.0)

                # In Hypixel Bazaar API:
                #   buy_summary  = active Sell Offers (lowest price = top insta-buy price)
                #   sell_summary = active Buy Orders  (highest price = top insta-sell price)
                sell_offer_top = (
                    float(buy_summary[0]["pricePerUnit"])
                    if buy_summary and "pricePerUnit" in buy_summary[0]
                    else insta_buy
                )
                buy_order_top = (
                    float(sell_summary[0]["pricePerUnit"])
                    if sell_summary and "pricePerUnit" in sell_summary[0]
                    else insta_sell
                )

                spread = round(insta_buy - insta_sell, 4)
                spread_pct = (
                    round((insta_buy - insta_sell) / insta_buy * 100.0, 2)
                    if insta_buy > 0
                    else 0.0
                )

                new_bazaar[product_id] = {
                    "product_id": product_id,
                    "insta_buy_price": round(insta_buy, 4),
                    "insta_sell_price": round(insta_sell, 4),
                    "sell_offer_top": round(sell_offer_top, 4),
                    "buy_order_top": round(buy_order_top, 4),
                    "buy_volume": int(qs.get("buyVolume", 0) or 0),
                    "sell_volume": int(qs.get("sellVolume", 0) or 0),
                    "buy_moving_week": int(qs.get("buyMovingWeek", 0) or 0),
                    "sell_moving_week": int(qs.get("sellMovingWeek", 0) or 0),
                    "buy_orders": int(qs.get("buyOrders", 0) or 0),
                    "sell_orders": int(qs.get("sellOrders", 0) or 0),
                    "spread": spread,
                    "spread_pct": spread_pct,
                }

            # Atomic snapshot swap
            self._bazaar = new_bazaar
            self.bazaar_last_updated = _utc_now_iso()
            self.bazaar_last_duration_s = round(time.perf_counter() - start, 3)
            return True
        except Exception as exc:
            msg = f"Bazaar refresh failed: {exc}"
            logger.warning(msg)
            self.last_error = msg
            return False
        finally:
            if owns_client:
                await active_client.aclose()

    async def refresh_auctions(self, client: httpx.AsyncClient | None = None) -> bool:
        """Concurrently fetch all AH pages, decode BIN NBT in worker threads, and atomically swap."""
        start = time.perf_counter()
        owns_client = client is None
        active_client = (
            client
            if client is not None
            else httpx.AsyncClient(timeout=DEFAULT_TIMEOUT, limits=DEFAULT_LIMITS)
        )
        try:
            first_page = await _fetch_json_with_retry(
                active_client, AUCTIONS_URL, params={"page": 0}
            )
            total_pages = int(first_page.get("totalPages", 1))
            page0_auctions = first_page.get("auctions") or []
            total_auctions_scanned = len(page0_auctions)

            page0_task = asyncio.create_task(
                asyncio.to_thread(_decode_auction_page, page0_auctions)
            )

            sem = asyncio.Semaphore(AH_CONCURRENCY)

            async def fetch_and_decode(page_idx: int) -> tuple[dict[str, list[float]], dict[str, int], int, int, int]:
                async with sem:
                    payload = await _fetch_json_with_retry(
                        active_client, AUCTIONS_URL, params={"page": page_idx}
                    )
                auctions = payload.get("auctions") or []
                prices, filtered, bin_cnt, err_cnt = await asyncio.to_thread(
                    _decode_auction_page, auctions
                )
                return prices, filtered, bin_cnt, err_cnt, len(auctions)

            remaining_tasks = [
                asyncio.create_task(fetch_and_decode(p)) for p in range(1, total_pages)
            ]

            p0_prices, p0_filtered, p0_bins, p0_errs = await page0_task
            other_results = await asyncio.gather(*remaining_tasks)

            merged_prices: dict[str, list[float]] = {}
            merged_filtered: dict[str, int] = {}
            total_bin_auctions = p0_bins
            total_decode_errors = p0_errs

            def merge_one(
                prices_map: dict[str, list[float]],
                filtered_map: dict[str, int],
            ) -> None:
                for iid, plist in prices_map.items():
                    merged_prices.setdefault(iid, []).extend(plist)
                for fid, fcnt in filtered_map.items():
                    merged_filtered[fid] = merged_filtered.get(fid, 0) + fcnt

            merge_one(p0_prices, p0_filtered)
            for prices_map, filtered_map, bin_cnt, err_cnt, raw_cnt in other_results:
                merge_one(prices_map, filtered_map)
                total_bin_auctions += bin_cnt
                total_decode_errors += err_cnt
                total_auctions_scanned += raw_cnt

            new_ah_lbin: dict[str, dict[str, Any]] = {}
            for item_id, plist in merged_prices.items():
                plist.sort()
                lowest = round(plist[0], 2)
                second = round(plist[1], 2) if len(plist) > 1 else None
                possible_outlier = bool(second is not None and lowest < second * 0.5)
                new_ah_lbin[item_id] = {
                    "item_id": item_id,
                    "lowest_bin": lowest,
                    "second_lowest_bin": second,
                    "listing_count": len(plist),
                    "possible_outlier": possible_outlier,
                }

            new_stats = {
                "total_pages": total_pages,
                "total_auctions_scanned": total_auctions_scanned,
                "total_bin_auctions": total_bin_auctions,
                "valid_bin_items": len(new_ah_lbin),
                "filtered_shared_counts": dict(sorted(merged_filtered.items())),
                "filtered_shared_total": sum(merged_filtered.values()),
                "decode_errors": total_decode_errors,
            }

            # Atomic snapshot swap
            self._ah_lbin = new_ah_lbin
            self._ah_stats = new_stats
            self.ah_last_updated = _utc_now_iso()
            self.ah_last_duration_s = round(time.perf_counter() - start, 3)
            return True
        except Exception as exc:
            msg = f"Auctions refresh failed: {exc}"
            logger.warning(msg)
            self.last_error = msg
            return False
        finally:
            if owns_client:
                await active_client.aclose()

    async def refresh_all(self) -> dict[str, Any]:
        """Refresh Bazaar and Auctions concurrently without overlapping runs."""
        if self._refresh_lock.locked():
            return {"skipped": True, "reason": "Refresh already in progress", "status": self.get_status()}

        async with self._refresh_lock:
            self.is_refreshing = True
            self.last_error = None
            start = time.perf_counter()
            try:
                async with httpx.AsyncClient(
                    timeout=DEFAULT_TIMEOUT, limits=DEFAULT_LIMITS
                ) as client:
                    bz_ok, ah_ok = await asyncio.gather(
                        self.refresh_bazaar(client),
                        self.refresh_auctions(client),
                        return_exceptions=False,
                    )
                elapsed = round(time.perf_counter() - start, 3)
            finally:
                self.is_refreshing = False
            return {
                "skipped": False,
                "bazaar_ok": bool(bz_ok),
                "ah_ok": bool(ah_ok),
                "total_duration_s": elapsed,
                "status": self.get_status(),
            }

    def get_bazaar_item(self, item_id: str) -> dict[str, Any] | None:
        return self._bazaar.get(item_id.strip().upper())

    def get_ah_item(self, item_id: str) -> dict[str, Any] | None:
        return self._ah_lbin.get(item_id.strip().upper())

    def get_status(self) -> dict[str, Any]:
        return {
            "bazaar_items": len(self._bazaar),
            "bazaar_last_updated": self.bazaar_last_updated,
            "bazaar_last_duration_s": self.bazaar_last_duration_s,
            "ah_valid_bin_items": len(self._ah_lbin),
            "ah_last_updated": self.ah_last_updated,
            "ah_last_duration_s": self.ah_last_duration_s,
            "ah_stats": dict(self._ah_stats),
            "excluded_shared_ah_ids": sorted(EXCLUDED_SHARED_AH_IDS),
            "is_refreshing": self.is_refreshing,
            "last_error": self.last_error,
        }


market_cache = SkyblockMarketCache()
