"""
Member rooms and activity check (built for the Evergreen MAIN server).

/memberrooms sync [alliance_id] [dry_run]
    Creates one private channel per alliance member, grouped into categories
    by city count: "Members C1-10", "Members C11-20", and so on. Each channel
    is visible to the member, the bot, and the Coordinator role plus every
    role ranked above it. Safe to run again: it skips channels that already
    exist, moves a channel when a member's city count crosses into another
    bracket, and archives then deletes channels of nations that are no longer in the
    alliance.

Automatic clean-up
    Every 30 minutes the bot archives (transcript → #archive-room) then removes
    member channels whose nation left the alliance, or whose owner left the
    Discord server. Leaving Discord also archives then deletes immediately.

/activity check [days=5] [alliance_id]
    Pings every linked member who has not logged in to Politics & War for
    `days` or more, and lists inactive members that have no Discord link.

No database is used. A member channel is recognised by its topic:
    evergreen-member:<nation id>:<discord id>:<alliance id>
so nothing needs to be stored or migrated.
"""

import asyncio
import os
import re
from datetime import datetime, timezone
from io import BytesIO
from typing import Optional

import discord
from discord import app_commands
from discord.ext import commands, tasks

from utils import database, embeds
from utils.guild_settings import resolve_alliance_id as shared_resolve_alliance_id

TOPIC_PREFIX = "evergreen-member:"
TOPIC_RE = re.compile(r"^evergreen-member:(\d+):(\d+):(\d+)$")
CATEGORY_PREFIX = "Members "
BRACKET_SIZE = 10
# Discord allows 50 channels per category; stay a little under it.
CATEGORY_SOFT_LIMIT = 48
CREATE_DELAY_SECONDS = 1.2
SWEEP_MINUTES = 30
DEFAULT_INACTIVE_DAYS = 5
# "Coordinator and higher": every role ranked at or above this one gets access.
ANCHOR_ROLE_KEY = "coordinator"
# alliance_position values that are not real members.
EXCLUDED_POSITIONS = {"APPLICANT", "NOALLIANCE"}


# --------------------------------------------------------------------------
# Helpers
# --------------------------------------------------------------------------

def _key(text: str) -> str:
    return re.sub(r"[^a-z0-9]", "", text.lower())


def bracket_for(num_cities: int) -> str:
    n = max(1, int(num_cities))
    low = ((n - 1) // BRACKET_SIZE) * BRACKET_SIZE + 1
    return f"C{low}-{low + BRACKET_SIZE - 1}"


def parse_topic(topic: Optional[str]):
    """Returns (nation_id, discord_id, alliance_id) or None."""
    match = TOPIC_RE.match(topic or "")
    if not match:
        return None
    return int(match.group(1)), int(match.group(2)), int(match.group(3))


def label_of(category: Optional[discord.CategoryChannel]) -> Optional[str]:
    """'Members C11-20 (2)' -> 'C11-20'."""
    if category is None or not category.name.startswith(CATEGORY_PREFIX):
        return None
    rest = category.name[len(CATEGORY_PREFIX):]
    return re.sub(r"\s*\(\d+\)$", "", rest).strip()


def channel_name(nation_name: str, nation_id: int) -> str:
    clean = re.sub(r"[^a-z0-9-]+", "-", (nation_name or "").lower()).strip("-")[:80]
    return clean or f"nation-{nation_id}"


def days_inactive(last_active) -> Optional[float]:
    if not last_active:
        return None
    text = str(last_active).strip().replace("Z", "+00:00").replace(" ", "T", 1)
    try:
        when = datetime.fromisoformat(text)
    except ValueError:
        return None
    if when.tzinfo is None:
        when = when.replace(tzinfo=timezone.utc)
    return (datetime.now(timezone.utc) - when).total_seconds() / 86400


def real_members(nations: list[dict]) -> list[dict]:
    return [
        n for n in nations
        if (n.get("alliance_position") or "").upper() not in EXCLUDED_POSITIONS
    ]


def staff_roles(guild: discord.Guild) -> Optional[list[discord.Role]]:
    """Coordinator and every role above it (bot/integration roles excluded)."""
    anchor = next((r for r in guild.roles if _key(r.name) == ANCHOR_ROLE_KEY), None)
    if anchor is None:
        return None
    return [
        r for r in guild.roles
        if r.position >= anchor.position and not r.is_default() and not r.managed
    ]


async def resolve_alliance_id(guild: discord.Guild, override: Optional[int] = None) -> Optional[int]:
    if override:
        return int(override)
    # Channels the bot already made remember their alliance.
    for ch in guild.text_channels:
        parsed = parse_topic(ch.topic)
        if parsed:
            return parsed[2]
    return await shared_resolve_alliance_id(guild.id)


async def find_discord_member(guild: discord.Guild, nation: dict):
    """Returns the guild member for a nation, or None.

    Uses the /register link first, then falls back to the Discord name the
    player typed in their in-game nation settings.
    """
    member = None
    try:
        discord_id = await database.get_discord_id_for_nation(int(nation["id"]))
    except Exception as e:
        print(f"[member_rooms] link lookup failed for nation {nation.get('id')}: {e}")
        discord_id = None

    if discord_id:
        member = guild.get_member(int(discord_id))
        if member is None:
            try:
                member = await guild.fetch_member(int(discord_id))
            except discord.HTTPException:
                member = None

    if member is None:
        tag = (nation.get("discord") or "").strip()
        if tag:
            member = guild.get_member_named(tag)
    return member


# --------------------------------------------------------------------------
# Cog
# --------------------------------------------------------------------------


# --------------------------------------------------------------------------
# Archive helpers (same style as recruit.py interview archive)
# --------------------------------------------------------------------------

async def _find_archive_room(guild: discord.Guild) -> discord.TextChannel | None:
    for ch in guild.text_channels:
        key = re.sub(r"[^a-z0-9]", "", ch.name.lower())
        if key in ("archiveroom", "archive"):
            return ch
    return None


def _resolve_mentions(content: str, guild: discord.Guild | None) -> str:
    if not content or not guild:
        return content or ""

    def user_repl(m: re.Match) -> str:
        uid = int(m.group(1))
        member = guild.get_member(uid)
        return f"@{member.display_name}" if member else f"@user:{uid}"

    def role_repl(m: re.Match) -> str:
        rid = int(m.group(1))
        role = guild.get_role(rid)
        return f"@{role.name}" if role else f"@role:{rid}"

    def channel_repl(m: re.Match) -> str:
        cid = int(m.group(1))
        ch = guild.get_channel(cid)
        return f"#{ch.name}" if ch else f"#channel:{cid}"

    content = re.sub(r"<@!?(\d+)>", user_repl, content)
    content = re.sub(r"<@&(\d+)>", role_repl, content)
    content = re.sub(r"<#(\d+)>", channel_repl, content)
    return content


async def _build_transcript(channel: discord.TextChannel) -> tuple[str, list[discord.Attachment]]:
    guild = channel.guild
    lines = [
        f"Transcript — #{channel.name}",
        f"Channel ID: {channel.id}",
        f"Created: {channel.created_at.strftime('%Y-%m-%d %H:%M UTC') if channel.created_at else 'unknown'}",
        "─" * 50,
        "",
    ]
    image_attachments: list[discord.Attachment] = []
    messages = [m async for m in channel.history(limit=None, oldest_first=True)]
    for msg in messages:
        ts = msg.created_at.strftime("%Y-%m-%d %H:%M")
        author = msg.author.display_name if msg.author else "Unknown"
        content = _resolve_mentions(msg.content or "", guild)
        file_notes = []
        for a in msg.attachments:
            is_image = (a.content_type or "").startswith("image/") or a.filename.lower().endswith(
                (".png", ".jpg", ".jpeg", ".gif", ".webp")
            )
            if is_image:
                image_attachments.append(a)
                file_notes.append(f"[image: {a.filename}]")
            else:
                file_notes.append(f"[file: {a.filename}]")
        if file_notes:
            content = (content + " " + " ".join(file_notes)).strip()
        if msg.embeds:
            content = (content + f" [{len(msg.embeds)} embed(s)]").strip()
        if not content.strip() and not msg.attachments and not msg.embeds:
            content = "(no text / possibly deleted content)"
        lines.append(f"[{ts}] {author}")
        lines.append(content if content.strip() else "(no text)")
        lines.append("")
    lines.append("─" * 50)
    lines.append(f"Total messages: {len(messages)}")
    if image_attachments:
        lines.append(f"Images attached to this archive: {len(image_attachments)}")
    return "\n".join(lines), image_attachments


async def _archive_then_delete(
    channel: discord.TextChannel,
    reason: str,
    *,
    header: str | None = None,
) -> bool:
    """
    Save transcript (+ images) to #archive-room, then delete the channel.
    Returns True if the channel was deleted.
    """
    guild = channel.guild
    archive_room = await _find_archive_room(guild)
    try:
        transcript, images = await _build_transcript(channel)
        if archive_room:
            files: list[discord.File] = [
                discord.File(BytesIO(transcript.encode("utf-8")), filename=f"member-{channel.name}-{channel.id}.txt")
            ]
            for i, att in enumerate(images[:8]):
                try:
                    img_bytes = await att.read()
                    files.append(discord.File(BytesIO(img_bytes), filename=f"{i+1}_{att.filename}"))
                except Exception as e:
                    print(f"[member_rooms] could not re-upload {att.filename}: {e}")
            await archive_room.send(
                content=header
                or (
                    f"📁 **Member room archived**\n"
                    f"Channel: `#{channel.name}`\n"
                    f"Reason: {reason}"
                ),
                files=files,
                allowed_mentions=discord.AllowedMentions.none(),
            )
        else:
            print(f"[member_rooms] no #archive-room — deleting #{channel.name} without transcript")
    except Exception as e:
        print(f"[member_rooms] archive failed for #{channel.name}: {e}")

    try:
        await channel.delete(reason=reason)
        return True
    except discord.NotFound:
        return True
    except discord.HTTPException as e:
        print(f"[member_rooms] could not delete #{channel.name}: {e}")
        return False



class MemberRooms(commands.Cog):
    def __init__(self, bot: commands.Bot):
        self.bot = bot
        self._locks: dict[int, asyncio.Lock] = {}
        self.sweep_loop.start()

    def cog_unload(self):
        self.sweep_loop.cancel()

    memberrooms_group = app_commands.Group(
        name="memberrooms",
        description="Private channel per alliance member, grouped by city count",
        default_permissions=discord.Permissions(manage_channels=True),
        guild_only=True,
    )
    activity_group = app_commands.Group(
        name="activity",
        description="Alliance activity tools",
        default_permissions=discord.Permissions(manage_messages=True),
        guild_only=True,
    )

    # ------------------------------------------------------------------
    # /memberrooms sync
    # ------------------------------------------------------------------

    @memberrooms_group.command(
        name="sync",
        description="Create/refresh a private channel for every alliance member",
    )
    @app_commands.describe(
        alliance_id="Alliance ID (only needed the first time if I can't find it)",
        dry_run="Only show what would change, don't touch any channels",
    )
    async def sync(
        self,
        interaction: discord.Interaction,
        alliance_id: Optional[int] = None,
        dry_run: bool = False,
    ):
        guild = interaction.guild
        lock = self._locks.setdefault(guild.id, asyncio.Lock())
        if lock.locked():
            return await interaction.response.send_message(
                "A member room sync is already running here. Wait for it to finish.",
                ephemeral=True,
            )
        await interaction.response.defer(thinking=True)
        async with lock:
            try:
                embed = await self._sync(guild, alliance_id, dry_run, interaction.user)
            except RuntimeError as e:
                return await interaction.followup.send(embed=embeds.error("Member rooms", str(e)))
            except Exception as e:
                import traceback

                traceback.print_exc()
                return await interaction.followup.send(
                    embed=embeds.error("Member rooms failed", str(e)[:300])
                )
        await interaction.followup.send(embed=embed)

    async def _category_for(self, guild: discord.Guild, label: str, counts: dict[int, int]) -> discord.CategoryChannel:
        base = f"{CATEGORY_PREFIX}{label}"
        pattern = re.compile(rf"^{re.escape(base)}(?: \(\d+\))?$")
        cats = sorted((c for c in guild.categories if pattern.match(c.name)), key=lambda c: c.name)
        for cat in cats:
            counts.setdefault(cat.id, len(cat.channels))
            if counts[cat.id] < CATEGORY_SOFT_LIMIT:
                return cat
        name = base if not cats else f"{base} ({len(cats) + 1})"
        cat = await guild.create_category(name, reason="Member rooms")
        counts[cat.id] = 0
        return cat

    async def _sync(self, guild: discord.Guild, alliance_override, dry_run: bool, user) -> discord.Embed:
        me = guild.me.guild_permissions
        if not (me.administrator or (me.manage_channels and me.manage_roles)):
            raise RuntimeError(
                "I need the **Manage Channels** and **Manage Roles** permissions in this server "
                "to create private channels."
            )

        alliance_id = await resolve_alliance_id(guild, alliance_override)
        if not alliance_id:
            raise RuntimeError(
                "I don't know the alliance ID for this server yet. "
                "Run again with `alliance_id:<id>`."
            )

        roles = staff_roles(guild)
        if not roles:
            raise RuntimeError("I couldn't find the **Coordinator** role in this server.")

        nations = real_members(await self.bot.pw_client.get_alliance_members(alliance_id))
        if not nations:
            raise RuntimeError(
                "The Politics & War API returned no members, so I stopped instead of "
                "changing anything."
            )

        existing: dict[int, tuple[discord.TextChannel, tuple]] = {}
        for ch in guild.text_channels:
            parsed = parse_topic(ch.topic)
            if parsed and parsed[2] == alliance_id:
                existing[parsed[0]] = (ch, parsed)

        visible = discord.PermissionOverwrite(
            view_channel=True,
            send_messages=True,
            read_message_history=True,
            attach_files=True,
            embed_links=True,
        )
        counts: dict[int, int] = {}
        created = moved = kept = 0
        no_discord: list[str] = []
        failed: list[str] = []

        for nation in nations:
            nation_id = int(nation["id"])
            name = nation.get("nation_name") or str(nation_id)
            label = bracket_for(len(nation.get("cities") or []))

            current = existing.get(nation_id)
            if current:
                channel = current[0]
                if label_of(channel.category) == label:
                    kept += 1
                    continue
                moved += 1
                if dry_run:
                    continue
                try:
                    category = await self._category_for(guild, label, counts)
                    await channel.edit(category=category, reason=f"Member rooms: now {label}")
                    counts[category.id] = counts.get(category.id, 0) + 1
                except discord.HTTPException as e:
                    print(f"[member_rooms] could not move #{channel.name}: {e}")
                    failed.append(name)
                await asyncio.sleep(0.6)
                continue

            member = await find_discord_member(guild, nation)
            if member is None:
                no_discord.append(name)
                continue

            created += 1
            if dry_run:
                continue

            try:
                category = await self._category_for(guild, label, counts)
                overwrites = {
                    guild.default_role: discord.PermissionOverwrite(view_channel=False),
                    member: visible,
                    guild.me: discord.PermissionOverwrite(
                        view_channel=True, send_messages=True, embed_links=True, manage_channels=True
                    ),
                }
                for role in roles:
                    overwrites[role] = visible
                channel = await guild.create_text_channel(
                    channel_name(name, nation_id),
                    category=category,
                    overwrites=overwrites,
                    topic=f"{TOPIC_PREFIX}{nation_id}:{member.id}:{alliance_id}",
                    reason=f"Member room for {name} (by {user})",
                )
                counts[category.id] = counts.get(category.id, 0) + 1
            except discord.HTTPException as e:
                print(f"[member_rooms] could not create room for {name}: {e}")
                failed.append(name)
                created -= 1
                continue

            try:
                await channel.send(
                    f"{member.mention} this is your private Evergreen member channel. "
                    f"Leadership will use it to reach you.\n"
                    f"Nation: [{name}](https://politicsandwar.com/nation/id={nation_id})",
                    allowed_mentions=discord.AllowedMentions(users=True),
                )
            except discord.HTTPException:
                pass
            await asyncio.sleep(CREATE_DELAY_SECONDS)

        # Channels of nations that are no longer in the alliance.
        current_ids = {int(n["id"]) for n in nations}
        stale = [ch for nid, (ch, _) in existing.items() if nid not in current_ids]
        removed = 0
        skipped_removal = False
        if len(stale) > max(5, len(existing) // 2):
            # Looks like an API glitch rather than a real mass-leave.
            skipped_removal = True
        elif not dry_run:
            for ch in stale:
                ok = await _archive_then_delete(
                    ch,
                    "Member left the alliance",
                    header=(
                        f"📁 **Member room archived (left alliance)**\n"
                        f"Channel: `#{ch.name}`"
                    ),
                )
                if ok:
                    removed += 1
                await asyncio.sleep(0.8)
        else:
            removed = len(stale)

        title = "Member rooms (dry run)" if dry_run else "Member rooms synced"
        lines = [
            f"**Members found:** {len(nations)}",
            f"**Created:** {created}",
            f"**Moved to a new bracket:** {moved}",
            f"**Already fine:** {kept}",
            f"**Removed (left alliance):** {removed}",
        ]
        if skipped_removal:
            lines.append(
                f"\n⚠️ {len(stale)} channels looked stale, which is too many to delete "
                "automatically. Nothing was removed; check the API and run again."
            )
        if failed:
            lines.append(f"\n**Failed ({len(failed)}):** " + ", ".join(failed[:20]))
        if no_discord:
            shown = ", ".join(no_discord[:40])
            more = f" (+{len(no_discord) - 40} more)" if len(no_discord) > 40 else ""
            lines.append(
                f"\n**No Discord found in this server ({len(no_discord)}):** {shown}{more}\n"
                "They need to `/register`, or join this server."
            )
        return embeds.success(title, "\n".join(lines)[:4000])

    # ------------------------------------------------------------------
    # /activity check
    # ------------------------------------------------------------------

    @activity_group.command(
        name="check",
        description="Ping members who haven't logged in to Politics & War for N+ days",
    )
    @app_commands.describe(
        days="Days of inactivity before a member is pinged (default 5)",
        alliance_id="Alliance ID (only if I can't find it)",
    )
    async def activity_check(
        self,
        interaction: discord.Interaction,
        days: app_commands.Range[int, 1, 60] = DEFAULT_INACTIVE_DAYS,
        alliance_id: Optional[int] = None,
    ):
        await interaction.response.defer(thinking=True)
        guild = interaction.guild
        try:
            aid = await resolve_alliance_id(guild, alliance_id)
            if not aid:
                return await interaction.followup.send(
                    embed=embeds.error(
                        "Activity check",
                        "I don't know the alliance ID for this server yet. "
                        "Run again with `alliance_id:<id>`.",
                    )
                )
            nations = real_members(await self.bot.pw_client.get_alliance_members(aid))
            if not nations:
                return await interaction.followup.send(
                    embed=embeds.error("Activity check", "The API returned no members. Try again shortly.")
                )

            inactive = []
            for nation in nations:
                d = days_inactive(nation.get("last_active"))
                if d is not None and d >= days:
                    inactive.append((d, nation))
            inactive.sort(key=lambda item: item[0], reverse=True)

            if not inactive:
                return await interaction.followup.send(
                    embed=embeds.success(
                        "Activity check", f"Everyone has been active in the last {days} days. 🍃"
                    )
                )

            pings: list[str] = []
            unlinked: list[str] = []
            for d, nation in inactive:
                member = await find_discord_member(guild, nation)
                label = f"{int(d)}d"
                if member:
                    pings.append(f"{member.mention} · {label}")
                else:
                    unlinked.append(f"{nation.get('nation_name', '?')} · {label}")

            summary = [
                f"**Inactive {days}+ days:** {len(inactive)} of {len(nations)} members",
                f"**Pinged:** {len(pings)}",
            ]
            if unlinked:
                shown = "\n".join(unlinked[:40])
                more = f"\n+{len(unlinked) - 40} more" if len(unlinked) > 40 else ""
                summary.append(f"\n**No Discord found ({len(unlinked)}):**\n{shown}{more}")
            await interaction.followup.send(
                embed=embeds.info("Activity check", "\n".join(summary)[:4000])
            )

            header = (
                f"⚠️ **Activity check.** You haven't logged in to Politics & War for "
                f"{days}+ days. Please log in and let leadership know you're still active."
            )
            chunk = header
            for line in pings:
                if len(chunk) + len(line) + 1 > 1900:
                    await interaction.followup.send(
                        chunk, allowed_mentions=discord.AllowedMentions(users=True)
                    )
                    chunk = ""
                chunk += ("\n" if chunk else "") + line
            if chunk:
                await interaction.followup.send(
                    chunk, allowed_mentions=discord.AllowedMentions(users=True)
                )
        except Exception as e:
            import traceback

            traceback.print_exc()
            await interaction.followup.send(embed=embeds.error("Activity check failed", str(e)[:300]))

    # ------------------------------------------------------------------
    # Automatic delete when someone leaves
    # ------------------------------------------------------------------

    @commands.Cog.listener()
    async def on_member_remove(self, member: discord.Member):
        for ch in list(member.guild.text_channels):
            parsed = parse_topic(ch.topic)
            if parsed and parsed[1] == member.id:
                await _archive_then_delete(
                    ch,
                    "Member left the server",
                    header=(
                        f"📁 **Member room archived (left Discord)**\n"
                        f"Member: {member} (`{member.id}`)\n"
                        f"Channel: `#{ch.name}`"
                    ),
                )

    @tasks.loop(minutes=SWEEP_MINUTES)
    async def sweep_loop(self):
        for guild in self.bot.guilds:
            try:
                await self._sweep_guild(guild)
            except Exception as e:
                print(f"[member_rooms] sweep error in {guild.id}: {e}")

    @sweep_loop.before_loop
    async def before_sweep(self):
        await self.bot.wait_until_ready()

    async def _sweep_guild(self, guild: discord.Guild) -> None:
        rooms = []
        for ch in guild.text_channels:
            parsed = parse_topic(ch.topic)
            if parsed:
                rooms.append((ch, parsed))
        if not rooms:
            return

        deleted: set[int] = set()

        async def remove(channel: discord.TextChannel, reason: str) -> None:
            ok = await _archive_then_delete(
                channel,
                reason,
                header=(
                    f"📁 **Member room archived**\n"
                    f"Channel: `#{channel.name}`\n"
                    f"Reason: {reason}"
                ),
            )
            if ok:
                deleted.add(channel.id)
            await asyncio.sleep(1)

        by_alliance: dict[int, list] = {}
        for ch, parsed in rooms:
            by_alliance.setdefault(parsed[2], []).append((ch, parsed))

        for alliance_id, items in by_alliance.items():
            try:
                nations = real_members(await self.bot.pw_client.get_alliance_members(alliance_id))
            except Exception as e:
                print(f"[member_rooms] sweep API error for alliance {alliance_id}: {e}")
                continue
            current_ids = {int(n["id"]) for n in nations}
            if not current_ids:
                continue
            stale = [ch for ch, parsed in items if parsed[0] not in current_ids]
            if len(stale) > max(5, len(items) // 2):
                print(
                    f"[member_rooms] sweep skipped: {len(stale)} of {len(items)} rooms look stale "
                    f"for alliance {alliance_id}"
                )
                continue
            for ch in stale:
                await remove(ch, "Member left the alliance")

        # Owners who left the Discord server while the bot was offline.
        if guild.chunked:
            for ch, parsed in rooms:
                if ch.id in deleted:
                    continue
                if guild.get_member(parsed[1]) is None:
                    await remove(ch, "Member left the server")


async def setup(bot: commands.Bot):
    await bot.add_cog(MemberRooms(bot))
