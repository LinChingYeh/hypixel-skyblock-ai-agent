@echo off
cd /d "%~dp0"
title Hypixel SkyBlock AI Advisor

echo ========================================================
echo   Hypixel SkyBlock Economy & Minion AI Advisor
echo ========================================================

if not exist ".venv\Scripts\python.exe" (
    echo [ERROR] Virtual environment not found: .venv\Scripts\python.exe
    echo         Please create .venv and install requirements.txt first.
    echo.
    pause
    exit /b 1
)

if not exist ".env" (
    echo [WARNING] .env file not found.
    echo           Please copy .env.example to .env and set GROQ_API_KEY
    echo           to enable LLM chat functionality.
    echo.
)

echo [INFO] Starting FastAPI server on http://127.0.0.1:8000 ...
echo [INFO] Your browser will open automatically in ~3 seconds.
echo [INFO] Use the "Shutdown Server" button in the web UI (or Ctrl+C) to stop.
echo.

start "" /b cmd /c "ping -n 4 127.0.0.1 >nul & start http://127.0.0.1:8000"

".venv\Scripts\python.exe" -m uvicorn backend.main:app --host 127.0.0.1 --port 8000
set "EXIT_CODE=%errorlevel%"

if not "%EXIT_CODE%"=="0" (
    echo.
    echo [ERROR] Server exited abnormally with exit code %EXIT_CODE%.
    pause
)

exit /b %EXIT_CODE%
