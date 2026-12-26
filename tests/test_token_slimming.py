"""Verification for token slimming (413 prevention), 413/429 sanitizer, multi-turn chain & UI polish."""

from __future__ import annotations

import asyncio
import json
import re
import socket
import subprocess
import sys
import time
from pathlib import Path

import httpx

ROOT_DIR = Path(__file__).resolve().parent.parent
if str(ROOT_DIR) not in sys.path:
    sys.path.insert(0, str(ROOT_DIR))

from backend.agent import (
    SYSTEM_PROMPT,
    TOOL_SCHEMAS,
    _compact_tool_result_for_llm,
    _format_llm_error,
    _strip_icon_noise,
)
from backend.cache import market_cache
from backend.tools.minion_tools import calc_minion_profit
from tests.test_qa_suite import _check_balanced_js

BASE_URL = "http://127.0.0.1:8000"
BASELINE_PROMPT_CHARS = 2123
BASELINE_SCHEMA_CHARS = 4033


def _port_open(host: str, port: int) -> bool:
    with socket.socket(socket.AF_INET, socket.SOCK_STREAM) as s:
        s.settimeout(0.5)
        return s.connect_ex((host, port)) == 0


async def main() -> None:
    print("=== Token Slimming & 413-Prevention Verification ===")

    # 1. Measure compression ratios (live cache)
    refresh = await market_cache.refresh_all()
    assert refresh["bazaar_ok"] and refresh["ah_ok"]

    raw_minion = calc_minion_profit("SLIME", 11, hopper_rate=0.7, max_budget=3_000_000)
    old_minion_str = json.dumps(_strip_icon_noise(raw_minion), ensure_ascii=False)
    new_minion_str = json.dumps(
        _compact_tool_result_for_llm("calc_minion_profit", raw_minion),
        ensure_ascii=False,
        separators=(",", ":"),
    )
    new_prompt_chars = len(SYSTEM_PROMPT)
    new_schema_chars = len(json.dumps(TOOL_SCHEMAS, ensure_ascii=False, separators=(",", ":")))

    print("\n--- 1. Size Comparison (Before vs After) ---")
    print(f"SYSTEM_PROMPT chars       : {BASELINE_PROMPT_CHARS} -> {new_prompt_chars} ({(new_prompt_chars - BASELINE_PROMPT_CHARS) / BASELINE_PROMPT_CHARS * 100:+.1f}%)")
    print(f"TOOL_SCHEMAS chars        : {BASELINE_SCHEMA_CHARS} -> {new_schema_chars} ({(new_schema_chars - BASELINE_SCHEMA_CHARS) / BASELINE_SCHEMA_CHARS * 100:+.1f}%)")
    print(f"calc_minion_profit (3M)   : {len(old_minion_str)} -> {len(new_minion_str)} ({(len(new_minion_str) - len(old_minion_str)) / len(old_minion_str) * 100:+.1f}%)")
    assert len(new_minion_str) < len(old_minion_str) * 0.65, "Expected >=35% compaction on calc_minion_profit"

    # 2. Verify 413/429 sanitizer hides org_... IDs
    err_413 = _format_llm_error(Exception("Error code: 413 - org_01abcXYZ123 Request too large for model ... Limit 8000, Requested 8310"))
    err_429 = _format_llm_error(Exception("Error code: 429 - org_99secret rate limit exceeded"))
    assert "org_" not in err_413 and "413" in err_413 and "清除對話" in err_413
    assert "org_" not in err_429 and "429" in err_429
    print("Error sanitizer (413/429 org scrubbing): PASSED")

    # 3. Static frontend checks (quick buttons, clear-btn, BUDGET EXCEEDED badge)
    html = (ROOT_DIR / "frontend" / "index.html").read_text(encoding="utf-8")
    js = (ROOT_DIR / "frontend" / "app.js").read_text(encoding="utf-8")
    css = (ROOT_DIR / "frontend" / "style.css").read_text(encoding="utf-8")
    _check_balanced_js(js)
    for expected in ("Super Compactor 3000", "Hyperion", "T11 Slime Minion", "Budget Hopper", "Free Will"):
        assert expected in html, f"Missing updated term in index.html: {expected}"
    for old_term in ("超級壓縮機 3000 套利", "海神 AH 合成分析", "11 階史萊姆苦工配裝"):
        assert old_term not in html, f"Old quick button term still present: {old_term}"
    assert "BUDGET EXCEEDED" in js and "budget_exceeded" in js and "chatHistory = [];" in js
    assert ".mini-badge.warn" in css
    print("Frontend wording, clear-chat & BUDGET EXCEEDED badge checks: PASSED")

    # 4. Boot real Uvicorn -> standalone 3M+FreeWill AND un-cleared 4-question chain
    print("\n--- 2. Live API Tests (Standalone + Continuous 4-Question Chain) ---")
    log_file = ROOT_DIR / "tests" / "_slim_uvicorn.log"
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
            assert ready, "Server failed to warm up"

            # 4A. Standalone 3M Budget + Free Will
            q_fw = "我有 T11 Slime Minion，單隻配件預算 300 萬內怎麼配最賺？如果我想幫它用 Free Will 會有什麼效果和風險？"
            r_fw = await client.post(f"{BASE_URL}/api/chat", json={"message": q_fw, "history": []})
            assert r_fw.status_code == 200
            d_fw = r_fw.json()
            print(f"[Standalone FreeWill] tokens={d_fw.get('token_usage')} | tools={len(d_fw.get('tool_traces', []))}")
            assert "413" not in d_fw["reply"] and "Token Limit" not in d_fw["reply"], f"Hit 413: {d_fw['reply']}"
            if "90" not in d_fw["reply"]:
                print("Full FreeWill reply:\n", d_fw["reply"])
            assert re.search(r"90\s*[%％]", d_fw["reply"]), f"Missing 90% loyalty warning:\n{d_fw['reply']}"
            assert d_fw.get("featured_items"), "Expected featured_items preserved"
            fi_m = d_fw["featured_items"][0]["metrics"]
            assert fi_m.get("setup_cost") is not None and fi_m.get("payback_days") is not None
            await asyncio.sleep(3.5)

            # 4B. Continuous 4-question chain WITHOUT clearing history
            chain_questions = [
                ("Q1_SC3000", "幫我算現在買材料做 Super Compactor 3000 會賺錢嗎？"),
                ("Q2_Hyperion", "現在自己合成 Hyperion 去拍賣場賣划算嗎？"),
                ("Q3_FollowUp", "那它需要的原料裡最貴的是哪一項？"),
                ("Q4_3M_FreeWill", q_fw),
            ]
            history: list[dict[str, str]] = []
            for label, q_text in chain_questions:
                resp = await client.post(f"{BASE_URL}/api/chat", json={"message": q_text, "history": history})
                assert resp.status_code == 200
                data = resp.json()
                usage = data.get("token_usage") or {}
                print(
                    f"[{label}] max_prompt_tokens={usage.get('max_prompt_tokens')} "
                    f"total_tokens={usage.get('total_tokens')} "
                    f"tools={[(t['tool_name'], t['success']) for t in data.get('tool_traces', [])]}"
                )
                assert "413" not in data["reply"] and "Token Limit" not in data["reply"], \
                    f"{label} hit 413: {data['reply']}"
                assert data.get("reply"), f"{label} empty reply"

                if label == "Q1_SC3000":
                    sc_cards = [f for f in data.get("featured_items", []) if f["item_id"] == "SUPER_COMPACTOR_3000"]
                    assert sc_cards and sc_cards[0]["icon"].get("glint") is True, \
                        f"SC3000 card should keep glint=True: {sc_cards}"
                if label == "Q3_FollowUp":
                    low = data["reply"].lower()
                    assert "necron" in low or "handle" in low or "blade" in low, f"Q3 lost context: {data['reply'][:250]}"
                if label == "Q4_3M_FreeWill":
                    assert re.search(r"90\s*[%％]", data["reply"]), f"Q4 missing 90% risk warning:\n{data['reply']}"
                    assert data.get("featured_items"), "Q4 missing featured_items"

                history.append({"role": "user", "content": q_text})
                history.append({"role": "assistant", "content": data["reply"]})
                await asyncio.sleep(3.5)

            print("\n=== ALL TOKEN SLIMMING & 4-QUESTION CHAIN ASSERTIONS PASSED ===")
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
