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

REM Direct source launch honors the same opt-in Electron lifecycle as
REM start_all.bat.  This must run before the port reuse shortcut: a reused
REM backend still needs the supervisor to start/repair the Electron host.
set "BACKENDOS_ELECTRON_AUTO_START=0"
if exist ".env" (
    for /f "tokens=1,* delims==" %%a in (.env) do (
        if "%%a"=="BACKENDOS_ELECTRON_AUTO_START" set "BACKENDOS_ELECTRON_AUTO_START=%%b"
    )
)

if exist "%~dp0gpt_agent.exe" goto :PACKAGED_START

if /I "%BACKENDOS_ELECTRON_AUTO_START%"=="1" (
    set "BACKEND_PYTHON=python"
    if exist ".venv\Scripts\python.exe" set "BACKEND_PYTHON=.venv\Scripts\python.exe"
    if exist "venv\Scripts\python.exe" set "BACKEND_PYTHON=venv\Scripts\python.exe"
    if not exist "%~dp0backend_os_supervisor.py" (
        echo ERROR: Electron auto-start requires backend_os_supervisor.py.
        call :PAUSE_IF_INTERACTIVE
        exit /b 1
    )
    echo Reconciling BackendOS and Electron through the local supervisor...
    "!BACKEND_PYTHON!" "%~dp0backend_os_supervisor.py" start
    set "SUPERVISOR_RC=!ERRORLEVEL!"
    if not "!SUPERVISOR_RC!"=="0" (
        echo ERROR: BackendOS/Electron supervisor failed; inspect .gpt-agent\supervisor\*.log.
    )
    call :PAUSE_IF_INTERACTIVE
    exit /b !SUPERVISOR_RC!
)

REM Never open a second BackendOS console when the configured port is active.
netstat -ano -p tcp | findstr /R /C:":%PORT% .*LISTENING" >nul
if "%ERRORLEVEL%"=="0" (
    echo BackendOS is already listening on port %PORT%; reusing the existing instance.
    call :PAUSE_IF_INTERACTIVE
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
echo.
python launcher.py

set "SOURCE_RC=%ERRORLEVEL%"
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

