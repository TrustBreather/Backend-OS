@echo off
REM Start Backend OS Local Server

cd /d "%~dp0"

REM Load the configured port before opening a new terminal/profile.
set "PORT=3210"
if exist ".env" (
    for /f "tokens=1,* delims==" %%a in (.env) do (
        if "%%a"=="PORT" set "PORT=%%b"
    )
)

REM Never open a second BackendOS console when the configured port is active.
netstat -ano -p tcp | findstr /R /C:":%PORT% .*LISTENING" >nul
if "%ERRORLEVEL%"=="0" (
    echo BackendOS is already listening on port %PORT%; reusing the existing instance.
    exit /b 0
)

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

if exist "%~dp0gpt_agent.exe" goto :PACKAGED_START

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
echo.
python launcher.py

set "SOURCE_RC=%ERRORLEVEL%"
pause
exit /b %SOURCE_RC%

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

