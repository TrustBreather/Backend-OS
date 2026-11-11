@echo off
setlocal EnableExtensions
title BackendOS - signed public release publisher

for %%I in ("%~dp0..\..") do set "ROOT_DIR=%%~fI"
if not defined BACKENDOS_PUBLIC_DEPLOY_REPO set "BACKENDOS_PUBLIC_DEPLOY_REPO=C:\Users\NCO\OneDrive\Desktop\Backend-OS_deploy\Backend-OS"
if not defined BACKENDOS_PROOF_TRACK set "BACKENDOS_PROOF_TRACK=stable"

set "SOURCE_EXE=%ROOT_DIR%\dist_armored\gpt_agent.exe"
set "SOURCE_IDENTITY=%ROOT_DIR%\dist_armored\release_identity.json"
set "DEPLOY_EXE=%BACKENDOS_PUBLIC_DEPLOY_REPO%\gpt_agent.exe"
set "DEPLOY_IDENTITY=%BACKENDOS_PUBLIC_DEPLOY_REPO%\release_identity.json"
set "PUBLISH_SCRIPT=%ROOT_DIR%\scripts\release\publish_signed_release.py"
set "PYTHON_EXE=%ROOT_DIR%\.venv\Scripts\python.exe"
set "BACKENDOS_PROOF_PUBLIC_KEY=%ROOT_DIR%\license_public_key.pem"

if not defined BACKENDOS_PROOF_PRIVATE_KEY (
    echo [ERROR] BACKENDOS_PROOF_PRIVATE_KEY must point to the offline Ed25519 release signing key.
    exit /b 1
)
if not exist "%BACKENDOS_PROOF_PRIVATE_KEY%" (
    echo [ERROR] BACKENDOS_PROOF_PRIVATE_KEY does not exist.
    exit /b 1
)
if not exist "%ROOT_DIR%\license_public_key.pem" (
    echo [ERROR] license_public_key.pem does not exist.
    exit /b 1
)
if not exist "%SOURCE_EXE%" (
    echo [ERROR] Source EXE was not found: "%SOURCE_EXE%"
    exit /b 1
)
if not exist "%SOURCE_IDENTITY%" (
    echo [ERROR] Source release identity was not found: "%SOURCE_IDENTITY%"
    exit /b 1
)
if not exist "%PYTHON_EXE%" (
    echo [ERROR] Build virtual environment Python was not found: "%PYTHON_EXE%"
    exit /b 1
)

echo [1/3] Verifying release checkout and signed provenance preflight...
"%PYTHON_EXE%" "%PUBLISH_SCRIPT%" --repo-dir "%BACKENDOS_PUBLIC_DEPLOY_REPO%" --private-key "%BACKENDOS_PROOF_PRIVATE_KEY%" --public-key "%BACKENDOS_PROOF_PUBLIC_KEY%" --track "%BACKENDOS_PROOF_TRACK%" --preflight-only --release-identity "%SOURCE_IDENTITY%"
if errorlevel 1 (
    echo [ERROR] Preflight failed. No release artifacts were copied.
    exit /b 1
)

echo [2/3] Copying and verifying artifact inputs...
powershell -NoProfile -ExecutionPolicy Bypass -Command ^
  "$ErrorActionPreference = 'Stop';" ^
  "$source = $env:SOURCE_EXE;" ^
  "$identity = $env:SOURCE_IDENTITY;" ^
  "$destination = $env:DEPLOY_EXE;" ^
  "$destinationIdentity = $env:DEPLOY_IDENTITY;" ^
  "function Get-Sha256([string]$path) { $sha = [System.Security.Cryptography.SHA256]::Create(); $stream = [System.IO.File]::OpenRead($path); try { return ([BitConverter]::ToString($sha.ComputeHash($stream))).Replace('-', '') } finally { $stream.Dispose(); $sha.Dispose() } };" ^
  "if (-not (Test-Path -LiteralPath $source -PathType Leaf)) { throw ('Source EXE missing: ' + $source) };" ^
  "if (-not (Test-Path -LiteralPath $identity -PathType Leaf)) { throw ('Release identity missing: ' + $identity) };" ^
  "if (-not (Test-Path -LiteralPath $env:BACKENDOS_PUBLIC_DEPLOY_REPO -PathType Container)) { throw 'Public deploy checkout is missing' };" ^
  "$sourceHash = Get-Sha256 $source; Copy-Item -LiteralPath $source -Destination $destination -Force;" ^
  "if ((Get-Sha256 $destination) -ne $sourceHash) { throw 'EXE SHA256 mismatch after copy' };" ^
  "Copy-Item -LiteralPath $identity -Destination $destinationIdentity -Force;" ^
  "if ((Get-Sha256 $identity) -ne (Get-Sha256 $destinationIdentity)) { throw 'Release identity SHA256 mismatch after copy' }"
if errorlevel 1 (
    echo [ERROR] Copy or verification failed. Publish was skipped.
    exit /b 1
)

echo [3/3] Splitting, signing, verifying, committing, and pushing release...
"%PYTHON_EXE%" "%PUBLISH_SCRIPT%" --repo-dir "%BACKENDOS_PUBLIC_DEPLOY_REPO%" --private-key "%BACKENDOS_PROOF_PRIVATE_KEY%" --public-key "%BACKENDOS_PROOF_PUBLIC_KEY%" --track "%BACKENDOS_PROOF_TRACK%"
set "PUBLISH_EXIT=%ERRORLEVEL%"
if not "%PUBLISH_EXIT%"=="0" (
    echo [ERROR] Signed release publish failed with exit code %PUBLISH_EXIT%.
    exit /b %PUBLISH_EXIT%
)

echo [SUCCESS] Signed manifest release published.
exit /b 0
