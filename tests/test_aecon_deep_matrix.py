import copy
import json
import ntpath
import posixpath
import re

import pytest

from bridge_core.aecon import apply_aecon_compression, prepare_unicode_frame_payload
from bridge_core.pipeline.context import PipelineContext
from bridge_core.pipeline.message_normalizer import MessageNormalizer


PROFILES = ("standard", "beta", "unicode_batch_v1", "unicode_frame_v1")
TOOLS = ("run_command", "read_file")
STREAM_NAMES = (
    "req-01.ndjson",
    "deepseek-02.ndjson",
    "req-03.ndjson",
    "deepseek-04.ndjson",
    "req-05.ndjson",
    "deepseek-06.ndjson",
)


def _paths(root, separator):
    return [root + separator + "streams" + separator + name for name in STREAM_NAMES]


PATH_STYLE_ROOTS = {
    "windows_drive": (
        r"C:\Users\NCO\OneDrive\Desktop\New folder (22)\backend-os-kernel-integrated\.gpt-agent\swarm",
        "\\",
    ),
    "windows_unicode": (
        r"D:\Dữ liệu\Không gian\backend-os-kernel-integrated\.gpt-agent\swarm",
        "\\",
    ),
    "windows_unc": (
        r"\\fileserver\engineering\backend-os-kernel-integrated\.gpt-agent\swarm",
        "\\",
    ),
    "windows_extended": (
        r"\\?\C:\Users\NCO\OneDrive\Desktop\New folder (22)\backend-os-kernel-integrated\.gpt-agent\swarm",
        "\\",
    ),
    "posix": (
        "/srv/backend-os-kernel-integrated/.gpt-agent/swarm",
        "/",
    ),
}
PATH_STYLES = {
    style_name: _paths(root, separator)
    for style_name, (root, separator) in PATH_STYLE_ROOTS.items()
}
PATH_LAYOUTS = ("same_directory", "sibling_directories", "nested_directories")


def _layout_paths(style_name, layout):
    root, separator = PATH_STYLE_ROOTS[style_name]
    if layout == "same_directory":
        return _paths(root, separator)
    if layout == "sibling_directories":
        directories = ("src", "tests", "docs", "scripts", "assets", "examples")
    else:
        directories = (
            "src/core",
            "src/adapters/http",
            "tests/unit",
            "tests/integration",
            "docs/reference",
            "scripts/release",
        )
    return [
        root + separator + directory.replace("/", separator) + separator + name
        for directory, name in zip(directories, STREAM_NAMES)
    ]


def _path_module(value):
    if value.startswith("\\\\") or re.match(r"^[A-Za-z]:[\\/]", value):
        return ntpath
    return posixpath


def _normalized_paths(paths):
    path_module = _path_module(paths[0])
    return [path_module.normpath(path) for path in paths]


def _restore_path_base(path_base, relative_items):
    path_module = _path_module(path_base)
    return [path_module.normpath(path_module.join(path_base, item)) for item in relative_items]


def _normalize_tool_result(profile, tool_name, items, *, compress_result=True, compress_error=True):
    ctx = PipelineContext(
        request=None,
        messages=[
            {
                "role": "tool",
                "name": tool_name,
                "tool_call_id": f"call-{profile}-{tool_name}",
                "content": json.dumps(items, ensure_ascii=False),
            }
        ],
        bridge_settings={
            "native_grammar_syntax_version": profile,
            "use_output_compression": True,
            "aecon_compress_result": compress_result,
            "aecon_compress_error": compress_error,
        },
    )
    MessageNormalizer.format_chat_history(ctx)
    return ctx


CODEC_CASES = [
    pytest.param(
        style_name,
        layout,
        profile,
        tool_name,
        id=f"{style_name}-{layout}-{profile}-{tool_name}",
    )
    for style_name in PATH_STYLES
    for layout in PATH_LAYOUTS
    for profile in PROFILES
    for tool_name in TOOLS
]


@pytest.mark.parametrize("style_name,layout,profile,tool_name", CODEC_CASES)
def test_path_base_codec_round_trips_and_is_idempotent(
    style_name, layout, profile, tool_name
):
    paths = _layout_paths(style_name, layout)
    original = {tool_name: copy.deepcopy(paths)}
    before = copy.deepcopy(original)

    compressed = apply_aecon_compression(
        original,
        compress_result=True,
        compress_error=True,
        syntax_version=profile,
    )

    assert original == before
    payload = compressed[tool_name]
    assert set(payload) == {"path_base", "items"}
    assert _restore_path_base(payload["path_base"], payload["items"]) == _normalized_paths(paths)
    assert apply_aecon_compression(
        compressed,
        compress_result=True,
        compress_error=True,
        syntax_version=profile,
    ) == compressed


FRAME_CASES = [
    pytest.param(style_name, layout, id=f"{style_name}-{layout}")
    for style_name in PATH_STYLES
    for layout in PATH_LAYOUTS
]


@pytest.mark.parametrize("style_name,layout", FRAME_CASES)
def test_unicode_frame_path_base_round_trips_every_windows_and_posix_style(
    style_name, layout
):
    paths = _layout_paths(style_name, layout)

    payload, path_base = prepare_unicode_frame_payload(
        "read_file",
        paths,
        compress_result=True,
        syntax_version="unicode_frame_v1",
    )

    assert path_base is not None
    assert isinstance(payload, str)
    assert _restore_path_base(path_base, payload.splitlines()) == _normalized_paths(paths)


NORMALIZER_CASES = [
    pytest.param(style_name, layout, profile, id=f"{style_name}-{layout}-{profile}")
    for style_name in PATH_STYLES
    for layout in PATH_LAYOUTS
    for profile in PROFILES
]


@pytest.mark.parametrize("style_name,layout,profile", NORMALIZER_CASES)
def test_message_normalizer_preserves_path_base_semantics(
    style_name, layout, profile
):
    paths = _layout_paths(style_name, layout)
    ctx = _normalize_tool_result(profile, "read_file", paths)

    if profile == "unicode_frame_v1":
        path_base = next(
            line.split("=", 1)[1]
            for line in ctx.last_raw.splitlines()
            if line.startswith("path_base=")
        )
        body = ctx.last_raw.split("result=「\n", 1)[1].rsplit("\n」", 1)[0]
        relative_items = body.splitlines()
    else:
        payload = json.loads(ctx.last_raw)["read_file"]
        path_base = payload["path_base"]
        relative_items = payload["items"]

    assert _restore_path_base(path_base, relative_items) == _normalized_paths(paths)


@pytest.mark.parametrize("profile", PROFILES)
@pytest.mark.parametrize("field_name", ("error", "Error", "ERROR"))
@pytest.mark.parametrize("compress_error", (False, True))
def test_error_toggle_is_case_insensitive_and_independent(profile, field_name, compress_error):
    payload = {
        "run_command": [
            {
                field_name: "ERROR: " + PATH_STYLES["windows_drive"][index],
                "result": f"result-{index}",
            }
            for index in range(6)
        ]
    }
    before = copy.deepcopy(payload)

    compressed = apply_aecon_compression(
        payload,
        compress_result=False,
        compress_error=compress_error,
        syntax_version=profile,
    )

    assert payload == before
    if not compress_error:
        assert compressed == before
    else:
        output_items = compressed["run_command"]["items"]
        assert [item["result"] for item in output_items] == [
            item["result"] for item in before["run_command"]
        ]
        assert any(item[field_name] != before_item[field_name] for item, before_item in zip(output_items, before["run_command"]))


@pytest.mark.parametrize(
    "paths",
    (
        [PATH_STYLES["windows_drive"][0], PATH_STYLES["posix"][0]],
        [PATH_STYLES["windows_drive"][0], PATH_STYLES["windows_unc"][0]],
        [r"C:\first\src\a.py", r"D:\second\src\b.py"],
        [r"\\one\share\src\a.py", r"\\two\share\src\b.py"],
    ),
)
def test_incompatible_path_roots_are_safe_noops(paths):
    payload = {"run_command": paths}

    compressed = apply_aecon_compression(
        payload,
        compress_result=True,
        compress_error=True,
        syntax_version="unicode_frame_v1",
    )

    assert compressed == payload
