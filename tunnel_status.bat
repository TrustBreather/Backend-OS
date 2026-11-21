@echo off
REM Live provider-owned tunnel status console. This window is observational only;
REM tunnel lifecycle is managed by start_tunnel.bat and each provider selector.
cd /d "%~dp0"

set "CHATGPT_MCP_TUNNEL_PROVIDER=ngrok"
set "GEMINI_MCP_TUNNEL_PROVIDER=disabled"
if exist .env (
    for /f "tokens=1,2 delims==" %%a in (.env) do (
        if /I "%%a"=="CHATGPT_MCP_TUNNEL_PROVIDER" set "CHATGPT_MCP_TUNNEL_PROVIDER=%%b"
        if /I "%%a"=="GEMINI_MCP_TUNNEL_PROVIDER" set "GEMINI_MCP_TUNNEL_PROVIDER=%%b"
    )
)

:refresh
cls
echo ========================================
echo Provider-owned MCP tunnel status
echo ========================================
echo ChatGPT: %CHATGPT_MCP_TUNNEL_PROVIDER%
echo Gemini : %GEMINI_MCP_TUNNEL_PROVIDER%
echo.

if /I "%CHATGPT_MCP_TUNNEL_PROVIDER%"=="ngrok" (
    echo --- ChatGPT / ngrok ---
    curl.exe -sS http://127.0.0.1:4040/api/tunnels 2^>nul
    echo.
) else if /I "%CHATGPT_MCP_TUNNEL_PROVIDER%"=="openai_tunnel" (
    echo --- ChatGPT / OpenAI tunnel ---
    echo Runtime status is managed by BackendOS MCP ingress.
    echo.
) else if /I "%CHATGPT_MCP_TUNNEL_PROVIDER%"=="disabled" (
    echo --- ChatGPT MCP disabled ---
    echo.
) else (
    echo Unsupported CHATGPT_MCP_TUNNEL_PROVIDER=%CHATGPT_MCP_TUNNEL_PROVIDER%
    echo.
)

if /I "%GEMINI_MCP_TUNNEL_PROVIDER%"=="tailscale" (
    echo --- Gemini / Tailscale Funnel ---
    set "TAILSCALE_BIN=C:\Program Files\Tailscale\tailscale.exe"
    if not exist "%TAILSCALE_BIN%" set "TAILSCALE_BIN=tailscale"
    "%TAILSCALE_BIN%" funnel status
    echo.
) else if /I "%GEMINI_MCP_TUNNEL_PROVIDER%"=="disabled" (
    echo --- Gemini MCP disabled ---
    echo.
) else (
    echo Unsupported GEMINI_MCP_TUNNEL_PROVIDER=%GEMINI_MCP_TUNNEL_PROVIDER%
    echo.
)

echo Refreshing in 5 seconds. Close this window to stop observing.
timeout /t 5 /nobreak >nul
goto refresh
