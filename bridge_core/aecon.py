import os

def apply_aecon_compression(merged_results: dict) -> dict:
    """
    Applies Advanced Error & Context Output Normalization (AECON)
    to compress tool output JSON by factoring out common prefixes
    from file paths and string values.
    """
    compressed_results = {}
    for t_name, items in merged_results.items():
        paths = []
        is_str_list = all(isinstance(x, str) for x in items)
        is_dict_list = all(isinstance(x, dict) for x in items)
        
        path_key = None
        if is_str_list:
            paths = items
        elif is_dict_list:
            for k in ["path", "file", "filename", "AbsolutePath", "query"]:
                if all(k in x and isinstance(x[k], str) for x in items):
                    paths = [x[k] for x in items]
                    path_key = k
                    break
                    
        compressed = False
        if len(paths) > 1:
            try:
                # Safely extract common prefix
                normalized_paths = [os.path.normpath(p) for p in paths]
                common = os.path.commonpath(normalized_paths)
                if common and len(common) > 3:
                    if not common.endswith(os.sep):
                        common += os.sep
                    
                    comp_items = []
                    for idx, p in enumerate(normalized_paths):
                        rel_path = p.replace(common, "", 1)
                        if is_dict_list:
                            new_item = {}
                            for k, v in items[idx].items():
                                if k == path_key:
                                    new_item[k] = rel_path
                                elif isinstance(v, str):
                                    # Remove common prefix from strings (like error messages)
                                    val = v.replace(common, "")
                                    common_fwd = common.replace("\\", "/")
                                    if common_fwd != common:
                                        val = val.replace(common_fwd, "")
                                    new_item[k] = val
                                else:
                                    new_item[k] = v
                            comp_items.append(new_item)
                        else:
                            comp_items.append(rel_path)
                    
                    compressed_results[t_name] = {
                        "_common_prefix": common,
                        "items": comp_items
                    }
                    compressed = True
            except Exception:
                pass
        
        if not compressed:
            compressed_results[t_name] = items
            
    return compressed_results
