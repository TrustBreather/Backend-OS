@echo off
REM Start Backend OS Local Server
echo ========================================
echo Starting Backend OS Local Server
echo ========================================
echo.

cd /d "%~dp0"

REM Load bind address and port from .env
set "HOST=127.0.0.1"
set "PORT=3210"
if exist ".env" (
    for /f "tokens=1,* delims==" %%a in (.env) do (
        if "%%a"=="HOST" set "HOST=%%b"
        if "%%a"=="PORT" set "PORT=%%b"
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

pause

