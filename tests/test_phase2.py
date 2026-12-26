"""Phase 2 end-to-end verification script against live Hypixel APIs."""

from __future__ import annotations

import asyncio
import json
import sys
from pathlib import Path

ROOT_DIR = Path(__file__).resolve().parent.parent
if str(ROOT_DIR) not in sys.path:
    sys.path.insert(0, str(ROOT_DIR))

from backend.cache import market_cache
from backend.tools.icon_tools import fetch_official_icon
from backend.tools.market_tools import (
    calc_crafting_profit,
    get_bazaar_price,
    search_item_id,
)
from backend.tools.minion_tools import calc_minion_profit


def _dump(title: str, obj: object) -> None:
    print(f"\n--- {title} ---")
    print(json.dumps(obj, ensure_ascii=False, indent=2))


async def main() -> None:
    print("=== Phase 2 Live Verification ===")

    # 1. Full Bazaar + AH cache load
    refresh_res = await market_cache.refresh_all()
    _dump("1. Cache Refresh Summary", refresh_res)
    assert refresh_res["bazaar_ok"], "Bazaar refresh failed"
    assert refresh_res["ah_ok"], "Auctions refresh failed"
    assert refresh_res["status"]["bazaar_items"] > 100
    assert refresh_res["status"]["ah_valid_bin_items"] > 100

    # 2. Fuzzy search + 3-tier icon fallback
    search_res = search_item_id("giant sword", limit=5)
    _dump("2A. search_item_id('giant sword')", search_res)
    assert search_res["matches"][0]["item_id"] == "GIANTS_SWORD"

    icon_checks = {
        "HYPERION": fetch_official_icon("HYPERION"),
        "SLIME_GENERATOR_11": fetch_official_icon("SLIME_GENERATOR_11"),
        "SUPER_COMPACTOR_3000": fetch_official_icon("SUPER_COMPACTOR_3000"),
    }
    _dump("2B. Three-tier Icon Fallback", icon_checks)
    assert icon_checks["HYPERION"]["source_type"] == "official"
    assert icon_checks["SLIME_GENERATOR_11"]["source_type"] == "skull"
    assert icon_checks["SUPER_COMPACTOR_3000"]["source_type"] == "vanilla"

    # 3. Live Bazaar price lookup
    ecobble = get_bazaar_price("ENCHANTED_COBBLESTONE")
    _dump("3. get_bazaar_price('ENCHANTED_COBBLESTONE')", ecobble)
    assert ecobble["found"] and ecobble["bazaar"]["insta_buy_price"] > 0

    # 4. Crafting / Forge profit tests
    sc3k = calc_crafting_profit("SUPER_COMPACTOR_3000", sell_to="AUTO", recursive=True)
    _dump("4A. calc_crafting_profit('SUPER_COMPACTOR_3000')", sc3k)
    assert sc3k["success"], f"SC3000 failed: {sc3k}"

    amber_engine = calc_crafting_profit("AMBER_POLISHED_DRILL_ENGINE", sell_to="AUTO", recursive=True)
    _dump("4B. calc_crafting_profit('AMBER_POLISHED_DRILL_ENGINE')", amber_engine)

    hyp = calc_crafting_profit("HYPERION", sell_to="AUTO", recursive=True)
    _dump("4C. calc_crafting_profit('HYPERION')", hyp)
    assert amber_engine["success"] or hyp["success"], "Neither forge/AH craft succeeded"

    # 5. Minion profit comparisons
    slime_70 = calc_minion_profit("SLIME", 11, fuel="AUTO", hopper_rate=0.7)
    _dump("5A. calc_minion_profit('SLIME', 11, hopper_rate=0.7)", slime_70)
    assert slime_70["success"]

    slime_50 = calc_minion_profit("SLIME", 11, fuel="AUTO", hopper_rate=0.5)
    _dump("5B. calc_minion_profit('SLIME', 11, hopper_rate=0.5)", slime_50)
    assert slime_50["success"]

    snow_70 = calc_minion_profit("SNOW", 11, fuel="AUTO", hopper_rate=0.7)
    _dump("5C. calc_minion_profit('SNOW', 11, hopper_rate=0.7)", snow_70)
    assert snow_70["success"]

    # 6. Error handling / guardrails
    err_cases = {
        "get_bazaar_price_missing": get_bazaar_price("NOT_A_REAL_ITEM"),
        "calc_crafting_missing": calc_crafting_profit("NOT_A_REAL_ITEM"),
        "calc_minion_fake_type": calc_minion_profit("FAKE_MINION", 11),
        "calc_minion_bad_tier": calc_minion_profit("SLIME", 99),
        "get_bazaar_price_shared_ah": get_bazaar_price("PET"),
    }
    _dump("6. Error Handling & Guardrails", err_cases)
    assert not err_cases["get_bazaar_price_missing"]["found"]
    assert not err_cases["calc_crafting_missing"]["success"]
    assert not err_cases["calc_minion_fake_type"]["success"]
    assert not err_cases["calc_minion_bad_tier"]["success"]
    assert not err_cases["get_bazaar_price_shared_ah"]["found"]

    print("\n=== ALL PHASE 2 ASSERTIONS PASSED ===")


if __name__ == "__main__":
    asyncio.run(main())
