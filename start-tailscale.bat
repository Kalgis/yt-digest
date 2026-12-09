@echo off
setlocal enabledelayedexpansion
cd /d "%~dp0"

if exist ".env" (
    for /f "usebackq tokens=1,* delims==" %%A in (".env") do (
        set "k=%%A"
        if not "!k!"=="" if not "!k:~0,1!"=="#" (
            set "!k!=%%B"
        )
    )
)

set "YT_DIGEST_ALLOW_TAILSCALE=1"
if "%YT_DIGEST_PORT%"=="" set "YT_DIGEST_PORT=8000"
set "BIND_HOST=127.0.0.1"
if "%~1"=="--direct" set "BIND_HOST=0.0.0.0"

curl.exe -sf --max-time 1 http://127.0.0.1:11434/api/tags >nul 2>&1
if errorlevel 1 (
    if exist "%LOCALAPPDATA%\Programs\Ollama\ollama.exe" (
        echo Starting Ollama in background...
        start "" /b "%LOCALAPPDATA%\Programs\Ollama\ollama.exe" serve >nul 2>&1
        timeout /t 2 /nobreak >nul
    )
)

set "TS_EXE="
where tailscale.exe >nul 2>&1 && set "TS_EXE=tailscale.exe"
if "%TS_EXE%"=="" if exist "C:\Program Files\Tailscale\tailscale.exe" set "TS_EXE=C:\Program Files\Tailscale\tailscale.exe"

if not "%TS_EXE%"=="" if "%BIND_HOST%"=="127.0.0.1" (
    echo Enabling Tailscale HTTPS Serve and direct Tailnet TCP for port %YT_DIGEST_PORT%...
    "%TS_EXE%" serve --bg %YT_DIGEST_PORT% >nul 2>&1
    "%TS_EXE%" serve --bg --tcp=%YT_DIGEST_PORT% tcp://127.0.0.1:%YT_DIGEST_PORT% >nul 2>&1
    "%TS_EXE%" serve status
) else (
    echo Tailscale CLI not found or --direct specified. Access via Tailscale IP on port %YT_DIGEST_PORT%.
)

echo Starting YT Digest (Tailscale/PWA enabled) on %BIND_HOST%:%YT_DIGEST_PORT% ...
".venv\Scripts\python.exe" -m uvicorn app.main:app --host %BIND_HOST% --port %YT_DIGEST_PORT%
pause
