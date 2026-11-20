"""No catalogue upgrade without a verified copy of the catalogue as it is now.

The shared job catalogue (`data/shared/catalogue.db`) is changed by
catalogue-scoped migrations and is never copied automatically: at the size it
reaches (about 10 GB on a large installation) an unasked copy would stall the
launcher for a quarter of an hour and fill the system's temporary folder.
So the copy is the person's act (`career-agent backup --catalogue`), and this
module makes it a REQUIREMENT the program checks, not advice in a document.

THE RULE. Before `migrate()` applies a migration that changes a catalogue that
already holds postings, it needs a catalogue backup that:

1. was registered by `career-agent backup --catalogue` in this catalogue's
   folder (`catalogue-backups.json`, beside `catalogue.db`), after the archive
   was read back and its database passed `PRAGMA quick_check`;
2. names THIS catalogue (`catalogue_identity.catalogue_id`);
3. holds this catalogue's ledger exactly (the same migrations, by version and
   name), so a copy from an older schema step cannot authorise a later one;
4. holds this catalogue's state (its postings count and the population
   counter every write to `job` advances), so a copy made before the
   catalogue changed again cannot authorise it either;
5. is still the file that was verified: present, the same size and the same
   sha256, and its own `MANIFEST.json` names the same catalogue and ledger.

Anything less is a refusal with a reason in words; nothing is written to any
database. The refusal is recorded in `catalogue-backups.json` too.

RESUMING. A catalogue upgrade authorised by a backup is recorded before its
first statement and marked finished after its last. If it stops in between
(a failure, a closed window), the next attempt may continue it on the same
authority, but only while the backup that authorised it still verifies, and
only while the catalogue holds that upgrade's own steps and nothing else:
its ledger, postings count and population counter must be exactly what the
upgrade's last completed step recorded (`last_state`).

UNDER THE WRITE LOCK. The decision is read without the write lock, and an
upgrade of a large catalogue can wait up to a minute for it. So every step
confirms, inside its own `BEGIN IMMEDIATE` transaction and before its first
statement, that the catalogue is still exactly what was decided (or what the
previous step left); a write by another process in between is a refusal and
the step is rolled back.

THE REGISTRY. A `catalogue-backups.json` that exists and cannot be read is a
refusal, and is never overwritten by one: reading it as empty would erase
every registered backup and the record of every upgrade. A new backup moves
an unreadable file aside (`.unreadable-<time>`) before it starts a new one.

EXEMPT, because there is nothing to lose: a catalogue with no ledger yet (a
fresh installation) and a catalogue with no postings. A one-file installation
(never split) has no shared catalogue; its postings live in the profile, which
the automatic profile copy covers on the launcher's path.

THE ONLY WAY PAST IT is the environment variable
`CAREER_AGENT_ALLOW_CATALOGUE_UPGRADE_WITHOUT_BACKUP=1`, read at the moment of
the upgrade. It is printed, and recorded as `OVERRIDDEN` with the time and the
schema steps. There is no configuration key and no default that does this.
"""

from __future__ import annotations

import contextlib
import hashlib
import json
import os
import sqlite3
import sys
import threading
import time
import zipfile
from collections.abc import Iterator
from dataclasses import dataclass
from datetime import UTC, datetime
from pathlib import Path
from typing import Any

from career_agent.storage.db import MigrationError

REGISTRY_FILE = "catalogue-backups.json"
OVERRIDE_ENV = "CAREER_AGENT_ALLOW_CATALOGUE_UPGRADE_WITHOUT_BACKUP"
#: How many refusals the registry keeps. They are a record for a person, not a log.
KEEP_REFUSALS = 20
#: The start of every refusal sentence. The desktop shortcut (no console)
#: looks for it in its log to say WHY it could not start.
REFUSAL_MARKER = "The shared job catalogue was NOT upgraded"
#: Beside the registry, never renamed or removed: the operating system lock on
#: it is what serialises every read-modify-write of the registry.
LOCK_SUFFIX = ".lock"
#: How long a writer waits for another process's turn. Under the lock nothing
#: slower than reading the registry, one archive manifest and a few rows of
#: the catalogue happens (archives are hashed BEFORE the lock is taken).
LOCK_TIMEOUT_SECONDS = 30.0


class RegistryError(Exception):
    """The record of catalogue backups cannot be used right now."""


class RegistryBusy(RegistryError):
    """Another process held the registry lock for longer than the timeout."""


class RegistryUnreadable(RegistryError):
    """`catalogue-backups.json` exists and could not be read as a registry.

    `damaged` is True when the file was read and its CONTENT is not a
    registry (cut-off JSON, wrong shape), and False when reading it failed
    (on Windows, for a moment, while another process renames over it)."""

    def __init__(self, message: str, *, damaged: bool) -> None:
        super().__init__(message)
        self.damaged = damaged


class CatalogueUpgradeRefused(MigrationError):
    """A catalogue migration was refused: no verified backup of the catalogue
    as it is now. `code` is stable (for tests and the registry); `str()` is
    the sentence a person reads."""

    def __init__(self, code: str, message: str) -> None:
        super().__init__(message)
        self.code = code


@dataclass(frozen=True)
class State:
    """What a backup must match: the catalogue as it is."""

    catalogue_id: str | None
    ledger: dict[str, str]
    population_revision: int | None
    jobs: int

    @property
    def schema(self) -> int:
        return max((int(v) for v in self.ledger), default=0)

    def as_dict(self) -> dict[str, Any]:
        return {
            "catalogue_id": self.catalogue_id,
            "schema": self.schema,
            "ledger": self.ledger,
            "population_revision": self.population_revision,
            "jobs": self.jobs,
        }


@dataclass
class Authorisation:
    """Why this catalogue upgrade may go ahead, as recorded."""

    how: str  # BACKUP, RESUMED, OVERRIDDEN, EMPTY
    record_id: str
    registry: Path
    #: What the catalogue must hold at the start of the next step
    #: (`_footprint`); None for an override, which checks nothing.
    expected: dict[str, Any] | None = None


def _has_table(conn: sqlite3.Connection, name: str) -> bool:
    return (
        conn.execute(
            "SELECT 1 FROM main.sqlite_master WHERE type = 'table' AND name = ?", (name,)
        ).fetchone()
        is not None
    )


def state_of(conn: sqlite3.Connection) -> State:
    """The catalogue's identity, ledger and write state, read only."""
    catalogue_id = None
    if _has_table(conn, "catalogue_identity"):
        row = conn.execute(
            "SELECT catalogue_id FROM main.catalogue_identity WHERE id = 'singleton'"
        ).fetchone()
        catalogue_id = str(row[0]) if row else None
    ledger: dict[str, str] = {}
    if _has_table(conn, "schema_migration"):
        ledger = {
            str(int(r[0])): str(r[1])
            for r in conn.execute("SELECT version, name FROM main.schema_migration")
        }
    population = None
    if _has_table(conn, "compute_revision"):
        row = conn.execute(
            "SELECT population_revision FROM main.compute_revision WHERE id = 'singleton'"
        ).fetchone()
        population = int(row[0]) if row else None
    jobs = 0
    if _has_table(conn, "job"):
        jobs = int(conn.execute("SELECT COUNT(*) FROM main.job").fetchone()[0])
    return State(catalogue_id, ledger, population, jobs)


def _footprint(state: State) -> dict[str, Any]:
    """The part of a state that a write by anyone else would move."""
    return {
        "ledger": dict(state.ledger),
        "jobs": state.jobs,
        "population_revision": state.population_revision,
    }


def registry_path(catalogue_file: Path) -> Path:
    return Path(catalogue_file).parent / REGISTRY_FILE


def _empty_registry() -> dict[str, Any]:
    return {"version": 1, "backups": [], "upgrades": [], "refusals": []}


def read_registry(path: Path, *, strict: bool = False) -> dict[str, Any]:
    """The registry. A MISSING file is an empty registry. A file that exists
    and cannot be read raises `RegistryUnreadable` when `strict`, and reads as
    empty otherwise (for display only: never write what that returns)."""
    try:
        text = path.read_text(encoding="utf-8")
    except FileNotFoundError:
        return _empty_registry()
    except OSError as exc:
        if strict:
            raise RegistryUnreadable(f"{path}: {exc}", damaged=False) from exc
        return _empty_registry()
    try:
        data = json.loads(text)
    except ValueError as exc:
        if strict:
            raise RegistryUnreadable(f"{path}: not valid JSON ({exc})", damaged=True) from exc
        return _empty_registry()
    if not isinstance(data, dict) or not all(
        isinstance(data.get(k, []), list)
        and all(isinstance(item, dict) for item in data.get(k, []))
        for k in ("backups", "upgrades", "refusals")
    ):
        if strict:
            raise RegistryUnreadable(f"{path}: not a catalogue backup registry", damaged=True)
        return _empty_registry()
    data.setdefault("backups", [])
    data.setdefault("upgrades", [])
    data.setdefault("refusals", [])
    return data


_HELD = threading.local()


def _os_lock(handle: Any) -> None:
    handle.seek(0)
    if sys.platform == "win32":
        import msvcrt

        msvcrt.locking(handle.fileno(), msvcrt.LK_NBLCK, 1)
    else:
        import fcntl

        fcntl.flock(handle.fileno(), fcntl.LOCK_EX | fcntl.LOCK_NB)


def _os_unlock(handle: Any) -> None:
    handle.seek(0)
    if sys.platform == "win32":
        import msvcrt

        msvcrt.locking(handle.fileno(), msvcrt.LK_UNLCK, 1)
    else:
        import fcntl

        fcntl.flock(handle.fileno(), fcntl.LOCK_UN)


@contextlib.contextmanager
def registry_lock(path: Path, timeout: float | None = None) -> Iterator[None]:
    """Hold the registry for one read-modify-write, against every other
    process and thread. Without it two writers that read the same registry
    each write back their own copy, and one of them silently erases the
    other's backup, upgrade, refusal or override record (measured on
    f113dcf: about 100 of 120 concurrent registrations lost, exit code 0).

    An operating system lock on a sidecar file (`catalogue-backups.json.lock`)
    that is never renamed: released by the OS if the process dies, so it
    never goes stale. Re-entrant within one thread. Waits up to
    `LOCK_TIMEOUT_SECONDS`, then raises `RegistryBusy`: a writer either gets
    its turn or fails in words, it never writes without it."""
    key = str(Path(path).absolute())
    held: set[str] = getattr(_HELD, "paths", None) or set()
    _HELD.paths = held
    if key in held:
        yield
        return
    lock_file = Path(path).with_name(Path(path).name + LOCK_SUFFIX)
    lock_file.parent.mkdir(parents=True, exist_ok=True)
    handle = lock_file.open("a+b")
    try:
        deadline = time.monotonic() + (LOCK_TIMEOUT_SECONDS if timeout is None else timeout)
        while True:
            try:
                _os_lock(handle)
                break
            except OSError as exc:
                if time.monotonic() >= deadline:
                    raise RegistryBusy(
                        f"{path}: another Career Agent program held the record of catalogue "
                        f"backups for more than {LOCK_TIMEOUT_SECONDS:g} s"
                    ) from exc
                time.sleep(0.02)
        held.add(key)
        try:
            yield
        finally:
            held.discard(key)
            with contextlib.suppress(OSError):
                _os_unlock(handle)
    finally:
        handle.close()


def _write_registry(path: Path, data: dict[str, Any]) -> None:
    """Write the whole registry atomically (callers hold `registry_lock`): a
    temporary file of this process's
    own (two writers never share one), flushed to disk, then renamed over.
    Windows refuses a rename onto a file another process has open for a
    moment, so the rename is retried briefly before it fails."""
    import time

    path.parent.mkdir(parents=True, exist_ok=True)
    temporary = path.with_name(f"{path.name}.{os.getpid()}.{os.urandom(4).hex()}.tmp")
    try:
        with temporary.open("w", encoding="utf-8") as handle:
            handle.write(json.dumps(data, indent=2, sort_keys=True))
            handle.flush()
            os.fsync(handle.fileno())
        for attempt in range(5):
            try:
                os.replace(temporary, path)
                break
            except PermissionError:
                if attempt == 4:
                    raise
                time.sleep(0.05 * (attempt + 1))
    finally:
        with contextlib.suppress(OSError):
            temporary.unlink()


def _set_aside(path: Path) -> Path:
    """Move a damaged registry out of the way without replacing an earlier
    one set aside (two in the same second must both survive)."""
    stamp = _now().replace(":", "")
    while True:
        aside = path.with_name(f"{path.name}.unreadable-{stamp}-{os.urandom(3).hex()}")
        if not aside.exists():
            path.rename(aside)
            return aside


def _now() -> str:
    return datetime.now(UTC).strftime("%Y-%m-%dT%H:%M:%SZ")


_SHA_CACHE: dict[tuple[str, int, int], str] = {}


def sha256_of(path: Path) -> str:
    """The file's sha256, remembered for as long as its size and mtime hold
    (the host checks before it copies the profile and `migrate()` again)."""
    stat = path.stat()
    key = (str(path.resolve()), stat.st_size, stat.st_mtime_ns)
    if key not in _SHA_CACHE:
        digest = hashlib.sha256()
        with path.open("rb") as handle:
            for block in iter(lambda: handle.read(1024 * 1024), b""):
                digest.update(block)
        _SHA_CACHE[key] = digest.hexdigest()
    return _SHA_CACHE[key]


def register_backup(catalogue_file: Path, archive: Path, snapshot_state: State) -> dict[str, Any]:
    """Record a catalogue backup that `create_catalogue_backup` has VERIFIED.

    Called only after the archive read back and its database passed
    `quick_check`; `snapshot_state` is read from that verified snapshot."""
    path = registry_path(catalogue_file)
    archive = Path(archive).resolve()
    digest = sha256_of(archive)  # before the lock: an archive can be large
    with registry_lock(path):
        return _register_locked(path, archive, digest, snapshot_state)


def _register_locked(
    path: Path, archive: Path, digest: str, snapshot_state: State
) -> dict[str, Any]:
    try:
        data = read_registry(path, strict=True)
    except RegistryUnreadable as exc:
        if not exc.damaged:
            # Could not be READ just now: it may be sound. Moving it aside
            # would split the record of an upgrade in progress in two.
            raise
        # Damaged: kept, never overwritten, under a name no later move reuses.
        _set_aside(path)
        data = _empty_registry()
    entry = {
        "archive": str(archive),
        "bytes": archive.stat().st_size,
        "sha256": digest,
        "created_at": _now(),
        "verified": True,
        **snapshot_state.as_dict(),
    }
    data["backups"] = [b for b in data["backups"] if b.get("archive") != entry["archive"]]
    data["backups"].append(entry)
    _write_registry(path, data)
    return entry


def _changing(pending: list[Any]) -> list[Any]:
    """The pending migrations that run SQL on a catalogue (`migrate()`'s own
    rule): catalogue-scoped, or unscoped from before scopes existed. A
    profile-scoped one only adds a ledger row here."""
    return [m for m in pending if m.scope in (None, "catalogue")]


def _archive_manifest(archive: Path) -> dict[str, Any] | None:
    try:
        with zipfile.ZipFile(archive) as opened:
            data = json.loads(opened.read("MANIFEST.json"))
            return data if isinstance(data, dict) else None
    except (OSError, KeyError, ValueError, zipfile.BadZipFile):
        return None


def _backup_problem(entry: dict[str, Any], now: State) -> str | None:
    """Why this registered backup cannot authorise the upgrade, or None."""
    archive = Path(str(entry.get("archive", "")))
    if not entry.get("verified"):
        return "NOT_VERIFIED"
    if not archive.is_file():
        return "ARCHIVE_MISSING"
    if archive.stat().st_size != entry.get("bytes") or sha256_of(archive) != entry.get("sha256"):
        return "ARCHIVE_CHANGED"
    inside = _archive_manifest(archive)
    if (
        inside is None
        or inside.get("catalogue_id") != now.catalogue_id
        or inside.get("ledger") != now.ledger
    ):
        return "MANIFEST_MISMATCH"
    return None


def _sentence(code: str, now: State, catalogue_file: Path, detail: str = "") -> str:
    how = (
        "Close Career Agent, then make one in its folder with "
        '`career-agent backup --catalogue --profile "<profile name>"` '
        "(on Windows `.\\.venv\\Scripts\\career-agent.exe backup --catalogue --profile "
        '"My profile"`) and start it again. The copy needs free disk space about the '
        "size of the catalogue in the system's temporary folder, plus the archive."
    )
    why = {
        "NO_BACKUP": "there is no verified backup of the shared job catalogue",
        "OTHER_CATALOGUE": "the registered backups are of another job catalogue",
        "SCHEMA_MISMATCH": (
            f"no verified backup holds the catalogue at its current step ({now.schema}); "
            "a backup from another step does not count"
        ),
        "STATE_CHANGED": (
            "the catalogue changed after its last verified backup (postings were "
            "written since), so that backup is not the catalogue as it is now"
        ),
        "ARCHIVE_MISSING": "the verified backup's archive is no longer where it was made",
        "ARCHIVE_CHANGED": (
            "the verified backup's archive changed after it was verified (its size or "
            "sha256 no longer match): it may be damaged"
        ),
        "MANIFEST_MISMATCH": (
            "the backup archive does not describe this catalogue at this step "
            "(its MANIFEST.json names another catalogue or another schema)"
        ),
        "NOT_VERIFIED": "the registered backup was never verified",
        "AUDIT_UNWRITABLE": "the upgrade could not be recorded before it started",
        "RESUME_STATE_CHANGED": (
            "an interrupted upgrade cannot continue on its backup, because the "
            "catalogue changed after it stopped (postings were written since); "
            "make a new backup of the catalogue as it is now"
        ),
        "REGISTRY_BUSY": (
            "another Career Agent program was using the record of catalogue backups "
            "(catalogue-backups.json) for too long; close the other Career Agent windows "
            "and commands and try again"
        ),
        "REGISTRY_UNREADABLE": (
            "the record of catalogue backups (catalogue-backups.json beside the "
            "catalogue) exists and could not be read, so no backup can be confirmed; "
            "it was left as it is. Making a new backup keeps it aside and starts a "
            "new record"
        ),
    }.get(code, code)
    return (
        f"{REFUSAL_MARKER} and nothing was changed: {why}"
        f"{(' (' + detail + ')') if detail else ''}. This version changes the catalogue "
        f"at {catalogue_file}, and Career Agent does not copy it on its own. {how}"
    )


def _refuse(
    registry: Path,
    code: str,
    now: State,
    catalogue_file: Path,
    detail: str = "",
) -> CatalogueUpgradeRefused:
    """The refusal, recorded under the registry lock. Never written over an
    unreadable registry; a refusal that cannot be recorded (the lock is busy,
    the disk is full) still refuses, and says on stderr that it was not
    recorded."""
    message = _sentence(code, now, catalogue_file, detail)
    entry = {"at": _now(), "code": code, "catalogue_id": now.catalogue_id, "schema": now.schema}
    try:
        with registry_lock(registry):
            data = read_registry(registry, strict=True)
            data["refusals"] = [*data["refusals"][-(KEEP_REFUSALS - 1) :], entry]
            _write_registry(registry, data)
    except RegistryUnreadable:
        pass  # left exactly as it is; the sentence already says so
    except (RegistryBusy, OSError) as exc:
        sys.stderr.write(
            f"NOTE: this refusal ({code}) could not be recorded in {registry}: {exc}\n"
        )
    return CatalogueUpgradeRefused(code, message)


def _catalogue_file(conn: sqlite3.Connection) -> Path | None:
    for row in conn.execute("PRAGMA database_list"):
        if str(row[1]) == "main" and row[2]:
            return Path(str(row[2]))
    return None


def _resumable(data: dict[str, Any], now: State, changing: list[Any]) -> dict[str, Any] | None:
    """An unfinished upgrade of this catalogue authorised by a backup that
    still verifies, whose own steps are all this catalogue holds beyond where
    it started, and after whose last completed step nothing else wrote."""
    record, _ = _resume_candidate(data, now, changing)
    return record


def _resume_candidate(
    data: dict[str, Any], now: State, changing: list[Any]
) -> tuple[dict[str, Any] | None, bool]:
    """(the record that may resume, whether one was REFUSED because the
    catalogue changed after the interrupted upgrade's last step)."""
    held = set(now.ledger)
    changed_since = False
    for record in reversed(data["upgrades"]):
        if (
            record.get("finished_at")
            or record.get("how") not in ("BACKUP", "RESUMED")
            or record.get("catalogue_id") != now.catalogue_id
        ):
            continue
        start = set(record.get("from_ledger", {}))
        planned = {str(v) for v in record.get("planned", [])}
        if not (start <= held <= start | planned):
            continue
        if not {str(m.version) for m in changing} <= planned:
            continue
        if record.get("last_state") != _footprint(now):
            # Written by someone else after the upgrade stopped (or the step
            # that stopped it could not be recorded): not the same authority.
            changed_since = True
            continue
        archive = Path(str(record.get("archive", "")))
        if archive.is_file() and sha256_of(archive) == record.get("archive_sha256"):
            return record, changed_since
    return None, changed_since


def decide(
    conn: sqlite3.Connection, pending: list[Any]
) -> tuple[str, dict[str, Any] | None, State, Path | None]:
    """What the gate would do, read only: (`ALLOW_*` or a refusal code, the
    backup or upgrade record behind it, the state, the catalogue file)."""
    now = state_of(conn)
    catalogue_file = _catalogue_file(conn)
    changing = _changing(pending)
    if not changing or not now.ledger:
        return "ALLOW_NOTHING_TO_PROTECT", None, now, catalogue_file
    if now.jobs == 0:
        return "ALLOW_EMPTY", None, now, catalogue_file
    if catalogue_file is None:
        return "NO_BACKUP", None, now, catalogue_file
    try:
        data = read_registry(registry_path(catalogue_file), strict=True)
    except RegistryUnreadable:
        return "REGISTRY_UNREADABLE", None, now, catalogue_file
    resumed, changed_since = _resume_candidate(data, now, changing)
    backups = data["backups"]
    if not backups:
        if resumed:
            return "ALLOW_RESUMED", resumed, now, catalogue_file
        return ("RESUME_STATE_CHANGED" if changed_since else "NO_BACKUP"), None, now, catalogue_file
    same_id = [b for b in backups if b.get("catalogue_id") == now.catalogue_id]
    same_ledger = [b for b in same_id if b.get("ledger") == now.ledger]
    same_state = [
        b
        for b in same_ledger
        if b.get("jobs") == now.jobs and b.get("population_revision") == now.population_revision
    ]
    problem = None
    for entry in reversed(same_state):
        problem = _backup_problem(entry, now)
        if problem is None:
            return "ALLOW_BACKUP", entry, now, catalogue_file
    if resumed:
        return "ALLOW_RESUMED", resumed, now, catalogue_file
    if changed_since:
        return "RESUME_STATE_CHANGED", None, now, catalogue_file
    if problem:
        return problem, None, now, catalogue_file
    if not same_id:
        return "OTHER_CATALOGUE", None, now, catalogue_file
    if not same_ledger:
        return "SCHEMA_MISMATCH", None, now, catalogue_file
    return "STATE_CHANGED", None, now, catalogue_file


def check(conn: sqlite3.Connection, pending: list[Any]) -> None:
    """Raise `CatalogueUpgradeRefused` when the upgrade would be refused.

    Writes no database. The override is honoured here as in `authorise`,
    so a caller that checks first (the profile host, before it copies the
    profile) and `migrate()` afterwards agree."""
    verdict, _, now, catalogue_file = decide(conn, pending)  # hashes, outside the lock
    if catalogue_file is None:
        if verdict.startswith("ALLOW") or os.environ.get(OVERRIDE_ENV) == "1":
            return
        raise CatalogueUpgradeRefused(verdict, _sentence(verdict, now, Path("catalogue.db")))
    if verdict in ("ALLOW_NOTHING_TO_PROTECT", "ALLOW_EMPTY"):
        return  # decided from the catalogue alone; the registry plays no part
    registry = registry_path(catalogue_file)
    try:
        with registry_lock(registry):
            verdict, _, now, _ = decide(conn, pending)
            if verdict.startswith("ALLOW") or (
                os.environ.get(OVERRIDE_ENV) == "1" and verdict != "REGISTRY_UNREADABLE"
            ):
                return
            raise _refuse(registry, verdict, now, catalogue_file)
    except RegistryBusy as exc:
        raise CatalogueUpgradeRefused(
            "REGISTRY_BUSY", _sentence("REGISTRY_BUSY", now, catalogue_file, str(exc))
        ) from exc


def _writable_registry(registry: Path) -> dict[str, Any] | None:
    """The registry to add to, or None when it exists and cannot be read
    (then nothing may be written over it)."""
    try:
        return read_registry(registry, strict=True)
    except RegistryUnreadable:
        return None


def authorise(conn: sqlite3.Connection, pending: list[Any]) -> Authorisation | None:
    """Called by `migrate()` on a catalogue connection, before its first
    statement. Returns None when there is nothing to protect; otherwise
    records the upgrade (or raises `CatalogueUpgradeRefused`).

    Decided twice: once outside the registry lock, which hashes any archive
    (slow, and remembered), then again under it, which is the decision that
    counts and is recorded in the same turn of the lock."""
    verdict, _, now, catalogue_file = decide(conn, pending)
    if verdict == "ALLOW_NOTHING_TO_PROTECT":
        return None
    registry = registry_path(catalogue_file) if catalogue_file else Path(REGISTRY_FILE)
    try:
        with registry_lock(registry):
            return _authorise_locked(conn, pending, registry)
    except RegistryBusy as exc:
        if verdict == "ALLOW_EMPTY":
            # Nothing to protect; the steps still confirm what was decided.
            return Authorisation("EMPTY", "", registry, _footprint(now))
        raise CatalogueUpgradeRefused(
            "REGISTRY_BUSY", _sentence("REGISTRY_BUSY", now, catalogue_file or registry, str(exc))
        ) from exc


def _authorise_locked(
    conn: sqlite3.Connection, pending: list[Any], registry: Path
) -> Authorisation | None:
    verdict, record, now, catalogue_file = decide(conn, pending)
    if verdict == "ALLOW_NOTHING_TO_PROTECT":
        return None
    footprint = _footprint(now)
    maybe = _writable_registry(registry)
    if maybe is None and verdict == "ALLOW_EMPTY":
        # Nothing to protect, so nothing to record (and an unreadable record
        # is never written over); a posting written before the first step
        # still stops it, because the step confirms what was decided.
        return Authorisation(how="EMPTY", record_id="", registry=registry, expected=footprint)
    if maybe is None:
        # Not even the override proceeds without a record it can write.
        raise _refuse(registry, "REGISTRY_UNREADABLE", now, catalogue_file or registry)
    data = maybe
    if verdict == "ALLOW_RESUMED" and record is not None:
        record_id = str(record["id"])
        for stored in data["upgrades"]:
            if stored.get("id") == record_id:
                stored["resumed_at"] = _now()
        how = "RESUMED"
    else:
        if not verdict.startswith("ALLOW"):
            if os.environ.get(OVERRIDE_ENV) != "1" or verdict == "REGISTRY_UNREADABLE":
                raise _refuse(registry, verdict, now, catalogue_file or registry)
            how = "OVERRIDDEN"
            sys.stderr.write(
                f"WARNING: {OVERRIDE_ENV}=1: the shared job catalogue is being upgraded "
                f"WITHOUT a verified backup (refusal it overrides: {verdict}). Recorded in "
                f"{registry}.\n"
            )
        else:
            how = "EMPTY" if verdict == "ALLOW_EMPTY" else "BACKUP"
        record_id = f"upgrade-{_now()}-{len(data['upgrades']) + 1}-{os.urandom(3).hex()}"
        changing = _changing(pending)
        data["upgrades"].append(
            {
                "id": record_id,
                "how": how,
                "overrides": None if how != "OVERRIDDEN" else verdict,
                "catalogue_id": now.catalogue_id,
                "from_schema": now.schema,
                "from_ledger": now.ledger,
                "from_state": footprint,
                "last_state": footprint,
                "planned": [m.version for m in pending],
                "changes": [m.version for m in changing],
                "archive": (record or {}).get("archive"),
                "archive_sha256": (record or {}).get("sha256"),
                "started_at": _now(),
                "finished_at": None,
            }
        )
    try:
        _write_registry(registry, data)
    except OSError as exc:
        # An upgrade that cannot be recorded cannot be resumed or audited.
        if how == "EMPTY":
            return Authorisation(how="EMPTY", record_id="", registry=registry, expected=footprint)
        raise CatalogueUpgradeRefused(
            "AUDIT_UNWRITABLE", _sentence("AUDIT_UNWRITABLE", now, registry, str(exc))
        ) from exc
    return Authorisation(
        how=how,
        record_id=record_id,
        registry=registry,
        expected=None if how == "OVERRIDDEN" else footprint,
    )


def confirm(conn: sqlite3.Connection, authorisation: Authorisation | None) -> None:
    """Inside a step's write transaction, before its first statement: the
    catalogue must still be what was decided (or what the previous step left).
    A write by another process in between raises, and the caller's
    transaction rolls back."""
    if authorisation is None or authorisation.expected is None:
        return
    now = state_of(conn)
    if _footprint(now) != authorisation.expected:
        catalogue_file = _catalogue_file(conn) or authorisation.registry
        raise _refuse(
            authorisation.registry,
            "STATE_CHANGED",
            now,
            catalogue_file,
            "another program wrote to it while the upgrade was starting",
        )


def stepped(conn: sqlite3.Connection, authorisation: Authorisation | None) -> None:
    """Inside a step's write transaction, after its ledger row: what the next
    step must find. Read under the lock, so nobody else's write is in it."""
    if authorisation is None or authorisation.expected is None:
        return
    authorisation.expected = _footprint(state_of(conn))


def _update_record(authorisation: Authorisation, **fields: Any) -> None:
    """Update this upgrade's own record under the registry lock. A failure
    (unreadable, busy, disk full) never rewrites the registry and only makes
    a later resume refuse; it is said on stderr."""
    if not authorisation.record_id:
        return  # an EMPTY upgrade that could not be recorded
    try:
        with registry_lock(authorisation.registry):
            data = read_registry(authorisation.registry, strict=True)
            found = False
            for record in data["upgrades"]:
                if record.get("id") == authorisation.record_id:
                    record.update(fields)
                    found = True
            if found:
                _write_registry(authorisation.registry, data)
    except (RegistryError, OSError) as exc:
        sys.stderr.write(
            f"NOTE: the catalogue upgrade record {authorisation.record_id} could not be "
            f"updated ({exc}); a later resume will ask for a new backup.\n"
        )


def record_step(authorisation: Authorisation | None) -> None:
    """After a step committed: remember what it left, so that a resume can
    tell the catalogue as this upgrade left it from a catalogue someone wrote
    to since. A failure to record only makes a later resume refuse."""
    if authorisation is None or authorisation.expected is None:
        return
    _update_record(authorisation, last_state=authorisation.expected)


def finish(authorisation: Authorisation | None) -> None:
    """Mark the recorded upgrade finished, after its last statement."""
    if authorisation is None:
        return
    # Finished is a convenience: an unfinished record only allows a resume.
    _update_record(authorisation, finished_at=_now())
