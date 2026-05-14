"""
Validation utilities for API endpoints
"""

import re
import urllib.parse
from typing import Optional, Tuple
import logging

logger = logging.getLogger(__name__)

# Device ID constraints
DEVICE_ID_MAX_LENGTH = 255
DEVICE_ID_PATTERN = re.compile(r'^[a-zA-Z0-9._:-]+$')

# Verb ID constraints
VERB_ID_MAX_LENGTH = 255
VERB_ID_PATTERN = re.compile(r'^[a-zA-Z0-9._-]+\.[a-zA-Z0-9._-]+$')  # namespace.verb format

def _check_double_dots(text: str) -> bool:
    """Check if text contains consecutive dots (..)"""
    return '..' in text

# Invalid characters
INVALID_CHARS = ['\n', '\r', '\t', '\x00']


def normalize_path(path: str) -> str:
    """
    Normalize path to prevent path traversal attacks.
    
    - Decode URL encoding
    - Normalize separators (both / and backslash)
    - Reject traversal segments ('.' or '..') and absolute/drive-letter paths
    - Allow dots in file names / namespaces (e.g., file.txt, host.windows.safemode)
    
    Returns:
        Normalized path
        
    Raises:
        ValueError: If path traversal detected
    """
    if path is None:
        raise ValueError("Path cannot be None")
    
    # Decode URL encoding
    try:
        decoded = urllib.parse.unquote(str(path))
    except Exception:
        decoded = str(path)
    
    # Reject absolute paths early (keep semantics before lstrip)
    if decoded.startswith(("/", "\\")):
        raise ValueError("Absolute paths are not allowed")
    
    # Reject Windows drive paths like C:\ or C:/
    if re.match(r"^[a-zA-Z]:", decoded):
        raise ValueError("Drive-letter paths are not allowed")
    
    # Normalize separators
    normalized = decoded.replace("\\", "/").lstrip("/")
    
    # Basic sanity
    if not normalized.strip():
        raise ValueError("Path cannot be empty")
    if "\x00" in normalized:
        raise ValueError("Path contains NUL byte")
    
    # Reject traversal by path segments only (not single dots in names)
    # Split by / and check each segment
    parts = [p for p in normalized.split("/") if p not in ("",)]
    if any(p in (".", "..") for p in parts):
        raise ValueError("Path traversal detected")
    
    return "/".join(parts)


def validate_device_id(device_id: str) -> Tuple[bool, Optional[str]]:
    """
    Validate device ID format.
    
    Args:
        device_id: Device ID to validate
        
    Returns:
        Tuple of (is_valid, error_message)
    """
    if not device_id:
        return False, "Device ID cannot be empty"
    
    if len(device_id) > DEVICE_ID_MAX_LENGTH:
        return False, f"Device ID too long (max {DEVICE_ID_MAX_LENGTH} characters)"
    
    # Check for invalid characters
    for char in INVALID_CHARS:
        if char in device_id:
            return False, f"Device ID contains invalid character: {repr(char)}"
    
    # Check for double dots (device_id không nên có ..)
    if _check_double_dots(device_id):
        return False, "Device ID contains consecutive dots (..) which is not allowed"
    
    # Check for path traversal attempts (absolute paths, drive letters, etc.)
    try:
        normalize_path(device_id)
    except ValueError as e:
        return False, str(e)
    
    # Check format (alphanumeric, dots, colons, underscores, hyphens)
    if not DEVICE_ID_PATTERN.match(device_id):
        return False, "Device ID contains invalid characters. Allowed: alphanumeric, dots, colons, underscores, hyphens"
    
    return True, None


def validate_verb_id(verb_id: str) -> Tuple[bool, Optional[str]]:
    """
    Validate verb ID format.
    
    Args:
        verb_id: Verb ID to validate (should be in format: namespace.verb)
        
    Returns:
        Tuple of (is_valid, error_message)
    """
    if not verb_id:
        return False, "Verb ID cannot be empty"
    
    if len(verb_id) > VERB_ID_MAX_LENGTH:
        return False, f"Verb ID too long (max {VERB_ID_MAX_LENGTH} characters)"
    
    # Check for invalid characters
    for char in INVALID_CHARS:
        if char in verb_id:
            return False, f"Verb ID contains invalid character: {repr(char)}"
    
    # Check for double dots (path traversal attempt)
    if _check_double_dots(verb_id):
        return False, "Verb ID contains consecutive dots (..) which is not allowed"
    
    # Check format (namespace.verb)
    if not VERB_ID_PATTERN.match(verb_id):
        return False, "Verb ID must be in format: namespace.verb (e.g., 'mock.get_status')"
    
    return True, None


def validate_job_id(job_id: str) -> Tuple[bool, Optional[str]]:
    """
    Validate job ID format.
    
    Args:
        job_id: Job ID to validate
        
    Returns:
        Tuple of (is_valid, error_message)
    """
    if not job_id:
        return False, "Job ID cannot be empty"
    
    if len(job_id) > 255:
        return False, "Job ID too long (max 255 characters)"
    
    # Check for invalid characters
    for char in INVALID_CHARS:
        if char in job_id:
            return False, f"Job ID contains invalid character: {repr(char)}"
    
    # Job IDs typically start with 'j_'
    if not job_id.startswith('j_'):
        # Allow non-standard job IDs but log warning
        logger.warning(f"Job ID does not follow standard format: {job_id}")
    
    return True, None
