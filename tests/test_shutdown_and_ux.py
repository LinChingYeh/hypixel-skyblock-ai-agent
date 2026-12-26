"""Verification for POST /api/shutdown, start_app.bat, and frontend static contracts (0 LLM tokens)."""

from __future__ import annotations

import ast
import asyncio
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

from backend.main import app
from tests.test_qa_suite import _check_balanced_js

BASE_URL = "http://127.0.0.1:8000"


def _port_open(host: str, port: int) -> bool:
    with socket.socket(socket.AF_INET, socket.SOCK_STREAM) as s:
        s.settimeout(0.5)
        return s.connect_ex((host, port)) == 0


async def test_non_localhost_rejected() -> None:
    transport = httpx.ASGITransport(app=app, client=("8.8.8.8", 54321))
    async with httpx.AsyncClient(transport=transport, base_url="http://testserver") as client:
        resp = await client.post("/api/shutdown")
        print(f"Non-localhost POST /api/shutdown -> {resp.status_code} ({resp.text})")
        assert resp.status_code == 403, f"Expected 403 for non-localhost, got {resp.status_code}"


def test_real_uvicorn_shutdown() -> None:
    log_file = ROOT_DIR / "tests" / "_shutdown_uvicorn.log"
    log_fp = log_file.open("w", encoding="utf-8", errors="replace")
    proc = subprocess.Popen(
        [sys.executable, "-m", "uvicorn", "backend.main:app", "--host", "127.0.0.1", "--port", "8000"],
        cwd=str(ROOT_DIR),
        stdout=log_fp,
        stderr=subprocess.STDOUT,
    )
    try:
        with httpx.Client(timeout=httpx.Timeout(10.0)) as client:
            deadline = time.time() + 15.0
            up = False
            while time.time() < deadline:
                if proc.poll() is not None:
                    log_fp.flush()
                    raise RuntimeError(f"Uvicorn exited early:\n{log_file.read_text(encoding='utf-8', errors='replace')}")
                try:
                    r = client.get(f"{BASE_URL}/api/status")
                    if r.status_code == 200:
                        up = True
                        break
                except httpx.HTTPError:
                    pass
                time.sleep(0.3)
            assert up, "Uvicorn did not start listening on 8000 within 15s"

            t0 = time.perf_counter()
            r_sd = client.post(f"{BASE_URL}/api/shutdown")
            print(f"Localhost POST /api/shutdown -> {r_sd.status_code} {r_sd.json()}")
            assert r_sd.status_code == 200
            assert r_sd.json() == {
                "status": "shutting_down",
                "message": "Server is shutting down.",
            }

            rc = proc.wait(timeout=5.0)
            elapsed = time.perf_counter() - t0
            print(f"Process exited cleanly in {elapsed:.2f}s with exit code: {rc}")
            assert rc == 0, f"Expected clean exit code 0, got {rc}"

            time.sleep(0.3)
            still_open = _port_open("127.0.0.1", 8000)
            print(f"Port 8000 open after shutdown: {still_open}")
            assert not still_open, "Port 8000 is still open after shutdown!"

            log_fp.flush()
            logs = log_file.read_text(encoding="utf-8", errors="replace")
            print("--- Captured Uvicorn Shutdown Log ---")
            for line in logs.splitlines():
                if "[Shutdown]" in line or "Shutting down" in line or "Application shutdown complete" in line or "Finished server process" in line:
                    print(" ", line)
    finally:
        if proc.poll() is None:
            proc.terminate()
            try:
                proc.wait(timeout=5)
            except subprocess.TimeoutExpired:
                proc.kill()
        log_fp.close()
        if log_file.exists():
            try:
                log_file.unlink()
            except OSError:
                pass


def test_static_and_launcher_contracts() -> None:
    html_text = (ROOT_DIR / "frontend" / "index.html").read_text(encoding="utf-8")
    js_text = (ROOT_DIR / "frontend" / "app.js").read_text(encoding="utf-8")
    css_text = (ROOT_DIR / "frontend" / "style.css").read_text(encoding="utf-8")
    bat_text = (ROOT_DIR / "start_app.bat").read_text(encoding="utf-8")
    req_text = (ROOT_DIR / "requirements.txt").read_text(encoding="utf-8").lower()

    # DOM ID alignment
    html_ids = set(re.findall(r'\bid="([^"]+)"', html_text))
    js_ids = set(re.findall(r'getElementById\("([^"]+)"\)', js_text))
    missing = js_ids - html_ids
    assert not missing, f"Missing HTML IDs referenced by JS: {sorted(missing)}"
    assert "shutdown-btn" in html_ids and "shutdown-btn" in js_ids

    # JS syntax & shutdown UX bindings
    _check_balanced_js(js_text)
    for token in ("confirm(", '"/api/shutdown"', "clearInterval(statusPollTimer)", "clearInterval(clockTickTimer)", "伺服器已安全關閉"):
        assert token in js_text, f"Missing expected JS token: {token}"
    assert ".shutdown-btn" in css_text and ".status-dot.stopped" in css_text

    # start_app.bat checks (pure ASCII + required directives)
    assert bat_text.isascii(), "start_app.bat must contain only ASCII/English text!"
    for token in ('cd /d "%~dp0"', r".venv\Scripts\python.exe", "http://127.0.0.1:8000", "errorlevel", "pause", ".env"):
        assert token in bat_text, f"start_app.bat missing token: {token}"

    # requirements.txt completeness (Layer 4 check)
    stdlib = set(sys.stdlib_module_names)
    pkg_map = {"pil": "pillow", "dotenv": "python-dotenv"}
    py_files = list((ROOT_DIR / "backend").rglob("*.py")) + list((ROOT_DIR / "scripts").glob("*.py"))
    third_party: set[str] = set()
    for pf in py_files:
        tree = ast.parse(pf.read_text(encoding="utf-8"), filename=str(pf))
        for node in ast.walk(tree):
            if isinstance(node, ast.Import):
                for alias in node.names:
                    top = alias.name.split(".")[0]
                    if top not in stdlib and top != "backend":
                        third_party.add(top.lower())
            elif isinstance(node, ast.ImportFrom) and node.level == 0 and node.module:
                top = node.module.split(".")[0]
                if top not in stdlib and top != "backend":
                    third_party.add(top.lower())
    missing_pkgs = [imp for imp in sorted(third_party) if pkg_map.get(imp, imp) not in req_text]
    assert not missing_pkgs, f"Missing packages in requirements.txt: {missing_pkgs}"
    print("Static DOM, JS, CSS, start_app.bat & requirements.txt checks: ALL PASSED")


def main() -> None:
    print("=== Shutdown & One-Click Launcher Verification ===")
    asyncio.run(test_non_localhost_rejected())
    test_real_uvicorn_shutdown()
    test_static_and_launcher_contracts()
    print("\n=== ALL SHUTDOWN & LAUNCHER CHECKS PASSED ===")


if __name__ == "__main__":
    main()
