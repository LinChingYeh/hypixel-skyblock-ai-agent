"""Phase 3 end-to-end verification script: micro-optimizations + 5 live Groq Agent scenarios."""

from __future__ import annotations

import asyncio
import json
import re
import sys
import time
from pathlib import Path

ROOT_DIR = Path(__file__).resolve().parent.parent
if str(ROOT_DIR) not in sys.path:
    sys.path.insert(0, str(ROOT_DIR))

from backend.agent import run_agent
from backend.cache import market_cache
from backend.tools.market_tools import search_item_id
from backend.tools.minion_tools import calc_minion_profit

RE_PUA = re.compile(r"[\uE000-\uF8FF\U000F0000-\U000FFFFD\U00100000-\U0010FFFD]")

SCENARIOS = [
    ("A", "幫我算現在買材料做超級壓縮機 3000 會賺錢嗎？"),
    ("B", "現在自己合成海神（Hyperion）去拍賣場賣划算嗎？"),
    ("C", "我有 11 階史萊姆苦工，怎麼配最賺？如果只插 50% 的 Budget Hopper 跟賣市集差多少？"),
    ("D", "Check current bazaar price for ENCHANTED_COBBLESTONE"),
    ("E", "幫我查『超級無敵不存在神劍』以及『PET』現在多少錢？"),
]


async def main() -> None:
    print("=== Phase 3 Live Verification ===")
    refresh = await market_cache.refresh_all()
    print(
        f"Cache ready in {refresh['total_duration_s']}s | "
        f"Bazaar={refresh['status']['bazaar_items']} | "
        f"AH={refresh['status']['ah_valid_bin_items']}"
    )
    assert refresh["bazaar_ok"] and refresh["ah_ok"], f"Cache refresh failed: {refresh}"

    # Verify the two Phase 2 micro-optimizations
    print("\n--- Micro-Optimization Checks ---")
    amber = search_item_id("PERFECT_AMBER_GEM", limit=1)["matches"][0]
    print("PERFECT_AMBER_GEM clean_name:", repr(amber["clean_name"]))
    assert not RE_PUA.search(amber["clean_name"]), "PUA character still present in clean_name!"

    slime_opt = calc_minion_profit("SLIME", 11, hopper_rate=0.7)
    bs = slime_opt["best_setup"]
    cf_drop = next(d for d in bs["drops_breakdown"] if d["item_id"] == "CORRUPTED_FRAGMENT")
    print(
        f"SLIME T11 (0.7) winning={bs['winning_channel']}, "
        f"bazaar_net={bs['bazaar_net_daily']}, npc_net={bs['npc_net_daily']}, "
        f"CORRUPTED_FRAGMENT recommended_channel={cf_drop['recommended_item_channel']} "
        f"(bz={cf_drop['daily_bazaar_revenue']}, npc={cf_drop['daily_npc_revenue']})"
    )
    assert cf_drop["recommended_item_channel"] == "NPC_HOPPER", (
        "Expected CORRUPTED_FRAGMENT to route to NPC_HOPPER when bz < npc_hopper!"
    )

    # Run 5 live Groq Agent scenarios
    results: dict[str, dict] = {}
    for code, prompt in SCENARIOS:
        print(f"\n==================== 情境 {code} ====================")
        print(f"User: {prompt}")
        res = run_agent(prompt)
        results[code] = res
        print(f"Model: {res['model']} | Turns: {res['turns_used']}")
        print("Tool Traces:")
        print(json.dumps(res["tool_traces"], ensure_ascii=False, indent=2))
        print("Featured Items Summary:")
        fi_summary = [
            {
                "card_type": fi["card_type"],
                "item_id": fi["item_id"],
                "clean_name": fi["clean_name"],
                "icon_source": fi["icon"].get("source_type"),
                "metrics": fi["metrics"],
            }
            for fi in res["featured_items"]
        ]
        print(json.dumps(fi_summary, ensure_ascii=False, indent=2))
        print("Reply:")
        print(res["reply"])

        assert res["reply"], f"Scenario {code} returned empty reply"
        assert len(res["tool_traces"]) >= 1, f"Scenario {code} made no tool calls"
        # Small pause to stay gentle on Groq TPM limits
        time.sleep(1.5)

    # Specific scenario assertions
    def called(code: str, tool_name: str, arg_check=None) -> bool:
        for t in results[code]["tool_traces"]:
            if t["tool_name"] == tool_name:
                if arg_check is None or arg_check(t["arguments"]):
                    return True
        return False

    assert called("A", "calc_crafting_profit", lambda a: a.get("item_id") == "SUPER_COMPACTOR_3000"), \
        "Scenario A must call calc_crafting_profit(SUPER_COMPACTOR_3000)"
    assert called("B", "calc_crafting_profit", lambda a: a.get("item_id") == "HYPERION"), \
        "Scenario B must call calc_crafting_profit(HYPERION)"
    assert called("C", "calc_minion_profit", lambda a: a.get("minion_type") == "SLIME" and a.get("tier") == 11), \
        "Scenario C must call calc_minion_profit(SLIME, 11)"
    assert called("D", "get_bazaar_price", lambda a: a.get("item_id") == "ENCHANTED_COBBLESTONE"), \
        "Scenario D must call get_bazaar_price(ENCHANTED_COBBLESTONE)"
    assert called("E", "search_item_id") or called("E", "get_bazaar_price"), \
        "Scenario E must call search_item_id or get_bazaar_price"

    print("\n=== ALL PHASE 3 ASSERTIONS PASSED ===")


if __name__ == "__main__":
    asyncio.run(main())
