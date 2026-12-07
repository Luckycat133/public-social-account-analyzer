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
    WorkspaceCapabilityError, WorkspaceError, WorkspaceIdentityError, WorkspaceVerificationError,
    _backend_kind, _close_windows_handle, _open_posix_directory_chain, _open_windows_path, _read_flags,
    _windows_handle_metadata,
)
from _immutable_workspace_verify import (
    _parse_manifest, _read_named_regular, _read_windows_named_regular, verify_committed_workspace,
)
from _immutable_workspace_guards import (
    _normalize_artifacts, _read_descriptor, _regular_single_link, preflight_workspace_target,
)
from _immutable_workspace_backends import (
    _PosixDirectoryChain, _identity, _open_windows_regular_fd,
    _windows_directory_names, preflight_backend, WorkspaceWriteError,
)
from _immutable_workspace_verify import (
    _PosixWorkspaceHandles, _open_posix_workspace, _close_posix_handles,
    _open_windows_workspace, _verify_windows_workspace_identity,
    _close_windows_workspace, _verify_windows_handles, _verify_posix_handles,
)

@dataclass(frozen=True)
class ResumeArtifact:
    payload: bytes | None
    source_format: str
    source_digest: str


@dataclass
class _VerifiedReaderLeaf:
    relative_path: str
    descriptor: int
    identity: tuple[int, int]
    size: int
    sha256: str
    max_bytes: int


class VerifiedWorkspaceReader:
    """Read one committed workspace through a single identity-bound snapshot.

    All artifact descriptors are opened and hashed before construction returns.
    Later reads use only those held descriptors; pathnames are consulted solely
    to prove that the visible tree still names the same objects.
    """

    def __init__(
        self,
        path: str,
        *,
        allowed_artifacts: frozenset[str],
        backend: str,
        manifest: dict,
        source_digest: str,
        leaves: dict[str, _VerifiedReaderLeaf],
        marker_leaf: _VerifiedReaderLeaf,
        manifest_leaf: _VerifiedReaderLeaf,
        posix_handles: _PosixWorkspaceHandles | None = None,
        windows_handles: tuple | None = None,
    ) -> None:
        self.path = os.path.abspath(path)
        self.allowed_artifacts = allowed_artifacts
        self.backend = backend
        self.manifest = dict(manifest)
        self.source_format = FORMAT
        self.source_digest = source_digest
        self._leaves = leaves
        self._marker_leaf = marker_leaf
        self._manifest_leaf = manifest_leaf
        self._posix_handles = posix_handles
        self._windows_handles = windows_handles
        self.closed = False

    @classmethod
    def open(
        cls, path: str, *, allowed_artifacts: Iterable[str]
    ) -> "VerifiedWorkspaceReader":
        allowed = _normalize_artifacts(allowed_artifacts)
        backend = preflight_backend()
        if backend == "posix":
            return cls._open_posix(path, allowed)
        return cls._open_windows(path, allowed)

    @staticmethod
    def _expected_inventory(manifest: dict) -> tuple[set[str], set[str]]:
        root = {"source", MANIFEST_NAME, COMPLETE_NAME}
        source: set[str] = set()
        for item in manifest["artifacts"]:
            parts = item["path"].split("/")
            if len(parts) == 1:
                root.add(parts[0])
            else:
                source.add(parts[1])
        return root, source

    @staticmethod
    def _open_posix_leaf(
        handles: _PosixWorkspaceHandles,
        relative_path: str,
        *,
        max_bytes: int,
    ) -> tuple[_VerifiedReaderLeaf, bytes]:
        parts = relative_path.split("/")
        directory_fd = handles.target_fd if len(parts) == 1 else handles.source_fd
        descriptor = -1
        try:
            descriptor = os.open(parts[-1], _read_flags(), dir_fd=directory_fd)
            held = os.fstat(descriptor)
            named = os.stat(
                parts[-1], dir_fd=directory_fd, follow_symlinks=False
            )
            if (
                not _regular_single_link(held)
                or not _regular_single_link(named)
                or _identity(held) != _identity(named)
            ):
                raise WorkspaceVerificationError("workspace artifact is unsafe")
            payload = _read_descriptor(descriptor, max_bytes)
            leaf = _VerifiedReaderLeaf(
                relative_path=relative_path,
                descriptor=descriptor,
                identity=_identity(held),
                size=len(payload),
                sha256=hashlib.sha256(payload).hexdigest(),
                max_bytes=max_bytes,
            )
            descriptor = -1
            return leaf, payload
        except WorkspaceError:
            raise
        except (OSError, NotImplementedError, TypeError) as exc:
            raise WorkspaceVerificationError(
                "workspace artifact cannot be opened safely"
            ) from exc
        finally:
            if descriptor >= 0:
                try:
                    os.close(descriptor)
                except OSError:
                    pass

    @classmethod
    def _open_posix(
        cls, path: str, allowed: frozenset[str]
    ) -> "VerifiedWorkspaceReader":
        handles: _PosixWorkspaceHandles | None = None
        opened: list[_VerifiedReaderLeaf] = []
        transferred = False
        try:
            handles = _open_posix_workspace(path)
            handles.chain.validate(error_type=WorkspaceVerificationError)
            marker_leaf, marker = cls._open_posix_leaf(
                handles, COMPLETE_NAME, max_bytes=_MAX_MARKER_BYTES
            )
            opened.append(marker_leaf)
            manifest_leaf, manifest_payload = cls._open_posix_leaf(
                handles, MANIFEST_NAME, max_bytes=_MAX_MANIFEST_BYTES
            )
            opened.append(manifest_leaf)
            manifest_digest = cls._validate_commit_metadata(marker, manifest_payload)
            manifest = _parse_manifest(manifest_payload, allowed)
            expected_root, expected_source = cls._expected_inventory(manifest)
            if set(os.listdir(handles.target_fd)) != expected_root:
                raise WorkspaceVerificationError("workspace inventory is invalid")
            if set(os.listdir(handles.source_fd)) != expected_source:
                raise WorkspaceVerificationError("workspace inventory is invalid")
            leaves: dict[str, _VerifiedReaderLeaf] = {}
            for item in manifest["artifacts"]:
                leaf, payload = cls._open_posix_leaf(
                    handles,
                    item["path"],
                    max_bytes=DEFAULT_MAX_ARTIFACT_BYTES,
                )
                opened.append(leaf)
                if len(payload) != item["size"]:
                    raise WorkspaceVerificationError(
                        "workspace artifact size changed"
                    )
                if hashlib.sha256(payload).hexdigest() != item["sha256"]:
                    raise WorkspaceVerificationError(
                        "workspace artifact digest changed"
                    )
                leaves[item["path"]] = leaf
            handles.chain.validate(error_type=WorkspaceVerificationError)
            result_manifest = dict(manifest)
            result_manifest["commit_sha256"] = manifest_digest
            reader = cls(
                path,
                allowed_artifacts=allowed,
                backend="posix",
                manifest=result_manifest,
                source_digest=manifest_digest,
                leaves=leaves,
                marker_leaf=marker_leaf,
                manifest_leaf=manifest_leaf,
                posix_handles=handles,
            )
            transferred = True
            return reader
        finally:
            if not transferred:
                for leaf in reversed(opened):
                    try:
                        os.close(leaf.descriptor)
                    except OSError:
                        pass
                if handles is not None:
                    _close_posix_handles(handles)

    @staticmethod
    def _open_windows_leaf(
        path: str, relative_path: str, *, max_bytes: int
    ) -> tuple[_VerifiedReaderLeaf, bytes]:
        descriptor = -1
        try:
            artifact_path = os.path.join(path, *relative_path.split("/"))
            descriptor, identity = _open_windows_regular_fd(
                artifact_path, create_new=False
            )
            payload = _read_descriptor(descriptor, max_bytes)
            leaf = _VerifiedReaderLeaf(
                relative_path=relative_path,
                descriptor=descriptor,
                identity=identity,
                size=len(payload),
                sha256=hashlib.sha256(payload).hexdigest(),
                max_bytes=max_bytes,
            )
            descriptor = -1
            return leaf, payload
        except WorkspaceError:
            raise
        except (OSError, NotImplementedError, TypeError) as exc:
            raise WorkspaceVerificationError(
                "workspace artifact cannot be opened safely"
            ) from exc
        finally:
            if descriptor >= 0:
                try:
                    os.close(descriptor)
                except OSError:
                    pass

    @classmethod
    def _open_windows(
        cls, path: str, allowed: frozenset[str]
    ) -> "VerifiedWorkspaceReader":
        handles = None
        opened: list[_VerifiedReaderLeaf] = []
        transferred = False
        target = os.path.abspath(path)
        try:
            handles = _open_windows_workspace(target)
            marker_leaf, marker = cls._open_windows_leaf(
                target, COMPLETE_NAME, max_bytes=_MAX_MARKER_BYTES
            )
            opened.append(marker_leaf)
            manifest_leaf, manifest_payload = cls._open_windows_leaf(
                target, MANIFEST_NAME, max_bytes=_MAX_MANIFEST_BYTES
            )
            opened.append(manifest_leaf)
            manifest_digest = cls._validate_commit_metadata(marker, manifest_payload)
            manifest = _parse_manifest(manifest_payload, allowed)
            expected_root, expected_source = cls._expected_inventory(manifest)
            if set(os.listdir(target)) != expected_root:
                raise WorkspaceVerificationError("workspace inventory is invalid")
            if set(os.listdir(os.path.join(target, "source"))) != expected_source:
                raise WorkspaceVerificationError("workspace inventory is invalid")
            leaves: dict[str, _VerifiedReaderLeaf] = {}
            for item in manifest["artifacts"]:
                leaf, payload = cls._open_windows_leaf(
                    target,
                    item["path"],
                    max_bytes=DEFAULT_MAX_ARTIFACT_BYTES,
                )
                opened.append(leaf)
                if len(payload) != item["size"]:
                    raise WorkspaceVerificationError(
                        "workspace artifact size changed"
                    )
                if hashlib.sha256(payload).hexdigest() != item["sha256"]:
                    raise WorkspaceVerificationError(
                        "workspace artifact digest changed"
                    )
                leaves[item["path"]] = leaf
            _verify_windows_workspace_identity(target, handles)
            result_manifest = dict(manifest)
            result_manifest["commit_sha256"] = manifest_digest
            reader = cls(
                target,
                allowed_artifacts=allowed,
                backend="windows",
                manifest=result_manifest,
                source_digest=manifest_digest,
                leaves=leaves,
                marker_leaf=marker_leaf,
                manifest_leaf=manifest_leaf,
                windows_handles=handles,
            )
            transferred = True
            return reader
        finally:
            if not transferred:
                for leaf in reversed(opened):
                    try:
                        os.close(leaf.descriptor)
                    except OSError:
                        pass
                if handles is not None:
                    _close_windows_workspace(handles)

    @staticmethod
    def _validate_commit_metadata(marker: bytes, manifest_payload: bytes) -> str:
        if (
            not marker.startswith(_MARKER_PREFIX)
            or not marker.endswith(b"\n")
            or len(marker) != _MAX_MARKER_BYTES
        ):
            raise WorkspaceVerificationError("workspace marker is invalid")
        try:
            digest = marker[len(_MARKER_PREFIX) : -1].decode("ascii")
        except UnicodeDecodeError as exc:
            raise WorkspaceVerificationError("workspace marker is invalid") from exc
        if _SHA256_PATTERN.fullmatch(digest) is None:
            raise WorkspaceVerificationError("workspace marker is invalid")
        if hashlib.sha256(manifest_payload).hexdigest() != digest:
            raise WorkspaceVerificationError("workspace manifest digest changed")
        return digest

    def _read_leaf(self, leaf: _VerifiedReaderLeaf) -> bytes:
        try:
            held = os.fstat(leaf.descriptor)
            if (
                not _regular_single_link(held)
                or (
                    self.backend == "posix"
                    and _identity(held) != leaf.identity
                )
            ):
                raise WorkspaceVerificationError(
                    "workspace artifact identity changed"
                )
            if self.backend == "posix":
                if self._posix_handles is None:
                    raise WorkspaceVerificationError(
                        "workspace reader handles are unavailable"
                    )
                parts = leaf.relative_path.split("/")
                directory_fd = (
                    self._posix_handles.target_fd
                    if len(parts) == 1
                    else self._posix_handles.source_fd
                )
                named = os.stat(
                    parts[-1], dir_fd=directory_fd, follow_symlinks=False
                )
                if (
                    not _regular_single_link(named)
                    or _identity(named) != leaf.identity
                ):
                    raise WorkspaceVerificationError(
                        "workspace artifact identity changed"
                    )
            payload = _read_descriptor(leaf.descriptor, leaf.max_bytes)
        except WorkspaceError:
            raise
        except (OSError, NotImplementedError, TypeError) as exc:
            raise WorkspaceVerificationError(
                "workspace artifact identity changed"
            ) from exc
        if len(payload) != leaf.size:
            raise WorkspaceVerificationError("workspace artifact size changed")
        if hashlib.sha256(payload).hexdigest() != leaf.sha256:
            raise WorkspaceVerificationError("workspace artifact digest changed")
        return payload

    def _validate_identity(self) -> None:
        if self.closed:
            raise WorkspaceVerificationError("workspace reader is closed")
        if self.backend == "posix":
            if self._posix_handles is None:
                raise WorkspaceVerificationError(
                    "workspace reader handles are unavailable"
                )
            self._posix_handles.chain.validate(
                error_type=WorkspaceVerificationError
            )
        else:
            if self._windows_handles is None:
                raise WorkspaceVerificationError(
                    "workspace reader handles are unavailable"
                )
            handles = self._windows_handles
            for handle, expected_identity in zip(
                handles[:3], handles[3:]
            ):
                try:
                    metadata = _windows_handle_metadata(int(handle))
                except (OSError, NotImplementedError, TypeError) as exc:
                    raise WorkspaceVerificationError(
                        "workspace identity changed"
                    ) from exc
                if (
                    metadata["identity"] != expected_identity
                    or not metadata["directory"]
                    or metadata["reparse"]
                ):
                    raise WorkspaceVerificationError(
                        "workspace identity changed"
                    )

    def _validate_inventory(self) -> None:
        expected_root, expected_source = self._expected_inventory(self.manifest)
        try:
            if self.backend == "posix":
                assert self._posix_handles is not None
                root = set(os.listdir(self._posix_handles.target_fd))
                source = set(os.listdir(self._posix_handles.source_fd))
            else:
                if self._windows_handles is None:
                    raise WorkspaceVerificationError(
                        "workspace reader handles are unavailable"
                    )
                root = _windows_directory_names(
                    int(self._windows_handles[1])
                )
                source = _windows_directory_names(
                    int(self._windows_handles[2])
                )
        except WorkspaceError:
            raise
        except (OSError, NotImplementedError, TypeError) as exc:
            raise WorkspaceVerificationError(
                "workspace inventory is invalid"
            ) from exc
        if root != expected_root or source != expected_source:
            raise WorkspaceVerificationError("workspace inventory is invalid")

    def _validate_metadata(self) -> None:
        marker = self._read_leaf(self._marker_leaf)
        manifest_payload = self._read_leaf(self._manifest_leaf)
        digest = self._validate_commit_metadata(marker, manifest_payload)
        if digest != self.source_digest:
            raise WorkspaceVerificationError("workspace commit digest changed")

    def read(
        self, relative_path: str, *, max_bytes: int = DEFAULT_MAX_ARTIFACT_BYTES
    ) -> ResumeArtifact:
        """Read one manifested artifact without reopening its pathname."""
        relative = next(iter(_normalize_artifacts((relative_path,))))
        if relative not in self.allowed_artifacts:
            raise WorkspaceVerificationError("workspace artifact is not allowlisted")
        leaf = self._leaves.get(relative)
        if leaf is None:
            raise WorkspaceVerificationError("workspace artifact is not manifested")
        if max_bytes < leaf.size:
            raise WorkspaceVerificationError("workspace artifact is too large")
        self._validate_identity()
        self._validate_inventory()
        self._validate_metadata()
        payload = self._read_leaf(leaf)
        self._validate_identity()
        return ResumeArtifact(payload, self.source_format, self.source_digest)

    def verify_unchanged(self) -> dict:
        """Re-hash the held committed snapshot before consuming its results."""
        self._validate_identity()
        self._validate_inventory()
        self._validate_metadata()
        for leaf in self._leaves.values():
            self._read_leaf(leaf)
        self._validate_identity()
        return dict(self.manifest)

    def close(self) -> None:
        if self.closed:
            return
        self.closed = True
        for leaf in reversed(
            [*self._leaves.values(), self._manifest_leaf, self._marker_leaf]
        ):
            try:
                os.close(leaf.descriptor)
            except OSError:
                pass
        self._leaves.clear()
        if self._posix_handles is not None:
            _close_posix_handles(self._posix_handles)
            self._posix_handles = None
        if self._windows_handles is not None:
            _close_windows_workspace(self._windows_handles)
            self._windows_handles = None

    def __enter__(self) -> "VerifiedWorkspaceReader":
        if self.closed:
            raise WorkspaceVerificationError("workspace reader is closed")
        return self

    def __exit__(self, exc_type, exc, traceback) -> bool:
        self.close()
        return False


def read_resume_artifact(
    path: str,
    relative_path: str,
    *,
    allowed_artifacts: Iterable[str],
    max_bytes: int = DEFAULT_MAX_ARTIFACT_BYTES,
) -> ResumeArtifact:
    """Read one legacy or committed artifact without ever mutating its tree."""
    allowed = _normalize_artifacts(allowed_artifacts)
    relative = next(iter(_normalize_artifacts((relative_path,))))
    if relative not in allowed:
        raise WorkspaceVerificationError("resume artifact is not allowlisted")
    backend = preflight_backend()
    if backend == "windows":
        handles_windows = _open_windows_workspace(path)
        target = os.path.abspath(path)
        try:
            marker = os.path.join(target, COMPLETE_NAME)
            if os.path.lexists(marker):
                manifest, payload = _verify_windows_handles(
                    path,
                    handles_windows,
                    allowed,
                    capture_path=relative,
                )
                return ResumeArtifact(
                    payload=payload,
                    source_format=FORMAT,
                    source_digest=manifest["commit_sha256"],
                )
            if os.path.lexists(os.path.join(target, MANIFEST_NAME)):
                raise WorkspaceVerificationError(
                    "incomplete immutable workspace cannot be resumed"
                )
            artifact_path = os.path.join(target, *relative.split("/"))
            try:
                payload = _read_windows_named_regular(
                    artifact_path, max_bytes=max_bytes
                )
            except WorkspaceVerificationError as exc:
                cause = exc.__cause__
                if isinstance(cause, FileNotFoundError):
                    payload = None
                else:
                    raise
            _verify_windows_workspace_identity(path, handles_windows)
            return ResumeArtifact(
                payload=payload,
                source_format="legacy-read-only",
                source_digest=hashlib.sha256(payload or b"").hexdigest(),
            )
        finally:
            _close_windows_workspace(handles_windows)
    handles = _open_posix_workspace(path)
    target_fd = handles.target_fd
    source_fd = handles.source_fd
    try:
        try:
            os.stat(COMPLETE_NAME, dir_fd=target_fd, follow_symlinks=False)
            has_marker = True
        except FileNotFoundError:
            has_marker = False
        if has_marker:
            manifest, payload = _verify_posix_handles(
                handles, allowed, capture_path=relative
            )
            return ResumeArtifact(
                payload=payload,
                source_format=FORMAT,
                source_digest=manifest["commit_sha256"],
            )
        try:
            os.stat(MANIFEST_NAME, dir_fd=target_fd, follow_symlinks=False)
        except FileNotFoundError:
            pass
        else:
            raise WorkspaceVerificationError(
                "incomplete immutable workspace cannot be resumed"
            )
        parts = relative.split("/")
        directory_fd = target_fd if len(parts) == 1 else source_fd
        try:
            payload = _read_named_regular(
                directory_fd, parts[-1], max_bytes=max_bytes
            )
        except WorkspaceVerificationError as exc:
            cause = exc.__cause__
            if isinstance(cause, FileNotFoundError):
                payload = None
            else:
                raise
        digest_payload = payload if payload is not None else b""
        handles.chain.validate(error_type=WorkspaceVerificationError)
        return ResumeArtifact(
            payload=payload,
            source_format="legacy-read-only",
            source_digest=hashlib.sha256(digest_payload).hexdigest(),
        )
    finally:
        _close_posix_handles(handles)


def ensure_container(path: str) -> str:
    """Create one non-output container beneath an existing parent, if absent."""
    backend = preflight_backend()
    target = os.path.abspath(path)
    parent = os.path.dirname(target)
    name = os.path.basename(target)
    if not name:
        raise WorkspaceWriteError("workspace container parent does not exist")
    if backend == "windows":
        if not os.path.isdir(parent):
            raise WorkspaceWriteError("workspace container parent does not exist")
        parent_handle = child_handle = -1
        try:
            parent_handle, _ = _open_windows_path(
                parent, create_new=False, directory=True
            )
            try:
                os.mkdir(target, 0o700)
            except FileExistsError:
                pass
            child_handle, _ = _open_windows_path(
                target, create_new=False, directory=True
            )
            return target
        except WorkspaceError:
            raise
        except (OSError, NotImplementedError, TypeError) as exc:
            raise WorkspaceWriteError(
                "workspace container cannot be prepared"
            ) from exc
        finally:
            for handle in (child_handle, parent_handle):
                if handle >= 0:
                    try:
                        _close_windows_handle(handle)
                    except OSError:
                        pass
    chain: _PosixDirectoryChain | None = None
    try:
        chain = _open_posix_directory_chain(
            parent, error_type=WorkspaceWriteError
        )
        chain.validate(error_type=WorkspaceIdentityError)
        try:
            os.mkdir(name, 0o700, dir_fd=chain.leaf_fd)
        except FileExistsError:
            pass
        chain.append(name, error_type=WorkspaceIdentityError)
        chain.validate(error_type=WorkspaceIdentityError)
        return target
    except WorkspaceError:
        raise
    except (OSError, NotImplementedError, TypeError) as exc:
        raise WorkspaceWriteError("workspace container cannot be prepared") from exc
    finally:
        if chain is not None:
            chain.close()
