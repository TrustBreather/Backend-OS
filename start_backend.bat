@echo off
REM Start Local GPT Agent Backend Server
echo ========================================
echo Starting Local GPT Agent Backend
echo ========================================
echo.

cd /d "%~dp0"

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
echo Starting server on http://127.0.0.1:3210...
echo API docs: http://127.0.0.1:3210/docs
echo MCP SSE Endpoint: http://127.0.0.1:3210/mcp/sse
echo.
python launcher.py

pause

