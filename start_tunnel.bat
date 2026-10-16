@echo off
REM Start the configured public tunnel provider(s) and synchronize config.
cd /d "%~dp0"

REM Read local backend port from .env.
set "PORT=3210"
if exist .env (
    for /f "tokens=1,2 delims==" %%a in (.env) do (
        if "%%a"=="PORT" set PORT=%%b
    )
)

REM Supported values: ngrok, tailscale, or both.
set "TUNNEL_PROVIDER=ngrok"
if exist .env (
    for /f "tokens=1,2 delims==" %%a in (.env) do (
        if "%%a"=="TUNNEL_PROVIDER" set "TUNNEL_PROVIDER=%%b"
    )
)

set "RUN_NGROK=0"
set "RUN_TAILSCALE=0"
if /I "%TUNNEL_PROVIDER%"=="ngrok" set "RUN_NGROK=1"
if /I "%TUNNEL_PROVIDER%"=="tailscale" set "RUN_TAILSCALE=1"
if /I "%TUNNEL_PROVIDER%"=="both" (
    set "RUN_NGROK=1"
    set "RUN_TAILSCALE=1"
)
set "TAILSCALE_BIN=C:\Program Files\Tailscale\tailscale.exe"
if not exist "%TAILSCALE_BIN%" set "TAILSCALE_BIN=tailscale"
if "%RUN_NGROK%%RUN_TAILSCALE%"=="00" (
    echo ERROR: Unsupported TUNNEL_PROVIDER=%TUNNEL_PROVIDER%
    echo Use ngrok, tailscale, or both.
    exit /b 1
)

REM Keep the legacy ngrok tunnel available when selected.
if "%RUN_NGROK%"=="1" (
    ngrok version >nul 2>&1
    if errorlevel 1 (
        echo ERROR: ngrok is not installed or not in PATH
        exit /b 1
    )

    tasklist /FI "IMAGENAME eq ngrok.exe" 2>nul | find /I /N "ngrok.exe">nul
    if "%ERRORLEVEL%"=="0" (
        taskkill /IM ngrok.exe /F >nul 2>&1
        timeout /t 2 /nobreak >nul
    )

    echo Starting ngrok provider on port %PORT%...
    start "ngrok Tunnel" cmd /k "ngrok http %PORT%"
    timeout /t 8 /nobreak >nul

    if exist "update_tunnel_config.py" (
        python update_tunnel_config.py
    ) else if exist "update_tunnel_config.exe" (
        update_tunnel_config.exe
    ) else (
        echo ERROR: update_tunnel_config.exe or update_tunnel_config.py not found
        exit /b 1
    )
)

REM Tailscale Funnel owns the Gemini OAuth origin when selected.
if "%RUN_TAILSCALE%"=="1" (
    "%TAILSCALE_BIN%" version >nul 2>&1
    if errorlevel 1 (
        echo ERROR: Tailscale is not installed or not in PATH
        exit /b 1
    )
    echo Starting Tailscale Funnel provider on port %PORT%...
    "%TAILSCALE_BIN%" funnel --bg --https=443 http://127.0.0.1:%PORT%
    if errorlevel 1 (
        echo ERROR: Tailscale Funnel could not be enabled
        exit /b 1
    )
    start "Tunnel Status" cmd /k call "%~dp0tunnel_status.bat"
    python update_tailscale_env.py
    if errorlevel 1 exit /b 1
)

echo Tunnel provider(s) ready: %TUNNEL_PROVIDER%
exit /b 0
