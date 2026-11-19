"""The upgrade the launcher performs is backed up before it migrates.

Synthetic: an installation built in a temporary folder at schema 61 (without
0062 and 0063), opened through `scripts/launch.py` exactly as the Windows
shortcut opens it, with the server's bind replaced by a refusal so `main()`
returns after the profile was opened. No real database, no network.
"""

from __future__ import annotations

import importlib.util
import shutil
import sqlite3
import sys
from pathlib import Path

import pytest
from tests.support import committed_config_dir

from career_agent.config.search_config import load_search_config
from career_agent.runtime import RuntimeMode, stamp_identity
from career_agent.runtime.profiles import ensure_registry, load_registry
from career_agent.storage import auto_backup
from career_agent.storage.db import MIGRATIONS_DIR, applied_ledger, connect, migrate, transaction

REPO_ROOT = Path(__file__).resolve().parents[2]
DEMO_FILE = REPO_ROOT / "evaluation" / "demo" / "demo_postings.yaml"
BEFORE = 61


def _launch_module():
    spec = importlib.util.spec_from_file_location(
        "launch_under_test", REPO_ROOT / "scripts" / "launch.py"
    )
    module = importlib.util.module_from_spec(spec)
    assert spec.loader is not None
    spec.loader.exec_module(module)
    return module


def _schema(path: Path) -> int:
    conn = connect(path)
    try:
        return max(applied_ledger(conn))
    finally:
        conn.close()


@pytest.fixture(params=["single", "split"])
def old_install(tmp_path: Path, request: pytest.FixtureRequest) -> Path:
    return build_old_install(tmp_path, request.param)


def migrations_up_to(tmp_path: Path, last: int) -> Path:
    """A migrations folder holding this build's files up to `last`."""
    older = tmp_path / f"migrations-to-{last}"
    if not older.exists():
        older.mkdir(parents=True)
        for f in MIGRATIONS_DIR.glob("*.sql"):
            if int(f.name[:4]) <= last:
                shutil.copy2(f, older / f.name)
    return older


def build_old_install(tmp_path: Path, shape: str, before: int = BEFORE) -> Path:
    """A synthetic installation at schema `before`, as an older build left it:
    `single` (postings in the profile) or `split` (a shared catalogue)."""
    root = tmp_path / "install"
    older = migrations_up_to(tmp_path, before)
    config = root / "config"
    shutil.copytree(committed_config_dir(), config, ignore=shutil.ignore_patterns("*.local.*"))
    shutil.copyfile(config / "search.worked-example.yaml", config / "search.local.yaml")
    db = root / "data" / "personal.db"
    db.parent.mkdir(parents=True)
    conn = connect(db)
    try:
        migrate(conn, older if shape == "single" else MIGRATIONS_DIR)
        with transaction(conn):
            stamp_identity(conn, RuntimeMode.PERSONAL, "original")
        from career_agent.pipeline.demo_seed import seed_demo

        search, _ = load_search_config(config)
        seed_demo(conn, search, source=DEMO_FILE)
    finally:
        conn.close()
    if shape == "split":
        from career_agent.storage import catalogue_split

        profile, shared, _ = catalogue_split.build(db, tmp_path / "staging")
        catalogue_split.install(db, profile, shared)
        # 0062 and 0063 are one CREATE INDEX each: dropping the index and its
        # ledger row puts both files back at schema 61 exactly. 0061 adds one
        # table (workable presence) and nothing reads it here, so dropping it
        # with its row puts them back at 60.
        assert before >= 60, "the split fixture can only rewind to 60"
        for path in (db, root / "data" / "shared" / "catalogue.db"):
            raw = sqlite3.connect(path)
            if before < 63:
                raw.execute("DROP INDEX IF EXISTS idx_job_score_revision_cover")
            if before < 62:
                raw.execute("DROP INDEX IF EXISTS idx_job_input_revision_cover")
            if before < 61:
                for name in (
                    "workable_audit_sample",
                    "workable_shadow_event",
                    "workable_presence",
                    "workable_feed_read",
                ):
                    raw.execute(f"DROP TABLE IF EXISTS {name}")
            raw.execute("DELETE FROM schema_migration WHERE version > ?", (before,))
            raw.commit()
            raw.close()
    ensure_registry(root)
    return root


def protect_catalogue(root: Path) -> None:
    """The required catalogue backup (storage/catalogue_gate.py), made the way
    the update instructions make it, when the installation has a catalogue."""
    from career_agent.storage.backup import create_catalogue_backup

    shared = root / "data" / "shared" / "catalogue.db"
    if shared.exists():
        create_catalogue_backup(
            catalogue=shared,
            destination=root / "backups" / "career-agent-catalogue-test.zip",
            staging=root.parent / "catalogue-staging",
        )


def test_the_launcher_backs_a_profile_up_before_it_migrates_it(
    old_install: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    profile = load_registry(old_install).current
    db = old_install / profile.db
    assert _schema(db) == BEFORE

    protect_catalogue(old_install)
    launch = _launch_module()
    monkeypatch.setattr(launch, "ROOT", old_install)
    monkeypatch.chdir(old_install)

    def port_taken(api):  # noqa: ANN001, ANN202 - the launcher's own refusal path
        raise OSError("port in use (test)")

    monkeypatch.setattr("career_agent.web.server.build_server", port_taken)
    monkeypatch.setattr(sys, "argv", ["launch.py", "--no-open", "--port", "8999"])

    assert launch.main() == 2  # opened the profile, then refused to bind

    shown = auto_backup.listing(old_install / "data")
    assert shown["count"] == 1, "the launcher's upgrade was not backed up"
    entry = shown["entries"][0]
    assert entry["verified"] and entry["profile_id"] == profile.id
    assert entry["schema_before"] == BEFORE
    assert _schema(db) > BEFORE, "the profile was not upgraded after its copy"


def test_an_ordinary_launch_copies_nothing(
    old_install: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    protect_catalogue(old_install)
    launch = _launch_module()
    monkeypatch.setattr(launch, "ROOT", old_install)
    monkeypatch.chdir(old_install)
    monkeypatch.setattr(
        "career_agent.web.server.build_server",
        lambda api: (_ for _ in ()).throw(OSError("port in use (test)")),
    )
    monkeypatch.setattr(sys, "argv", ["launch.py", "--no-open", "--port", "8999"])
    assert launch.main() == 2
    assert launch.main() == 2  # second opening: nothing pending
    assert auto_backup.listing(old_install / "data")["count"] == 1


def test_a_launch_whose_copy_fails_changes_nothing(
    old_install: Path, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    """No verified copy, no upgrade: the launcher says it could not start and
    leaves the profile AND the shared catalogue at the schema they had."""
    profile = load_registry(old_install).current
    db = old_install / profile.db
    shared = old_install / "data" / "shared" / "catalogue.db"
    catalogue_before = _schema(shared) if shared.exists() else None
    protect_catalogue(old_install)

    launch = _launch_module()
    monkeypatch.setattr(launch, "ROOT", old_install)
    monkeypatch.chdir(old_install)
    monkeypatch.setattr(auto_backup, "_verified", lambda _archive, _staged: False)
    monkeypatch.setattr(
        "career_agent.web.server.build_server",
        lambda api: pytest.fail("the server must not start without a verified copy"),
    )
    monkeypatch.setattr(sys, "argv", ["launch.py", "--no-open", "--port", "8999"])

    assert launch.main() == 2
    assert "could not start" in capsys.readouterr().out
    assert _schema(db) == BEFORE, "the profile was upgraded without a verified copy"
    if catalogue_before is not None:
        assert _schema(shared) == catalogue_before, "the catalogue moved without the profile"
    assert auto_backup.listing(old_install / "data")["count"] == 0


def test_the_setup_check_leaves_a_local_profile_for_the_host(
    old_install: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """`launch.py --check` (`Start-Career-Agent.cmd -Check`) no longer upgrades a
    local profile on its own: the upgrade waits for the opening that copies
    it first."""
    profile = load_registry(old_install).current
    db = old_install / profile.db
    launch = _launch_module()
    monkeypatch.setattr(launch, "ROOT", old_install)
    monkeypatch.chdir(old_install)
    monkeypatch.setattr(sys, "argv", ["launch.py", "--check", "--no-open", "--port", "8999"])
    assert launch.main() == 0
    assert _schema(db) == BEFORE
    assert auto_backup.listing(old_install / "data")["count"] == 0
