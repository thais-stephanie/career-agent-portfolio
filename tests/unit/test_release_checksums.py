"""SHA256SUMS.txt is the same bytes on every system and `sha256sum -c` reads it."""

from __future__ import annotations

import hashlib
import importlib.util
from pathlib import Path

ROOT = Path(__file__).resolve().parents[2]


def _packager():
    spec = importlib.util.spec_from_file_location(
        "package_release", ROOT / "scripts" / "package_release.py"
    )
    assert spec is not None and spec.loader is not None
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


def test_checksums_are_lf_and_name_each_archive_with_its_hash(tmp_path: Path) -> None:
    archives = (
        tmp_path / "Career-Agent-v0.0.0-beta.0-Windows.zip",
        tmp_path / "Career-Agent-v0.0.0-beta.0-source.tar.gz",
    )
    for i, path in enumerate(archives):
        path.write_bytes(f"synthetic archive {i}\n".encode())
    hashes = _packager().write_checksums(tmp_path, archives)
    raw = (tmp_path / "SHA256SUMS.txt").read_bytes()
    assert b"\r" not in raw, "a CR makes sha256sum -c look for a file name ending in CR"
    assert raw.endswith(b"\n")
    lines = raw.decode("ascii").splitlines()
    assert len(lines) == 2
    for line, path in zip(lines, archives, strict=True):
        digest, name = line.split("  ")
        assert name == path.name
        assert digest == hashlib.sha256(path.read_bytes()).hexdigest() == hashes[path.name]
    expected = "".join(
        f"{hashlib.sha256(p.read_bytes()).hexdigest()}  {p.name}\n" for p in archives
    ).encode("ascii")
    assert raw == expected, "the same bytes Linux and macOS would write"
