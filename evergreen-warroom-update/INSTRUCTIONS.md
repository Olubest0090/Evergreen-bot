# Manual War Room Feature (Kali's request)

## What was added

New file: `cogs/manual_warroom.py`

### Commands

**`/warroom open`**
- Paste enemy nation link / ID / name
- Bot creates a private war channel
- Automatically picks up to 3 eligible members (linked + under 2 active wars + decent score range)
- Gives them access, pings them in the channel, and DMs them
- Pins an info embed

**`/warroom mass`**
- Paste enemy alliance link / ID / name
- Bot creates multiple war rooms (one per enemy nation)
- Assigns members automatically (max 2 wars per person)
- Skips people who already have 2+ wars
- Pings + DMs everyone assigned
- You can limit max rooms and members per room

---

## How to install

1. Unzip this folder into your Evergreen-bot repo root
2. Make sure the new file is at: `cogs/manual_warroom.py`
3. Edit `bot.py` and add the cog to the list:

```python
INITIAL_COGS = (
    "cogs.govrole",
    "cogs.link",
    "cogs.alerts",
    "cogs.coalitions",
    "cogs.warroom",
    "cogs.manual_warroom",   # ← ADD THIS LINE
    "cogs.counter",
    "cogs.raid",
    "cogs.ai",
    "cogs.waradvisor",
    "cogs.simulate",
    "cogs.sphere",
    "cogs.reminders",
    "cogs.tickets",
    "cogs.audit",
)
```

4. Commit and push:

```bash
git add cogs/manual_warroom.py bot.py
git commit -m "Add /warroom open and /warroom mass (manual assignment + DMs)"
git push
```

5. Restart the bot (or it will load on next deploy)

---

## Notes

- It reuses the existing `war_rooms` table so rooms created this way still show up in the normal warroom system.
- Members must already be `/link`ed.
- People with 2 or more active wars are automatically skipped.
- Score range preference is soft (it still assigns someone if no perfect match exists).
