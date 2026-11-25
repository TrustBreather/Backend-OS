@echo off
setlocal EnableExtensions EnableDelayedExpansion

set "SCRIPT_DIR=%~dp0"
for %%I in ("%SCRIPT_DIR%..\..") do set "ROOT_DIR=%%~fI"
rem Load build configuration from .env if present
if exist "%ROOT_DIR%\.env" (
    for /f "usebackq tokens=1,* delims==" %%a in ("%ROOT_DIR%\.env") do (
        if "%%a"=="BACKENDOS_ENABLE_PUBLIC_DEPLOY" set "BACKENDOS_ENABLE_PUBLIC_DEPLOY=%%b"
        if "%%a"=="BACKENDOS_PUBLIC_DEPLOY" if not defined BACKENDOS_ENABLE_PUBLIC_DEPLOY set "BACKENDOS_ENABLE_PUBLIC_DEPLOY=%%b"
        if "%%a"=="BACKENDOS_PUBLIC_DEPLOY_REPO" if not "%%b"=="" set "BACKENDOS_PUBLIC_DEPLOY_REPO=%%b"
        if "%%a"=="BACKENDOS_PUBLIC_REMOTE_URL" if not "%%b"=="" set "BACKENDOS_PUBLIC_REMOTE_URL=%%b"
        if "%%a"=="BACKENDOS_NODE_RUNTIME" if not "%%b"=="" set "BACKENDOS_NODE_RUNTIME=%%b"
    )
)
if not defined BACKENDOS_ENABLE_PUBLIC_DEPLOY set "BACKENDOS_ENABLE_PUBLIC_DEPLOY=0"
if "%BACKENDOS_PUBLIC_DEPLOY_REPO%"=="0" set "BACKENDOS_ENABLE_PUBLIC_DEPLOY=0"
if "%BACKENDOS_PUBLIC_DEPLOY_REPO%"=="1" set "BACKENDOS_ENABLE_PUBLIC_DEPLOY=1"
if not defined BACKENDOS_PUBLIC_DEPLOY_REPO set "BACKENDOS_PUBLIC_DEPLOY_REPO=C:\Users\NCO\OneDrive\Desktop\Backend-OS_deploy\Backend-OS"
if not defined BACKENDOS_PUBLIC_REMOTE_URL set "BACKENDOS_PUBLIC_REMOTE_URL=https://github.com/TrustBreather/Backend-OS.git"
if not defined BACKENDOS_ELECTRON_SOURCE set "BACKENDOS_ELECTRON_SOURCE=%ROOT_DIR%\..\..\tools\BackendOS_Contract_Parts\external_electron"
if not defined BACKENDOS_MCP_SCANNER_SOURCE set "BACKENDOS_MCP_SCANNER_SOURCE=%ROOT_DIR%\..\MCP-Scanner"
if not defined BACKENDOS_NODE_RUNTIME for /f "delims=" %%N in ('where node 2^>nul') do if not defined BACKENDOS_NODE_RUNTIME set "BACKENDOS_NODE_RUNTIME=%%N"
if not defined BACKENDOS_NODE_RUNTIME for /d %%D in ("%LOCALAPPDATA%\rea-node\*") do if exist "%%D\node.exe" if not defined BACKENDOS_NODE_RUNTIME set "BACKENDOS_NODE_RUNTIME=%%D\node.exe"
if not defined BACKENDOS_NODE_RUNTIME if exist "%ProgramFiles%\nodejs\node.exe" set "BACKENDOS_NODE_RUNTIME=%ProgramFiles%\nodejs\node.exe"
if not defined BACKENDOS_NODE_RUNTIME if exist "%ProgramFiles(x86)%\nodejs\node.exe" set "BACKENDOS_NODE_RUNTIME=%ProgramFiles(x86)%\nodejs\node.exe"
if not defined BACKENDOS_NODE_RUNTIME for /d %%D in ("%LOCALAPPDATA%\ms-playwright-go\*") do if exist "%%D\node.exe" if not defined BACKENDOS_NODE_RUNTIME set "BACKENDOS_NODE_RUNTIME=%%D\node.exe"

rem Prepend node runtime directory to PATH if discovered
if defined BACKENDOS_NODE_RUNTIME (
    for %%P in ("%BACKENDOS_NODE_RUNTIME%") do set "PATH=%%~dpP;!PATH!"
)

echo ========================================
echo BackendOS Armored Build
echo ========================================
echo Root: %ROOT_DIR%
if defined BACKENDOS_NODE_RUNTIME (
    echo Node Runtime: %BACKENDOS_NODE_RUNTIME%
) else (
    echo Node Runtime: [not discovered in PATH or standard locations]
)
echo.

if exist "%ROOT_DIR%\requirements.txt" goto requirements_ok
echo ERROR: requirements.txt was not found.
goto failed

:requirements_ok
if exist "%ROOT_DIR%\.venv\Scripts\python.exe" goto venv_ready
echo Creating virtual environment: %ROOT_DIR%\.venv
py -3 -m venv "%ROOT_DIR%\.venv"
if not errorlevel 1 goto venv_ready
echo ERROR: Could not create the virtual environment.
goto failed

:venv_ready
if exist "%ROOT_DIR%\.venv\Scripts\activate.bat" goto activation_ready
echo ERROR: Virtual environment activation script is missing.
goto failed

:activation_ready

call "%ROOT_DIR%\.venv\Scripts\activate.bat"
if not errorlevel 1 goto activated
echo ERROR: Could not activate the virtual environment.
goto failed

:activated
cd /d "%ROOT_DIR%"
echo Active Python:
python -c "import sys; print(sys.executable)"
echo.

echo Installing Python dependencies...
python -m pip install --upgrade pip setuptools wheel
if not errorlevel 1 goto install_requirements
echo ERROR: Base build dependencies could not be installed.
goto failed

:install_requirements
python -m pip install --upgrade -r "%ROOT_DIR%\requirements.txt"
if not errorlevel 1 goto verify_nuitka
echo ERROR: requirements.txt installation failed.
goto failed

:verify_nuitka
echo.
echo Verifying build tools...
python -m nuitka --version
if not errorlevel 1 goto verify_pyinstaller
echo ERROR: Nuitka is not available in the active venv.
goto failed

:verify_pyinstaller
python -m PyInstaller --version
if not errorlevel 1 goto run_build
echo ERROR: PyInstaller is not available in the active venv.
goto failed

:run_build
echo.
echo Starting armored build...
set "EXTRA_BUILD_ARGS="
if "%BACKENDOS_ENABLE_PUBLIC_DEPLOY%"=="1" if defined BACKENDOS_PUBLIC_DEPLOY_REPO if not "%BACKENDOS_PUBLIC_DEPLOY_REPO%"=="0" (
    if defined BACKENDOS_PUBLIC_REMOTE_URL (
        set EXTRA_BUILD_ARGS=--public-deploy-repo "%BACKENDOS_PUBLIC_DEPLOY_REPO%" --public-remote-url "%BACKENDOS_PUBLIC_REMOTE_URL%"
    ) else (
        set EXTRA_BUILD_ARGS=--public-deploy-repo "%BACKENDOS_PUBLIC_DEPLOY_REPO%"
    )
    echo Mode: public release candidate via %BACKENDOS_PUBLIC_DEPLOY_REPO%
) else (
    echo Mode: internal dev build (no public deploy repository required)
)
python "%ROOT_DIR%\build_armored.py" --proof-public-key "%ROOT_DIR%\license_public_key.pem" %EXTRA_BUILD_ARGS%
set "BUILD_EXIT=%ERRORLEVEL%"

if "%BUILD_EXIT%"=="0" goto succeeded
echo.
echo BUILD FAILED with exit code %BUILD_EXIT%.
goto finish

:succeeded
echo.
echo BUILD COMPLETED successfully.
goto finish

:failed
set "BUILD_EXIT=1"
echo.
echo BUILD FAILED.

:finish
if not defined BACKENDOS_AUTOMATION pause
endlocal & exit /b %BUILD_EXIT%
