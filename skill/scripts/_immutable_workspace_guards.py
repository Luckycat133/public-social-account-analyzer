"""Workspace path preflight, overlap guards, and low-level descriptor helpers."""

from __future__ import annotations

import os
import stat
from typing import Iterable

from _immutable_workspace_backends import (
    WorkspaceError,
    WorkspaceExistsError,
    WorkspaceIdentityError,
    WorkspaceVerificationError,
    WorkspaceWriteError,
    _PosixDirectoryChain,
    _close_windows_handle,
    _open_posix_directory_chain,
    _open_windows_path,
    _windows_handle_metadata,
    preflight_backend,
)

FORMAT = "public-social-account-analyzer/immutable-workspace-v1"
MANIFEST_NAME = "manifest.json"
COMPLETE_NAME = ".complete"
DEFAULT_MAX_ARTIFACT_BYTES = 64 * 1024 * 1024


def _normalized_comparison_path(path: str) -> str:
    return os.path.normcase(os.path.normpath(os.path.abspath(path)))


def _lexically_overlaps(first: str, second: str) -> bool:
    normalized_first = _normalized_comparison_path(first)
    normalized_second = _normalized_comparison_path(second)
    try:
        common = os.path.commonpath((normalized_first, normalized_second))
    except ValueError:
        return False
    return common in {normalized_first, normalized_second}


def reject_workspace_overlap(source_path: str, destination_path: str) -> None:
    """Reject lexical or identity overlap without mutating either pathname."""
    backend = preflight_backend()
    source = os.path.abspath(source_path)
    destination = os.path.abspath(destination_path)
    if _lexically_overlaps(source, destination):
        raise WorkspaceVerificationError(
            "resume source and destination overlap"
        )
    destination_parent = os.path.dirname(destination)
    if backend == "posix":
        source_chain: _PosixDirectoryChain | None = None
        destination_chain: _PosixDirectoryChain | None = None
        try:
            source_chain = _open_posix_directory_chain(
                source, error_type=WorkspaceVerificationError
            )
            destination_chain = _open_posix_directory_chain(
                destination_parent, error_type=WorkspaceVerificationError
            )
            source_chain.validate(error_type=WorkspaceVerificationError)
            destination_chain.validate(error_type=WorkspaceVerificationError)
            if source_chain.entries[-1].identity in destination_chain.identities:
                raise WorkspaceVerificationError(
                    "resume destination is inside the source workspace"
                )
            return
        finally:
            if destination_chain is not None:
                destination_chain.close()
            if source_chain is not None:
                source_chain.close()

    source_handle = -1
    ancestor_handles: list[int] = []
    try:
        source_handle, source_metadata = _open_windows_path(
            source, create_new=False, directory=True
        )
        current = destination_parent
        while True:
            handle, metadata = _open_windows_path(
                current, create_new=False, directory=True
            )
            ancestor_handles.append(handle)
            if metadata["identity"] == source_metadata["identity"]:
                raise WorkspaceVerificationError(
                    "resume destination is inside the source workspace"
                )
            parent = os.path.dirname(current)
            if parent == current:
                break
            current = parent
    except WorkspaceError:
        raise
    except (OSError, NotImplementedError, TypeError) as exc:
        raise WorkspaceVerificationError(
            "resume paths cannot be compared safely"
        ) from exc
    finally:
        for handle in reversed(ancestor_handles):
            try:
                _close_windows_handle(handle)
            except OSError:
                pass
        if source_handle >= 0:
            try:
                _close_windows_handle(source_handle)
            except OSError:
                pass


def preflight_workspace_target(path: str) -> str:
    """Prove a final output name is absent without creating any node."""
    backend = preflight_backend()
    target = os.path.abspath(path)
    parent = os.path.dirname(target)
    name = os.path.basename(target)
    if not name or name in {".", ".."}:
        raise WorkspaceWriteError("invalid workspace target")
    if backend == "posix":
        chain: _PosixDirectoryChain | None = None
        try:
            chain = _open_posix_directory_chain(
                parent, error_type=WorkspaceWriteError
            )
            chain.validate(error_type=WorkspaceIdentityError)
            try:
                os.stat(name, dir_fd=chain.leaf_fd, follow_symlinks=False)
            except FileNotFoundError:
                chain.validate(error_type=WorkspaceIdentityError)
                return target
            raise WorkspaceExistsError("workspace target already exists")
        except WorkspaceError:
            raise
        except (OSError, NotImplementedError, TypeError) as exc:
            raise WorkspaceWriteError(
                "workspace target cannot be checked safely"
            ) from exc
        finally:
            if chain is not None:
                chain.close()

    parent_handle = -1
    try:
        parent_handle, parent_metadata = _open_windows_path(
            parent, create_new=False, directory=True
        )
        try:
            os.lstat(target)
        except FileNotFoundError:
            held = _windows_handle_metadata(parent_handle)
            if held["identity"] != parent_metadata["identity"]:
                raise WorkspaceIdentityError("workspace parent identity changed")
            return target
        raise WorkspaceExistsError("workspace target already exists")
    except WorkspaceError:
        raise
    except (OSError, NotImplementedError, TypeError) as exc:
        raise WorkspaceWriteError(
            "workspace target cannot be checked safely"
        ) from exc
    finally:
        if parent_handle >= 0:
            try:
                _close_windows_handle(parent_handle)
            except OSError:
                pass


def reject_sealed_workspace(path: str) -> None:
    """Reject legacy mutation of a committed or commit-started workspace."""
    target = os.path.abspath(path)
    try:
        metadata = os.lstat(target)
    except FileNotFoundError:
        return
    except OSError as exc:
        raise WorkspaceVerificationError(
            "legacy workspace cannot be inspected safely"
        ) from exc
    if not stat.S_ISDIR(metadata.st_mode) or stat.S_ISLNK(metadata.st_mode):
        raise WorkspaceVerificationError("legacy workspace path is unsafe")

    backend = preflight_backend()
    metadata_names = (COMPLETE_NAME, MANIFEST_NAME)
    if backend == "posix":
        chain: _PosixDirectoryChain | None = None
        try:
            chain = _open_posix_directory_chain(
                target, error_type=WorkspaceVerificationError
            )
            chain.validate(error_type=WorkspaceVerificationError)
            for name in metadata_names:
                try:
                    os.stat(name, dir_fd=chain.leaf_fd, follow_symlinks=False)
                except FileNotFoundError:
                    continue
                raise WorkspaceVerificationError(
                    "legacy CLI refuses a sealed immutable workspace"
                )
            chain.validate(error_type=WorkspaceVerificationError)
            return
        finally:
            if chain is not None:
                chain.close()

    handle = -1
    try:
        handle, held = _open_windows_path(
            target, create_new=False, directory=True
        )
        for name in metadata_names:
            if os.path.lexists(os.path.join(target, name)):
                raise WorkspaceVerificationError(
                    "legacy CLI refuses a sealed immutable workspace"
                )
        if _windows_handle_metadata(handle)["identity"] != held["identity"]:
            raise WorkspaceVerificationError("legacy workspace identity changed")
    except WorkspaceError:
        raise
    except (OSError, NotImplementedError, TypeError) as exc:
        raise WorkspaceVerificationError(
            "legacy workspace cannot be inspected safely"
        ) from exc
    finally:
        if handle >= 0:
            try:
                _close_windows_handle(handle)
            except OSError:
                pass


def _normalize_artifacts(values: Iterable[str]) -> frozenset[str]:
    normalized: set[str] = set()
    for value in values:
        if not isinstance(value, str):
            raise ValueError("artifact path must be text")
        relative = value.replace("\\", "/")
        parts = relative.split("/")
        if (
            len(parts) not in {1, 2}
            or (len(parts) == 2 and parts[0] != "source")
            or any(part in {"", ".", ".."} for part in parts)
            or relative in {MANIFEST_NAME, COMPLETE_NAME, "source"}
        ):
            raise ValueError("invalid artifact path")
        normalized.add(relative)
    return frozenset(normalized)


def _regular_single_link(metadata) -> bool:
    return stat.S_ISREG(metadata.st_mode) and metadata.st_nlink == 1


def _read_descriptor(descriptor: int, max_bytes: int) -> bytes:
    metadata = os.fstat(descriptor)
    if not _regular_single_link(metadata):
        raise WorkspaceVerificationError("workspace artifact is unsafe")
    if metadata.st_size > max_bytes:
        raise WorkspaceVerificationError("workspace artifact is too large")
    try:
        offset = os.lseek(descriptor, 0, os.SEEK_CUR)
        os.lseek(descriptor, 0, os.SEEK_SET)
    except OSError as exc:
        raise WorkspaceVerificationError("workspace artifact is unreadable") from exc
    chunks: list[bytes] = []
    remaining = max_bytes + 1
    try:
        while remaining > 0:
            chunk = os.read(descriptor, min(1024 * 1024, remaining))
            if not chunk:
                break
            chunks.append(chunk)
            remaining -= len(chunk)
    finally:
        try:
            os.lseek(descriptor, offset, os.SEEK_SET)
        except OSError:
            pass
    payload = b"".join(chunks)
    if len(payload) > max_bytes:
        raise WorkspaceVerificationError("workspace artifact is too large")
    return payload
