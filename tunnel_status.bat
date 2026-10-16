@echo off
REM Live public tunnel status console. This window is observational only;
REM the provider process/configuration is managed by start_tunnel.bat.
cd /d "%~dp0"

set "TUNNEL_PROVIDER=ngrok"
if exist .env (
    for /f "tokens=1,2 delims==" %%a in (.env) do (
        if "%%a"=="TUNNEL_PROVIDER" set "TUNNEL_PROVIDER=%%b"
    )
)

:refresh
cls
echo ========================================
echo Public tunnel status: %TUNNEL_PROVIDER%
echo ========================================
echo.

if /I "%TUNNEL_PROVIDER%"=="tailscale" goto show_tailscale
if /I "%TUNNEL_PROVIDER%"=="both" goto show_both
if /I "%TUNNEL_PROVIDER%"=="ngrok" goto show_ngrok
echo Unsupported TUNNEL_PROVIDER=%TUNNEL_PROVIDER%
goto wait

:show_tailscale
set "TAILSCALE_BIN=C:\Program Files\Tailscale\tailscale.exe"
if not exist "%TAILSCALE_BIN%" set "TAILSCALE_BIN=tailscale"
"%TAILSCALE_BIN%" funnel status
goto wait

:show_both
set "TAILSCALE_BIN=C:\Program Files\Tailscale\tailscale.exe"
if not exist "%TAILSCALE_BIN%" set "TAILSCALE_BIN=tailscale"
echo --- Tailscale ---
"%TAILSCALE_BIN%" funnel status
echo.

:show_ngrok
echo --- ngrok ---
curl.exe -sS http://127.0.0.1:4040/api/tunnels 2>nul
echo.

:wait
echo.
echo Refreshing in 5 seconds. Close this window to stop observing.
timeout /t 5 /nobreak >nul
goto refresh
