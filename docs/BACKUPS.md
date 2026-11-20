# Backups: who makes them, and the one policy

Career Agent makes very few copies. Nothing copies a whole database on a preference
edit, a skill edit, a collection or an ordinary opening.

| Copy | Made by | When | Size | Kept |
|---|---|---|---|---|
| `<file>.backup` beside a settings file | saving a setting | each save that changes the file | a few kilobytes | one generation, overwritten; not made again if nothing changed |
| `data/backups/auto/*.zip` | the app | before an upgrade changes a profile that holds data, once per schema step, when the launcher or a profile switch opens it (see below) | the profile database (compressed) | newest 3 per profile; older ones are pruned toward 2 GiB, but never the newest verified copy of a profile |
| `C:\Users\<you>\CareerAgent-recovery-20261009` | the full reset of 2026-10-09 (an operator procedure) | once, outside the installation | the whole `data/` and `config/`, with a sha256 per file | until you delete it; the app never reads, lists or prunes it |
| `backups/career-agent-*.zip` | you, with `career-agent backup` | when you ask; a catalogue backup is required before a catalogue upgrade | profile, or `--catalogue` | until you delete it |
| `resume_helper_backups/*.zip` | moving the retired Resume helper's files | once, verified first | small | until you delete it |
| `data/profiles/.trash/` | deleting a profile | when you delete one | the profile folder, moved not copied | until you empty it |
| `data/backups/pre-*.zip` and similar | an operator procedure around a code upgrade, NOT the app | by hand | up to the whole catalogue | the app never lists, prunes or deletes them |

## The automatic backup

**What it covers in this version.** The copy is made by the profile host when
it opens a profile with migrations pending: the profile the launcher (the
Windows shortcut, `scripts/launch.py`) opens first, and any profile you
switch to in the app. `career-agent migrate` and the other commands that
migrate before working do not make it, so an upgrade run by a command is not
copied. **The shared job catalogue is never copied automatically**, although
an upgrade can change it too: it is too large to copy without asking (about
10 GB on a real installation). Instead, the upgrade checks that you backed it
up ([below](#the-catalogue-upgrade-check)).

**Two protections, two different things.** The automatic profile copy keeps
one person's private data. The catalogue check keeps the shared postings
every profile reads. Neither replaces the other: a profile copy holds no
shared postings, and a catalogue backup holds nothing private.

- The profile database and its private settings. A credential file (`.env`) is
  never included. The shared job catalogue is public, re-collectable data and is
  not copied automatically (`career-agent backup --catalogue` makes one).
- One per profile per schema step: reopening or retrying an upgrade makes no
  equivalent copy.
- Verified before it is listed: the archive is read back and the snapshot inside
  is integrity-checked. Older copies are removed only after the new one is
  verified, only if `data/backups/auto/manifest.json` lists them, and the newest
  verified copy of each profile is never removed.
- **A copy that cannot be made or verified stops the upgrade.** The migration is not
  applied, the profile is left exactly as it was, and opening it is refused with a
  sentence that says what to do (free disk space, or make a copy yourself with
  `career-agent backup`). The failure is also recorded in the manifest and shown in
  Settings, Backup. The only way past it is the explicit override
  `CAREER_AGENT_ALLOW_UPGRADE_WITHOUT_BACKUP=1`, which is recorded as `OVERRIDDEN`.
  (An upgrade run by hand with `career-agent migrate` is an operator's act and is not
  covered by this.)
- **The 2 GiB figure limits accumulation. It is never a reason to go without a copy or to
  delete the last valid one.** After a new copy is verified, older ones are pruned, oldest
  first, until the folder is under 2 GiB. Pruning stops when only the newest verified copy
  of each profile is left. So if **one** protected copy is itself larger than 2 GiB, it is
  still written and kept, and the folder is simply over its limit: Settings, Backup says so,
  and the next upgrade's verified copy is what replaces it. If the disk cannot hold it, that
  is the failure above, not a silent skip.
- Settings, Backup shows the count, total size and date of each copy.

Restoring a profile: unzip, put the database back where the profile's folder expects it
while Career Agent is closed, copy the settings files into its `config` folder,
then run `career-agent doctor`.

## The catalogue upgrade check

Before any migration that changes the shared catalogue (`-- scope: catalogue`)
is applied, Career Agent looks for a **verified backup of that catalogue as it
is now**. Without one, the migration is refused, nothing in the catalogue or
in any profile is changed, and the window or command says why and which
command to run. The launcher checks before it opens anything (and before it
copies the profile), `career-agent migrate` exits with code 3, and every other
command that updates the database first refuses the same way. The check sits
inside the one migration runner, so no path reaches a catalogue migration
around it.

**How a backup is made and verified.** `career-agent backup --catalogue
--profile "<name>"` copies the catalogue through SQLite's online backup, reads
the archive back, runs `quick_check` on the copy, and only then keeps it; an
archive that does not pass is removed and the command exits with an error.
Its `MANIFEST.json` names the catalogue's identity (`catalogue_id`), every
migration it holds and its write counter. A kept backup is registered in
`data/shared/catalogue-backups.json`, beside the catalogue, with the archive's
path, size and sha256.

**What counts.** A registered backup authorises an upgrade only when all of
these hold, and the refusal names the first that does not:

| Check | Refused as |
|---|---|
| a verified backup is registered at all | `NO_BACKUP` |
| it is of this catalogue (same `catalogue_id`) | `OTHER_CATALOGUE` |
| it holds exactly the migrations the catalogue holds now | `SCHEMA_MISMATCH` |
| nothing a restore would lose was written after it (see below) | `STATE_CHANGED` |
| the archive is still where it was made | `ARCHIVE_MISSING` |
| its size and sha256 are unchanged | `ARCHIVE_CHANGED` |
| its own `MANIFEST.json` names this catalogue at this step | `MANIFEST_MISMATCH` |

"Nothing a restore would lose" means: the postings and their write counter,
the counter the triggers advance on a new archived source payload, a new or
refreshed sighting and an employer rename, the Workable feed observations and
answered audit samples, and the record of model calls. What is NOT compared,
because the next `load-registry`, collection, walk or rescore rebuilds it:
boards, companies, discovery leads, page availability checks, collector run
outcomes and every derived table (search index, features, scoring queue). So
`load-registry` after a backup does not cost a new backup; a collection does.
A backup registered by an earlier build that did not record all of this asks
for a new one.

So an old backup, one from another installation, or one made before the last
collection does not authorise anything. A backup made by v0.2.0-beta.3 or
older is not registered and has no identity in its manifest, so it does not
count either; keep it as a copy, and make a new one with the new version.

**Not checked:** an empty catalogue (no postings: there is nothing to lose),
a new installation, a one-file installation that was never split (it has no
shared catalogue; the automatic profile copy covers its postings), and any
start with no catalogue migration pending, including a profile-only upgrade
and every start after the upgrade.

**An interrupted upgrade resumes.** Each upgrade is recorded in the registry
before its first step and marked finished after its last. If it stops in the
middle (power cut, closed window), the next start continues it on the same
backup, as long as that archive still verifies, the catalogue holds only
steps from the same upgrade, and nothing else wrote to the catalogue after the
last step that finished. If the archive is gone, or another program wrote
postings in between, it is refused: make a new backup of the catalogue as it is
now, and the upgrade continues from where it stopped.

**Each step checks under the write lock.** The decision is read before the
upgrade takes the catalogue's write lock, and a large catalogue can wait up to
a minute for it. So every step confirms, inside its own transaction and before
its first statement, that the catalogue is still exactly what was decided; a
write by another program in between refuses the upgrade and rolls that step
back.

**The registry is never written over when it cannot be read.** If
`catalogue-backups.json` exists and is damaged, the upgrade is refused and the
file is left as it is. The next `backup --catalogue` moves it aside as
`catalogue-backups.json.unreadable-<time>-<random>` and starts a new record. A
file that merely could not be READ for a moment (on Windows, while another
process replaces it) is not damage: it is never moved, and the backup command
stops with a sentence; run it again.

**One writer at a time.** Every change to the registry holds an operating
system lock on `catalogue-backups.json.lock` (leave that empty file where it
is). Two Career Agent programs that write at the same moment take turns, so a
registered backup, an upgrade record, a refusal or an override is never
silently lost. A program that cannot get its turn within 30 seconds refuses
with `REGISTRY_BUSY` and changes nothing: close the other windows and try
again.

**The override names the one upgrade it allows.**
`CAREER_AGENT_ALLOW_CATALOGUE_UPGRADE_WITHOUT_BACKUP` lets an upgrade run
without a backup only when it is set to that exact upgrade:
`from-<step>-to-<step>`, the catalogue's schema step now and the step the new
version reaches. For an installation at schema 61 updating to 63 that is
`from-61-to-63`. It prints a warning and is recorded in the registry as
`OVERRIDDEN`, with the value and the time. It is meant for an operator who has
a copy made another way.

| Value | What happens |
|---|---|
| exactly this upgrade, for example `from-61-to-63` | allowed once, warned, recorded |
| the same value again, to continue that upgrade after an interruption | allowed (the same upgrade) |
| the same value after that upgrade finished (for example after restoring the catalogue to 61) | refused, `ALREADY_USED` |
| another upgrade, for example `from-60-to-63` or `from-61-to-62` | refused, `OTHER_UPGRADE` |
| `1` (beta.4 RC3) | refused, `LEGACY_VALUE` |
| anything else | refused, `MALFORMED` |

Every refusal says the value it saw, why it did not count and which value this
upgrade would need, and records it. Nothing gets past a registry that cannot be
read or is busy, because the override could not be recorded.

Set it for ONE command in ONE window: in PowerShell
`$env:CAREER_AGENT_ALLOW_CATALOGUE_UPGRADE_WITHOUT_BACKUP = "from-61-to-63"`,
then the command, then
`Remove-Item Env:CAREER_AGENT_ALLOW_CATALOGUE_UPGRADE_WITHOUT_BACKUP`. If it is
saved in the Windows environment instead (`setx` or the System Properties
dialog), every later start reads it, including the desktop shortcut. That is
the only way to override through the shortcut, so it is honoured for the
upgrade it names, but the warning says it is saved and how to remove it
(`reg delete HKCU\Environment /v CAREER_AGENT_ALLOW_CATALOGUE_UPGRADE_WITHOUT_BACKUP /f`),
and the record marks it `persistent`. Because the value names one upgrade, a
saved value left behind does not allow the next one. To check it is not set:
`Get-ChildItem Env:CAREER_AGENT_ALLOW_*` prints nothing.

**Recovering after a failed catalogue upgrade.** Close Career Agent. Unzip the
registered archive and put its `catalogue.db` back as
`data/shared/catalogue.db`, deleting the `catalogue.db-wal` and
`catalogue.db-shm` files beside it if they exist. Then start the version you
were on before (the old folder, if you updated into a new one), or run
`career-agent doctor`. If you updated into a new folder by copying, the old
folder is itself a complete copy and is the simplest way back.
