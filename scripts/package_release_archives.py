"""Package standalone release archives and SHA-256 checksums for GitHub Releases."""

from __future__ import annotations

import argparse
import hashlib
import sys
import tarfile
import zipfile
from pathlib import Path

from scripts.build_platform_package import PLATFORMS

ROOT = Path(__file__).resolve().parents[1]


def _sha256(path: Path) -> str:
    digest = hashlib.sha256()
    with path.open("rb") as handle:
        for chunk in iter(lambda: handle.read(64 * 1024), b""):
            digest.update(chunk)
    return digest.hexdigest()


def _add_tar_file(archive: tarfile.TarFile, source: Path, arcname: str, *, mode: int) -> None:
    info = archive.gettarinfo(str(source), arcname=arcname)
    info.mode = mode
    info.uid = 0
    info.gid = 0
    info.uname = ""
    info.gname = ""
    with source.open("rb") as handle:
        archive.addfile(info, handle)


def package_archives(
    platforms_dir: Path,
    version: str,
    output_dir: Path,
    *,
    repo_root: Path = ROOT,
) -> list[Path]:
    """Build standalone platform archives and ``SHA256SUMS.txt`` in ``output_dir``."""

    tag = version if version.startswith("v") else f"v{version}"
    readme = repo_root / "README.md"
    license_file = repo_root / "LICENSE"
    for required in (readme, license_file):
        if not required.is_file():
            raise FileNotFoundError(f"Required release file not found: {required}")

    output_dir.mkdir(parents=True, exist_ok=True)
    archives: list[Path] = []

    for platform in sorted(PLATFORMS):
        binary_name = str(PLATFORMS[platform]["binary"])
        binary_path = platforms_dir / platform / binary_name
        if not binary_path.is_file():
            raise FileNotFoundError(f"Platform binary not found for {platform}: {binary_path}")

        prefix = f"manji-{tag}-{platform}"
        if platform == "win32-x64":
            archive_path = output_dir / f"{prefix}.zip"
            with zipfile.ZipFile(archive_path, "w", compression=zipfile.ZIP_DEFLATED) as archive:
                archive.write(binary_path, arcname=f"{prefix}/{binary_name}")
                archive.write(readme, arcname=f"{prefix}/README.md")
                archive.write(license_file, arcname=f"{prefix}/LICENSE")
        else:
            archive_path = output_dir / f"{prefix}.tar.gz"
            with tarfile.open(archive_path, "w:gz") as archive:
                _add_tar_file(archive, binary_path, f"{prefix}/{binary_name}", mode=0o755)
                _add_tar_file(archive, readme, f"{prefix}/README.md", mode=0o644)
                _add_tar_file(archive, license_file, f"{prefix}/LICENSE", mode=0o644)
        archives.append(archive_path)

    checksums_path = output_dir / "SHA256SUMS.txt"
    lines = [
        f"{_sha256(path)}  {path.name}\n" for path in sorted(archives, key=lambda item: item.name)
    ]
    checksums_path.write_text("".join(lines), encoding="utf-8")
    return sorted(archives, key=lambda item: item.name)


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--platforms-dir", required=True, type=Path)
    parser.add_argument("--version", required=True)
    parser.add_argument("--output", required=True, type=Path)
    args = parser.parse_args(argv)

    try:
        archives = package_archives(args.platforms_dir, args.version, args.output)
    except FileNotFoundError as error:
        print(str(error), file=sys.stderr)
        return 1

    for archive in archives:
        print(archive)
    print(args.output / "SHA256SUMS.txt")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
