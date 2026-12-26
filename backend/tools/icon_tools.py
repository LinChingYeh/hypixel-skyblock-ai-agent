"""Three-tier item icon resolver backed by preprocessed icon_map.json.

Fallback tiers:
  1. official : Preprocessed Hypixel SkyBlock official resource pack PNG (/static/icons/*.png)
  2. skull    : Custom player-head 3D render via mc-heads.net (backup: nmsr.nickac.dev)
  3. vanilla  : Same-origin cached proxy (/api/icon/vanilla/{id}) so CSS mask-image glint works
                without CORS issues (external CDNs retained as frontend onerror fallbacks).
"""

from __future__ import annotations

import json
from pathlib import Path
from typing import Any

ICON_MAP_PATH = Path(__file__).resolve().parent.parent / "data" / "icon_map.json"
PLACEHOLDER_URL = "/static/icons/default_placeholder.svg"

_icon_map_cache: dict[str, dict[str, Any]] | None = None


def _load_icon_map() -> dict[str, dict[str, Any]]:
    global _icon_map_cache
    if _icon_map_cache is None:
        _icon_map_cache = json.loads(ICON_MAP_PATH.read_text(encoding="utf-8"))
    return _icon_map_cache


def fetch_official_icon(item_id: str) -> dict[str, Any]:
    """Resolve an item's icon URL with 3-tier fallback metadata and authoritative glint flag."""
    norm_id = str(item_id or "").strip().upper()
    icon_map = _load_icon_map()
    entry = icon_map.get(norm_id)

    if not entry:
        return {
            "item_id": norm_id,
            "url": PLACEHOLDER_URL,
            "source_type": "placeholder",
            "glint": False,
            "placeholder_url": PLACEHOLDER_URL,
            "found": False,
        }

    icon_type = entry.get("type")
    glint = bool(entry.get("glint", False))

    if icon_type == "official":
        return {
            "item_id": norm_id,
            "url": entry["path"],
            "source_type": "official",
            "glint": glint,
            "animated_cropped": bool(entry.get("animated_cropped", False)),
            "fallback_url": PLACEHOLDER_URL,
            "placeholder_url": PLACEHOLDER_URL,
            "found": True,
        }

    if icon_type == "skull":
        tex_hash = entry["hash"]
        return {
            "item_id": norm_id,
            "url": f"https://mc-heads.net/head/{tex_hash}/64",
            "source_type": "skull",
            # Rule A: skulls never render enchantment glint in Minecraft.
            "glint": False,
            "texture_hash": tex_hash,
            "fallback_url": f"https://nmsr.nickac.dev/head/{tex_hash}",
            "placeholder_url": PLACEHOLDER_URL,
            "found": True,
        }

    if icon_type == "vanilla":
        vanilla_id = entry["vanilla_id"]
        return {
            "item_id": norm_id,
            "url": f"/api/icon/vanilla/{vanilla_id}",
            "source_type": "vanilla",
            "glint": glint,
            "vanilla_id": vanilla_id,
            "fallback_url": f"https://mc.nerothe.com/img/1.21.4/minecraft_{vanilla_id}.png",
            "fallback_url_2": (
                "https://raw.githubusercontent.com/PrismarineJS/minecraft-assets/"
                f"master/data/1.21.4/items/{vanilla_id}.png"
            ),
            "placeholder_url": PLACEHOLDER_URL,
            "found": True,
        }

    return {
        "item_id": norm_id,
        "url": PLACEHOLDER_URL,
        "source_type": "placeholder",
        "glint": False,
        "placeholder_url": PLACEHOLDER_URL,
        "found": False,
    }
