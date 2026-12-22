"""Writes that never leave half a file behind.

The new content goes to a temp file beside the target, which then replaces it in
one step, so a crash or a full disk leaves the old file or the new one. The
caller creates the folder.
"""
from __future__ import annotations

import os
import threading
from contextlib import contextmanager
from pathlib import Path
from typing import Iterator

try:
    import fcntl
except ImportError:  # Windows: no lock, as in mealie_slots
    fcntl = None  # type: ignore[assignment]


@contextmanager
def file_lock(path: Path) -> Iterator[None]:
    """Hold *path*'s lock, across processes, while the file is read, changed and written."""
    path.parent.mkdir(parents=True, exist_ok=True)
    if fcntl is None:
        yield
        return
    with open(path.with_name(f".{path.name}.lock"), "w") as handle:
        fcntl.flock(handle, fcntl.LOCK_EX)  # released when the file closes
        yield


def atomic_write_bytes(path: Path, data: bytes) -> None:
    _replace_with(path, data, "wb", None, durable=True)


def atomic_write_text(path: Path, text: str, *, durable: bool = True) -> None:
    """Like ``Path.write_text`` in UTF-8, line endings included.

    ``durable=False`` skips forcing the data to disk, for a rebuildable file
    rewritten so often that the wait matters.
    """
    _replace_with(path, text, "w", "utf-8", durable=durable)


def _replace_with(path: Path, content: bytes | str, mode: str, encoding: str | None, *, durable: bool) -> None:
    # Named per process and thread, so two writers never share a temp file.
    # The target's name is cut short to stay inside the filesystem's limit.
    tmp = path.with_name(f".{path.name[:40]}.{os.getpid()}-{threading.get_ident()}.tmp")
    try:
        with open(tmp, mode, encoding=encoding) as handle:
            handle.write(content)
            if durable:
                handle.flush()
                os.fsync(handle.fileno())
        os.replace(tmp, path)
    except BaseException:
        tmp.unlink(missing_ok=True)
        raise
