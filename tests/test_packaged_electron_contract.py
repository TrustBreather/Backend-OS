"""Static package-launcher contract for the embedded Electron release lane."""

from pathlib import Path


ROOT = Path(__file__).resolve().parents[1]


def test_packaged_launcher_checks_materialized_electron_bundle() -> None:
    launcher = (ROOT / "start_all.bat").read_text(encoding="utf-8")
    packaged_start = launcher.rindex(":PACKAGED_LAUNCH")
    packaged_block = launcher[packaged_start:]

    assert "call :WAIT_FOR_PACKAGED_SIDECARS" in packaged_block
    assert "managed-sidecar-attestation.json" in packaged_block
    assert "bundle_manifest.json" in packaged_block
    assert "external_electron\\BackendOS-Electron.exe" in packaged_block
    assert "MCP-Scanner\\MCP-Scanner.exe" in packaged_block
    assert packaged_block.index('start /min "BackendOS EXE" "%~dp0gpt_agent.exe"') < packaged_block.index("bundle_manifest.json")


def test_packaged_server_owns_opt_in_electron_start_without_system_python():
    app_source = (ROOT / "app.py").read_text(encoding="utf-8")
    supervisor_source = (ROOT / "backend_os_supervisor.py").read_text(encoding="utf-8")

    assert "_start_packaged_services_if_requested" in app_source
    assert "await asyncio.to_thread(repair_electron, config)" in app_source
    assert "await asyncio.to_thread(start_scanner, config)" in app_source
    assert 'BACKENDOS_SOURCE_SCANNER_OWNER' in app_source
    assert 'await asyncio.to_thread(stop_service, config, "scanner")' in app_source
    assert "pathlib.Path(sys.executable).resolve().parent" in supervisor_source
    assert 'ROOT / "external_electron"' in supervisor_source


def test_direct_source_launcher_keeps_backend_foreground_and_reconciles_electron() -> None:
    launcher = (ROOT / "start_backend.bat").read_text(encoding="utf-8")
    scanner_reconcile = launcher.index('repair --scanner-only')
    auto_start = launcher.index('if /I "%BACKENDOS_ELECTRON_AUTO_START%"=="1"')
    port_reuse = launcher.index(
        "REM Never open a second BackendOS console when a healthy BackendOS already owns"
    )
    foreground_launch = launcher.index("python launcher.py")

    assert auto_start < scanner_reconcile < port_reuse
    assert 'if /I "%MCP_SCANNER_AUTO_START%"=="1"' in launcher
    assert 'set "BACKENDOS_SOURCE_SCANNER_OWNER=0"' in launcher
    assert 'set "BACKENDOS_SOURCE_SCANNER_OWNER=1"' in launcher
    assert "MCP-Scanner is unavailable; BackendOS will continue without scanner results." in launcher
    assert "source-scanner-autostart.log" in launcher
    assert 'backend_os_supervisor.py" stop --scanner-only' in launcher
    assert '"!BACKEND_PYTHON!" "%~dp0backend_os_supervisor.py" repair --electron-only' in launcher
    assert (
        '"!BACKEND_PYTHON!" "%~dp0backend_os_supervisor.py" repair --electron-only '
        '>> "%~dp0.gpt-agent\\supervisor\\source-electron-autostart.log" 2>&1'
    ) in launcher
    reuse_block = launcher[launcher.index('if "%ERRORLEVEL%"=="0" ('):launcher.index(
        "echo ========================================"
    )]
    assert "Electron Provider Studio is ready." in reuse_block
    assert "call :PAUSE_IF_INTERACTIVE" not in reuse_block.split(
        "if not \"!SUPERVISOR_RC!\"==\"0\"", 1
    )[0]
    assert (
        'start "" /b "!BACKEND_PYTHON!" "%~dp0backend_os_supervisor.py" '
        'repair --electron-only --wait-for-backend'
    ) in launcher
    assert 'set "SUPERVISOR_RC=!ERRORLEVEL!"' in launcher
    assert launcher.index("Electron Provider Studio will start after BackendOS reports healthy.") < foreground_launch
    assert '"%~dp0backend_os_supervisor.py" start\n' not in launcher.replace("\r\n", "\n")
    assert "Invoke-RestMethod" in launcher
    assert "/health" in launcher
    assert "netstat -ano -p tcp" not in launcher
    assert "call :PAUSE_IF_INTERACTIVE" in launcher
    assert 'if /I "%START_BACKEND_NO_PAUSE%"=="1" exit /b 0' in launcher
