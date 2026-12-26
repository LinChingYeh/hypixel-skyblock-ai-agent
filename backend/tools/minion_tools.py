"""Minion production, setup cost, payback days, budget & modifier optimizer.

Features:
  - Per-item optimal channel routing: max(Bazaar net, NPC Hopper) vs 100% AFK NPC Hopper.
  - Permanent/island modifiers: Free Will (+10%, loyalty risk), Mithril Infusion (+10%),
    Postcard (+5%, island-shared), Beacon T1-T5 (+2%/tier, island-shared), extra_speed_bonus.
  - Live per-minion setup cost, island-shared reference costs, and payback days.
  - Budget-constrained optimization (max_budget) with remaining budget & next upgrade hint.
"""

from __future__ import annotations

import json
import math
import re
from pathlib import Path
from typing import Any

from backend.cache import market_cache
from backend.tools.icon_tools import fetch_official_icon

MINION_STATS_PATH = Path(__file__).resolve().parent.parent / "data" / "minion_stats.json"

_minion_stats_cache: dict[str, Any] | None = None
_RE_CLEAN = re.compile(r"[^A-Z0-9_]+")

AUTO_FUELS = [
    "NONE",
    "ENCHANTED_LAVA_BUCKET",
    "MAGMA_BUCKET",
    "PLASMA_BUCKET",
    "HAMSTER_WHEEL",
    "FOUL_FLESH",
]

AUTO_UPGRADE_SETS_MOB = [
    ["CORRUPT_SOIL", "DIAMOND_SPREADING"],
    ["CORRUPT_SOIL", "SUPER_COMPACTOR_3000"],
    ["CORRUPT_SOIL", "FLYCATCHER_UPGRADE"],
    ["CORRUPT_SOIL", "MINION_EXPANDER"],
    ["SUPER_COMPACTOR_3000", "DIAMOND_SPREADING"],
    ["SUPER_COMPACTOR_3000", "FLYCATCHER_UPGRADE"],
    ["DIAMOND_SPREADING", "MINION_EXPANDER"],
    ["SUPER_COMPACTOR_3000", "MINION_EXPANDER"],
    ["DIAMOND_SPREADING"],
]

AUTO_UPGRADE_SETS_NON_MOB = [
    ["SUPER_COMPACTOR_3000", "DIAMOND_SPREADING"],
    ["DIAMOND_SPREADING", "FLYCATCHER_UPGRADE"],
    ["DIAMOND_SPREADING", "MINION_EXPANDER"],
    ["SUPER_COMPACTOR_3000", "FLYCATCHER_UPGRADE"],
    ["SUPER_COMPACTOR_3000", "MINION_EXPANDER"],
    ["DIAMOND_SPREADING"],
]


def _load_minion_stats() -> dict[str, Any]:
    global _minion_stats_cache
    if _minion_stats_cache is None:
        _minion_stats_cache = json.loads(MINION_STATS_PATH.read_text(encoding="utf-8"))
    return _minion_stats_cache


def _normalize_minion_type(raw: str, stats: dict[str, Any]) -> str | None:
    if not raw or not isinstance(raw, str):
        return None
    s = raw.strip().upper()
    s = s.replace("-", "_").replace(" ", "_")
    s = re.sub(r"_?(MINION|GENERATOR)(_\d+)?$", "", s)
    s = _RE_CLEAN.sub("", s).strip("_")
    if not s:
        return None
    if s in stats["minions"]:
        return s
    aliases = stats.get("minion_aliases", {})
    if s in aliases and aliases[s] in stats["minions"]:
        return aliases[s]
    s_no_us = s.replace("_", "")
    if s_no_us in aliases and aliases[s_no_us] in stats["minions"]:
        return aliases[s_no_us]
    return None


def _get_item_buy_info(item_id: str) -> tuple[float, str]:
    bz = market_cache.get_bazaar_item(item_id)
    if bz and bz["insta_buy_price"] > 0:
        return float(bz["insta_buy_price"]), "BAZAAR"
    ah = market_cache.get_ah_item(item_id)
    if ah and ah["lowest_bin"] > 0:
        return float(ah["lowest_bin"]), "AH"
    return 0.0, "UNAVAILABLE"


def _get_item_buy_price(item_id: str) -> float:
    price, _ = _get_item_buy_info(item_id)
    return price


def _eval_single_setup(
    minion_key: str,
    minion_cfg: dict[str, Any],
    tier: int,
    fuel_key: str,
    upgrades_list: list[str],
    hopper_rate: float,
    stats: dict[str, Any],
    free_will: bool = False,
    mithril_infusion: bool = False,
    postcard: bool = False,
    beacon_tier: int = 0,
    extra_speed_bonus: float = 0.0,
) -> dict[str, Any]:
    bazaar_tax_rate = float(stats["defaults"]["bazaar_tax_rate"])
    base_tba = float(minion_cfg["tier_tba"][str(tier)])
    actions_per_harvest = float(minion_cfg["actions_per_harvest"])
    mob_minion = bool(minion_cfg["mob_minion"])

    fuel_cfg = stats["fuels"][fuel_key]
    upgrade_defs = stats["upgrades"]
    side_drop_defs = stats["side_drops"]

    notes: list[str] = []
    upgrade_speed_bonus = 0.0
    has_diamond_spreading = False
    has_corrupt_soil = False

    for u in upgrades_list:
        ucfg = upgrade_defs.get(u)
        if not ucfg:
            continue
        upgrade_speed_bonus += float(ucfg.get("speed_bonus", 0.0))
        if u == "DIAMOND_SPREADING":
            has_diamond_spreading = True
        elif u == "CORRUPT_SOIL":
            if mob_minion:
                has_corrupt_soil = True
            else:
                notes.append("Corrupt Soil 僅適用於 Mob Minion，已於本次計算忽略。")

    # Permanent & island-wide modifiers
    modifier_speed_bonus = 0.0
    active_modifiers: list[dict[str, Any]] = []
    free_will_risk: dict[str, Any] | None = None

    if free_will:
        modifier_speed_bonus += 0.10
        loyalty_pct = min(100, 50 + 4 * (tier - 1))
        leave_pct = 100 - loyalty_pct
        free_will_risk = {
            "loyalty_chance_pct": loyalty_pct,
            "leave_risk_pct": leave_pct,
            "warning": (
                f"Free Will 留存成功率為 {loyalty_pct}%（失敗機率 {leave_pct}%）："
                "若失敗 Minion 將永久離開並寄一張 Postcard 給 Jerry！"
            ),
        }
        active_modifiers.append(
            {
                "id": "FREE_WILL",
                "name": "Free Will",
                "speed_bonus_pct": 10.0,
                "scope": "per_minion",
                "loyalty_chance_pct": loyalty_pct,
                "leave_risk_pct": leave_pct,
            }
        )
        notes.append(free_will_risk["warning"])

    if mithril_infusion:
        modifier_speed_bonus += 0.10
        active_modifiers.append(
            {
                "id": "MITHRIL_INFUSION",
                "name": "Mithril Infusion",
                "speed_bonus_pct": 10.0,
                "scope": "per_minion",
            }
        )

    if postcard:
        modifier_speed_bonus += 0.05
        active_modifiers.append(
            {
                "id": "POSTCARD",
                "name": "Postcard",
                "speed_bonus_pct": 5.0,
                "scope": "island_shared",
            }
        )

    if beacon_tier > 0:
        b_bonus = 0.02 * beacon_tier
        modifier_speed_bonus += b_bonus
        active_modifiers.append(
            {
                "id": f"BEACON_{beacon_tier}",
                "name": f"Beacon Tier {beacon_tier}",
                "speed_bonus_pct": round(b_bonus * 100.0, 1),
                "scope": "island_shared",
            }
        )

    if extra_speed_bonus > 0:
        modifier_speed_bonus += extra_speed_bonus
        active_modifiers.append(
            {
                "id": "EXTRA_SPEED",
                "name": "Custom Extra Speed",
                "speed_bonus_pct": round(extra_speed_bonus * 100.0, 1),
                "scope": "custom",
            }
        )

    fuel_speed_bonus = float(fuel_cfg.get("speed_bonus", 0.0))
    total_speed_bonus = fuel_speed_bonus + upgrade_speed_bonus + modifier_speed_bonus
    effective_tba = base_tba / (1.0 + total_speed_bonus)
    actions_per_day = 86400.0 / effective_tba
    harvests_per_day = actions_per_day / actions_per_harvest
    output_mult = float(fuel_cfg.get("output_multiplier", 1.0))

    # Build daily drops
    drop_entries: list[dict[str, Any]] = []
    total_generated_items = 0.0

    for d in minion_cfg["drops"]:
        item_id = d["item_id"]
        qty = harvests_per_day * float(d["amount_per_harvest"]) * output_mult
        npc_price = float(d["npc_sell_price"])
        total_generated_items += qty
        drop_entries.append(
            {
                "item_id": item_id,
                "source": "base",
                "qty_per_day": qty,
                "npc_unit_price": npc_price,
            }
        )

    if has_corrupt_soil:
        for side_id in ("CORRUPTED_FRAGMENT", "SULPHUR_ORE"):
            sdef = side_drop_defs[side_id]
            qty = harvests_per_day * float(sdef["amount_per_kill"]) * output_mult
            total_generated_items += qty
            drop_entries.append(
                {
                    "item_id": side_id,
                    "source": "CORRUPT_SOIL",
                    "qty_per_day": qty,
                    "npc_unit_price": float(sdef["npc_sell_price"]),
                }
            )

    if has_diamond_spreading:
        ddef = side_drop_defs["DIAMOND"]
        qty = total_generated_items * float(ddef["amount_per_item"])
        drop_entries.append(
            {
                "item_id": "DIAMOND",
                "source": "DIAMOND_SPREADING",
                "qty_per_day": qty,
                "npc_unit_price": float(ddef["npc_sell_price"]),
            }
        )

    # Consumable fuel daily cost
    daily_fuel_cost = 0.0
    fuel_unit_price = 0.0
    if not fuel_cfg.get("infinite", True) and fuel_cfg.get("item_id"):
        dur_h = float(fuel_cfg.get("duration_hours") or 24.0)
        fuel_unit_price = _get_item_buy_price(fuel_cfg["item_id"])
        if fuel_unit_price > 0:
            daily_fuel_cost = (24.0 / dur_h) * fuel_unit_price
        else:
            notes.append(
                f"消耗型燃料 {fuel_cfg['item_id']} 目前查無即時市價，燃料成本暫記為 0。"
            )

    # Per-minion one-time setup cost
    setup_cost_breakdown: list[dict[str, Any]] = []
    setup_cost = 0.0

    def add_setup_item(item_id: str, role: str) -> None:
        nonlocal setup_cost
        price, market_src = _get_item_buy_info(item_id)
        setup_cost += price
        setup_cost_breakdown.append(
            {
                "item_id": item_id,
                "role": role,
                "unit_price": round(price, 2),
                "market_source": market_src,
            }
        )

    if fuel_cfg.get("infinite", True) and fuel_cfg.get("item_id"):
        add_setup_item(fuel_cfg["item_id"], "permanent_fuel")

    for u in upgrades_list:
        ucfg = upgrade_defs.get(u)
        if ucfg and ucfg.get("item_id"):
            add_setup_item(ucfg["item_id"], "upgrade")

    if hopper_rate >= 0.7:
        add_setup_item("ENCHANTED_HOPPER", "shipping_hopper")
    elif hopper_rate > 0:
        add_setup_item("BUDGET_HOPPER", "shipping_hopper")

    if free_will:
        add_setup_item("FREE_WILL", "permanent_modifier")

    if mithril_infusion:
        add_setup_item("MITHRIL_INFUSION", "permanent_modifier")

    # Island-wide shared equipment costs (NOT included in per-minion setup_cost)
    island_shared_costs: list[dict[str, Any]] = []
    island_shared_total_cost = 0.0
    if postcard:
        p_price, p_src = _get_item_buy_info("POSTCARD")
        island_shared_total_cost += p_price
        island_shared_costs.append(
            {
                "item_id": "POSTCARD",
                "role": "island_shared_modifier",
                "unit_price": round(p_price, 2),
                "market_source": p_src,
                "note": "全島限放 1 張，由所有 Minion 共享（不計入單隻建置成本）",
            }
        )
    if beacon_tier > 0:
        b_id = f"BEACON_{beacon_tier}"
        b_price, b_src = _get_item_buy_info(b_id)
        island_shared_total_cost += b_price
        island_shared_costs.append(
            {
                "item_id": b_id,
                "role": "island_shared_modifier",
                "unit_price": round(b_price, 2),
                "market_source": b_src,
                "note": "全島共享烽火台參考市價（不計入單隻建置成本；需搭配 Power Crystal 供能）",
            }
        )

    # Evaluate Plan A (Per-item optimal: max(Bazaar net, NPC Hopper) per drop)
    # vs Plan B (100% hands-off AFK Hopper selling every drop to NPC at hopper_rate).
    bazaar_gross_daily = 0.0
    npc_gross_daily = 0.0
    drops_breakdown: list[dict[str, Any]] = []

    for de in drop_entries:
        item_id = de["item_id"]
        qty = de["qty_per_day"]
        npc_unit = de["npc_unit_price"]
        npc_rev = qty * npc_unit * hopper_rate

        bz = market_cache.get_bazaar_item(item_id)
        bz_sell_unit = float(bz["insta_sell_price"]) if bz and bz["insta_sell_price"] > 0 else 0.0
        bz_rev = qty * bz_sell_unit * (1.0 - bazaar_tax_rate) if bz_sell_unit > 0 else None

        if bz_rev is not None and bz_rev >= npc_rev:
            item_channel = "BAZAAR"
            opt_rev = bz_rev
        else:
            item_channel = "NPC_HOPPER"
            opt_rev = npc_rev

        bazaar_gross_daily += opt_rev
        npc_gross_daily += npc_rev

        drops_breakdown.append(
            {
                "item_id": item_id,
                "source": de["source"],
                "qty_per_day": round(qty, 2),
                "npc_unit_price": npc_unit,
                "bazaar_unit_sell_price": round(bz_sell_unit, 2) if bz_sell_unit > 0 else None,
                "daily_bazaar_revenue": round(bz_rev, 2) if bz_rev is not None else None,
                "daily_npc_revenue": round(npc_rev, 2),
                "recommended_item_channel": item_channel,
                "plan_a_channel": item_channel,
                "optimal_daily_revenue": round(opt_rev, 2),
            }
        )

    bazaar_net_daily = round(bazaar_gross_daily - daily_fuel_cost, 2)
    npc_net_daily = round(npc_gross_daily - daily_fuel_cost, 2)

    if bazaar_net_daily > npc_net_daily:
        winning_channel = "HYBRID_BAZAAR"
        best_net_daily = bazaar_net_daily
    else:
        winning_channel = "NPC_HOPPER"
        best_net_daily = npc_net_daily

    rec_channels = {d["recommended_item_channel"] for d in drops_breakdown}
    if winning_channel == "HYBRID_BAZAAR" and rec_channels == {"BAZAAR"}:
        winning_channel = "BAZAAR"

    setup_cost_rounded = round(setup_cost, 2)
    payback_days = round(setup_cost_rounded / best_net_daily, 1) if best_net_daily > 0 else None
    npc_payback_days = round(setup_cost_rounded / npc_net_daily, 1) if npc_net_daily > 0 else None

    channel_explanation = (
        f"方案 A（bazaar_net_daily / 逐項最佳通路）對每項產物個別取 max(Bazaar 扣稅, NPC Hopper {hopper_rate*100:.0f}%)；"
        f"方案 B（npc_net_daily / 純全自動掛機）則是將所有產物 100% 透過 Hopper（{hopper_rate*100:.0f}%）賣給 NPC。"
    )

    result: dict[str, Any] = {
        "minion_type": minion_key,
        "tier": tier,
        "fuel": fuel_key,
        "fuel_display_name": fuel_cfg["display_name"],
        "fuel_infinite": bool(fuel_cfg.get("infinite", True)),
        "upgrades": list(upgrades_list),
        "base_tba_seconds": base_tba,
        "effective_tba_seconds": round(effective_tba, 3),
        "actions_per_harvest": int(actions_per_harvest),
        "harvests_per_day": round(harvests_per_day, 2),
        "fuel_speed_bonus_pct": round(fuel_speed_bonus * 100.0, 1),
        "upgrade_speed_bonus_pct": round(upgrade_speed_bonus * 100.0, 1),
        "modifier_speed_bonus_pct": round(modifier_speed_bonus * 100.0, 1),
        "total_speed_bonus_pct": round(total_speed_bonus * 100.0, 1),
        "active_modifiers": active_modifiers,
        "free_will_risk": free_will_risk,
        "hopper_rate": hopper_rate,
        "bazaar_tax_rate": bazaar_tax_rate,
        "setup_cost": setup_cost_rounded,
        "setup_cost_breakdown": setup_cost_breakdown,
        "island_shared_costs": island_shared_costs,
        "island_shared_total_cost": round(island_shared_total_cost, 2),
        "payback_days": payback_days,
        "npc_payback_days": npc_payback_days,
        "daily_fuel_cost": round(daily_fuel_cost, 2),
        "fuel_unit_price": round(fuel_unit_price, 2) if fuel_unit_price > 0 else None,
        "bazaar_gross_daily": round(bazaar_gross_daily, 2),
        "bazaar_net_daily": bazaar_net_daily,
        "npc_gross_daily": round(npc_gross_daily, 2),
        "npc_net_daily": npc_net_daily,
        "winning_channel": winning_channel,
        "best_net_daily": best_net_daily,
        "best_net_hourly": round(best_net_daily / 24.0, 2),
        "channel_explanation": channel_explanation,
        "drops_breakdown": drops_breakdown,
        "notes": notes,
    }
    return result


def _compact_setup_summary(setup: dict[str, Any]) -> dict[str, Any]:
    return {
        "fuel": setup["fuel"],
        "upgrades": setup["upgrades"],
        "winning_channel": setup["winning_channel"],
        "setup_cost": setup["setup_cost"],
        "payback_days": setup["payback_days"],
        "bazaar_net_daily": setup["bazaar_net_daily"],
        "npc_net_daily": setup["npc_net_daily"],
        "best_net_daily": setup["best_net_daily"],
        "daily_fuel_cost": setup["daily_fuel_cost"],
    }


def calc_minion_profit(
    minion_type: str,
    tier: int,
    fuel: str = "AUTO",
    upgrades: list[str] | None = None,
    hopper_rate: float = 0.7,
    free_will: bool = False,
    mithril_infusion: bool = False,
    postcard: bool = False,
    beacon_tier: int = 0,
    extra_speed_bonus: float = 0.0,
    max_budget: float | None = None,
) -> dict[str, Any]:
    """Calculate or optimize daily Minion profit, setup cost, payback days, and budget fit."""
    stats = _load_minion_stats()
    minion_key = _normalize_minion_type(minion_type, stats)
    if minion_key is None:
        return {
            "success": False,
            "error": f"不支援或找不到 Minion 類型 '{minion_type}'。",
            "available_minions": sorted(stats["minions"].keys()),
        }

    minion_cfg = stats["minions"][minion_key]
    if isinstance(tier, bool) or not isinstance(tier, int) or str(tier) not in minion_cfg["tier_tba"]:
        valid_tiers = sorted(int(k) for k in minion_cfg["tier_tba"].keys())
        return {
            "success": False,
            "minion_type": minion_key,
            "error": f"{minion_cfg['display_name']} 不支援階級 Tier {tier}（可用範圍: {valid_tiers[0]}–{valid_tiers[-1]}）。",
            "valid_tiers": valid_tiers,
        }

    if isinstance(hopper_rate, bool):
        return {"success": False, "error": f"hopper_rate 必須為數值，收到: {hopper_rate}。"}
    try:
        hopper_val = float(hopper_rate)
    except (TypeError, ValueError):
        hopper_val = float("nan")
    if not math.isfinite(hopper_val) or not (0.0 < hopper_val <= 1.0):
        return {
            "success": False,
            "error": f"hopper_rate 必須介於 (0, 1.0] 之間，收到: {hopper_rate}。",
        }
    hopper_rate = hopper_val

    if isinstance(beacon_tier, bool) or not isinstance(beacon_tier, int) or not (0 <= beacon_tier <= 5):
        return {
            "success": False,
            "error": f"beacon_tier 必須為 0 到 5 之間的整數，收到: {beacon_tier}。",
        }

    if isinstance(extra_speed_bonus, bool):
        return {"success": False, "error": f"extra_speed_bonus 必須為數值，收到: {extra_speed_bonus}。"}
    try:
        extra_val = float(extra_speed_bonus)
    except (TypeError, ValueError):
        extra_val = float("nan")
    if not math.isfinite(extra_val) or not (0.0 <= extra_val <= 5.0):
        return {
            "success": False,
            "error": f"extra_speed_bonus 必須介於 0.0 到 5.0 之間，收到: {extra_speed_bonus}。",
        }
    extra_speed_bonus = extra_val

    budget_val: float | None = None
    if max_budget is not None:
        if isinstance(max_budget, bool):
            return {"success": False, "error": f"max_budget 必須為正數，收到: {max_budget}。"}
        try:
            b_tmp = float(max_budget)
        except (TypeError, ValueError):
            b_tmp = float("nan")
        if not math.isfinite(b_tmp) or b_tmp <= 0:
            return {
                "success": False,
                "error": f"max_budget 必須為大於 0 的有限數值，收到: {max_budget}。",
            }
        budget_val = b_tmp

    fuel_norm = str(fuel or "AUTO").strip().upper()
    if fuel_norm != "AUTO" and fuel_norm not in stats["fuels"]:
        return {
            "success": False,
            "error": f"不支援的燃料 '{fuel}'。",
            "available_fuels": sorted(stats["fuels"].keys()),
        }

    explicit_upgrades: list[str] | None = None
    if upgrades is not None:
        explicit_upgrades = []
        for u in upgrades:
            uk = str(u).strip().upper()
            if uk not in stats["upgrades"]:
                return {
                    "success": False,
                    "error": f"不支援的升級配件 '{u}'。",
                    "available_upgrades": sorted(stats["upgrades"].keys()),
                }
            explicit_upgrades.append(uk)

    gen_item_id = f"{minion_key}_GENERATOR_{tier}"
    icon = fetch_official_icon(gen_item_id)

    modifier_kwargs = {
        "free_will": bool(free_will),
        "mithril_infusion": bool(mithril_infusion),
        "postcard": bool(postcard),
        "beacon_tier": beacon_tier,
        "extra_speed_bonus": extra_speed_bonus,
    }

    # Exact single setup mode
    if fuel_norm != "AUTO" and explicit_upgrades is not None:
        eval_res = _eval_single_setup(
            minion_key, minion_cfg, tier, fuel_norm, explicit_upgrades, hopper_rate, stats, **modifier_kwargs
        )
        return {
            "success": True,
            "mode": "SINGLE",
            "minion_type": minion_key,
            "display_name": minion_cfg["display_name"],
            "mob_minion": bool(minion_cfg["mob_minion"]),
            "tier": tier,
            "hopper_rate": hopper_rate,
            "best_setup": eval_res,
            "icon": icon,
        }

    # Optimization mode
    candidate_fuels = AUTO_FUELS if fuel_norm == "AUTO" else [fuel_norm]
    if explicit_upgrades is not None:
        candidate_upgrades = [explicit_upgrades]
    else:
        candidate_upgrades = (
            AUTO_UPGRADE_SETS_MOB if minion_cfg["mob_minion"] else AUTO_UPGRADE_SETS_NON_MOB
        )

    evaluated: list[dict[str, Any]] = []
    for fkey in candidate_fuels:
        for uset in candidate_upgrades:
            evaluated.append(
                _eval_single_setup(
                    minion_key, minion_cfg, tier, fkey, uset, hopper_rate, stats, **modifier_kwargs
                )
            )

    budget_analysis: dict[str, Any] | None = None
    pool = evaluated

    if budget_val is not None:
        feasible = [e for e in evaluated if e["setup_cost"] <= budget_val]
        if not feasible:
            cheapest = min(evaluated, key=lambda e: e["setup_cost"])
            fw_risk = None
            if free_will:
                loyalty_pct = min(100, 50 + 4 * (tier - 1))
                leave_pct = 100 - loyalty_pct
                fw_risk = {
                    "loyalty_chance_pct": loyalty_pct,
                    "leave_risk_pct": leave_pct,
                    "warning": (
                        f"Free Will 留存成功率為 {loyalty_pct}%（失敗機率 {leave_pct}%）："
                        "若失敗 Minion 將永久離開並寄一張 Postcard 給 Jerry！"
                    ),
                }
            return {
                "success": False,
                "budget_exceeded": True,
                "minion_type": minion_key,
                "display_name": minion_cfg["display_name"],
                "tier": tier,
                "max_budget": round(budget_val, 2),
                "min_required_budget": cheapest["setup_cost"],
                "cheapest_setup_summary": _compact_setup_summary(cheapest),
                "free_will_risk": fw_risk,
                "error": (
                    f"所有候選配置的單隻建置成本皆超過預算 {budget_val:,.0f} Coins。"
                    f"目前最低可行門檻為 {cheapest['setup_cost']:,.2f} Coins"
                    f"（配置：{cheapest['fuel']} + {', '.join(cheapest['upgrades'])}）。"
                    + (f" {fw_risk['warning']}" if fw_risk else "")
                ),
                "icon": icon,
            }
        pool = feasible

    pool.sort(key=lambda x: x["best_net_daily"], reverse=True)
    best_setup = pool[0]

    if budget_val is not None:
        used = best_setup["setup_cost"]
        remaining = round(max(0.0, budget_val - used), 2)
        util_pct = round(used / budget_val * 100.0, 1)
        upgrade_candidates = [
            e
            for e in evaluated
            if e["setup_cost"] > budget_val and e["best_net_daily"] > best_setup["best_net_daily"]
        ]
        next_upgrade_hint: dict[str, Any] | None = None
        if upgrade_candidates:
            upgrade_candidates.sort(key=lambda e: (e["setup_cost"], -e["best_net_daily"]))
            nxt = upgrade_candidates[0]
            next_upgrade_hint = {
                "target_fuel": nxt["fuel"],
                "target_upgrades": nxt["upgrades"],
                "target_setup_cost": nxt["setup_cost"],
                "extra_budget_needed": round(nxt["setup_cost"] - budget_val, 2),
                "target_net_daily": nxt["best_net_daily"],
                "daily_gain": round(nxt["best_net_daily"] - best_setup["best_net_daily"], 2),
                "target_payback_days": nxt["payback_days"],
            }
        budget_analysis = {
            "max_budget": round(budget_val, 2),
            "budget_used": used,
            "budget_remaining": remaining,
            "budget_utilization_pct": util_pct,
            "feasible_count": len(pool),
            "next_upgrade_hint": next_upgrade_hint,
        }

    # Fastest payback CP setup (within feasible pool if budget given)
    payback_candidates = [
        e for e in pool if e["best_net_daily"] > 0 and e["payback_days"] is not None
    ]
    fastest_payback: dict[str, Any] | None = None
    if payback_candidates:
        payback_candidates.sort(key=lambda e: (e["payback_days"], -e["best_net_daily"]))
        if payback_candidates[0] is not best_setup:
            fastest_payback = _compact_setup_summary(payback_candidates[0])

    infinite_setups = [e for e in pool if e["fuel_infinite"]]
    best_infinite = infinite_setups[0] if infinite_setups else None

    top_alternatives = [_compact_setup_summary(e) for e in pool[:5]]

    result: dict[str, Any] = {
        "success": True,
        "mode": "BUDGET_OPTIMIZE" if budget_val is not None else "AUTO_OPTIMIZE",
        "minion_type": minion_key,
        "display_name": minion_cfg["display_name"],
        "mob_minion": bool(minion_cfg["mob_minion"]),
        "tier": tier,
        "hopper_rate": hopper_rate,
        "combinations_evaluated": len(evaluated),
        "best_setup": best_setup,
        "top_alternatives": top_alternatives,
        "icon": icon,
    }
    if budget_analysis is not None:
        result["budget_analysis"] = budget_analysis
    if fastest_payback is not None:
        result["fastest_payback_setup"] = fastest_payback
    if best_infinite is not None and best_infinite is not best_setup:
        result["best_infinite_fuel_setup"] = best_infinite
    return result
