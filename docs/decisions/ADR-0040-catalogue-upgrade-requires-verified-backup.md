# ADR-0040: A catalogue migration requires a verified backup of that exact catalogue

Status: proposed (owner, 2026-11-19: "preparar a opção B de proteção do
catálogo para entrar na beta.4, sujeita a revisão e testes"). Not accepted
until the owner reviews it and the Windows gate passes. No migration, no
schema change: one JSON file beside the catalogue.

## Context

The 49 -> 63 upgrade changes the shared catalogue in five migrations (0054,
0055, 0056, 0061, 0062). The automatic upgrade backup copies profiles only;
a real catalogue is about 10 GB, too large to copy without asking (option A
in the beta.4 round 2 report). Until now, backing the catalogue up was a step
in `docs/INSTALL.md` that nothing enforced.

## Decision

1. `storage/db.migrate()` is the only runner that applies a migration file.
   On the catalogue side, before the first pending migration whose scope is
   `catalogue` (or unscoped), it calls `storage/catalogue_gate.authorise`.
   No caller can reach a catalogue migration without passing through it, and
   a structural test fails if another module learns to split or discover
   migration files.
2. The gate allows the upgrade when the catalogue is empty, has no ledger
   (new), has nothing catalogue-scoped pending, or a registered backup in
   `catalogue-backups.json` matches it on identity (`catalogue_id`), the full
   migration ledger, the write counter (`population_revision`), the
   posting count, the input revision (`compute_revision.revision`: payloads,
   sightings, content, employer renames) and the high-water marks of the
   append-only records a restore could not recollect (Workable feed reads and
   answered audit samples, model calls and fingerprints; second review
   2026-11-20, A4), and the archive still has its recorded size and sha256 and
   its own `MANIFEST.json` names the same identity and ledger.
3. Otherwise it raises `CatalogueUpgradeRefused` (a `MigrationError`) before
   any statement runs, records the refusal (code, time, identity, schema),
   and the message names the reason and the command. The profile side is
   migrated only after the catalogue, and the profile tables are ensured
   only after that, so a refusal writes nothing to either database.
4. Only `career-agent backup --catalogue` registers a backup, after its own
   read-back and `quick_check`. A backup made by an earlier release is not
   registered and does not count.
5. Every upgrade is recorded before its first step and finished after its
   last. An unfinished upgrade resumes on the same backup if its archive
   still verifies, the catalogue holds only steps from that upgrade, and its
   ledger, postings count and population counter are exactly what the last
   completed step recorded (`last_state`, independent review 2026-11-20).
   Every step also re-reads that state inside its own `BEGIN IMMEDIATE`
   transaction before its first statement and refuses (`STATE_CHANGED`) if
   another process wrote since the decision or the previous step.
   A registry that exists and cannot be read is a refusal
   (`REGISTRY_UNREADABLE`), never overwritten, and not passed by the override.
6. The launcher's profile host runs the same check read-only before it
   copies the profile, so a refused start makes no profile copy either. The
   Typer app turns the refusal into a red sentence and exit code 3.
7. The override is `CAREER_AGENT_ALLOW_CATALOGUE_UPGRADE_WITHOUT_BACKUP`
   set to the exact transition, `from-<step>-to-<step>` (owner's provisional
   decision, 2026-11-20): honoured for that upgrade and its continuation
   after an interruption, never again once an upgrade it allowed finished
   (`ALREADY_USED`); `1` (`LEGACY_VALUE`), another transition
   (`OTHER_UPGRADE`) and anything else (`MALFORMED`) are refusals that name
   the value and record it. A value saved in the Windows environment is
   honoured for the upgrade it names, warned about and recorded as
   `persistent`. Printed as a warning and recorded as `OVERRIDDEN` with its
   value.
8. Every read-modify-write of `catalogue-backups.json` holds an operating
   system lock on `catalogue-backups.json.lock` (fcntl / msvcrt, released
   when the process dies). The gate decides once outside the lock (where
   archives are hashed) and again under it, and records under the same
   turn. A writer that waits 30 s refuses with `REGISTRY_BUSY`. Measured
   before the lock: 98 to 101 of 120 concurrent registrations lost.

## Consequences

- The first start of a user who did not back up is refused on purpose. The
  message and step 6 of INSTALL say what to run.
- The gate re-hashes the archive (a few seconds per GB, cached within one
  process).
- A one-file installation (never split) has no shared catalogue and is not
  gated; its profile copy holds the postings. `career-agent migrate` on such
  a file still makes no copy, as before.
- The registry lives beside the catalogue, so copying `data` carries it; an
  archive moved elsewhere is refused as `ARCHIVE_MISSING`.
