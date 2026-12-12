"""Create-only collection workspaces with an identity-bound commit marker.

The protocol deliberately never rolls output back.  A failed run can leave the
directory and any files it created, but without a valid ``.complete`` marker.
That makes failure recovery race-free: this module never deletes, replaces, or
renames a pathname that another process could have exchanged concurrently.
"""

from __future__ import annotations

import hashlib
import ctypes
import errno
import json
import os
import re
import stat
import sys
from contextlib import contextmanager
from dataclasses import dataclass
from typing import Iterable, Iterator


FORMAT = "public-social-account-analyzer/immutable-workspace-v1"
MANIFEST_NAME = "manifest.json"
COMPLETE_NAME = ".complete"
_MARKER_PREFIX = b"PUBLIC-SOCIAL-ACCOUNT-ANALYZER-COMPLETE-V1\nmanifest-sha256="
_SHA256_PATTERN = re.compile(r"[0-9a-f]{64}")
_MAX_MANIFEST_BYTES = 1024 * 1024
_MAX_MARKER_BYTES = len(_MARKER_PREFIX) + 65
_FINAL_COMMIT_IO_ATTEMPTS = 3
_COMMIT_INDETERMINATE_MESSAGE = (
    "workspace commit durability or final verification is indeterminate"
)
DEFAULT_MAX_ARTIFACT_BYTES = 64 * 1024 * 1024

COLLECTION_ARTIFACTS = frozenset({
    "source/profile.json",
    "source/posts.jsonl",
    "source/comments.jsonl",
    "normalized-posts.csv",
    "task.json",
    "collection-report.md",
})

ANALYSIS_REQUIRED_ARTIFACTS = frozenset(
    {
        "source/profile.json",
        "source/posts.jsonl",
        "source/collection-task.json",
        "source/collection-provenance.json",
        "normalized-posts.csv",
        "normalized-coverage.json",
        "analysis.json",
        "account-analysis-report.md",
        "dashboard.html",
        "task.json",
        "pipeline-report.md",
        "delivery-summary.json",
        "final-response.md",
    }
)
ANALYSIS_OPTIONAL_ARTIFACTS = frozenset(
    {
        "source/comments.jsonl",
        "source/index-evidence.json",
        "taxonomy-prompt.md",
        "taxonomy-input.jsonl",
        "taxonomy-result-template.json",
        "source/classification-results.json",
        "business-insights-prompt.md",
        "business-context.json",
        "business-evidence-catalog.jsonl",
        "business-result-template.json",
        "source/business-insight-results.json",
        "comment-insights-prompt.md",
        "source/comment-insight-results.json",
    }
)
ANALYSIS_ARTIFACTS = ANALYSIS_REQUIRED_ARTIFACTS | ANALYSIS_OPTIONAL_ARTIFACTS
ANALYSIS_OPTIONAL_ARTIFACT_REQUIREMENTS = {
    "taxonomy-input.jsonl": frozenset({"taxonomy-prompt.md"}),
    "taxonomy-result-template.json": frozenset({"taxonomy-prompt.md"}),
    "source/classification-results.json": frozenset({"taxonomy-prompt.md"}),
    "business-context.json": frozenset({"business-insights-prompt.md"}),
    "business-evidence-catalog.jsonl": frozenset({"business-insights-prompt.md"}),
    "business-result-template.json": frozenset({"business-insights-prompt.md"}),
}


from _immutable_workspace_backends import (
    WorkspaceError, WorkspaceIdentityError, WorkspaceVerificationError,
    _backend_kind, _close_windows_handle, _create_flags, _directory_flags,
    _identity, _open_posix_directory_chain, _open_windows_path, _read_flags,
    _windows_directory_names, _windows_error, _windows_handle_metadata, _windows_kernel32,
)

from _immutable_workspace_guards import _normalize_artifacts, _read_descriptor, _regular_single_link
from _immutable_workspace_backends import (
    _PosixDirectoryChain, _open_windows_regular_fd, preflight_backend,
)

@dataclass
class _PosixWorkspaceHandles:
    chain: _PosixDirectoryChain

    @property
    def parent_fd(self) -> int:
        return self.chain.entries[-3].descriptor

    @property
    def target_fd(self) -> int:
        return self.chain.entries[-2].descriptor

    @property
    def source_fd(self) -> int:
        return self.chain.entries[-1].descriptor


def _open_posix_workspace(path: str) -> _PosixWorkspaceHandles:
    chain: _PosixDirectoryChain | None = None
    transferred = False
    try:
        chain = _open_posix_directory_chain(
            os.path.abspath(path), error_type=WorkspaceVerificationError
        )
        chain.append("source", error_type=WorkspaceVerificationError)
        chain.validate(error_type=WorkspaceVerificationError)
        handles = _PosixWorkspaceHandles(chain)
        transferred = True
        return handles
    except WorkspaceError:
        raise
    except (OSError, NotImplementedError, TypeError) as exc:
        raise WorkspaceVerificationError("workspace cannot be opened safely") from exc
    finally:
        if not transferred and chain is not None:
            chain.close()


def _read_named_regular(
    directory_fd: int, leaf: str, *, max_bytes: int
) -> bytes:
    descriptor = -1
    try:
        descriptor = os.open(leaf, _read_flags(), dir_fd=directory_fd)
        opened = os.fstat(descriptor)
        named = os.stat(leaf, dir_fd=directory_fd, follow_symlinks=False)
        if (
            not _regular_single_link(opened)
            or not _regular_single_link(named)
            or _identity(opened) != _identity(named)
        ):
            raise WorkspaceVerificationError("workspace artifact is unsafe")
        payload = _read_descriptor(descriptor, max_bytes)
        named_after = os.stat(leaf, dir_fd=directory_fd, follow_symlinks=False)
        if _identity(named_after) != _identity(opened):
            raise WorkspaceVerificationError("workspace artifact identity changed")
        return payload
    except WorkspaceError:
        raise
    except (OSError, NotImplementedError, TypeError) as exc:
        raise WorkspaceVerificationError("workspace artifact cannot be read") from exc
    finally:
        if descriptor >= 0:
            try:
                os.close(descriptor)
            except OSError:
                pass


def _parse_manifest(payload: bytes, allowed: frozenset[str]) -> dict:
    try:
        value = json.loads(payload.decode("utf-8"))
    except (UnicodeDecodeError, json.JSONDecodeError) as exc:
        raise WorkspaceVerificationError("workspace manifest is invalid") from exc
    if not isinstance(value, dict) or set(value) != {"format", "artifacts"}:
        raise WorkspaceVerificationError("workspace manifest is invalid")
    if value.get("format") != FORMAT or not isinstance(value.get("artifacts"), list):
        raise WorkspaceVerificationError("workspace manifest is invalid")
    paths: list[str] = []
    for item in value["artifacts"]:
        if not isinstance(item, dict) or set(item) != {"path", "size", "sha256"}:
            raise WorkspaceVerificationError("workspace manifest is invalid")
        path = item.get("path")
        size = item.get("size")
        digest = item.get("sha256")
        if (
            not isinstance(path, str)
            or path not in allowed
            or isinstance(size, bool)
            or not isinstance(size, int)
            or size < 0
            or not isinstance(digest, str)
            or _SHA256_PATTERN.fullmatch(digest) is None
        ):
            raise WorkspaceVerificationError("workspace manifest is invalid")
        paths.append(path)
    if paths != sorted(set(paths)):
        raise WorkspaceVerificationError("workspace manifest is not deterministic")
    canonical = (
        json.dumps(
            value,
            ensure_ascii=False,
            sort_keys=True,
            separators=(",", ":"),
        ).encode("utf-8")
        + b"\n"
    )
    if canonical != payload:
        raise WorkspaceVerificationError("workspace manifest is not deterministic")
    return value


def _verify_posix_handles(
    handles: _PosixWorkspaceHandles,
    allowed: frozenset[str],
    *,
    capture_path: str | None = None,
) -> tuple[dict, bytes | None]:
    handles.chain.validate(error_type=WorkspaceVerificationError)
    target_fd = handles.target_fd
    source_fd = handles.source_fd
    marker = _read_named_regular(
        target_fd, COMPLETE_NAME, max_bytes=_MAX_MARKER_BYTES
    )
    if (
        not marker.startswith(_MARKER_PREFIX)
        or not marker.endswith(b"\n")
        or len(marker) != _MAX_MARKER_BYTES
    ):
        raise WorkspaceVerificationError("workspace marker is invalid")
    digest_bytes = marker[len(_MARKER_PREFIX) : -1]
    try:
        manifest_digest = digest_bytes.decode("ascii")
    except UnicodeDecodeError as exc:
        raise WorkspaceVerificationError("workspace marker is invalid") from exc
    if _SHA256_PATTERN.fullmatch(manifest_digest) is None:
        raise WorkspaceVerificationError("workspace marker is invalid")
    manifest_payload = _read_named_regular(
        target_fd, MANIFEST_NAME, max_bytes=_MAX_MANIFEST_BYTES
    )
    if hashlib.sha256(manifest_payload).hexdigest() != manifest_digest:
        raise WorkspaceVerificationError("workspace manifest digest changed")
    manifest = _parse_manifest(manifest_payload, allowed)
    paths = [item["path"] for item in manifest["artifacts"]]
    expected_root = {"source", MANIFEST_NAME, COMPLETE_NAME}
    expected_source: set[str] = set()
    for relative in paths:
        parts = relative.split("/")
        if len(parts) == 1:
            expected_root.add(parts[0])
        else:
            expected_source.add(parts[1])
    if set(os.listdir(target_fd)) != expected_root:
        raise WorkspaceVerificationError("workspace inventory is invalid")
    if set(os.listdir(source_fd)) != expected_source:
        raise WorkspaceVerificationError("workspace inventory is invalid")
    captured: bytes | None = None
    for item in manifest["artifacts"]:
        relative = item["path"]
        parts = relative.split("/")
        directory_fd = target_fd if len(parts) == 1 else source_fd
        payload = _read_named_regular(
            directory_fd,
            parts[-1],
            max_bytes=DEFAULT_MAX_ARTIFACT_BYTES,
        )
        if len(payload) != item["size"]:
            raise WorkspaceVerificationError("workspace artifact size changed")
        if hashlib.sha256(payload).hexdigest() != item["sha256"]:
            raise WorkspaceVerificationError("workspace artifact digest changed")
        if relative == capture_path:
            captured = payload
    handles.chain.validate(error_type=WorkspaceVerificationError)
    result = dict(manifest)
    result["commit_sha256"] = manifest_digest
    return result, captured


def _close_posix_handles(handles: _PosixWorkspaceHandles) -> None:
    handles.chain.close()


def _open_windows_workspace(
    path: str,
) -> tuple[
    int,
    int,
    int,
    tuple[int, int],
    tuple[int, int],
    tuple[int, int],
]:
    target = os.path.abspath(path)
    parent_handle = target_handle = source_handle = -1
    transferred = False
    try:
        parent_handle, parent_metadata = _open_windows_path(
            os.path.dirname(target), create_new=False, directory=True
        )
        target_handle, target_metadata = _open_windows_path(
            target, create_new=False, directory=True
        )
        source_handle, source_metadata = _open_windows_path(
            os.path.join(target, "source"), create_new=False, directory=True
        )
        handles = (
            parent_handle,
            target_handle,
            source_handle,
            parent_metadata["identity"],
            target_metadata["identity"],
            source_metadata["identity"],
        )
        transferred = True
        return handles
    except WorkspaceError:
        raise
    except (OSError, NotImplementedError, TypeError) as exc:
        raise WorkspaceVerificationError("workspace cannot be opened safely") from exc
    finally:
        if not transferred:
            for handle in (source_handle, target_handle, parent_handle):
                if handle >= 0:
                    try:
                        _close_windows_handle(handle)
                    except OSError:
                        pass


def _close_windows_workspace(
    handles: tuple[
        int,
        int,
        int,
        tuple[int, int],
        tuple[int, int],
        tuple[int, int],
    ]
) -> None:
    for handle in (handles[2], handles[1], handles[0]):
        try:
            _close_windows_handle(handle)
        except OSError:
            pass


def _verify_windows_workspace_identity(
    path: str,
    handles: tuple[
        int,
        int,
        int,
        tuple[int, int],
        tuple[int, int],
        tuple[int, int],
    ],
) -> None:
    target = os.path.abspath(path)
    named_handles: list[int] = []
    try:
        held = (
            _windows_handle_metadata(handles[0]),
            _windows_handle_metadata(handles[1]),
            _windows_handle_metadata(handles[2]),
        )
        named = []
        for candidate in (
            os.path.dirname(target),
            target,
            os.path.join(target, "source"),
        ):
            handle, metadata = _open_windows_path(
                candidate, create_new=False, directory=True
            )
            named_handles.append(handle)
            named.append(metadata)
        expected = handles[3:6]
        if any(
            held_metadata["identity"] != identity
            or named_metadata["identity"] != identity
            for held_metadata, named_metadata, identity in zip(
                held, named, expected
            )
        ):
            raise WorkspaceVerificationError("workspace identity changed")
    except WorkspaceError:
        raise
    except (OSError, NotImplementedError, TypeError) as exc:
        raise WorkspaceVerificationError("workspace identity changed") from exc
    finally:
        for handle in reversed(named_handles):
            try:
                _close_windows_handle(handle)
            except OSError:
                pass


def _read_windows_named_regular(path: str, *, max_bytes: int) -> bytes:
    descriptor = -1
    try:
        descriptor, _ = _open_windows_regular_fd(path, create_new=False)
        return _read_descriptor(descriptor, max_bytes)
    except WorkspaceError:
        raise
    except (OSError, NotImplementedError, TypeError) as exc:
        raise WorkspaceVerificationError("workspace artifact cannot be read") from exc
    finally:
        if descriptor >= 0:
            try:
                os.close(descriptor)
            except OSError:
                pass


def _verify_windows_handles(
    path: str,
    handles: tuple[
        int,
        int,
        int,
        tuple[int, int],
        tuple[int, int],
        tuple[int, int],
    ],
    allowed: frozenset[str],
    *,
    capture_path: str | None = None,
) -> tuple[dict, bytes | None]:
    target = os.path.abspath(path)
    _verify_windows_workspace_identity(path, handles)
    marker = _read_windows_named_regular(
        os.path.join(target, COMPLETE_NAME), max_bytes=_MAX_MARKER_BYTES
    )
    if (
        not marker.startswith(_MARKER_PREFIX)
        or not marker.endswith(b"\n")
        or len(marker) != _MAX_MARKER_BYTES
    ):
        raise WorkspaceVerificationError("workspace marker is invalid")
    try:
        manifest_digest = marker[len(_MARKER_PREFIX) : -1].decode("ascii")
    except UnicodeDecodeError as exc:
        raise WorkspaceVerificationError("workspace marker is invalid") from exc
    if _SHA256_PATTERN.fullmatch(manifest_digest) is None:
        raise WorkspaceVerificationError("workspace marker is invalid")
    manifest_payload = _read_windows_named_regular(
        os.path.join(target, MANIFEST_NAME), max_bytes=_MAX_MANIFEST_BYTES
    )
    if hashlib.sha256(manifest_payload).hexdigest() != manifest_digest:
        raise WorkspaceVerificationError("workspace manifest digest changed")
    manifest = _parse_manifest(manifest_payload, allowed)
    paths = [item["path"] for item in manifest["artifacts"]]
    expected_root = {"source", MANIFEST_NAME, COMPLETE_NAME}
    expected_source: set[str] = set()
    for relative in paths:
        parts = relative.split("/")
        if len(parts) == 1:
            expected_root.add(parts[0])
        else:
            expected_source.add(parts[1])
    if set(os.listdir(target)) != expected_root:
        raise WorkspaceVerificationError("workspace inventory is invalid")
    source = os.path.join(target, "source")
    if set(os.listdir(source)) != expected_source:
        raise WorkspaceVerificationError("workspace inventory is invalid")
    captured: bytes | None = None
    for item in manifest["artifacts"]:
        payload = _read_windows_named_regular(
            os.path.join(target, *item["path"].split("/")),
            max_bytes=DEFAULT_MAX_ARTIFACT_BYTES,
        )
        if len(payload) != item["size"]:
            raise WorkspaceVerificationError("workspace artifact size changed")
        if hashlib.sha256(payload).hexdigest() != item["sha256"]:
            raise WorkspaceVerificationError("workspace artifact digest changed")
        if item["path"] == capture_path:
            captured = payload
    _verify_windows_workspace_identity(path, handles)
    result = dict(manifest)
    result["commit_sha256"] = manifest_digest
    return result, captured


def verify_committed_workspace(
    path: str, *, allowed_artifacts: Iterable[str]
) -> dict:
    """Verify marker, manifest, exact inventory, sizes, and SHA-256 hashes."""
    allowed = _normalize_artifacts(allowed_artifacts)
    backend = preflight_backend()
    if backend == "posix":
        handles = _open_posix_workspace(path)
        try:
            result, _ = _verify_posix_handles(handles, allowed)
            return result
        except WorkspaceError:
            raise
        except (OSError, NotImplementedError, TypeError) as exc:
            raise WorkspaceVerificationError("workspace verification failed") from exc
        finally:
            _close_posix_handles(handles)
    handles_windows = _open_windows_workspace(path)
    try:
        result, _ = _verify_windows_handles(
            path, handles_windows, allowed
        )
        return result
    finally:
        _close_windows_workspace(handles_windows)
