"""Build the public skill from the explicit distribution roots, offline."""
import argparse
import errno
import os
from pathlib import Path
import shutil
from tempfile import TemporaryDirectory
import zipfile


def package_skill(root: Path, output: Path) -> None:
    files = [root / "SKILL.md", root / "VERSION"]
    if root.is_symlink() or any(path.is_symlink() for path in files):
        raise ValueError("skill archives do not accept symbolic links")
    for directory in ("agents", "assets", "references", "scripts"):
        source = root / directory
        if source.is_symlink():
            raise ValueError("skill archives do not accept symbolic links")
        for path in source.rglob("*"):
            parts = path.relative_to(root).parts
            if "__pycache__" in parts or any(part.startswith(".") for part in parts):
                continue
            if path.is_symlink():
                raise ValueError("skill archives do not accept symbolic links")
            if path.is_file() and path.suffix not in {".pyc", ".pyo"}:
                files.append(path)
    with TemporaryDirectory(dir=output.parent) as directory:
        candidate = Path(directory) / "package.skill"
        with zipfile.ZipFile(candidate, "x") as archive:
            for path in sorted(files):
                member = zipfile.ZipInfo("skill/" + path.relative_to(root).as_posix())
                member.external_attr = 0o100644 << 16
                member.compress_type = zipfile.ZIP_DEFLATED
                member.file_size = path.stat().st_size
                with path.open("rb") as source, archive.open(member, "w") as target:
                    shutil.copyfileobj(source, target)
        # Publish only the closed archive, preserving exclusive creation when possible.
        try:
            os.link(candidate, output)
        except (OSError, NotImplementedError) as exc:
            if getattr(exc, "errno", None) == errno.EXDEV:
                try:
                    shutil.copyfile(candidate, output)
                except OSError:
                    try:
                        output.unlink()
                    except OSError:
                        pass
                    raise
                os.chmod(output, 0o644)
            else:
                raise


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("output", type=Path)
    args = parser.parse_args()
    root = Path(__file__).resolve().parents[1] / "skill"
    # The project CLI builds an installable distribution, not a generic fixture.
    required = (
        "SKILL.md",
        "VERSION",
        "scripts/collect.py",
        "scripts/run_pipeline.py",
        "scripts/analysis/analyze.py",
        "scripts/analysis/normalize.py",
        "scripts/analysis/render_report.py",
        "assets/report-template.html",
    )
    missing = [path for path in required if not (root / path).is_file()]
    if missing:
        parser.error("missing required distribution files: " + ", ".join(missing))
    package_skill(root, args.output)
