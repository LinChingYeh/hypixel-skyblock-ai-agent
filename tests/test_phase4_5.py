"""Phase 4.5 verification: glint accuracy, vanilla proxy security, advanced minion optimizer & live chat."""

from __future__ import annotations

import asyncio
import json
import socket
import subprocess
import sys
import time
from pathlib import Path

import httpx

ROOT_DIR = Path(__file__).resolve().parent.parent
if str(ROOT_DIR) not in sys.path:
    sys.path.insert(0, str(ROOT_DIR))

from backend.cache import market_cache
from backend.tools.icon_tools import fetch_official_icon
from backend.tools.minion_tools import calc_minion_profit

BASE_URL = "http://127.0.0.1:8000"
PNG_SIG = b"\x89PNG\r\n\x1a\n"


def _port_open(host: str, port: int) -> bool:
    with socket.socket(socket.AF_INET, socket.SOCK_STREAM) as s:
        s.settimeout(0.5)
        return s.connect_ex((host, port)) == 0


async def main() -> None:
    print("=== Phase 4.5 Verification ===")

    # 1. Glint accuracy checks (against rebuilt icon_map.json)
    print("\n--- 1. Enchanted Glint Rules Check ---")
    expect_true = [
        "ENCHANTED_COBBLESTONE",
        "ENCHANTED_REDSTONE",
        "ENCHANTED_SLIME_BALL",
        "SUPER_COMPACTOR_3000",
        "FREE_WILL",
        "BEACON_5",
    ]
    expect_false = [
        "COBBLESTONE",
        "HYPERION",
        "POSTCARD",
        "SLIME_GENERATOR_11",
        "MITHRIL_INFUSION",
    ]
    for iid in expect_true:
        ic = fetch_official_icon(iid)
        print(f"  {iid:24s} -> type={ic['source_type']:8s} glint={ic['glint']} url={ic['url']}")
        assert ic["glint"] is True, f"Expected glint=True for {iid}, got {ic}"
    for iid in expect_false:
        ic = fetch_official_icon(iid)
        print(f"  {iid:24s} -> type={ic['source_type']:8s} glint={ic['glint']} url={ic['url']}")
        assert ic["glint"] is False, f"Expected glint=False for {iid}, got {ic}"

    # 2. Live cache + calc_minion_profit 4 scenarios
    print("\n--- 2. Advanced calc_minion_profit Scenarios ---")
    refresh = await market_cache.refresh_all()
    assert refresh["bazaar_ok"] and refresh["ah_ok"]

    # 2A. All modifiers enabled
    s1 = calc_minion_profit(
        "SLIME", 11,
        fuel="ENCHANTED_LAVA_BUCKET",
        upgrades=["CORRUPT_SOIL", "DIAMOND_SPREADING"],
        hopper_rate=0.7,
        free_will=True,
        mithril_infusion=True,
        postcard=True,
        beacon_tier=5,
    )
    assert s1["success"] is True
    bs1 = s1["best_setup"]
    print("2A (All Modifiers):", json.dumps({
        "effective_tba": bs1["effective_tba_seconds"],
        "fuel_speed_pct": bs1["fuel_speed_bonus_pct"],
        "modifier_speed_pct": bs1["modifier_speed_bonus_pct"],
        "total_speed_pct": bs1["total_speed_bonus_pct"],
        "free_will_risk": bs1["free_will_risk"],
        "setup_cost": bs1["setup_cost"],
        "island_shared_costs": bs1["island_shared_costs"],
        "best_net_daily": bs1["best_net_daily"],
        "payback_days": bs1["payback_days"],
    }, ensure_ascii=False, indent=2))
    assert bs1["modifier_speed_bonus_pct"] == 35.0
    assert bs1["free_will_risk"]["loyalty_chance_pct"] == 90
    assert bs1["free_will_risk"]["leave_risk_pct"] == 10
    assert bs1["setup_cost"] > 0 and bs1["payback_days"] is not None
    shared_ids = {x["item_id"] for x in bs1["island_shared_costs"]}
    assert shared_ids == {"POSTCARD", "BEACON_5"}

    # 2B. Budget mode 3M
    s2 = calc_minion_profit("SLIME", 11, hopper_rate=0.7, max_budget=3_000_000)
    assert s2["success"] is True
    bs2 = s2["best_setup"]
    print("2B (max_budget=3M):", json.dumps({
        "mode": s2["mode"],
        "fuel": bs2["fuel"],
        "upgrades": bs2["upgrades"],
        "setup_cost": bs2["setup_cost"],
        "best_net_daily": bs2["best_net_daily"],
        "payback_days": bs2["payback_days"],
        "budget_analysis": s2["budget_analysis"],
        "fastest_payback_setup": s2.get("fastest_payback_setup"),
    }, ensure_ascii=False, indent=2))
    assert bs2["setup_cost"] <= 3_000_000
    assert bs2["payback_days"] is not None
    assert "budget_analysis" in s2

    # 2C. Tiny budget 10,000 -> graceful threshold message
    s3 = calc_minion_profit("SLIME", 11, hopper_rate=0.7, max_budget=10_000)
    print("2C (max_budget=10k):", json.dumps({
        "success": s3["success"],
        "budget_exceeded": s3.get("budget_exceeded"),
        "min_required_budget": s3.get("min_required_budget"),
        "error": s3.get("error"),
    }, ensure_ascii=False, indent=2))
    assert s3["success"] is False and s3.get("budget_exceeded") is True
    assert s3["min_required_budget"] > 10_000

    # 2D. Invalid modifier boundaries
    for bad_label, kw in [
        ("beacon_6", {"beacon_tier": 6}),
        ("beacon_neg", {"beacon_tier": -1}),
        ("extra_neg", {"extra_speed_bonus": -0.2}),
        ("budget_neg", {"max_budget": -100}),
    ]:
        sb = calc_minion_profit("SLIME", 11, **kw)
        assert sb["success"] is False, f"Expected failure for {bad_label}, got {sb}"
    print("2D (Invalid modifier boundaries): ALL PASSED")

    # 3. Boot Uvicorn -> test vanilla icon proxy + live Groq API chat
    print("\n--- 3. Vanilla Icon Proxy & Live Chat Test ---")
    log_file = ROOT_DIR / "tests" / "_p45_uvicorn.log"
    log_fp = log_file.open("w", encoding="utf-8", errors="replace")
    proc = subprocess.Popen(
        [sys.executable, "-m", "uvicorn", "backend.main:app", "--host", "127.0.0.1", "--port", "8000"],
        cwd=str(ROOT_DIR),
        stdout=log_fp,
        stderr=subprocess.STDOUT,
    )
    try:
        async with httpx.AsyncClient(timeout=httpx.Timeout(120.0)) as client:
            deadline = time.time() + 75
            ready = False
            while time.time() < deadline:
                try:
                    r = await client.get(f"{BASE_URL}/api/status")
                    if r.status_code == 200 and r.json().get("status") == "ready":
                        ready = True
                        break
                except httpx.HTTPError:
                    pass
                await asyncio.sleep(1.5)
            assert ready, "Server did not become ready within 75s"

            # Vanilla proxy valid PNG
            vp = await client.get(f"{BASE_URL}/api/icon/vanilla/cobblestone")
            print(f"GET /api/icon/vanilla/cobblestone -> {vp.status_code} ({vp.headers.get('content-type')}, {len(vp.content)} bytes)")
            assert vp.status_code == 200 and "image/png" in (vp.headers.get("content-type") or "")
            assert vp.content[:8] == PNG_SIG

            # Vanilla proxy security / traversal checks
            for bad_path in ("/api/icon/vanilla/..%2Fetc", "/api/icon/vanilla/bad-name!", "/api/icon/vanilla/UPPER"):
                vr = await client.get(f"{BASE_URL}{bad_path}")
                print(f"GET {bad_path} -> {vr.status_code}")
                assert vr.status_code in (400, 404), f"Expected 400/404 for {bad_path}, got {vr.status_code}"

            # Live Groq API test: 3M budget + Free Will risk
            prompt = "我有 11 階史萊姆苦工，單隻配件預算 300 萬內怎麼配最賺？如果我想幫它用 Free Will 會有什麼效果和風險？"
            cr = await client.post(f"{BASE_URL}/api/chat", json={"message": prompt, "history": []})
            assert cr.status_code == 200
            cd = cr.json()
            print("Tool traces:", json.dumps(cd["tool_traces"], ensure_ascii=False, indent=2))
            print("Reply:\n" + cd["reply"])
            called_minion = any(
                t["tool_name"] == "calc_minion_profit"
                and t["arguments"].get("minion_type") == "SLIME"
                and t["arguments"].get("tier") == 11
                and t["arguments"].get("max_budget") == 3_000_000
                for t in cd["tool_traces"]
            )
            assert called_minion, f"Expected calc_minion_profit(SLIME, 11, max_budget=3000000), got {cd['tool_traces']}"
            assert "90%" in cd["reply"], "Reply must quote 90% Free Will loyalty chance for Tier 11"
            assert any(k in cd["reply"] for k in ("離開", "Jerry", "Postcard", "明信片")), \
                "Reply must warn about permanent leaving / Postcard risk"

        print("\n=== ALL PHASE 4.5 ASSERTIONS PASSED ===")
    finally:
        proc.terminate()
        try:
            proc.wait(timeout=8)
        except subprocess.TimeoutExpired:
            proc.kill()
            proc.wait(timeout=5)
        log_fp.close()
        if log_file.exists():
            try:
                log_file.unlink()
            except OSError:
                pass
        time.sleep(0.5)
        still_open = _port_open("127.0.0.1", 8000)
        print(f"[Cleanup] Port 8000 open={still_open}")
        assert not still_open, "Port 8000 still open!"


if __name__ == "__main__":
    asyncio.run(main())
