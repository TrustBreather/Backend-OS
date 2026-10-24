@echo off
setlocal EnableExtensions
title BackendOS - verified artifact update
cd /d "%~dp0"

if not exist "%~dp0update_backend.ps1" (
    echo [ERROR] update_backend.ps1 is missing.
    exit /b 1
)

powershell.exe -NoProfile -ExecutionPolicy Bypass -File "%~dp0update_backend.ps1"
set "UPDATE_EXIT=%ERRORLEVEL%"
if not "%UPDATE_EXIT%"=="0" (
    echo [ERROR] BackendOS update failed with exit code %UPDATE_EXIT%.
    if not defined BACKENDOS_AUTOMATION pause
    exit /b %UPDATE_EXIT%
)

echo [SUCCESS] BackendOS update request accepted.
if not defined BACKENDOS_AUTOMATION pause
exit /b 0
