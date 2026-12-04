# Conflicts and war performance tracking (phase 1)

Branch: `feature/conflicts-war-tracking`. Additive only: one new cog, three new tables,
one line added to `bot.py`. No existing command, table or loop was changed.

## Deploy

1. Run `database/migrations/004_conflicts_war_records.sql` in the Supabase SQL Editor
   (safe to run twice). No environment variables are added.
2. Merge the branch (or point Render at it) and redeploy.
3. Check the log for `Loaded cog: cogs.conflicts`. If the cog fails to load, the rest of
   the bot still starts (existing behaviour of `bot.py`).
4. Rollback: remove `"cogs.conflicts"` from `INITIAL_COGS` in `bot.py`. The tables can stay.

## Commands (officers only: Military Affairs role from `/govrole`, or Administrator)

| Command | What it does |
|---|---|
| `/conflict create name start_date [description] [draft]` | Register a conflict. Dates are day first: `03/12/2026` is 3 December 2026. |
| `/conflict addalliance conflict alliance_id role` | Role: friendly, allied, enemy, neutral. Attaches matching wars already recorded. |
| `/conflict removealliance conflict alliance_id` | Remove an alliance from a conflict. |
| `/conflict list [status]` | List conflicts (archived hidden by default). |
| `/conflict info conflict` | Details, alliances by role, recorded war counts. |
| `/conflict activate` / `close [end_date]` / `archive` | Lifecycle: draft, active, completed, archived. Records are never deleted. |
| `/conflict stats [conflict]` | Same as `/warstats conflict`. |
| `/warstats conflict [conflict]` | Leave empty to pick from a dropdown. |
| `/warstats alliance alliance_id [conflict]` | One alliance across recorded wars. |
| `/warstats nation nation_id [conflict]` | One nation across recorded wars. |
| `/warstats history [conflict] [limit]` | Most recent recorded wars. |
| `/warstats leaderboard category [conflict] [min_wars]` | Top nations. Win percentage needs `min_wars` completed wars (default 5). |

## How wars are recorded

- Every cycle (90 s) the recorder reads the same cached active-war lists the alert loop
  uses (main alliance, opted-in allies, `/alerts addalliance` alliances). No extra API
  calls for discovery.
- A war is stored once, keyed by `(guild_id, war_id)`. Restarts and repeated polling
  cannot duplicate it.
- A war is attached to a conflict when one side is friendly/allied and the other is an
  enemy in an ACTIVE conflict, and the bot first saw it inside the conflict's dates.
- When a war has been missing from the API for two cycles, the bot reads its attack log
  once (max 4 wars per cycle, with backoff). It only closes the war if the log proves it
  ended (victory attack, peace attack, or no turns left). Otherwise it stays active.
- If the attack log cannot be read after about 10 hours of retries, the war is closed as
  `unavailable` with no numbers. Nothing is filled with zeros or estimates.

## What the numbers mean

- Damage = value of infrastructure destroyed (`infra_destroyed_value`), from the attack log.
- Net damage = damage dealt - damage received.
- Units destroyed/lost = raw casualty counts, all unit types together.
- Net money result is PARTIAL: money looted - money stolen from us - infrastructure value lost.
  It does not include military replacement cost, resource loot (the `loot_info` text is not
  parsed) or rebuild cost beyond infrastructure value. Nothing is estimated in phase 1.
- Damage and money cover COMPLETED wars only. Ongoing wars are counted in the war totals
  but add no damage until they end.
- Coverage starts when the bot first saw each war. Locutus data is not integrated and is
  never mixed into these figures.

## Not in phase 1

Locutus retrieval, interim damage for ongoing wars, estimated rebuild costs,
`war_performance_snapshots`, alliance watchlist/snapshots, the dashboard, intelligence
alerts. Those are phases 2 to 4.

## Tests

```
python tests/test_war_math.py
python tests/test_war_records.py
python tests/test_conflicts_recorder.py
```

The recorder test uses a fake database and fake API client. It does not talk to Discord or
Supabase. Discord and Supabase integration must be checked on a live deploy.
