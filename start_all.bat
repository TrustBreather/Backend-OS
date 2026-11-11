@echo off
REM Start BackendOS source launcher and configured public tunnel provider(s).

cd /d "%~dp0"

REM Electron is a sibling module under BackendOS_Contract_Parts. The .env
REM override keeps packaged/source layouts explicit instead of guessing a
REM provider-host directory inside the BackendOS repository.
set "BACKENDOS_ELECTRON_DIR=%~dp0..\..\tools\BackendOS_Contract_Parts\external_electron"
if exist .env (
    for /f "tokens=1,* delims==" %%a in (.env) do (
        if "%%a"=="BACKENDOS_ELECTRON_DIR" set "BACKENDOS_ELECTRON_DIR=%%b"
    )
)
REM A packaged EXE owns the verified Electron bundle beside itself.  Prefer it
REM over any stale source-workspace path left in a user .env file.
if exist "%~dp0external_electron\package.json" set "BACKENDOS_ELECTRON_DIR=%~dp0external_electron"

echo ========================================
echo Starting BackendOS with tunnel provider(s)
echo ========================================
echo.

REM Read PORT from .env.
set "PORT=3210"
if exist .env (
    for /f "tokens=1,2 delims==" %%a in (.env) do (
        if "%%a"=="PORT" set PORT=%%b
    )
)

REM Optional env-driven Electron provider host. Keep it opt-in so legacy
REM BackendOS starts do not create a second browser transport unexpectedly.
set "MCP_SCANNER_AUTO_START=0"
set "BACKENDOS_ELECTRON_AUTO_START=0"
if exist "%~dp0gpt_agent.exe" (
    set "MCP_SCANNER_AUTO_START=1"
    set "BACKENDOS_ELECTRON_AUTO_START=1"
)
if exist .env (
    for /f "tokens=1,* delims==" %%a in (.env) do (
        if "%%a"=="MCP_SCANNER_AUTO_START" set "MCP_SCANNER_AUTO_START=%%b"
        if "%%a"=="BACKENDOS_ELECTRON_AUTO_START" set "BACKENDOS_ELECTRON_AUTO_START=%%b"
    )
)

REM Packaged EXE mode: dist_armored contains gpt_agent.exe and must use the
REM same provider-neutral tunnel selector as the source launcher.
if exist "%~dp0gpt_agent.exe" goto :PACKAGED_LAUNCH

REM Clean only orphaned BackendOS launchers/locks. Active listeners and their
REM parent launcher processes are protected and reused below.
set "BACKEND_PYTHON=python"
if exist ".venv\Scripts\python.exe" set "BACKEND_PYTHON=.venv\Scripts\python.exe"
if exist "venv\Scripts\python.exe" set "BACKEND_PYTHON=venv\Scripts\python.exe"
if exist "backend_instance_guard.py" (
    "%BACKEND_PYTHON%" backend_instance_guard.py --port %PORT% --cleanup-orphans
)

REM Detect an already-running BackendOS source instance before opening a new
REM backend window. The launcher owns a strict port lock and must not be
REM invoked twice for the same port.
set "BACKEND_ALREADY_RUNNING=0"
netstat -ano -p tcp | findstr /R /C:":%PORT% .*LISTENING" >nul
if "%ERRORLEVEL%"=="0" set "BACKEND_ALREADY_RUNNING=1"

REM Start configured tunnel provider(s) before the backend so public origins
REM are synchronized before source launcher startup.
call "%~dp0start_tunnel.bat"
if errorlevel 1 (
    echo ERROR: tunnel provider startup failed.
    pause
    exit /b 1
)

REM When Electron auto-start is enabled, one supervisor owns backend + Electron
REM lifecycle and writes exact service logs/PID metadata. Legacy backend-only
REM behavior remains unchanged when the flag is off.
if /I "%BACKENDOS_ELECTRON_AUTO_START%"=="1" (
    echo Reconciling BackendOS and Electron through the local supervisor...
    "%BACKEND_PYTHON%" "%~dp0backend_os_supervisor.py" start
    if errorlevel 1 (
        echo ERROR: BackendOS/Electron supervisor failed; inspect .gpt-agent\supervisor\*.log.
        exit /b 1
    )
) else if "%BACKEND_ALREADY_RUNNING%"=="0" (
    echo Starting backend server on port %PORT%...
    REM Run the source launcher in this console so startup errors remain visible.
    set "START_BACKEND_NO_PAUSE=1"
    call "%~dp0start_backend.bat"
    exit /b %ERRORLEVEL%
) else (
    echo BackendOS is already listening on port %PORT%; reusing the existing source instance.
)

echo.
echo ========================================
echo BackendOS and tunnel provider(s) ready
echo ========================================
echo.
echo Backend: http://127.0.0.1:%PORT%
echo MCP SSE Endpoint: http://127.0.0.1:%PORT%/mcp/sse
echo Tunnel provider(s): configured by TUNNEL_PROVIDER in .env
echo Public URLs: synchronized by start_tunnel.bat
echo.
echo Services are running in minimized windows/background mode.
echo To stop Funnel: tailscale funnel --https=443 off
echo The backend window runs the root source launcher via start_backend.bat.
echo.
if /I "%START_ALL_NO_PAUSE%"=="1" exit /b 0
echo Launcher complete. Press any key to close this window.
pause >nul
exit /b 0

:PACKAGED_LAUNCH
echo Packaged BackendOS executable detected; using provider-neutral launcher.
call "%~dp0start_tunnel.bat"
if errorlevel 1 (
    echo ERROR: tunnel provider startup failed.
    pause
    exit /b 1
)

tasklist /FI "IMAGENAME eq gpt_agent.exe" 2>nul | find /I /N "gpt_agent.exe">nul
if "%ERRORLEVEL%"=="0" (
    echo BackendOS EXE is already running; reusing it.
) else (
    echo Starting packaged BackendOS EXE on port %PORT%...
    start /min "BackendOS EXE" "%~dp0gpt_agent.exe"
)

REM The EXE materializes and verifies the embedded Electron bundle after its
REM license/setup gate.  Validate the resulting managed tree only after launch.
if /I "%BACKENDOS_ELECTRON_AUTO_START%"=="1" (
    timeout /t 5 /nobreak >nul
    if exist "%~dp0external_electron\package.json" set "BACKENDOS_ELECTRON_DIR=%~dp0external_electron"
    if not exist "%BACKENDOS_ELECTRON_DIR%\package.json" (
        echo ERROR: BACKENDOS_ELECTRON_AUTO_START=1 requires the embedded Electron bundle.
        echo The EXE did not materialize external_electron beside itself.
        exit /b 1
    )
    if not exist "%BACKENDOS_ELECTRON_DIR%\bundle_manifest.json" (
        echo ERROR: The embedded Electron bundle manifest is missing.
        exit /b 1
    )
    if not exist "%BACKENDOS_ELECTRON_DIR%\node_modules\electron\dist\electron.exe" (
        echo ERROR: The embedded Electron executable is missing.
        exit /b 1
    )
)
if /I "%MCP_SCANNER_AUTO_START%"=="1" (
    if not exist "%~dp0MCP-Scanner\package.json" (
        echo ERROR: MCP_SCANNER_AUTO_START=1 requires the embedded MCP Scanner bundle.
        echo The EXE did not materialize MCP-Scanner beside itself.
        exit /b 1
    )
    if not exist "%~dp0MCP-Scanner\bundle_manifest.json" (
        echo ERROR: The embedded MCP Scanner bundle manifest is missing.
        exit /b 1
    )
    if not exist "%~dp0MCP-Scanner\runtime\node.exe" (
        echo ERROR: The embedded Node runtime for MCP Scanner is missing.
        exit /b 1
    )
    if not exist "%~dp0MCP-Scanner\dist\cli\index.js" (
        echo ERROR: The embedded MCP Scanner CLI is missing.
        exit /b 1
    )
)

echo.
echo ========================================
echo Packaged BackendOS and tunnel provider(s) ready
echo ========================================
echo Tunnel provider(s): configured by TUNNEL_PROVIDER in .env
echo Public URLs: synchronized by start_tunnel.bat
echo.
if /I "%START_ALL_NO_PAUSE%"=="1" exit /b 0
echo Launcher complete. Press any key to close this window.
pause >nul
exit /b 0
