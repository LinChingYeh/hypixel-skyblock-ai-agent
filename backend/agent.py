"""LLM Agent powered by aisuite[groq] with strict Separation of Concerns (SoC).

Design principles:
  - LLM handles ONLY: cross-lingual intent recognition, TW slang -> official Item ID
    normalization, tool parameter extraction, and natural-language synthesis.
  - ALL prices, fees, crafting costs, ROIs, and minion earnings come verbatim from
    Python tool outputs backed by live Hypixel API cache.
  - Emits structured tool_traces and frontend-ready featured_items for observability.
"""

from __future__ import annotations

import asyncio
import json
import logging
import os
import re
import time
from pathlib import Path
from typing import Any, Callable

import aisuite as ai
import aisuite.client as _ai_client_mod
from dotenv import load_dotenv

# Workaround for upstream bug in aisuite 0.2.0: client.py calls is_mcp_config()
# even when optional 'mcp' package is not installed (MCP_AVAILABLE == False).
if not hasattr(_ai_client_mod, "is_mcp_config"):
    _ai_client_mod.is_mcp_config = (
        lambda obj: isinstance(obj, dict) and obj.get("type") == "mcp"
    )

from backend.tools.icon_tools import fetch_official_icon
from backend.tools.market_tools import (
    calc_crafting_profit,
    get_bazaar_price,
    search_item_id,
)
from backend.tools.minion_tools import calc_minion_profit

logger = logging.getLogger(__name__)

ROOT_DIR = Path(__file__).resolve().parent.parent
load_dotenv(ROOT_DIR / ".env")

DEFAULT_MODEL = "groq:openai/gpt-oss-120b"
_RE_THINK_TAG = re.compile(r"<think>.*?</think>\s*", re.S)
_RE_CJK = re.compile(r"[\u4e00-\u9fff]")

SYSTEM_PROMPT = """你是 Hypixel SkyBlock 經濟與產線 AI 顧問，嚴格遵守：
1. **零心算／零幻覺**：價格、成本、稅費、淨利、ROI、產速、回本與 Free Will 風險 100% 逐字引用工具回傳值，不可心算或捏造；不可將扣稅後淨損益（`net_profit`）與稅前自用價差混談；`found:false`/`success:false` 須誠實回報原因（共用 ID 如 `PET`/`ENCHANTED_BOOK`/`RUNE`/`POTION` 已過濾）。
2. **中英 ID 對照（不確定必先 `search_item_id`）**：巨劍→`GIANTS_SWORD`、海神/Hyperion→`HYPERION`、超級壓縮機3000/SC3000→`SUPER_COMPACTOR_3000`、附魔鵝卵石→`ENCHANTED_COBBLESTONE`、史萊姆苦工→`SLIME`、雪人苦工→`SNOW`、羊苦工→`SHEEP`、腐化土→`CORRUPT_SOIL`、鑽石擴散→`DIAMOND_SPREADING`、附魔漏斗→`0.7`、Budget Hopper→`0.5`、Free Will/自由意志→`free_will=true`（+10%，**必報留存成功率與永久離開寄 Postcard 給 Jerry 風險**）、Mithril Infusion/秘銀灌注→`mithril_infusion=true`、Postcard/明信片→`postcard=true`（全島共享）、Beacon/烽火台1-5→`beacon_tier=1..5`（全島共享）、預算 X 萬/M→`max_budget`。
3. **比較與成本口徑**：比較兩設定時須各呼叫一次工具。Minion 區分「方案 A（逐項最佳 `max(BZ扣稅, NPC Hopper)`）」與「方案 B（全自動 NPC Hopper）」。`setup_cost` 為單隻一次性成本，`island_shared_costs`（`POSTCARD`/`BEACON`）獨立標註；若有 `fastest_payback_setup` 須並列對照。
4. **語言與格式**：中文/中英混用→繁體中文；純英文→英文。以精簡表格/條列呈現並註明來源為 Hypixel 官方即時 API 快取。"""

# Flat compact OpenAI-compatible JSON schemas (no anyOf/oneOf for reliable Groq tool calling)
TOOL_SCHEMAS: list[dict[str, Any]] = [
    {
        "type": "function",
        "function": {
            "name": "search_item_id",
            "description": "Search official SkyBlock Item IDs by English name.",
            "parameters": {
                "type": "object",
                "properties": {
                    "query": {"type": "string", "description": "English keyword."},
                    "limit": {"type": "integer", "description": "Max results (default 5)."},
                },
                "required": ["query"],
            },
        },
    },
    {
        "type": "function",
        "function": {
            "name": "get_bazaar_price",
            "description": "Get live Bazaar prices/volumes and AH Lowest BIN for an Item ID.",
            "parameters": {
                "type": "object",
                "properties": {
                    "item_id": {"type": "string", "description": "UPPER_SNAKE_CASE Item ID."},
                },
                "required": ["item_id"],
            },
        },
    },
    {
        "type": "function",
        "function": {
            "name": "calc_crafting_profit",
            "description": "Calculate crafting/forge cost, fees, net profit, and ROI using live prices.",
            "parameters": {
                "type": "object",
                "properties": {
                    "item_id": {"type": "string", "description": "Official Item ID."},
                    "sell_to": {"type": "string", "enum": ["AUTO", "BAZAAR", "AH"]},
                    "recursive": {"type": "boolean", "description": "Default true."},
                    "tax_rate": {"type": "number", "description": "Bazaar tax (default 0.0125)."},
                },
                "required": ["item_id"],
            },
        },
    },
    {
        "type": "function",
        "function": {
            "name": "calc_minion_profit",
            "description": "Optimize Minion daily profit, setup cost, payback days, and budget.",
            "parameters": {
                "type": "object",
                "properties": {
                    "minion_type": {"type": "string", "description": "e.g. SLIME, SNOW, SHEEP."},
                    "tier": {"type": "integer", "description": "Tier integer (e.g. 11)."},
                    "fuel": {"type": "string", "description": "Fuel ID or AUTO."},
                    "upgrades": {"type": "array", "items": {"type": "string"}, "description": "Upgrade IDs or omit for AUTO."},
                    "hopper_rate": {"type": "number", "description": "0.7 default, 0.5 Budget."},
                    "free_will": {"type": "boolean", "description": "+10% speed w/ leave risk."},
                    "mithril_infusion": {"type": "boolean", "description": "+10% risk-free."},
                    "postcard": {"type": "boolean", "description": "+5% island-shared."},
                    "beacon_tier": {"type": "integer", "description": "0-5 (+2%/tier shared)."},
                    "extra_speed_bonus": {"type": "number", "description": "0.0-5.0 extra speed."},
                    "max_budget": {"type": "number", "description": "Per-minion budget in coins."},
                },
                "required": ["minion_type", "tier"],
            },
        },
    },
    {
        "type": "function",
        "function": {
            "name": "fetch_official_icon",
            "description": "Get item icon URL and glint flag.",
            "parameters": {
                "type": "object",
                "properties": {
                    "item_id": {"type": "string", "description": "Official Item ID."},
                },
                "required": ["item_id"],
            },
        },
    },
]

TOOL_FUNCTIONS: dict[str, Callable[..., Any]] = {
    "search_item_id": search_item_id,
    "get_bazaar_price": get_bazaar_price,
    "calc_crafting_profit": calc_crafting_profit,
    "calc_minion_profit": calc_minion_profit,
    "fetch_official_icon": fetch_official_icon,
}

_client: ai.Client | None = None


def _get_model_name() -> str:
    raw = os.getenv("GROQ_MODEL", DEFAULT_MODEL).strip() or DEFAULT_MODEL
    if ":" not in raw:
        return f"groq:{raw}"
    return raw


def _get_client() -> ai.Client:
    global _client
    api_key = os.getenv("GROQ_API_KEY", "").strip()
    if not api_key or api_key == "your_key_here":
        raise RuntimeError(
            "找不到有效的 GROQ_API_KEY，請確認專案根目錄的 .env 檔案已填入 Groq API 金鑰。"
        )
    if _client is None:
        _client = ai.Client()
    return _client


def _coerce_bool(val: Any, default: bool = True) -> bool:
    if isinstance(val, bool):
        return val
    if isinstance(val, str):
        low = val.strip().lower()
        if low in ("true", "1", "yes"):
            return True
        if low in ("false", "0", "no"):
            return False
    return default


def _coerce_tool_args(tool_name: str, raw_args: dict[str, Any]) -> dict[str, Any]:
    args: dict[str, Any] = {}
    if not isinstance(raw_args, dict):
        return args

    if tool_name == "search_item_id":
        args["query"] = str(raw_args.get("query", "")).strip()
        if raw_args.get("limit") is not None and raw_args.get("limit") != "":
            try:
                args["limit"] = int(raw_args["limit"])
            except (TypeError, ValueError):
                pass
    elif tool_name == "get_bazaar_price":
        args["item_id"] = str(raw_args.get("item_id", "")).strip().upper()
    elif tool_name == "fetch_official_icon":
        args["item_id"] = str(raw_args.get("item_id", "")).strip().upper()
    elif tool_name == "calc_crafting_profit":
        args["item_id"] = str(raw_args.get("item_id", "")).strip().upper()
        if raw_args.get("sell_to"):
            args["sell_to"] = str(raw_args["sell_to"]).strip().upper()
        if raw_args.get("recursive") is not None:
            args["recursive"] = _coerce_bool(raw_args["recursive"], True)
        if raw_args.get("tax_rate") is not None and raw_args.get("tax_rate") != "":
            try:
                args["tax_rate"] = float(raw_args["tax_rate"])
            except (TypeError, ValueError):
                pass
    elif tool_name == "calc_minion_profit":
        args["minion_type"] = str(raw_args.get("minion_type", "")).strip().upper()
        if raw_args.get("tier") is not None and raw_args.get("tier") != "":
            try:
                args["tier"] = int(float(raw_args["tier"]))
            except (TypeError, ValueError):
                args["tier"] = -1
        if raw_args.get("fuel") not in (None, "", "null"):
            args["fuel"] = str(raw_args["fuel"]).strip().upper()
        upg = raw_args.get("upgrades")
        if upg in (None, "", "null", "AUTO", []):
            args["upgrades"] = None
        elif isinstance(upg, str):
            cleaned = upg.strip()
            args["upgrades"] = [cleaned.upper()] if cleaned else None
        elif isinstance(upg, list):
            parsed_upg = [str(x).strip().upper() for x in upg if str(x).strip()]
            args["upgrades"] = parsed_upg or None
        if raw_args.get("hopper_rate") not in (None, "", "null"):
            try:
                args["hopper_rate"] = float(raw_args["hopper_rate"])
            except (TypeError, ValueError):
                pass
        if raw_args.get("free_will") not in (None, "", "null"):
            args["free_will"] = _coerce_bool(raw_args["free_will"], False)
        if raw_args.get("mithril_infusion") not in (None, "", "null"):
            args["mithril_infusion"] = _coerce_bool(raw_args["mithril_infusion"], False)
        if raw_args.get("postcard") not in (None, "", "null"):
            args["postcard"] = _coerce_bool(raw_args["postcard"], False)
        if raw_args.get("beacon_tier") not in (None, "", "null"):
            try:
                args["beacon_tier"] = int(float(raw_args["beacon_tier"]))
            except (TypeError, ValueError):
                pass
        if raw_args.get("extra_speed_bonus") not in (None, "", "null"):
            try:
                args["extra_speed_bonus"] = float(raw_args["extra_speed_bonus"])
            except (TypeError, ValueError):
                pass
        if raw_args.get("max_budget") not in (None, "", "null"):
            try:
                args["max_budget"] = float(raw_args["max_budget"])
            except (TypeError, ValueError):
                pass
    return args


def _compact_tool_result_for_llm(tool_name: str, result: Any) -> Any:
    """Heavily slim tool outputs before feeding back to LLM (keeps full result for frontend/traces)."""
    if not isinstance(result, dict):
        return result

    if tool_name == "calc_minion_profit":
        if not result.get("success"):
            out: dict[str, Any] = {"success": False, "error": result.get("error")}
            for k in ("budget_exceeded", "min_required_budget", "free_will_risk", "valid_tiers"):
                if result.get(k) is not None:
                    out[k] = result[k]
            if isinstance(result.get("cheapest_setup_summary"), dict):
                cs = result["cheapest_setup_summary"]
                out["cheapest"] = {
                    "fuel": cs.get("fuel"),
                    "upgrades": cs.get("upgrades"),
                    "setup_cost": cs.get("setup_cost"),
                    "best_net_daily": cs.get("best_net_daily"),
                }
            return out

        bs = result.get("best_setup") or {}
        compact_bs: dict[str, Any] = {
            "fuel": bs.get("fuel"),
            "upgrades": bs.get("upgrades"),
            "tba_s": bs.get("effective_tba_seconds"),
            "speed_pct": bs.get("total_speed_bonus_pct"),
            "setup_cost": bs.get("setup_cost"),
            "setup_items": [
                [it.get("item_id"), it.get("unit_price"), it.get("market_source")]
                for it in (bs.get("setup_cost_breakdown") or [])
            ],
            "payback_days": bs.get("payback_days"),
            "npc_payback_days": bs.get("npc_payback_days"),
            "fuel_cost_day": bs.get("daily_fuel_cost"),
            "fuel_unit": bs.get("fuel_unit_price"),
            "bz_net_day": bs.get("bazaar_net_daily"),
            "npc_net_day": bs.get("npc_net_daily"),
            "channel": bs.get("winning_channel"),
            "best_net_day": bs.get("best_net_daily"),
            "best_net_hr": bs.get("best_net_hourly"),
            "drops": [
                [
                    d.get("item_id"),
                    d.get("qty_per_day"),
                    d.get("recommended_item_channel"),
                    d.get("daily_bazaar_revenue"),
                    d.get("daily_npc_revenue"),
                ]
                for d in (bs.get("drops_breakdown") or [])
            ],
        }
        if bs.get("active_modifiers"):
            compact_bs["mods"] = [
                [m.get("id"), m.get("speed_bonus_pct")] for m in bs["active_modifiers"]
            ]
        if bs.get("free_will_risk"):
            compact_bs["free_will_risk"] = bs["free_will_risk"]
        if bs.get("island_shared_costs"):
            compact_bs["island_shared"] = [
                [sc.get("item_id"), sc.get("unit_price"), sc.get("market_source")]
                for sc in bs["island_shared_costs"]
            ]
        if bs.get("notes"):
            compact_bs["notes"] = bs["notes"]

        out = {
            "success": True,
            "mode": result.get("mode"),
            "minion": result.get("minion_type"),
            "tier": result.get("tier"),
            "hopper_rate": result.get("hopper_rate"),
            "best": compact_bs,
        }
        if result.get("budget_analysis"):
            ba = result["budget_analysis"]
            out["budget"] = {
                "max": ba.get("max_budget"),
                "used": ba.get("budget_used"),
                "left": ba.get("budget_remaining"),
                "util_pct": ba.get("budget_utilization_pct"),
                "next": ba.get("next_upgrade_hint"),
            }
        if result.get("fastest_payback_setup"):
            fp = result["fastest_payback_setup"]
            out["fastest_payback"] = {
                "fuel": fp.get("fuel"),
                "upgrades": fp.get("upgrades"),
                "setup_cost": fp.get("setup_cost"),
                "payback_days": fp.get("payback_days"),
                "net_day": fp.get("best_net_daily"),
            }
        if isinstance(result.get("best_infinite_fuel_setup"), dict):
            inf = result["best_infinite_fuel_setup"]
            out["best_infinite_fuel"] = {
                "fuel": inf.get("fuel"),
                "upgrades": inf.get("upgrades"),
                "setup_cost": inf.get("setup_cost"),
                "payback_days": inf.get("payback_days"),
                "net_day": inf.get("best_net_daily"),
            }
        if result.get("top_alternatives"):
            out["alts"] = [
                [a.get("fuel"), a.get("upgrades"), a.get("setup_cost"), a.get("best_net_daily"), a.get("payback_days")]
                for a in result["top_alternatives"][:3]
            ]
        return out

    if tool_name == "calc_crafting_profit":
        if not result.get("success"):
            out = {"success": False, "item_id": result.get("item_id"), "error": result.get("error")}
            if result.get("suggestions"):
                out["suggestions"] = [[s.get("item_id"), s.get("clean_name")] for s in result["suggestions"][:3]]
            return out

        def _compact_ing(ing: dict[str, Any]) -> dict[str, Any]:
            ci: dict[str, Any] = {
                "id": ing.get("item_id"),
                "name": ing.get("clean_name"),
                "qty": ing.get("qty"),
                "method": ing.get("acquire_method"),
                "unit": ing.get("unit_cost"),
                "sub": ing.get("subtotal"),
            }
            if ing.get("direct_buy_unit_cost") is not None and ing.get("acquire_method") == "craft_recursive":
                ci["buy_unit"] = ing.get("direct_buy_unit_cost")
            if ing.get("sub_ingredients"):
                ci["sub_ings"] = [
                    [si.get("item_id"), si.get("qty"), si.get("unit_cost"), si.get("subtotal")]
                    for si in ing["sub_ingredients"]
                ]
            return ci

        out = {
            "success": True,
            "item_id": result.get("item_id"),
            "name": result.get("clean_name"),
            "type": result.get("recipe_type"),
            "out_qty": result.get("output_count"),
            "coin_cost": result.get("coin_cost"),
            "cost_per_unit": result.get("cost_per_unit"),
            "sell_market": result.get("sell_market"),
            "sell_gross": result.get("sell_price_gross"),
            "fee": result.get("fee_amount"),
            "fee_detail": result.get("fee_detail"),
            "net_rev": result.get("net_revenue"),
            "net_profit": result.get("net_profit"),
            "roi_pct": result.get("roi_pct"),
            "profitable": result.get("is_profitable"),
            "ings": [_compact_ing(i) for i in (result.get("ingredients") or [])],
        }
        for k in ("ah_second_lowest_bin", "ah_listing_count", "ah_warning", "duration_seconds"):
            if result.get(k) is not None:
                out[k] = result[k]
        return out

    if tool_name == "get_bazaar_price":
        if not result.get("found"):
            out = {
                "found": False,
                "item_id": result.get("item_id"),
                "shared_ah_id": result.get("shared_ah_id", False),
                "error": result.get("error"),
            }
            if result.get("suggestions"):
                out["suggestions"] = [[s.get("item_id"), s.get("clean_name")] for s in result["suggestions"][:3]]
            return out
        out = {
            "found": True,
            "item_id": result.get("item_id"),
            "name": result.get("clean_name"),
        }
        if result.get("bazaar"):
            out["bazaar"] = result["bazaar"]
        if result.get("ah"):
            out["ah"] = result["ah"]
        if result.get("cache_updated_at"):
            out["updated"] = result["cache_updated_at"]
        return out

    if tool_name == "search_item_id":
        return {
            "query": result.get("query"),
            "count": result.get("count"),
            "matches": [
                {
                    "id": m.get("item_id"),
                    "name": m.get("clean_name"),
                    "score": m.get("score"),
                    "bz": m.get("in_bazaar"),
                    "ah": m.get("in_ah"),
                    "recipe": m.get("has_recipe"),
                }
                for m in (result.get("matches") or [])[:5]
            ],
        }

    if tool_name == "fetch_official_icon":
        return {
            "item_id": result.get("item_id"),
            "source_type": result.get("source_type"),
            "url": result.get("url"),
            "found": result.get("found"),
        }

    return _strip_icon_noise(result)


_RE_ORG_ID = re.compile(r"org_[A-Za-z0-9]+")


def _format_llm_error(exc: Exception) -> str:
    """Scrub account identifiers and convert 413/429 errors into friendly Traditional Chinese notices."""
    raw = str(exc)
    low = raw.lower()
    if (
        "error code: 413" in low
        or "request too large" in low
        or "tokens per minute" in low
        or "context_length_exceeded" in low
    ):
        return (
            "本次對話與工具查詢累積的文字量超過 Groq 單次請求上限（Token Limit / 413）。"
            "請點擊「清除對話」重置歷史紀錄後再試，或將複雜問題拆成兩題詢問。"
        )
    if "error code: 429" in low or "rate limit" in low or "too many requests" in low:
        return "目前 Groq API 觸發請求頻率限制（Rate Limit / 429），請稍候幾秒後再重新送出查詢。"
    scrubbed = _RE_ORG_ID.sub("[org_redacted]", raw)
    return f"AI 代理人呼叫模型時發生錯誤：{scrubbed[:240]}"


def _extract_usage(response: Any) -> dict[str, int]:
    usage = getattr(response, "usage", None)
    if usage is None:
        return {}
    return {
        "prompt_tokens": int(getattr(usage, "prompt_tokens", 0) or 0),
        "completion_tokens": int(getattr(usage, "completion_tokens", 0) or 0),
        "total_tokens": int(getattr(usage, "total_tokens", 0) or 0),
    }


def _strip_icon_noise(obj: Any) -> Any:
    """Fallback recursive cleaner removing frontend-only icon/metadata fields."""
    if isinstance(obj, dict):
        out: dict[str, Any] = {}
        for k, v in obj.items():
            if k in (
                "icon",
                "placeholder_url",
                "fallback_url",
                "fallback_url_2",
                "available_minions",
                "glint",
                "source_label",
                "raw_source",
            ):
                continue
            out[k] = _strip_icon_noise(v)
        return out
    if isinstance(obj, list):
        return [_strip_icon_noise(x) for x in obj]
    return obj


def _summarize_result(tool_name: str, result: dict[str, Any]) -> dict[str, Any]:
    if not isinstance(result, dict):
        return {"raw": str(result)[:200]}

    if tool_name == "search_item_id":
        return {
            "query": result.get("query"),
            "count": result.get("count"),
            "top_matches": [
                {
                    "item_id": m.get("item_id"),
                    "clean_name": m.get("clean_name"),
                    "score": m.get("score"),
                    "in_bazaar": m.get("in_bazaar"),
                    "in_ah": m.get("in_ah"),
                }
                for m in result.get("matches", [])[:5]
            ],
        }

    if tool_name == "get_bazaar_price":
        if not result.get("found"):
            return {
                "found": False,
                "item_id": result.get("item_id"),
                "shared_ah_id": result.get("shared_ah_id", False),
                "error": result.get("error"),
            }
        bz = result.get("bazaar")
        ah = result.get("ah")
        summary: dict[str, Any] = {
            "found": True,
            "item_id": result.get("item_id"),
            "clean_name": result.get("clean_name"),
        }
        if bz:
            summary["bazaar"] = {
                "insta_buy": bz.get("insta_buy_price"),
                "insta_sell": bz.get("insta_sell_price"),
                "spread_pct": bz.get("spread_pct"),
                "buy_volume": bz.get("buy_volume"),
                "sell_volume": bz.get("sell_volume"),
            }
        if ah:
            summary["ah"] = {
                "lowest_bin": ah.get("lowest_bin"),
                "second_lowest_bin": ah.get("second_lowest_bin"),
                "listing_count": ah.get("listing_count"),
            }
        return summary

    if tool_name == "calc_crafting_profit":
        if not result.get("success"):
            return {
                "success": False,
                "item_id": result.get("item_id"),
                "error": result.get("error"),
            }
        return {
            "success": True,
            "item_id": result.get("item_id"),
            "recipe_type": result.get("recipe_type"),
            "cost_per_unit": result.get("cost_per_unit"),
            "sell_market": result.get("sell_market"),
            "sell_price_gross": result.get("sell_price_gross"),
            "fee_amount": result.get("fee_amount"),
            "net_profit": result.get("net_profit"),
            "roi_pct": result.get("roi_pct"),
        }

    if tool_name == "calc_minion_profit":
        if not result.get("success"):
            err_sum: dict[str, Any] = {
                "success": False,
                "error": result.get("error"),
            }
            if result.get("budget_exceeded"):
                err_sum["budget_exceeded"] = True
                err_sum["min_required_budget"] = result.get("min_required_budget")
                err_sum["free_will_risk"] = result.get("free_will_risk")
            return err_sum
        bs = result.get("best_setup", {})
        return {
            "success": True,
            "mode": result.get("mode"),
            "minion_type": result.get("minion_type"),
            "tier": result.get("tier"),
            "hopper_rate": result.get("hopper_rate"),
            "best_fuel": bs.get("fuel"),
            "best_upgrades": bs.get("upgrades"),
            "winning_channel": bs.get("winning_channel"),
            "setup_cost": bs.get("setup_cost"),
            "payback_days": bs.get("payback_days"),
            "bazaar_net_daily": bs.get("bazaar_net_daily"),
            "npc_net_daily": bs.get("npc_net_daily"),
            "best_net_daily": bs.get("best_net_daily"),
            "active_modifiers": [m.get("id") for m in bs.get("active_modifiers", [])],
            "free_will_risk": bs.get("free_will_risk"),
            "budget_analysis": result.get("budget_analysis"),
        }

    if tool_name == "fetch_official_icon":
        return {
            "item_id": result.get("item_id"),
            "source_type": result.get("source_type"),
            "url": result.get("url"),
            "found": result.get("found"),
        }

    return result


def _register_featured_item(
    featured_map: dict[tuple[str, str], dict[str, Any]],
    tool_name: str,
    result: dict[str, Any],
    pending_fw_map: dict[str, dict[str, Any]] | None = None,
) -> None:
    if not isinstance(result, dict):
        return

    if tool_name == "calc_crafting_profit" and result.get("success"):
        iid = result["item_id"]
        featured_map[("crafting_profit", iid)] = {
            "card_type": "crafting_profit",
            "item_id": iid,
            "clean_name": result.get("clean_name", iid),
            "icon": result.get("icon") or fetch_official_icon(iid),
            "metrics": {
                "recipe_type": result.get("recipe_type"),
                "cost_per_unit": result.get("cost_per_unit"),
                "sell_market": result.get("sell_market"),
                "sell_price_gross": result.get("sell_price_gross"),
                "fee_amount": result.get("fee_amount"),
                "net_revenue": result.get("net_revenue"),
                "net_profit": result.get("net_profit"),
                "roi_pct": result.get("roi_pct"),
                "is_profitable": result.get("is_profitable"),
            },
        }
    elif tool_name == "calc_minion_profit" and result.get("success"):
        bs = result.get("best_setup", {})
        iid = f"{result['minion_type']}_GENERATOR_{result['tier']}"
        hr = result.get("hopper_rate", 0.7)
        key = ("minion_profit", f"{iid}_{hr}")
        metrics_payload: dict[str, Any] = {
            "fuel": bs.get("fuel"),
            "upgrades": bs.get("upgrades"),
            "hopper_rate": hr,
            "winning_channel": bs.get("winning_channel"),
            "bazaar_net_daily": bs.get("bazaar_net_daily"),
            "npc_net_daily": bs.get("npc_net_daily"),
            "best_net_daily": bs.get("best_net_daily"),
            "best_net_hourly": bs.get("best_net_hourly"),
            "daily_fuel_cost": bs.get("daily_fuel_cost"),
            "setup_cost": bs.get("setup_cost"),
            "payback_days": bs.get("payback_days"),
            "total_speed_bonus_pct": bs.get("total_speed_bonus_pct"),
            "active_modifiers": bs.get("active_modifiers", []),
            "free_will_risk": bs.get("free_will_risk"),
            "island_shared_costs": bs.get("island_shared_costs", []),
            "budget_analysis": result.get("budget_analysis"),
            "fastest_payback_setup": result.get("fastest_payback_setup"),
        }
        # Merge Free Will risk from an earlier same-turn budget_exceeded call for the same minion.
        if metrics_payload["free_will_risk"] is None and pending_fw_map and iid in pending_fw_map:
            metrics_payload.update(pending_fw_map[iid])
        featured_map[key] = {
            "card_type": "minion_profit",
            "item_id": iid,
            "clean_name": f"{result.get('display_name', result['minion_type'])} T{result['tier']} (Hopper {int(round(hr*100))}%)",
            "icon": result.get("icon") or fetch_official_icon(iid),
            "metrics": metrics_payload,
        }
    elif (
        tool_name == "calc_minion_profit"
        and not result.get("success")
        and result.get("budget_exceeded")
        and result.get("free_will_risk")
        and result.get("minion_type")
        and result.get("tier") is not None
    ):
        iid = f"{result['minion_type']}_GENERATOR_{result['tier']}"
        fw_info = {
            "free_will_risk": result["free_will_risk"],
            "free_will_min_budget": result.get("min_required_budget"),
            "free_will_budget_exceeded": True,
        }
        if pending_fw_map is not None:
            pending_fw_map[iid] = fw_info
        for (ctype, _ckey), card in featured_map.items():
            if ctype == "minion_profit" and card.get("item_id") == iid:
                if card.get("metrics", {}).get("free_will_risk") is None:
                    card["metrics"].update(fw_info)
    elif tool_name == "get_bazaar_price" and result.get("found"):
        iid = result["item_id"]
        bz = result.get("bazaar")
        ah = result.get("ah")
        metrics: dict[str, Any] = {}
        if bz:
            metrics["bazaar_insta_buy"] = bz.get("insta_buy_price")
            metrics["bazaar_insta_sell"] = bz.get("insta_sell_price")
            metrics["bazaar_spread_pct"] = bz.get("spread_pct")
            metrics["bazaar_buy_volume"] = bz.get("buy_volume")
            metrics["bazaar_sell_volume"] = bz.get("sell_volume")
        if ah:
            metrics["ah_lowest_bin"] = ah.get("lowest_bin")
            metrics["ah_second_lowest_bin"] = ah.get("second_lowest_bin")
            metrics["ah_listing_count"] = ah.get("listing_count")
        featured_map[("price", iid)] = {
            "card_type": "price",
            "item_id": iid,
            "clean_name": result.get("clean_name", iid),
            "icon": result.get("icon") or fetch_official_icon(iid),
            "metrics": metrics,
        }
    elif tool_name == "fetch_official_icon" and result.get("found"):
        iid = result["item_id"]
        if not any(k[1].startswith(iid) for k in featured_map):
            featured_map[("icon", iid)] = {
                "card_type": "icon",
                "item_id": iid,
                "clean_name": iid,
                "icon": result,
                "metrics": {},
            }


def _is_tool_use_error(exc: Exception) -> bool:
    text = str(exc).lower()
    return (
        "tool_use_failed" in text
        or "failed_generation" in text
        or "failed to call a function" in text
        or "badrequest" in type(exc).__name__.lower()
        or "error code: 400" in text
    )


def _serialize_tool_calls(tool_calls: list[Any]) -> list[dict[str, Any]]:
    serialized = []
    for tc in tool_calls:
        serialized.append(
            {
                "id": tc.id,
                "type": "function",
                "function": {
                    "name": tc.function.name,
                    "arguments": tc.function.arguments,
                },
            }
        )
    return serialized


def run_agent(
    user_message: str,
    history: list[dict[str, str]] | None = None,
    max_turns: int = 5,
) -> dict[str, Any]:
    """Execute the Groq Tool-Use agent loop and return reply, traces, and featured items."""
    client = _get_client()
    model = _get_model_name()

    messages: list[dict[str, Any]] = [{"role": "system", "content": SYSTEM_PROMPT}]
    if history:
        # Sliding window: last 2 turns (4 messages); truncate long prior assistant replies to save TPM
        for h in history[-4:]:
            role = h.get("role")
            content = h.get("content")
            if role in ("user", "assistant") and isinstance(content, str) and content.strip():
                clean_c = content.strip()
                if role == "assistant" and len(clean_c) > 500:
                    clean_c = clean_c[:500].rstrip() + "…(略)"
                messages.append({"role": role, "content": clean_c})
    user_text = str(user_message).strip()
    messages.append({"role": "user", "content": user_text})
    if user_text and not _RE_CJK.search(user_text):
        messages.append(
            {
                "role": "system",
                "content": (
                    "CRITICAL: The user's message is purely in English. "
                    "You must reply strictly in English only (do NOT use Chinese characters). "
                    "Quote every numeric value verbatim from tool outputs."
                ),
            }
        )

    tool_traces: list[dict[str, Any]] = []
    featured_map: dict[tuple[str, str], dict[str, Any]] = {}
    pending_fw_map: dict[str, dict[str, Any]] = {}
    usage_turns: list[dict[str, int]] = []
    reply_text = ""
    turns_used = 0
    tool_retry_left = 1

    for turn in range(1, max_turns + 1):
        turns_used = turn
        try:
            response = client.chat.completions.create(
                model=model,
                messages=messages,
                tools=TOOL_SCHEMAS,
                tool_choice="auto",
                temperature=0.1,
            )
            u = _extract_usage(response)
            if u:
                usage_turns.append(u)
        except Exception as exc:
            if _is_tool_use_error(exc) and tool_retry_left > 0:
                tool_retry_left -= 1
                logger.warning("Retrying Groq tool call after format error: %s", exc)
                messages.append(
                    {
                        "role": "system",
                        "content": (
                            "上一次工具呼叫格式無效。請只使用提供的工具名稱並傳入合法 JSON 參數；"
                            "若已有足夠數據請直接回答。"
                        ),
                    }
                )
                continue

            if tool_traces and not ("413" in str(exc) or "request too large" in str(exc).lower()):
                logger.warning("Falling back to tool-free synthesis after error: %s", exc)
                break
            return {
                "reply": _format_llm_error(exc),
                "model": model,
                "turns_used": turns_used,
                "tool_traces": tool_traces,
                "featured_items": list(featured_map.values()),
                "token_usage": {
                    "max_prompt_tokens": max((x["prompt_tokens"] for x in usage_turns), default=0),
                    "total_prompt_tokens": sum(x["prompt_tokens"] for x in usage_turns),
                    "total_completion_tokens": sum(x["completion_tokens"] for x in usage_turns),
                    "total_tokens": sum(x["total_tokens"] for x in usage_turns),
                    "per_turn": usage_turns,
                },
            }

        choice = response.choices[0]
        msg = choice.message
        tool_calls = getattr(msg, "tool_calls", None)

        if not tool_calls:
            reply_text = (msg.content or "").strip()
            break

        messages.append(
            {
                "role": "assistant",
                "content": msg.content or "",
                "tool_calls": _serialize_tool_calls(tool_calls),
            }
        )

        for tc in tool_calls:
            fn_name = tc.function.name
            raw_arg_str = tc.function.arguments or "{}"
            t0 = time.perf_counter()

            try:
                raw_args = json.loads(raw_arg_str) if isinstance(raw_arg_str, str) else dict(raw_arg_str)
            except json.JSONDecodeError as je:
                duration_ms = round((time.perf_counter() - t0) * 1000.0, 2)
                err_payload = {
                    "success": False,
                    "error": f"工具參數 JSON 解析失敗: {je}. 原始內容: {str(raw_arg_str)[:120]}",
                }
                tool_traces.append(
                    {
                        "turn": turn,
                        "tool_name": fn_name,
                        "arguments": {"_raw": str(raw_arg_str)[:120]},
                        "duration_ms": duration_ms,
                        "success": False,
                        "result_summary": err_payload,
                    }
                )
                messages.append(
                    {
                        "role": "tool",
                        "tool_call_id": tc.id,
                        "name": fn_name,
                        "content": json.dumps(err_payload, ensure_ascii=False),
                    }
                )
                continue

            fn = TOOL_FUNCTIONS.get(fn_name)
            if fn is None:
                duration_ms = round((time.perf_counter() - t0) * 1000.0, 2)
                err_payload = {"success": False, "error": f"未知的工具名稱: {fn_name}"}
                tool_traces.append(
                    {
                        "turn": turn,
                        "tool_name": fn_name,
                        "arguments": raw_args,
                        "duration_ms": duration_ms,
                        "success": False,
                        "result_summary": err_payload,
                    }
                )
                messages.append(
                    {
                        "role": "tool",
                        "tool_call_id": tc.id,
                        "name": fn_name,
                        "content": json.dumps(err_payload, ensure_ascii=False),
                    }
                )
                continue

            coerced_args = _coerce_tool_args(fn_name, raw_args)
            try:
                result = fn(**coerced_args)
                ok = True
                if isinstance(result, dict):
                    if "success" in result:
                        ok = bool(result["success"])
                    elif "found" in result:
                        ok = bool(result["found"])
            except Exception as exc:
                result = {"success": False, "error": f"工具執行發生例外: {exc}"}
                ok = False

            duration_ms = round((time.perf_counter() - t0) * 1000.0, 2)
            _register_featured_item(featured_map, fn_name, result, pending_fw_map)
            tool_traces.append(
                {
                    "turn": turn,
                    "tool_name": fn_name,
                    "arguments": coerced_args,
                    "duration_ms": duration_ms,
                    "success": ok,
                    "result_summary": _summarize_result(fn_name, result),
                }
            )

            compact_for_llm = _compact_tool_result_for_llm(fn_name, result)
            messages.append(
                {
                    "role": "tool",
                    "tool_call_id": tc.id,
                    "name": fn_name,
                    "content": json.dumps(compact_for_llm, ensure_ascii=False, separators=(",", ":")),
                }
            )

    # Fallback synthesis if max_turns exhausted or tool_use_failed happened after collecting tool results
    if not reply_text and tool_traces:
        try:
            synth_messages = messages + [
                {
                    "role": "system",
                    "content": (
                        "請停止呼叫工具，直接根據上方已取得的工具結果，以清晰的結構化方式回答使用者。"
                        "所有數字必須 100% 來自工具輸出，不可自行計算或猜測。"
                    ),
                }
            ]
            synth_resp = client.chat.completions.create(
                model=model,
                messages=synth_messages,
                temperature=0.1,
            )
            u = _extract_usage(synth_resp)
            if u:
                usage_turns.append(u)
            reply_text = (synth_resp.choices[0].message.content or "").strip()
        except Exception as exc:
            reply_text = _format_llm_error(exc)

    if reply_text:
        reply_text = _RE_THINK_TAG.sub("", reply_text).strip()

    return {
        "reply": reply_text,
        "model": model,
        "turns_used": turns_used,
        "tool_traces": tool_traces,
        "featured_items": list(featured_map.values()),
        "token_usage": {
            "max_prompt_tokens": max((x["prompt_tokens"] for x in usage_turns), default=0),
            "total_prompt_tokens": sum(x["prompt_tokens"] for x in usage_turns),
            "total_completion_tokens": sum(x["completion_tokens"] for x in usage_turns),
            "total_tokens": sum(x["total_tokens"] for x in usage_turns),
            "per_turn": usage_turns,
        },
    }


async def run_agent_async(
    user_message: str,
    history: list[dict[str, str]] | None = None,
    max_turns: int = 5,
) -> dict[str, Any]:
    """Async wrapper for FastAPI routes so blocking LLM HTTP calls run in a worker thread."""
    return await asyncio.to_thread(run_agent, user_message, history, max_turns)
