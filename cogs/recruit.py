"""
Recruitment: /accept applicant + auto role/unrole + VM room moves.

/accept applicant
    Steward (role name) or registered IA only.
    Run inside an interview ticket (or pass member=).
    - Best-effort in-game accept (leader API key)
    - Sapling role on main
    - City-range role on main (C1-10 style) if present
    - Evergreenite on milcom
    - Create/refresh member room under city category (same as /memberrooms)
    - Post alliance website + milcom invite in that room
    - Save interview transcript to #archive-room then delete the ticket

/archive [channel]
    Staff only. Save a clean transcript of any channel to #archive-room, then delete it.

Background sweep (every 30 min, shares spirit with member_rooms):
    - Members in alliance → ensure Sapling (or Bloom if they have it), city role, Evergreenite
    - Left alliance → remove Sapling/Bloom/city roles on main + Evergreenite on milcom
    - Vacation mode → move room to "Members VM" category, remove Evergreenite only
"""

from __future__ import annotations

import asyncio
import re
from io import BytesIO
from typing import Optional

import discord
from discord import app_commands
from discord.ext import commands, tasks

from utils import database, embeds
from utils.guild_settings import (
    get_settings,
    milcom_guild_id as cfg_milcom_id,
    resolve_alliance_id as shared_resolve_alliance_id,
)
from utils.pw_accept import accept_applicant

# ---- role name keys (normalized: letters+digits only) ----
SAPLING_KEYS = {"sapling", "saplings"}
BLOOM_KEYS = {"bloom"}
EVERGREENITE_KEYS = {"evergreenite"}
STEWARD_KEYS = {"steward"}
TICKET_TOPIC_PREFIX = "evergreen-ticket:"
MEMBER_TOPIC_PREFIX = "evergreen-member:"
MEMBER_TOPIC_RE = re.compile(r"^evergreen-member:(\d+):(\d+):(\d+)$")
CATEGORY_PREFIX = "Members "
VM_CATEGORY_NAME = "Members VM"
BRACKET_SIZE = 10
CATEGORY_SOFT_LIMIT = 48
CREATE_DELAY = 1.0
SWEEP_MINUTES = 30
EXCLUDED_POSITIONS = {"APPLICANT", "NOALLIANCE"}


def _key(text: str) -> str:
    return re.sub(r"[^a-z0-9]", "", (text or "").lower())


def _find_role(guild: discord.Guild, keys: set[str]) -> discord.Role | None:
    return next((r for r in guild.roles if _key(r.name) in keys), None)


BLOOM_MIN_CITIES = 20


def _tier_roles(guild: discord.Guild, n_cities: int):
    """(role they should have, role they should not) - Sapling <20 cities, Bloom 20+."""
    sapling = _find_role(guild, SAPLING_KEYS)
    bloom = _find_role(guild, BLOOM_KEYS)
    if n_cities >= BLOOM_MIN_CITIES:
        return bloom, sapling
    return sapling, bloom


def bracket_for(num_cities: int) -> str:
    n = max(1, int(num_cities))
    low = ((n - 1) // BRACKET_SIZE) * BRACKET_SIZE + 1
    return f"C{low}-{low + BRACKET_SIZE - 1}"


def _city_role(guild: discord.Guild, label: str) -> discord.Role | None:
    """Match roles named C1-10, Members C1-10, c1-10, etc."""
    target = _key(label)
    for r in guild.roles:
        k = _key(r.name)
        if k == target or k.endswith(target) or target in k:
            return r
    return None


def parse_member_topic(topic: Optional[str]):
    m = MEMBER_TOPIC_RE.match(topic or "")
    if not m:
        return None
    return int(m.group(1)), int(m.group(2)), int(m.group(3))


def channel_name(nation_name: str, nation_id: int) -> str:
    clean = re.sub(r"[^a-z0-9-]+", "-", (nation_name or "").lower()).strip("-")[:80]
    return clean or f"nation-{nation_id}"


async def _is_staff(interaction: discord.Interaction) -> bool:
    """Steward by name OR registered IA role."""
    if interaction.user.guild_permissions.administrator:
        return True
    member = interaction.user
    if not isinstance(member, discord.Member):
        return False
    if any(_key(r.name) in STEWARD_KEYS for r in member.roles):
        return True
    ia_id = await database.get_guild_role(interaction.guild_id, "IA")
    if ia_id and any(r.id == ia_id for r in member.roles):
        return True
    return False


async def resolve_alliance_id(guild: discord.Guild) -> int | None:
    return await shared_resolve_alliance_id(guild.id)


async def _find_archive_room(guild: discord.Guild) -> discord.TextChannel | None:
    """Find #archive-room (case / spacing tolerant)."""
    for ch in guild.text_channels:
        key = re.sub(r"[^a-z0-9]", "", ch.name.lower())
        if key in ("archiveroom", "archive"):
            return ch
    return None


def _resolve_mentions(content: str, guild: discord.Guild | None) -> str:
    """Turn <@id>, <@!id>, <@&id>, <#id> into readable names."""
    if not content or not guild:
        return content or ""

    def user_repl(m: re.Match) -> str:
        uid = int(m.group(1))
        member = guild.get_member(uid)
        if member:
            return f"@{member.display_name}"
        return f"@user:{uid}"

    def role_repl(m: re.Match) -> str:
        rid = int(m.group(1))
        role = guild.get_role(rid)
        if role:
            return f"@{role.name}"
        return f"@role:{rid}"

    def channel_repl(m: re.Match) -> str:
        cid = int(m.group(1))
        ch = guild.get_channel(cid)
        if ch:
            return f"#{ch.name}"
        return f"#channel:{cid}"

    content = re.sub(r"<@!?(\d+)>", user_repl, content)
    content = re.sub(r"<@&(\d+)>", role_repl, content)
    content = re.sub(r"<#(\d+)>", channel_repl, content)
    return content


async def _build_transcript(
    channel: discord.TextChannel,
) -> tuple[str, list[discord.Attachment]]:
    """
    Fetch messages → clean readable transcript + list of image attachments to re-upload.
    Returns (transcript_text, image_attachments).
    """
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

        # Deleted / system notes
        deleted_note = ""
        if msg.type != discord.MessageType.default and msg.type != discord.MessageType.reply:
            # skip pure system messages or mark them
            pass

        content = msg.content or ""
        content = _resolve_mentions(content, guild)

        # Attachments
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

        # Mark empty messages that might have been cleared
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


async def _send_transcript(
    archive_room: discord.TextChannel,
    channel: discord.TextChannel,
    transcript: str,
    image_attachments: list[discord.Attachment],
    *,
    header: str,
    filename: str,
) -> None:
    """Send transcript .txt + re-upload images (up to 8 extra files)."""
    files: list[discord.File] = []

    # Main transcript
    data = BytesIO(transcript.encode("utf-8"))
    files.append(discord.File(data, filename=filename))

    # Re-upload images (Discord allows max 10 files per message)
    for i, att in enumerate(image_attachments[:8]):
        try:
            img_bytes = await att.read()
            files.append(
                discord.File(
                    BytesIO(img_bytes),
                    filename=f"{i+1}_{att.filename}",
                )
            )
        except Exception as e:
            print(f"[archive] could not re-upload {att.filename}: {e}")

    await archive_room.send(
        content=header,
        files=files,
        allowed_mentions=discord.AllowedMentions(users=True),
    )


class Recruit(commands.Cog):
    def __init__(self, bot: commands.Bot):
        self.bot = bot
        self._locks: dict[int, asyncio.Lock] = {}
        self.role_sweep.start()

    def cog_unload(self):
        self.role_sweep.cancel()

    # ------------------------------------------------------------------
    # /accept applicant
    # ------------------------------------------------------------------

    @app_commands.command(
        name="accept",
        description="Accept an applicant: roles, member room, archive transcript, delete ticket",
    )
    @app_commands.describe(
        applicant="Applicant to accept (defaults to ticket owner if run in a ticket)",
    )
    @app_commands.rename(applicant="applicant")
    async def accept_cmd(
        self,
        interaction: discord.Interaction,
        applicant: Optional[discord.Member] = None,
    ):
        if not await _is_staff(interaction):
            return await interaction.response.send_message(
                embed=embeds.error(
                    "Permission denied",
                    "Only **Steward**, registered **IA**, or Administrators can accept applicants.",
                ),
                ephemeral=True,
            )

        await interaction.response.defer(thinking=True)
        guild = interaction.guild
        assert guild is not None

        ticket_channel: discord.TextChannel | None = None
        target: discord.Member | None = applicant

        # Resolve from ticket topic if no member passed
        if interaction.channel and isinstance(interaction.channel, discord.TextChannel):
            topic = interaction.channel.topic or ""
            if topic.startswith(TICKET_TOPIC_PREFIX):
                ticket_channel = interaction.channel
                if target is None:
                    try:
                        uid = int(topic[len(TICKET_TOPIC_PREFIX) :])
                        target = guild.get_member(uid) or await guild.fetch_member(uid)
                    except (ValueError, discord.HTTPException):
                        target = None

        if target is None:
            return await interaction.followup.send(
                embed=embeds.error(
                    "No applicant",
                    "Pass `applicant:@user` or run this inside their interview ticket.",
                )
            )

        alliance_id = await resolve_alliance_id(guild)
        if not alliance_id:
            return await interaction.followup.send(
                embed=embeds.error(
                    "Alliance unknown",
                    "Set alliance id via alerts config or EVERGREEN_ALLIANCE_ID.",
                )
            )

        # Linked nation
        try:
            nation_id = await database.get_nation_for_user(target.id)
        except Exception:
            nation_id = None
        if not nation_id:
            return await interaction.followup.send(
                embed=embeds.error(
                    "Not linked",
                    f"{target.mention} must `/link` or `/register` their nation first.",
                )
            )

        try:
            nation = await self.bot.pw_client.get_nation(int(nation_id))
        except Exception as e:
            return await interaction.followup.send(
                embed=embeds.error("P&W API", str(e)[:300])
            )
        if not nation:
            return await interaction.followup.send(
                embed=embeds.error("Nation not found", f"Nation id `{nation_id}` returned nothing.")
            )

        notes: list[str] = []

        # In-game accept (best effort)
        try:
            ok, msg = await accept_applicant(
                self.bot.pw_client,
                self.bot.http_session,
                alliance_id,
                int(nation_id),
            )
            notes.append(("✅ " if ok else "⚠️ ") + msg)
        except Exception as e:
            notes.append(f"⚠️ In-game accept error: {e}")

        # Roles on main: Sapling (under 20 cities) or Bloom (20+)
        _c = nation.get("cities") or []
        n_cities_roles = len(_c) if isinstance(_c, list) else int(nation.get("num_cities") or 1)
        tier, other_tier = _tier_roles(guild, n_cities_roles)
        tier_name = "Bloom" if n_cities_roles >= BLOOM_MIN_CITIES else "Sapling"
        if tier:
            try:
                await target.add_roles(tier, reason=f"Accept by {interaction.user}")
                if other_tier and other_tier in target.roles:
                    await target.remove_roles(other_tier, reason="Accept: wrong tier")
                notes.append(f"✅ {tier.mention} on main ({n_cities_roles} cities)")
            except discord.HTTPException as e:
                notes.append(f"⚠️ Could not add {tier_name}: {e}")
        else:
            notes.append(f"⚠️ No {tier_name} role found (name must contain '{tier_name}')")

        cities = nation.get("cities") or []
        label = bracket_for(len(cities) if isinstance(cities, list) else int(nation.get("num_cities") or 1))
        city_role = _city_role(guild, label)
        if city_role:
            try:
                await target.add_roles(city_role, reason="Accept city bracket")
                notes.append(f"✅ City role {city_role.mention}")
            except discord.HTTPException as e:
                notes.append(f"⚠️ City role: {e}")
        else:
            notes.append(f"ℹ️ No Discord role matching `{label}` (optional)")

        # Evergreenite on milcom
        settings = await get_settings(guild.id)
        milcom_id = settings.get("milcom_guild_id")
        if milcom_id:
            milcom = self.bot.get_guild(int(milcom_id))
            if milcom:
                m_member = milcom.get_member(target.id)
                if m_member is None:
                    try:
                        m_member = await milcom.fetch_member(target.id)
                    except discord.HTTPException:
                        m_member = None
                eg = _find_role(milcom, EVERGREENITE_KEYS)
                if m_member and eg:
                    try:
                        await m_member.add_roles(eg, reason="Accept → milcom")
                        notes.append(f"✅ Evergreenite on milcom")
                    except discord.Forbidden:
                        notes.append(
                            "⚠️ Milcom role blocked: bot lacks Manage Roles, or its top role "
                            "is not ABOVE Evergreenite in milcom Server Settings > Roles"
                        )
                    except discord.HTTPException as e:
                        notes.append(f"⚠️ Milcom role: {e}")
                elif not m_member:
                    notes.append("⚠️ Applicant not in milcom server yet")
                elif not eg:
                    notes.append("⚠️ No Evergreenite role on milcom")
            else:
                notes.append("⚠️ Bot not in milcom guild (check milcom_guild_id)")
        else:
            notes.append("ℹ️ milcom_guild_id not configured (`/configure set`)")

        # Member room (reuse category logic)
        room = await self._ensure_member_room(
            guild, target, nation, alliance_id, interaction.user
        )
        if room:
            notes.append(f"✅ Member room {room.mention}")
            website = settings.get("alliance_website_url") or "https://politicsandwar.com"
            invite = settings.get("milcom_invite_url") or ""
            body = (
                f"{target.mention} welcome to **Evergreen** 🍃\n\n"
                f"**Alliance website:** {website}\n"
            )
            if invite:
                body += f"**Milcom server:** {invite}\n"
            body += (
                f"\nNation: [{nation.get('nation_name')}]"
                f"(https://politicsandwar.com/nation/id={nation_id})\n"
                f"Your private member channel is ready. Leadership will use it to reach you."
            )
            try:
                await room.send(
                    body,
                    allowed_mentions=discord.AllowedMentions(users=True),
                )
            except discord.HTTPException:
                pass
        else:
            notes.append("⚠️ Could not create member room")

        # Archive transcript → #archive-room, then delete ticket
        if ticket_channel:
            try:
                transcript, images = await _build_transcript(ticket_channel)
                archive_room = await _find_archive_room(guild)
                if archive_room:
                    safe_name = re.sub(r"[^a-z0-9-]", "", target.display_name.lower())[:40] or str(target.id)
                    await _send_transcript(
                        archive_room,
                        ticket_channel,
                        transcript,
                        images,
                        header=(
                            f"📁 **Interview archived**\n"
                            f"Applicant: {target.mention} (`{target}`)\n"
                            f"Accepted by: {interaction.user.mention}\n"
                            f"Original channel: `#{ticket_channel.name}`"
                        ),
                        filename=f"interview-{safe_name}-{ticket_channel.id}.txt",
                    )
                    notes.append(f"✅ Transcript sent to {archive_room.mention}")
                else:
                    notes.append("⚠️ No #archive-room channel found — transcript not saved")

                await ticket_channel.delete(reason=f"Accepted by {interaction.user}")
                notes.append("✅ Interview ticket deleted")
            except discord.HTTPException as e:
                notes.append(f"⚠️ Ticket archive/delete failed: {e}")

        await interaction.followup.send(
            embed=embeds.success(
                f"Accepted {target.display_name}",
                "\n".join(notes)[:4000],
            )
        )

    async def _category_for(
        self, guild: discord.Guild, label: str, counts: dict[int, int]
    ) -> discord.CategoryChannel:
        base = f"{CATEGORY_PREFIX}{label}"
        pattern = re.compile(rf"^{re.escape(base)}(?: \(\d+\))?$")
        cats = sorted(
            (c for c in guild.categories if pattern.match(c.name)),
            key=lambda c: c.name,
        )
        for cat in cats:
            counts.setdefault(cat.id, len(cat.channels))
            if counts[cat.id] < CATEGORY_SOFT_LIMIT:
                return cat
        name = base if not cats else f"{base} ({len(cats) + 1})"
        cat = await guild.create_category(name, reason="Member rooms")
        counts[cat.id] = 0
        return cat

    async def _ensure_member_room(
        self,
        guild: discord.Guild,
        member: discord.Member,
        nation: dict,
        alliance_id: int,
        actor: discord.abc.User,
    ) -> discord.TextChannel | None:
        nation_id = int(nation["id"])
        name = nation.get("nation_name") or str(nation_id)
        cities = nation.get("cities") or []
        n_cities = len(cities) if isinstance(cities, list) else int(nation.get("num_cities") or 1)
        label = bracket_for(n_cities)

        # Existing?
        for ch in guild.text_channels:
            parsed = parse_member_topic(ch.topic)
            if parsed and parsed[0] == nation_id and parsed[2] == alliance_id:
                return ch

        # Staff roles: Coordinator and above (same as member_rooms)
        anchor = next((r for r in guild.roles if _key(r.name) == "coordinator"), None)
        staff = []
        if anchor:
            staff = [
                r
                for r in guild.roles
                if r.position >= anchor.position and not r.is_default() and not r.managed
            ]

        visible = discord.PermissionOverwrite(
            view_channel=True,
            send_messages=True,
            read_message_history=True,
            attach_files=True,
            embed_links=True,
        )
        overwrites = {
            guild.default_role: discord.PermissionOverwrite(view_channel=False),
            member: visible,
            guild.me: discord.PermissionOverwrite(
                view_channel=True,
                send_messages=True,
                embed_links=True,
                manage_channels=True,
            ),
        }
        for role in staff:
            overwrites[role] = visible

        counts: dict[int, int] = {}
        try:
            category = await self._category_for(guild, label, counts)
            channel = await guild.create_text_channel(
                channel_name(name, nation_id),
                category=category,
                overwrites=overwrites,
                topic=f"{MEMBER_TOPIC_PREFIX}{nation_id}:{member.id}:{alliance_id}",
                reason=f"Accept room for {name} (by {actor})",
            )
            return channel
        except discord.HTTPException as e:
            print(f"[recruit] member room create failed: {e}")
            return None

    # ------------------------------------------------------------------
    # Role / VM sweep
    # ------------------------------------------------------------------

    @tasks.loop(minutes=SWEEP_MINUTES)
    async def role_sweep(self):
        await self.bot.wait_until_ready()
        for guild in list(self.bot.guilds):
            try:
                await self._sweep_guild(guild)
            except Exception:
                import traceback
                traceback.print_exc()

    @role_sweep.before_loop
    async def before_sweep(self):
        await self.bot.wait_until_ready()

    async def _sweep_guild(self, guild: discord.Guild):
        alliance_id = await resolve_alliance_id(guild)
        if not alliance_id:
            return

        try:
            nations = await self.bot.pw_client.get_alliance_members(alliance_id)
        except Exception as e:
            print(f"[recruit] sweep members fetch failed: {e}")
            return

        member_ids: set[int] = set()
        nation_by_discord: dict[int, dict] = {}
        for n in nations:
            pos = (n.get("alliance_position") or "").upper()
            if pos in EXCLUDED_POSITIONS:
                continue
            member_ids.add(int(n["id"]))
            # map discord via DB
            try:
                did = await database.get_discord_id_for_nation(int(n["id"]))
            except Exception:
                did = None
            if did:
                nation_by_discord[int(did)] = n

        settings = await get_settings(guild.id)
        milcom_id = settings.get("milcom_guild_id")
        milcom = self.bot.get_guild(int(milcom_id)) if milcom_id else None

        sapling = _find_role(guild, SAPLING_KEYS)
        bloom = _find_role(guild, BLOOM_KEYS)
        evergreenite = _find_role(milcom, EVERGREENITE_KEYS) if milcom else None

        # Ensure roles for current members
        for did, nation in nation_by_discord.items():
            member = guild.get_member(did)
            if member is None:
                continue
            vm = int(nation.get("vacation_mode_turns") or 0) > 0
            # Main roles: Sapling under 20 cities, Bloom at 20+
            cities = nation.get("cities") or []
            n_cities = len(cities) if isinstance(cities, list) else 1
            want, unwanted = _tier_roles(guild, n_cities)
            try:
                if want and want not in member.roles:
                    await member.add_roles(want, reason="Recruit sweep: tier")
                if unwanted and unwanted in member.roles:
                    await member.remove_roles(unwanted, reason="Recruit sweep: tier")
            except discord.HTTPException:
                pass
            label = bracket_for(n_cities)
            cr = _city_role(guild, label)
            if cr and cr not in member.roles:
                try:
                    await member.add_roles(cr, reason="Recruit sweep: city bracket")
                except discord.HTTPException:
                    pass

            # Milcom
            if milcom and evergreenite and not vm:
                mm = milcom.get_member(did)
                if mm and evergreenite not in mm.roles:
                    try:
                        await mm.add_roles(evergreenite, reason="Recruit sweep")
                    except discord.HTTPException:
                        pass
            if milcom and evergreenite and vm:
                mm = milcom.get_member(did)
                if mm and evergreenite in mm.roles:
                    try:
                        await mm.remove_roles(evergreenite, reason="Recruit sweep: VM")
                    except discord.HTTPException:
                        pass

            # VM category move
            await self._maybe_move_vm_room(guild, nation, alliance_id, vm)

        # Unrole people who left alliance (have Sapling/Bloom but nation not in set)
        for member in guild.members:
            if member.bot:
                continue
            has_member_role = (sapling and sapling in member.roles) or (
                bloom and bloom in member.roles
            )
            if not has_member_role:
                continue
            try:
                nid = await database.get_nation_for_user(member.id)
            except Exception:
                nid = None
            if nid and int(nid) in member_ids:
                continue
            # left or unlinked
            to_remove = [r for r in (sapling, bloom) if r and r in member.roles]
            # also strip city-like roles
            for r in member.roles:
                if re.search(r"c\d+-\d+", _key(r.name)) or _key(r.name).startswith("c") and "-" in r.name:
                    if r not in to_remove:
                        to_remove.append(r)
            if to_remove:
                try:
                    await member.remove_roles(*to_remove, reason="Recruit sweep: left alliance")
                except discord.HTTPException:
                    pass
            if milcom and evergreenite:
                mm = milcom.get_member(member.id)
                if mm and evergreenite in mm.roles:
                    try:
                        await mm.remove_roles(evergreenite, reason="Recruit sweep: left alliance")
                    except discord.HTTPException:
                        pass

    async def _maybe_move_vm_room(
        self, guild: discord.Guild, nation: dict, alliance_id: int, is_vm: bool
    ):
        nation_id = int(nation["id"])
        channel = None
        for ch in guild.text_channels:
            parsed = parse_member_topic(ch.topic)
            if parsed and parsed[0] == nation_id and parsed[2] == alliance_id:
                channel = ch
                break
        if not channel:
            return

        if is_vm:
            vm_cat = discord.utils.get(guild.categories, name=VM_CATEGORY_NAME)
            if vm_cat is None:
                try:
                    vm_cat = await guild.create_category(VM_CATEGORY_NAME, reason="VM rooms")
                except discord.HTTPException:
                    return
            if channel.category_id != vm_cat.id:
                try:
                    await channel.edit(category=vm_cat, reason="Member in vacation mode")
                except discord.HTTPException:
                    pass
        else:
            # Move back to city bracket if currently under VM
            if channel.category and channel.category.name == VM_CATEGORY_NAME:
                cities = nation.get("cities") or []
                n_cities = len(cities) if isinstance(cities, list) else 1
                label = bracket_for(n_cities)
                counts: dict[int, int] = {}
                try:
                    cat = await self._category_for(guild, label, counts)
                    await channel.edit(category=cat, reason="Left vacation mode")
                except discord.HTTPException:
                    pass


    # ------------------------------------------------------------------
    # /archive
    # ------------------------------------------------------------------

    @app_commands.command(
        name="archive",
        description="Save a clean transcript of a channel to #archive-room, then delete it",
    )
    @app_commands.describe(channel="Channel to archive (defaults to the current channel)")
    async def archive_cmd(
        self,
        interaction: discord.Interaction,
        channel: Optional[discord.TextChannel] = None,
    ):
        if not await _is_staff(interaction):
            return await interaction.response.send_message(
                embed=embeds.error(
                    "Permission denied",
                    "Only **Steward**, registered **IA**, or Administrators can archive channels.",
                ),
                ephemeral=True,
            )

        await interaction.response.defer(thinking=True)
        guild = interaction.guild
        assert guild is not None

        target_ch = channel or interaction.channel
        if not isinstance(target_ch, discord.TextChannel):
            return await interaction.followup.send(
                embed=embeds.error("Invalid channel", "I can only archive text channels.")
            )

        archive_room = await _find_archive_room(guild)
        if archive_room is None:
            return await interaction.followup.send(
                embed=embeds.error(
                    "No archive room",
                    "Create a text channel named **#archive-room** first.",
                )
            )

        if target_ch.id == archive_room.id:
            return await interaction.followup.send(
                embed=embeds.error("Nope", "You cannot archive the archive-room itself.")
            )

        try:
            transcript, images = await _build_transcript(target_ch)
            await _send_transcript(
                archive_room,
                target_ch,
                transcript,
                images,
                header=(
                    f"📁 **Channel archived**\n"
                    f"Channel: `#{target_ch.name}`\n"
                    f"Archived by: {interaction.user.mention}"
                ),
                filename=f"archive-{target_ch.name}-{target_ch.id}.txt",
            )
            await target_ch.delete(reason=f"Archived by {interaction.user}")
            await interaction.followup.send(
                embed=embeds.success(
                    "Archived",
                    f"Transcript saved to {archive_room.mention} and channel deleted.",
                )
            )
        except discord.HTTPException as e:
            await interaction.followup.send(
                embed=embeds.error("Archive failed", str(e)[:300])
            )



async def setup(bot: commands.Bot):
    await bot.add_cog(Recruit(bot))
