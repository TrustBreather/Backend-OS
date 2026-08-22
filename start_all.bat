@echo off
REM Start GPT Agent and ngrok (launcher)
echo ========================================
echo Starting GPT Agent with ngrok
echo ========================================
echo.

cd /d "%~dp0"

REM Read PORT from .env
set PORT=3210
if exist .env (
    for /f "tokens=1,2 delims==" %%a in (.env) do (
        if "%%a"=="PORT" set PORT=%%b
    )
)

REM Check if ngrok is available
ngrok version >nul 2>&1
if errorlevel 1 (
    echo ERROR: ngrok is not installed or not in PATH
    echo.
    echo Please install ngrok:
    echo 1. Download from https://ngrok.com/download
    echo 2. Extract ngrok.exe to a folder in PATH
    echo 3. Or place ngrok.exe in this directory
    echo.
    pause
    exit /b 1
)

REM Stop any existing processes to avoid conflicts
tasklist /FI "IMAGENAME eq gpt_agent.exe" 2>nul | find /I /N "gpt_agent.exe">nul
if "%ERRORLEVEL%"=="0" (
    echo Stopping existing gpt_agent.exe...
    taskkill /IM gpt_agent.exe /F >nul 2>&1
    timeout /t 1 /nobreak >nul
)

tasklist /FI "IMAGENAME eq ngrok.exe" 2>nul | find /I /N "ngrok.exe">nul
if "%ERRORLEVEL%"=="0" (
    echo Stopping existing ngrok...
    taskkill /IM ngrok.exe /F >nul 2>&1
    timeout /t 1 /nobreak >nul
)

REM Start backend in minimized window
echo Starting backend server on port %PORT%...
start /min "GPT Agent Backend" cmd /k "gpt_agent.exe"

REM Wait a bit for server to start
timeout /t 5 /nobreak >nul

REM Start ngrok in minimized window
echo Starting ngrok tunnel on port %PORT%...
start /min "ngrok Tunnel" cmd /k "ngrok http %PORT%"

REM Wait a bit for ngrok to initialize
timeout /t 3 /nobreak >nul

REM Auto-update OpenAPI files (prefer exe, fallback to Python script)
echo.
echo Updating OpenAPI files with ngrok URL...
if exist "auto_update_ngrok.exe" (
    auto_update_ngrok.exe
) else if exist "auto_update_ngrok.py" (
    python auto_update_ngrok.py
) else (
    echo WARNING: auto_update_ngrok.exe or auto_update_ngrok.py not found
    echo Please update OpenAPI files manually with ngrok URL
)

echo.
echo ========================================
echo Both services started!
echo ========================================
echo.
echo Backend: http://127.0.0.1:3210
echo MCP SSE Endpoint: http://127.0.0.1:3210/mcp/sse
echo ngrok: Check the ngrok window for public URL
echo OpenAPI files: Auto-updated with ngrok URL
echo.
echo Services are running in minimized windows.
echo To stop services, close the minimized windows or run:
echo   taskkill /IM gpt_agent.exe /F
echo   taskkill /IM ngrok.exe /F
echo.
echo Closing this window in 3 seconds...
timeout /t 3 /nobreak >nul
