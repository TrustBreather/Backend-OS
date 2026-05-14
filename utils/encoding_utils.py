import pathlib
import unicodedata

def _normalize_unicode_path(path_str: str) -> str:
    """
    Normalize Unicode path for Windows compatibility.
    Handles Unicode characters that might cause issues on Windows filesystem.
    """
    try:
        return unicodedata.normalize('NFC', path_str)
    except Exception:
        return path_str

# Alias matching modularization blueprint requirements
normalize_unicode = _normalize_unicode_path

def infer_encoding_from_path(file_path: str) -> str:
    """
    Infer encoding from file extension and name:
    - .json, .yaml, .yml, .js, .ts, .jsx, .tsx, .html, .css, .py, .md, .xml, .svg → utf-8 (no BOM)
    - Special files without extension: .env, .gitignore, Dockerfile → utf-8 (no BOM)
    - .txt, .log, .csv → utf-8-sig (BOM for Notepad compatibility)
    - Default: utf-8-sig (backward compatible)
    """
    p = pathlib.Path(file_path)
    ext = p.suffix.lower()
    name_lower = p.name.lower()
    
    no_bom_exts = {
        ".json", ".yaml", ".yml", ".js", ".ts", ".jsx", ".tsx", 
        ".html", ".css", ".py", ".md", ".xml", ".svg", ".toml",
        ".ini", ".conf", ".config"
    }
    
    no_bom_names = {
        ".env", ".gitignore", ".dockerignore", "dockerfile", 
        ".editorconfig", ".prettierrc", ".eslintrc"
    }
    
    bom_exts = {".txt", ".log", ".csv", ".bat", ".ps1", ".cmd"}
    
    if ext in no_bom_exts or name_lower in no_bom_names:
        return "utf-8"
    elif ext in bom_exts:
        return "utf-8-sig"
    else:
        return "utf-8-sig"
