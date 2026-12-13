# Evergreen Academy — installation package

## What is included
- `cogs/academy.py`: `/academy home`, `/academy study`, `/academy exam`, `/academy policy`.
- `/academy-admin add-subject` and `/academy-admin add-question` for IA-managed content.
- IA review message with a Grade button and a private grading modal.
- `utils/academy_database.py`: isolated Supabase REST helpers, reusing the bot's initialized database session.
- `database/migrations/003_academy.sql`: creates only `academy_*` tables.

## Important configuration
This feature is for the MAIN Evergreen Alliance Discord server.
- Exam submission channel: `1581764993341456677`.
- The existing Milcom knowledge channel is the source of study material for the main server.
- The bot needs access to read the configured knowledge channel.
- The main server must have its IA role registered with the existing `/govrole set` command (Internal Affairs / IA).
- The bot must be able to send messages in the IA submission channel.

Set these Render environment variables:
- `ACADEMY_SUBMISSION_CHANNEL_ID=1581764993341456677`
- `AI_KNOWLEDGE_CHANNEL_ID=<existing Milcom knowledge channel ID>`
- `ACADEMY_KNOWLEDGE_GUILD_ID=<Milcom server guild ID>`
- Existing `AI_KNOWLEDGE_SHARE_GUILDS` must include the MAIN Evergreen server ID for the AI feature's current sharing policy. The Academy study command reads the knowledge rows from `ACADEMY_KNOWLEDGE_GUILD_ID` directly.
- Optional: `ACADEMY_QUESTION_COUNT=10`

## Install steps
1. Back up the current bot repository.
2. Copy `cogs/academy.py` into the repository's `cogs/` folder.
3. Copy `utils/academy_database.py` into `utils/`.
4. Add this entry to `INITIAL_COGS` in `bot.py`:
   `    "cogs.academy",`
   Do not replace `bot.py` with a file from this package.
5. Run `database/migrations/003_academy.sql` in the Supabase SQL editor.
6. Set the Render environment variables listed above.
7. Confirm `/govrole list` in the MAIN Evergreen server shows the IA role. If not, run `/govrole set` there and choose Internal Affairs.
8. Deploy only after reviewing the diff and approving it.

## Admin content setup
1. `/academy-admin add-subject name:<subject> description:<description>`
2. Use the returned subject ID in `/academy-admin add-question`.
3. Correct option is A, B, C, or D. Leave option C/D empty if not needed.
4. Questions are stored in Supabase, not hardcoded into Python.

## Exam behaviour
- Multiple-choice questions are randomized and limited by `ACADEMY_QUESTION_COUNT`.
- Objective answers receive a provisional auto-score. The IA reviewer assigns the final score and feedback.
- A submission is not marked as passed or failed. No pass threshold was supplied.
- The $250m Saplings bank requirement is shown in `/academy policy`; the bot does not pretend it can verify a player's bank balance. IA should verify eligibility before treating an exam as a Bloom test.
- The exam is submitted to the configured IA channel and the member receives final feedback by DM.
- Free-response questions, timed exams, retakes, progress dashboards, and automatic Bloom promotion are not implemented in this first version.

## Validation
Run:
`python -m compileall cogs/academy.py utils/academy_database.py`
Then restart on a test/staging instance first. Do not deploy to production until IA role, channel, knowledge-source access, and migration are verified.
