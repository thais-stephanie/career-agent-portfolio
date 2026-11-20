"""Second independent review of the catalogue upgrade gate (beta.4 RC4).

Written against `f113dcf` (the RC3 review fixes), each test first as a
synthetic reproduction of a gap, then kept as the guard. Synthetic
installations only (`build_old_install`), no real database, no network.
"""

from __future__ import annotations

import json
import sqlite3
from pathlib import Path

import pytest
from tests.integration.test_catalogue_gate import _files, _migrate_profile, _snapshot
from tests.integration.test_launch_upgrade_backup import (
    _schema,
    build_old_install,
    protect_catalogue,
)

from career_agent.storage import catalogue_gate
from career_agent.storage.catalogue_gate import OVERRIDE_ENV, CatalogueUpgradeRefused


@pytest.fixture(autouse=True)
def _no_override(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.delenv(OVERRIDE_ENV, raising=False)


@pytest.fixture
def split(tmp_path: Path) -> Path:
    return build_old_install(tmp_path, "split")


def _registry_file(root: Path) -> Path:
    return root / "data" / "shared" / "catalogue-backups.json"


def _empty_the_catalogue(shared: Path, *, keep_one: bool = False) -> None:
    """Delete every posting (as the author's own test does). With `keep_one`,
    one posting is kept in a side table so a test can write it back later."""
    raw = sqlite3.connect(shared)
    raw.execute("PRAGMA foreign_keys = OFF")
    if keep_one:
        raw.execute("CREATE TABLE kept_posting AS SELECT * FROM job LIMIT 1")
    for (name,) in raw.execute(
        "SELECT name FROM sqlite_master WHERE type = 'table' AND name LIKE 'job%'"
        " AND name NOT LIKE '%fts%' AND sql NOT LIKE 'CREATE VIRTUAL%'"
    ).fetchall():
        raw.execute(f'DELETE FROM "{name}"')
    raw.commit()
    raw.close()


def _write_back_the_kept_posting(shared: Path) -> None:
    raw = sqlite3.connect(shared)
    raw.execute("PRAGMA foreign_keys = OFF")
    raw.execute("INSERT INTO job SELECT * FROM kept_posting")
    raw.commit()
    raw.close()


# -- R1/R2: an empty catalogue -------------------------------------------------


def test_an_empty_catalogue_that_gains_a_posting_before_the_first_step_is_refused(
    split: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """f113dcf: when the EMPTY record could not be written, `authorise`
    returned None, so no step confirmed anything under the write lock, and a
    posting written in between was upgraded with no backup at all."""
    _, shared = _files(split)
    _empty_the_catalogue(shared, keep_one=True)

    def cannot_write(path: Path, data: dict) -> None:
        raise OSError("disk full (test)")

    monkeypatch.setattr(catalogue_gate, "_write_registry", cannot_write)
    real = catalogue_gate.authorise

    def decided_then_written(conn, pending):  # noqa: ANN001, ANN202
        granted = real(conn, pending)
        _write_back_the_kept_posting(shared)
        return granted

    monkeypatch.setattr(catalogue_gate, "authorise", decided_then_written)
    with pytest.raises(CatalogueUpgradeRefused) as caught:
        _migrate_profile(split)
    assert caught.value.code == "STATE_CHANGED", str(caught.value)
    assert _schema(shared) == 61


def test_an_empty_catalogue_with_an_unreadable_registry_upgrades_and_keeps_it(
    split: Path,
) -> None:
    """f113dcf: `check` (the launcher, before the profile copy) allowed it and
    `migrate` refused it, so the two disagreed. Nothing to protect: it runs,
    and the damaged record is left exactly as it was."""
    _, shared = _files(split)
    _empty_the_catalogue(shared)
    registry = _registry_file(split)
    registry.parent.mkdir(parents=True, exist_ok=True)
    registry.write_text("{cut off", encoding="utf-8")
    _migrate_profile(split)
    assert _schema(shared) == 63
    assert registry.read_text(encoding="utf-8") == "{cut off"


# -- R3: a registry whose entries are not records ------------------------------


@pytest.mark.parametrize("bad", [{"backups": [1]}, {"upgrades": ["x"]}, {"refusals": [None]}])
def test_a_registry_whose_entries_are_not_records_is_unreadable_and_kept(
    split: Path, bad: dict
) -> None:
    """f113dcf: valid JSON with a non-object entry raised AttributeError (a
    traceback, not a refusal a person can read)."""
    protect_catalogue(split)
    registry = _registry_file(split)
    text = json.dumps({"version": 1, "backups": [], "upgrades": [], "refusals": [], **bad})
    registry.write_text(text, encoding="utf-8")
    before = _snapshot(split)
    with pytest.raises(CatalogueUpgradeRefused) as caught:
        _migrate_profile(split)
    assert caught.value.code == "REGISTRY_UNREADABLE", str(caught.value)
    assert _snapshot(split) == before and registry.read_text(encoding="utf-8") == text


# -- R4/R5: setting a damaged registry aside ----------------------------------


def test_two_damaged_registries_set_aside_in_the_same_second_both_survive(
    split: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """f113dcf named the copy by the second and `Path.replace` overwrote an
    earlier copy made in the same second: one damaged record was lost."""
    monkeypatch.setattr(catalogue_gate, "_now", lambda: "2026-11-20T05:00:00Z")
    registry = _registry_file(split)
    registry.parent.mkdir(parents=True, exist_ok=True)
    registry.write_text("first damaged", encoding="utf-8")
    protect_catalogue(split)
    registry.write_text("second damaged", encoding="utf-8")
    protect_catalogue(split)
    kept = sorted(p.read_text(encoding="utf-8") for p in registry.parent.glob("*.unreadable-*"))
    assert kept == ["first damaged", "second damaged"]


def test_a_registry_that_cannot_be_read_just_now_is_not_set_aside(
    split: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """A read that FAILS (Windows: another process renaming over the file) is
    not damage. f113dcf moved a sound registry aside and started an empty
    one, losing the record of an upgrade in progress."""
    protect_catalogue(split)
    registry = _registry_file(split)
    sound = registry.read_text(encoding="utf-8")
    real = Path.read_text

    def busy(self: Path, *args, **kwargs):  # noqa: ANN002, ANN003, ANN202
        if self.name == registry.name:
            raise PermissionError(13, "The process cannot access the file (test)")
        return real(self, *args, **kwargs)

    monkeypatch.setattr(Path, "read_text", busy)
    with pytest.raises(catalogue_gate.RegistryError):
        protect_catalogue(split)
    monkeypatch.undo()
    assert registry.read_text(encoding="utf-8") == sound
    assert list(registry.parent.glob("*.unreadable-*")) == []


# -- A2: one writer at a time, across processes --------------------------------

_REGISTER_IN_A_PROCESS = """
import sys, time
from pathlib import Path
from career_agent.storage import catalogue_gate as g
root, n, k = Path(sys.argv[1]), int(sys.argv[2]), int(sys.argv[3])
while not (root / "go").exists():
    time.sleep(0.005)
state = g.State("cat-1", {"61": "x"}, 1, 1)
for i in range(k):
    archive = root / f"a-{n}-{i}.zip"
    archive.write_bytes(f"{n}-{i}".encode())
    g.register_backup(root / "catalogue.db", archive, state)
    g._refuse(root / g.REGISTRY_FILE, "NO_BACKUP", state, root / "catalogue.db")
"""


def test_concurrent_processes_never_lose_a_registry_update(tmp_path: Path) -> None:
    """f113dcf: two processes that read the same registry each wrote back
    their own copy, and one silently erased the other's records (about 100
    of 120 registrations lost, every process exiting 0). Under the lock
    every one survives, backups and refusals alike."""
    import subprocess
    import sys

    processes, each = 6, 8
    (tmp_path / "catalogue.db").write_bytes(b"")
    running = [
        subprocess.Popen(
            [sys.executable, "-c", _REGISTER_IN_A_PROCESS, str(tmp_path), str(n), str(each)]
        )
        for n in range(processes)
    ]
    (tmp_path / "go").write_text("", encoding="utf-8")
    assert [p.wait(timeout=180) for p in running] == [0] * processes
    data = catalogue_gate.read_registry(tmp_path / catalogue_gate.REGISTRY_FILE, strict=True)
    assert len(data["backups"]) == processes * each
    assert len(data["refusals"]) == min(processes * each, catalogue_gate.KEEP_REFUSALS)
    assert list(tmp_path.glob("*.tmp")) == []
    assert (tmp_path / (catalogue_gate.REGISTRY_FILE + catalogue_gate.LOCK_SUFFIX)).exists()


def test_a_held_registry_lock_refuses_in_words_and_changes_nothing(
    split: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """A writer that cannot get its turn fails as a refusal a person can
    read; it never writes without the lock."""
    import threading

    protect_catalogue(split)
    registry = _registry_file(split)
    monkeypatch.setattr(catalogue_gate, "LOCK_TIMEOUT_SECONDS", 0.3)
    holding, release = threading.Event(), threading.Event()

    def another_writer() -> None:
        with catalogue_gate.registry_lock(registry):
            holding.set()
            release.wait(10)

    other = threading.Thread(target=another_writer)
    other.start()
    holding.wait(5)
    try:
        before = (_snapshot(split), registry.read_text(encoding="utf-8"))
        with pytest.raises(CatalogueUpgradeRefused) as caught:
            _migrate_profile(split)
        assert caught.value.code == "REGISTRY_BUSY", str(caught.value)
        assert catalogue_gate.REFUSAL_MARKER in str(caught.value)
        assert (_snapshot(split), registry.read_text(encoding="utf-8")) == before
    finally:
        release.set()
        other.join(10)
    _migrate_profile(split)  # its turn, once the other writer is done
    assert _schema(_files(split)[1]) == 63


def test_the_registry_lock_is_re_entrant_in_one_thread(tmp_path: Path) -> None:
    registry = tmp_path / catalogue_gate.REGISTRY_FILE
    with (
        catalogue_gate.registry_lock(registry, timeout=0.2),
        catalogue_gate.registry_lock(registry, timeout=0.2),
    ):
        catalogue_gate._write_registry(registry, catalogue_gate._empty_registry())
    assert catalogue_gate.read_registry(registry, strict=True)["backups"] == []


# -- A3: the override names the one upgrade it allows --------------------------


def _shared_migrate(shared: Path, directory: Path | None = None) -> None:
    from career_agent.storage.db import connect, migrate

    conn = connect(shared)
    try:
        migrate(conn) if directory is None else migrate(conn, directory)
    finally:
        conn.close()


def test_the_exact_transition_allows_this_upgrade_and_is_recorded(
    split: Path, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    monkeypatch.setenv(OVERRIDE_ENV, "from-61-to-63")
    _migrate_profile(split)
    assert _schema(_files(split)[1]) == 63
    err = capsys.readouterr().err
    assert "WITHOUT a verified backup" in err and "this one upgrade (from-61-to-63)" in err
    upgrade = catalogue_gate.read_registry(_registry_file(split))["upgrades"][-1]
    assert upgrade["how"] == "OVERRIDDEN" and upgrade["overrides"] == "NO_BACKUP"
    assert upgrade["override_value"] == "from-61-to-63" and upgrade["finished_at"]
    assert upgrade["override"]["used"] is True and upgrade["override"]["persistent"] is None


@pytest.mark.parametrize(
    ("value", "problem"),
    [
        ("from-60-to-63", "OTHER_UPGRADE"),  # another schema of origin
        ("from-61-to-62", "OTHER_UPGRADE"),  # another target
        ("1", "LEGACY_VALUE"),  # RC3's value
        ("yes", "MALFORMED"),
        ("from-61-to-63 ", "MALFORMED"),  # exact means exact
    ],
)
def test_any_other_value_is_refused_in_words_and_recorded(
    split: Path, monkeypatch: pytest.MonkeyPatch, value: str, problem: str
) -> None:
    monkeypatch.setenv(OVERRIDE_ENV, value)
    before = _snapshot(split)
    with pytest.raises(CatalogueUpgradeRefused) as caught:
        _migrate_profile(split)
    assert caught.value.code == "NO_BACKUP" and caught.value.override_problem == problem
    message = str(caught.value)
    assert catalogue_gate.REFUSAL_MARKER in message
    assert f"set to '{value}', which was not used" in message and "from-61-to-63" in message
    assert _snapshot(split) == before
    refusal = catalogue_gate.read_registry(_registry_file(split))["refusals"][-1]
    assert refusal["override"]["value"] == value and refusal["override"]["problem"] == problem
    assert refusal["override"]["honoured"] is False


def test_the_launchers_check_and_migrate_agree_on_the_override(
    split: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    from career_agent.storage.db import pending_migrations

    _, shared = _files(split)
    for value, allowed in (("1", False), ("from-60-to-63", False), ("from-61-to-63", True)):
        monkeypatch.setenv(OVERRIDE_ENV, value)
        conn = sqlite3.connect(f"file:{shared}?mode=ro", uri=True)
        conn.row_factory = sqlite3.Row  # as the profile host opens it
        try:
            if allowed:
                catalogue_gate.check(conn, pending_migrations(conn))
            else:
                with pytest.raises(CatalogueUpgradeRefused):
                    catalogue_gate.check(conn, pending_migrations(conn))
        finally:
            conn.close()


def test_a_value_that_already_allowed_an_upgrade_never_allows_another(
    split: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Single use: the catalogue is restored to the step the value names (a
    failed upgrade, rolled back by hand) and a FORGOTTEN variable must not
    let the second upgrade through without a backup."""
    import shutil

    _, shared = _files(split)
    kept = split.parent / "catalogue-at-61.db"
    shutil.copyfile(shared, kept)
    monkeypatch.setenv(OVERRIDE_ENV, "from-61-to-63")
    _shared_migrate(shared)
    assert _schema(shared) == 63
    for suffix in ("-wal", "-shm"):
        Path(f"{shared}{suffix}").unlink(missing_ok=True)
    shutil.copyfile(kept, shared)  # the restore
    assert _schema(shared) == 61
    with pytest.raises(CatalogueUpgradeRefused) as caught:
        _shared_migrate(shared)
    assert caught.value.override_problem == "ALREADY_USED", str(caught.value)
    assert _schema(shared) == 61


def test_an_interrupted_overridden_upgrade_continues_on_the_same_value(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """The value names the upgrade as it was started (from-60-to-63); after
    0061 applied and 0062 failed the catalogue is at 61, and the same value
    still continues THAT upgrade (and nothing else)."""
    from career_agent.storage import db as db_module

    root = build_old_install(tmp_path, "split", before=60)
    _, shared = _files(root)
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
    assert _schema(shared) == 61
    _migrate_profile(root)
    assert _schema(shared) == 63
    upgrades = catalogue_gate.read_registry(_registry_file(root))["upgrades"]
    assert [u["override_value"] for u in upgrades] == ["from-60-to-63", "from-60-to-63"]


def test_a_persistent_variable_is_named_and_recorded(
    split: Path, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    """Saved with `setx` the variable is read by every later start; it is
    still honoured for the one upgrade it names (it is how a shortcut user
    overrides at all), and said loudly, with how to remove it."""
    monkeypatch.setattr(catalogue_gate, "_persistent_override", lambda: "user")
    monkeypatch.setenv(OVERRIDE_ENV, "from-61-to-63")
    _migrate_profile(split)
    err = capsys.readouterr().err
    assert "SAVED in the Windows user environment" in err and "reg delete" in err
    upgrade = catalogue_gate.read_registry(_registry_file(split))["upgrades"][-1]
    assert upgrade["override"]["persistent"] == "user"


def test_a_persistent_variable_left_behind_does_not_allow_the_next_upgrade(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    """The failure mode RC3 documented: `setx ...=1` stayed on for every
    future upgrade. With the transition in the value, a saved value is inert
    the moment its upgrade is done."""
    from tests.integration.test_launch_upgrade_backup import migrations_up_to

    root = build_old_install(tmp_path, "split", before=60)
    _, shared = _files(root)
    monkeypatch.setattr(catalogue_gate, "_persistent_override", lambda: "user")
    monkeypatch.setenv(OVERRIDE_ENV, "from-60-to-61")
    _shared_migrate(shared, migrations_up_to(tmp_path / "older", 61))  # this build: 60 -> 61
    assert _schema(shared) == 61
    capsys.readouterr()
    with pytest.raises(CatalogueUpgradeRefused) as caught:  # the next build: 61 -> 63
        _migrate_profile(root)
    assert caught.value.override_problem == "OTHER_UPGRADE"
    assert "SAVED in the Windows user environment" in capsys.readouterr().err
    assert _schema(shared) == 61


def test_a_value_set_where_a_backup_already_allows_says_it_was_not_needed(
    split: Path, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    protect_catalogue(split)
    monkeypatch.setenv(OVERRIDE_ENV, "from-61-to-63")
    _migrate_profile(split)
    assert "set but was not needed" in capsys.readouterr().err
    upgrade = catalogue_gate.read_registry(_registry_file(split))["upgrades"][-1]
    assert upgrade["how"] == "BACKUP" and upgrade["override"]["used"] is False


def test_the_override_never_passes_an_unreadable_or_busy_registry(
    split: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    registry = _registry_file(split)
    registry.parent.mkdir(parents=True, exist_ok=True)
    registry.write_text("not json", encoding="utf-8")
    monkeypatch.setenv(OVERRIDE_ENV, "from-61-to-63")
    with pytest.raises(CatalogueUpgradeRefused) as caught:
        _migrate_profile(split)
    assert caught.value.code == "REGISTRY_UNREADABLE"
    assert registry.read_text(encoding="utf-8") == "not json"
