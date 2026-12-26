"""FastAPI backend server for Hypixel SkyBlock Economy & Minion AI Advisor.

Features:
  - Non-blocking initial cache warmup on startup.
  - Independent background refresh loops: Bazaar (60s) and Auctions (90s).
  - Same-origin static serving for icons (/static/icons) and frontend dashboard (/).
  - Endpoints: GET /api/status, POST /api/chat, GET /api/item/{item_id}.
"""

from __future__ import annotations

import asyncio
import gc
import logging
import os
import re
import threading
from contextlib import asynccontextmanager
from datetime import datetime, timezone
from pathlib import Path
from typing import Any

import httpx
import uvicorn
from fastapi import FastAPI, HTTPException, Request
from fastapi.middleware.cors import CORSMiddleware
from fastapi.responses import FileResponse, Response
from fastapi.staticfiles import StaticFiles
from pydantic import BaseModel, Field

from backend.agent import _get_model_name, run_agent_async
from backend.cache import market_cache
from backend.tools.market_tools import _load_recipes_index, get_bazaar_price

logging.basicConfig(
    level=logging.INFO,
    format="%(asctime)s [%(levelname)s] %(name)s: %(message)s",
)
logger = logging.getLogger("skyblock_api")

ROOT_DIR = Path(__file__).resolve().parent.parent
ICONS_DIR = ROOT_DIR / "backend" / "static" / "icons"
VANILLA_CACHE_DIR = ICONS_DIR / "vanilla_cache"
FRONTEND_DIR = ROOT_DIR / "frontend"

BAZAAR_REFRESH_INTERVAL_S = 60
AUCTIONS_REFRESH_INTERVAL_S = 90

_RE_VANILLA_ID = re.compile(r"^[a-z0-9_]+$")
_PNG_SIGNATURE = b"\x89PNG\r\n\x1a\n"
_vanilla_icon_mem_cache: dict[str, bytes] = {}
LOCALHOST_CLIENTS = frozenset({"127.0.0.1", "::1", "localhost", "::ffff:127.0.0.1"})


def _age_seconds(iso_ts: str | None) -> int | None:
    if not iso_ts:
        return None
    try:
        dt = datetime.fromisoformat(iso_ts)
        if dt.tzinfo is None:
            dt = dt.replace(tzinfo=timezone.utc)
        return max(0, int((datetime.now(timezone.utc) - dt).total_seconds()))
    except ValueError:
        return None


def _build_status_payload() -> dict[str, Any]:
    raw = market_cache.get_status()
    model_full = _get_model_name()
    model_display = model_full.split(":", 1)[-1] if ":" in model_full else model_full
    bazaar_ready = raw["bazaar_items"] > 0
    ah_ready = raw["ah_valid_bin_items"] > 0
    overall = "ready" if (bazaar_ready and ah_ready) else "warming_up"

    return {
        "status": overall,
        "bazaar_ready": bazaar_ready,
        "ah_ready": ah_ready,
        "bazaar_items": raw["bazaar_items"],
        "ah_valid_bin_items": raw["ah_valid_bin_items"],
        "bazaar_last_updated": raw["bazaar_last_updated"],
        "ah_last_updated": raw["ah_last_updated"],
        "bazaar_age_seconds": _age_seconds(raw["bazaar_last_updated"]),
        "ah_age_seconds": _age_seconds(raw["ah_last_updated"]),
        "bazaar_last_duration_s": raw["bazaar_last_duration_s"],
        "ah_last_duration_s": raw["ah_last_duration_s"],
        "bazaar_refresh_interval_s": BAZAAR_REFRESH_INTERVAL_S,
        "ah_refresh_interval_s": AUCTIONS_REFRESH_INTERVAL_S,
        "ah_stats": raw["ah_stats"],
        "is_refreshing": raw["is_refreshing"],
        "last_error": raw["last_error"],
        "model": model_full,
        "model_display": model_display,
    }


async def _bazaar_refresh_loop() -> None:
    while True:
        await asyncio.sleep(BAZAAR_REFRESH_INTERVAL_S)
        try:
            ok = await market_cache.refresh_bazaar()
            if ok:
                logger.info(
                    "[Cache] Bazaar refreshed: %d items (%.2fs)",
                    len(market_cache._bazaar),
                    market_cache.bazaar_last_duration_s or 0.0,
                )
            else:
                logger.warning("[Cache] Bazaar refresh failed; keeping previous snapshot.")
        except asyncio.CancelledError:
            raise
        except Exception as exc:
            logger.warning("[Cache] Unexpected error in Bazaar loop: %s", exc)


async def _auctions_refresh_loop() -> None:
    while True:
        await asyncio.sleep(AUCTIONS_REFRESH_INTERVAL_S)
        try:
            ok = await market_cache.refresh_auctions()
            if ok:
                logger.info(
                    "[Cache] Auctions refreshed: %d valid BIN items (%.2fs)",
                    len(market_cache._ah_lbin),
                    market_cache.ah_last_duration_s or 0.0,
                )
            else:
                logger.warning("[Cache] Auctions refresh failed; keeping previous snapshot.")
        except asyncio.CancelledError:
            raise
        except Exception as exc:
            logger.warning("[Cache] Unexpected error in Auctions loop: %s", exc)


async def _initial_warmup() -> None:
    logger.info("[Startup] Starting initial Hypixel market cache warmup...")
    try:
        res = await market_cache.refresh_all()
        st = res.get("status", {})
        logger.info(
            "[Startup] Warmup finished in %.2fs | bazaar_ok=%s (%d) | ah_ok=%s (%d)",
            res.get("total_duration_s", 0.0),
            res.get("bazaar_ok"),
            st.get("bazaar_items", 0),
            res.get("ah_ok"),
            st.get("ah_valid_bin_items", 0),
        )
    except asyncio.CancelledError:
        raise
    except Exception as exc:
        logger.warning("[Startup] Initial warmup encountered error: %s", exc)


@asynccontextmanager
async def lifespan(_app: FastAPI):
    logger.info("[Startup] Initializing SkyBlock AI Advisor backend...")
    # Preload static recipe index once in background thread
    await asyncio.to_thread(_load_recipes_index)

    warmup_task = asyncio.create_task(_initial_warmup())
    bz_task = asyncio.create_task(_bazaar_refresh_loop())
    ah_task = asyncio.create_task(_auctions_refresh_loop())

    try:
        yield
    finally:
        logger.info("[Shutdown] Cancelling background cache tasks...")
        for t in (warmup_task, bz_task, ah_task):
            t.cancel()
        await asyncio.gather(warmup_task, bz_task, ah_task, return_exceptions=True)
        logger.info("[Shutdown] Clean shutdown complete.")


app = FastAPI(
    title="Hypixel SkyBlock Economy & Minion AI Advisor",
    version="1.0.0",
    lifespan=lifespan,
)

app.add_middleware(
    CORSMiddleware,
    allow_origins=["*"],
    allow_credentials=True,
    allow_methods=["*"],
    allow_headers=["*"],
)

app.mount("/static/icons", StaticFiles(directory=str(ICONS_DIR)), name="icons")


class ChatRequest(BaseModel):
    message: str = Field(..., min_length=1, max_length=2000)
    history: list[dict[str, str]] = Field(default_factory=list)


@app.get("/")
async def serve_index() -> FileResponse:
    return FileResponse(str(FRONTEND_DIR / "index.html"))


@app.get("/style.css")
async def serve_css() -> FileResponse:
    return FileResponse(str(FRONTEND_DIR / "style.css"), media_type="text/css")


@app.get("/app.js")
async def serve_js() -> FileResponse:
    return FileResponse(str(FRONTEND_DIR / "app.js"), media_type="application/javascript")


@app.get("/api/status")
async def api_status() -> dict[str, Any]:
    return _build_status_payload()


async def _delayed_graceful_shutdown() -> None:
    """Trigger graceful Uvicorn shutdown after flushing HTTP 200 response."""
    await asyncio.sleep(0.4)
    logger.info("[Shutdown] Local shutdown requested via POST /api/shutdown.")

    # Safety watchdog ensures process terminates cleanly even if a socket hangs.
    watchdog = threading.Timer(4.0, os._exit, args=(0,))
    watchdog.daemon = True
    watchdog.start()

    triggered = False
    for obj in gc.get_objects():
        if isinstance(obj, uvicorn.Server):
            obj.should_exit = True
            triggered = True

    if not triggered:
        logger.info("[Shutdown] No uvicorn.Server instance found; exiting directly with code 0.")
        os._exit(0)


@app.post("/api/shutdown")
async def api_shutdown(request: Request) -> dict[str, str]:
    client_host = (request.client.host if request.client else "").strip().lower()
    if client_host not in LOCALHOST_CLIENTS:
        logger.warning("[Shutdown] Rejected non-localhost shutdown request from %s", client_host or "unknown")
        raise HTTPException(
            status_code=403,
            detail="Shutdown endpoint is restricted to localhost.",
        )
    asyncio.create_task(_delayed_graceful_shutdown())
    return {
        "status": "shutting_down",
        "message": "Server is shutting down.",
    }


@app.get("/api/icon/vanilla/{vanilla_id}")
async def api_vanilla_icon(vanilla_id: str) -> Response:
    """Same-origin cached proxy for vanilla Minecraft PNG textures (enables CSS mask-image glint)."""
    if not _RE_VANILLA_ID.fullmatch(vanilla_id):
        raise HTTPException(status_code=400, detail="Invalid vanilla_id")

    cached = _vanilla_icon_mem_cache.get(vanilla_id)
    if cached is not None:
        return Response(
            content=cached,
            media_type="image/png",
            headers={"Cache-Control": "public, max-age=86400"},
        )

    VANILLA_CACHE_DIR.mkdir(parents=True, exist_ok=True)
    disk_path = VANILLA_CACHE_DIR / f"{vanilla_id}.png"
    if disk_path.exists():
        data = disk_path.read_bytes()
        if data[:8] == _PNG_SIGNATURE:
            _vanilla_icon_mem_cache[vanilla_id] = data
            return Response(
                content=data,
                media_type="image/png",
                headers={"Cache-Control": "public, max-age=86400"},
            )

    upstream_urls = [
        f"https://mc.nerothe.com/img/1.21.4/minecraft_{vanilla_id}.png",
        f"https://raw.githubusercontent.com/PrismarineJS/minecraft-assets/master/data/1.21.4/items/{vanilla_id}.png",
        f"https://raw.githubusercontent.com/PrismarineJS/minecraft-assets/master/data/1.21.4/blocks/{vanilla_id}.png",
    ]
    async with httpx.AsyncClient(timeout=10.0, follow_redirects=True) as client:
        for url in upstream_urls:
            try:
                resp = await client.get(url)
                if resp.status_code == 200 and resp.content[:8] == _PNG_SIGNATURE:
                    _vanilla_icon_mem_cache[vanilla_id] = resp.content
                    disk_path.write_bytes(resp.content)
                    return Response(
                        content=resp.content,
                        media_type="image/png",
                        headers={"Cache-Control": "public, max-age=86400"},
                    )
            except httpx.HTTPError:
                continue

    raise HTTPException(status_code=404, detail=f"Vanilla icon '{vanilla_id}' not found")


@app.get("/api/item/{item_id}")
async def api_item(item_id: str) -> dict[str, Any]:
    norm_id = item_id.strip().upper()
    if not norm_id:
        raise HTTPException(status_code=400, detail="item_id must not be empty")

    data = get_bazaar_price(norm_id)
    recipes = _load_recipes_index()
    meta = recipes.get(norm_id)
    if meta:
        data["has_recipe"] = bool(meta.get("recipes"))
        data["recipe_count"] = len(meta.get("recipes") or [])
        data["craft_text"] = meta.get("craft_text", "")
    else:
        data["has_recipe"] = False
        data["recipe_count"] = 0
        data["craft_text"] = ""
    return data


@app.post("/api/chat")
async def api_chat(req: ChatRequest) -> dict[str, Any]:
    msg = req.message.strip()
    if not msg:
        raise HTTPException(status_code=400, detail="Message must not be empty")

    status_now = _build_status_payload()
    if status_now["bazaar_items"] == 0:
        return {
            "reply": (
                "目前系統正在進行**初次市場快取暖機**（抓取 Hypixel 官方 Bazaar 與 AH 數據中），"
                "請稍候約 15–20 秒待右上角亮起綠燈後再試一次！"
            ),
            "featured_items": [],
            "tool_traces": [],
            "model": status_now["model"],
            "turns_used": 0,
            "warming_up": True,
            "cache_status": status_now,
        }

    try:
        agent_res = await run_agent_async(msg, req.history)
        return {
            "reply": agent_res["reply"],
            "featured_items": agent_res["featured_items"],
            "tool_traces": agent_res["tool_traces"],
            "model": agent_res["model"],
            "turns_used": agent_res["turns_used"],
            "token_usage": agent_res.get("token_usage"),
            "warming_up": False,
            "cache_status": _build_status_payload(),
        }
    except Exception as exc:
        logger.error("[Chat] Agent execution error: %s", exc)
        return {
            "reply": f"處理您的請求時發生錯誤，請稍後再試。（{exc}）",
            "featured_items": [],
            "tool_traces": [],
            "model": status_now["model"],
            "turns_used": 0,
            "warming_up": False,
            "error": str(exc),
            "cache_status": _build_status_payload(),
        }
