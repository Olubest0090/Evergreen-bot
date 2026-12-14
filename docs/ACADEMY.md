# Evergreen Academy (v2)

Study, exams, IA grading and an AI tutor, inside the existing Evergreen-bot.

## What changed in the repo

| File | Change |
|---|---|
| `cogs/academy.py` | **REPLACES the existing file.** Already listed in `INITIAL_COGS`, so `bot.py` is NOT changed. |
| `utils/academy_db.py` | new (database layer, `acad_*` tables) |
| `utils/academy_logic.py` | new (pure helpers, unit tested) |
| `utils/academy_ui.py` | new (exam screens, submission, IA grading panel) |
| `database/migrations/005_academy.sql` | new migration |
| `tests/test_academy_logic.py`, `tests/test_academy_db.py` | new tests |

Left in place, no longer used: `utils/academy_database.py` and the three older, empty tables
`academy_subjects`, `academy_questions`, `academy_submissions`. Nothing reads them any more. Delete
them later only if you want to.

## Member commands (all private)
`/academy home` dashboard · `/academy study` · `/academy documents` · `/academy ask` ·
`/academy exam` · `/academy progress` · `/academy policy` (kept from the old cog, text unchanged).
Discord cannot run a bare group name, so the dashboard is `/academy home`.

## Staff commands (`/academy-admin`)
IA role (from `/govrole`) or Administrator: `add-subject`, `subject-toggle`, `material-add`,
`material-toggle`, `add-question`, `question-list`, `question-toggle`, `exam-create`,
`exam-add-question`, `exam-remove-question`, `exam-toggle`, `exam-list`, `grading`.
Administrator only: `settings` (IA channel) and `seed` (starter content).

## Install (Termux)
```
cd ~/Evergreen-bot            # your repo folder
unzip -o ~/storage/downloads/evergreen-academy.zip -d ~/academy_pkg
cp ~/academy_pkg/cogs/academy.py cogs/academy.py
cp ~/academy_pkg/utils/academy_*.py utils/
cp ~/academy_pkg/database/migrations/005_academy.sql database/migrations/
cp ~/academy_pkg/docs/ACADEMY.md docs/
mkdir -p tests && cp ~/academy_pkg/tests/test_academy_*.py tests/
python -m py_compile cogs/academy.py utils/academy_db.py utils/academy_logic.py utils/academy_ui.py && echo OK
python -m unittest tests.test_academy_logic tests.test_academy_db
git add cogs/academy.py utils/academy_*.py database/migrations/005_academy.sql docs/ACADEMY.md tests/test_academy_*.py
```
(Do not `git push` until you have run the SQL below and are ready. The new cog needs the new tables.)

## Supabase
Paste `005_academy.sql` into the SQL Editor and run it once, then run the VERIFY queries at the
bottom: 11 `acad_*` tables, all with RLS on, and the `econ_` table count unchanged (24 today).

## Environment variables
Nothing is required. Optional:
* `ACADEMY_GUILD_IDS` — comma list of servers where Academy works. Default: the Evergreen main
  server id already used by `AI_KNOWLEDGE_SHARE_GUILDS`.
* `ACADEMY_SUBMISSION_CHANNEL_ID` — same variable the old cog used. Now only a fallback for the IA
  channel; `/academy-admin settings` wins. `ACADEMY_KNOWLEDGE_GUILD_ID` and `ACADEMY_QUESTION_COUNT`
  are no longer used.

## Discord setup (once, in the main server)
1. `/govrole` — register the IA role (the database has **no** roles registered right now, so until
   you do, only Administrators can grade).
2. `/academy-admin settings` — pick the private IA channel (refuses a channel @everyone can see,
   because submissions include answer keys). Until you do, the old channel id is used.
3. `/academy-admin seed` — loads 9 subjects, the 7 curriculum questions and a **hidden** exam.
4. `/academy-admin material-add` — add each approved guide link under a subject, marking it
   Official / Mechanics / Community. Also keep posting the same links in the AI knowledge channel
   so the tutor can read them.
5. Government reviews the marking guidance, then `/academy-admin exam-toggle` opens the exam.

## How it protects things
* Every exam screen is private (ephemeral) and checks the user id on each click; the database
  also refuses answers from anyone but the session owner.
* Questions are copied into the session when it starts, so later edits never change an attempt.
* Members' reads never select the answer key or guidance.
* Submit is a single conditional database update: a double click or two devices cannot submit twice.
  A second unique constraint allows only one submission per session.
* Only the first IA to finish grading wins; the grading history is append-only (`acad_grades`).
* MCQ/true-false are auto-marked only as a suggestion that IA can change. Nothing ever declares
  a member graduated or qualified; the result DM says so.
* The tutor only states Evergreen rules from documents you marked Official.

## Testing (what was and was not run)
Run here: Python 3.12 compile of all four modules; 35 unit tests (pure logic + the database layer
against an in-memory fake that enforces the two uniqueness rules, including 5 racing submits and
3 racing graders); an import-time smoke test with stand-in `discord` classes; a live read-only
check of the Supabase table list.
**Not run:** the Discord screens themselves (buttons, modals, DMs, IA channel posts), the AI tutor,
and the SQL migration. discord.py and the network were not available in the build sandbox. Do a
test-server pass first (checklist below).

Test-server checklist: seed → settings → toggle exam on → take it with an alt account (answer,
go back, close Discord, reopen `/academy exam` to resume) → submit → press Submit twice quickly →
grade as IA (full / zero / partial+feedback) → finish → member DM arrives → `/academy progress`
shows the score → try grading as a non-IA account (must refuse) → restart the bot, then press
"Open grading panel" on an old submission (must still work) → `/academy ask what is MMR`.

## Known limitations
* Written answers are capped at 3,500 characters (Discord) and exams at 25 questions.
* No timer and no randomised question order yet.
* The tutor reads the existing guide index, which cuts source labels at 80 characters. Links shown
  for catalogued materials are always whole; uncatalogued ones are shown only if they are short.
* A member's DM can fail if their DMs are closed; IA is told, and the result is in `/academy progress`.
* Old (empty) tables and `utils/academy_database.py` are unused leftovers.
* `econ_grants` still has Row Level Security off (Supabase warning). It is in the optional
  `003_econ_grants_rls_OPTIONAL.sql`; this package does not touch it.

## Decisions Evergreen government still has to make
1. Is the **$250,000,000** bank requirement in `/academy policy` current, and is it the "saved
   before graduating from Saplings" figure (curriculum Q4)?
2. The official duties of IA, EA, FA and MA (Q5) and Evergreen's actual MMR (Q3). Both should come
   from approved documents, which must be added as Official materials.
3. May IA award partial marks and request resubmissions? (Both are built in.) Can members retake
   a graded exam? (Default no; set per exam with `allow_retake`.)
4. Pass mark and what passing leads to (the system never decides that).
