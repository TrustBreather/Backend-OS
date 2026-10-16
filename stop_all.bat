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

REM Stop Python server (uvicorn)
echo Stopping backend server...
taskkill /FI "WINDOWTITLE eq Local GPT Agent Backend*" /T /F >nul 2>&1
for /f "tokens=2" %%a in ('tasklist /FI "IMAGENAME eq python.exe" /FO LIST ^| findstr /C:"PID:"') do (
    taskkill /PID %%a /F >nul 2>&1
)

echo.
echo All services stopped.
pause

