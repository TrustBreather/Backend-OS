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


def test_direct_source_launcher_delegates_electron_auto_start_before_port_reuse() -> None:
    launcher = (ROOT / "start_backend.bat").read_text(encoding="utf-8")
    auto_start = launcher.index('if /I "%BACKENDOS_ELECTRON_AUTO_START%"=="1"')
    port_reuse = launcher.index('REM Never open a second BackendOS console when the configured port is active.')

    assert auto_start < port_reuse
    assert '"!BACKEND_PYTHON!" "%~dp0backend_os_supervisor.py" start' in launcher
    assert 'set "SUPERVISOR_RC=!ERRORLEVEL!"' in launcher
    assert 'exit /b !SUPERVISOR_RC!' in launcher
    assert "call :PAUSE_IF_INTERACTIVE" in launcher
    assert 'if /I "%START_BACKEND_NO_PAUSE%"=="1" exit /b 0' in launcher
