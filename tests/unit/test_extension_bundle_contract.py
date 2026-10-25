import json

from utils.extension_bundle_contract import (
    find_missing_extension_references,
    find_tree_differences,
)


def test_extension_bundle_contract_catches_manifest_and_source_asset_gaps(tmp_path):
    extension_root = tmp_path / "extension bus"
    extension_root.mkdir()
    (extension_root / "manifest.json").write_text(
        json.dumps(
            {
                "action": {
                    "default_icon": {
                        "16": "assets/generated/icon-16.png",
                    }
                }
            }
        ),
        encoding="utf-8",
    )
    (extension_root / "popup.js").write_text(
        'const icon = "assets/generated/icon-64.png";\n', encoding="utf-8"
    )

    missing = find_missing_extension_references(extension_root)

    assert any("icon-16.png" in item for item in missing)
    assert any("icon-64.png" in item for item in missing)


def test_extension_bundle_contract_accepts_complete_manifest_and_source_assets(tmp_path):
    extension_root = tmp_path / "extension bus"
    asset_root = extension_root / "assets" / "generated"
    asset_root.mkdir(parents=True)
    (asset_root / "icon-16.png").write_bytes(b"png-16")
    (asset_root / "icon-64.png").write_bytes(b"png-64")
    (extension_root / "manifest.json").write_text(
        json.dumps(
            {
                "action": {
                    "default_icon": {
                        "16": "assets/generated/icon-16.png",
                    }
                }
            }
        ),
        encoding="utf-8",
    )
    (extension_root / "popup.js").write_text(
        'const icon = "assets/generated/icon-64.png";\n', encoding="utf-8"
    )

    assert find_missing_extension_references(extension_root) == []


def test_extension_asset_tree_contract_catches_missing_and_changed_files(tmp_path):
    source_root = tmp_path / "source-assets"
    bundle_root = tmp_path / "bundle-assets"
    source_root.mkdir()
    bundle_root.mkdir()
    (source_root / "icon.png").write_bytes(b"source-icon")
    (source_root / "nested.bin").write_bytes(b"source-nested")
    (bundle_root / "icon.png").write_bytes(b"source-ICON")

    differences = find_tree_differences(source_root, bundle_root)

    assert "asset content mismatch: icon.png" in differences
    assert "missing asset file: nested.bin" in differences
