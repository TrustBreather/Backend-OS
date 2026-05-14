@echo off
REM Stop all Local GPT Agent services
echo ========================================
echo Stopping Local GPT Agent Services
echo ========================================
echo.

REM Stop ngrok
echo Stopping ngrok...
taskkill /IM ngrok.exe /F >nul 2>&1
if errorlevel 1 (
    echo ngrok is not running
) else (
    echo ngrok stopped
)

REM Stop Python server (uvicorn)
echo Stopping backend server...
taskkill /FI "WINDOWTITLE eq Local GPT Agent Backend*" /T /F >nul 2>&1
for /f "tokens=2" %%a in ('tasklist /FI "IMAGENAME eq python.exe" /FO LIST ^| findstr /C:"PID:"') do (
    taskkill /PID %%a /F >nul 2>&1
)

echo.
echo All services stopped.
pause

