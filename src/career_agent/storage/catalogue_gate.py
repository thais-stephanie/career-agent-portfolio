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
`CAREER_AGENT_ALLOW_CATALOGUE_UPGRADE_WITHOUT_BACKUP`, read at the moment of
the upgrade, set to the ONE upgrade it allows: `from-<step>-to-<step>`, the
catalogue's schema step now and the step this build reaches (for example
`from-61-to-63`). Any other value, RC3's `1` included, is a refusal that says
which value was seen and why it did not count. A value that already allowed an
upgrade of this catalogue that finished never allows another (a catalogue
restored to that step and upgraded again needs a backup or a new decision),
so a variable left behind, or saved in the Windows environment with `setx`,
is inert once its upgrade is done. A saved variable is named on stderr and in
the record. Every use is printed and recorded as `OVERRIDDEN` with the value,
the time and the schema steps; a refusal records the value it did not honour.
There is no configuration key and no default that does this, and nothing gets
past an unreadable or busy registry, where it could not be recorded.

THE REGISTRY LOCK. Every read-modify-write of the registry holds an operating
system lock on `catalogue-backups.json.lock` (`registry_lock`), so two
processes never write back copies that erase each other's records.
"""

from __future__ import annotations

import contextlib
import hashlib
import json
import os
import re
import sqlite3
import sys
import threading
import time
import zipfile
from collections.abc import Iterator
from dataclasses import dataclass, field
from datetime import UTC, datetime
from pathlib import Path
from typing import Any

from career_agent.storage.db import MigrationError

REGISTRY_FILE = "catalogue-backups.json"
OVERRIDE_ENV = "CAREER_AGENT_ALLOW_CATALOGUE_UPGRADE_WITHOUT_BACKUP"
#: The only value the override takes: the ONE upgrade it allows, by the
#: catalogue's schema step before it and the step it reaches, for example
#: `from-61-to-63`. `1` (RC3) is no longer accepted.
OVERRIDE_FORM = re.compile(r"^from-(\d+)-to-(\d+)$")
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

    def __init__(self, code: str, message: str, override_problem: str | None = None) -> None:
        super().__init__(message)
        self.code = code
        #: Why an override that was set did not count (`Override.problem`).
        self.override_problem = override_problem


@dataclass(frozen=True)
class State:
    """What a backup must match: the catalogue as it is.

    WHAT IS COMPARED, AND WHY (A4 of the RC4 review). A backup stops
    authorising as soon as the catalogue holds something a restore of it
    would lose and that cannot be had back by collecting again:

    * `jobs` and `population_revision`: every insert, update and delete on
      `job` (trigger, 0035).
    * `input_revision`: `compute_revision.revision`, which the 0035 triggers
      advance on a new posting, a changed posting, a NEW ARCHIVED PAYLOAD
      (`job_provider_payload`), a new or refreshed SIGHTING
      (`job_discovery_source`) and an employer rename. A payload or sighting
      of a posting that has closed since cannot be fetched again. Same
      singleton row as the population counter: no extra page.
    * `marks`, high-water marks of append-only tables whose rows record
      something that happened once: `workable_feed_read` (each observed
      Workable feed version, the time series the closing decision needs
      seven days of), the ANSWERED rows of `workable_audit_sample` (the
      verified answers that decision counts), and `llm_call` and
      `fingerprint` (model calls, which cost quota or money to repeat).
      `MAX(rowid)` is one b-tree descent; the answered count reads a table
      of a few hundred sample rows.

    NOT compared, on purpose: boards, companies and discovery leads
    (`source_board`, `company`, `board_discovery_lead`: rebuilt from
    `companies.yaml`, `load-registry` and a re-walk), page availability
    (`job_availability`: checked again), run outcomes and walk order
    (`source_health`, `source_slice_state`), and everything derived from the
    postings (search index, features, dirty queue, `job_raw` by content
    hash): rebuilt by the next collection or rescore. Invalidating on those
    would make every `load-registry` cost a new 10 GB copy for nothing a
    restore could lose.
    """

    catalogue_id: str | None
    ledger: dict[str, str]
    population_revision: int | None
    jobs: int
    input_revision: int | None = None
    marks: dict[str, int] = field(default_factory=dict)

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
            "input_revision": self.input_revision,
            "marks": dict(self.marks),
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
    #: For an override: the version of the last step that changes the
    #: catalogue. Its transaction marks the value spent BEFORE it commits
    #: (`committing`), so no crash after that commit leaves it reusable.
    last_change: int | None = None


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
    population = revision = None
    if _has_table(conn, "compute_revision"):
        row = conn.execute(
            "SELECT population_revision, revision FROM main.compute_revision WHERE id = 'singleton'"
        ).fetchone()
        if row:
            population, revision = int(row[0]), int(row[1])
    jobs = 0
    if _has_table(conn, "job"):
        jobs = int(conn.execute("SELECT COUNT(*) FROM main.job").fetchone()[0])
    marks = {
        name: int(conn.execute(sql).fetchone()[0])
        for name, sql in _MARKS.items()
        if _has_table(conn, name)
    }
    return State(catalogue_id, ledger, population, jobs, revision, marks)


#: The append-only tables a backup must still hold (see `State`).
_MARKS: dict[str, str] = {
    "workable_feed_read": "SELECT COALESCE(MAX(rowid), 0) FROM main.workable_feed_read",
    "workable_audit_sample": (
        "SELECT COUNT(*) FROM main.workable_audit_sample WHERE answer IS NOT NULL"
    ),
    "llm_call": "SELECT COALESCE(MAX(rowid), 0) FROM main.llm_call",
    "fingerprint": "SELECT COALESCE(MAX(rowid), 0) FROM main.fingerprint",
}


def _same_state(entry: dict[str, Any], now: State) -> bool:
    """A registered backup holds the catalogue exactly as it is now."""
    return (
        entry.get("jobs") == now.jobs
        and entry.get("population_revision") == now.population_revision
        and entry.get("input_revision") == now.input_revision
        and entry.get("marks") == now.marks
    )


def _footprint(state: State) -> dict[str, Any]:
    """The part of a state that a write by anyone else would move."""
    return {
        "ledger": dict(state.ledger),
        "jobs": state.jobs,
        "population_revision": state.population_revision,
        "input_revision": state.input_revision,
        "marks": dict(state.marks),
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
            "the catalogue changed after its last verified backup (postings, their "
            "archived source data or their sightings, Workable observations or model "
            "calls were written since, or the backup was registered by an earlier "
            "build that did not record all of these), so that backup is not the "
            "catalogue as it is now"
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
            "catalogue changed after it stopped (something was written since); "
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
    override: Override | None = None,
) -> CatalogueUpgradeRefused:
    """The refusal, recorded under the registry lock. Never written over an
    unreadable registry; a refusal that cannot be recorded (the lock is busy,
    the disk is full) still refuses, and says on stderr that it was not
    recorded."""
    clause = override.explain() if override is not None else ""
    if clause:
        detail = f"{detail}; {clause}" if detail else clause
    message = _sentence(code, now, catalogue_file, detail)
    entry: dict[str, Any] = {
        "at": _now(),
        "code": code,
        "catalogue_id": now.catalogue_id,
        "schema": now.schema,
    }
    if override is not None and override.value is not None:
        entry["override"] = override.audit()
        sys.stderr.write(_persistent_note(override))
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
    return CatalogueUpgradeRefused(
        code, message, override.problem if override is not None else None
    )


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


@dataclass(frozen=True)
class Override:
    """What the override variable says about THIS upgrade."""

    value: str | None  # as set; None when not set (or set to nothing)
    expected: str  # the value that would allow this upgrade, e.g. from-61-to-63
    honoured: bool
    #: Why a value that is set does not count: LEGACY_VALUE (`1`), MALFORMED,
    #: OTHER_UPGRADE (names another transition) or ALREADY_USED (it already
    #: allowed this upgrade of this catalogue once, and the upgrade finished).
    problem: str | None
    #: "user" or "machine" when the variable is saved in the Windows
    #: environment (read by every later start, the desktop shortcut too).
    persistent: str | None

    def audit(self) -> dict[str, Any] | None:
        if self.value is None:
            return None
        return {
            "value": self.value,
            "expected": self.expected,
            "honoured": self.honoured,
            "problem": self.problem,
            "persistent": self.persistent,
        }

    def explain(self) -> str:
        """The clause a refusal adds when a value was set and did not count."""
        if self.value is None or self.honoured:
            return ""
        why = {
            "LEGACY_VALUE": "`1` no longer counts",
            "MALFORMED": "it is not of the form from-<step>-to-<step>",
            "OTHER_UPGRADE": "it names another upgrade",
            "ALREADY_USED": "it already allowed this upgrade once, and that upgrade finished",
        }.get(self.problem or "", self.problem or "")
        return (
            f"{OVERRIDE_ENV} is set to '{self.value}', which was not used: {why}. An override "
            f"names the one upgrade it allows; for this one it would be {self.expected}"
        )


def transition(now: State, pending: list[Any]) -> str:
    """The upgrade this build would run, as the override names it."""
    target = max((int(m.version) for m in pending), default=now.schema)
    return f"from-{now.schema}-to-{target}"


def _persistent_override() -> str | None:
    """Whether the override is SAVED in the Windows environment (`setx`, System
    Properties), where every later start reads it. Never on other systems."""
    if sys.platform != "win32":
        return None
    import winreg

    places = (
        (winreg.HKEY_CURRENT_USER, r"Environment", "user"),
        (
            winreg.HKEY_LOCAL_MACHINE,
            r"SYSTEM\CurrentControlSet\Control\Session Manager\Environment",
            "machine",
        ),
    )
    for hive, key, label in places:
        try:
            with winreg.OpenKey(hive, key) as opened:
                winreg.QueryValueEx(opened, OVERRIDE_ENV)
                return label
        except OSError:
            continue
    return None


def override_for(data: dict[str, Any] | None, now: State, pending: list[Any]) -> Override:
    """Read the override for this upgrade, at the moment of the upgrade.

    Honoured only when it names exactly this transition (or the transition of
    an unfinished overridden upgrade of this catalogue that this attempt
    continues), and only until an upgrade it allowed has finished: the same
    value never allows a second upgrade, even of a catalogue restored to the
    step it names. Never honoured without a registry to record it in."""
    raw = os.environ.get(OVERRIDE_ENV)
    value = raw if raw else None
    expected = transition(now, pending)
    if value is None:
        return Override(None, expected, False, None, None)
    persistent = _persistent_override()
    held = set(now.ledger)
    changing = {str(m.version) for m in _changing(pending)}
    mine = [
        r
        for r in (data or {}).get("upgrades", [])
        if r.get("how") == "OVERRIDDEN"
        and r.get("catalogue_id") == now.catalogue_id
        and r.get("override_value") == value
    ]

    def continues(record: dict[str, Any]) -> bool:
        start = set(record.get("from_ledger", {}))
        planned = {str(v) for v in record.get("planned", [])}
        return (
            not record.get("finished_at")
            and not record.get("spent_at")
            and start <= held <= start | planned
            and changing <= planned
        )

    continuing = any(continues(r) for r in mine)
    problem: str | None = None
    if value == "1":
        problem = "LEGACY_VALUE"
    elif not OVERRIDE_FORM.match(value):
        problem = "MALFORMED"
    elif value != expected and not continuing:
        problem = "OTHER_UPGRADE"
    elif any(r.get("finished_at") or r.get("spent_at") for r in mine):
        # Single use, even when an older attempt of the same value was left
        # unfinished (interrupted, then continued by a new record): once an
        # upgrade it allowed finished, that value never allows another.
        problem = "ALREADY_USED"
    honoured = problem is None and data is not None
    return Override(value, expected, honoured, problem, persistent)


def _override_warning(override: Override, verdict: str, registry: Path) -> str:
    text = (
        f"WARNING: {OVERRIDE_ENV}={override.value}: the shared job catalogue is being upgraded "
        f"WITHOUT a verified backup (refusal it overrides: {verdict}). This value allows "
        f"this one upgrade ({override.expected}) and no other. Recorded in {registry}.\n"
    )
    return text + _persistent_note(override)


def _persistent_note(override: Override) -> str:
    if not override.persistent:
        return ""
    how = (
        f"`reg delete HKCU\\Environment /v {OVERRIDE_ENV} /f`"
        if override.persistent == "user"
        else "System Properties > Environment Variables (as an administrator)"
    )
    return (
        f"WARNING: {OVERRIDE_ENV} is SAVED in the Windows {override.persistent} environment, "
        f"so every later start reads it, the desktop shortcut too. Remove it with {how}, "
        "then open a new window.\n"
    )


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
    same_state = [b for b in same_ledger if _same_state(b, now)]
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
        if verdict.startswith("ALLOW"):
            return
        # No folder, so no registry: an override could not be recorded.
        raise CatalogueUpgradeRefused(verdict, _sentence(verdict, now, Path("catalogue.db")))
    if verdict in ("ALLOW_NOTHING_TO_PROTECT", "ALLOW_EMPTY"):
        return  # decided from the catalogue alone; the registry plays no part
    registry = registry_path(catalogue_file)
    try:
        with registry_lock(registry):
            verdict, _, now, _ = decide(conn, pending)
            if verdict.startswith("ALLOW"):
                return
            override = override_for(_writable_registry(registry), now, pending)
            if override.honoured and verdict != "REGISTRY_UNREADABLE":
                return
            raise _refuse(registry, verdict, now, catalogue_file, override=override)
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
    override = override_for(data, now, pending)
    if verdict.startswith("ALLOW") and override.value is not None:
        sys.stderr.write(
            f"NOTE: {OVERRIDE_ENV} is set but was not needed: this upgrade is allowed by "
            f"{'its verified backup' if verdict != 'ALLOW_EMPTY' else 'an empty catalogue'}. "
            "Remove the variable.\n" + _persistent_note(override)
        )
    if verdict == "ALLOW_RESUMED" and record is not None:
        record_id = str(record["id"])
        for stored in data["upgrades"]:
            if stored.get("id") == record_id:
                stored["resumed_at"] = _now()
        how = "RESUMED"
    else:
        if not verdict.startswith("ALLOW"):
            if not override.honoured or verdict == "REGISTRY_UNREADABLE":
                raise _refuse(registry, verdict, now, catalogue_file or registry, override=override)
            how = "OVERRIDDEN"
            sys.stderr.write(_override_warning(override, verdict, registry))
        else:
            how = "EMPTY" if verdict == "ALLOW_EMPTY" else "BACKUP"
        record_id = f"upgrade-{_now()}-{len(data['upgrades']) + 1}-{os.urandom(3).hex()}"
        changing = _changing(pending)
        data["upgrades"].append(
            {
                "id": record_id,
                "how": how,
                "overrides": None if how != "OVERRIDDEN" else verdict,
                "override_value": override.value if how == "OVERRIDDEN" else None,
                "override": (
                    None
                    if override.value is None
                    else {**(override.audit() or {}), "used": how == "OVERRIDDEN"}
                ),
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
        last_change=(
            max((int(m.version) for m in _changing(pending)), default=None)
            if how == "OVERRIDDEN"
            else None
        ),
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


def committing(authorisation: Authorisation | None, version: int) -> None:
    """Inside the write transaction of an overridden upgrade's LAST catalogue
    step, after its statements and before its COMMIT: record the override
    value as spent. Once that step commits, nothing the override allowed is
    left to do, and `finished_at` is written only after the commit, so a
    process that dies in between (and a catalogue restored before any other
    command runs) must not find the value reusable. Written before the
    commit, the mark errs the safe way: if the commit itself then fails, the
    value is spent and the retry needs a backup. If the mark cannot be
    written, the step is refused and rolled back."""
    if (
        authorisation is None
        or authorisation.how != "OVERRIDDEN"
        or authorisation.last_change is None
        or int(version) != authorisation.last_change
    ):
        return
    try:
        with registry_lock(authorisation.registry):
            data = read_registry(authorisation.registry, strict=True)
            found = False
            for record in data["upgrades"]:
                if record.get("id") == authorisation.record_id:
                    record["spent_at"] = _now()
                    found = True
            if not found:
                raise RegistryUnreadable(
                    f"{authorisation.registry}: upgrade record {authorisation.record_id} is gone",
                    damaged=True,
                )
            _write_registry(authorisation.registry, data)
    except (RegistryError, OSError) as exc:
        raise CatalogueUpgradeRefused(
            "AUDIT_UNWRITABLE",
            _sentence(
                "AUDIT_UNWRITABLE", State(None, {}, None, 0), authorisation.registry, str(exc)
            ),
        ) from exc


def settle(conn: sqlite3.Connection) -> None:
    """Mark finished every unfinished upgrade record of this catalogue whose
    planned steps are all in its ledger now. Called by `migrate()` when it had
    no authorisation of its own to finish: the last steps of an interrupted
    upgrade can change nothing in the catalogue (a profile-scoped step only
    adds a ledger row here), so they run with no record, and without this the
    record they complete would stay unfinished and keep allowing its override
    value. Reads the registry without the lock and writes only when there is
    something to mark; a failure is said on stderr and changes nothing."""
    catalogue_file = _catalogue_file(conn)
    if catalogue_file is None:
        return
    registry = registry_path(catalogue_file)
    if not registry.is_file() or not _has_table(conn, "schema_migration"):
        return
    # The identity and the ledger only: no posting count on this path, which
    # every command that opens the catalogue takes.
    catalogue_id = None
    if _has_table(conn, "catalogue_identity"):
        row = conn.execute(
            "SELECT catalogue_id FROM main.catalogue_identity WHERE id = 'singleton'"
        ).fetchone()
        catalogue_id = str(row[0]) if row else None
    ledger = {str(int(r[0])) for r in conn.execute("SELECT version FROM main.schema_migration")}

    def done(record: dict[str, Any]) -> bool:
        return (
            not record.get("finished_at")
            and record.get("catalogue_id") == catalogue_id
            and {str(v) for v in record.get("planned", [])} <= ledger
        )

    try:
        if not any(done(r) for r in read_registry(registry, strict=True)["upgrades"]):
            return
        with registry_lock(registry):
            data = read_registry(registry, strict=True)
            stamp = _now()
            for record in data["upgrades"]:
                if done(record):
                    record["finished_at"] = stamp
                    record["settled"] = True
            _write_registry(registry, data)
    except (RegistryError, OSError) as exc:
        sys.stderr.write(
            f"NOTE: finished catalogue upgrade records in {registry} could not be marked ({exc}).\n"
        )


def finish(authorisation: Authorisation | None) -> None:
    """Mark the recorded upgrade finished, after its last statement."""
    if authorisation is None:
        return
    # Finished is a convenience: an unfinished record only allows a resume.
    _update_record(authorisation, finished_at=_now())
