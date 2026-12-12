"""Upload storage confined to one directory."""
from __future__ import annotations

from pathlib import Path

ALLOWED_SUFFIXES = {".png", ".jpg", ".jpeg", ".pdf", ".csv"}
MAX_BYTES = 5 * 1024 * 1024


class UnsafePath(ValueError):
    pass


def safe_join(root: Path, name: str) -> Path:
    """Resolve `name` under `root`; refuse anything that escapes it."""
    root = root.resolve()
    target = (root / name).resolve()
    if target != root and root not in target.parents:
        raise UnsafePath(name)
    return target


def save_upload(root: Path, name: str, data: bytes) -> Path:
    if Path(name).suffix.lower() not in ALLOWED_SUFFIXES:
        raise UnsafePath(f"file type not allowed: {name}")
    if len(data) > MAX_BYTES:
        raise ValueError("file too large")
    target = safe_join(root, name)
    target.parent.mkdir(parents=True, exist_ok=True)
    target.write_bytes(data)
    return target
