@echo off
setlocal
cd /d "%~dp0"
set "BACKENDOS_ROOT=%~dp0"

set "ELECTRON_DIR=..\..\tools\BackendOS_Contract_Parts\external_electron"
if exist ".env" (
    for /f "usebackq tokens=1,* delims==" %%a in (".env") do (
        if "%%a"=="BACKENDOS_ELECTRON_DIR" set "ELECTRON_DIR=%%b"
        if "%%a"=="GPT_AGENT_TOKEN" set "GPT_AGENT_TOKEN=%%b"
        if "%%a"=="BACKENDOS_ELECTRON_HOST_TOKEN" set "BACKENDOS_ELECTRON_HOST_TOKEN=%%b"
    )
)
if exist "%~dp0external_electron\package.json" set "ELECTRON_DIR=%~dp0external_electron"

echo Starting BackendOS Electron provider host on 127.0.0.1:3220
echo The host loads GPT_AGENT_TOKEN and BACKENDOS_ELECTRON_HOST_TOKEN from the environment or root .env.
echo Set BACKENDOS_ELECTRON_PROVIDERS=chatgpt to run the bundled codex-chatgpt-web UI/runtime without opening provider windows.
if "%BACKENDOS_ELECTRON_PROVIDERS%"=="" set "BACKENDOS_ELECTRON_PROVIDERS=chatgpt,gemini,deepseek"
if exist "%~dp0external_electron\BackendOS-Electron.exe" (
    set "BACKENDOS_CODEX_CHATGPT_VENDOR_ROOT=%~dp0external_electron\resources\app.asar.unpacked\third_party\codex-chatgpt-web\6.1.17\full"
    "%~dp0external_electron\BackendOS-Electron.exe"
) else (
    if not exist "%ELECTRON_DIR%\package.json" (
        echo ERROR: external_electron package is missing: %ELECTRON_DIR%
        exit /b 1
    )
    if not exist "%ELECTRON_DIR%\node_modules\electron\dist\electron.exe" (
        echo ERROR: Electron is not installed in external_electron.
        echo Run: npm install --prefix "%ELECTRON_DIR%"
        exit /b 1
    )
    call npm --prefix "%ELECTRON_DIR%" start
)
set "RC=%ERRORLEVEL%"
exit /b %RC%
