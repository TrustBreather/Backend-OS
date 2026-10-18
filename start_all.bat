@echo off
REM Start BackendOS source launcher and configured public tunnel provider(s).

if /I "%BACKENDOS_TERMINAL_PROFILE%"=="1" goto :BACKENDOS_PROFILE_READY

set "BACKENDOS_PROFILE_PROVISION_FAILED=0"
set "BACKENDOS_PROFILE_READY=0"
set "BACKENDOS_PROFILE_STAMP=%LOCALAPPDATA%\BackendOS\terminal-profile-v1.stamp"
set "BACKENDOS_PROFILE_INSTALL_ROOT=%~dp0"
if "%BACKENDOS_PROFILE_INSTALL_ROOT:~-1%"=="\" set "BACKENDOS_PROFILE_INSTALL_ROOT=%BACKENDOS_PROFILE_INSTALL_ROOT:~0,-1%"
if exist "%BACKENDOS_PROFILE_STAMP%" (
    findstr /I /L /C:"%BACKENDOS_PROFILE_INSTALL_ROOT%" "%BACKENDOS_PROFILE_STAMP%" >nul
    if not errorlevel 1 set "BACKENDOS_PROFILE_READY=1"
)

REM Provision the per-user Windows Terminal profile only on first install/path change.
if "%BACKENDOS_PROFILE_READY%"=="0" if exist "%~dp0setup_backendos.bat" (
    set "BACKENDOS_SETUP_AUTO=1"
    call "%~dp0setup_backendos.bat"
    if errorlevel 1 set "BACKENDOS_PROFILE_PROVISION_FAILED=1"
)
if "%BACKENDOS_PROFILE_READY%"=="0" if not exist "%~dp0setup_backendos.bat" if exist "%~dp0provision_backendos_terminal.ps1" (
    powershell.exe -NoProfile -ExecutionPolicy Bypass -File "%~dp0provision_backendos_terminal.ps1" -InstallDir "%~dp0."
    if errorlevel 1 set "BACKENDOS_PROFILE_PROVISION_FAILED=1"
)
if "%BACKENDOS_PROFILE_PROVISION_FAILED%"=="1" echo WARNING: BackendOS Terminal profile provisioning was skipped; continuing in the current console.

REM Open BackendOS in its dedicated Windows Terminal profile so the
REM BackendOS-only background asset is not applied to ordinary consoles.
set "BACKENDOS_WT_BIN=%LOCALAPPDATA%\Microsoft\WindowsApps\wt.exe"
if not exist "%BACKENDOS_WT_BIN%" set "BACKENDOS_WT_BIN=%LOCALAPPDATA%\Microsoft\WindowsApps\Microsoft.WindowsTerminal_8wekyb3d8bbwe\wt.exe"
if "%BACKENDOS_PROFILE_PROVISION_FAILED%"=="1" goto :BACKENDOS_PROFILE_READY
if not exist "%BACKENDOS_WT_BIN%" goto :BACKENDOS_PROFILE_READY
set "BACKENDOS_TERMINAL_PROFILE=1"
start "" "%BACKENDOS_WT_BIN%" -p "BackendOS Console" --title "BackendOS Console" cmd.exe /d /k call "%~f0"
if errorlevel 1 (
    echo ERROR: Could not dispatch the BackendOS Console profile.
    pause
    exit /b 1
)
exit /b 0
:BACKENDOS_PROFILE_READY

echo ========================================
echo Starting BackendOS with tunnel provider(s)
echo ========================================
echo.

cd /d "%~dp0"

REM Read PORT from .env.
set "PORT=3210"
if exist .env (
    for /f "tokens=1,2 delims==" %%a in (.env) do (
        if "%%a"=="PORT" set PORT=%%b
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

REM Start backend after tunnel config is synchronized, unless an instance
REM already owns the configured port.
if "%BACKEND_ALREADY_RUNNING%"=="0" (
    echo Starting backend server on port %PORT%...
    REM Run the source launcher in this console so startup errors remain visible.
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
