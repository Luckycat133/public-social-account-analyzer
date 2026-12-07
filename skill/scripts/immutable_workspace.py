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


_MARKER_PREFIX = b"PUBLIC-SOCIAL-ACCOUNT-ANALYZER-COMPLETE-V1\nmanifest-sha256="
_SHA256_PATTERN = re.compile(r"[0-9a-f]{64}")
_MAX_MANIFEST_BYTES = 1024 * 1024
_MAX_MARKER_BYTES = len(_MARKER_PREFIX) + 65
_FINAL_COMMIT_IO_ATTEMPTS = 3
_COMMIT_INDETERMINATE_MESSAGE = (
    "workspace commit durability or final verification is indeterminate"
)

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
    WorkspaceError, WorkspaceExistsError, WorkspaceCapabilityError,
    WorkspaceIdentityError, WorkspaceVerificationError, WorkspaceWriteError,
    WorkspaceCommitIndeterminate,
    _identity, _backend_kind, _directory_flags, _read_flags, _create_flags,
    _PosixChainEntry, _PosixDirectoryChain, _open_posix_directory_chain,
    _preflight_posix, _preflight_windows, _WindowsFileTime, _WindowsHandleInformation,
    _windows_kernel32, _windows_error, _windows_handle_metadata, _parse_windows_directory_buffer,
    _windows_directory_names, _close_windows_handle, _open_windows_path,
    _windows_file_handle_to_fd, _open_windows_regular_fd, preflight_backend,
)
from _immutable_workspace_guards import (
    FORMAT, MANIFEST_NAME, COMPLETE_NAME, DEFAULT_MAX_ARTIFACT_BYTES,
    _normalized_comparison_path, _lexically_overlaps, reject_workspace_overlap,
    preflight_workspace_target, reject_sealed_workspace, _normalize_artifacts,
    _regular_single_link, _read_descriptor,
)


@dataclass
class _OwnedLeaf:
    relative_path: str
    descriptor: int
    identity: tuple[int, int]


class ImmutableWorkspace:
    """A final-name reservation whose artifacts and commit are create-only."""

    def __init__(
        self,
        path: str,
        *,
        allowed_artifacts: frozenset[str],
        backend: str,
        parent_handle: object,
        target_handle: object,
        source_handle: object,
        target_identity: tuple[int, int],
        source_identity: tuple[int, int],
        target_name: str,
        parent_identity: tuple[int, int] | None = None,
        posix_chain: _PosixDirectoryChain | None = None,
    ) -> None:
        self.path = os.path.abspath(path)
        self.parent_path = os.path.dirname(self.path)
        self.source_path = os.path.join(self.path, "source")
        self.allowed_artifacts = allowed_artifacts
        self.backend = backend
        self.parent_handle = parent_handle
        self.target_handle = target_handle
        self.source_handle = source_handle
        self.target_identity = target_identity
        self.source_identity = source_identity
        self.parent_identity = parent_identity
        self.target_name = target_name
        self.posix_chain = posix_chain
        self._leaves: dict[str, _OwnedLeaf] = {}
        self._invalid = False
        self._committed = False
        self._marker_finalized = False
        self.closed = False

    def __fspath__(self) -> str:
        return self.path

    @classmethod
    def reserve(
        cls, path: str, *, allowed_artifacts: Iterable[str]
    ) -> "ImmutableWorkspace":
        allowed = _normalize_artifacts(allowed_artifacts)
        backend = preflight_backend()
        target = os.path.abspath(path)
        parent = os.path.dirname(target)
        name = os.path.basename(target)
        if not name or name in {".", ".."}:
            raise WorkspaceWriteError("invalid workspace target")
        if backend == "posix":
            return cls._reserve_posix(target, parent, name, allowed)
        if not os.path.isdir(parent):
            raise WorkspaceWriteError("workspace parent does not exist")
        return cls._reserve_windows(target, parent, name, allowed)

    @classmethod
    def _reserve_posix(
        cls,
        target: str,
        parent: str,
        name: str,
        allowed: frozenset[str],
    ) -> "ImmutableWorkspace":
        chain: _PosixDirectoryChain | None = None
        transferred = False
        try:
            chain = _open_posix_directory_chain(
                parent, error_type=WorkspaceWriteError
            )
            chain.validate(error_type=WorkspaceIdentityError)
            parent_fd = chain.leaf_fd
            parent_identity = chain.entries[-1].identity
            try:
                os.mkdir(name, 0o700, dir_fd=parent_fd)
            except FileExistsError as exc:
                raise WorkspaceExistsError("workspace target already exists") from exc
            target_entry = chain.append(
                name, error_type=WorkspaceIdentityError
            )
            os.mkdir("source", 0o700, dir_fd=target_entry.descriptor)
            source_entry = chain.append(
                "source", error_type=WorkspaceIdentityError
            )
            chain.validate(error_type=WorkspaceIdentityError)
            reservation = cls(
                target,
                allowed_artifacts=allowed,
                backend="posix",
                parent_handle=parent_fd,
                target_handle=target_entry.descriptor,
                source_handle=source_entry.descriptor,
                target_identity=target_entry.identity,
                source_identity=source_entry.identity,
                target_name=name,
                parent_identity=parent_identity,
                posix_chain=chain,
            )
            transferred = True
            return reservation
        except WorkspaceError:
            raise
        except FileExistsError as exc:
            raise WorkspaceExistsError("workspace child already exists") from exc
        except (OSError, NotImplementedError, TypeError) as exc:
            raise WorkspaceWriteError("workspace cannot be reserved") from exc
        finally:
            if not transferred and chain is not None:
                chain.close()

    @classmethod
    def _reserve_windows(
        cls,
        target: str,
        parent: str,
        name: str,
        allowed: frozenset[str],
    ) -> "ImmutableWorkspace":
        parent_handle = target_handle = source_handle = -1
        transferred = False
        try:
            parent_handle, parent_metadata = _open_windows_path(
                parent, create_new=False, directory=True
            )
            try:
                os.mkdir(target, 0o700)
            except FileExistsError as exc:
                raise WorkspaceExistsError(
                    "workspace target already exists"
                ) from exc
            created_target = os.lstat(target)
            if (
                not stat.S_ISDIR(created_target.st_mode)
                or stat.S_ISLNK(created_target.st_mode)
            ):
                raise WorkspaceIdentityError("workspace target identity changed")
            target_handle, target_metadata = _open_windows_path(
                target, create_new=False, directory=True
            )
            if created_target.st_ino != target_metadata["identity"][1]:
                raise WorkspaceIdentityError("workspace target identity changed")
            source = os.path.join(target, "source")
            os.mkdir(source, 0o700)
            created_source = os.lstat(source)
            if (
                not stat.S_ISDIR(created_source.st_mode)
                or stat.S_ISLNK(created_source.st_mode)
            ):
                raise WorkspaceIdentityError("workspace source identity changed")
            source_handle, source_metadata = _open_windows_path(
                source, create_new=False, directory=True
            )
            if created_source.st_ino != source_metadata["identity"][1]:
                raise WorkspaceIdentityError("workspace source identity changed")
            reservation = cls(
                target,
                allowed_artifacts=allowed,
                backend="windows",
                parent_handle=parent_handle,
                target_handle=target_handle,
                source_handle=source_handle,
                target_identity=target_metadata["identity"],
                source_identity=source_metadata["identity"],
                target_name=name,
                parent_identity=parent_metadata["identity"],
            )
            transferred = True
            return reservation
        except WorkspaceError:
            raise
        except FileExistsError as exc:
            raise WorkspaceExistsError("workspace child already exists") from exc
        except (OSError, NotImplementedError, TypeError) as exc:
            raise WorkspaceWriteError("workspace cannot be reserved") from exc
        finally:
            if not transferred:
                for handle in (source_handle, target_handle, parent_handle):
                    if handle >= 0:
                        try:
                            _close_windows_handle(handle)
                        except OSError:
                            pass

    @property
    def _target_fd(self) -> int:
        if self.backend != "posix":
            raise WorkspaceCapabilityError("POSIX directory descriptor is unavailable")
        return int(self.target_handle)

    @property
    def _source_fd(self) -> int:
        if self.backend != "posix":
            raise WorkspaceCapabilityError("POSIX directory descriptor is unavailable")
        return int(self.source_handle)

    @property
    def _parent_fd(self) -> int:
        if self.backend != "posix":
            raise WorkspaceCapabilityError("POSIX directory descriptor is unavailable")
        return int(self.parent_handle)

    def _artifact_location(self, relative_path: str) -> tuple[int, str]:
        parts = relative_path.split("/")
        if len(parts) == 1:
            return self._target_fd, parts[0]
        return self._source_fd, parts[1]

    def _artifact_path(self, relative_path: str) -> str:
        return os.path.join(self.path, *relative_path.split("/"))

    def verify_identity(self) -> None:
        if self.closed:
            raise WorkspaceIdentityError("workspace is closed")
        if self.backend == "windows":
            try:
                held_parent = _windows_handle_metadata(int(self.parent_handle))
                held_target = _windows_handle_metadata(int(self.target_handle))
                held_source = _windows_handle_metadata(int(self.source_handle))
                named_parent_handle, named_parent = _open_windows_path(
                    self.parent_path, create_new=False, directory=True
                )
                try:
                    named_target_handle, named_target = _open_windows_path(
                        self.path, create_new=False, directory=True
                    )
                    try:
                        named_source_handle, named_source = _open_windows_path(
                            self.source_path, create_new=False, directory=True
                        )
                        try:
                            if (
                                self.parent_identity is None
                                or held_parent["identity"] != self.parent_identity
                                or named_parent["identity"] != self.parent_identity
                                or held_target["identity"] != self.target_identity
                                or named_target["identity"] != self.target_identity
                                or held_source["identity"] != self.source_identity
                                or named_source["identity"] != self.source_identity
                            ):
                                raise WorkspaceIdentityError(
                                    "workspace identity changed"
                                )
                        finally:
                            _close_windows_handle(named_source_handle)
                    finally:
                        _close_windows_handle(named_target_handle)
                finally:
                    _close_windows_handle(named_parent_handle)
                return
            except WorkspaceError:
                raise
            except (OSError, NotImplementedError, TypeError) as exc:
                raise WorkspaceIdentityError(
                    "workspace identity cannot be verified"
                ) from exc
        if self.posix_chain is None:
            raise WorkspaceIdentityError("workspace path chain is unavailable")
        self.posix_chain.validate(error_type=WorkspaceIdentityError)

    def _create_leaf(self, relative_path: str) -> _OwnedLeaf:
        if relative_path in self._leaves:
            raise WorkspaceExistsError("workspace artifact already created")
        if self.backend == "posix":
            directory_fd, leaf = self._artifact_location(relative_path)
        else:
            directory_fd, leaf = -1, ""
        descriptor = -1
        try:
            self.verify_identity()
            try:
                if self.backend == "posix":
                    descriptor = os.open(
                        leaf, _create_flags(), 0o600, dir_fd=directory_fd
                    )
                    metadata = os.fstat(descriptor)
                    identity = _identity(metadata)
                else:
                    descriptor, identity = _open_windows_regular_fd(
                        self._artifact_path(relative_path), create_new=True
                    )
            except FileExistsError as exc:
                raise WorkspaceExistsError(
                    "workspace artifact already exists"
                ) from exc
            metadata = os.fstat(descriptor)
            if not _regular_single_link(metadata):
                raise WorkspaceWriteError("workspace artifact is unsafe")
            owned = _OwnedLeaf(relative_path, descriptor, identity)
            self._leaves[relative_path] = owned
            descriptor = -1
            self.verify_identity()
            self._verify_leaf_identity(owned)
            return owned
        except WorkspaceError:
            raise
        except (OSError, NotImplementedError, TypeError) as exc:
            raise WorkspaceWriteError("workspace artifact cannot be created") from exc
        finally:
            if descriptor >= 0:
                try:
                    os.close(descriptor)
                except OSError:
                    pass

    @contextmanager
    def open_text(
        self, relative_path: str, *, newline: str | None = None
    ) -> Iterator[object]:
        normalized = _normalize_artifacts((relative_path,))
        relative = next(iter(normalized))
        if relative not in self.allowed_artifacts:
            raise WorkspaceWriteError("workspace artifact is not allowlisted")
        if self._committed:
            raise WorkspaceWriteError("workspace is already committed")
        owned = self._create_leaf(relative)
        handle = None
        try:
            handle = os.fdopen(
                os.dup(owned.descriptor),
                "w",
                encoding="utf-8",
                newline=newline,
            )
            yield handle
            handle.flush()
            os.fsync(handle.fileno())
        except BaseException:
            self._invalid = True
            raise
        finally:
            if handle is not None:
                try:
                    handle.close()
                except OSError:
                    self._invalid = True

    @contextmanager
    def open_binary(self, relative_path: str) -> Iterator[object]:
        """Open one allowlisted artifact for a create-only binary write."""
        normalized = _normalize_artifacts((relative_path,))
        relative = next(iter(normalized))
        if relative not in self.allowed_artifacts:
            raise WorkspaceWriteError("workspace artifact is not allowlisted")
        if self._committed:
            raise WorkspaceWriteError("workspace is already committed")
        owned = self._create_leaf(relative)
        handle = None
        try:
            handle = os.fdopen(os.dup(owned.descriptor), "wb")
            yield handle
            handle.flush()
            os.fsync(handle.fileno())
        except BaseException:
            self._invalid = True
            raise
        finally:
            if handle is not None:
                try:
                    handle.close()
                except OSError:
                    self._invalid = True

    def _verify_leaf_identity(self, owned: _OwnedLeaf) -> os.stat_result:
        if self.backend == "windows":
            try:
                held = os.fstat(owned.descriptor)
                named_handle, named = _open_windows_path(
                    self._artifact_path(owned.relative_path),
                    create_new=False,
                    directory=False,
                )
                try:
                    if (
                        not _regular_single_link(held)
                        or named["reparse"]
                        or named["directory"]
                        or named["links"] != 1
                        or named["identity"] != owned.identity
                    ):
                        raise WorkspaceIdentityError(
                            "workspace artifact identity changed"
                        )
                finally:
                    _close_windows_handle(named_handle)
                return held
            except WorkspaceError:
                raise
            except (OSError, NotImplementedError, TypeError) as exc:
                raise WorkspaceIdentityError(
                    "workspace artifact identity changed"
                ) from exc
        directory_fd, leaf = self._artifact_location(owned.relative_path)
        try:
            held = os.fstat(owned.descriptor)
            named = os.stat(leaf, dir_fd=directory_fd, follow_symlinks=False)
        except (OSError, NotImplementedError, TypeError) as exc:
            raise WorkspaceIdentityError("workspace artifact identity changed") from exc
        if (
            not _regular_single_link(held)
            or not _regular_single_link(named)
            or _identity(held) != owned.identity
            or _identity(named) != owned.identity
        ):
            raise WorkspaceIdentityError("workspace artifact identity changed")
        return held

    def _inventory_names(self, paths: Iterable[str]) -> tuple[set[str], set[str]]:
        root = {"source"}
        source: set[str] = set()
        for relative in paths:
            parts = relative.split("/")
            if len(parts) == 1:
                root.add(parts[0])
            else:
                source.add(parts[1])
        return root, source

    def _verify_inventory(self, paths: Iterable[str]) -> None:
        expected_root, expected_source = self._inventory_names(paths)
        if self.backend == "posix":
            actual_root = set(os.listdir(self._target_fd))
            actual_source = set(os.listdir(self._source_fd))
        else:
            actual_root = set(os.listdir(self.path))
            actual_source = set(os.listdir(self.source_path))
        if COMPLETE_NAME in actual_root or MANIFEST_NAME in actual_root:
            raise WorkspaceExistsError("workspace commit metadata already exists")
        if actual_root != expected_root or actual_source != expected_source:
            raise WorkspaceIdentityError("workspace inventory changed")

    def _artifact_evidence(self) -> list[dict[str, object]]:
        evidence: list[dict[str, object]] = []
        for relative in sorted(self._leaves):
            if relative in {MANIFEST_NAME, COMPLETE_NAME}:
                continue
            owned = self._leaves[relative]
            metadata = self._verify_leaf_identity(owned)
            payload = _read_descriptor(
                owned.descriptor, DEFAULT_MAX_ARTIFACT_BYTES
            )
            if len(payload) != metadata.st_size:
                raise WorkspaceIdentityError("workspace artifact size changed")
            evidence.append(
                {
                    "path": relative,
                    "size": len(payload),
                    "sha256": hashlib.sha256(payload).hexdigest(),
                }
            )
        return evidence

    def _write_metadata(self, relative_path: str, payload: bytes) -> _OwnedLeaf:
        owned = self._create_leaf(relative_path)
        try:
            self._write_descriptor(owned.descriptor, payload)
            os.fsync(owned.descriptor)
            self._verify_leaf_identity(owned)
            return owned
        except BaseException:
            self._invalid = True
            raise

    @staticmethod
    def _write_descriptor(descriptor: int, payload: bytes) -> None:
        view = memoryview(payload)
        while view:
            written = os.write(descriptor, view)
            if written <= 0:
                raise OSError("short workspace metadata write")
            view = view[written:]

    def _sync_precommit_directories(self) -> None:
        if self.backend != "posix":
            return
        try:
            os.fsync(self._source_fd)
            os.fsync(self._target_fd)
            os.fsync(self._parent_fd)
        except OSError as exc:
            self._invalid = True
            raise WorkspaceWriteError("workspace commit cannot be synced") from exc

    def _sync_final_marker(self, marker_owned: _OwnedLeaf) -> None:
        for _ in range(_FINAL_COMMIT_IO_ATTEMPTS):
            self.verify_identity()
            self._verify_leaf_identity(marker_owned)
            try:
                os.fsync(marker_owned.descriptor)
            except OSError:
                continue
            return
        raise WorkspaceCommitIndeterminate() from None

    def _verify_visible_commit(self) -> dict:
        for _ in range(_FINAL_COMMIT_IO_ATTEMPTS):
            try:
                return verify_committed_workspace(
                    self.path, allowed_artifacts=self.allowed_artifacts
                )
            except OSError:
                continue
        raise WorkspaceCommitIndeterminate() from None

    def commit(self) -> str:
        """Create manifest then ``.complete``; never repair or roll back."""
        if self.closed:
            raise WorkspaceIdentityError("workspace is closed")
        if self._committed:
            raise WorkspaceWriteError("workspace is already committed")
        if self._invalid:
            raise WorkspaceWriteError("workspace serialization did not complete")
        self.verify_identity()
        application_paths = set(self._leaves)
        if not application_paths.issubset(self.allowed_artifacts):
            raise WorkspaceWriteError("workspace contains unallowlisted artifacts")
        self._verify_inventory(application_paths)
        artifacts = self._artifact_evidence()
        manifest = {"artifacts": artifacts, "format": FORMAT}
        manifest_bytes = (
            json.dumps(
                manifest,
                ensure_ascii=False,
                sort_keys=True,
                separators=(",", ":"),
            ).encode("utf-8")
            + b"\n"
        )
        manifest_digest = hashlib.sha256(manifest_bytes).hexdigest()
        self._write_metadata(MANIFEST_NAME, manifest_bytes)
        self.verify_identity()
        self._verify_committing_tree(manifest, manifest_digest, marker=False)
        marker_owned = self._create_leaf(COMPLETE_NAME)
        try:
            os.fsync(marker_owned.descriptor)
        except OSError as exc:
            self._invalid = True
            raise WorkspaceWriteError("workspace marker cannot be prepared") from exc
        self._sync_precommit_directories()
        self.verify_identity()
        self._verify_committing_tree(manifest, manifest_digest, marker=True)
        marker = _MARKER_PREFIX + manifest_digest.encode("ascii") + b"\n"
        try:
            self._write_descriptor(marker_owned.descriptor, marker)
            self._marker_finalized = True
            self._sync_final_marker(marker_owned)
            self.verify_identity()
            self._verify_committing_tree(manifest, manifest_digest, marker=True)
            verified = self._verify_visible_commit()
            if verified.get("commit_sha256") != manifest_digest:
                raise WorkspaceIdentityError("workspace commit digest changed")
        except Exception:
            self._invalid = True
            raise
        self._committed = True
        return manifest_digest

    def _verify_committing_tree(
        self, manifest: dict, manifest_digest: str, *, marker: bool
    ) -> None:
        paths = [item["path"] for item in manifest["artifacts"]]
        expected_root, expected_source = self._inventory_names(paths)
        expected_root.add(MANIFEST_NAME)
        if marker:
            expected_root.add(COMPLETE_NAME)
        actual_root = set(
            os.listdir(self._target_fd)
            if self.backend == "posix"
            else os.listdir(self.path)
        )
        actual_source = set(
            os.listdir(self._source_fd)
            if self.backend == "posix"
            else os.listdir(self.source_path)
        )
        if actual_root != expected_root:
            raise WorkspaceIdentityError("workspace inventory changed")
        if actual_source != expected_source:
            raise WorkspaceIdentityError("workspace inventory changed")
        for item in manifest["artifacts"]:
            relative = item["path"]
            owned = self._leaves[relative]
            metadata = self._verify_leaf_identity(owned)
            payload = _read_descriptor(
                owned.descriptor, DEFAULT_MAX_ARTIFACT_BYTES
            )
            if len(payload) != metadata.st_size or len(payload) != item["size"]:
                raise WorkspaceIdentityError("workspace artifact size changed")
            if hashlib.sha256(payload).hexdigest() != item["sha256"]:
                raise WorkspaceIdentityError("workspace artifact digest changed")
        manifest_metadata = self._verify_leaf_identity(
            self._leaves[MANIFEST_NAME]
        )
        manifest_payload = _read_descriptor(
            self._leaves[MANIFEST_NAME].descriptor, _MAX_MANIFEST_BYTES
        )
        if (
            len(manifest_payload) != manifest_metadata.st_size
            or hashlib.sha256(manifest_payload).hexdigest() != manifest_digest
        ):
            raise WorkspaceIdentityError("workspace manifest changed")
        if marker:
            marker_metadata = self._verify_leaf_identity(
                self._leaves[COMPLETE_NAME]
            )
            marker_payload = _read_descriptor(
                self._leaves[COMPLETE_NAME].descriptor, _MAX_MARKER_BYTES
            )
            expected_marker = (
                _MARKER_PREFIX + manifest_digest.encode("ascii") + b"\n"
                if self._marker_finalized
                else b""
            )
            if (
                len(marker_payload) != marker_metadata.st_size
                or marker_payload != expected_marker
            ):
                raise WorkspaceIdentityError("workspace marker changed")
        self.verify_identity()

    def close(self) -> None:
        if self.closed:
            return
        self.closed = True
        for owned in reversed(tuple(self._leaves.values())):
            try:
                os.close(owned.descriptor)
            except OSError:
                pass
        self._leaves.clear()
        if self.backend == "posix":
            if self.posix_chain is not None:
                self.posix_chain.close()
                self.posix_chain = None
        elif self.backend == "windows":
            for handle in (
                self.source_handle,
                self.target_handle,
                self.parent_handle,
            ):
                if int(handle) >= 0:
                    try:
                        _close_windows_handle(handle)
                    except OSError:
                        pass
        self.source_handle = self.target_handle = self.parent_handle = -1

    def __enter__(self) -> "ImmutableWorkspace":
        if self.closed:
            raise WorkspaceIdentityError("workspace is closed")
        return self

    def __exit__(self, exc_type, exc, traceback) -> bool:
        self.close()
        return False


from _immutable_workspace_verify import (  # noqa: E402
    _PosixWorkspaceHandles, _open_posix_workspace, _read_named_regular,
    _parse_manifest, _verify_posix_handles, _close_posix_handles,
    _open_windows_workspace, _close_windows_workspace, _verify_windows_workspace_identity,
    _read_windows_named_regular, _verify_windows_handles, verify_committed_workspace,
)
from _immutable_workspace_reader import (  # noqa: E402
    ResumeArtifact, _VerifiedReaderLeaf, VerifiedWorkspaceReader, read_resume_artifact, ensure_container,
)

import types as _types  # noqa: E402
import _immutable_workspace_backends as _iw_backends  # noqa: E402
import _immutable_workspace_guards as _iw_guards  # noqa: E402
import _immutable_workspace_verify as _iw_verify  # noqa: E402
import _immutable_workspace_reader as _iw_reader  # noqa: E402

_IW_SUBMODULES = (_iw_backends, _iw_guards, _iw_verify, _iw_reader)


class _WorkspaceFacadeModule(_types.ModuleType):
    """Propagate monkeypatched hooks and attribute lookups on immutable_workspace to its submodules."""

    def __getattr__(self, name: str) -> object:
        for submod in _IW_SUBMODULES:
            if name in submod.__dict__:
                return submod.__dict__[name]
        raise AttributeError(f"module {self.__name__!r} has no attribute {name!r}")

    def __setattr__(self, name: str, value: object) -> None:
        super().__setattr__(name, value)
        for submod in _IW_SUBMODULES:
            if name in submod.__dict__:
                setattr(submod, name, value)

    def __delattr__(self, name: str) -> None:
        super().__delattr__(name)
        for submod in _IW_SUBMODULES:
            if name in submod.__dict__:
                delattr(submod, name)


sys.modules[__name__].__class__ = _WorkspaceFacadeModule
