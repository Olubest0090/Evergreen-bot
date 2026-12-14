# Recruit + configure (accept applicants)

## What you get

| Command | Who | Does |
|---------|-----|------|
| `/configure set` / `/configure list` | Admin | `main_server_id`, `milcom_guild_id`, `alliance_website_url`, `milcom_invite_url` |
| `/accept applicant:` | Steward **or** registered IA (`/govrole`) or Admin | In-game accept (best effort), Sapling + city role on main, Evergreenite on milcom, member room under city category, post website + milcom invite **in the room**, delete interview ticket |

Background (every 30 min):

- In alliance → keep Sapling (or Bloom), city-range role, Evergreenite
- Left alliance → remove those roles on main + milcom
- Vacation mode → move room to **Members VM**, remove Evergreenite only

## Roles the bot looks for (by name)

- Main: **Sapling** / Saplings, **Bloom**, city roles like `C1-10`
- Milcom: **Evergreenite**
- Staff for `/accept`: **Steward** or IA from `/govrole set`

## Install

```bash
cd ~/Evergreen-bot   # or your clone path

# 1) Unpack
unzip -o ~/storage/downloads/evergreen-recruit.zip -d /tmp/evergreen-recruit
# or: unzip -o evergreen-recruit.zip -d /tmp/evergreen-recruit

cp /tmp/evergreen-recruit/cogs/configure.py cogs/
cp /tmp/evergreen-recruit/cogs/recruit.py cogs/
cp /tmp/evergreen-recruit/utils/guild_settings.py utils/
cp /tmp/evergreen-recruit/utils/pw_accept.py utils/
cp /tmp/evergreen-recruit/database/migrations/006_guild_settings.sql database/migrations/
mkdir -p docs && cp /tmp/evergreen-recruit/docs/RECRUIT.md docs/

# 2) Register cogs in bot.py — add to INITIAL_COGS tuple:
#    "cogs.configure",
#    "cogs.recruit",

# 3) Supabase: paste and run 006_guild_settings.sql

# 4) Optional env fallbacks (or use /configure after deploy):
#    MILCOM_GUILD_ID=
#    ALLIANCE_WEBSITE_URL=
#    MILCOM_INVITE_URL=
#    GUILD_ID=   # main server (already used)

python -m py_compile cogs/configure.py cogs/recruit.py utils/guild_settings.py utils/pw_accept.py && echo OK
```

### bot.py edit

In `INITIAL_COGS`, add:

```python
    "cogs.configure",
    "cogs.recruit",
```

### After deploy

```
/configure set key:milcom_guild_id value:YOUR_MILCOM_SERVER_ID
/configure set key:alliance_website_url value:https://...
/configure set key:milcom_invite_url value:https://discord.gg/...
/configure set key:main_server_id value:YOUR_MAIN_SERVER_ID
/configure list
```

Then test `/accept` inside an interview ticket (or with `applicant:@user`).

## In-game accept

Uses `PNW_API_KEY` (leader key). Tries GraphQL mutations, then a form fallback, then verifies `alliance_position`. If the game API rejects the mutation names, Discord steps still complete and the reply tells you to accept on the alliance panel once.

## Push

```bash
git add cogs/configure.py cogs/recruit.py utils/guild_settings.py utils/pw_accept.py \
        database/migrations/006_guild_settings.sql docs/RECRUIT.md bot.py
git commit -m "Add /accept applicant, /configure, role sync and VM room moves"
git push
```
