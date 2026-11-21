@echo off
setlocal EnableExtensions EnableDelayedExpansion
REM Start provider-owned public tunnels and synchronize config.
cd /d "%~dp0"

REM Read local backend port from .env.
set "PORT=3210"
if exist .env (
    for /f "usebackq tokens=1,* delims==" %%a in ("%~dp0.env") do (
        if /I "%%a"=="PORT" set "PORT=%%b"
    )
)

REM ChatGPT and Gemini own separate tunnel selectors. There is no shared/both mode.
set "CHATGPT_MCP_TUNNEL_PROVIDER=ngrok"
set "GEMINI_MCP_TUNNEL_PROVIDER=disabled"
if exist .env (
    for /f "usebackq tokens=1,* delims==" %%a in ("%~dp0.env") do (
        if /I "%%a"=="CHATGPT_MCP_TUNNEL_PROVIDER" set "CHATGPT_MCP_TUNNEL_PROVIDER=%%b"
        if /I "%%a"=="GEMINI_MCP_TUNNEL_PROVIDER" set "GEMINI_MCP_TUNNEL_PROVIDER=%%b"
    )
)

set "RUN_NGROK=0"
set "RUN_TAILSCALE=0"
if /I "%CHATGPT_MCP_TUNNEL_PROVIDER%"=="ngrok" set "RUN_NGROK=1"
if /I not "%CHATGPT_MCP_TUNNEL_PROVIDER%"=="ngrok" if /I not "%CHATGPT_MCP_TUNNEL_PROVIDER%"=="openai_tunnel" if /I not "%CHATGPT_MCP_TUNNEL_PROVIDER%"=="disabled" (
    echo ERROR: Unsupported CHATGPT_MCP_TUNNEL_PROVIDER=%CHATGPT_MCP_TUNNEL_PROVIDER%
    echo Use ngrok, openai_tunnel, or disabled.
    exit /b 1
)
if /I "%GEMINI_MCP_TUNNEL_PROVIDER%"=="tailscale" set "RUN_TAILSCALE=1"
if /I not "%GEMINI_MCP_TUNNEL_PROVIDER%"=="tailscale" if /I not "%GEMINI_MCP_TUNNEL_PROVIDER%"=="disabled" (
    echo ERROR: Unsupported GEMINI_MCP_TUNNEL_PROVIDER=%GEMINI_MCP_TUNNEL_PROVIDER%
    echo Use tailscale or disabled.
    exit /b 1
)
REM Resolve the Tailscale CLI from installed locations before falling back to PATH.
set "TAILSCALE_BIN="
for %%P in (
    "%ProgramFiles%\Tailscale\tailscale.exe"
    "%ProgramFiles(x86)%\Tailscale\tailscale.exe"
    "%LOCALAPPDATA%\Tailscale\tailscale.exe"
    "%~dp0tailscale.exe"
) do if not defined TAILSCALE_BIN if exist "%%~P" set "TAILSCALE_BIN=%%~fP"
if not defined TAILSCALE_BIN (
    for /f "delims=" %%P in ('where.exe tailscale.exe 2^>nul') do if not defined TAILSCALE_BIN set "TAILSCALE_BIN=%%P"
)
if not defined TAILSCALE_BIN set "TAILSCALE_BIN=tailscale"
set "TAILSCALE_CLI_DIR="
for %%P in ("%TAILSCALE_BIN%") do if not "%%~dpP"=="" set "TAILSCALE_CLI_DIR=%%~dpP"
echo [TRACE] CHATGPT_MCP_TUNNEL_PROVIDER=%CHATGPT_MCP_TUNNEL_PROVIDER%
echo [TRACE] GEMINI_MCP_TUNNEL_PROVIDER=%GEMINI_MCP_TUNNEL_PROVIDER%
echo [TRACE] RUN_NGROK=%RUN_NGROK% RUN_TAILSCALE=%RUN_TAILSCALE%
if /I "%TUNNEL_DRY_RUN%"=="1" (
    echo [DRY-RUN] Provider-owned tunnel selections validated; no tunnel process started.
    exit /b 0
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
    echo [TRACE] Tailscale CLI=%TAILSCALE_BIN%
    REM Re-enable a previously stopped client without changing its saved settings.
    "%TAILSCALE_BIN%" up --timeout=10s >nul 2>&1
    "%TAILSCALE_BIN%" ip -1 >nul 2>&1
    if errorlevel 1 (
        REM Resolve the Windows client next to the CLI, through PATH, known install roots,
        REM or Windows App Paths. A CLI-only install can still recover through `up` below.
        set "TAILSCALE_GUI_BIN="
        if defined TAILSCALE_CLI_DIR if exist "!TAILSCALE_CLI_DIR!tailscale-ipn.exe" set "TAILSCALE_GUI_BIN=!TAILSCALE_CLI_DIR!tailscale-ipn.exe"
        if not defined TAILSCALE_GUI_BIN (
            for /f "delims=" %%P in ('where.exe tailscale-ipn.exe 2^>nul') do if not defined TAILSCALE_GUI_BIN set "TAILSCALE_GUI_BIN=%%P"
        )
        for %%P in (
            "%ProgramFiles%\Tailscale\tailscale-ipn.exe"
            "%ProgramFiles(x86)%\Tailscale\tailscale-ipn.exe"
            "%LOCALAPPDATA%\Tailscale\tailscale-ipn.exe"
            "%APPDATA%\Tailscale\tailscale-ipn.exe"
            "%ProgramData%\Tailscale\tailscale-ipn.exe"
            "%~dp0tailscale-ipn.exe"
        ) do if not defined TAILSCALE_GUI_BIN if exist "%%~P" set "TAILSCALE_GUI_BIN=%%~fP"
        for /f "tokens=2,*" %%A in ('reg.exe query "HKLM\SOFTWARE\Microsoft\Windows\CurrentVersion\App Paths\tailscale-ipn.exe" /ve 2^>nul ^| findstr /I "REG_SZ"') do if not defined TAILSCALE_GUI_BIN if exist "%%B" set "TAILSCALE_GUI_BIN=%%B"
        for /f "tokens=2,*" %%A in ('reg.exe query "HKLM\SOFTWARE\WOW6432Node\Microsoft\Windows\CurrentVersion\App Paths\tailscale-ipn.exe" /ve 2^>nul ^| findstr /I "REG_SZ"') do if not defined TAILSCALE_GUI_BIN if exist "%%B" set "TAILSCALE_GUI_BIN=%%B"
        for /f "tokens=2,*" %%A in ('reg.exe query "HKCU\SOFTWARE\Microsoft\Windows\CurrentVersion\App Paths\tailscale-ipn.exe" /ve 2^>nul ^| findstr /I "REG_SZ"') do if not defined TAILSCALE_GUI_BIN if exist "%%B" set "TAILSCALE_GUI_BIN=%%B"
        if defined TAILSCALE_GUI_BIN (
            echo [TRACE] Tailscale is installed but not ready; opening !TAILSCALE_GUI_BIN!...
            start "" "!TAILSCALE_GUI_BIN!" >nul 2>&1
        ) else (
            echo [TRACE] Tailscale GUI was not found; attempting CLI reconnect through %TAILSCALE_BIN%...
        )
        echo [TRACE] Waiting up to 60 seconds for Tailscale to authenticate and receive an IP...
        set "TAILSCALE_READY="
        for /L %%n in (1,1,60) do (
            if not defined TAILSCALE_READY (
                "%TAILSCALE_BIN%" ip -1 >nul 2>&1
                if not errorlevel 1 set "TAILSCALE_READY=1"
                if not defined TAILSCALE_READY timeout /t 1 /nobreak >nul
            )
        )
        if not defined TAILSCALE_READY (
            echo ERROR: Tailscale did not become ready within 60 seconds.
            echo Complete login in the Tailscale client, then run this launcher again.
            echo Gemini selector is correct: GEMINI_MCP_TUNNEL_PROVIDER=tailscale
            exit /b 1
        )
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

echo Provider-owned tunnel startup complete.
exit /b 0
