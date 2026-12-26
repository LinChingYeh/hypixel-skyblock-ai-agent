"""Market lookup, fuzzy item ID search, and recursive crafting/forge profit tools."""

from __future__ import annotations

import difflib
import json
import math
import re
from pathlib import Path
from typing import Any

from backend.cache import EXCLUDED_SHARED_AH_IDS, market_cache
from backend.tools.icon_tools import fetch_official_icon

RECIPES_INDEX_PATH = Path(__file__).resolve().parent.parent / "data" / "recipes_index.json"

_recipes_cache: dict[str, dict[str, Any]] | None = None
_RE_NON_ALNUM = re.compile(r"[^a-z0-9]+")
_RE_PUA = re.compile(r"[\uE000-\uF8FF\U000F0000-\U000FFFFD\U00100000-\U0010FFFD]")
_RE_MULTI_SPACE = re.compile(r"\s+")


def _sanitize_clean_name(text: str) -> str:
    cleaned = _RE_PUA.sub("", str(text or ""))
    return _RE_MULTI_SPACE.sub(" ", cleaned).strip()


def _load_recipes_index() -> dict[str, dict[str, Any]]:
    global _recipes_cache
    if _recipes_cache is None:
        raw = json.loads(RECIPES_INDEX_PATH.read_text(encoding="utf-8"))
        for item_id, meta in raw.items():
            if isinstance(meta, dict):
                meta["clean_name"] = _sanitize_clean_name(meta.get("clean_name", item_id))
        _recipes_cache = raw
    return _recipes_cache


def _norm_text(text: str) -> str:
    return _RE_NON_ALNUM.sub(" ", text.lower()).strip()


def _token_matches(q_tok: str, cand_tokens: list[str]) -> bool:
    for ct in cand_tokens:
        if q_tok == ct or ct.startswith(q_tok) or (len(q_tok) >= 4 and q_tok in ct):
            return True
    return False


def calc_ah_bin_fees(price: float) -> dict[str, float]:
    """Calculate official Hypixel SkyBlock Auction House BIN creation & claim fees."""
    if price < 10_000_000:
        creation_rate = 0.01
    elif price < 100_000_000:
        creation_rate = 0.02
    else:
        creation_rate = 0.025

    claim_rate = 0.01 if price > 1_000_000 else 0.0
    creation_fee = round(price * creation_rate, 2)
    claim_tax = round(price * claim_rate, 2)
    total_fee = round(creation_fee + claim_tax, 2)
    effective_rate = round((total_fee / price) if price > 0 else 0.0, 4)

    return {
        "creation_fee_rate": creation_rate,
        "creation_fee": creation_fee,
        "claim_tax_rate": claim_rate,
        "claim_tax": claim_tax,
        "total_fee": total_fee,
        "effective_fee_rate": effective_rate,
    }


def search_item_id(query: str, limit: int = 5) -> dict[str, Any]:
    """Search official SkyBlock Item IDs by exact, token, or fuzzy matching."""
    q_raw = str(query or "").strip()
    if not q_raw:
        return {"query": query, "count": 0, "matches": []}

    q_upper = q_raw.upper()
    q_norm = _norm_text(q_raw)
    if not q_norm:
        return {"query": q_raw, "count": 0, "matches": []}
    q_tokens = [t for t in q_norm.split() if t]
    recipes = _load_recipes_index()

    scored: list[tuple[float, str, dict[str, Any]]] = []
    for item_id, meta in recipes.items():
        clean_name = str(meta.get("clean_name", item_id))
        id_norm = _norm_text(item_id)
        name_norm = _norm_text(clean_name)

        score = 0.0
        if item_id == q_upper or name_norm == q_norm:
            score = 100.0
        elif id_norm.startswith(q_norm) or name_norm.startswith(q_norm):
            len_ratio = len(q_norm) / max(len(name_norm), 1)
            score = 85.0 + min(len_ratio * 10.0, 10.0)
        elif q_tokens:
            cand_tokens = list(dict.fromkeys(name_norm.split() + id_norm.split()))
            if all(_token_matches(qt, cand_tokens) for qt in q_tokens):
                # Prefer closer length matches so "giant sword" puts GIANTS_SWORD on top
                closeness = len(q_norm) / max(len(name_norm), len(q_norm))
                score = 75.0 + closeness * 18.0
            else:
                r_name = difflib.SequenceMatcher(None, q_norm, name_norm).ratio()
                r_id = difflib.SequenceMatcher(None, q_norm, id_norm).ratio()
                best_r = max(r_name, r_id)
                if best_r >= 0.45:
                    score = best_r * 70.0

        if score <= 0:
            continue

        in_bazaar = market_cache.get_bazaar_item(item_id) is not None
        in_ah = market_cache.get_ah_item(item_id) is not None
        if in_bazaar or in_ah:
            score += 5.0

        scored.append((score, item_id, meta))

    scored.sort(key=lambda x: (-x[0], len(x[2].get("clean_name", x[1])), x[1]))
    top = scored[: max(1, min(limit, 25))]

    matches = [
        {
            "item_id": iid,
            "clean_name": meta.get("clean_name", iid),
            "score": round(min(sc, 105.0), 2),
            "in_bazaar": market_cache.get_bazaar_item(iid) is not None,
            "in_ah": market_cache.get_ah_item(iid) is not None,
            "has_recipe": bool(meta.get("recipes")),
            "icon": fetch_official_icon(iid),
        }
        for sc, iid, meta in top
    ]
    return {"query": q_raw, "count": len(matches), "matches": matches}


def get_bazaar_price(item_id: str) -> dict[str, Any]:
    """Return live Bazaar price/volume and (when available) AH Lowest BIN for an Item ID."""
    norm_id = str(item_id or "").strip().upper()
    if not norm_id:
        return {"found": False, "error": "item_id 不可為空。", "item_id": item_id}

    recipes = _load_recipes_index()
    meta = recipes.get(norm_id)
    clean_name = meta.get("clean_name", norm_id) if meta else norm_id

    bz = market_cache.get_bazaar_item(norm_id)
    ah = market_cache.get_ah_item(norm_id)
    icon = fetch_official_icon(norm_id)

    if bz is None and ah is None:
        if norm_id in EXCLUDED_SHARED_AH_IDS:
            return {
                "found": False,
                "item_id": norm_id,
                "clean_name": clean_name,
                "shared_ah_id": True,
                "error": (
                    f"'{norm_id}' 屬於 AH 共用 ID（涵蓋不同稀有度/等級/附魔），"
                    "系統已過濾以避免混算錯誤的 Lowest BIN。"
                ),
                "icon": icon,
            }
        return {
            "found": False,
            "item_id": norm_id,
            "clean_name": clean_name,
            "error": f"找不到物品 '{norm_id}' 的即時市場價格（Bazaar 與 AH 皆無資料）。",
            "suggestions": search_item_id(norm_id, limit=3)["matches"],
            "icon": icon,
        }

    return {
        "found": True,
        "item_id": norm_id,
        "clean_name": clean_name,
        "bazaar": bz,
        "ah": ah,
        "icon": icon,
        "cache_updated_at": {
            "bazaar": market_cache.bazaar_last_updated,
            "ah": market_cache.ah_last_updated,
        },
    }


def _get_direct_buy_price(item_id: str) -> tuple[str, float] | None:
    bz = market_cache.get_bazaar_item(item_id)
    if bz and bz["insta_buy_price"] > 0:
        return "buy_bazaar", float(bz["insta_buy_price"])
    ah = market_cache.get_ah_item(item_id)
    if ah and ah["lowest_bin"] > 0:
        return "buy_ah", float(ah["lowest_bin"])
    return None


def _resolve_ingredient_cost(
    ing_id: str,
    recursive: bool,
    visited: frozenset[str],
    depth: int,
) -> dict[str, Any] | None:
    """Resolve cheapest unit cost for an ingredient (direct buy vs recursive craft)."""
    recipes = _load_recipes_index()
    direct = _get_direct_buy_price(ing_id)

    best_craft: dict[str, Any] | None = None
    if recursive and depth < 6 and ing_id not in visited:
        meta = recipes.get(ing_id)
        if meta and meta.get("recipes"):
            next_visited = visited | {ing_id}
            for r in meta["recipes"]:
                inputs: dict[str, float] = r.get("inputs") or {}
                coin_cost = float(r.get("coin_cost", 0) or 0)
                output_count = float(r.get("output_count", 1) or 1)
                if output_count <= 0:
                    continue

                sub_items: list[dict[str, Any]] = []
                total_cost = coin_cost
                all_priced = True
                for sub_id, sub_qty in inputs.items():
                    sub_res = _resolve_ingredient_cost(sub_id, True, next_visited, depth + 1)
                    if sub_res is None:
                        all_priced = False
                        break
                    subtotal = float(sub_qty) * sub_res["unit_cost"]
                    total_cost += subtotal
                    sub_items.append(
                        {
                            "item_id": sub_id,
                            "clean_name": recipes.get(sub_id, {}).get("clean_name", sub_id),
                            "qty": sub_qty,
                            "acquire_method": sub_res["acquire_method"],
                            "unit_cost": round(sub_res["unit_cost"], 2),
                            "subtotal": round(subtotal, 2),
                        }
                    )
                if not all_priced:
                    continue
                unit_cost = total_cost / output_count
                if best_craft is None or unit_cost < best_craft["unit_cost"]:
                    best_craft = {
                        "acquire_method": "craft_recursive",
                        "unit_cost": unit_cost,
                        "recipe_type": r.get("type", "crafting"),
                        "coin_cost": coin_cost,
                        "output_count": output_count,
                        "sub_ingredients": sub_items,
                    }

    if direct is None and best_craft is None:
        return None

    if direct is not None and (best_craft is None or direct[1] <= best_craft["unit_cost"]):
        return {
            "acquire_method": direct[0],
            "unit_cost": direct[1],
            "direct_buy_unit_cost": round(direct[1], 2),
        }

    assert best_craft is not None
    if direct is not None:
        best_craft["direct_buy_unit_cost"] = round(direct[1], 2)
    return best_craft


def calc_crafting_profit(
    item_id: str,
    sell_to: str = "AUTO",
    recursive: bool = True,
    tax_rate: float = 0.0125,
) -> dict[str, Any]:
    """Calculate crafting/forge cost, expected sell revenue, fees, net profit, and ROI."""
    norm_id = str(item_id or "").strip().upper()
    target_sell = str(sell_to or "AUTO").strip().upper()
    if target_sell not in ("AUTO", "BAZAAR", "AH"):
        return {
            "success": False,
            "item_id": norm_id,
            "error": f"不支援的 sell_to 參數 '{sell_to}'，請使用 AUTO、BAZAAR 或 AH。",
        }

    try:
        tax_val = float(tax_rate)
    except (TypeError, ValueError):
        tax_val = float("nan")
    if isinstance(tax_rate, bool) or not math.isfinite(tax_val) or not (0.0 <= tax_val <= 1.0):
        return {
            "success": False,
            "item_id": norm_id,
            "error": f"tax_rate 必須為介於 0.0 到 1.0 的有效數值，收到: {tax_rate}。",
        }
    tax_rate = tax_val

    recipes_idx = _load_recipes_index()
    meta = recipes_idx.get(norm_id)
    if not meta:
        return {
            "success": False,
            "item_id": norm_id,
            "error": f"找不到物品 '{norm_id}'。",
            "suggestions": search_item_id(norm_id, limit=5)["matches"],
        }

    clean_name = meta.get("clean_name", norm_id)
    icon = fetch_official_icon(norm_id)
    recipe_list = meta.get("recipes") or []
    if not recipe_list:
        return {
            "success": False,
            "item_id": norm_id,
            "clean_name": clean_name,
            "error": f"物品 '{clean_name}' ({norm_id}) 沒有可用的 synthesis/forge 製作配方。",
            "icon": icon,
        }

    best_recipe_eval: dict[str, Any] | None = None
    unpriced_notes: list[str] = []

    for r in recipe_list:
        inputs: dict[str, float] = r.get("inputs") or {}
        coin_cost = float(r.get("coin_cost", 0) or 0)
        output_count = float(r.get("output_count", 1) or 1)
        if output_count <= 0:
            continue

        ing_breakdown: list[dict[str, Any]] = []
        total_cost = coin_cost
        missing_ings: list[str] = []

        for ing_id, qty in inputs.items():
            res = _resolve_ingredient_cost(ing_id, recursive, frozenset({norm_id}), 1)
            if res is None:
                missing_ings.append(ing_id)
                continue
            subtotal = float(qty) * res["unit_cost"]
            total_cost += subtotal
            entry: dict[str, Any] = {
                "item_id": ing_id,
                "clean_name": recipes_idx.get(ing_id, {}).get("clean_name", ing_id),
                "qty": qty,
                "acquire_method": res["acquire_method"],
                "unit_cost": round(res["unit_cost"], 2),
                "subtotal": round(subtotal, 2),
            }
            if "direct_buy_unit_cost" in res:
                entry["direct_buy_unit_cost"] = res["direct_buy_unit_cost"]
            if "sub_ingredients" in res:
                entry["sub_ingredients"] = res["sub_ingredients"]
            ing_breakdown.append(entry)

        if missing_ings:
            unpriced_notes.append(
                f"{r.get('type', 'crafting')} 配方缺乏原料即時價格: {', '.join(missing_ings)}"
            )
            continue

        cost_per_unit = total_cost / output_count
        cand = {
            "recipe_type": r.get("type", "crafting"),
            "duration_seconds": r.get("duration_seconds"),
            "output_count": int(output_count) if output_count.is_integer() else output_count,
            "coin_cost": round(coin_cost, 2),
            "ingredients": ing_breakdown,
            "total_craft_cost": round(total_cost, 2),
            "cost_per_unit": round(cost_per_unit, 2),
        }
        if best_recipe_eval is None or cand["cost_per_unit"] < best_recipe_eval["cost_per_unit"]:
            best_recipe_eval = cand

    if best_recipe_eval is None:
        return {
            "success": False,
            "item_id": norm_id,
            "clean_name": clean_name,
            "error": (
                f"無法計算 '{clean_name}' ({norm_id}) 的製作成本："
                + ("; ".join(unpriced_notes) if unpriced_notes else "配方無有效原料。")
            ),
            "icon": icon,
        }

    # Determine selling market
    bz = market_cache.get_bazaar_item(norm_id)
    ah = market_cache.get_ah_item(norm_id)

    chosen_market: str | None = None
    sell_price_gross = 0.0
    ah_warning: str | None = None

    if target_sell == "AUTO":
        if bz and bz["insta_sell_price"] > 0:
            chosen_market = "BAZAAR"
            sell_price_gross = float(bz["insta_sell_price"])
        elif ah and ah["lowest_bin"] > 0:
            chosen_market = "AH"
            sell_price_gross = float(ah["lowest_bin"])
    elif target_sell == "BAZAAR":
        if bz and bz["insta_sell_price"] > 0:
            chosen_market = "BAZAAR"
            sell_price_gross = float(bz["insta_sell_price"])
    elif target_sell == "AH":
        if ah and ah["lowest_bin"] > 0:
            chosen_market = "AH"
            sell_price_gross = float(ah["lowest_bin"])

    if chosen_market is None:
        return {
            "success": False,
            "item_id": norm_id,
            "clean_name": clean_name,
            "cost_per_unit": best_recipe_eval["cost_per_unit"],
            "ingredients": best_recipe_eval["ingredients"],
            "error": f"已算出製作成本，但找不到 '{clean_name}' ({norm_id}) 於 {target_sell} 市場的即時售價。",
            "icon": icon,
        }

    if chosen_market == "BAZAAR":
        fee_amount = round(sell_price_gross * tax_rate, 2)
        fee_detail: dict[str, Any] = {
            "market": "BAZAAR",
            "tax_rate": tax_rate,
            "tax_amount": fee_amount,
        }
    else:
        ah_fees = calc_ah_bin_fees(sell_price_gross)
        fee_amount = ah_fees["total_fee"]
        fee_detail = {"market": "AH", **ah_fees}
        if ah and ah.get("possible_outlier"):
            ah_warning = (
                f"偵測到異常低價可能：Lowest BIN ({ah['lowest_bin']:,.0f}) "
                f"低於次低價 ({ah['second_lowest_bin']:,.0f}) 的 50%，請留意假單或秒殺單。"
            )

    net_revenue = round(sell_price_gross - fee_amount, 2)
    cost_per_unit = float(best_recipe_eval["cost_per_unit"])
    net_profit = round(net_revenue - cost_per_unit, 2)
    roi_pct = round((net_profit / cost_per_unit * 100.0) if cost_per_unit > 0 else 0.0, 2)

    result: dict[str, Any] = {
        "success": True,
        "item_id": norm_id,
        "clean_name": clean_name,
        "recipe_type": best_recipe_eval["recipe_type"],
        "output_count": best_recipe_eval["output_count"],
        "recursive_enabled": recursive,
        "coin_cost": best_recipe_eval["coin_cost"],
        "ingredients": best_recipe_eval["ingredients"],
        "total_craft_cost": best_recipe_eval["total_craft_cost"],
        "cost_per_unit": cost_per_unit,
        "sell_market": chosen_market,
        "sell_price_gross": round(sell_price_gross, 2),
        "fee_amount": fee_amount,
        "fee_detail": fee_detail,
        "net_revenue": net_revenue,
        "net_profit": net_profit,
        "roi_pct": roi_pct,
        "is_profitable": net_profit > 0,
        "icon": icon,
    }
    if best_recipe_eval.get("duration_seconds") is not None:
        result["duration_seconds"] = best_recipe_eval["duration_seconds"]
    if ah_warning:
        result["ah_warning"] = ah_warning
    if chosen_market == "AH" and ah:
        result["ah_listing_count"] = ah["listing_count"]
        result["ah_second_lowest_bin"] = ah["second_lowest_bin"]
    return result
