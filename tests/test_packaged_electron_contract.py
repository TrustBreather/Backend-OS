"""Static package-launcher contract for Electron release gating.

The present one-file BackendOS artifact does not carry the Electron host or
vendored ChatGPT runtime.  It must never silently accept Electron auto-start
and then launch only the Python executable.
"""

from pathlib import Path


ROOT = Path(__file__).resolve().parents[1]


def test_packaged_launcher_fails_closed_without_electron_sidecar() -> None:
    launcher = (ROOT / "start_all.bat").read_text(encoding="utf-8")
    packaged_start = launcher.rindex(":PACKAGED_LAUNCH")
    packaged_block = launcher[packaged_start:]

    assert 'if /I "%BACKENDOS_ELECTRON_AUTO_START%"=="1"' in packaged_block
    assert 'if not exist "%BACKENDOS_ELECTRON_DIR%\\package.json"' in packaged_block
    assert "requires an Electron release sidecar" in packaged_block
    assert packaged_block.index("requires an Electron release sidecar") < packaged_block.index('call "%~dp0start_tunnel.bat"')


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
    assert "MCP-Scanner is unavailable; BackendOS will continue without scanner results." in launcher
    assert "source-scanner-autostart.log" in launcher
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
