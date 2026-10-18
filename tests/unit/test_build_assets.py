from pathlib import Path

import build_exe


def test_build_asset_copy_includes_backendos_terminal_profile_and_gif(tmp_path):
    source_dir = Path(__file__).resolve().parents[2]

    build_exe.copy_assets_to_dist(source_dir, tmp_path)

    assert (tmp_path / "start_backend.bat").is_file()
    assert (tmp_path / "provision_backendos_terminal.ps1").is_file()
    assert (
        tmp_path
        / "assets"
        / "backendos_terminal_animation"
        / "07_backendos_terminal_states.gif"
    ).is_file()
