@echo off
setlocal EnableExtensions EnableDelayedExpansion
REM Start Backend OS Local Server

cd /d "%~dp0"

REM Load the configured port before starting the local server.
set "PORT=3210"
if exist ".env" (
    for /f "tokens=1,* delims==" %%a in (.env) do (
        if "%%a"=="PORT" set "PORT=%%b"
    )
)

REM Direct source launch keeps this console as the BackendOS foreground owner.
REM Scanner/Electron lifecycle remains opt-in and is delegated separately.
set "BACKEND_PYTHON=python"
if exist ".venv\Scripts\python.exe" set "BACKEND_PYTHON=.venv\Scripts\python.exe"
if exist "venv\Scripts\python.exe" set "BACKEND_PYTHON=venv\Scripts\python.exe"
if exist "backend_instance_guard.py" (
    "!BACKEND_PYTHON!" backend_instance_guard.py --port %PORT% --cleanup-orphans
)

set "MCP_SCANNER_AUTO_START=0"
set "BACKENDOS_ELECTRON_AUTO_START=0"
if exist "%~dp0gpt_agent.exe" (
    set "MCP_SCANNER_AUTO_START=1"
    set "BACKENDOS_ELECTRON_AUTO_START=1"
)
if exist ".env" (
    for /f "tokens=1,* delims==" %%a in (.env) do (
        if "%%a"=="MCP_SCANNER_AUTO_START" set "MCP_SCANNER_AUTO_START=%%b"
        if "%%a"=="BACKENDOS_ELECTRON_AUTO_START" set "BACKENDOS_ELECTRON_AUTO_START=%%b"
    )
)

if exist "%~dp0gpt_agent.exe" goto :PACKAGED_START

if /I "%BACKENDOS_ELECTRON_AUTO_START%"=="1" (
    if not exist "%~dp0backend_os_supervisor.py" (
        echo ERROR: Electron auto-start requires backend_os_supervisor.py.
        call :PAUSE_IF_INTERACTIVE
        exit /b 1
    )
)

REM MCP-Scanner is an independent sidecar. Startup failure is scoped to the
REM scanner integration and must not prevent the core BackendOS service.
set "SCANNER_RC=1"
if /I "%MCP_SCANNER_AUTO_START%"=="1" (
    if not exist ".gpt-agent\supervisor" mkdir ".gpt-agent\supervisor" >nul 2>&1
    if not exist "%~dp0backend_os_supervisor.py" (
        echo WARNING: MCP-Scanner auto-start skipped; backend_os_supervisor.py is missing.
    ) else (
        echo Ensuring MCP-Scanner sidecar is ready...
        "!BACKEND_PYTHON!" "%~dp0backend_os_supervisor.py" repair --scanner-only >> "%~dp0.gpt-agent\supervisor\source-scanner-autostart.log" 2>&1
        set "SCANNER_RC=!ERRORLEVEL!"
        if not "!SCANNER_RC!"=="0" (
            echo WARNING: MCP-Scanner is unavailable; BackendOS will continue without scanner results.
            echo          Inspect .gpt-agent\supervisor\source-scanner-autostart.log.
        ) else (
            echo MCP-Scanner sidecar is ready.
        )
    )
)

REM The foreground source launcher owns the Scanner it reconciled above. Keep
REM this marker out of the Scanner command line and release the exact owned
REM sidecar when BackendOS exits.
set "BACKENDOS_SOURCE_SCANNER_OWNER=0"
if /I "%MCP_SCANNER_AUTO_START%"=="1" if "%SCANNER_RC%"=="0" set "BACKENDOS_SOURCE_SCANNER_OWNER=1"

REM Never open a second BackendOS console when a healthy BackendOS already owns
REM the configured endpoint.  Do not parse netstat here: some Windows socket
REM states omit the LISTENING row even while the HTTP server is serving traffic.
powershell -NoProfile -NonInteractive -Command "try { $r = Invoke-RestMethod -Uri 'http://127.0.0.1:%PORT%/health' -TimeoutSec 2; if ($r.status -eq 'OK') { exit 0 } } catch {}; exit 1" >nul 2>&1
if "%ERRORLEVEL%"=="0" (
    if /I "%BACKENDOS_ELECTRON_AUTO_START%"=="1" (
        echo BackendOS is already running; reconciling Electron Provider Studio...
        if not exist ".gpt-agent\supervisor" mkdir ".gpt-agent\supervisor" >nul 2>&1
        "!BACKEND_PYTHON!" "%~dp0backend_os_supervisor.py" repair --electron-only >> "%~dp0.gpt-agent\supervisor\source-electron-autostart.log" 2>&1
        set "SUPERVISOR_RC=!ERRORLEVEL!"
        if not "!SUPERVISOR_RC!"=="0" (
            echo ERROR: Electron supervisor failed; inspect .gpt-agent\supervisor\*.log.
            call :PAUSE_IF_INTERACTIVE
            exit /b !SUPERVISOR_RC!
        )
        echo Electron Provider Studio is ready.
    )
    echo BackendOS is already listening on port %PORT%; reusing the existing instance.
    exit /b 0
)

echo ========================================
echo Starting Backend OS Local Server
echo ========================================
echo.

REM Load bind address and port from .env
set "HOST=127.0.0.1"
if exist ".env" (
    for /f "tokens=1,* delims==" %%a in (.env) do (
        if "%%a"=="HOST" set "HOST=%%b"
    )
)

REM Check if Python is available
python --version >nul 2>&1
if errorlevel 1 (
    echo ERROR: Python is not installed or not in PATH
    pause
    exit /b 1
)

REM Check if virtual environment exists (optional)
if exist "venv\Scripts\activate.bat" (
    echo Activating virtual environment venv...
    call venv\Scripts\activate.bat
)
if exist ".venv\Scripts\activate.bat" (
    echo Activating virtual environment dot-venv...
    call .venv\Scripts\activate.bat
)

REM Start server
echo Bind address: %HOST%:%PORT%
echo Windows local endpoint: http://127.0.0.1:%PORT%
echo API docs: http://127.0.0.1:%PORT%/docs
echo MCP SSE Endpoint: http://127.0.0.1:%PORT%/mcp/sse
echo WSL endpoint: http://172.25.0.1:%PORT% (use the current WSL gateway if it changes)
set "CDP_PORT=65355"
if exist ".env" (
    for /f "tokens=1,* delims==" %%a in (.env) do (
        if "%%a"=="BACKENDOS_CODEX_CHATGPT_EMBEDDED_CDP_PORT" set "CDP_PORT=%%b"
    )
)
echo Electron CDP Debugger: http://127.0.0.1:%CDP_PORT% (Inspect in Chrome: chrome://inspect or http://127.0.0.1:%CDP_PORT%/json)
echo.
if /I "%BACKENDOS_ELECTRON_AUTO_START%"=="1" (
    if not exist ".gpt-agent\supervisor" mkdir ".gpt-agent\supervisor" >nul 2>&1
    echo Electron Provider Studio will start after BackendOS reports healthy.
    start "" /b "!BACKEND_PYTHON!" "%~dp0backend_os_supervisor.py" repair --electron-only --wait-for-backend >> "%~dp0.gpt-agent\supervisor\source-electron-autostart.log" 2>&1
)
python launcher.py

set "SOURCE_RC=%ERRORLEVEL%"
if "%BACKENDOS_SOURCE_SCANNER_OWNER%"=="1" (
    if exist "%~dp0backend_os_supervisor.py" (
        if not exist ".gpt-agent\supervisor" mkdir ".gpt-agent\supervisor" >nul 2>&1
        "!BACKEND_PYTHON!" "%~dp0backend_os_supervisor.py" stop --scanner-only >> "%~dp0.gpt-agent\supervisor\source-scanner-autostart.log" 2>&1
    )
)
if "%SOURCE_RC%"=="0" exit /b 0
call :PAUSE_IF_INTERACTIVE
exit /b %SOURCE_RC%

:PAUSE_IF_INTERACTIVE
if /I "%START_BACKEND_NO_PAUSE%"=="1" exit /b 0
echo.
echo Start BackendOS finished. Press any key to close this window.
pause >nul
exit /b 0

:PACKAGED_START
echo ========================================
echo Starting packaged BackendOS executable
echo ========================================
echo.
"%~dp0gpt_agent.exe"
set "PACKAGED_RC=%ERRORLEVEL%"
if not "%PACKAGED_RC%"=="0" (
    echo ERROR: gpt_agent.exe exited with code %PACKAGED_RC%.
    pause
)
exit /b %PACKAGED_RC%

