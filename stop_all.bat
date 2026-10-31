@echo off
REM Stop all Local GPT Agent services
echo ========================================
echo Stopping Local GPT Agent Services
echo ========================================
echo.

REM Stop configured public tunnel providers
echo Stopping public tunnel providers...
taskkill /IM ngrok.exe /F >nul 2>&1
"C:\Program Files\Tailscale\tailscale.exe" funnel --https=443 off >nul 2>&1
echo Tunnel stop requested.

REM Stop only the exact BackendOS/Electron listeners through the supervisor.
REM Never kill every python.exe: unrelated user processes must survive.
echo Stopping BackendOS and Electron provider host...
set "BACKEND_PYTHON=python"
if exist "%~dp0.venv\Scripts\python.exe" set "BACKEND_PYTHON=%~dp0.venv\Scripts\python.exe"
if exist "%~dp0venv\Scripts\python.exe" set "BACKEND_PYTHON=%~dp0venv\Scripts\python.exe"
"%BACKEND_PYTHON%" "%~dp0backend_os_supervisor.py" stop
if errorlevel 1 echo WARNING: supervisor stop reported a failure; inspect .gpt-agent\supervisor\*.log.

echo.
echo All services stopped.
if /I "%STOP_ALL_NO_PAUSE%"=="1" exit /b 0
pause

