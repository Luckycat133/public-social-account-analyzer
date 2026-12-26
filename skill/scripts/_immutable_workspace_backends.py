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


class WorkspaceError(RuntimeError):
    """Base class for stable immutable-workspace failures."""


class WorkspaceExistsError(WorkspaceError):
    """A create-only workspace or artifact name was already occupied."""


class WorkspaceCapabilityError(WorkspaceError):
    """The host cannot provide the primitives required by the protocol."""


class WorkspaceIdentityError(WorkspaceError):
    """A held workspace or artifact no longer matches its pathname."""


class WorkspaceVerificationError(WorkspaceError):
    """A committed workspace did not satisfy the manifest contract."""


class WorkspaceWriteError(WorkspaceError):
    """A create-only artifact could not be safely persisted."""


class WorkspaceCommitIndeterminate(WorkspaceError):
    """A visible marker may exist, but commit success cannot be confirmed."""

    def __init__(self) -> None:
        super().__init__(_COMMIT_INDETERMINATE_MESSAGE)


def _identity(metadata) -> tuple[int, int]:
    return metadata.st_dev, metadata.st_ino


def _backend_kind() -> str:
    if os.name == "nt":
        return "windows"
    if sys.platform == "darwin" or sys.platform.startswith("linux"):
        return "posix"
    return "unsupported"


def _directory_flags() -> int:
    return (
        os.O_RDONLY
        | getattr(os, "O_CLOEXEC", 0)
        | getattr(os, "O_DIRECTORY", 0)
        | getattr(os, "O_NOFOLLOW", 0)
    )


def _read_flags() -> int:
    return (
        os.O_RDONLY
        | getattr(os, "O_CLOEXEC", 0)
        | getattr(os, "O_NOFOLLOW", 0)
        | getattr(os, "O_NONBLOCK", 0)
    )


def _create_flags() -> int:
    return (
        os.O_RDWR
        | os.O_CREAT
        | os.O_EXCL
        | getattr(os, "O_CLOEXEC", 0)
        | getattr(os, "O_NOFOLLOW", 0)
        | getattr(os, "O_NONBLOCK", 0)
    )


@dataclass
class _PosixChainEntry:
    name: str | None
    descriptor: int
    identity: tuple[int, int]


class _PosixDirectoryChain:
    """Held no-follow descriptors for every component beneath ``/``."""

    def __init__(self, entries: list[_PosixChainEntry]) -> None:
        self.entries = entries
        self.closed = False
        self._darwin_var_identity: tuple[int, int] | None = None

    @property
    def leaf_fd(self) -> int:
        if self.closed or not self.entries:
            raise WorkspaceIdentityError("workspace path chain is closed")
        return self.entries[-1].descriptor

    @property
    def identities(self) -> tuple[tuple[int, int], ...]:
        return tuple(entry.identity for entry in self.entries)

    def append(
        self,
        name: str,
        *,
        error_type: type[WorkspaceError],
    ) -> _PosixChainEntry:
        descriptor = -1
        try:
            descriptor = os.open(name, _directory_flags(), dir_fd=self.leaf_fd)
            held = os.fstat(descriptor)
            named = os.stat(
                name, dir_fd=self.leaf_fd, follow_symlinks=False
            )
            if (
                not stat.S_ISDIR(held.st_mode)
                or not stat.S_ISDIR(named.st_mode)
                or _identity(held) != _identity(named)
            ):
                raise error_type("workspace path component identity changed")
            entry = _PosixChainEntry(name, descriptor, _identity(held))
            self.entries.append(entry)
            descriptor = -1
            return entry
        except WorkspaceError:
            raise
        except (OSError, NotImplementedError, TypeError) as exc:
            raise error_type("workspace path component cannot be opened safely") from exc
        finally:
            if descriptor >= 0:
                try:
                    os.close(descriptor)
                except OSError:
                    pass

    def directory_components(self, components: list[str], error_type: type[WorkspaceError]) -> list[str]:
        """Expand only macOS's fixed root-owned /var alias, never resolve the user path."""
        if sys.platform != "darwin" or components[:1] != ["var"]:
            return components
        root_fd = self.entries[0].descriptor
        meta = os.stat("var", dir_fd=root_fd, follow_symlinks=False)
        if not stat.S_ISLNK(meta.st_mode):
            return components
        if meta.st_uid != 0 or os.readlink("var", dir_fd=root_fd) not in {"private/var", "/private/var"}:
            raise error_type("workspace path component cannot be opened safely")
        self._darwin_var_identity = _identity(meta)
        return ["private", *components]

    def validate(self, *, error_type: type[WorkspaceError]) -> None:
        if self.closed or not self.entries:
            raise error_type("workspace path chain is closed")
        try:
            root = self.entries[0]
            held_root = os.fstat(root.descriptor)
            named_root = os.stat(os.sep, follow_symlinks=False)
            if (
                not stat.S_ISDIR(held_root.st_mode)
                or not stat.S_ISDIR(named_root.st_mode)
                or _identity(held_root) != root.identity
                or _identity(named_root) != root.identity
            ):
                raise error_type("workspace root identity changed")
            if self._darwin_var_identity is not None:
                # A symlink target is immutable for a given link; reject a replaced alias.
                var = os.stat("var", dir_fd=root.descriptor, follow_symlinks=False)
                if (not stat.S_ISLNK(var.st_mode) or var.st_uid != 0
                        or _identity(var) != self._darwin_var_identity
                        or os.readlink("var", dir_fd=root.descriptor) not in {"private/var", "/private/var"}):
                    raise error_type("workspace system alias identity changed")
            for parent, child in zip(self.entries, self.entries[1:]):
                held = os.fstat(child.descriptor)
                named = os.stat(
                    child.name,
                    dir_fd=parent.descriptor,
                    follow_symlinks=False,
                )
                if (
                    not stat.S_ISDIR(held.st_mode)
                    or not stat.S_ISDIR(named.st_mode)
                    or _identity(held) != child.identity
                    or _identity(named) != child.identity
                ):
                    raise error_type("workspace path component identity changed")
        except WorkspaceError:
            raise
        except (OSError, NotImplementedError, TypeError) as exc:
            raise error_type("workspace path chain identity changed") from exc

    def close(self) -> None:
        if self.closed:
            return
        self.closed = True
        for entry in reversed(self.entries):
            try:
                os.close(entry.descriptor)
            except OSError:
                pass
        self.entries.clear()


def _open_posix_directory_chain(
    path: str,
    *,
    error_type: type[WorkspaceError],
) -> _PosixDirectoryChain:
    target = os.path.normpath(os.path.abspath(path))
    if not target.startswith(os.sep):
        raise error_type("workspace path must be absolute")
    root_fd = -1
    chain: _PosixDirectoryChain | None = None
    try:
        root_fd = os.open(os.sep, _directory_flags())
        root_metadata = os.fstat(root_fd)
        if not stat.S_ISDIR(root_metadata.st_mode):
            raise error_type("workspace root is unsafe")
        chain = _PosixDirectoryChain(
            [_PosixChainEntry(None, root_fd, _identity(root_metadata))]
        )
        root_fd = -1
        components = [part for part in target.split(os.sep) if part]
        for component in chain.directory_components(components, error_type):
            chain.append(component, error_type=error_type)
        chain.validate(error_type=error_type)
        return chain
    except WorkspaceError:
        if chain is not None:
            chain.close()
        raise
    except (OSError, NotImplementedError, TypeError) as exc:
        if chain is not None:
            chain.close()
        raise error_type("workspace path cannot be opened safely") from exc
    finally:
        if root_fd >= 0:
            try:
                os.close(root_fd)
            except OSError:
                pass


def _preflight_posix() -> None:
    required_constants = ("O_NOFOLLOW", "O_NONBLOCK", "O_DIRECTORY")
    if any(not getattr(os, name, 0) for name in required_constants):
        raise WorkspaceCapabilityError("safe POSIX output primitives are unavailable")
    dir_fd = getattr(os, "supports_dir_fd", ())
    fd_paths = getattr(os, "supports_fd", ())
    if not all(operation in dir_fd for operation in (os.mkdir, os.open, os.stat)):
        raise WorkspaceCapabilityError("safe POSIX output primitives are unavailable")
    if os.listdir not in fd_paths:
        raise WorkspaceCapabilityError("safe POSIX output primitives are unavailable")


def _preflight_windows() -> None:
    try:
        import msvcrt  # noqa: F401

        win_dll = getattr(__import__("ctypes"), "WinDLL", None)
        if win_dll is None:
            raise RuntimeError
        kernel32 = win_dll("kernel32", use_last_error=True)
        for name in (
            "CreateFileW",
            "GetFileInformationByHandle",
            "GetFileInformationByHandleEx",
            "CloseHandle",
        ):
            if getattr(kernel32, name, None) is None:
                raise RuntimeError
    except Exception as exc:
        raise WorkspaceCapabilityError(
            "safe Windows output primitives are unavailable"
        ) from exc


class _WindowsFileTime(ctypes.Structure):
    _fields_ = (("low", ctypes.c_uint32), ("high", ctypes.c_uint32))


class _WindowsHandleInformation(ctypes.Structure):
    _fields_ = (
        ("attributes", ctypes.c_uint32),
        ("creation_time", _WindowsFileTime),
        ("access_time", _WindowsFileTime),
        ("write_time", _WindowsFileTime),
        ("volume_serial", ctypes.c_uint32),
        ("size_high", ctypes.c_uint32),
        ("size_low", ctypes.c_uint32),
        ("links", ctypes.c_uint32),
        ("index_high", ctypes.c_uint32),
        ("index_low", ctypes.c_uint32),
    )


def _windows_kernel32():
    win_dll = getattr(ctypes, "WinDLL", None)
    if win_dll is None:
        raise WorkspaceCapabilityError("safe Windows output primitives are unavailable")
    return win_dll("kernel32", use_last_error=True)


def _windows_error(message: str) -> OSError:
    get_error = getattr(ctypes, "get_last_error", lambda: errno.EIO)
    number = get_error() or errno.EIO
    return OSError(number, message)


def _windows_handle_metadata(handle: int) -> dict[str, object]:
    kernel32 = _windows_kernel32()
    function = kernel32.GetFileInformationByHandle
    function.argtypes = [
        ctypes.c_void_p,
        ctypes.POINTER(_WindowsHandleInformation),
    ]
    function.restype = ctypes.c_int
    information = _WindowsHandleInformation()
    if not function(ctypes.c_void_p(handle), ctypes.byref(information)):
        raise _windows_error("Windows handle identity is unavailable")
    return {
        "identity": (
            information.volume_serial,
            (information.index_high << 32) | information.index_low,
        ),
        "directory": bool(information.attributes & 0x00000010),
        "reparse": bool(information.attributes & 0x00000400),
        "links": information.links,
        "size": (information.size_high << 32) | information.size_low,
    }


_WINDOWS_DIRECTORY_BUFFER_BYTES = 64 * 1024
_FILE_ID_BOTH_DIRECTORY_INFO = 10
_FILE_ID_BOTH_DIRECTORY_RESTART_INFO = 11
_ERROR_NO_MORE_FILES = 18
_FILE_ID_BOTH_NAME_LENGTH_OFFSET = 60
_FILE_ID_BOTH_NAME_OFFSET = 104


def _parse_windows_directory_buffer(payload: bytes) -> set[str]:
    """Parse one FILE_ID_BOTH_DIR_INFO buffer returned for a held handle."""
    names: set[str] = set()
    offset = 0
    while True:
        if offset + _FILE_ID_BOTH_NAME_OFFSET > len(payload):
            raise WorkspaceVerificationError(
                "Windows directory inventory is malformed"
            )
        next_offset = int.from_bytes(payload[offset : offset + 4], "little")
        name_length = int.from_bytes(
            payload[
                offset
                + _FILE_ID_BOTH_NAME_LENGTH_OFFSET : offset
                + _FILE_ID_BOTH_NAME_LENGTH_OFFSET
                + 4
            ],
            "little",
        )
        name_start = offset + _FILE_ID_BOTH_NAME_OFFSET
        name_end = name_start + name_length
        if next_offset == 0:
            record_end = len(payload)
        else:
            if (
                next_offset < _FILE_ID_BOTH_NAME_OFFSET
                or next_offset % 8
                or offset + next_offset > len(payload)
            ):
                raise WorkspaceVerificationError(
                    "Windows directory inventory is malformed"
                )
            record_end = offset + next_offset
        if name_length % 2 or name_end > record_end:
            raise WorkspaceVerificationError(
                "Windows directory inventory is malformed"
            )
        try:
            name = payload[name_start:name_end].decode("utf-16-le")
        except UnicodeDecodeError as exc:
            raise WorkspaceVerificationError(
                "Windows directory inventory is malformed"
            ) from exc
        if name and name not in {".", ".."}:
            names.add(name)
        if next_offset == 0:
            return names
        offset = record_end


def _windows_directory_names(handle: int) -> set[str]:
    """Enumerate names through an already-held Windows directory handle."""
    kernel32 = _windows_kernel32()
    function = kernel32.GetFileInformationByHandleEx
    function.argtypes = [
        ctypes.c_void_p,
        ctypes.c_int,
        ctypes.c_void_p,
        ctypes.c_uint32,
    ]
    function.restype = ctypes.c_int
    names: set[str] = set()
    information_class = _FILE_ID_BOTH_DIRECTORY_RESTART_INFO
    while True:
        buffer = ctypes.create_string_buffer(_WINDOWS_DIRECTORY_BUFFER_BYTES)
        set_error = getattr(ctypes, "set_last_error", None)
        if set_error is not None:
            set_error(0)
        succeeded = function(
            ctypes.c_void_p(handle),
            information_class,
            ctypes.byref(buffer),
            ctypes.sizeof(buffer),
        )
        if not succeeded:
            get_error = getattr(ctypes, "get_last_error", lambda: errno.EIO)
            error_number = get_error() or errno.EIO
            if error_number == _ERROR_NO_MORE_FILES:
                return names
            raise OSError(
                error_number, "Windows directory inventory is unavailable"
            )
        names.update(_parse_windows_directory_buffer(buffer.raw))
        information_class = _FILE_ID_BOTH_DIRECTORY_INFO


def _close_windows_handle(handle: object) -> None:
    if int(handle) < 0:
        return
    kernel32 = _windows_kernel32()
    function = kernel32.CloseHandle
    function.argtypes = [ctypes.c_void_p]
    function.restype = ctypes.c_int
    function(ctypes.c_void_p(int(handle)))


def _open_windows_path(
    path: str,
    *,
    create_new: bool,
    directory: bool,
) -> tuple[int, dict[str, object]]:
    """Open without FILE_SHARE_DELETE so owned names cannot be exchanged."""
    kernel32 = _windows_kernel32()
    function = kernel32.CreateFileW
    function.argtypes = [
        ctypes.c_wchar_p,
        ctypes.c_uint32,
        ctypes.c_uint32,
        ctypes.c_void_p,
        ctypes.c_uint32,
        ctypes.c_uint32,
        ctypes.c_void_p,
    ]
    function.restype = ctypes.c_void_p
    if create_new:
        desired_access = 0x80000000 | 0x40000000
    elif directory:
        desired_access = 0x00000001 | 0x00000080
    else:
        desired_access = 0x80000000
    share_without_delete = 0x00000001 | 0x00000002
    disposition = 1 if create_new else 3
    flags = 0x00200000
    if directory:
        flags |= 0x02000000
    else:
        flags |= 0x00000080
    raw = function(
        os.path.abspath(path),
        desired_access,
        share_without_delete,
        None,
        disposition,
        flags,
        None,
    )
    invalid = ctypes.c_void_p(-1).value
    if raw in {None, invalid}:
        error = _windows_error("Windows path cannot be opened safely")
        if create_new and error.errno in {80, 183}:
            raise WorkspaceExistsError("workspace artifact already exists") from error
        raise error
    handle = int(raw)
    try:
        metadata = _windows_handle_metadata(handle)
        if bool(metadata["directory"]) is not directory or metadata["reparse"]:
            raise OSError("unsafe Windows path type")
        return handle, metadata
    except BaseException:
        _close_windows_handle(handle)
        raise


def _windows_file_handle_to_fd(handle: int, *, writable: bool) -> int:
    try:
        import msvcrt

        return msvcrt.open_osfhandle(
            handle,
            (os.O_RDWR if writable else os.O_RDONLY)
            | getattr(os, "O_BINARY", 0),
        )
    except Exception:
        _close_windows_handle(handle)
        raise


def _open_windows_regular_fd(path: str, *, create_new: bool) -> tuple[int, tuple[int, int]]:
    handle, metadata = _open_windows_path(
        path, create_new=create_new, directory=False
    )
    if metadata["links"] != 1:
        _close_windows_handle(handle)
        raise WorkspaceVerificationError("workspace artifact is unsafe")
    descriptor = _windows_file_handle_to_fd(handle, writable=create_new)
    return descriptor, metadata["identity"]


def preflight_backend() -> str:
    """Validate the full backend before any output directory is created."""
    backend = _backend_kind()
    if backend == "posix":
        _preflight_posix()
    elif backend == "windows":
        _preflight_windows()
    else:
        raise WorkspaceCapabilityError("immutable workspace backend is unavailable")
    return backend


