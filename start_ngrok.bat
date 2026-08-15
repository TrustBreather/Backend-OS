@echo off
REM Start ngrok tunnel for GPT Agent and auto-update openapi.yaml
cd /d "%~dp0"

REM Read PORT from .env
set PORT=3210
if exist .env (
    for /f "tokens=1,2 delims==" %%a in (.env) do (
        if "%%a"=="PORT" set PORT=%%b
    )
)

REM Check if ngrok is available (silent check)
ngrok version >nul 2>&1
if errorlevel 1 (
    echo ERROR: ngrok is not installed or not in PATH
    echo Please install ngrok from https://ngrok.com/download
    pause
    exit /b 1
)

REM Stop any existing ngrok processes silently
tasklist /FI "IMAGENAME eq ngrok.exe" 2>nul | find /I /N "ngrok.exe">nul
if "%ERRORLEVEL%"=="0" (
    taskkill /IM ngrok.exe /F >nul 2>&1
    timeout /t 2 /nobreak >nul
)

REM Start ngrok tunnel in new window immediately
echo ============================================================
echo Starting Ngrok Tunnel
echo ============================================================
echo.
echo Starting ngrok on port %PORT%...
start "ngrok Tunnel" cmd /k "ngrok http %PORT%"

REM Wait a bit for ngrok to initialize
timeout /t 8 /nobreak >nul

REM Auto-update OpenAPI files (prefer exe, fallback to Python script)
if exist "auto_update_ngrok.exe" (
    auto_update_ngrok.exe
) else if exist "auto_update_ngrok.py" (
    python auto_update_ngrok.py
) else (
    echo WARNING: auto_update_ngrok.exe or auto_update_ngrok.py not found
    echo Please update openapi.yaml manually with ngrok URL
)

exit
