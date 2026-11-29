"""Writes that never leave half a file behind.

The new content goes to a temp file beside the target, which then replaces it in
one step, so a crash or a full disk leaves the old file or the new one. The
caller creates the folder.
"""
from __future__ import annotations

import os
import threading
from pathlib import Path


def atomic_write_bytes(path: Path, data: bytes) -> None:
    _replace_with(path, data, "wb", None)


def atomic_write_text(path: Path, text: str) -> None:
    """Like ``Path.write_text`` in UTF-8, line endings included."""
    _replace_with(path, text, "w", "utf-8")


def _replace_with(path: Path, content: bytes | str, mode: str, encoding: str | None) -> None:
    # Named per process and thread, so two writers never share a temp file.
    # The target's name is cut short to stay inside the filesystem's limit.
    tmp = path.with_name(f".{path.name[:40]}.{os.getpid()}-{threading.get_ident()}.tmp")
    try:
        with open(tmp, mode, encoding=encoding) as handle:
            handle.write(content)
            handle.flush()
            os.fsync(handle.fileno())
        os.replace(tmp, path)
    except BaseException:
        tmp.unlink(missing_ok=True)
        raise
