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
