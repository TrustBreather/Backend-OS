from pathlib import Path

import build_exe


def test_build_asset_copy_includes_backendos_terminal_profile_and_gif(tmp_path):
    source_dir = Path(__file__).resolve().parents[2]

    build_exe.copy_assets_to_dist(source_dir, tmp_path)

    start_backend = tmp_path / "start_backend.bat"
    assert start_backend.is_file()
    start_backend_text = start_backend.read_text(encoding="utf-8")
    assert "Never open a second BackendOS console" in start_backend_text
    assert 'cd /d "%~dp0"' in start_backend_text
    assert "provision_backendos_terminal.ps1" not in start_backend_text
    assert 'start "" "%BACKENDOS_WT_BIN%"' not in start_backend_text
    assert start_backend_text.count("pause") >= 2
    assert 'if exist "%~dp0gpt_agent.exe" goto :PACKAGED_START' in start_backend_text
    assert '"%~dp0gpt_agent.exe"' in start_backend_text
    assert (tmp_path / "provision_backendos_terminal.ps1").is_file()
    setup_backend = tmp_path / "setup_backendos.bat"
    assert setup_backend.is_file()
    setup_backend_text = setup_backend.read_text(encoding="utf-8")
    assert 'if /I "%BACKENDOS_SETUP_AUTO%"=="1" exit /b 0' in setup_backend_text
    assert "pause" in setup_backend_text
    start_all = tmp_path / "start_all.bat"
    assert start_all.is_file()
    start_all_text = start_all.read_text(encoding="utf-8")
    assert 'cd /d "%~dp0"' in start_all_text
    assert "provision_backendos_terminal.ps1" not in start_all_text
    assert 'start "" "%BACKENDOS_WT_BIN%"' not in start_all_text
    assert (
        tmp_path
        / "assets"
        / "backendos_terminal_animation"
        / "07_backendos_terminal_states.gif"
    ).is_file()
    assert not (tmp_path / "assets" / "backendos_terminal_animation" / "FLOW.md").exists()
    assert not (tmp_path / "assets" / "backendos_terminal_animation" / "TODO.md").exists()
