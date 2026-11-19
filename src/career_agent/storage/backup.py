"""A copy of everything that would hurt to lose, and nothing that would hurt to keep.

This is a local-first product with no server behind it. The corpus, the tracked
applications, the dates somebody applied and the search they spent an evening
tuning all live in two places on one machine, and nothing else has a copy.

Three rules, and the third is the one worth arguing about.

**The database is copied through SQLite, not through the filesystem.** Under
WAL a `.db` file on its own is not the database: recent commits live in
`-wal` until a checkpoint moves them. Copying the file while anything is
writing produces a backup missing the most recent work, which is exactly the
work somebody would want back. `sqlite3.Connection.backup` takes a consistent
snapshot of a live database and is the supported way to do this.

**No secret is ever copied.** `.env` is excluded by name and by rule: a backup
is a file people email to themselves, put on a USB stick, and forget about, and
a credential in one outlives every intention. The manifest says so in words, so
somebody restoring does not spend an hour wondering why the key is missing.

**Nothing is committed and nothing is uploaded.** The archive is written where
it is asked for and this module opens no socket.
"""

from __future__ import annotations

import json
import shutil
import sqlite3
import zipfile
from dataclasses import dataclass, field
from datetime import UTC, datetime
from pathlib import Path
from typing import Any

#: Filenames that must never enter a backup, whatever directory they sit in.
#:
#: Matched on the NAME, so a copy of `.env` in a subdirectory is caught too. A
#: prefix rule rather than a whitelist because the failure is asymmetric:
#: omitting a preference file is an inconvenience, and including a key is a
#: credential loose in somebody's Downloads folder.
NEVER_COPIED: frozenset[str] = frozenset({".env", ".env.local", ".env.production"})

#: Config files worth keeping. The private ones by definition -- they are the
#: only ones not already in git.
CONFIG_GLOBS: tuple[str, ...] = ("*.local.yaml", "*.local.yaml.backup")


@dataclass
class BackupResult:
    """What went in, so the caller can report it without reopening the archive."""

    path: Path
    database_bytes: int = 0
    config_files: list[str] = field(default_factory=list)
    skipped_secrets: list[str] = field(default_factory=list)
    jobs: int = 0
    applications: int = 0
    #: What the person put in herself, counted separately from what was
    #: collected. Losing 21,000 postings costs an afternoon of re-collection;
    #: losing the facts she confirmed about her own career costs an evening of
    #: reviewing a CV again, and there is nowhere to re-collect it FROM. A
    #: summary that reported only postings would let somebody check a backup,
    #: see a large number, and never notice the half that is irreplaceable.
    claims: int = 0
    pending_proposals: int = 0
    notes: int = 0
    #: The profile reads its postings from the shared catalogue, which this
    #: archive does not contain (`career-agent backup --catalogue --profile NAME` does).
    split: bool = False

    @property
    def total_bytes(self) -> int:
        return self.path.stat().st_size if self.path.exists() else 0


def _count(live: sqlite3.Connection, sql: str) -> int:
    """One count, or zero when the table is not there yet.

    A database migrated before 0019 has no `cv_proposal`, and a backup that
    raised on an older file would refuse exactly the person most in need of
    one.
    """
    try:
        row = live.execute(sql).fetchone()
    except sqlite3.OperationalError:
        return 0
    return int(row["n"]) if row is not None else 0


def _snapshot(source: Path, destination: Path) -> dict[str, int]:
    """A consistent copy of a live SQLite database, and what is in it.

    `Connection.backup` rather than `shutil.copy`: under WAL the `.db` file
    alone is missing whatever sits in the write-ahead log, and that is the most
    recent work rather than the oldest.

    The counts are taken from the LIVE database rather than the copy, which is
    the same data by construction and one fewer connection to open.
    """
    live = sqlite3.connect(f"file:{source}?mode=ro", uri=True)
    try:
        target = sqlite3.connect(destination)
        try:
            live.backup(target)
            target.commit()
        finally:
            target.close()
        live.row_factory = sqlite3.Row
        split = _count(live, "SELECT COUNT(*) AS n FROM catalogue_link") > 0
        return {
            "split": int(split),
            # A split profile holds no postings: they are in the catalogue.
            "jobs": 0 if split else _count(live, "SELECT COUNT(*) AS n FROM job"),
            "applications": _count(live, "SELECT COUNT(*) AS n FROM job_application"),
            "claims": _count(
                live,
                "SELECT COUNT(*) AS n FROM verified_claim"
                " WHERE superseded_by_id IS NULL AND verified = 1",
            ),
            "pending_proposals": _count(
                live, "SELECT COUNT(*) AS n FROM cv_proposal WHERE decision = 'PENDING'"
            ),
            "notes": _count(
                live,
                "SELECT COUNT(*) AS n FROM job_application"
                " WHERE notes IS NOT NULL AND TRIM(notes) <> ''",
            ),
        }
    finally:
        live.close()


def _manifest(
    result: BackupResult, database_name: str, profile: dict[str, str] | None = None
) -> str:
    """What this archive is, for whoever opens it in a year.

    Including what is deliberately ABSENT. A restore that fails because a key
    is missing, with nothing saying the key was never there, is an hour spent
    looking for a bug that does not exist.
    """
    return json.dumps(
        {
            "created_at": datetime.now(UTC).strftime("%Y-%m-%dT%H:%M:%SZ"),
            # ONE PERSON'S DATA. A backup holds one local profile: its
            # database and its private settings. It never mixes profiles.
            "scope": "one local profile",
            "profile": profile or {"id": None, "label": None},
            "database": database_name,
            "jobs": result.jobs,
            "applications": result.applications,
            # What she wrote, counted apart from what was collected. Postings
            # can be collected again; a confirmed career fact cannot.
            "confirmed_claims": result.claims,
            "cv_proposals_awaiting_review": result.pending_proposals,
            "application_notes": result.notes,
            "config_files": sorted(result.config_files),
            "not_included": {
                "other_profiles": "Each local profile is backed up on its own.",
                "resume_helper_files": (
                    "Files of the retired Resume helper stay in the profile's own "
                    "folder; they are not in this archive. Moving them into Resumes "
                    "makes its own verified backup first."
                ),
            },
            "contains_public_jobs": (
                "No. This profile reads job postings from the shared job catalogue "
                "(data/shared/catalogue.db), which is backed up on its own with "
                "`career-agent backup --catalogue --profile NAME`. This archive restores "
                "this person's data; the postings come back from a catalogue backup or the next "
                "collection."
                if result.split
                else "Yes: this profile has not been split into the shared catalogue, so "
                "its database also holds the job postings it collected. See "
                "docs/MULTI_PROFILE.md."
            ),
            "excluded": {
                "credentials": sorted(NEVER_COPIED),
                "why": (
                    "A backup gets emailed, copied to a stick and forgotten. A "
                    "credential inside one outlives every intention about it. "
                    "Re-create .env by hand after restoring; nothing else here "
                    "depends on it."
                ),
            },
            "restore": (
                "Unzip, put the .db back where your --db flag points, and copy "
                "the config files into config/. Then run `career-agent doctor`."
            ),
        },
        indent=2,
    )


def create_backup(
    *,
    db: Path,
    config_dir: Path,
    destination: Path,
    staging: Path,
    profile: dict[str, str] | None = None,
) -> BackupResult:
    """Write one archive holding the corpus and the private configuration.

    `staging` is a caller-supplied scratch directory, so this function creates
    no temporary state of its own and a test can see everything it did.
    """
    result = BackupResult(path=destination)
    staging.mkdir(parents=True, exist_ok=True)

    snapshot = staging / db.name
    counted = _snapshot(db, snapshot)
    result.jobs = counted["jobs"]
    result.applications = counted["applications"]
    result.claims = counted["claims"]
    result.pending_proposals = counted["pending_proposals"]
    result.notes = counted["notes"]
    result.split = bool(counted["split"])
    result.database_bytes = snapshot.stat().st_size

    copied: list[Path] = []
    for pattern in CONFIG_GLOBS:
        for source in sorted(config_dir.glob(pattern)):
            if source.name in NEVER_COPIED:
                result.skipped_secrets.append(source.name)
                continue
            target = staging / "config" / source.name
            target.parent.mkdir(parents=True, exist_ok=True)
            shutil.copy2(source, target)
            copied.append(target)
            result.config_files.append(source.name)

    # Belt and braces: whatever the globs above matched, a file named like a
    # credential does not enter the archive. The globs are `*.local.yaml`
    # today; a later edit that widens them must not be able to widen this.
    for stray in sorted(config_dir.iterdir()):
        if stray.name in NEVER_COPIED:
            result.skipped_secrets.append(stray.name)

    destination.parent.mkdir(parents=True, exist_ok=True)
    with zipfile.ZipFile(destination, "w", zipfile.ZIP_DEFLATED) as archive:
        archive.write(snapshot, snapshot.name)
        for target in copied:
            archive.write(target, f"config/{target.name}")
        archive.writestr("MANIFEST.json", _manifest(result, snapshot.name, profile))

    result.skipped_secrets = sorted(set(result.skipped_secrets))
    return result


def contents(archive_path: Path) -> list[str]:
    """Every name inside an archive. Used by the command to report, and by the
    tests to assert that a secret is not among them."""
    with zipfile.ZipFile(archive_path) as archive:
        return sorted(archive.namelist())


@dataclass
class CatalogueBackupResult:
    path: Path
    database_bytes: int = 0
    jobs: int = 0
    open_jobs: int = 0
    tables: list[str] = field(default_factory=list)
    #: The catalogue's own schema step (its `schema_migration` ledger), so a
    #: person updating can see the copy was made BEFORE the new version
    #: changed it: an older number than the new version's is the point.
    schema: int = 0
    #: True once the archive read back whole and the database inside passed
    #: `PRAGMA quick_check`. An archive that does not is removed, never kept.
    verified: bool = False
    #: The catalogue as the archive holds it (`catalogue_gate.State`), and the
    #: entry recorded for the upgrade gate once the archive was verified.
    state: Any = None
    registered: dict[str, Any] | None = None


class CatalogueBackupNotVerified(ValueError):
    """The catalogue archive was written and did not read back as sound."""


def _archive_reads_back(archive: Path, staged: Path) -> bool:
    """The archive reads back whole, and the snapshot it holds is a sound
    database: the same two checks the automatic profile copy makes
    (`auto_backup._verified`)."""
    try:
        with zipfile.ZipFile(archive) as opened:
            if opened.testzip() is not None:
                return False
        conn = sqlite3.connect(f"file:{staged}?mode=ro", uri=True)
        try:
            return conn.execute("PRAGMA quick_check").fetchone()[0] == "ok"
        finally:
            conn.close()
    except (OSError, zipfile.BadZipFile, sqlite3.Error):
        return False


def create_catalogue_backup(
    *, catalogue: Path, destination: Path, staging: Path, register: bool = True
) -> CatalogueBackupResult:
    """One archive holding the shared job catalogue and nothing else.

    The catalogue holds only public job data (storage/catalogue.py lists what
    that is), so this archive contains no profile's CV, evidence, preferences,
    scores or applications. Checked, not assumed: an archive whose database
    holds any private table is refused before it is written.
    """
    from career_agent.storage.catalogue import PRIVATE_TABLES

    result = CatalogueBackupResult(path=destination)
    staging.mkdir(parents=True, exist_ok=True)
    snapshot = staging / catalogue.name
    live = sqlite3.connect(f"file:{catalogue}?mode=ro", uri=True)
    try:
        target = sqlite3.connect(snapshot)
        try:
            live.backup(target)
            target.commit()
        finally:
            target.close()
        live.row_factory = sqlite3.Row
        result.tables = sorted(
            str(r[0])
            for r in live.execute(
                "SELECT name FROM sqlite_master WHERE type = 'table' AND name NOT LIKE 'sqlite_%'"
            )
        )
        if not any(t == "catalogue_identity" for t in result.tables):
            raise ValueError(f"{catalogue} is not a job catalogue")
        private = sorted(set(result.tables) & PRIVATE_TABLES)
        if private:
            raise ValueError(f"the catalogue holds private tables and was not archived: {private}")
        result.jobs = _count(live, "SELECT COUNT(*) AS n FROM job")
        result.open_jobs = _count(live, "SELECT COUNT(*) AS n FROM job WHERE closed_at IS NULL")
        if "schema_migration" in result.tables:
            result.schema = _count(
                live, "SELECT COALESCE(MAX(version), 0) AS n FROM schema_migration"
            )
    finally:
        live.close()
    from career_agent.storage import catalogue_gate

    # What the archive holds is read from the SNAPSHOT, the consistent copy,
    # never from the live file another process may be writing.
    held = sqlite3.connect(f"file:{snapshot}?mode=ro", uri=True)
    try:
        result.state = catalogue_gate.state_of(held)
    finally:
        held.close()
    result.database_bytes = snapshot.stat().st_size
    manifest = json.dumps(
        {
            "created_at": datetime.now(UTC).strftime("%Y-%m-%dT%H:%M:%SZ"),
            "scope": "the shared job catalogue of this installation",
            "database": snapshot.name,
            "jobs": result.jobs,
            "open_jobs": result.open_jobs,
            "schema": result.schema,
            # What the catalogue upgrade gate compares (storage/catalogue_gate.py).
            "catalogue_id": result.state.catalogue_id,
            "ledger": result.state.ledger,
            "population_revision": result.state.population_revision,
            "contains_profile_data": (
                "No. Public job data only: postings, descriptions, source payloads, "
                "employers, boards and the search index. No CV, evidence, preferences, "
                "Search Fit, saved jobs, notes or applications of any profile."
            ),
            "not_included": {
                "profiles": "Each local profile is backed up on its own (`career-agent backup`).",
                "credentials": sorted(NEVER_COPIED),
            },
            "restore": (
                "Unzip and put catalogue.db back at data/shared/catalogue.db while Career "
                "Agent is closed. A profile only opens the catalogue it was linked to."
            ),
        },
        indent=2,
    )
    destination.parent.mkdir(parents=True, exist_ok=True)
    with zipfile.ZipFile(destination, "w", zipfile.ZIP_DEFLATED) as archive:
        archive.write(snapshot, snapshot.name)
        archive.writestr("MANIFEST.json", manifest)
    # VERIFIED, OR NOT KEPT. The person updating is told to make this copy
    # before the new version changes the catalogue; a copy that cannot be read
    # back is the false comfort that instruction exists to prevent.
    if not _archive_reads_back(destination, snapshot):
        destination.unlink(missing_ok=True)
        raise CatalogueBackupNotVerified(
            f"the catalogue archive did not read back as sound and was removed: {destination}"
        )
    result.verified = True
    if register:
        # Only a VERIFIED archive is registered: the gate re-checks its size,
        # sha256 and manifest before it lets a catalogue upgrade run.
        result.registered = catalogue_gate.register_backup(catalogue, destination, result.state)
    return result
