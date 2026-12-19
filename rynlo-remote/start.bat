@echo off
setlocal enabledelayedexpansion

cd /d "%~dp0"

echo === Rynlo Remote ===

where python >nul 2>nul
if errorlevel 1 (
    echo [ERROR] Python 3.10+ was not found on PATH.
    echo Install Python from https://www.python.org/downloads/ and check "Add Python to PATH".
    pause
    exit /b 1
)

if not exist ".venv\Scripts\python.exe" (
    echo [1/3] Creating virtual environment...
    python -m venv .venv
    if errorlevel 1 (
        echo [ERROR] Failed to create virtual environment.
        pause
        exit /b 1
    )
)

echo [2/3] Ensuring dependencies are installed...
".venv\Scripts\python.exe" -m pip install --quiet --upgrade pip
".venv\Scripts\python.exe" -m pip install --quiet -r server\requirements.txt
if errorlevel 1 (
    echo [ERROR] Dependency installation failed.
    pause
    exit /b 1
)

if exist ".env" goto :run_server

echo [3/3] Creating .env with a generated access token...
copy /y ".env.example" ".env" >nul
".venv\Scripts\python.exe" -c "import secrets; from pathlib import Path; tok = secrets.token_urlsafe(32); p = Path('.env'); p.write_text(p.read_text(encoding='utf-8').replace('RYNLO_REMOTE_TOKEN=CHANGE_ME', f'RYNLO_REMOTE_TOKEN={tok}'), encoding='utf-8'); print('\n------------------------------------------------------------\n  YOUR NEW RYNLO REMOTE ACCESS TOKEN:\n  ' + tok + '\n  Enter this token on your phone when opening the dashboard.\n  Saved in rynlo-remote\\.env - keep it private.\n------------------------------------------------------------\n')"
if errorlevel 1 (
    echo [ERROR] Failed to generate access token in .env.
    del /f /q ".env" >nul 2>nul
    pause
    exit /b 1
)

:run_server

echo Starting Rynlo Remote sidecar server...
echo Tip: run "start.bat --demo" to test live streaming immediately without Rynlo or Tailscale.
".venv\Scripts\python.exe" -m server.main %*
if errorlevel 1 (
    echo.
    echo [ERROR] Server exited with an error. Check your .env settings or Tailscale status.
    pause
    exit /b 1
)
