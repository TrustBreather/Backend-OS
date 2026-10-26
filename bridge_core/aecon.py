import os
import copy
import json
import re
import hashlib
import ntpath
import posixpath
from typing import Any

from .native_grammar_profiles import resolve_native_grammar_profile


_RESULT_LIKE_FIELDS = frozenset(
    {"result", "path", "file", "filename", "absolutepath", "query"}
)
_WINDOWS_PATH_START = re.compile(r"^[A-Za-z]:[\\/]")
_FILE_TOOL_NAMES = frozenset({"view_file", "read_file", "read_resource", "cat"})
_FILE_CONTENT_FIELDS = frozenset({"result", "content", "text", "body"})


def _normalize_semantic_key(value: Any) -> str:
    return re.sub(r"[^a-z0-9]", "", str(value or "").lower())


def _compression_disabled_for_field(field_name: str, compress_result: bool, compress_error: bool) -> bool:
    normalized_name = _normalize_semantic_key(field_name)
    return (
        (normalized_name in _RESULT_LIKE_FIELDS and not compress_result)
        or (normalized_name == "error" and not compress_error)
    )


def _is_file_tool(tool_name: Any) -> bool:
    normalized_name = str(tool_name or "").strip().lower()
    if normalized_name in _FILE_TOOL_NAMES:
        return True
    return normalized_name.rsplit(".", 1)[-1] in _FILE_TOOL_NAMES


def _compression_disabled_for_item_field(
    field_name: str,
    compress_result: bool,
    compress_error: bool,
    preserve_file_content: bool = False,
) -> bool:
    """Keep file-content fields opaque while allowing safe metadata compression."""

    if _compression_disabled_for_field(field_name, compress_result, compress_error):
        return True
    return preserve_file_content and _normalize_semantic_key(field_name) in _FILE_CONTENT_FIELDS

def _allocate_alias(text: str, aliases: dict[str, str]) -> str:
    """Allocate a deterministic alias that cannot overwrite another value."""

    digest = hashlib.md5(text.encode("utf-8")).hexdigest()
    for width in (4, 6, 8, 12, 16, 24, 32):
        alias = digest[:width]
        existing = aliases.get(alias)
        if existing is None or existing == text:
            aliases[alias] = text
            return alias

    # This is only reachable after a full-digest collision. Keep the alias
    # grammar-safe and deterministic instead of silently overwriting a value.
    suffix = 1
    while True:
        alias = f"{digest}{suffix:x}"
        existing = aliases.get(alias)
        if existing is None or existing == text:
            aliases[alias] = text
            return alias
        suffix += 1


def _serialized_size(value: Any) -> int | None:
    try:
        return len(json.dumps(value, ensure_ascii=False, separators=(",", ":")))
    except (TypeError, ValueError):
        return None


def _compression_is_smaller(original: Any, candidate: Any) -> bool:
    original_size = _serialized_size(original)
    candidate_size = _serialized_size(candidate)
    return (
        original_size is not None
        and candidate_size is not None
        and candidate_size < original_size
    )


def _path_flavor(value: str) -> str | None:
    if _WINDOWS_PATH_START.match(value) or value.startswith("\\\\"):
        return "windows"
    if value.startswith("/"):
        return "posix"
    return None


def _with_path_separator(value: str, flavor: str) -> str:
    separator = "\\" if flavor == "windows" else "/"
    if value.endswith(("\\", "/")):
        return value
    return value + separator


def _relative_path_lines(items: list[Any]) -> list[str] | None:
    """Flatten a pure path-list payload without accepting mixed text."""

    if not items or not all(isinstance(item, str) for item in items):
        return None

    lines: list[str] = []
    for item in items:
        item_lines = item.splitlines()
        if not item_lines:
            return None
        lines.extend(item_lines)

    if len(lines) < 2:
        return None

    cleaned = [line.strip() for line in lines]
    if any(not line or _path_flavor(line) is None for line in cleaned):
        return None
    if len({_path_flavor(line) for line in cleaned}) != 1:
        return None
    return cleaned


def _build_path_base_payload(
    items: list[Any],
) -> tuple[str, list[str]] | None:
    """Return ``(base, relative_items)`` for a safe, shallow path list.

    The deepest common directory is intentionally not always used.  If it
    would leave a bare filename in the result, the base moves up one level so
    the result keeps directory context such as ``src\\alpha.py``.
    """

    lines = _relative_path_lines(items)
    if lines is None:
        return None

    flavor = _path_flavor(lines[0])
    path_module = ntpath if flavor == "windows" else posixpath
    normalized = [path_module.normpath(line) for line in lines]
    try:
        base = path_module.commonpath(normalized)
    except (TypeError, ValueError):
        return None

    def relative_values(candidate: str) -> list[str] | None:
        try:
            values = [path_module.relpath(path, candidate) for path in normalized]
        except (TypeError, ValueError):
            return None
        if any(value in {"", "."} or value.startswith("..") for value in values):
            return None
        return values

    relatives = relative_values(base)
    if relatives is None:
        return None

    separator = "\\" if flavor == "windows" else "/"
    # Preserve at least one directory component in every relative item.  This
    # avoids reducing the payload to opaque basenames such as alpha.py.
    if any(separator not in value and ("/" not in value) for value in relatives):
        parent = path_module.dirname(base.rstrip("\\/"))
        if parent == base or not parent:
            return None
        base = parent
        relatives = relative_values(base)
        if relatives is None or any(
            separator not in value and ("/" not in value) for value in relatives
        ):
            return None

    base = _with_path_separator(base, flavor)
    relative_text = "\n".join(relatives)
    original_text = "\n".join(lines)
    declaration = f"path_base={base}\n"
    if len(declaration) + len(relative_text) >= len(original_text):
        return None
    return base, relatives


def prepare_unicode_frame_payload(
    tool_name: str,
    items: list[Any],
    *,
    compress_result: bool = True,
    syntax_version: Any = None,
) -> tuple[Any, str | None]:
    """Prepare Unicode Frame payload and optional frame-level path base.

    This intentionally does not call the legacy AECON envelope builder.  The
    Unicode Frame consumer receives one semantic ``path_base`` declaration
    before ``result`` instead of ``@@`` metadata inside the result payload.
    """

    profile = resolve_native_grammar_profile(syntax_version)
    if (
        not profile.aecon_result_path_base_enabled
        or not compress_result
    ):
        return items, None

    compressed = _build_path_base_payload(items)
    if compressed is None:
        return items, None
    path_base, relative_items = compressed
    relative_text = "\n".join(relative_items)
    return relative_text, path_base

def _factor_consecutive_paths_in_text(
    text: str, syntax_version: Any = None
) -> str:
    """Factor repeated paths only for profiles that explicitly support it.

    This helper writes a mini batch representation into a result string.  It
    is therefore an AECON codec operation, not a generic native-grammar
    operation.  Unicode profiles deliberately disable it because their
    prompt contract requires complete item values and does not declare
    prefix/suffix factoring.
    """

    profile = resolve_native_grammar_profile(syntax_version)
    if not profile.aecon_path_factorization_enabled:
        return text

    item_prefix = profile.batch_item_prefix
    scope_end = profile.batch_scope_end

    if not isinstance(text, str): return text
    lines = text.split('\n')
    if len(lines) < 2: return text
    
    path_pattern = re.compile(r'((?:[A-Za-z]:\\|/)(?:[^ \t\r\n"\'<>|]+|[ \t]+[^ \t\r\n"\'<>|]+)+|@@[a-f0-9]+[/\\][^ \t\r\n"\'<>|]+)')
    out_lines = []
    i = 0
    while i < len(lines):
        common_dir = None
        m = path_pattern.search(lines[i])
        if m:
            path_str = m.group(1)
            if '\\' in path_str and not path_str.startswith('/'):
                d = path_str.rsplit('\\', 1)[0] + '\\'
            elif '/' in path_str:
                d = path_str.rsplit('/', 1)[0] + '/'
            else:
                d = ""
                
            if d and len(d) >= 15:
                common_dir = d
                    
        if common_dir:
            j = i + 1
            while j < len(lines):
                mj = path_pattern.search(lines[j])
                if mj:
                    path_str_j = mj.group(1)
                    if path_str_j.startswith(common_dir):
                        j += 1
                        continue
                break
            
            if j - i > 1:
                out_lines.append(f"@@+ path = {common_dir}")
                for k in range(i, j):
                    new_line = lines[k].replace(common_dir, item_prefix, 1)
                    out_lines.append(new_line)
                if scope_end:
                    out_lines.append(scope_end)
                i = j
                continue
                
        out_lines.append(lines[i])
        i += 1
        
    return '\n'.join(out_lines)

def _compress_repeated_lines(text: str) -> str:
    if not isinstance(text, str):
        return text
    lines = text.split('\n')
    if len(lines) < 4:
        return text
    
    compressed = []
    current_line = lines[0]
    count = 1
    
    for line in lines[1:]:
        if line == current_line:
            count += 1
        else:
            if count > 3:
                compressed.append(f"{current_line}\n... [Repeated {count-1} more times]")
            else:
                compressed.extend([current_line] * count)
            current_line = line
            count = 1
            
    if count > 3:
        compressed.append(f"{current_line}\n... [Repeated {count-1} more times]")
    else:
        compressed.extend([current_line] * count)
        
    return '\n'.join(compressed)

def _repair_conpty_wrap(text: str) -> str:
    """
    Detects and repairs Windows ConPTY terminal wrapping artifacts.
    When a string exceeds terminal width, ConPTY inserts a newline and duplicates the character at the boundary.
    Example: "abcde" wrapped at 3 chars -> "abc\ncde"
    """
    if not isinstance(text, str):
        return text
        
    lines = text.split('\n')
    if len(lines) < 2:
        return text
    
    # Calculate terminal width based on lines that are likely wrapped (ignoring massive JSON/Base64 lines and injected wrapper lines)
    valid_lengths = [len(l) for l in lines if len(l) <= 400 and not (l.startswith('[') and l.endswith(']'))]
    max_len = max(valid_lengths) if valid_lengths else max(len(l) for l in lines)
    
    out = []
    i = 0
    while i < len(lines):
        line = lines[i]
        merged = line
        j = i + 1
        
        while j < len(lines):
            next_line = lines[j]
            last_segment = merged.rsplit('\n', 1)[-1]
            overlap_len = 0
            if len(last_segment) > 1 and len(next_line) > 1:
                if last_segment[-2:] == next_line[:2]:
                    overlap_len = 2
                elif last_segment[-1] == next_line[0]:
                    overlap_len = 1
            elif len(last_segment) > 0 and len(next_line) > 0:
                if last_segment[-1] == next_line[0]:
                    overlap_len = 1
                    
            if overlap_len > 0 and \
               len(last_segment) >= 8 and \
               len(last_segment) >= (max_len - 3) and \
               last_segment[-1].strip() != '':
                merged = merged + next_line[overlap_len:]
                j += 1
            else:
                break
        
        if j > i + 1:
            out.append(merged)
            i = j
        else:
            out.append(line)
            i += 1

    return '\n'.join(out)

def apply_aecon_compression(
    merged_results: dict,
    compress_result: bool = True,
    compress_error: bool = True,
    syntax_version: Any = None,
) -> dict:
    """
    Applies Advanced Error & Context Output Normalization (AECON)
    to compress repetitive paths and error messages.
    """
    profile = resolve_native_grammar_profile(syntax_version)
    original_results = merged_results
    merged_results = copy.deepcopy(merged_results)

    compressed_results = {}
    for t_name, t_data in merged_results.items():
        if isinstance(t_data, dict):
            items = t_data.get("items", [])
            is_wrapped = True
        elif isinstance(t_data, list):
            items = t_data
            is_wrapped = False
        else:
            compressed_results[t_name] = t_data
            continue
            
        if not isinstance(items, list):
            compressed_results[t_name] = t_data
            continue

        is_str_list = all(isinstance(x, str) for x in items)
        is_dict_list = all(isinstance(x, dict) for x in items)
        is_file_tool = _is_file_tool(t_name)
        preserve_file_content = is_file_tool and is_dict_list

        # A bare list of absolute paths is a path-list result even when the
        # producer is named read_file.  File-content results normally carry
        # content in object fields; those fields remain opaque below.
        if is_file_tool and is_str_list:
            current_compress_result = bool(
                compress_result and _build_path_base_payload(items) is not None
            )
        else:
            current_compress_result = compress_result

        # Repair terminal wrapping only for fields that are enabled for this tool.
        # Disabled result/error fields must remain byte-for-byte unchanged.
        for i, item in enumerate(items):
            if isinstance(item, dict):
                for k, v in item.items():
                    if isinstance(v, str) and not _compression_disabled_for_item_field(
                        k,
                        current_compress_result,
                        compress_error,
                        preserve_file_content,
                    ):
                        item[k] = _repair_conpty_wrap(v)
            elif isinstance(item, str) and current_compress_result:
                items[i] = _repair_conpty_wrap(item)

        # Pure path lists use the semantic path_base codec for every profile.
        # Frame-capable profiles render the declaration before result; legacy
        # JSON profiles keep the same information in a minimal path_base/items
        # object instead of exposing @@ compression metadata.
        if profile.aecon_result_path_base_enabled and is_str_list and current_compress_result:
            path_base_payload = _build_path_base_payload(items)
            if path_base_payload is not None:
                path_base, relative_items = path_base_payload
                if is_wrapped:
                    candidate = copy.deepcopy(t_data)
                    candidate["path_base"] = path_base
                    candidate["items"] = relative_items
                else:
                    candidate = {
                        "path_base": path_base,
                        "items": relative_items,
                    }
                if _compression_is_smaller(original_results[t_name], candidate):
                    compressed_results[t_name] = candidate
                    continue
        
        # 1. Compress repeated lines in all string values FIRST
        if is_dict_list:
            for item in items:
                for k, v in item.items():
                    if isinstance(v, str):
                        if _compression_disabled_for_item_field(
                            k,
                            current_compress_result,
                            compress_error,
                            preserve_file_content,
                        ):
                            continue
                        item[k] = _compress_repeated_lines(v)
        elif is_str_list:
            if current_compress_result:
                items = [_compress_repeated_lines(x) for x in items]

        # 2. Extract common prefix from path_key if it exists and is a path
        path_key = None
        paths = []
        if is_str_list and current_compress_result:
            paths = items
        elif is_dict_list and current_compress_result:
            for k in ["path", "file", "filename", "AbsolutePath", "query"]:
                if all(k in x and isinstance(x[k], str) for x in items):
                    # verify it looks like a path (not a command)
                    valid_paths = [x[k] for x in items if re.match(r'^([A-Za-z]:[\\/]|/)', x[k]) and not x[k].startswith('Get-')]
                    if len(valid_paths) == len(items):
                        paths = [x[k] for x in items]
                        path_key = k
                        break
        
        # 3. Find any common workspace path prefix across ALL strings
        all_strings = []
        if is_str_list and current_compress_result:
            all_strings.extend(items)
        elif is_dict_list:
            for item in items:
                for k, v in item.items():
                    if isinstance(v, str):
                        if _compression_disabled_for_item_field(
                            k,
                            current_compress_result,
                            compress_error,
                            preserve_file_content,
                        ):
                            continue
                        all_strings.append(v)
                        
        path_matches = []
        for s in all_strings:
            # Skip massive strings to avoid regex thread blocking (ReDoS)
            search_str = s if len(s) < 20000 else s[:20000]
            matches = re.findall(r'(?:[A-Za-z]:\\|/)(?:[^ \t\r\n"\'<>|]+|[ \t]+[^ \t\r\n"\'<>|]+)+', search_str)
            if matches:
                path_matches.extend([m.strip() for m in matches if len(m.strip()) > 5])
        
        common_ws_prefix = ""
        if len(path_matches) > 1:
            # Group by drive to avoid ValueError in commonpath
            drives = {}
            for p in path_matches:
                drive = '/' if p.startswith('/') else p[:2].lower()
                drives.setdefault(drive, []).append(p)
            
            if drives:
                largest_group = max(drives.values(), key=len)
                if len(largest_group) > 1:
                    try:
                        c = os.path.commonpath(largest_group)
                        if c and len(c) > 3:
                            common_ws_prefix = c
                    except Exception:
                        pass
        elif len(path_matches) == 1:
            # Single path match — extract the directory portion as prefix
            single = path_matches[0]
            if '\\' in single and not single.startswith('/'):
                d = single.rsplit('\\', 1)[0]
                if len(d) > 10:  # Only alias if directory is meaningfully long
                    common_ws_prefix = d
            elif '/' in single:
                d = single.rsplit('/', 1)[0]
                if len(d) > 10:
                    common_ws_prefix = d

        # 4. Extract common string prefix dynamically (NO HARDCODING)
        # To handle edge cases where a batch has MIXED errors (e.g. 5x 'ENOENT' and 2x 'Access Denied'),
        # we group strings by their first 20 characters and find common prefixes per group.
        field_prefixes = {} # maps actual common prefix -> hash
        if is_dict_list:
            keys_to_alias = set()
            for item in items:
                for k, v in item.items():
                    if isinstance(v, str):
                        if _compression_disabled_for_item_field(
                            k,
                            current_compress_result,
                            compress_error,
                            preserve_file_content,
                        ):
                            continue
                        keys_to_alias.add(k)
                        
            for k in sorted(keys_to_alias):
                # Filter out values that are extremely large (e.g. file contents). 
                # field_prefixes is only meant for aliasing repetitive error messages.
                vals = [x[k] for x in items if k in x and isinstance(x[k], str) and len(x[k]) < 2000]
                groups = {}
                for v in vals:
                    if len(v) >= 20:
                        prefix = v[:20]
                        groups.setdefault(prefix, []).append(v)
                
                for prefix, group_vals in groups.items():
                    if len(group_vals) > 1:
                        c_prefix = os.path.commonprefix(group_vals)
                        if 15 <= len(c_prefix) < 1000:
                            field_prefixes[c_prefix] = None
                        
        compressed = False
        final_common_prefix = ""
        if len(paths) > 1:
            drives = {}
            for p in paths:
                drive = '/' if p.startswith('/') else p[:2].lower()
                drives.setdefault(drive, []).append(p)
            
            if drives:
                largest_group = max(drives.values(), key=len)
                if len(largest_group) > 1:
                    try:
                        normalized_paths = [os.path.normpath(p) for p in largest_group]
                        c = os.path.commonpath(normalized_paths)
                        if c and len(c) > 3:
                            final_common_prefix = c
                    except Exception:
                        pass

        if common_ws_prefix and len(common_ws_prefix) > len(final_common_prefix):
            final_common_prefix = common_ws_prefix

        # Apply replacements
        alias_registry: dict[str, str] = {}
        for prefix in sorted(field_prefixes):
            field_prefixes[prefix] = _allocate_alias(prefix, alias_registry)

        path_alias_hash = None
        
        fwd = ""
        dbl = ""
        h_fwd = ""
        h_dbl = ""
        
        if final_common_prefix:
            path_alias_hash = _allocate_alias(final_common_prefix, alias_registry)
            fwd = final_common_prefix.replace("\\", "/")
            if fwd != final_common_prefix:
                h_fwd = _allocate_alias(fwd, alias_registry)
                
            dbl = final_common_prefix.replace("\\", "\\\\")
            if dbl != final_common_prefix:
                h_dbl = _allocate_alias(dbl, alias_registry)
            
        if final_common_prefix or field_prefixes:
            # Sort prefixes once outside the loop
            sorted_field_prefixes = sorted(field_prefixes.items(), key=lambda x: len(x[0]), reverse=True)
            
            comp_items = []
            for idx, item in enumerate(items):
                if is_dict_list:
                    new_item = {}
                    for k, v in item.items():
                        if isinstance(v, str):
                            if _compression_disabled_for_item_field(
                                k,
                                current_compress_result,
                                compress_error,
                                preserve_file_content,
                            ):
                                new_item[k] = v
                                continue

                            val = v
                            # Strip common field prefix (handles multiple mixed errors)
                            for pref, h in sorted_field_prefixes:
                                if val.startswith(pref):
                                    val = val.replace(pref, f"@@{h}", 1)
                                    break
                            
                            if final_common_prefix:
                                val = val.replace(final_common_prefix, f"@@{path_alias_hash}")
                                
                                if h_fwd and fwd in val:
                                    val = val.replace(fwd, f"@@{h_fwd}")
                                    
                                if h_dbl and dbl in val:
                                    val = val.replace(dbl, f"@@{h_dbl}")
                                    
                            new_item[k] = val
                        else:
                            new_item[k] = v
                    comp_items.append(new_item)
                else:
                    val = item
                    if current_compress_result and final_common_prefix:
                        val = val.replace(final_common_prefix, f"@@{path_alias_hash}")
                        
                        if h_fwd and fwd in val:
                            val = val.replace(fwd, f"@@{h_fwd}")
                            
                        if h_dbl and dbl in val:
                            val = val.replace(dbl, f"@@{h_dbl}")
                    comp_items.append(val)
                    
            res = {}
            if final_common_prefix:
                res["@@common_prefix"] = final_common_prefix
                
            all_aliases = dict(alias_registry)
                
            if all_aliases:
                res["@@aliases"] = all_aliases
                
            for idx, item in enumerate(comp_items):
                if is_dict_list:
                    for k, v in item.items():
                        if isinstance(v, str) and not _compression_disabled_for_item_field(
                            k,
                            current_compress_result,
                            compress_error,
                            preserve_file_content,
                        ):
                            item[k] = _factor_consecutive_paths_in_text(
                                v, syntax_version=syntax_version
                            )
                elif current_compress_result and isinstance(item, str):
                    comp_items[idx] = _factor_consecutive_paths_in_text(
                        item, syntax_version=syntax_version
                    )
                    
            res["items"] = comp_items
            
            if is_wrapped:
                t_data.update(res)
                candidate = t_data
            else:
                candidate = res
            if _compression_is_smaller(original_results[t_name], candidate):
                compressed_results[t_name] = candidate
            else:
                compressed_results[t_name] = copy.deepcopy(original_results[t_name])
            compressed = True
            
        if not compressed:
            for idx, item in enumerate(items):
                if is_dict_list:
                    for k, v in item.items():
                        if isinstance(v, str) and not _compression_disabled_for_item_field(
                            k,
                            current_compress_result,
                            compress_error,
                            preserve_file_content,
                        ):
                            item[k] = _factor_consecutive_paths_in_text(
                                v, syntax_version=syntax_version
                            )
                elif current_compress_result and isinstance(item, str):
                    items[idx] = _factor_consecutive_paths_in_text(
                        item, syntax_version=syntax_version
                    )
            
            candidate = t_data if is_wrapped else items
            if _compression_is_smaller(original_results[t_name], candidate):
                compressed_results[t_name] = candidate
            else:
                compressed_results[t_name] = copy.deepcopy(original_results[t_name])
            
    return compressed_results
