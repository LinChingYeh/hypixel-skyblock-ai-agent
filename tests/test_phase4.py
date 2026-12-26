"""Phase 4 end-to-end verification: boot real FastAPI server, test all routes & chat scenarios, clean shutdown."""

from __future__ import annotations

import json
import socket
import subprocess
import sys
import time
from pathlib import Path

import httpx

ROOT_DIR = Path(__file__).resolve().parent.parent
BASE_URL = "http://127.0.0.1:8000"


def _port_open(host: str, port: int) -> bool:
    with socket.socket(socket.AF_INET, socket.SOCK_STREAM) as s:
        s.settimeout(0.5)
        return s.connect_ex((host, port)) == 0


def main() -> None:
    print("=== Phase 4 End-to-End Server Verification ===")
    python_exe = sys.executable
    log_file = ROOT_DIR / "tests" / "_phase4_uvicorn.log"
    log_fp = log_file.open("w", encoding="utf-8", errors="replace")
    proc = subprocess.Popen(
        [python_exe, "-m", "uvicorn", "backend.main:app", "--host", "127.0.0.1", "--port", "8000"],
        cwd=str(ROOT_DIR),
        stdout=log_fp,
        stderr=subprocess.STDOUT,
    )

    try:
        with httpx.Client(timeout=httpx.Timeout(90.0)) as client:
            # 1. Wait for server & cache warmup
            deadline = time.time() + 75
            status_data = None
            while time.time() < deadline:
                if proc.poll() is not None:
                    log_fp.flush()
                    out = log_file.read_text(encoding="utf-8", errors="replace")
                    raise RuntimeError(f"Uvicorn exited early:\n{out}")
                try:
                    r = client.get(f"{BASE_URL}/api/status")
                    if r.status_code == 200:
                        d = r.json()
                        if d.get("status") == "ready":
                            status_data = d
                            break
                        else:
                            print(f"  [Waiting] status={d.get('status')} bz={d.get('bazaar_items')} ah={d.get('ah_valid_bin_items')} err={d.get('last_error')}")
                except httpx.HTTPError as exc:
                    print(f"  [Waiting] HTTP connect: {exc}")
                time.sleep(2.0)

            if status_data is None:
                log_fp.flush()
                print("\n--- Uvicorn log on timeout ---")
                print(log_file.read_text(encoding="utf-8", errors="replace"))
            assert status_data is not None, "Server cache did not reach 'ready' within 75s"
            print("\n--- 1. GET /api/status ---")
            print(json.dumps(status_data, ensure_ascii=False, indent=2))
            assert status_data["bazaar_items"] > 1000
            assert status_data["ah_valid_bin_items"] > 1000
            assert status_data["model_display"] == "openai/gpt-oss-120b"

            # 2. Static & frontend routes HTTP 200 checks
            for path, expected_ct in [
                ("/", "text/html"),
                ("/style.css", "text/css"),
                ("/app.js", "javascript"),
                ("/static/icons/HYPERION.png", "image/png"),
                ("/static/icons/default_placeholder.svg", "image/svg+xml"),
            ]:
                resp = client.get(f"{BASE_URL}{path}")
                print(f"GET {path} -> {resp.status_code} ({resp.headers.get('content-type')})")
                assert resp.status_code == 200, f"{path} failed: {resp.status_code}"
                assert expected_ct in (resp.headers.get("content-type") or ""), \
                    f"Unexpected content-type for {path}: {resp.headers.get('content-type')}"
                if path == "/":
                    assert "Hypixel SkyBlock" in resp.text

            # 3. Single item endpoint check
            item_resp = client.get(f"{BASE_URL}/api/item/ENCHANTED_COBBLESTONE")
            assert item_resp.status_code == 200
            item_data = item_resp.json()
            assert item_data["found"] is True and item_data["has_recipe"] is True
            print(
                f"\nGET /api/item/ENCHANTED_COBBLESTONE -> 200 | "
                f"insta_buy={item_data['bazaar']['insta_buy_price']}, "
                f"insta_sell={item_data['bazaar']['insta_sell_price']}"
            )

            # 4. POST /api/chat test 1: SC3000 Chinese crafting arbitrage
            print("\n--- 2A. POST /api/chat (SC3000 Chinese Arbitrage) ---")
            r1 = client.post(
                f"{BASE_URL}/api/chat",
                json={"message": "幫我算現在買材料做超級壓縮機 3000 會賺錢嗎？", "history": []},
            )
            assert r1.status_code == 200
            d1 = r1.json()
            assert d1["warming_up"] is False
            assert any(fi["item_id"] == "SUPER_COMPACTOR_3000" for fi in d1["featured_items"])
            assert any(t["tool_name"] == "calc_crafting_profit" for t in d1["tool_traces"])
            print("Tool traces:", json.dumps(d1["tool_traces"], ensure_ascii=False, indent=2))
            print("Featured item IDs:", [fi["item_id"] for fi in d1["featured_items"]])
            print("Reply preview:\n" + d1["reply"][:600])

            time.sleep(2.0)

            # 5. POST /api/chat test 2: Chinese nonexistent item + PET guardrail (Fix #1 check)
            print("\n--- 2B. POST /api/chat (Nonexistent Chinese + PET Guardrail) ---")
            r2 = client.post(
                f"{BASE_URL}/api/chat",
                json={"message": "幫我查『超級無敵不存在神劍』以及『PET』現在多少錢？", "history": []},
            )
            assert r2.status_code == 200
            d2 = r2.json()
            print("Tool traces:", json.dumps(d2["tool_traces"], ensure_ascii=False, indent=2))
            for t in d2["tool_traces"]:
                if t["tool_name"] == "search_item_id" and "超級無敵" in str(t["arguments"].get("query", "")):
                    assert t["result_summary"]["count"] == 0, \
                        f"Fix #1 failed: expected 0 matches for Chinese query, got {t['result_summary']}"
            print("Reply preview:\n" + d2["reply"][:600])

            time.sleep(2.0)

            # 6. POST /api/chat test 3: Pure English query (Fix #2 language rule check)
            print("\n--- 2C. POST /api/chat (Pure English Bazaar Price) ---")
            r3 = client.post(
                f"{BASE_URL}/api/chat",
                json={"message": "Check current bazaar price for ENCHANTED_COBBLESTONE", "history": []},
            )
            assert r3.status_code == 200
            d3 = r3.json()
            assert any(t["tool_name"] == "get_bazaar_price" for t in d3["tool_traces"])
            print("Tool traces:", json.dumps(d3["tool_traces"], ensure_ascii=False, indent=2))
            print("Reply preview:\n" + d3["reply"][:500])

            print("\n=== ALL PHASE 4 ASSERTIONS PASSED ===")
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
        print(f"[Cleanup] Uvicorn terminated (rc={proc.returncode}) | Port 8000 open={still_open}")
        assert not still_open, "Port 8000 is still occupied after cleanup!"


if __name__ == "__main__":
    main()
