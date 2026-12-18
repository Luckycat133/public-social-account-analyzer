"""Exercise the installed Darwin /var spelling without relaxing the workspace tree walk."""
import json
import os
import sys
from pathlib import Path
from types import SimpleNamespace

import pytest

import _immutable_workspace_backends as backends
import _immutable_workspace_guards as guards
from analysis import normalize


@pytest.fixture
def darwin_root(tmp_path, monkeypatch):
    """Redirect only the simulated system root; component opens are genuine openat calls."""
    if os.name != "posix":
        pytest.skip("POSIX descriptor traversal")
    root = tmp_path / "system"
    (root / "private/var/folders/qa/T/work/source").mkdir(parents=True)
    (root / "var").symlink_to("private/var", target_is_directory=True)
    root_id = (root.stat().st_dev, root.stat().st_ino)

    class LocalOS:
        def __getattr__(self, name):
            return getattr(os, name)

        @property
        def supports_dir_fd(self):
            return os.supports_dir_fd | {self.open, self.stat}

        def open(self, path, *args, **kwargs):
            return os.open(root if path == "/" else path, *args, **kwargs)

        def stat(self, path, *args, **kwargs):
            st = os.stat(root if path == "/" else path, *args, **kwargs)
            fd = kwargs.get("dir_fd")
            if path == "var" and fd is not None:
                parent = os.fstat(fd)
                if (parent.st_dev, parent.st_ino) == root_id:
                    # Our disposable link models the root-owned OS alias.
                    return SimpleNamespace(st_mode=st.st_mode, st_dev=st.st_dev,
                                           st_ino=st.st_ino, st_uid=0)
            return st

    # Other platform uses of sys/os stay real; only the path-walker sees a Darwin root.
    monkeypatch.setattr(backends, "sys", SimpleNamespace(platform="darwin"))
    monkeypatch.setattr(backends, "os", LocalOS())
    original = backends._open_posix_directory_chain

    def virtual_chain(path, *, error_type):
        return original("/" + str(Path(path).relative_to(root)), error_type=error_type)

    monkeypatch.setattr(guards, "_open_posix_directory_chain", virtual_chain)
    return root


def test_normalize_accepts_system_var_path(darwin_root):
    work = darwin_root / "var/folders/qa/T/work"
    (work / "source/posts.jsonl").write_text(json.dumps({"platform": "bilibili", "post_id": "1",
                                                         "collection_status": "SUCCESS"}) + "\n", encoding="utf-8")
    assert normalize.main(["--input", str(work)]) == 0
    assert (darwin_root / "private/var/folders/qa/T/work/normalized-posts.csv").is_file()


def test_var_spelling_still_refuses_sealed_workspace(darwin_root, capsys):
    work = darwin_root / "var/folders/qa/T/work"
    (work / ".complete").write_text("", encoding="utf-8")
    assert normalize.main(["--input", str(work)]) == 2
    assert "sealed immutable workspace" in capsys.readouterr().err
    assert not (work / "normalized-posts.csv").exists()


def test_lower_alias_is_not_a_system_alias(darwin_root):
    (darwin_root / "private/var/view").symlink_to("folders", target_is_directory=True)
    with pytest.raises(backends.WorkspaceVerificationError):
        guards.reject_sealed_workspace(str(darwin_root / "var/view/qa/T/work"))


def test_other_top_level_var_target_is_not_accepted(darwin_root):
    alias = darwin_root / "var"
    alias.unlink()
    alias.symlink_to("private/./var", target_is_directory=True)
    with pytest.raises(backends.WorkspaceVerificationError):
        guards.reject_sealed_workspace(str(alias / "folders/qa/T/work"))


def test_held_alias_is_revalidated(darwin_root):
    chain = backends._open_posix_directory_chain("/var/folders", error_type=backends.WorkspaceVerificationError)
    try:
        # Normal administrative layout change invalidates a chain opened against the old alias.
        (darwin_root / "var").rename(darwin_root / "saved-var")
        (darwin_root / "var").symlink_to("private/var", target_is_directory=True)
        with pytest.raises(backends.WorkspaceIdentityError):
            chain.validate(error_type=backends.WorkspaceIdentityError)
    finally:
        chain.close()


def test_exception_is_darwin_only(darwin_root, monkeypatch):
    monkeypatch.setattr(backends, "sys", SimpleNamespace(platform="linux"))
    with pytest.raises(backends.WorkspaceVerificationError):
        guards.reject_sealed_workspace(str(darwin_root / "var/folders/qa/T/work"))


@pytest.mark.skipif(sys.platform != "darwin", reason="native macOS /var/folders path only")
def test_native_normalize_module_via_var():
    import subprocess
    import tempfile
    physical = Path(os.path.realpath(tempfile.gettempdir()))
    if Path("/private/var") not in physical.parents:
        pytest.skip("TMPDIR is not on the system /var temporary volume")
    with tempfile.TemporaryDirectory(dir=str(Path("/var") / physical.relative_to("/private/var"))) as dirname:
        work = Path(dirname)
        (work / "source").mkdir()
        (work / "source/posts.jsonl").write_text("", encoding="utf-8")
        result = subprocess.run([sys.executable, "-m", "analysis.normalize", "--input", str(work)],
                                cwd=Path(__file__).resolve().parents[1] / "skill/scripts",
                                capture_output=True, text=True)
        assert result.returncode == 0, result.stderr
        assert (work / "normalized-posts.csv").is_file()
