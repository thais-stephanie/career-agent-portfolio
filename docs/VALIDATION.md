# Release validation: v0.2.0-beta.4 (candidate, not released)

Validated on Windows 11 (x64) with uv-managed Python 3.12 and Chrome for the
browser tests. No live AI provider was called. No job source was contacted
by any test below, and no private data is in any test, archive or database
used here: every installation was synthetic.

There is no continuous integration. The gates run on the maintainer's
computer, one suite at a time. Each result below names the exact commit it
ran on, because the candidate received three small fixes during the gate.

## Commits

| Commit | What it is |
|---|---|
| `2f38ad7` | Version 0.2.0b4 and its documentation. Static gates and the full browser suite ran here. |
| `85844e5` | Fix: the PDF export now confirms Edge's temporary profile folder is gone before reporting success. The full unit and integration suite ran here. |
| `bf87916` | Fix: the launcher no longer replaces another installation's shortcut; `SHA256SUMS.txt` has LF line endings. |
| `e2f4dfa` | Fix: taking over an older installation's shortcut needs a typed yes. Last code commit; the update rehearsal and the focused reruns ran here. |

The release candidate is built from the commit that adds this file, which
changes only Markdown files after `e2f4dfa`. The archives' `BUILD_ID` and
`release.json` name that commit.

## Tests

| Suite | Commit | Passed | Skipped | Failed | Time |
|---|---|---:|---:|---:|---:|
| Unit and integration | `85844e5` | 13,862 | 8 | 0 | 58 min |
| Browser (headless Chrome) | `2f38ad7` | 645 | 0 | 0 | 43 min 9 s |

Skipped tests are not counted as passing. All eight need files or data the
public edition does not carry:

- `test_budget_ledger_concurrency.py:301`, `test_glm_recheck_authorization.py:82`
  and `:97`: no model-evaluation ledger in a public working tree;
- `test_glm_recheck_authorization.py:346`: no job corpus in a public working
  tree;
- `test_prompts.py:228`: the private golden corpus is excluded;
- `test_protected_paths.py:186`: no operational data in a fresh clone;
- `test_onboarding_personas.py:127`: this persona's own words overlap the
  worked example's field, so the check does not apply;
- `test_review_decision.py:333`: the maintainer's private golden set is not
  in the public edition.

**What changed after each full run.** After the browser run on `2f38ad7`,
one Python function changed (`resume_doc/export.py`, the Edge profile
cleanup); the browser export tests were run again on `85844e5`: 9 passed.
After the unit and integration run on `85844e5`, only the PowerShell launcher,
the packaging script, their tests and Markdown changed. Those were checked on
`e2f4dfa` with focused runs, all passing:

| Focused run on `e2f4dfa` | Passed |
|---|---:|
| Launcher shortcuts, checksums, desktop launcher, launch upgrade backup | 52 |
| Catalogue upgrade gate, single-use override, launch upgrade backup, shortcuts | 101 |
| Documentation (commands and links in the user-facing docs) | 21 |
| Architecture and boundary tests | 1,366 |

Static gates, clean on `2f38ad7`: ruff (866 files) and the formatter check,
mypy for Windows and with `--platform win32` (329 source files), the
punctuation gate, the frontend check, the localisation check, the contrast
report (100 pairs, 0 below their floor) and `uv lock --check`. On the files
changed afterwards: ruff, the formatter check, mypy and the punctuation gate,
clean.

## The Edge cleanup fix

The first unit and integration run on `2f38ad7` had one failure: a PDF export
left Edge's temporary profile folder behind. The cleanup treated a file that
Edge removed while it exited as if the whole folder were gone, reported
success, and skipped its own retry. It now reports success only when the
folder no longer exists. The test that failed passed 20 times in a row in
isolation, then in the full run on `85844e5`, which left no folder behind.

## Packaging and a clean installation

The packager builds both archives with `git archive` of one commit, never the
working files, and writes `SHA256SUMS.txt` with LF line endings: `sha256sum -c`
checks it on Linux and macOS as well. Before `bf87916` it was written with
CRLF on Windows, which `sha256sum -c` rejects.

The Windows ZIP of `85844e5` was installed into a new folder whose path
contains spaces, with no uv on the PATH, an empty uv cache and managed Python
only:

- **Demo, first start:** 186.6 s, including the downloads of uv (its checksum
  checked), Python 3.12 and the locked libraries.
- **Personal mode:** three starts, 26.0 s, 15.6 s and 10.9 s.
- A second start on the same profile was refused ("This profile is already
  open in another Career Agent window"), exit 2.
- Quit stopped the server with no process left and the port free.
- After the server was up, only 127.0.0.1 listened and there was no outside
  connection.

The ZIP of `bf87916` was installed the same way: healthy after 91.0 s
including downloads, reopened in 8.9 s, quit cleanly.

## Update from v0.2.0-beta.3

The published `Career-Agent-v0.2.0-beta.3-Windows.zip` was downloaded from
its release page; its sha256 matched the published `SHA256SUMS.txt`, the
asset digest and `release.json`, whose commit is the `v0.2.0-beta.3` tag. It
was installed in a folder whose path contains spaces. Beta 3's own code then
made a synthetic user state: its demo seeder wrote 21 invented postings at 19
invented companies into the personal profile's shared catalogue and scored
them, and its running app recorded:

- two saved jobs, two applications with their dates (one moved on to
  interview), one Interested and one rejected job;
- two notes, one hidden job and one score feedback;
- a change of preferences;
- one confirmed piece of evidence and a Master resume.

A profile backup was made in the old folder, as step 2 of
[INSTALL.md](INSTALL.md#updating-to-a-new-version) says. The Beta 4 ZIP built
from `e2f4dfa` was extracted into a new folder and `data`,
`config\search.local.yaml` and `backups` were copied across. Results:

- **No catalogue backup:** the first start refused, exit 2, with "The shared
  job catalogue was NOT upgraded and nothing was changed" and the exact
  backup command, using the profile's name. Both databases were byte for
  byte unchanged, in both folders, and the refusal was recorded.
- **With the backup:** `career-agent backup --catalogue --profile "My
  profile"` read its archive back (`verified: yes`, `upgrade check:
  registered`). The next start made a verified copy of the profile in
  `data\backups\auto` (schema 49, integrity ok), moved both databases from
  schema 49 to 63 and was ready in 20 s. The upgrade was recorded with its
  start and end. Both databases passed `integrity_check` and
  `foreign_key_check`; the migration ledger lists versions 1 to 63 in each.
- **Data:** compared row by row, no row was lost or changed in the profile
  (applications, their history, scores, notes, feedback, evidence, the
  resume, the profile's identity) or in the catalogue (jobs, raw postings,
  payloads, companies, boards). The upgrade added a column to the scores and
  7 new companies with their boards, from the new sources in this version.
  Home showed 2 saved, 2 applied, 1 interview and 6 tracked.
- **Scores:** kept as Beta 3 made them, not recalculated on their own. The
  recalculation notice counted 21 scores to update; **Recalculate search
  fit** updated them in about one second, kept the earlier rows and changed no
  application.
- **Reopening:** normal start in 4.1 s, no new backup and no new upgrade
  record, the same profile, no data changed, and a second start of the same
  profile refused.
- The Beta 3 folder was byte for byte unchanged.

## The catalogue override

The variable that allows one catalogue upgrade without a backup was tested on
another synthetic installation, with a disposable copy of its catalogue:

- `from-49-to-63` allowed that one upgrade, and the record says it was used.
- After the catalogue was restored to schema 49 straight away, with the
  variable still set, the same value was refused ("it already allowed this
  upgrade once, and that upgrade finished"). The catalogue did not change.
- A value naming another upgrade was refused the same way.

Continuing after an interruption inside the upgrade, the single use after the
last commit, an immediate restore and a record that cannot be written are
covered by deterministic tests on synthetic installations
(`test_catalogue_gate_single_use.py`, `test_catalogue_gate_rc4.py`), part of
the 101 above.

## Shortcuts

- Starting a new version never takes the Desktop or Start menu shortcut of
  another Career Agent folder, even one on a drive that is not connected.
  `Create-Career-Agent-Shortcuts.cmd` lists the shortcuts with the folder
  each opens now and would open, asks once, and moves them only on a typed
  **Y**. A shortcut of another program, or one that cannot be read, is never
  replaced.
- Tested on synthetic Desktop and Start menu folders: 23 tests, plus the
  launcher's own question answered through a real console's keyboard input:
  **Y** moved both shortcuts, **n** and Enter alone kept them byte for byte,
  and the older folder was unchanged. Typing into a pipe never counts.
- The maintainer's real shortcuts were never written: they are byte for byte
  as they were before the gate.

## Public audit

- gitleaks 8.30.1 (official release, checksum verified) over the extracted
  Windows and source archives of `e2f4dfa`, over the commits after the last
  published one, and over the full git history: no leaks.
- The archives contain no `.env`, no local configuration, no `data` folder,
  no database, no backup and no virtual environment. The maintainer's email,
  surname and profile id do not appear in them. One research note keeps a
  local worktree path, as in earlier releases.
- No dependency was added since v0.2.0-beta.3: the lock file changes only
  the project's own version.

## Not tested

- macOS and Linux.
- The launcher writing the real Desktop and Start menu shortcuts end to end:
  Windows takes those folders from the user's settings and they could not be
  redirected without changing them.
- The update on a large real installation: the catalogue backup needs free
  space about the size of the catalogue, and the profile copy takes minutes on
  a large profile ([BACKUPS.md](BACKUPS.md)).
- A live hosted AI provider; the taskbar icon, hover preview and Alt+Tab.
