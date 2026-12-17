EVERGREEN FEDERAL SPHERE — FIRST IMPLEMENTATION PACKAGE

WHAT THIS ADDS
- /sphere alliance add <alliance>: find an alliance by P&W name or ID and register it.
- /sphere alliance remove <alliance_id>: deactivate it without deleting history.
- /sphere alliance list: list active registered alliances.
- /sphere channel <channel_type> <channel>: configure offensive, defensive, or spy channel.
- /sphere status: show registered alliances and configured channels.
- Background monitor: checks registered alliance wars and member spy-count changes.

IMPORTANT: APPLY THE DATABASE MIGRATION BEFORE DEPLOYING THE CODE.

1. Open the Supabase project used by Evergreen.
2. Open SQL Editor.
3. Run database/migrations/001_federal_sphere.sql.
4. Confirm the four tables exist: sphere_alliances, sphere_config, sphere_wars,
   sphere_spy_tracking.
5. Back up the current GitHub main branch or create a working branch.
6. Replace bot.py with the included bot.py.
7. Add cogs/sphere.py and utils/sphere_db.py at those exact paths.
8. Deploy/restart the bot.
9. Configure channels with /sphere channel:
   - Offensive wars -> your offensive war channel
   - Defensive wars -> your defensive war channel
   - Spy activity -> your spy channel
10. Register each sphere alliance using /sphere alliance add and its P&W alliance ID.
11. Verify using /sphere alliance list and /sphere status.

MONITORING BEHAVIOR
- Poll interval: 120 seconds.
- Active war data uses the existing P&W client's approximately 100-second cache.
- War alerts are recorded per Discord guild, sphere alliance, and war ID.
- Spy monitoring establishes a baseline on first observation. A later decrease in
  a nation's reported spy count creates a notification. This is a signal only; the
  P&W data does not identify the attacker or prove which operation caused it.
- Failed Discord sends are not marked as delivered, so the monitor can retry.
- Removing an alliance is a soft deactivation; historical rows are preserved.

LIMITATIONS OF THIS FIRST CUT
- Sphere monitoring currently operates in each Discord guild where the bot is
  installed and where alliances are registered. It is not yet a cross-server
  shared federal control plane.
- Spy alerts detect reported spy-count decreases, not the identity of spy attackers.
- The first pass sends one notification per newly observed alliance/war record.
- This package does not change existing Evergreen alert behavior.

ROLLBACK
- Remove "cogs.sphere" from INITIAL_COGS in bot.py and restore the previous bot.py.
- The new database tables can remain in place; they do not affect existing features.
