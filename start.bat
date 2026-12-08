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

if "%YT_DIGEST_HOST%"=="" set "YT_DIGEST_HOST=127.0.0.1"
if "%YT_DIGEST_PORT%"=="" set "YT_DIGEST_PORT=8000"

curl.exe -sf --max-time 1 http://127.0.0.1:11434/api/tags >nul 2>&1
if errorlevel 1 (
    if exist "%LOCALAPPDATA%\Programs\Ollama\ollama.exe" (
        echo Starting Ollama in background...
        start "" /b "%LOCALAPPDATA%\Programs\Ollama\ollama.exe" serve >nul 2>&1
        timeout /t 2 /nobreak >nul
    )
)

curl.exe -sf --max-time 1 http://%YT_DIGEST_HOST%:%YT_DIGEST_PORT%/api/health >nul 2>&1
if not errorlevel 1 (
    echo YT Digest is already running — opening browser...
    start http://%YT_DIGEST_HOST%:%YT_DIGEST_PORT%
    exit /b 0
)

echo Starting YT Digest at http://%YT_DIGEST_HOST%:%YT_DIGEST_PORT% ...
start "" /b cmd /c "timeout /t 2 /nobreak >nul & start http://%YT_DIGEST_HOST%:%YT_DIGEST_PORT%"
".venv\Scripts\python.exe" -m uvicorn app.main:app --host %YT_DIGEST_HOST% --port %YT_DIGEST_PORT% --reload --reload-dir app
pause
