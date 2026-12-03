"""Shared input validators: capability ids, bounded text and scan-root-relative paths."""

import re

CAP_ID = re.compile(r"^[a-z0-9][a-z0-9._-]{0,63}$")
# A capability id as stored: bare, or `<plugin>:<name>` for a plugin's skills and agents.
SCOPED_CAP_ID = re.compile(
    r"^(?:[A-Za-z0-9][A-Za-z0-9._-]{0,127}:)?[a-z0-9][a-z0-9._-]{0,63}$"
)


def require_text(value, label, max_len, error_cls):
    if not isinstance(value, str):
        raise error_cls(f"{label} must be text")
    cleaned = value.strip()
    if not cleaned or len(cleaned) > max_len or any(ord(ch) < 32 for ch in cleaned):
        raise error_cls(f"{label} must be 1..{max_len} printable characters")
    return cleaned


def validate_relpath(raw, label, error_cls):
    # Path identity is exact: stripping would make ' code.py' observe a different file.
    if isinstance(raw, str) and raw != raw.strip():
        raise error_cls(f"{label} must not start or end with whitespace")
    path_text = require_text(raw, label, 256, error_cls)
    if path_text.startswith(("/", "\\")) or "\\" in path_text or ":" in path_text:
        raise error_cls(f"{label} must be a relative POSIX path inside the scan root")
    parts = path_text.split("/")
    if any(part in ("", ".", "..") for part in parts):
        raise error_cls(f"{label} contains an unsafe path segment")
    return path_text
