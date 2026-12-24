"""Atomic private-file storage for user-authorized Cookie records."""

from __future__ import annotations

import os
import stat
import tempfile
from pathlib import Path
from typing import Type


def _assert_regular_or_missing(target: Path) -> None:
    try:
        current = os.lstat(target)
    except FileNotFoundError:
        return
    if stat.S_ISLNK(current.st_mode) or not stat.S_ISREG(current.st_mode):
        raise OSError("target is not a regular file")


def atomic_write_private_text(
    path: str | os.PathLike[str],
    text: str,
    *,
    error_type: Type[ValueError],
    error_message: str,
) -> None:
    """Atomically replace one regular file without following target symlinks."""
    raw_path = os.fspath(path)
    if not raw_path or not str(raw_path).strip() or "\x00" in str(raw_path):
        raise error_type(error_message)
    if not isinstance(text, str):
        raise error_type(error_message)

    target = Path(raw_path)
    temporary_path: str | None = None
    try:
        target.parent.mkdir(parents=True, exist_ok=True)
        _assert_regular_or_missing(target)

        fd, temporary_path = tempfile.mkstemp(
            dir=target.parent,
            prefix=f".{target.name}.",
            suffix=".tmp",
        )
        fd_owned_by_stream = False
        try:
            os.fchmod(fd, 0o600)
            handle = os.fdopen(fd, "w", encoding="utf-8")
            fd_owned_by_stream = True
            with handle:
                handle.write(text)
                handle.flush()
                os.fsync(handle.fileno())
            _assert_regular_or_missing(target)
            os.replace(temporary_path, target)
            temporary_path = None
        except Exception:
            if not fd_owned_by_stream:
                try:
                    os.close(fd)
                except OSError:
                    pass
            raise
    except (OSError, UnicodeError, ValueError) as exc:
        if isinstance(exc, error_type):
            raise
        raise error_type(error_message) from exc
    finally:
        if temporary_path is not None:
            try:
                os.unlink(temporary_path)
            except OSError:
                pass
