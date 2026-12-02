# Unreleased (proposed for v0.2.0-beta.4, not released)

Career Agent 0.2.0b4. It replaces v0.2.0-beta.3. To update, extract it into a
new folder and copy the old folder's `data`, `config\*.local.yaml` and `.env`
into it ([how](docs/INSTALL.md#updating-to-a-new-version)), then press
**Recalculate search fit** once when the notice asks.

## Before you update: what to expect

- **The shared job catalogue needs a backup first, and Career Agent checks
  it.** This update changes the catalogue in five steps and does not copy it
  for you (about 10 GB on a large installation). Before the first step, the
  new version looks for a verified backup of that catalogue, made by the new
  version, of the catalogue exactly as it is. Without one it changes nothing
  and says which command to run: `career-agent backup --catalogue --profile
  "My profile"` in the **new** folder, then start again (step 6 of
  [Updating](docs/INSTALL.md#updating-to-a-new-version)). A catalogue backup
  made by v0.2.0-beta.3 does not count. Copy (never move) the `data` folder,
  so the old folder stays a complete copy
  ([what is checked, and how to recover](docs/BACKUPS.md#the-catalogue-upgrade-check)).
- **Your profiles are copied for you.** The first time this version opens a
  profile that holds data, including the one the launcher opens first, it
  makes a verified copy in `data\backups\auto` before changing it, and
  refuses the upgrade when that copy cannot be made and verified. On a large
  profile this takes minutes, before the app opens, and needs free space
  about the size of the profile in the system's temporary folder
  ([BACKUPS.md](docs/BACKUPS.md)). A profile backup of your own is still
  advised.
- **Your data moves from schema 49 to 63** in fourteen steps. Thirteen only
  add tables, columns or indexes; one rebuilds a table that this same
  version introduces. Jobs, profiles,
  applications, evidence and resumes stay.
- **Every score is read again once.** This version reads postings with new
  readers (eligibility declarations, places, pay, contract type, optional
  preferences), so every score made by beta.3 is shown as made by an earlier
  version until you press **Recalculate search fit**. Nothing starts on its
  own. The list keeps the older scores while it runs, and a stopped run
  continues where it stopped. Measured full re-reads of a large real corpus
  took 17 to 25 ms per posting; expect roughly an hour for 150,000 postings.
- **Some postings move from "eligible" to "waiting for your answer".** A
  posting that states a requirement you have not answered (work authorization
  in a country, no visa sponsorship, a contractor engagement) now asks you
  first. Answer the questions under Profile, Where, and the next
  recalculation reads them.

## New

- **Where you can work, in four plain facts.** The profile asks separately
  where you live, how you want to work, which markets to look at first and
  where you know you can be employed. Each answer has one job: the markets
  you want guide discovery only, and nothing is inferred from where you live
  alone. "I don't know" is an answer, and the jobs that need it stay "Left
  to confirm" (ADR-0032, ADR-0034).
- **EU, Europe and EMEA are three different scopes.** "Remote - EU" no longer
  admits someone in the United Kingdom, nor "Europe" someone in Nigeria, and
  the filters can search each one apart (ADR-0033).
- **Deep reading (optional, per profile).** Beside the local score, a deeper
  reading of each posting by the provider you choose by name: your own
  Claude Code or Codex subscription, or DeepSeek with your API key inside a
  budget you approve. Nothing is sent until you confirm a preview, computed
  on this computer, that names the provider and model, the postings, your
  search phrases and an example of the evidence that would go with them.
  Your confirmed evidence is sent only if you allow it for that provider;
  links, contacts, years and your name are taken out of it, but an employer
  or client you named in your own wording is not. The reading gives three answers (how central
  your work is, what you have shown, what is left to confirm) and the
  decision is still made by code. You can show, filter, sort and export by it
  (ADR-0035, ADR-0039). It is an option: nothing is read until you start it,
  and it does not change the list's order unless you choose that order.
- **Is the ad still online?** Find jobs can check, on request, whether up to
  200 adverts are still published. A removed advert leaves the default search
  only; it stays in saved jobs, applications and resumes, and its score does
  not change. LinkedIn is never asked ([AVAILABILITY.md](docs/AVAILABILITY.md)).
- **Keep my jobs up to date (optional, off by default).** When the app opens,
  overdue job sites are updated in the background within a 10-minute budget,
  at most once every 6 hours ([AUTO_UPDATE.md](docs/AUTO_UPDATE.md)).
- **Resumes.** Rewrites that move who did the work, how often or with what
  result are refused; lines not supported as worded are reviewed before an
  export; each profile chooses whether it may use an external AI provider at
  all; a tailored export keeps to two pages; a version gets a summary built
  from confirmed evidence, including academic or independent projects; the
  structure adapts to what each person's evidence holds. Resume Tailor is
  back in the sidebar with Start, Make a resume, My resumes, My experience and
  Tips.
- **Home lists the real pending work**: outdated scores, open right-to-work
  questions and job sites that need attention, as one quiet list, and stays
  usable while a source refresh runs.
- **Two new job-site families.** Pinpoint (the 27th integrated source), and
  BambooHR for a short list of employers whose own careers page was checked
  first (two at release). BambooHR is not counted among the integrated
  sources: its permission is a judgement recorded in the source catalogue,
  and it can be withdrawn.
- **For scripts and scheduled tasks**: `career-agent rescore --no-migrate`
  refuses pending migrations and holds the maintenance lock;
  `career-agent export-jobs --out FILE` writes the Jobs list exactly as the
  screen shows it, read-only, versioned (schema 2) and tied to one local
  profile ([UNATTENDED.md](docs/UNATTENDED.md)).

## Changed

- **Optional preferences only add.** "Work you want" and "Tools and methods"
  can raise a posting and can no longer lower one (ADR-0036).
- **The list keeps its Search Fit order, and Deep reading can order it on
  request.** Best match first stays the default for the Jobs list, Home, the
  Today digest and the export. Choose **Deep reading first** to put current
  readings first, by level, then out-of-date ones, then postings not read
  yet; while only some postings have a reading, that order puts a posting
  read as low before one not read yet. A dated posting its source still
  listed within 7 days counts as fresh and says "still listed". Postings
  with fewer than 200 characters of text are shown apart as leads, "fit not
  assessed", instead of as weak matches (ADR-0039).
- **Pay.** A salary figure is read whole, with its currency and period taken
  only from its own text; a period inferred from the amount is labelled
  "read as"; a monthly LATAM amount is no longer read as yearly; Salary sorts
  comparable pay in one currency and puts the rest last.
- **Contract type** is filed alike on the card, the table and the filter, and
  a score made before it was read says "not read yet".
- **Job detail** opens on compact Pay, Job type, Where and Level tiles.
- **Source rows** say what the last refresh did in one vocabulary (new jobs,
  no new jobs, only duplicates, partial failure, failed, quota exhausted,
  planned, disabled). Employer career pages that link an Ashby, Greenhouse,
  Lever, Workable, Teamtailor, Recruitee, Rippling or Pinpoint board are
  recognised.
- **Faster screens.** Home reads the job list only where it is shown and
  derives deep levels only for what it shows; Sources reads its facts in one
  pass; the outdated count answers from two covering indexes; Resume Tailor's
  two lists opened together went from 10.3 to 11.8 s to 4.9 to 5.9 s on a
  large real installation.

## Fixed

- A contractor posting's location is no longer read as the client's country,
  and where the work is decides authorization, not the company's country.
- An explicit US-only limit refuses a remote role; a region label in a remote
  posting's location refuses nobody; nothing opens what the employer's
  published location leaves out; an aggregator's generic "Anywhere" never
  passes an advert headed for another place.
- U.S. clearance and export-control statements are a requirement to confirm.
- Gupy is read at its feed's new address; a changed response is an error,
  never "0 jobs".
- Boards that disappeared no longer hold their whole family back, and are
  retired from the refresh plan on their own clock without closing any job.
- An aggregator's own row folds into the employer's posting it names.
- The recalculation notice follows a run to its real end, says when it
  failed or was interrupted, and never starts a second watcher.
- Opening a job whose score answers older preferences works.
- Every new profile gets the guided setup; People on this computer lists
  everyone; narrow text columns and the Settings overflow are gone.
- Starting a second Career Agent folder no longer takes the Desktop and Start
  menu shortcut of another Career Agent folder, even one on a drive not
  connected now: it is left as it is and the launcher says so. After an
  update, the shortcut keeps opening the old folder until you run
  Create-Career-Agent-Shortcuts.cmd in the new one and answer Y to the folders
  it shows ([how](docs/INSTALL.md#updating-to-a-new-version)). A shortcut of
  another program, or one that cannot be read, is never replaced.
- `SHA256SUMS.txt` has LF line endings, so `sha256sum -c` checks it on
  Linux and macOS too.
- A PDF export no longer leaves Edge's temporary profile folder behind: the
  cleanup reports success only once that folder is gone.

## Privacy and safety

- Deep reading and the ad check are optional and start only when you start
  them; what each sends is in [PRIVACY.md](docs/PRIVACY.md).
- Before an upgrade changes a profile, Career Agent makes a verified copy of
  it; a copy that fails stops that upgrade, and the 2 GiB limit never drops
  the last valid copy of a profile. The shared job catalogue is never copied
  automatically; instead an upgrade that would change it is refused, with
  nothing changed, until a verified backup of that exact catalogue exists.
  The launcher and every command check it. A catalogue backup made with
  `career-agent backup --catalogue` is read back and checked before it is
  kept, says which schema step it holds, and is registered for that check.
  The only way past it is the explicit, recorded
  `CAREER_AGENT_ALLOW_CATALOGUE_UPGRADE_WITHOUT_BACKUP`, set to the one
  upgrade it allows (for example `from-61-to-63`); it never allows a second.
- Examples and fixtures are fully synthetic.

## Validation

On Windows 11 with Python 3.12: 13,862 unit and integration tests passed
(8 skipped, 0 failed) on `85844e5`, and 645 browser tests passed on
`2f38ad7`. The commits after them changed only the PDF export's Edge cleanup
and the Windows launcher, checked again with focused tests. The release ZIP
was installed clean, and an update from the published v0.2.0-beta.3 ZIP was
rehearsed with synthetic data made by Beta 3: refused without a catalogue
backup, then schema 49 to 63 with every application, note, score and resume
kept. [VALIDATION.md](docs/VALIDATION.md) has every check and its commit.

## Known limits

- Tested on Windows 11 only. macOS and Linux are not part of the release gate.
- The two full suites ran on earlier commits of this candidate, not on the
  last one; the later changes were checked with focused tests.
- The first opening of a large list still derives every deep level once
  (about 4 to 6 s warm). The cold start after a reboot has not been measured.
- Workable postings are not closed automatically; presence is only observed,
  off by default.

# v0.2.0-beta.3

Career Agent 0.2.0b3. It replaces v0.2.0-beta.2. Resumes replaces Resume
Tailor Beta, which no longer ships or runs; resumes made with it can be moved
into Resumes when you choose. To update, extract it into a new folder and copy
the old folder's `data`, `config\*.local.yaml` and `.env` into it
([how](docs/INSTALL.md#updating-to-a-new-version)).

## New: Resumes

Resumes is a page of Career Agent, in the same window, with Home, My resumes,
the Editor and Analyze.

- **Master resume and My resumes.** Build a Master resume from your confirmed
  Career Profile, import one, or start blank. My resumes groups the versions
  made for each job (V1, V2, V3) and keeps every resume's history, which you
  can restore.
- **Import from PDF or Word.** The file is read on this computer and shown for
  review before anything is saved; the file itself is not kept.
- **Editor with a live preview.** Undo and redo, autosave, three templates
  (Clean, Modern, Compact) and named checks beside the preview.
- **Export to PDF, Word and JSON.** Each file is checked before you download
  it. PDF uses Microsoft Edge (or Chrome) on this computer.
- **Tailor for a job, without AI.** A version for a job is built from your
  confirmed experience: Resumes reads the job's asks, finds what you have
  confirmed for each one and says what it could not find.
- **Optional AI drafting and an optional independent AI review.** Each runs
  only when you press its button, says first which provider receives what,
  uses the provider and budget set in AI & Semantic Matching, and never turns
  a wording into confirmed evidence. Demo mode sends nothing.
- **Analyze.** Checks a resume on its own or against a job and names what it
  found: missing contact details, a number your evidence does not show, an ask
  your resume does not show. It shows counts and named findings, never a
  score or a match percentage. Where you may work, papers, schedule and
  languages are kept apart as eligibility.
- **The resume you used.** An application remembers the exact resume version
  you marked as used.

## Changed

- **One application, one server.** Career Agent runs as one process on one
  port. The second server Resume Tailor needed is gone, and the launcher
  starts faster.
- **Find jobs, cards and list.** A denser List view, cards four to a row, and
  faster loading. Saved jobs appear on the applications board.
- **The interface was redesigned**: sidebar, Home, Settings tabs, job drawer
  and plain match words.
- **A Career Agent shortcut** (Windows) opens the app in its own window from
  the Desktop or the Start menu; closing the window stops it.
- **Find jobs refreshes from one plan**, with honest counts and sources that
  continue where they stopped.
- **"Does this Search Fit look right?"** records your answer per job, and the
  answers can be exported as a private CSV.

## Privacy and safety

- Resumes live in each profile's own database; another profile never sees
  them.
- Resume lines cite confirmed Career Evidence, and an export is refused while
  a line cites evidence that is not confirmed now.
- AI drafting and review never send contact details, other jobs,
  applications, Search Fit or settings, and send nothing unless you press
  their buttons. Editing, preview, export, tailoring without AI and Analyze
  call no AI provider.
- Nothing from Resume Tailor is moved automatically. A move makes a verified
  backup first and leaves the old files unchanged.

## Updating from v0.2.0-beta.2

Copy `data`, `config\*.local.yaml` and `.env` from the old folder, as
[INSTALL.md](docs/INSTALL.md#updating-to-a-new-version) describes. Do not copy
`companion\resume-tailor\.env`; it is no longer read. Resume Tailor's files are
inside `data` and come across with it. Your jobs, scores, statuses, notes,
evidence and profiles stay; scores from Beta 2 stay current and need no
recalculation.

If you used Resume Tailor, Resumes says "We found resumes from the previous
version". **Review and move them** shows what will move, makes a verified
backup, then moves your contact details, base resumes, resumes made for a
job, edited drafts and downloads. **Not now** leaves them; Settings offers
the same move later. A move can be repeated and copies nothing twice.

## Known limitations

- Windows 11 is the only platform tested for this release. macOS and Linux
  instructions exist but were not run.
- Local profiles separate data inside the app; they are not a security
  boundary.
- A Resume Tailor download is attached to a moved resume only when its file
  name points to exactly one of them. Resume Tailor gave every version made
  for the same job the same file name, so such downloads stay in the old
  folder, unchanged, and the move says so.
- A Resume Tailor workspace with several base resumes and no default moves
  them all as imported resumes; none becomes the Master.
- The first Find jobs load after starting can take tens of seconds on a large
  job catalogue that is not yet in the computer's file cache; later loads are
  fast.
- PDF export needs Microsoft Edge or Chrome.
- LinkedIn collection is experimental and may be refused or rate-limited.
- The Gupy feed is unavailable upstream; jobs already collected from it stay.
- The interface is in English and Brazilian Portuguese.
- No live hosted AI provider was called during release testing: AI drafting
  and review were tested with a fake provider.

Validation: [docs/VALIDATION.md](docs/VALIDATION.md).

# v0.2.0-beta.2

Career Agent 0.2.0b2 with Resume Tailor 0.2.0b1, which did not change. It
replaces v0.2.0-beta.1. To update, extract it into a new folder and copy the
old folder's `data`, `config\*.local.yaml` and both `.env` files into it
([how](docs/INSTALL.md#updating-to-a-new-version)), then press **Recalculate
search fit** once, as described below.

## Changed: Search Fit schema 12

Tools can now earn their full Search Fit component only when the posting also
shows the work you asked for as a central duty. A partial semantic match or an
incidental mention still earns its own work points, but no longer lets common
tools such as Python, SQL or APIs carry the posting into a higher band.

- Central work is a strong semantic finding, or one of your work phrases in
  the posting's role or requirements section, or repeated in the posting.
- Without central work, the tools component is held at half, the rule that
  already applied when no work evidence was found at all.
- Measured on 175 hand-labelled postings from one real search, split before
  the rule was chosen. The rule was frozen and then scored once on 63 held-out
  postings: false positives at GOOD or above went from 15 to 6, and 25 of 29
  valid postings stayed at GOOD or above. No posting moved up a band.
- In that search's Discover list (open postings that are not ruled out or
  hidden), 1,249 postings moved from GOOD to MODERATE and 7 from MODERATE to
  WEAK. No STRONG result changed. Your own numbers depend on your search.
- The benchmark and the rules that were rejected are in
  [docs/SEMANTIC_MATCHING.md](docs/SEMANTIC_MATCHING.md#evidence-quality-2026-09-27).

### What schema 12 does not change

A check of the results after the change still found false positives among
postings that stayed GOOD: 12 of 25 sampled from that search. In 7 of those
12, a semantic finding the provider marked strong paid for work the posting
only touches. Schema 12 changes only the
arithmetic, and findings are read as before. Reducing those false positives
needs a revised semantic contract with its own benchmark.

## After updating: recalculate once

Scores stored by v0.2.0-beta.1 stay on screen after the update, and a notice
above the job list says how many were calculated by an earlier version. Press
**Recalculate search fit** in that notice. It reuses the readings and AI
findings already stored, calls no AI provider and sends nothing over the
network. On a list of about 156,000 postings it took five minutes. Until you
press it, the list shows the older scores.

## Fixed

- **Command line.** Run without `--db`, `rescore`, `serve`, `start`, `daily`
  and the other commands that resolve the personal database now use the active
  profile's database when that profile's settings are the `config` folder.
  They used to look for an old path, `data/m1d2/career.db` (`daily` used
  `data/career.db`), and `rescore --plan` created an empty database there.
  These commands now refuse a database file that does not exist instead of
  creating it. Every other command, including the collectors, `init`,
  `doctor`, `migrate` and `migrate-profile`, still defaults to
  `data/career.db`; pass `--db` to them.
  [MULTI_PROFILE.md](docs/MULTI_PROFILE.md) lists which commands do what.
- **Older scores are explained.** The status line said such scores "predate
  the filters", a message from an earlier migration. It now says they come
  from an earlier version, and the notice above the list offers the
  recalculation. It counts open postings only, the ones a recalculation
  updates.
- **Documentation.** The schema 12 counts are labelled as the Discover
  population; across every scored row, including postings ruled out by
  eligibility, they are 1,377 and 20.

## Validation

See [docs/VALIDATION.md](docs/VALIDATION.md) for this release's test counts,
installation checks and the v0.2.0-beta.1 to v0.2.0-beta.2 update test.

# v0.2.0-beta.1

Career Agent Beta with Resume Tailor Beta (0.2.0b1), for people who run it on
their own computer. It replaces v0.1.0-alpha.2. To update, extract it into a
new folder and copy the old folder's `data`, `config\*.local.yaml` and both
`.env` files into it ([how](docs/INSTALL.md#updating-to-a-new-version)); the old
folder is not changed.

## New

- **Local profiles.** One installation holds several people. Each profile has
  its own settings, role anchors, CV, evidence, scores, applications and Resume
  Tailor workspace, and a profile menu in the side bar switches between them.
  Profiles are not accounts or a security boundary.
- **Shared job catalogue.** Public postings are stored once in
  `data/shared/catalogue.db` and read by every profile. Which profile's search
  found a posting stays private to that profile. `career-agent backup
  --catalogue --profile NAME` backs it up separately from a profile.
- **Role anchors.** Optional job titles you have in mind, with a role-family
  planner, steer targeted searches. They add no Search Fit points.
- **Semantic matching (optional).** DeepSeek, or your own signed-in Claude Code
  or Codex, reads selected postings and quotes which parts of your search they
  support. Career Agent checks every quote and does the scoring. DeepSeek runs
  show an estimate and stop at a budget.
- **LinkedIn via JobSpy (experimental).** Off by default and turned on per
  profile after a warning. Bounded searches from role anchors and work phrases,
  no sign-in, and a refusal ends the run and waits a day.
- **Local model reading.** `qwen3:4b` through Ollama reads one posting in the
  background, streamed and cancellable, with a six-minute limit. Only local
  Ollama addresses are accepted, and the reading never changes Search Fit.
- **Source health.** Settings & Sources shows each source's last success and
  whether it is due (a day old), stale (three days), refused or failing.
  **Refresh due sources** runs only the due ones.
- **GOOD + STRONG export.** Table view saves the current GOOD and STRONG
  results as a CSV file.
- **Coverage.** An ATS board registry, employer board discovery from
  aggregator postings, and Himalayas searches built from your search intent.
- **Install guide.** [docs/INSTALL.md](docs/INSTALL.md) covers installing with
  Claude Code or Codex, installing by hand on Windows, macOS and Linux, backups,
  updating, troubleshooting and uninstalling.

## Changed

- **Career Agent and Resume Tailor share the active profile.** Resume Tailor
  opens on the posting you came from, lists your tracked jobs and changes a
  status through Career Agent. Confirmed Career Profile statements move into
  it only when you ask. Base resumes can be uploaded as PDF, Word or Markdown.
- **"To apply" is merged into "Interested".**
- **Seniority.** A posting that does not state a level is scored as mid-level
  (Pleno), the same as a stated mid-level posting.
- **Posting completeness** (formerly Posting detail) is reported beside Search
  Fit and never changes it.
- **Discover and onboarding.** A search box in the toolbar, a simpler table,
  a new side bar and a ten-step setup that saves each answer as you go.
- **Career Profile and Evidence.** A CV is read as companies, roles and dates
  before any statement is proposed, and an import can be archived or deleted.
  Profile has one Experience view edited in place; Evidence shows projects,
  achievements and certifications as cards; Documents holds the imports.
  Skills can be entered several at a time and are read from more CV layouts.
- **Work model** preferences (remote, hybrid, on-site) now count in Search Fit
  and can narrow Discover.
- `career-agent cv-import --accept-all` was removed: each proposal is confirmed
  one at a time, as in the app.
- The launcher's port-conflict advice names `Start-Career-Agent.cmd`, because
  Windows blocks the `.ps1` file from a downloaded ZIP, and suggests the demo
  or another profile, since one profile cannot be open twice.
- The first-run privacy line says "Your answers stay on this computer" instead
  of "Everything stays on this computer", which was not true once collection or
  an optional provider is used.
- The source archive now extracts into a `Career-Agent-v0.2.0-beta.1` folder.

## Fixed

- Local HTTP server: a request refused before its body was read left that
  body on the open connection, where it was parsed as a second request that
  skipped the Host, Origin and JSON checks. Such a connection now closes, and
  ambiguous request lengths are refused.
- Eligibility: a posting whose stated region contains your country, but which
  you did not select as a target, is now unknown instead of "not eligible".
- Configuration files are parsed with libyaml's safe loader.
- A Search Fit recalculation that stopped because its process died says so and
  can continue.
- An installation opened through the launcher now migrates its database to the
  current schema before starting.
- Resume Tailor refuses upload files whose extension, type and content
  disagree, and duplicate base resumes are cleaned up.
- Resume Tailor's error messages are shown in English or Brazilian Portuguese.

## Known limitations

- Windows 11 is the only platform tested for this release.
- A manual review found GOOD Search Fit results supported mainly by generic
  work phrases. Scoring is unchanged until an evidence-quality benchmark
  exists.
- LinkedIn may refuse or rate-limit the experimental source.
- `career-agent backup` needs `--profile NAME` (also with `--catalogue`);
  without it, it looks for a database at an older default location and stops
  with "no database".
- Resume Tailor's interface is in English.
- PDF export needs Word or LibreOffice. No live hosted AI provider was called
  in release testing.

## Validation and build identity

See [docs/VALIDATION.md](docs/VALIDATION.md) for the test counts and the
install checks. The Windows ZIP and the source archive are made with
`git archive` from the tagged commit; `BUILD_ID` in each holds that commit, and
`SHA256SUMS.txt` is attached to the release.
