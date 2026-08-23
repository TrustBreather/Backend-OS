import os
import re
import time
import shutil
import mimetypes
import requests
import uuid
import base64
from pathlib import Path
from typing import List, Tuple, Optional, Sequence, Dict, Any, Union
from dataclasses import dataclass


# GPT Actions constraints (from official docs)
# We use 9.5MB as a safety buffer for the 10MB OpenAI limit.
MAX_FILES_DEFAULT = 10
MAX_FILE_BYTES_DEFAULT = int(9.5 * 1024 * 1024)
FORBIDDEN_MIME_PREFIXES_DEFAULT = ("image/", "video/")
MAX_INLINE_B64_CHARS_DEFAULT = int(9.5 * 1024 * 1024)


@dataclass(frozen=True)
class OpenAIFileIdRef:
    """Runtime object provided by ChatGPT Actions in openaiFileIdRefs."""
    name: str = "file"
    id: str = ""
    mime_type: str = "application/octet-stream"
    download_link: str = ""

    @staticmethod
    def from_dict(d: dict) -> "OpenAIFileIdRef":
        return OpenAIFileIdRef(
            name=str(d.get("name") or "file"),
            id=str(d.get("id") or ""),
            mime_type=str(d.get("mime_type") or "application/octet-stream"),
            download_link=str(d.get("download_link") or ""),
        )


@dataclass(frozen=True)
class DownloadedFile:
    file_id: str
    original_name: str
    mime_type: str
    local_path: str


@dataclass(frozen=True)
class InlineFile:
    name: str
    mime_type: str
    content: str  # base64 encoded


def sanitize_filename(name: str, fallback: str = "file") -> str:
    """
    Sanitize filename to prevent path traversal and illegal characters.
    (Matches reference _safe_filename but kept name for compatibility)
    """
    name = (name or "").strip().replace("\x00", "")
    if not name:
        name = fallback
    
    # Remove path separators and weird chars
    name = name.replace("\\", "/").split("/")[-1]
    name = re.sub(r'[\\/:*?"<>|]+', "_", name)  # Windows-illegal chars
    name = re.sub(r"\s+", " ", name).strip()
    
    # Prevent path traversal
    name = name.replace("..", "_")
    name = name.strip("._")
    
    if not name:
        name = fallback
    
    return name[:180]


def ensure_extension(filename: str, mime_type: Optional[str]) -> str:
    """Ensure filename has appropriate extension based on MIME type."""
    if "." in filename.rsplit("/", 1)[-1]:
        return filename
    
    if mime_type:
        mime_clean = mime_type.split(";", 1)[0].strip()
        ext = mimetypes.guess_extension(mime_clean)
        if ext:
            return filename + ext
    
    return filename


def guess_mime_type(path: str) -> str:
    """Guess MIME type from file path."""
    mt, _ = mimetypes.guess_type(path)
    return mt or "application/octet-stream"


def download_openai_file_id_refs(
    openaiFileIdRefs: Sequence[dict],
    dest_dir: str,
    *,
    max_files: int = MAX_FILES_DEFAULT,
    timeout_seconds: int = 15,
) -> List[DownloadedFile]:
    """
    Download files provided by ChatGPT Actions using streaming to disk.
    """
    if not openaiFileIdRefs:
        return []

    if len(openaiFileIdRefs) > max_files:
        raise ValueError(f"Too many files: {len(openaiFileIdRefs)} > {max_files}")

    Path(dest_dir).mkdir(parents=True, exist_ok=True)
    out: List[DownloadedFile] = []

    for i, d in enumerate(openaiFileIdRefs, start=1):
        ref = OpenAIFileIdRef.from_dict(d)

        if not ref.download_link:
            continue # Or raise if critical

        safe_name = sanitize_filename(ref.name, fallback=f"openai_file_{i}")
        # PRESERVE ORIGINAL FILENAME (No ID prefixing as per user request for local OS)
        local_path = os.path.join(dest_dir, safe_name)

        # Download (streaming to disk to save RAM)
        r = requests.get(ref.download_link, stream=True, timeout=timeout_seconds, headers={"User-Agent": "Backend-OS/1.0"})
        if r.status_code != 200:
            raise RuntimeError(f"Failed to download {safe_name}: HTTP {r.status_code}")

        with open(local_path, "wb") as f:
            for chunk in r.iter_content(chunk_size=1024 * 512): # 512KB chunks
                if chunk:
                    f.write(chunk)

        out.append(
            DownloadedFile(
                file_id=ref.id,
                original_name=ref.name,
                mime_type=ref.mime_type or guess_mime_type(local_path),
                local_path=local_path,
            )
        )

    return out


def validate_returnable_file(
    file_path: str,
    mime_type: str,
    *,
    forbid_mime_prefixes: Sequence[str] = FORBIDDEN_MIME_PREFIXES_DEFAULT,
    max_file_bytes: int = MAX_FILE_BYTES_DEFAULT,
) -> None:
    """Validate that a file can be returned (size/type)."""
    if any(mime_type.startswith(p) for p in forbid_mime_prefixes):
        raise ValueError(f"Forbidden MIME type: {mime_type}")
    
    if not os.path.exists(file_path):
        raise FileNotFoundError(f"File not found: {file_path}")
    
    size = os.path.getsize(file_path)
    if size > max_file_bytes:
        raise ValueError(f"File too large: {size} bytes > {max_file_bytes}")


def chunk_file(
    file_path: str,
    *,
    chunk_size_bytes: int = MAX_FILE_BYTES_DEFAULT,
    max_chunks: int = MAX_FILES_DEFAULT,
    out_dir: Optional[str] = None,
) -> List[str]:
    """Split file into chunks (Max 10 per OpenAI limit)."""
    if not os.path.exists(file_path):
        raise FileNotFoundError(file_path)
    
    if out_dir is None:
        out_dir = os.path.dirname(file_path) or "."
    Path(out_dir).mkdir(parents=True, exist_ok=True)
    
    filename = os.path.basename(file_path)
    chunk_paths: List[str] = []
    
    with open(file_path, "rb") as f:
        for idx in range(1, max_chunks + 1):
            chunk = f.read(chunk_size_bytes)
            if not chunk:
                break
            
            chunk_name = f"{filename}.part{idx}"
            chunk_path = os.path.join(out_dir, chunk_name)
            
            with open(chunk_path, "wb") as cf:
                cf.write(chunk)
            
            chunk_paths.append(chunk_path)
            if len(chunk) < chunk_size_bytes:
                break
    
    return chunk_paths


def build_file_manifest(
    files: List[Tuple[str, str, str]],
    mode: str,
    chunks_created: List[str] = None
) -> dict:
    return {
        "mode": mode,
        "count": len(files),
        "chunks_created": chunks_created or [],
        "files": [
            {"name": fname, "mime_type": mime, "bytes": os.path.getsize(p)}
            for (p, fname, mime) in files
        ],
    }


def create_markdown_dump(file_list: List[Tuple[str, str, str]], output_path: str) -> Tuple[bool, str]:
    """
    Concatenates multiple files into a single Markdown file for GPT consumption.
    
    Args:
        file_list: List of (abs_path, original_filename, mime_type)
        output_path: Destination .md file path
        
    Returns:
        (success, message)
    """
    try:
        with open(output_path, "w", encoding="utf-8") as out:
            out.write("# 📦 Processed Files Dump\n")
            out.write("> This file contains the content of the uploaded files, concatenated for easy reading.\n\n")
            
            for abs_path, fname, mime in file_list:
                out.write(f"\n---\n## 📄 FILE: {fname}\n")
                
                # Detect language for syntax highlighting
                ext = os.path.splitext(fname)[1].lower()
                lang = ext.lstrip(".") if ext else "text"
                out.write(f"```{lang}\n")
                
                try:
                    # Try reading as text
                    with open(abs_path, "r", encoding="utf-8", errors="replace") as f:
                        content = f.read()
                        out.write(content)
                except Exception as e:
                    out.write(f"[⚠️ Error reading file content: {str(e)}]")
                    
                out.write("\n```\n")
                
        return True, f"Dump created at {output_path}"
    except Exception as e:
        return False, str(e)
def cleanup_older_than(directory: str, max_age_seconds: int) -> None:
    """Delete files in directory older than specified seconds."""
    now = time.time()
    for f in Path(directory).glob("*"):
        if f.is_file():
            if now - f.stat().st_mtime > max_age_seconds:
                try:
                    f.unlink()
                except Exception:
                    pass
    


def apply_multi_replace(file_path: str, replacements: list[dict], encoding: str = "utf-8") -> tuple[bool, str]:
    """
    Applies multiple text block replacements to a file.
    replacements should be a list of dicts with 'old_text' and 'new_text'.
    Returns (success, message).
    """
    try:
        with open(file_path, "r", encoding=encoding) as f:
            content = f.read()
        
        for idx, rep in enumerate(replacements):
            old_text = rep.get("old_text", "")
            new_text = rep.get("new_text", "")
            
            if not old_text:
                return False, f"Replacement #{idx+1} is missing 'old_text'."
            
            count = content.count(old_text)
            if count == 1:
                content = content.replace(old_text, new_text)
            elif count > 1:
                return False, f"Replacement #{idx+1} failed: 'old_text' found {count} times, must be unique."
            else:
                # Fallback: fuzzy whitespace matching for LLMs
                parts = re.split(r'\s+', old_text.strip())
                if not parts:
                    return False, f"Replacement #{idx+1} failed: 'old_text' is empty or just whitespace."
                escaped_parts = [re.escape(p) for p in parts if p]
                # Allow any whitespace sequence between words
                pattern = r'\s+'.join(escaped_parts)
                # Allow optional leading/trailing whitespace around the block
                pattern = r'(?s)^\s*|\s*$|' + pattern
                matches = list(re.finditer(pattern, content))
                # Filter out empty matches from the leading/trailing fallback (we only care about real matches)
                valid_matches = [m for m in matches if m.group(0).strip()]
                
                if len(valid_matches) == 0:
                    return False, f"Replacement #{idx+1} failed: 'old_text' not found even with fuzzy whitespace matching."
                elif len(valid_matches) > 1:
                    return False, f"Replacement #{idx+1} failed: 'old_text' fuzzy matched {len(valid_matches)} times, must be unique."
                else:
                    # Replace the exact span of the matched text
                    match = valid_matches[0]
                    # Retain original leading/trailing whitespace of the matched block if possible, but for simplicity, we just replace the whole matched span with new_text.
                    # It's better to let LLM provide the exact indentation in new_text.
                    content = content[:match.start()] + new_text + content[match.end():]
            
        with open(file_path, "w", encoding=encoding) as f:
            f.write(content)
            
        return True, f"Successfully applied {len(replacements)} replacements."
    except Exception as e:
        return False, f"Error replacing content: {e}"

