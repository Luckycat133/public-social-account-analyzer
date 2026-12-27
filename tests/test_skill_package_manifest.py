"""Offline tests for the .skill archive layout — minimal-shippable guard.

Background: 0.9.2 retired `scripts/README.md` (redundant with SKILL.md) and
renamed `scripts/legacy/` (a misleading name) to `scripts/analysis/`. The
analysis engine is the runtime surface that `run_pipeline.py` and `collect.py`
import — it is required in the published archive. These tests assert:

  * `scripts/README.md` is gone from the source tree.
  * `scripts/analysis/` is present (the analysis engine is required).
  * None of the live entry points reach into `scripts/legacy/` (the old
    name) — they must import from `analysis.X`.
  * The `.skill` archive excludes repo-only paths
    (`evals/`, `tests/`, `docs/`, `tools/`, `workspace/`).
  * The archive size is bounded so future regressions get caught.
"""

from __future__ import annotations

import sys
import zipfile
from pathlib import Path

REPO_ROOT = Path(__file__).resolve().parent.parent
SKILL_ROOT = REPO_ROOT / "skill"


# Paths that MUST NOT appear in the source tree.
FORBIDDEN_SOURCE_PATHS = (
    SKILL_ROOT / "scripts" / "README.md",
    SKILL_ROOT / "scripts" / "legacy",
)


# Paths that MUST NOT appear inside the published .skill archive.
FORBIDDEN_ARCHIVE_FRAGMENTS = (
    "scripts/README.md",
    "scripts/legacy/",
    "evals/",
    "tests/",
    "docs/",
    "tools/",
    "workspace/",
)


def test_skill_root_no_longer_includes_readme() -> None:
    """`scripts/README.md` was removed in 0.9.2; SKILL.md is the entry point."""
    assert not (SKILL_ROOT / "scripts" / "README.md").exists()


def test_legacy_directory_removed() -> None:
    """`scripts/legacy/` was renamed to `scripts/analysis/` in 0.9.2."""
    legacy = SKILL_ROOT / "scripts" / "legacy"
    assert not legacy.exists(), (
        f"Found {legacy}; rename it to scripts/analysis/ instead."
    )


def test_analysis_engine_present() -> None:
    """`scripts/analysis/` is the analysis engine that runs from run_pipeline.py.

    These three files are imported by `run_pipeline.py` and `collect.py` at
    runtime via `from analysis.X import ...`. The directory name now
    reflects the actual responsibility: the analysis engine.
    """
    engine = SKILL_ROOT / "scripts" / "analysis"
    assert engine.is_dir(), f"Missing analysis engine: {engine}"
    assert (engine / "__init__.py").is_file(), f"Missing {engine}/__init__.py"
    for name in ("analyze.py", "normalize.py", "render_report.py"):
        assert (engine / name).is_file(), f"Missing {name} in {engine}"


def test_collect_entry_points_import_from_analysis_subpackage() -> None:
    """Live entry points must import from `analysis.X`, not from a flat
    top-level module that prevents the engine from being a proper package."""
    expected_imports = {
        SKILL_ROOT / "scripts" / "run_pipeline.py": [
            "from analysis.analyze import",
            "from analysis.normalize import",
            "from analysis.render_report import",
        ],
        SKILL_ROOT / "scripts" / "collect.py": [
            "from analysis.normalize import",
        ],
    }
    for path, needles in expected_imports.items():
        text = path.read_text(encoding="utf-8")
        for needle in needles:
            assert needle in text, (
                f"{path.relative_to(REPO_ROOT)} missing {needle!r}"
            )


def test_collect_entry_points_reject_legacy_path_imports() -> None:
    """No entry point should reach into `scripts/legacy/` (the old name)."""
    forbidden_substrings = (
        "scripts.legacy",
        "from legacy",
        "import legacy",
        "legacy.normalize",
        "legacy.analyze",
        "legacy.render_report",
    )
    entry_points = [
        SKILL_ROOT / "scripts" / "collect.py",
        SKILL_ROOT / "scripts" / "run_pipeline.py",
        SKILL_ROOT / "scripts" / "collect_bilibili_complete.py",
        SKILL_ROOT / "scripts" / "collect_douyin_complete.py",
        SKILL_ROOT / "scripts" / "collect_douyin_authorized.py",
        SKILL_ROOT / "scripts" / "import_index_snapshot.py",
    ]
    for path in entry_points:
        text = path.read_text(encoding="utf-8")
        for needle in forbidden_substrings:
            assert needle not in text, (
                f"{path.relative_to(REPO_ROOT)} still references {needle!r}"
            )


def test_packaged_archive_excludes_repo_only_paths(tmp_path) -> None:
    """Run the repository packager with no developer-local fixtures."""
    import subprocess

    packager = REPO_ROOT / "tools" / "package_skill.py"
    archive_path = tmp_path / "skill.skill"
    completed = subprocess.run(
        [sys.executable, str(packager), str(archive_path)],
        cwd=tmp_path, capture_output=True, text=True, check=False,
    )
    assert completed.returncode == 0, completed.stderr

    with zipfile.ZipFile(archive_path) as archive:
        names = archive.namelist()

    # Forbid repo-only fragments.
    for fragment in FORBIDDEN_ARCHIVE_FRAGMENTS:
        offenders = [name for name in names if fragment in name]
        assert not offenders, (
            f"Archive contains forbidden fragment {fragment!r}: {offenders}"
        )

    # 0.9.12 modularized archive: 70 baseline files + 11 cohesive helper
    # submodules extracted from collect.py (3), analyze.py (3),
    # render_report.py (3), and _douyin_browser_transport.py (2) = 81 files.
    assert 75 <= len(names) <= 110, (
        f"Archive has {len(names)} files; expected 75–110 after modular split"
    )

    # Spot-check that the entry-point files and decomposed submodules are present.
    required = (
        "skill/SKILL.md",
        "skill/VERSION",
        "skill/scripts/collect.py",
        "skill/scripts/_collect_cli.py",
        "skill/scripts/_collect_session.py",
        "skill/scripts/_collect_recovery.py",
        "skill/scripts/_collect_finalize.py",
        "skill/scripts/run_pipeline.py",
        "skill/scripts/analysis/__init__.py",
        "skill/scripts/analysis/analyze.py",
        "skill/scripts/analysis/_metrics.py",
        "skill/scripts/analysis/_cadence_coverage.py",
        "skill/scripts/analysis/_evidence_builders.py",
        "skill/scripts/analysis/render_report.py",
        "skill/scripts/analysis/_report_html.py",
        "skill/scripts/analysis/_report_patterns.py",
        "skill/scripts/analysis/_report_sections.py",
        "skill/scripts/analysis/_report_performance.py",
        "skill/scripts/collectors/__init__.py",
        "skill/scripts/collectors/_douyin_browser_transport.py",
        "skill/scripts/collectors/_douyin_cdp_client.py",
        "skill/scripts/collectors/_douyin_dom_extractors.py",
        "skill/assets/report-template.html",
    )
    for entry in required:
        assert entry in names, f"Archive missing required entry: {entry}"


def test_failed_build_preserves_destination_and_can_retry(tmp_path) -> None:
    import pytest
    from tools.package_skill import package_skill

    source = tmp_path / "source"
    source.mkdir()
    (source / "SKILL.md").write_text("# Fixture", encoding="utf-8")
    output = tmp_path / "fixture.skill"
    with pytest.raises(FileNotFoundError):
        package_skill(source, output)
    assert not output.exists()

    (source / "VERSION").write_text("0.1.0", encoding="utf-8")
    package_skill(source, output)
    with zipfile.ZipFile(output) as archive:
        assert archive.read("skill/VERSION") == b"0.1.0"
    (source / "VERSION").write_text("0.1.1", encoding="utf-8")
    with pytest.raises(FileExistsError):
        package_skill(source, output)
    with zipfile.ZipFile(output) as archive:
        assert archive.read("skill/VERSION") == b"0.1.0"


def test_distribution_directory_links_are_rejected(tmp_path) -> None:
    import pytest
    from tools.package_skill import package_skill

    root = tmp_path / "source"
    root.mkdir()
    (root / "SKILL.md").write_text("# Fixture", encoding="utf-8")
    (root / "VERSION").write_text("0.1.0", encoding="utf-8")
    assets = root / "assets"
    assets.mkdir()
    output = tmp_path / "fixture.skill"
    for link in (root / "scripts", assets / "alias"):
        link.symlink_to(assets, target_is_directory=True)
        with pytest.raises(ValueError, match="symbolic links"):
            package_skill(root, output)
        assert not output.exists()
        link.unlink()


def test_incomplete_installation_rejects_missing_metadata(tmp_path, monkeypatch) -> None:
    """An installation must carry its own metadata, never invent a fallback."""
    import pytest
    import skill_metadata

    monkeypatch.setattr(skill_metadata, "_SKILL_ROOT", tmp_path)
    for reader, filename in (
        (skill_metadata.skill_release, "VERSION"),
        (skill_metadata.skill_contract_sha256, "SKILL.md"),
    ):
        reader.cache_clear()
        try:
            with pytest.raises(FileNotFoundError, match=filename):
                reader()
        finally:
            reader.cache_clear()


def test_package_skill_exdev_fallback_cleans_partial_output(tmp_path, monkeypatch) -> None:
    import errno
    import os
    import shutil
    import pytest
    from tools.package_skill import package_skill

    root = tmp_path / "source"
    root.mkdir()
    (root / "SKILL.md").write_text("# Fixture", encoding="utf-8")
    (root / "VERSION").write_text("0.1.0", encoding="utf-8")
    output = tmp_path / "out.skill"

    def raise_exdev(src, dst):
        raise OSError(errno.EXDEV, "cross-device link")

    def failing_copyfile(src, dst):
        Path(dst).write_bytes(b"partial")
        raise OSError(errno.EIO, "short write")

    monkeypatch.setattr(os, "link", raise_exdev)
    monkeypatch.setattr(shutil, "copyfile", failing_copyfile)

    with pytest.raises(OSError):
        package_skill(root, output)
    assert not output.exists()
