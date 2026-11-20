"""Independent review of the catalogue upgrade gate (beta.4 RC3).

Each test here is a gap the review found by reading `catalogue_gate.py` and
`db.migrate`, written as a synthetic reproduction BEFORE the fix. Synthetic
installations only (`build_old_install`), no real database, no network.

* A write to the catalogue between the gate's decision and the first
  migration statement was not seen (the decision reads without the write
  lock; the migrations take it later).
* An upgrade that stopped before it changed anything (for example a 60 s
  `database is locked` while a collector wrote) left an unfinished record,
  and that record then authorised the upgrade as RESUMED although the
  catalogue had changed after its backup.
* An unreadable `catalogue-backups.json` was read as empty and the next
  refusal OVERWROTE it, erasing every registered backup and the audit trail.
"""

from __future__ import annotations

import sqlite3
from pathlib import Path

import pytest
from tests.integration.test_catalogue_gate import _files, _migrate_profile, _registry, _snapshot
from tests.integration.test_launch_upgrade_backup import (
    _schema,
    build_old_install,
    protect_catalogue,
)

from career_agent.storage import catalogue_gate
from career_agent.storage import db as db_module
from career_agent.storage.catalogue_gate import OVERRIDE_ENV, CatalogueUpgradeRefused

REPO_ROOT = Path(__file__).resolve().parents[2]


@pytest.fixture(autouse=True)
def _no_override(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.delenv(OVERRIDE_ENV, raising=False)


@pytest.fixture
def split(tmp_path: Path) -> Path:
    return build_old_install(tmp_path, "split")


def _another_process_writes_a_posting(shared: Path) -> None:
    """What a collector in another process does: one write to `job`, which
    advances the catalogue's population counter by trigger."""
    other = sqlite3.connect(shared)
    try:
        other.execute(
            "UPDATE job SET title = title || ' (edited)' WHERE id = (SELECT MIN(id) FROM job)"
        )
        other.commit()
    finally:
        other.close()


def test_a_write_between_the_decision_and_the_first_statement_is_refused(
    split: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    _, shared = _files(split)
    protect_catalogue(split)
    real = catalogue_gate.authorise

    def decided_then_written(conn, pending):  # noqa: ANN001, ANN202
        granted = real(conn, pending)
        _another_process_writes_a_posting(shared)
        return granted

    monkeypatch.setattr(catalogue_gate, "authorise", decided_then_written)
    with pytest.raises(CatalogueUpgradeRefused) as caught:
        _migrate_profile(split)
    assert caught.value.code == "STATE_CHANGED", str(caught.value)
    assert _schema(shared) == 61, "the catalogue was upgraded past a backup it no longer matches"


def test_an_upgrade_that_stopped_before_any_step_does_not_resume_over_new_writes(
    split: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    profile_db, shared = _files(split)
    protect_catalogue(split)
    real = db_module.split_statements

    def locked_on_0062(sql: str):  # noqa: ANN202
        if "idx_job_input_revision_cover" in sql:
            raise sqlite3.OperationalError("database is locked (test)")
        return real(sql)

    monkeypatch.setattr(db_module, "split_statements", locked_on_0062)
    with pytest.raises(db_module.MigrationError):
        _migrate_profile(split)
    monkeypatch.undo()
    assert _schema(shared) == 61 and _registry(split)["upgrades"][-1]["finished_at"] is None

    # The collector that held the lock writes; the backup is now stale.
    _another_process_writes_a_posting(shared)
    before = _snapshot(split)
    with pytest.raises(CatalogueUpgradeRefused) as caught:
        _migrate_profile(split)
    assert caught.value.code == "RESUME_STATE_CHANGED", str(caught.value)
    assert _snapshot(split) == before
    assert _schema(shared) == 61 and _schema(profile_db) == 61


def test_an_interrupted_upgrade_still_resumes_when_nothing_else_wrote(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """The fix must keep the author's resume: steps applied, nothing else."""
    root = build_old_install(tmp_path, "split", before=60)
    _, shared = _files(root)
    protect_catalogue(root)
    real = db_module.split_statements

    def fail_on_0062(sql: str):  # noqa: ANN202
        if "idx_job_input_revision_cover" in sql:
            raise sqlite3.OperationalError("disk I/O error (test)")
        return real(sql)

    monkeypatch.setattr(db_module, "split_statements", fail_on_0062)
    with pytest.raises(db_module.MigrationError):
        _migrate_profile(root)
    monkeypatch.undo()
    assert _schema(shared) == 61
    _migrate_profile(root)
    assert _schema(shared) == 63
    assert _registry(root)["upgrades"][-1]["resumed_at"]


def test_a_write_after_a_partial_upgrade_does_not_resume(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    root = build_old_install(tmp_path, "split", before=60)
    _, shared = _files(root)
    protect_catalogue(root)
    real = db_module.split_statements

    def fail_on_0062(sql: str):  # noqa: ANN202
        if "idx_job_input_revision_cover" in sql:
            raise sqlite3.OperationalError("disk I/O error (test)")
        return real(sql)

    monkeypatch.setattr(db_module, "split_statements", fail_on_0062)
    with pytest.raises(db_module.MigrationError):
        _migrate_profile(root)
    monkeypatch.undo()
    assert _schema(shared) == 61
    _another_process_writes_a_posting(shared)
    with pytest.raises(CatalogueUpgradeRefused) as caught:
        _migrate_profile(root)
    assert caught.value.code == "RESUME_STATE_CHANGED", str(caught.value)
    assert _schema(shared) == 61


def test_an_unreadable_registry_is_refused_and_never_overwritten(split: Path) -> None:
    protect_catalogue(split)
    registry = split / "data" / "shared" / "catalogue-backups.json"
    damaged = registry.read_text(encoding="utf-8")[:-40]  # a cut-off write
    registry.write_text(damaged, encoding="utf-8")
    before = _snapshot(split)
    with pytest.raises(CatalogueUpgradeRefused) as caught:
        _migrate_profile(split)
    assert caught.value.code == "REGISTRY_UNREADABLE", str(caught.value)
    assert _snapshot(split) == before
    assert registry.read_text(encoding="utf-8") == damaged, "the registry was overwritten"


def test_a_new_backup_keeps_an_unreadable_registry_aside(split: Path) -> None:
    registry = split / "data" / "shared" / "catalogue-backups.json"
    registry.parent.mkdir(parents=True, exist_ok=True)
    registry.write_text('{"backups": [', encoding="utf-8")
    protect_catalogue(split)
    kept = list(registry.parent.glob("catalogue-backups.json.unreadable-*"))
    assert len(kept) == 1 and kept[0].read_text(encoding="utf-8") == '{"backups": ['
    assert _registry(split)["backups"], "the new backup was not registered"
    _migrate_profile(split)


def test_the_desktop_shortcut_names_a_catalogue_refusal() -> None:
    """The shortcut (pythonw, no console) showed its generic "could not start,
    try again" for a refusal whose reason was only in a log it overwrites on
    the next start. Windows-only module, so this reads its source."""
    text = (REPO_ROOT / "scripts" / "desktop.py").read_text(encoding="utf-8")
    assert catalogue_gate.REFUSAL_MARKER in text
    assert "CATALOGUE_REFUSED" in text
    sentence = catalogue_gate._sentence(
        "NO_BACKUP", catalogue_gate.State(None, {}, None, 0), Path("c.db")
    )
    assert catalogue_gate.REFUSAL_MARKER in sentence


def test_the_override_does_not_write_over_an_unreadable_registry(
    split: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    registry = split / "data" / "shared" / "catalogue-backups.json"
    registry.parent.mkdir(parents=True, exist_ok=True)
    registry.write_text("not json", encoding="utf-8")
    monkeypatch.setenv(OVERRIDE_ENV, "from-61-to-63")
    before = _snapshot(split)
    with pytest.raises(CatalogueUpgradeRefused) as caught:
        _migrate_profile(split)
    assert caught.value.code == "REGISTRY_UNREADABLE"
    assert _snapshot(split) == before and registry.read_text(encoding="utf-8") == "not json"


def test_concurrent_registry_writes_never_share_a_temporary_file(tmp_path: Path) -> None:
    """RC3 wrote every registry through ONE `.tmp` name: two processes writing
    at once renamed each other's file away, and the loser failed."""
    import threading

    registry = tmp_path / "catalogue-backups.json"
    errors: list[BaseException] = []

    def write(n: int) -> None:
        try:
            for i in range(20):
                catalogue_gate._write_registry(
                    registry,
                    {"version": 1, "backups": [], "upgrades": [], "refusals": [{"n": n, "i": i}]},
                )
        except BaseException as exc:  # noqa: BLE001 - collected for the assertion
            errors.append(exc)

    threads = [threading.Thread(target=write, args=(n,)) for n in range(8)]
    for t in threads:
        t.start()
    for t in threads:
        t.join()
    assert errors == []
    assert catalogue_gate.read_registry(registry, strict=True)["version"] == 1
    assert list(tmp_path.glob("*.tmp")) == []


def test_a_new_backup_of_the_partly_upgraded_catalogue_lets_it_continue(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """The refusal above has a way forward that needs no override."""
    root = build_old_install(tmp_path, "split", before=60)
    _, shared = _files(root)
    protect_catalogue(root)
    real = db_module.split_statements

    def fail_on_0062(sql: str):  # noqa: ANN202
        if "idx_job_input_revision_cover" in sql:
            raise sqlite3.OperationalError("disk I/O error (test)")
        return real(sql)

    monkeypatch.setattr(db_module, "split_statements", fail_on_0062)
    with pytest.raises(db_module.MigrationError):
        _migrate_profile(root)
    monkeypatch.undo()
    _another_process_writes_a_posting(shared)
    with pytest.raises(CatalogueUpgradeRefused):
        _migrate_profile(root)
    protect_catalogue(root)  # the catalogue as it is now: schema 61, edited
    _migrate_profile(root)
    assert _schema(shared) == 63
    assert _registry(root)["upgrades"][-1]["how"] == "BACKUP"
