@echo off
setlocal EnableExtensions
cd /d "%~dp0"

echo ========================================
echo BackendOS Console Setup
echo ========================================
echo.
echo Provisioning the BackendOS Windows Terminal profile...

if not exist "%~dp0provision_backendos_terminal.ps1" (
    echo ERROR: provision_backendos_terminal.ps1 is missing.
    echo The BackendOS package is incomplete.
    pause
    exit /b 1
)

powershell.exe -NoProfile -ExecutionPolicy Bypass -File "%~dp0provision_backendos_terminal.ps1" -InstallDir "%~dp0."
set "SETUP_RC=%ERRORLEVEL%"

if "%SETUP_RC%"=="3" (
    echo WARNING: Windows Terminal was not detected.
    echo BackendOS will continue with the normal console fallback.
    goto :SETUP_COMPLETE
)

if not "%SETUP_RC%"=="0" (
    echo ERROR: BackendOS Console setup failed with exit code %SETUP_RC%.
    echo The terminal profile was not marked ready.
    pause
    exit /b %SETUP_RC%
)

:SETUP_COMPLETE
echo.
echo BackendOS Console setup complete.
echo You can now run start_backend.bat or start_all.bat.
if /I "%BACKENDOS_SETUP_AUTO%"=="1" exit /b 0
pause
exit /b 0
