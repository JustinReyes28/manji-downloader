"""Packaging tests: npm manifest shape, platform matrix, and version sync."""

from __future__ import annotations

import hashlib
import json
import tarfile
import zipfile
from pathlib import Path

import pytest
from scripts.build_platform_package import PLATFORMS, build_platform
from scripts.check_versions import check, check_optional_dependencies, python_version
from scripts.package_release_archives import package_archives

pytestmark = pytest.mark.unit

ROOT = Path(__file__).resolve().parents[3]


def root_package() -> dict[str, object]:
    return json.loads((ROOT / "package.json").read_text(encoding="utf-8"))


def test_root_package_ships_only_launcher_files() -> None:
    payload = root_package()
    assert payload["files"] == ["bin/manji.js", "README.md", "LICENSE"]
    assert "postinstall" not in payload.get("scripts", {})
    assert payload["bin"]["manji"] == "bin/manji.js"


def test_optional_dependencies_cover_every_platform() -> None:
    optional = root_package()["optionalDependencies"]
    assert isinstance(optional, dict)
    assert set(optional) == {f"manji-downloader-{name}" for name in PLATFORMS}


def test_versions_are_in_sync() -> None:
    assert check() == []


def _write_package(path: Path, optional: object, version: str = "0.1.1") -> Path:
    target = path / "package.json"
    target.write_text(
        json.dumps(
            {"name": "manji-downloader", "version": version, "optionalDependencies": optional}
        ),
        encoding="utf-8",
    )
    return target


def test_optional_dependencies_pins_are_checked(tmp_path: Path) -> None:
    pinned = {f"manji-downloader-{name}": "0.1.1" for name in PLATFORMS}
    manifest = _write_package(tmp_path, pinned)
    assert check_optional_dependencies(manifest, "0.1.1") == []


def test_stale_optional_dependency_pin_is_reported(tmp_path: Path) -> None:
    pinned = {f"manji-downloader-{name}": "0.1.1" for name in PLATFORMS}
    pinned["manji-downloader-linux-x64"] = "0.1.0"
    manifest = _write_package(tmp_path, pinned)
    problems = check_optional_dependencies(manifest, "0.1.1")
    assert len(problems) == 1
    assert "manji-downloader-linux-x64" in problems[0]
    assert "0.1.0" in problems[0]


def test_missing_platform_in_optional_dependencies_is_reported(tmp_path: Path) -> None:
    pinned = {f"manji-downloader-{name}": "0.1.1" for name in PLATFORMS}
    del pinned["manji-downloader-darwin-arm64"]
    manifest = _write_package(tmp_path, pinned)
    problems = check_optional_dependencies(manifest, "0.1.1")
    assert any("missing" in problem and "darwin-arm64" in problem for problem in problems)


def test_unknown_platform_in_optional_dependencies_is_reported(tmp_path: Path) -> None:
    pinned = {f"manji-downloader-{name}": "0.1.1" for name in PLATFORMS}
    pinned["manji-downloader-plan9-x64"] = "0.1.1"
    manifest = _write_package(tmp_path, pinned)
    problems = check_optional_dependencies(manifest, "0.1.1")
    assert any("unknown" in problem and "plan9" in problem for problem in problems)


def test_missing_optional_dependencies_mapping_is_reported(tmp_path: Path) -> None:
    target = tmp_path / "package.json"
    target.write_text(
        json.dumps({"name": "manji-downloader", "version": "0.1.1"}), encoding="utf-8"
    )
    problems = check_optional_dependencies(target, "0.1.1")
    assert problems and "no optionalDependencies" in problems[0]


def test_platform_matrix_matches_documented_targets() -> None:
    assert set(PLATFORMS) == {
        "win32-x64",
        "darwin-x64",
        "darwin-arm64",
        "linux-x64",
        "linux-arm64",
    }
    assert PLATFORMS["win32-x64"]["binary"] == "manji.exe"
    for name, spec in PLATFORMS.items():
        if name != "win32-x64":
            assert spec["binary"] == "manji"


def test_generated_platform_package_metadata(tmp_path: Path) -> None:
    binary = tmp_path / "manji.exe"
    binary.write_bytes(b"fake-binary")
    manifest_path = build_platform("win32-x64", binary, tmp_path / "npm", python_version())
    payload = json.loads(manifest_path.read_text(encoding="utf-8"))
    assert payload["name"] == "manji-downloader-win32-x64"
    assert payload["os"] == ["win32"]
    assert payload["cpu"] == ["x64"]
    assert payload["version"] == python_version()
    assert (manifest_path.parent / "manji.exe").read_bytes() == b"fake-binary"


def test_platform_package_rejects_unknown_name(tmp_path: Path) -> None:
    with pytest.raises(KeyError):
        build_platform("plan9-x64", tmp_path / "x", tmp_path, "0.1.0")


def test_package_archives_creates_archives_and_checksums(tmp_path: Path) -> None:
    platforms_dir = tmp_path / "platforms"
    for name, spec in PLATFORMS.items():
        platform_dir = platforms_dir / name
        platform_dir.mkdir(parents=True)
        (platform_dir / str(spec["binary"])).write_bytes(f"binary-{name}".encode())

    out_dir = tmp_path / "release"
    archives = package_archives(platforms_dir, "0.1.1", out_dir)
    assert len(archives) == 5

    checksum_file = out_dir / "SHA256SUMS.txt"
    assert checksum_file.is_file()
    checksum_lines = checksum_file.read_text(encoding="utf-8").splitlines()
    assert len(checksum_lines) == 5

    win_zip = out_dir / "manji-v0.1.1-win32-x64.zip"
    assert win_zip.is_file()
    with zipfile.ZipFile(win_zip) as zf:
        assert set(zf.namelist()) == {
            "manji-v0.1.1-win32-x64/manji.exe",
            "manji-v0.1.1-win32-x64/README.md",
            "manji-v0.1.1-win32-x64/LICENSE",
        }
        assert zf.read("manji-v0.1.1-win32-x64/manji.exe") == b"binary-win32-x64"

    for name in ("darwin-arm64", "darwin-x64", "linux-arm64", "linux-x64"):
        tar_path = out_dir / f"manji-v0.1.1-{name}.tar.gz"
        assert tar_path.is_file()
        with tarfile.open(tar_path, "r:gz") as tf:
            members = {member.name: member for member in tf.getmembers()}
            prefix = f"manji-v0.1.1-{name}"
            assert set(members) == {
                f"{prefix}/manji",
                f"{prefix}/README.md",
                f"{prefix}/LICENSE",
            }
            assert members[f"{prefix}/manji"].mode & 0o111 != 0
            assert (members[f"{prefix}/manji"].mode & 0o777) == 0o755

    for line in checksum_lines:
        digest_hex, filename = line.split("  ", 1)
        actual_hex = hashlib.sha256((out_dir / filename).read_bytes()).hexdigest()
        assert digest_hex == actual_hex


def test_package_archives_raises_for_missing_binary(tmp_path: Path) -> None:
    platforms_dir = tmp_path / "platforms"
    platforms_dir.mkdir()
    with pytest.raises(FileNotFoundError, match="Platform binary not found"):
        package_archives(platforms_dir, "v0.1.1", tmp_path / "release")
