"""No catalogue upgrade without a verified backup of the catalogue as it is now.

Synthetic installations only, built in a temporary folder at an older schema
(`build_old_install`), with a shared catalogue holding the demo postings. No
real database, no network. Every refusal is checked to leave BOTH files (the
profile and the catalogue) exactly as they were, by a digest of their whole
SQL dump, not only by their ledgers.
"""

from __future__ import annotations

import hashlib
import json
import os
import sqlite3
import subprocess
import sys
import zipfile
from pathlib import Path

import pytest
from tests.integration.test_launch_upgrade_backup import (
    _launch_module,
    _schema,
    build_old_install,
    migrations_up_to,
    protect_catalogue,
)

from career_agent.runtime.profiles import load_registry
from career_agent.storage import auto_backup, catalogue_gate
from career_agent.storage import db as db_module
from career_agent.storage.backup import CatalogueBackupNotVerified, create_catalogue_backup
from career_agent.storage.catalogue_gate import OVERRIDE_ENV, CatalogueUpgradeRefused
from career_agent.storage.db import connect, migrate

REPO_ROOT = Path(__file__).resolve().parents[2]


@pytest.fixture(autouse=True)
def _no_override(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.delenv(OVERRIDE_ENV, raising=False)


def _files(root: Path) -> tuple[Path, Path]:
    profile = load_registry(root).current
    return root / profile.db, root / "data" / "shared" / "catalogue.db"


def _digest(path: Path) -> str:
    """The whole database as SQL, hashed: any change to any row moves it."""
    raw = sqlite3.connect(f"file:{path}?mode=ro", uri=True)
    try:
        return hashlib.sha256("\n".join(raw.iterdump()).encode()).hexdigest()
    finally:
        raw.close()


def _snapshot(root: Path) -> tuple[str, str]:
    profile_db, shared = _files(root)
    return _digest(profile_db), _digest(shared)


def _registry(root: Path) -> dict:
    return catalogue_gate.read_registry(root / "data" / "shared" / "catalogue-backups.json")


def _migrate_profile(root: Path, directory: Path | None = None) -> list:
    profile_db, _ = _files(root)
    conn = connect(profile_db)
    try:
        return migrate(conn) if directory is None else migrate(conn, directory)
    finally:
        conn.close()


def _refused(root: Path, code: str) -> CatalogueUpgradeRefused:
    before = _snapshot(root)
    with pytest.raises(CatalogueUpgradeRefused) as caught:
        _migrate_profile(root)
    assert caught.value.code == code, str(caught.value)
    assert _snapshot(root) == before, "a refused upgrade changed a database"
    assert _registry(root)["refusals"][-1]["code"] == code
    return caught.value


@pytest.fixture
def split(tmp_path: Path) -> Path:
    return build_old_install(tmp_path, "split")


# -- the requirement ----------------------------------------------------------


def test_a_verified_backup_of_the_catalogue_as_it_is_allows_the_upgrade(split: Path) -> None:
    profile_db, shared = _files(split)
    protect_catalogue(split)
    applied = _migrate_profile(split)
    assert applied and _schema(shared) > 61 and _schema(profile_db) > 61
    upgrade = _registry(split)["upgrades"][-1]
    assert upgrade["how"] == "BACKUP" and upgrade["finished_at"]
    assert upgrade["from_schema"] == 61 and upgrade["archive_sha256"]


def test_without_a_backup_the_upgrade_is_refused_and_changes_nothing(split: Path) -> None:
    refusal = _refused(split, "NO_BACKUP")
    assert "NOT upgraded and nothing was changed" in str(refusal)
    assert "backup --catalogue" in str(refusal)


def test_a_damaged_archive_does_not_authorise(split: Path) -> None:
    protect_catalogue(split)
    archive = Path(_registry(split)["backups"][-1]["archive"])
    data = bytearray(archive.read_bytes())
    data[len(data) // 2] ^= 0xFF
    archive.write_bytes(bytes(data))
    _refused(split, "ARCHIVE_CHANGED")


def test_a_missing_archive_does_not_authorise(split: Path) -> None:
    protect_catalogue(split)
    Path(_registry(split)["backups"][-1]["archive"]).unlink()
    _refused(split, "ARCHIVE_MISSING")


def test_a_backup_of_another_catalogue_does_not_authorise(tmp_path: Path) -> None:
    other = build_old_install(tmp_path / "other", "split")
    protect_catalogue(other)
    mine = build_old_install(tmp_path / "mine", "split")
    # The other installation's registry, archive and all, copied over: it is
    # a real verified backup, of a catalogue with another identity.
    (mine / "data" / "shared" / "catalogue-backups.json").write_text(
        (other / "data" / "shared" / "catalogue-backups.json").read_text()
    )
    _refused(mine, "OTHER_CATALOGUE")


def test_an_archive_whose_manifest_names_another_catalogue_does_not_authorise(
    split: Path,
) -> None:
    protect_catalogue(split)
    entry = _registry(split)["backups"][-1]
    archive = Path(entry["archive"])
    with zipfile.ZipFile(archive) as opened:
        db_bytes = opened.read("catalogue.db")
        manifest = json.loads(opened.read("MANIFEST.json"))
    manifest["catalogue_id"] = "someone-else"
    with zipfile.ZipFile(archive, "w", zipfile.ZIP_DEFLATED) as rewritten:
        rewritten.writestr("catalogue.db", db_bytes)
        rewritten.writestr("MANIFEST.json", json.dumps(manifest))
    # Re-registered with the new size and sha256, so only the manifest differs.
    registry = _registry(split)
    registry["backups"][-1]["bytes"] = archive.stat().st_size
    registry["backups"][-1]["sha256"] = hashlib.sha256(archive.read_bytes()).hexdigest()
    (split / "data" / "shared" / "catalogue-backups.json").write_text(json.dumps(registry))
    _refused(split, "MANIFEST_MISMATCH")


def test_a_backup_from_another_schema_step_does_not_authorise(tmp_path: Path) -> None:
    root = build_old_install(tmp_path, "split", before=60)
    protect_catalogue(root)  # at 60
    _, shared = _files(root)
    # The catalogue then moved to 61 by another route (an override, recorded).
    os.environ[OVERRIDE_ENV] = "from-60-to-61"
    try:
        conn = connect(shared)
        try:
            migrate(conn, migrations_up_to(tmp_path, 61))
        finally:
            conn.close()
    finally:
        del os.environ[OVERRIDE_ENV]
    assert _schema(shared) == 61
    refusal = _refused(root, "SCHEMA_MISMATCH")
    assert "(61)" in str(refusal)


def test_a_backup_made_before_the_catalogue_changed_again_does_not_authorise(
    split: Path,
) -> None:
    protect_catalogue(split)
    _, shared = _files(split)
    raw = sqlite3.connect(shared)
    raw.execute(
        "UPDATE job SET title = title || ' (edited)' WHERE rowid = (SELECT MIN(rowid) FROM job)"
    )
    raw.commit()
    raw.close()
    _refused(split, "STATE_CHANGED")


def test_a_backup_that_fails_its_check_is_neither_kept_nor_registered(
    split: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    from career_agent.storage import backup

    monkeypatch.setattr(backup, "_archive_reads_back", lambda _a, _s: False)
    with pytest.raises(CatalogueBackupNotVerified):
        protect_catalogue(split)
    assert _registry(split)["backups"] == []
    monkeypatch.undo()
    _refused(split, "NO_BACKUP")


def test_a_profile_upgrade_with_no_catalogue_step_needs_no_catalogue_backup(
    tmp_path: Path,
) -> None:
    # At 62 every catalogue step is done; 0063 is profile-scoped.
    root = build_old_install(tmp_path, "split", before=62)
    profile_db, shared = _files(root)
    applied = _migrate_profile(root)
    assert [m.version for m in applied] == [63]
    assert _schema(profile_db) == 63 and _schema(shared) == 63
    assert _registry(root)["upgrades"] == [], "nothing to protect, nothing recorded"


def test_a_second_start_with_nothing_pending_asks_for_nothing(split: Path) -> None:
    protect_catalogue(split)
    _migrate_profile(split)
    Path(_registry(split)["backups"][-1]["archive"]).unlink()  # no longer needed
    before = _snapshot(split)
    assert _migrate_profile(split) == []
    assert _snapshot(split) == before


def test_an_interrupted_upgrade_resumes_on_the_backup_that_authorised_it(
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
    assert _schema(shared) == 61, "0061 applied, 0062 failed"
    record = _registry(root)["upgrades"][-1]
    assert record["how"] == "BACKUP" and record["finished_at"] is None

    # The backup (made at 60) no longer matches the catalogue, yet it is the
    # one that authorised this upgrade: the retry continues on it.
    _migrate_profile(root)
    assert _schema(shared) == 63
    record = _registry(root)["upgrades"][-1]
    assert record["finished_at"] and record.get("resumed_at")


def test_an_interrupted_upgrade_whose_backup_is_gone_is_refused(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    root = build_old_install(tmp_path, "split", before=60)
    protect_catalogue(root)
    real = db_module.split_statements
    monkeypatch.setattr(
        db_module,
        "split_statements",
        lambda sql: (
            (_ for _ in ()).throw(sqlite3.OperationalError("test"))
            if "idx_job_input_revision_cover" in sql
            else real(sql)
        ),
    )
    with pytest.raises(db_module.MigrationError):
        _migrate_profile(root)
    monkeypatch.undo()
    Path(_registry(root)["backups"][-1]["archive"]).unlink()
    _refused(root, "SCHEMA_MISMATCH")


def test_the_override_is_explicit_printed_and_recorded(
    split: Path, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    monkeypatch.setenv(OVERRIDE_ENV, "from-61-to-63")
    _migrate_profile(split)
    assert "WITHOUT a verified backup" in capsys.readouterr().err
    upgrade = _registry(split)["upgrades"][-1]
    assert upgrade["how"] == "OVERRIDDEN" and upgrade["overrides"] == "NO_BACKUP"


@pytest.mark.parametrize("value", ["0", "true", "yes", "", "1"])
def test_only_the_exact_override_value_counts(
    split: Path, monkeypatch: pytest.MonkeyPatch, value: str
) -> None:
    monkeypatch.setenv(OVERRIDE_ENV, value)
    _refused(split, "NO_BACKUP")


def test_a_catalogue_with_no_postings_needs_no_backup(split: Path) -> None:
    _, shared = _files(split)
    raw = sqlite3.connect(shared)
    raw.execute("PRAGMA foreign_keys = OFF")
    for (name,) in raw.execute(
        "SELECT name FROM sqlite_master WHERE type = 'table' AND name LIKE 'job%'"
        " AND name NOT LIKE '%fts%' AND sql NOT LIKE 'CREATE VIRTUAL%'"
    ).fetchall():
        raw.execute(f'DELETE FROM "{name}"')
    raw.commit()
    raw.close()
    _migrate_profile(split)
    assert _schema(shared) > 61
    assert _registry(split)["upgrades"][-1]["how"] == "EMPTY"


def test_a_fresh_installation_needs_no_backup(tmp_path: Path) -> None:
    from career_agent.storage.catalogue import create_empty

    path = tmp_path / "data" / "shared" / "catalogue.db"
    create_empty(path)
    assert _schema(path) >= 63
    assert not (path.parent / "catalogue-backups.json").exists()


# -- every path that migrates ------------------------------------------------


def _launch(root: Path, monkeypatch: pytest.MonkeyPatch, *argv: str) -> int:
    launch = _launch_module()
    monkeypatch.setattr(launch, "ROOT", root)
    monkeypatch.chdir(root)
    monkeypatch.setattr(
        "career_agent.web.server.build_server",
        lambda api: (_ for _ in ()).throw(OSError("port in use (test)")),
    )
    monkeypatch.setattr(sys, "argv", ["launch.py", "--no-open", "--port", "8999", *argv])
    return launch.main()


def test_the_launcher_refuses_without_a_catalogue_backup_and_copies_nothing(
    split: Path, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    before = _snapshot(split)
    assert _launch(split, monkeypatch) == 2
    out = capsys.readouterr().out
    assert "could not start" in out and "shared job catalogue was NOT upgraded" in out
    assert _snapshot(split) == before
    # Refused BEFORE the profile copy: no multi-gigabyte copy for nothing.
    assert auto_backup.listing(split / "data")["count"] == 0


def test_the_launcher_upgrades_once_the_catalogue_is_backed_up(
    split: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    profile_db, shared = _files(split)
    assert _launch(split, monkeypatch) == 2  # refused
    protect_catalogue(split)
    assert _launch(split, monkeypatch) == 2  # opened, then the port refusal
    assert _schema(profile_db) == 63 and _schema(shared) == 63
    assert auto_backup.listing(split / "data")["count"] == 1  # the profile, too


def test_the_launchers_check_changes_nothing(split: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    before = _snapshot(split)
    assert _launch(split, monkeypatch, "--check") == 0
    assert _snapshot(split) == before


def _cli(root: Path, *args: str) -> subprocess.CompletedProcess[str]:
    env = {k: v for k, v in os.environ.items() if k != OVERRIDE_ENV}
    return subprocess.run(
        [sys.executable, "-c", "from career_agent.cli import app; app()", *args],
        cwd=root,
        env=env,
        capture_output=True,
        text=True,
        timeout=300,
    )


@pytest.mark.parametrize("target", ["profile", "catalogue"])
def test_career_agent_migrate_is_refused_as_a_sentence(split: Path, target: str) -> None:
    profile_db, shared = _files(split)
    before = _snapshot(split)
    done = _cli(split, "migrate", "--db", str(profile_db if target == "profile" else shared))
    assert done.returncode == 3, done.stderr
    assert "NOT upgraded and nothing was changed" in done.stderr
    assert "Traceback" not in done.stderr
    assert _snapshot(split) == before


def test_career_agent_migrate_runs_after_the_backup_command(split: Path) -> None:
    profile_db, shared = _files(split)
    label = load_registry(split).current.label
    made = _cli(split, "backup", "--catalogue", "--profile", label)
    assert made.returncode == 0, made.stderr
    assert "registered" in made.stdout and "verified" in made.stdout
    done = _cli(split, "migrate", "--db", str(profile_db))
    assert done.returncode == 0, done.stderr
    assert _schema(profile_db) == 63 and _schema(shared) == 63


def test_a_command_that_migrates_before_it_works_is_refused_too(split: Path) -> None:
    profile_db, _ = _files(split)
    before = _snapshot(split)
    # `ingestion-report` migrates first, like `collect`, `rescore` and the rest
    # (`_open_personal`); it opens no socket.
    done = _cli(split, "ingestion-report", "--db", str(profile_db))
    assert done.returncode == 3, done.stderr
    assert _snapshot(split) == before


def test_every_migrate_call_goes_through_the_one_gated_function() -> None:
    """The gate lives in `storage.db.migrate`. No other code runs migration
    SQL: nothing outside it splits migration files into statements."""
    offenders = []
    for path in [*(REPO_ROOT / "src").rglob("*.py"), *(REPO_ROOT / "scripts").rglob("*.py")]:
        text = path.read_text(encoding="utf-8")
        if path.name == "db.py" and path.parent.name == "storage":
            continue
        if "split_statements(" in text or "discover_migrations(" in text:
            offenders.append(str(path.relative_to(REPO_ROOT)))
    assert offenders == [], offenders


def test_create_catalogue_backup_registers_what_the_snapshot_holds(split: Path) -> None:
    _, shared = _files(split)
    result = create_catalogue_backup(
        catalogue=shared, destination=split / "b.zip", staging=split.parent / "stage"
    )
    entry = result.registered
    assert entry is not None and entry["verified"] is True
    conn = sqlite3.connect(shared)
    try:
        now = catalogue_gate.state_of(conn)
    finally:
        conn.close()
    assert entry["catalogue_id"] == now.catalogue_id and entry["ledger"] == now.ledger
    assert entry["jobs"] == now.jobs > 0
