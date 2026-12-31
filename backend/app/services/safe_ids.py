"""Checks for ids and names that become part of a file path.

Use ``safe_file_id`` on any caller-supplied id before it is joined into a path,
and ``assert_inside_root`` on the finished path before reading or writing it.
"""

from __future__ import annotations

import re
from pathlib import Path

MAX_FILE_ID_LEN = 120

# Letters, digits, dot, dash, underscore. No leading dot, so "." and ".." and hidden files are out.
_SAFE_FILE_ID = re.compile(r"[A-Za-z0-9_-][A-Za-z0-9._-]*")


def is_safe_file_id(value: object, max_len: int = MAX_FILE_ID_LEN) -> bool:
    return (
        isinstance(value, str)
        and 1 <= len(value) <= min(max_len, MAX_FILE_ID_LEN)
        and _SAFE_FILE_ID.fullmatch(value) is not None
    )


def safe_file_id(value: object, what: str = "id", max_len: int = MAX_FILE_ID_LEN) -> str:
    """Return ``value`` unchanged when it is safe as a file name. Raise ValueError otherwise."""
    if not is_safe_file_id(value, max_len):
        raise ValueError(
            f"The {what} may only use letters, digits, dot, dash and underscore, "
            f"must not start with a dot, and must be 1 to {min(max_len, MAX_FILE_ID_LEN)} characters long."
        )
    return str(value)


def assert_inside_root(path: Path, root: Path, what: str = "file") -> Path:
    """Return the resolved ``path`` when it stays inside ``root``. Raise ValueError otherwise.

    Both sides are resolved first, so ``..`` segments and symlinks that point
    outside the root are refused.
    """
    resolved = Path(path).resolve()
    if not resolved.is_relative_to(Path(root).resolve()):
        raise ValueError(f"The {what} path is outside its storage folder.")
    return resolved
