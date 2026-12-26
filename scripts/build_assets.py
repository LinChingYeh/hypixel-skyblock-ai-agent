"""Preprocess raw NEU repo and Hypixel official resource pack into lightweight runtime assets.

Outputs:
  - backend/data/recipes_index.json
  - backend/data/icon_map.json
  - backend/static/icons/*.png
  - backend/data/minion_stats.json
"""

from __future__ import annotations

import base64
import json
import re
from datetime import datetime, timezone
from pathlib import Path
from typing import Any

import httpx
from PIL import Image

ROOT_DIR = Path(__file__).resolve().parent.parent
NEU_ITEMS_DIR = ROOT_DIR / "raw_assets" / "neu_repo" / "items"
OFFICIAL_PACK_DIR = ROOT_DIR / "raw_assets" / "official_pack" / "assets" / "hypixel_skyblock"
OFFICIAL_ITEMS_DIR = OFFICIAL_PACK_DIR / "items"
OFFICIAL_MODELS_DIR = OFFICIAL_PACK_DIR / "models"
OFFICIAL_TEXTURES_DIR = OFFICIAL_PACK_DIR / "textures"

OUT_DATA_DIR = ROOT_DIR / "backend" / "data"
OUT_ICONS_DIR = ROOT_DIR / "backend" / "static" / "icons"

HYPIXEL_ITEMS_API = "https://api.hypixel.net/v2/resources/skyblock/items"

RE_COLOR_CODE = re.compile(r"§[0-9a-fk-orA-FK-OR]")
RE_PUA = re.compile(r"[\uE000-\uF8FF\U000F0000-\U000FFFFD\U00100000-\U0010FFFD]")
RE_MULTI_SPACE = re.compile(r"\s+")
RE_ITEM_MODEL = re.compile(r'ItemModel:"([^"]+)"')
RE_SKULL_VALUE = re.compile(r'SkullOwner:\{.*?Value:"([^"]+)"', re.S)
RE_GENERATOR = re.compile(r"^(.+)_GENERATOR_(\d+)$")
RE_TBA = re.compile(r"Time Between Actions:\s*([\d.]+)s")
RE_MAX_STORAGE = re.compile(r"Max Storage:\s*([\d,]+)")
RE_SAFE_FILENAME = re.compile(r"[^A-Za-z0-9._-]")

CRAFTING_SLOTS = ("A1", "A2", "A3", "B1", "B2", "B3", "C1", "C2", "C3")

# Curated drop metadata for popular/major Hypixel SkyBlock Minions.
# npc_sell_price values are NOT hardcoded here — they are calibrated live from the Hypixel Items API.
CURATED_MINIONS: dict[str, dict[str, Any]] = {
    "SLIME": {
        "display_name": "Slime Minion",
        "actions_per_harvest": 2,
        "mob_minion": True,
        "drops": [{"item_id": "SLIME_BALL", "amount_per_harvest": 1.8}],
    },
    "SHEEP": {
        "display_name": "Sheep Minion",
        "actions_per_harvest": 2,
        "mob_minion": True,
        "drops": [
            {"item_id": "MUTTON", "amount_per_harvest": 1.0},
            {"item_id": "WOOL", "amount_per_harvest": 1.0},
        ],
    },
    "SNOW": {
        "display_name": "Snow Minion",
        "actions_per_harvest": 2,
        "mob_minion": False,
        "drops": [{"item_id": "SNOW_BALL", "amount_per_harvest": 4.0}],
    },
    "CLAY": {
        "display_name": "Clay Minion",
        "actions_per_harvest": 2,
        "mob_minion": False,
        "drops": [{"item_id": "CLAY_BALL", "amount_per_harvest": 4.0}],
    },
    "TARANTULA": {
        "display_name": "Tarantula Minion",
        "actions_per_harvest": 2,
        "mob_minion": True,
        "drops": [
            {"item_id": "STRING", "amount_per_harvest": 3.16},
            {"item_id": "SPIDER_EYE", "amount_per_harvest": 1.0},
            {"item_id": "IRON_INGOT", "amount_per_harvest": 0.2},
        ],
    },
    "MYCELIUM": {
        "display_name": "Mycelium Minion",
        "actions_per_harvest": 2,
        "mob_minion": False,
        "drops": [{"item_id": "MYCEL", "amount_per_harvest": 1.0}],
    },
    "RED_SAND": {
        "display_name": "Red Sand Minion",
        "actions_per_harvest": 2,
        "mob_minion": False,
        "drops": [{"item_id": "SAND:1", "amount_per_harvest": 1.0}],
    },
    "INFERNO": {
        "display_name": "Inferno Minion",
        "actions_per_harvest": 2,
        "mob_minion": True,
        "drops": [{"item_id": "CRUDE_GABAGOOL", "amount_per_harvest": 1.0}],
    },
    "MAGMA_CUBE": {
        "display_name": "Magma Cube Minion",
        "actions_per_harvest": 2,
        "mob_minion": True,
        "drops": [{"item_id": "MAGMA_CREAM", "amount_per_harvest": 1.8}],
    },
    "REVENANT": {
        "display_name": "Revenant Minion",
        "actions_per_harvest": 2,
        "mob_minion": True,
        "drops": [
            {"item_id": "ROTTEN_FLESH", "amount_per_harvest": 3.0},
            {"item_id": "DIAMOND", "amount_per_harvest": 0.2},
        ],
    },
    "VOIDLING": {
        "display_name": "Voidling Minion",
        "actions_per_harvest": 2,
        "mob_minion": True,
        "drops": [
            {"item_id": "OBSIDIAN", "amount_per_harvest": 2.3},
            {"item_id": "QUARTZ", "amount_per_harvest": 0.4},
        ],
    },
    "VAMPIRE": {
        "display_name": "Vampire Minion",
        "actions_per_harvest": 2,
        "mob_minion": True,
        "drops": [{"item_id": "HEMOVIBE", "amount_per_harvest": 1.0}],
    },
    "DIAMOND": {
        "display_name": "Diamond Minion",
        "actions_per_harvest": 2,
        "mob_minion": False,
        "drops": [{"item_id": "DIAMOND", "amount_per_harvest": 1.0}],
    },
    "IRON": {
        "display_name": "Iron Minion",
        "actions_per_harvest": 2,
        "mob_minion": False,
        "drops": [{"item_id": "IRON_INGOT", "amount_per_harvest": 1.0}],
    },
    "GOLD": {
        "display_name": "Gold Minion",
        "actions_per_harvest": 2,
        "mob_minion": False,
        "drops": [{"item_id": "GOLD_INGOT", "amount_per_harvest": 1.0}],
    },
    "LAPIS": {
        "display_name": "Lapis Minion",
        "actions_per_harvest": 2,
        "mob_minion": False,
        "drops": [{"item_id": "INK_SACK:4", "amount_per_harvest": 6.0}],
    },
    "REDSTONE": {
        "display_name": "Redstone Minion",
        "actions_per_harvest": 2,
        "mob_minion": False,
        "drops": [{"item_id": "REDSTONE", "amount_per_harvest": 4.5}],
    },
    "COBBLESTONE": {
        "display_name": "Cobblestone Minion",
        "actions_per_harvest": 2,
        "mob_minion": False,
        "drops": [{"item_id": "COBBLESTONE", "amount_per_harvest": 1.0}],
    },
    "COAL": {
        "display_name": "Coal Minion",
        "actions_per_harvest": 2,
        "mob_minion": False,
        "drops": [{"item_id": "COAL", "amount_per_harvest": 1.0}],
    },
    "OBSIDIAN": {
        "display_name": "Obsidian Minion",
        "actions_per_harvest": 2,
        "mob_minion": False,
        "drops": [{"item_id": "OBSIDIAN", "amount_per_harvest": 1.0}],
    },
    "MELON": {
        "display_name": "Melon Minion",
        "actions_per_harvest": 2,
        "mob_minion": False,
        "drops": [{"item_id": "MELON", "amount_per_harvest": 5.0}],
    },
    "WHEAT": {
        "display_name": "Wheat Minion",
        "actions_per_harvest": 2,
        "mob_minion": False,
        "drops": [
            {"item_id": "WHEAT", "amount_per_harvest": 1.0},
            {"item_id": "SEEDS", "amount_per_harvest": 1.0},
        ],
    },
    "CARROT": {
        "display_name": "Carrot Minion",
        "actions_per_harvest": 2,
        "mob_minion": False,
        "drops": [{"item_id": "CARROT_ITEM", "amount_per_harvest": 3.0}],
    },
    "POTATO": {
        "display_name": "Potato Minion",
        "actions_per_harvest": 2,
        "mob_minion": False,
        "drops": [{"item_id": "POTATO_ITEM", "amount_per_harvest": 3.0}],
    },
    "PIG": {
        "display_name": "Pig Minion",
        "actions_per_harvest": 2,
        "mob_minion": True,
        "drops": [{"item_id": "PORK", "amount_per_harvest": 1.0}],
    },
    "COW": {
        "display_name": "Cow Minion",
        "actions_per_harvest": 2,
        "mob_minion": True,
        "drops": [
            {"item_id": "RAW_BEEF", "amount_per_harvest": 1.0},
            {"item_id": "LEATHER", "amount_per_harvest": 1.0},
        ],
    },
    "CHICKEN": {
        "display_name": "Chicken Minion",
        "actions_per_harvest": 2,
        "mob_minion": True,
        "drops": [
            {"item_id": "RAW_CHICKEN", "amount_per_harvest": 1.0},
            {"item_id": "FEATHER", "amount_per_harvest": 1.0},
        ],
    },
    "ENDERMAN": {
        "display_name": "Enderman Minion",
        "actions_per_harvest": 2,
        "mob_minion": True,
        "drops": [{"item_id": "ENDER_PEARL", "amount_per_harvest": 1.0}],
    },
    "BLAZE": {
        "display_name": "Blaze Minion",
        "actions_per_harvest": 2,
        "mob_minion": True,
        "drops": [{"item_id": "BLAZE_ROD", "amount_per_harvest": 1.0}],
    },
    "GHAST": {
        "display_name": "Ghast Minion",
        "actions_per_harvest": 2,
        "mob_minion": True,
        "drops": [{"item_id": "GHAST_TEAR", "amount_per_harvest": 1.0}],
    },
    "ICE": {
        "display_name": "Ice Minion",
        "actions_per_harvest": 2,
        "mob_minion": False,
        "drops": [{"item_id": "ICE", "amount_per_harvest": 1.0}],
    },
    "MITHRIL": {
        "display_name": "Mithril Minion",
        "actions_per_harvest": 2,
        "mob_minion": False,
        "drops": [{"item_id": "MITHRIL_ORE", "amount_per_harvest": 2.0}],
    },
    "HARD_STONE": {
        "display_name": "Hard Stone Minion",
        "actions_per_harvest": 2,
        "mob_minion": False,
        "drops": [{"item_id": "HARD_STONE", "amount_per_harvest": 1.0}],
    },
    "GLOWSTONE": {
        "display_name": "Glowstone Minion",
        "actions_per_harvest": 2,
        "mob_minion": False,
        "drops": [{"item_id": "GLOWSTONE_DUST", "amount_per_harvest": 3.0}],
    },
    "QUARTZ": {
        "display_name": "Quartz Minion",
        "actions_per_harvest": 2,
        "mob_minion": False,
        "drops": [{"item_id": "QUARTZ", "amount_per_harvest": 1.0}],
    },
    "SAND": {
        "display_name": "Sand Minion",
        "actions_per_harvest": 2,
        "mob_minion": False,
        "drops": [{"item_id": "SAND", "amount_per_harvest": 1.0}],
    },
    "GRAVEL": {
        "display_name": "Gravel Minion",
        "actions_per_harvest": 2,
        "mob_minion": False,
        "drops": [{"item_id": "GRAVEL", "amount_per_harvest": 1.0}],
    },
    "FISHING": {
        "display_name": "Fishing Minion",
        "actions_per_harvest": 1,
        "mob_minion": False,
        "drops": [
            {"item_id": "RAW_FISH", "amount_per_harvest": 0.50},
            {"item_id": "RAW_FISH:1", "amount_per_harvest": 0.25},
            {"item_id": "RAW_FISH:2", "amount_per_harvest": 0.04},
            {"item_id": "RAW_FISH:3", "amount_per_harvest": 0.12},
            {"item_id": "PRISMARINE_SHARD", "amount_per_harvest": 0.03},
            {"item_id": "PRISMARINE_CRYSTALS", "amount_per_harvest": 0.03},
            {"item_id": "SPONGE", "amount_per_harvest": 0.03},
        ],
    },
}

FUELS_TABLE: dict[str, dict[str, Any]] = {
    "NONE": {
        "item_id": None,
        "display_name": "No Fuel",
        "speed_bonus": 0.0,
        "output_multiplier": 1.0,
        "infinite": True,
        "duration_hours": None,
    },
    "ENCHANTED_LAVA_BUCKET": {
        "item_id": "ENCHANTED_LAVA_BUCKET",
        "display_name": "Enchanted Lava Bucket",
        "speed_bonus": 0.25,
        "output_multiplier": 1.0,
        "infinite": True,
        "duration_hours": None,
    },
    "MAGMA_BUCKET": {
        "item_id": "MAGMA_BUCKET",
        "display_name": "Magma Bucket",
        "speed_bonus": 0.30,
        "output_multiplier": 1.0,
        "infinite": True,
        "duration_hours": None,
    },
    "PLASMA_BUCKET": {
        "item_id": "PLASMA_BUCKET",
        "display_name": "Plasma Bucket",
        "speed_bonus": 0.35,
        "output_multiplier": 1.0,
        "infinite": True,
        "duration_hours": None,
    },
    "HAMSTER_WHEEL": {
        "item_id": "HAMSTER_WHEEL",
        "display_name": "Hamster Wheel",
        "speed_bonus": 0.50,
        "output_multiplier": 1.0,
        "infinite": False,
        "duration_hours": 24,
    },
    "FOUL_FLESH": {
        "item_id": "FOUL_FLESH",
        "display_name": "Foul Flesh",
        "speed_bonus": 0.90,
        "output_multiplier": 1.0,
        "infinite": False,
        "duration_hours": 5,
    },
    "CATALYST": {
        "item_id": "CATALYST",
        "display_name": "Catalyst",
        "speed_bonus": 0.0,
        "output_multiplier": 3.0,
        "infinite": False,
        "duration_hours": 3,
    },
    "HYPER_CATALYST": {
        "item_id": "HYPER_CATALYST",
        "display_name": "Hyper Catalyst",
        "speed_bonus": 0.0,
        "output_multiplier": 4.0,
        "infinite": False,
        "duration_hours": 6,
    },
}

UPGRADES_TABLE: dict[str, dict[str, Any]] = {
    "DIAMOND_SPREADING": {
        "item_id": "DIAMOND_SPREADING",
        "display_name": "Diamond Spreading",
        "type": "upgrade",
        "effect": "0.1 DIAMOND per generated item",
        "side_drop_id": "DIAMOND",
        "amount_per_item": 0.1,
    },
    "CORRUPT_SOIL": {
        "item_id": "CORRUPT_SOIL",
        "display_name": "Corrupt Soil",
        "type": "upgrade",
        "effect": "1.0 CORRUPTED_FRAGMENT + 1.0 SULPHUR_ORE per mob kill (mob minions only)",
        "mob_only": True,
        "side_drops": {"CORRUPTED_FRAGMENT": 1.0, "SULPHUR_ORE": 1.0},
    },
    "FLYCATCHER_UPGRADE": {
        "item_id": "FLYCATCHER_UPGRADE",
        "display_name": "Flycatcher",
        "type": "upgrade",
        "speed_bonus": 0.20,
    },
    "MINION_EXPANDER": {
        "item_id": "MINION_EXPANDER",
        "display_name": "Minion Expander",
        "type": "upgrade",
        "speed_bonus": 0.05,
    },
    "SUPER_COMPACTOR_3000": {
        "item_id": "SUPER_COMPACTOR_3000",
        "display_name": "Super Compactor 3000",
        "type": "upgrade",
        "effect": "Auto-compacts items into enchanted forms for Bazaar sale",
    },
    "ENCHANTED_HOPPER": {
        "item_id": "ENCHANTED_HOPPER",
        "display_name": "Enchanted Golden Hopper",
        "type": "shipping",
        "hopper_rate": 0.7,
    },
    "BUDGET_HOPPER": {
        "item_id": "BUDGET_HOPPER",
        "display_name": "Budget Hopper",
        "type": "shipping",
        "hopper_rate": 0.5,
    },
}

MINION_ALIASES: dict[str, str] = {
    "SLIME": "SLIME",
    "SHEEP": "SHEEP",
    "SNOW": "SNOW",
    "CLAY": "CLAY",
    "TARANTULA": "TARANTULA",
    "TARA": "TARANTULA",
    "SPIDER": "TARANTULA",
    "MYCELIUM": "MYCELIUM",
    "RED_SAND": "RED_SAND",
    "REDSAND": "RED_SAND",
    "INFERNO": "INFERNO",
    "MAGMA": "MAGMA_CUBE",
    "MAGMA_CUBE": "MAGMA_CUBE",
    "REVENANT": "REVENANT",
    "REV": "REVENANT",
    "VOIDLING": "VOIDLING",
    "VAMPIRE": "VAMPIRE",
    "DIAMOND": "DIAMOND",
    "IRON": "IRON",
    "GOLD": "GOLD",
    "LAPIS": "LAPIS",
    "REDSTONE": "REDSTONE",
    "COBBLESTONE": "COBBLESTONE",
    "COBBLE": "COBBLESTONE",
    "COAL": "COAL",
    "OBSIDIAN": "OBSIDIAN",
    "MELON": "MELON",
    "WHEAT": "WHEAT",
    "CARROT": "CARROT",
    "POTATO": "POTATO",
    "PIG": "PIG",
    "COW": "COW",
    "CHICKEN": "CHICKEN",
    "ENDERMAN": "ENDERMAN",
    "BLAZE": "BLAZE",
    "GHAST": "GHAST",
    "ICE": "ICE",
    "MITHRIL": "MITHRIL",
    "HARD_STONE": "HARD_STONE",
    "HARDSTONE": "HARD_STONE",
    "GLOWSTONE": "GLOWSTONE",
    "QUARTZ": "QUARTZ",
    "SAND": "SAND",
    "GRAVEL": "GRAVEL",
    "FISHING": "FISHING",
}


def strip_mc_codes(text: str) -> str:
    cleaned = RE_COLOR_CODE.sub("", text)
    cleaned = RE_PUA.sub("", cleaned)
    return RE_MULTI_SPACE.sub(" ", cleaned).strip()


def normalize_number(val: float | int) -> int | float:
    f = float(val)
    return int(f) if f.is_integer() else round(f, 6)


def parse_ingredient(token: str) -> tuple[str, int | float] | None:
    if not token or not isinstance(token, str):
        return None
    token = token.strip()
    if not token:
        return None
    if ":" in token:
        ing_id, qty_str = token.rsplit(":", 1)
        ing_id = ing_id.strip()
        try:
            qty = float(qty_str.strip())
        except ValueError:
            return None
    else:
        ing_id = token
        qty = 1.0
    if not ing_id or qty <= 0:
        return None
    return ing_id, normalize_number(qty)


def aggregate_ingredients(tokens: list[str]) -> tuple[dict[str, int | float], int | float]:
    inputs: dict[str, int | float] = {}
    coin_cost: float = 0.0
    for token in tokens:
        parsed = parse_ingredient(token)
        if not parsed:
            continue
        ing_id, qty = parsed
        if ing_id == "SKYBLOCK_COIN":
            coin_cost += float(qty)
        else:
            inputs[ing_id] = normalize_number(float(inputs.get(ing_id, 0)) + float(qty))
    return dict(sorted(inputs.items())), normalize_number(coin_cost)


def extract_recipes(item_id: str, data: dict[str, Any]) -> list[dict[str, Any]]:
    raw_recipes: list[dict[str, Any]] = []

    # Legacy single dict format: "recipe"
    legacy = data.get("recipe")
    if isinstance(legacy, dict):
        tokens = [str(legacy.get(slot, "")) for slot in CRAFTING_SLOTS]
        inputs, coin_cost = aggregate_ingredients(tokens)
        if inputs or coin_cost > 0:
            raw_recipes.append(
                {
                    "type": "crafting",
                    "inputs": inputs,
                    "coin_cost": coin_cost,
                    "output_count": 1,
                }
            )

    # New list format: "recipes"
    modern = data.get("recipes")
    if isinstance(modern, list):
        for r in modern:
            if not isinstance(r, dict):
                continue
            r_type = r.get("type")
            if r_type == "crafting":
                tokens = [str(r.get(slot, "")) for slot in CRAFTING_SLOTS]
                inputs, coin_cost = aggregate_ingredients(tokens)
                if not inputs and coin_cost <= 0:
                    continue
                out_count = normalize_number(float(r.get("count", 1)))
                entry: dict[str, Any] = {
                    "type": "crafting",
                    "inputs": inputs,
                    "coin_cost": coin_cost,
                    "output_count": out_count,
                }
                override_id = r.get("overrideOutputId")
                if override_id and override_id != item_id:
                    entry["override_output_id"] = override_id
                raw_recipes.append(entry)
            elif r_type == "forge":
                in_list = r.get("inputs", [])
                if not isinstance(in_list, list):
                    continue
                inputs, coin_cost = aggregate_ingredients([str(x) for x in in_list])
                if not inputs and coin_cost <= 0:
                    continue
                out_count = normalize_number(float(r.get("count", 1)))
                duration = int(float(r.get("duration", 0)))
                entry = {
                    "type": "forge",
                    "inputs": inputs,
                    "coin_cost": coin_cost,
                    "output_count": out_count,
                    "duration_seconds": duration,
                }
                override_id = r.get("overrideOutputId")
                if override_id and override_id != item_id:
                    entry["override_output_id"] = override_id
                raw_recipes.append(entry)

    # Deduplicate recipes within the same item
    deduped: list[dict[str, Any]] = []
    seen: set[tuple[Any, ...]] = set()
    for r in raw_recipes:
        key = (
            r["type"],
            tuple(sorted(r["inputs"].items())),
            r["coin_cost"],
            r["output_count"],
            r.get("duration_seconds", 0),
        )
        if key not in seen:
            seen.add(key)
            deduped.append(r)
    return deduped


def build_stem_index() -> dict[str, Path]:
    stem_map: dict[str, Path] = {}
    items_item_dir = OFFICIAL_ITEMS_DIR / "item"
    if not items_item_dir.exists():
        return stem_map
    for p in sorted(items_item_dir.rglob("*.json")):
        stem = p.stem.lower()
        if stem not in stem_map:
            stem_map[stem] = p
    return stem_map


def resolve_item_model_def(node: Any) -> list[str]:
    """Recursively resolve Minecraft 1.21+ item model definition JSON to model ID(s)."""
    if not isinstance(node, dict):
        return []
    raw_type = node.get("type", "")
    t = raw_type.removeprefix("minecraft:")
    if t == "model":
        model_id = node.get("model")
        return [model_id] if isinstance(model_id, str) else []
    if t == "condition":
        for branch in ("on_false", "on_true"):
            if branch in node:
                res = resolve_item_model_def(node[branch])
                if res:
                    return res
        return []
    if t == "select":
        cases = node.get("cases", [])
        if isinstance(cases, list):
            for case in cases:
                if not isinstance(case, dict):
                    continue
                when = case.get("when")
                if when == "gui" or (isinstance(when, list) and "gui" in when):
                    res = resolve_item_model_def(case.get("model"))
                    if res:
                        return res
        if "fallback" in node:
            res = resolve_item_model_def(node["fallback"])
            if res:
                return res
        if isinstance(cases, list):
            for case in cases:
                if isinstance(case, dict) and "model" in case:
                    res = resolve_item_model_def(case["model"])
                    if res:
                        return res
        return []
    if t == "range_dispatch":
        if "fallback" in node:
            res = resolve_item_model_def(node["fallback"])
            if res:
                return res
        entries = node.get("entries", [])
        if isinstance(entries, list) and entries:
            first = entries[0]
            if isinstance(first, dict) and "model" in first:
                return resolve_item_model_def(first["model"])
        return []
    if t == "composite":
        models_out: list[str] = []
        for sub in node.get("models", []):
            models_out.extend(resolve_item_model_def(sub))
        return models_out
    return []


def resolve_texture_alias(value: str, merged_textures: dict[str, str]) -> str | None:
    seen: set[str] = set()
    curr = value
    while curr.startswith("#"):
        alias = curr[1:]
        if alias in seen or alias not in merged_textures:
            return None
        seen.add(alias)
        curr = merged_textures[alias]
    return curr


def resolve_model_texture(model_id: str, model_cache: dict[str, dict[str, Any]]) -> Path | None:
    if not model_id.startswith("hypixel_skyblock:"):
        return None
    merged_textures: dict[str, str] = {}
    chain: list[dict[str, str]] = []
    visited: set[str] = set()
    curr_id: str | None = model_id

    while curr_id and curr_id.startswith("hypixel_skyblock:") and curr_id not in visited:
        visited.add(curr_id)
        if curr_id in model_cache:
            mdata = model_cache[curr_id]
        else:
            rel = curr_id.removeprefix("hypixel_skyblock:")
            mpath = OFFICIAL_MODELS_DIR / f"{rel}.json"
            if not mpath.exists():
                break
            try:
                mdata = json.loads(mpath.read_text(encoding="utf-8"))
            except (OSError, json.JSONDecodeError):
                break
            model_cache[curr_id] = mdata
        tex = mdata.get("textures")
        if isinstance(tex, dict):
            chain.append({str(k): str(v) for k, v in tex.items() if isinstance(v, str)})
        parent = mdata.get("parent")
        curr_id = parent if isinstance(parent, str) else None

    # Parent first, child overrides parent
    for tex_dict in reversed(chain):
        merged_textures.update(tex_dict)

    if not merged_textures:
        return None

    chosen_ref: str | None = None
    for preferred in ("layer0", "0"):
        if preferred in merged_textures:
            resolved = resolve_texture_alias(merged_textures[preferred], merged_textures)
            if resolved and resolved.startswith("hypixel_skyblock:"):
                chosen_ref = resolved
                break

    if not chosen_ref:
        for k, v in merged_textures.items():
            if k == "particle":
                continue
            resolved = resolve_texture_alias(v, merged_textures)
            if resolved and resolved.startswith("hypixel_skyblock:"):
                chosen_ref = resolved
                break

    if not chosen_ref and "particle" in merged_textures:
        resolved = resolve_texture_alias(merged_textures["particle"], merged_textures)
        if resolved and resolved.startswith("hypixel_skyblock:"):
            chosen_ref = resolved

    if not chosen_ref:
        return None

    tex_rel = chosen_ref.removeprefix("hypixel_skyblock:")
    tex_path = OFFICIAL_TEXTURES_DIR / f"{tex_rel}.png"
    return tex_path if tex_path.exists() else None


def load_texture_frame(png_path: Path) -> tuple[Image.Image, bool]:
    img = Image.open(png_path).convert("RGBA")
    is_animated = False

    mcmeta_path = Path(f"{png_path}.mcmeta")
    if mcmeta_path.exists():
        try:
            meta = json.loads(mcmeta_path.read_text(encoding="utf-8"))
            if isinstance(meta, dict) and "animation" in meta:
                is_animated = True
        except (OSError, json.JSONDecodeError):
            pass

    if not is_animated and img.height > img.width and img.height % img.width == 0:
        is_animated = True

    if is_animated and img.height > img.width:
        img = img.crop((0, 0, img.width, img.width))

    return img, is_animated


def export_official_icon(
    item_id: str,
    tex_paths: list[Path],
    out_dir: Path,
) -> tuple[str, bool]:
    layers: list[Image.Image] = []
    any_animated = False
    for tp in tex_paths:
        frame, anim = load_texture_frame(tp)
        layers.append(frame)
        if anim:
            any_animated = True

    base = layers[0]
    for overlay in layers[1:]:
        if overlay.size != base.size:
            target_size = (max(base.width, overlay.width), max(base.height, overlay.height))
            if base.size != target_size:
                base = base.resize(target_size, Image.Resampling.NEAREST)
            if overlay.size != target_size:
                overlay = overlay.resize(target_size, Image.Resampling.NEAREST)
        base = Image.alpha_composite(base, overlay)

    safe_name = RE_SAFE_FILENAME.sub("_", item_id) + ".png"
    out_path = out_dir / safe_name
    base.save(out_path, format="PNG")
    return f"/static/icons/{safe_name}", any_animated


def extract_skull_hash(nbttag: str) -> str | None:
    if "SkullOwner" not in nbttag:
        return None
    m = RE_SKULL_VALUE.search(nbttag)
    if not m:
        return None
    b64_val = m.group(1).strip()
    padding = (-len(b64_val)) % 4
    if padding:
        b64_val += "=" * padding
    try:
        decoded = base64.b64decode(b64_val).decode("utf-8", errors="ignore")
        payload = json.loads(decoded)
        url = payload.get("textures", {}).get("SKIN", {}).get("url", "")
        if "/texture/" in url:
            tex_hash = url.split("/texture/")[-1].strip()
            return tex_hash or None
    except Exception:
        return None
    return None


def fetch_official_items_metadata() -> tuple[dict[str, float], dict[str, bool], int]:
    print(f"Fetching official items metadata from {HYPIXEL_ITEMS_API} ...")
    resp = httpx.get(HYPIXEL_ITEMS_API, timeout=30.0)
    resp.raise_for_status()
    payload = resp.json()
    if not payload.get("success") or "items" not in payload:
        raise RuntimeError(f"Unexpected Hypixel Items API response: success={payload.get('success')}")
    items = payload["items"]
    npc_prices: dict[str, float] = {}
    glowing_map: dict[str, bool] = {}
    for it in items:
        item_id = it.get("id")
        if not item_id:
            continue
        glowing_map[item_id] = bool(it.get("glowing") is True)
        if "npc_sell_price" in it:
            npc_prices[item_id] = normalize_number(float(it["npc_sell_price"]))
    glowing_count = sum(1 for v in glowing_map.values() if v)
    print(
        f"Loaded {len(items)} official API items "
        f"({len(npc_prices)} with npc_sell_price, {glowing_count} with glowing=true)."
    )
    return npc_prices, glowing_map, len(items)


MODIFIERS_TABLE: dict[str, dict[str, Any]] = {
    "FREE_WILL": {
        "item_id": "FREE_WILL",
        "display_name": "Free Will",
        "speed_bonus": 0.10,
        "scope": "per_minion",
        "loyalty_base_pct": 50,
        "loyalty_per_tier_pct": 4,
    },
    "MITHRIL_INFUSION": {
        "item_id": "MITHRIL_INFUSION",
        "display_name": "Mithril Infusion",
        "speed_bonus": 0.10,
        "scope": "per_minion",
    },
    "POSTCARD": {
        "item_id": "POSTCARD",
        "display_name": "Postcard",
        "speed_bonus": 0.05,
        "scope": "island_shared",
    },
    "BEACON": {
        "item_id_template": "BEACON_{tier}",
        "display_name": "Beacon",
        "speed_bonus_per_tier": 0.02,
        "max_tier": 5,
        "scope": "island_shared",
    },
}


def resolve_glint_flag(
    icon_type: str,
    item_id: str,
    nbttag: str,
    glowing_map: dict[str, bool],
) -> bool:
    """Strict 3-rule enchanted glint resolution (official data first, zero guessing)."""
    # Rule A: Player heads / skulls never render enchantment glint in vanilla Minecraft.
    if icon_type == "skull":
        return False
    # Rule B: Hypixel official Items API 'glowing' field takes priority.
    if item_id in glowing_map:
        return bool(glowing_map[item_id])
    # Rule C: Fallback to NEU nbttag glint marker for items absent from official API.
    return bool("ench:" in nbttag or "enchantment_glint_override" in nbttag)


def build_minion_stats(
    generator_lore_map: dict[str, dict[int, tuple[float | None, int | None]]],
    npc_prices: dict[str, float],
    total_api_items: int,
) -> dict[str, Any]:
    missing_npc: list[str] = []

    def require_npc(item_id: str) -> float:
        if item_id not in npc_prices:
            missing_npc.append(item_id)
            return 0.0
        return npc_prices[item_id]

    minions_out: dict[str, Any] = {}
    for minion_key, cfg in CURATED_MINIONS.items():
        tier_data = generator_lore_map.get(minion_key, {})
        tier_tba: dict[str, float] = {}
        tier_storage: dict[str, int] = {}
        for tier in sorted(tier_data.keys()):
            tba, storage = tier_data[tier]
            if tba is not None:
                tier_tba[str(tier)] = normalize_number(tba)
            if storage is not None:
                tier_storage[str(tier)] = storage

        if not tier_tba:
            print(f"  [WARN] No TBA lore found in NEU for minion {minion_key}")

        calibrated_drops = []
        for d in cfg["drops"]:
            d_id = d["item_id"]
            calibrated_drops.append(
                {
                    "item_id": d_id,
                    "amount_per_harvest": d["amount_per_harvest"],
                    "npc_sell_price": require_npc(d_id),
                }
            )

        minions_out[minion_key] = {
            "display_name": cfg["display_name"],
            "actions_per_harvest": cfg["actions_per_harvest"],
            "mob_minion": cfg["mob_minion"],
            "max_tier": max(tier_data.keys()) if tier_data else None,
            "tier_tba": tier_tba,
            "tier_storage": tier_storage,
            "drops": calibrated_drops,
        }

    side_drops = {
        "DIAMOND": {
            "item_id": "DIAMOND",
            "source_upgrade": "DIAMOND_SPREADING",
            "amount_per_item": 0.1,
            "npc_sell_price": require_npc("DIAMOND"),
        },
        "CORRUPTED_FRAGMENT": {
            "item_id": "CORRUPTED_FRAGMENT",
            "source_upgrade": "CORRUPT_SOIL",
            "amount_per_kill": 1.0,
            "npc_sell_price": require_npc("CORRUPTED_FRAGMENT"),
        },
        "SULPHUR_ORE": {
            "item_id": "SULPHUR_ORE",
            "source_upgrade": "CORRUPT_SOIL",
            "amount_per_kill": 1.0,
            "npc_sell_price": require_npc("SULPHUR_ORE"),
        },
    }

    if missing_npc:
        unique_missing = sorted(set(missing_npc))
        print(f"  [WARN] Items without npc_sell_price in Hypixel API: {unique_missing}")

    return {
        "metadata": {
            "source_api": HYPIXEL_ITEMS_API,
            "calibrated_at": datetime.now(timezone.utc).isoformat(),
            "total_api_items": total_api_items,
            "total_api_items_with_npc_price": len(npc_prices),
            "note": "NPC sell prices calibrated directly from Hypixel official Items API. Missing entries indicate no NPC sell value.",
        },
        "defaults": {
            "hopper_rate": 0.7,
            "bazaar_tax_rate": 0.0125,
        },
        "side_drops": side_drops,
        "fuels": FUELS_TABLE,
        "upgrades": UPGRADES_TABLE,
        "modifiers": MODIFIERS_TABLE,
        "minion_aliases": MINION_ALIASES,
        "minions": minions_out,
    }


def main() -> None:
    OUT_DATA_DIR.mkdir(parents=True, exist_ok=True)
    OUT_ICONS_DIR.mkdir(parents=True, exist_ok=True)

    # Clear old generated icons to guarantee deterministic clean output
    for old_png in OUT_ICONS_DIR.glob("*.png"):
        old_png.unlink()

    neu_files = sorted(NEU_ITEMS_DIR.glob("*.json"))
    stem_index = build_stem_index()
    model_cache: dict[str, dict[str, Any]] = {}

    recipes_index: dict[str, Any] = {}
    icon_map: dict[str, Any] = {}
    generator_lore_map: dict[str, dict[int, tuple[float | None, int | None]]] = {}

    # Fetch official Items API metadata first so glint uses authoritative glowing flags.
    npc_prices, glowing_map, total_api_items = fetch_official_items_metadata()

    stats = {
        "total_items": 0,
        "items_with_recipes": 0,
        "crafting_recipes": 0,
        "forge_recipes": 0,
        "official_icons_1a": 0,
        "official_icons_1b": 0,
        "animated_cropped": 0,
        "skull_icons": 0,
        "vanilla_icons": 0,
        "official_missing_texture": 0,
        "glint_official": 0,
        "glint_vanilla": 0,
        "glint_skull": 0,
    }

    print(f"Processing {len(neu_files)} NEU item files ...")
    for fpath in neu_files:
        try:
            data = json.loads(fpath.read_text(encoding="utf-8"))
        except (OSError, json.JSONDecodeError) as exc:
            print(f"  [WARN] Failed to parse {fpath.name}: {exc}")
            continue

        item_id = data.get("internalname") or fpath.stem
        display_name = str(data.get("displayname", item_id))
        clean_name = strip_mc_codes(display_name)
        mc_itemid = str(data.get("itemid", "minecraft:barrier"))
        craft_text = str(data.get("crafttext", "")).strip()
        nbttag = str(data.get("nbttag", ""))

        # --- Minion generator lore extraction ---
        gm = RE_GENERATOR.match(item_id)
        if gm:
            m_key = gm.group(1)
            m_tier = int(gm.group(2))
            tba: float | None = None
            storage: int | None = None
            for line in data.get("lore", []):
                clean_line = strip_mc_codes(str(line))
                mt = RE_TBA.search(clean_line)
                if mt:
                    tba = float(mt.group(1))
                ms = RE_MAX_STORAGE.search(clean_line)
                if ms:
                    storage = int(ms.group(1).replace(",", ""))
            generator_lore_map.setdefault(m_key, {})[m_tier] = (tba, storage)

        # --- Recipes index ---
        recipes = extract_recipes(item_id, data)
        if recipes:
            stats["items_with_recipes"] += 1
            for r in recipes:
                if r["type"] == "crafting":
                    stats["crafting_recipes"] += 1
                elif r["type"] == "forge":
                    stats["forge_recipes"] += 1

        recipes_index[item_id] = {
            "display_name": display_name,
            "clean_name": clean_name,
            "itemid": mc_itemid,
            "craft_text": craft_text,
            "recipes": recipes,
        }

        # --- Icon resolution (3-layer) ---
        item_model_match = RE_ITEM_MODEL.search(nbttag)
        item_model_val = item_model_match.group(1) if item_model_match else None

        official_item_json: Path | None = None
        used_layer: str | None = None
        if item_model_val and item_model_val.startswith("hypixel_skyblock:"):
            rel = item_model_val.removeprefix("hypixel_skyblock:")
            candidate = OFFICIAL_ITEMS_DIR / f"{rel}.json"
            if candidate.exists():
                official_item_json = candidate
                used_layer = "1a"
        elif item_id.lower() in stem_index:
            official_item_json = stem_index[item_id.lower()]
            used_layer = "1b"

        icon_resolved = False
        if official_item_json is not None:
            try:
                odef = json.loads(official_item_json.read_text(encoding="utf-8"))
                model_ids = resolve_item_model_def(odef.get("model"))
                tex_paths: list[Path] = []
                for mid in model_ids:
                    tp = resolve_model_texture(mid, model_cache)
                    if tp is not None:
                        tex_paths.append(tp)
                if tex_paths:
                    web_path, is_anim = export_official_icon(item_id, tex_paths, OUT_ICONS_DIR)
                    glint = resolve_glint_flag("official", item_id, nbttag, glowing_map)
                    icon_map[item_id] = {
                        "type": "official",
                        "path": web_path,
                        "animated_cropped": is_anim,
                        "glint": glint,
                    }
                    if glint:
                        stats["glint_official"] += 1
                    if used_layer == "1a":
                        stats["official_icons_1a"] += 1
                    else:
                        stats["official_icons_1b"] += 1
                    if is_anim:
                        stats["animated_cropped"] += 1
                    icon_resolved = True
                else:
                    stats["official_missing_texture"] += 1
            except (OSError, json.JSONDecodeError) as exc:
                print(f"  [WARN] Failed to resolve official icon for {item_id}: {exc}")

        if not icon_resolved:
            skull_hash = extract_skull_hash(nbttag)
            if skull_hash:
                glint = resolve_glint_flag("skull", item_id, nbttag, glowing_map)
                icon_map[item_id] = {
                    "type": "skull",
                    "hash": skull_hash,
                    "glint": glint,
                }
                if glint:
                    stats["glint_skull"] += 1
                stats["skull_icons"] += 1
            else:
                if item_model_val and item_model_val.startswith("minecraft:"):
                    vanilla_id = item_model_val.removeprefix("minecraft:")
                else:
                    vanilla_id = mc_itemid.removeprefix("minecraft:")
                glint = resolve_glint_flag("vanilla", item_id, nbttag, glowing_map)
                icon_map[item_id] = {
                    "type": "vanilla",
                    "vanilla_id": vanilla_id,
                    "glint": glint,
                }
                if glint:
                    stats["glint_vanilla"] += 1
                stats["vanilla_icons"] += 1

        stats["total_items"] += 1

    # --- Write recipes_index.json & icon_map.json ---
    recipes_path = OUT_DATA_DIR / "recipes_index.json"
    icon_map_path = OUT_DATA_DIR / "icon_map.json"
    recipes_path.write_text(json.dumps(recipes_index, ensure_ascii=False, separators=(",", ":")), encoding="utf-8")
    icon_map_path.write_text(json.dumps(icon_map, ensure_ascii=False, separators=(",", ":")), encoding="utf-8")

    # --- Build & write minion_stats.json (live API calibrated) ---
    minion_stats = build_minion_stats(generator_lore_map, npc_prices, total_api_items)
    minion_stats_path = OUT_DATA_DIR / "minion_stats.json"
    minion_stats_path.write_text(json.dumps(minion_stats, ensure_ascii=False, indent=2), encoding="utf-8")

    total_glint = stats["glint_official"] + stats["glint_vanilla"] + stats["glint_skull"]
    print("\n=== Phase 1 / 4.5 Build Summary ===")
    print(f"Total indexed items         : {stats['total_items']}")
    print(f"Items with craftable recipes: {stats['items_with_recipes']}")
    print(f"  - crafting recipes        : {stats['crafting_recipes']}")
    print(f"  - forge recipes           : {stats['forge_recipes']}")
    print(
        f"Official pack icons         : {stats['official_icons_1a'] + stats['official_icons_1b']} "
        f"(ItemModel={stats['official_icons_1a']}, stem_fallback={stats['official_icons_1b']})"
    )
    print(f"  - animated cropped PNGs   : {stats['animated_cropped']}")
    print(f"  - unresolved official ref : {stats['official_missing_texture']}")
    print(f"Custom skull hashes         : {stats['skull_icons']}")
    print(f"Vanilla fallback items      : {stats['vanilla_icons']}")
    print(
        f"Enchanted glint=true items  : {total_glint} "
        f"(official={stats['glint_official']}, vanilla={stats['glint_vanilla']}, skull={stats['glint_skull']})"
    )
    print(f"Minions in minion_stats.json: {len(minion_stats['minions'])}")
    print(f"recipes_index.json size     : {recipes_path.stat().st_size / 1024:.1f} KB")
    print(f"icon_map.json size          : {icon_map_path.stat().st_size / 1024:.1f} KB")
    print(f"minion_stats.json size      : {minion_stats_path.stat().st_size / 1024:.1f} KB")

    print("\n--- Glint Sample Check ---")
    for sample_id in (
        "ENCHANTED_COBBLESTONE",
        "ENCHANTED_REDSTONE",
        "ENCHANTED_SLIME_BALL",
        "COBBLESTONE",
        "SUPER_COMPACTOR_3000",
        "HYPERION",
        "SLIME_GENERATOR_11",
        "MITHRIL_INFUSION",
        "FREE_WILL",
        "POSTCARD",
        "BEACON_5",
    ):
        entry = icon_map.get(sample_id, {})
        print(f"  {sample_id:24s}: type={entry.get('type')!r:10s} glint={entry.get('glint')!r}")


if __name__ == "__main__":
    main()
