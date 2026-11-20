"""The override's single use survives an interrupted upgrade (final RC4 audit).

On 2d3dc53 an overridden upgrade that was interrupted and then continued left
its first record unfinished, so after the catalogue was restored to the step
the value names, the same value allowed a second upgrade without a backup.
Synthetic installations only (`build_old_install`), no real database.
"""

from __future__ import annotations

import shutil
import sqlite3
from pathlib import Path

import pytest
from tests.integration.test_catalogue_gate import _files, _migrate_profile
from tests.integration.test_launch_upgrade_backup import _schema, build_old_install

from career_agent.storage import catalogue_gate
from career_agent.storage.catalogue_gate import OVERRIDE_ENV, CatalogueUpgradeRefused


def _registry(root: Path) -> Path:
    return root / "data" / "shared" / "catalogue-backups.json"


def _restore(kept: Path, shared: Path) -> None:
    for suffix in ("-wal", "-shm"):
        Path(f"{shared}{suffix}").unlink(missing_ok=True)
    shutil.copyfile(kept, shared)


def test_single_use_after_an_interrupted_and_continued_override_60(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Shape of the author's own continuation test, then the restore."""
    from career_agent.storage import db as db_module

    root = build_old_install(tmp_path, "split", before=60)
    _, shared = _files(root)
    kept = tmp_path / "catalogue-at-60.db"
    shutil.copyfile(shared, kept)
    monkeypatch.setenv(OVERRIDE_ENV, "from-60-to-63")
    real = db_module.split_statements

    def fail_on_0062(sql: str):  # noqa: ANN202
        if "idx_job_input_revision_cover" in sql:
            raise sqlite3.OperationalError("disk I/O error (test)")
        return real(sql)

    monkeypatch.setattr(db_module, "split_statements", fail_on_0062)
    with pytest.raises(db_module.MigrationError):
        _migrate_profile(root)
    monkeypatch.setattr(db_module, "split_statements", real)
    _migrate_profile(root)  # continues, finishes
    assert _schema(shared) == 63
    ups = catalogue_gate.read_registry(_registry(root))["upgrades"]
    print("records:", [(u["from_schema"], bool(u["finished_at"])) for u in ups])

    _restore(kept, shared)  # back to 60, the variable left set (forgotten / setx)
    assert _schema(shared) == 60
    with pytest.raises(CatalogueUpgradeRefused) as caught:
        _migrate_profile(root)
    assert caught.value.override_problem == "ALREADY_USED"


def test_single_use_after_an_interrupted_and_continued_override_61(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """The owner's transition, from-61-to-63, stopped after 0062."""
    root = build_old_install(tmp_path, "split")
    _, shared = _files(root)
    assert _schema(shared) == 61
    kept = tmp_path / "catalogue-at-61.db"
    shutil.copyfile(shared, kept)
    monkeypatch.setenv(OVERRIDE_ENV, "from-61-to-63")

    calls = {"n": 0}
    real_confirm = catalogue_gate.confirm

    def confirm(conn, authorisation):  # noqa: ANN001, ANN202
        calls["n"] += 1
        if calls["n"] == 2:
            raise sqlite3.OperationalError("power cut (test)")
        return real_confirm(conn, authorisation)

    monkeypatch.setattr(catalogue_gate, "confirm", confirm)
    from career_agent.storage import db as db_module

    with pytest.raises(db_module.MigrationError):
        _migrate_profile(root)
    monkeypatch.setattr(catalogue_gate, "confirm", real_confirm)
    assert _schema(shared) == 62
    _migrate_profile(root)
    assert _schema(shared) == 63
    ups = catalogue_gate.read_registry(_registry(root))["upgrades"]
    print("records:", [(u["from_schema"], bool(u["finished_at"])) for u in ups])

    _restore(kept, shared)
    assert _schema(shared) == 61
    with pytest.raises(CatalogueUpgradeRefused) as caught:
        _migrate_profile(root)
    assert caught.value.override_problem == "ALREADY_USED"


def test_single_use_after_an_override_interrupted_inside_0062(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """The owner's transition, from-61-to-63, interrupted while 0062 builds
    its index (the long step on a large catalogue): rolled back to 61, then
    continued with the same value, then the catalogue restored to 61."""
    from career_agent.storage import db as db_module

    root = build_old_install(tmp_path, "split")
    _, shared = _files(root)
    kept = tmp_path / "catalogue-at-61.db"
    shutil.copyfile(shared, kept)
    monkeypatch.setenv(OVERRIDE_ENV, "from-61-to-63")
    real = db_module.split_statements

    def fail_on_0062(sql: str):  # noqa: ANN202
        if "idx_job_input_revision_cover" in sql:
            raise sqlite3.OperationalError("window closed (test)")
        return real(sql)

    monkeypatch.setattr(db_module, "split_statements", fail_on_0062)
    with pytest.raises(db_module.MigrationError):
        _migrate_profile(root)
    monkeypatch.setattr(db_module, "split_statements", real)
    assert _schema(shared) == 61
    _migrate_profile(root)
    assert _schema(shared) == 63
    ups = catalogue_gate.read_registry(_registry(root))["upgrades"]
    print("records:", [(u["from_schema"], bool(u["finished_at"])) for u in ups])

    _restore(kept, shared)
    with pytest.raises(CatalogueUpgradeRefused) as caught:
        _migrate_profile(root)
    assert caught.value.override_problem == "ALREADY_USED"


def test_uninterrupted_single_use_still_holds(
    split_root: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Control: without an interruption the author's guarantee holds."""
    _, shared = _files(split_root)
    kept = split_root.parent / "kept.db"
    shutil.copyfile(shared, kept)
    monkeypatch.setenv(OVERRIDE_ENV, "from-61-to-63")
    _migrate_profile(split_root)
    _restore(kept, shared)
    with pytest.raises(CatalogueUpgradeRefused) as caught:
        _migrate_profile(split_root)
    assert caught.value.override_problem == "ALREADY_USED"


@pytest.fixture
def split_root(tmp_path: Path) -> Path:
    return build_old_install(tmp_path, "split")
