"""
/link — connects a Discord member to their Politics & War nation.
/whois — shows a full nation profile card for a linked member or any nation.
"""
import asyncio
import re
from datetime import datetime, timezone
import discord
from discord import app_commands
from discord.ext import commands
from discord.ui import View, Button

from utils import database, embeds
from utils.revenue import compute_revenue
from utils import whois_tabs
from utils import whois_persistent

NATION_URL_PATTERN = re.compile(r"nation[/=]id=(\d+)|nation/(\d+)")


def normalize_discord_tag(s: str) -> str:
    return s.strip().lower().lstrip("@").split("#")[0]


async def resolve_nation(pw_client, nation_input: str) -> dict | None:
    text = nation_input.strip()
    if text.isdigit():
        return await pw_client.get_nation(int(text))

    url_match = NATION_URL_PATTERN.search(text)
    if url_match:
        nation_id = int(url_match.group(1) or url_match.group(2))
        return await pw_client.get_nation(nation_id)
    light = await pw_client.get_nation_by_name(text)
    if not light:
        return None
    try:
        full = await pw_client.get_nation(int(light["id"]))
    except Exception:
        full = None
    return full or light


async def user_can_link_others(bot: commands.Bot, interaction: discord.Interaction) -> bool:
    if interaction.permissions.administrator:
        return True
    ma_role_id = await database.get_guild_role(interaction.guild_id, "MA")
    if not ma_role_id:
        return False

    try:
        return any(role.id == ma_role_id for role in interaction.user.roles)
    except AttributeError:
        return False


def format_duration(last_active_iso: str | None) -> str:
    if not last_active_iso:
        return "unknown"
    try:
        last = datetime.fromisoformat(last_active_iso.replace("Z", "+00:00"))
        delta = datetime.now(timezone.utc) - last
        days, rem = divmod(int(delta.total_seconds()), 86400)
        hours, rem = divmod(rem, 3600)
        minutes = rem // 60
        if days:
            return f"{days}d {hours}h ago"
        if hours:
            return f"{hours}h {minutes}m ago"
        return f"{minutes}m ago"
    except Exception:
        return "unknown"



# Locutus GameTimers (turns; 1 turn = 2 hours)
# CITY: 10*12=120 when cities >= 10; PROJECT: 120; COLOR/POLICIES: 60; BEIGE_FROM_WAR: 24
CITY_TIMER_TURNS = 120
PROJECT_TIMER_TURNS = 120
COLOR_TIMER_TURNS = 60
POLICY_TIMER_TURNS = 60

# GraphQL boolean project fields → short labels (Locutus-style list)
PROJECT_FLAGS = [
    ("advanced_urban_planning", "Advanced Urban Planning"),
    ("arms_stockpile", "Arms Stockpile"),
    ("bauxite_works", "Bauxite Works"),
    ("center_for_civil_engineering", "Center for Civil Engineering"),
    ("urban_planning", "Urban Planning"),
    ("emergency_gasoline_reserve", "Emergency Gasoline Reserve"),
    ("central_intelligence_agency", "Central Intelligence Agency"),
    ("international_trade_center", "International Trade Center"),
    ("iron_dome", "Iron Dome"),
    ("iron_works", "Iron Works"),
    ("mass_irrigation", "Mass Irrigation"),
    ("missile_launch_pad", "Missile Launch Pad"),
    ("moon_landing", "Moon Landing"),
    ("nuclear_research_facility", "Nuclear Research Facility"),
    ("propaganda_bureau", "Propaganda Bureau"),
    ("space_program", "Space Program"),
    ("spy_satellite", "Spy Satellite"),
    ("uranium_enrichment_program", "Uranium Enrichment Program"),
    ("vital_defense_system", "Vital Defense System"),
    ("recycling_initiative", "Recycling Initiative"),
    ("pirate_economy", "Pirate Economy"),
    ("green_tech", "Green Technologies"),
    ("telecommunications_satellite", "Telecommunications Satellite"),
    ("advanced_engineering_corps", "Advanced Engineering Corps"),
    ("arable_land_agency", "Arable Land Agency"),
    ("clinical_research_center", "Clinical Research Center"),
    ("specialized_police_training_program", "Specialized Police Training Program"),
    ("research_and_development_center", "Research and Development Center"),
    ("activity_center", "Activity Center"),
    ("government_support_agency", "Government Support Agency"),
    ("metropolitan_planning", "Metropolitan Planning"),
    ("military_salvage", "Military Salvage"),
    ("fallout_shelter", "Fallout Shelter"),
    ("bureau_of_domestic_affairs", "Bureau of Domestic Affairs"),
    ("advanced_pirate_economy", "Advanced Pirate Economy"),
    ("mars_landing", "Mars Landing"),
    ("surveillance_network", "Surveillance Network"),
    ("guiding_satellite", "Guiding Satellite"),
    ("nuclear_launch_facility", "Nuclear Launch Facility"),
    ("military_research_center", "Military Research Center"),
    ("military_doctrine", "Military Doctrine"),
]


def turns_remaining(turns_since, cooldown: int) -> int:
    if turns_since is None:
        return 0
    try:
        since = int(turns_since)
    except (TypeError, ValueError):
        return 0
    return max(0, cooldown - since)


def format_turns_timer(turns_left: int) -> str:
    if turns_left <= 0:
        return "**Ready**"
    hours = turns_left * 2  # PnW turn = 2 hours
    if hours >= 24:
        d, h = divmod(hours, 24)
        return f"**{turns_left} turns** (~{d}d {h}h)"
    return f"**{turns_left} turns** (~{hours}h)"


def project_slot_cap(nation: dict) -> int:
    """Rough max project slots (base + planning projects)."""
    cap = 20
    if nation.get("urban_planning"):
        cap += 1
    if nation.get("advanced_urban_planning"):
        cap += 2
    if nation.get("metropolitan_planning"):
        cap += 2
    if nation.get("government_support_agency"):
        cap += 1
    return cap


def owned_projects(nation: dict) -> list[str]:
    out = []
    for field, label in PROJECT_FLAGS:
        if nation.get(field):
            out.append(label)
    return out


def build_nation_embed(
    nation: dict,
    off_count: int = 0,
    def_count: int = 0,
    discord_user: discord.User | discord.Member | None = None,
) -> discord.Embed:
    nation_id = nation["id"]
    name = nation.get("nation_name", "Unknown")
    leader = nation.get("leader_name", "Unknown")
    score = nation.get("score", 0)
    color = (nation.get("color") or "None").title()
    alliance = nation.get("alliance") or {}
    alliance_name = alliance.get("name", "None")
    position = (nation.get("alliance_position") or "None").title()
    cities = nation.get("cities") or []
    num_cities = len(cities)
    total_infra = sum(c.get("infrastructure", 0) or 0 for c in cities)

    if nation.get("advanced_pirate_economy"):
        max_off = 7
    elif nation.get("pirate_economy"):
        max_off = 6
    else:
        max_off = 5
    max_def = 3

    domestic_policy = (nation.get("domestic_policy") or "None").replace("_", " ").title()
    war_policy = (nation.get("war_policy") or "None").replace("_", " ").title()
    project_count = nation.get("projects", 0) or 0

    status_parts = []
    if nation.get("vacation_mode_turns", 0) > 0:
        status_parts.append(f"🌴 Vacation ({nation['vacation_mode_turns']} turns)")
    if nation.get("beige_turns", 0) > 0:
        status_parts.append(f"🔶 Beige ({nation['beige_turns']} turns)")

    blockading_nations = []
    all_wars = [
        (war, war.get("defender") or {"id": war.get("def_id")})
        for war in (nation.get("offensive_wars") or [])
    ] + [
        (war, war.get("attacker") or {"id": war.get("att_id")})
        for war in (nation.get("defensive_wars") or [])
    ]
    for war, enemy in all_wars:
        blockade_holder_id = war.get("naval_blockade")
        if (
            blockade_holder_id
            and (war.get("turns_left") or 0) > 0
            and str(blockade_holder_id) == str(enemy.get("id"))
        ):
            blockading_nations.append(enemy)

    if blockading_nations:
        links = ", ".join(
            f"[{b.get('nation_name', 'Unknown')}](https://politicsandwar.com/nation/id={b.get('id')})"
            for b in blockading_nations
        )
        status_parts.append(f"🚫 Blockaded by {links}")

    status = " · ".join(status_parts) if status_parts else "✅ Active"

    war_att_low, war_att_high = score * 0.75, score * 2.5
    war_def_low, war_def_high = score / 2.5, score / 0.75
    spy_low, spy_high = score / 2.5, score * 2.5

    embed = discord.Embed(
        title=name,
        url=f"https://politicsandwar.com/nation/id={nation_id}",
        color=0x2E7D32,
        timestamp=datetime.now(timezone.utc),
    )
    embed.set_footer(text="Evergreen Tech")

    if discord_user:
        embed.set_author(
            name=str(discord_user.display_name),
            icon_url=discord_user.display_avatar.url,
        )
        embed.description = f"**Discord:** {discord_user.mention}"

    embed.add_field(
        name="Overview",
        value=(
            f"**Leader:** {leader}\n"
            f"**Alliance:** {alliance_name} ({position})\n"
            f"**Color:** {color}\n"
            f"**Cities:** {num_cities}  |  **Infra:** {total_infra:,.2f}\n"
            f"**Score:** {score:,.2f}  |  **Projects:** {project_count}\n"
            f"**Policies:** {domestic_policy} / {war_policy}"
        ),
        inline=False,
    )

    embed.add_field(
        name="Military",
        value=(
            f"`{nation.get('soldiers', 0):,} 💂 | {nation.get('tanks', 0):,} ⚙️ | "
            f"{nation.get('aircraft', 0):,} ✈️ | {nation.get('ships', 0):,} 🚢`\n"
            f"`{nation.get('missiles', 0)} 🚀 | {nation.get('nukes', 0)} ☢️ | "
            f"{nation.get('spies', 0):,} 🔍`"
        ),
        inline=False,
    )

    embed.add_field(
        name="WarSlots & Status",
        value=(
            f"**Offense:** {off_count}/{max_off}   **Defense:** {def_count}/{max_def}\n"
            f"**Last Active:** {format_duration(nation.get('last_active'))}\n"
            f"**Status:** {status}"
        ),
        inline=False,
    )

    embed.add_field(
        name="Ranges",
        value=(
            f"**Attack:** {war_att_low:,.2f} – {war_att_high:,.2f}\n"
            f"**Defense:** {war_def_low:,.2f} – {war_def_high:,.2f}\n"
            f"**Spies:** {spy_low:,.2f} – {spy_high:,.2f}"
        ),
        inline=False,
    )

    return embed


class WhoisView(View):
    def __init__(self, nation: dict, timeout: float = 180, overview_embed=None):
        super().__init__(timeout=timeout)
        self.nation = nation
        # Tabs (Overview / Cities / Wars) switch this message in place.
        self.overview_embed = overview_embed
        self._cities: list = []
        self._city_page = 0
        self._city_pages = 1
        self.wars_tab.label = f"Wars ({whois_tabs.count_active_wars(nation)})"
        self._prev_page = Button(label="◀", style=discord.ButtonStyle.secondary, row=2)
        self._next_page = Button(label="▶", style=discord.ButtonStyle.secondary, row=2)
        self._prev_page.callback = self._go_prev_page
        self._next_page.callback = self._go_next_page

    @discord.ui.button(label="Revenue", style=discord.ButtonStyle.primary, emoji="\U0001F4B0")
    async def revenue_button(self, interaction: discord.Interaction, button: Button):
        await interaction.response.defer(ephemeral=True)
        try:
            result = await compute_revenue(self.nation, interaction.client.http_session)

            def fmt(d):
                return ", ".join(f"{k.upper()}={v:,.2f}" for k, v in d.items())

            parts = [
                f"**Production:**\n```\n{fmt(result['production'])}\n```\n",
                f"**Consumption:**\n```\n{fmt({k: -v for k, v in result['consumption'].items()})}\n```\n",
                f"**Net Resources:**\n```\n{fmt(result['net'])}\n```\n",
                f"**Gross City Income:** ${result['gross_money']:,.2f}\n",
            ]
            if "building_upkeep" in result:
                parts.append(f"**Building Upkeep:** ${result['building_upkeep']:,.2f}\n")
            parts += [
                f"**Military Upkeep:** ${result['military_money']:,.2f}\n",
                f"**Trade Bonus:** ${result['trade_bonus']:,.2f}\n",
                f"**Net Money:** ${result['net_money']:,.2f}\n\n",
                f"**Converted Total:** ${result['converted_total']:,.2f}\n",
                f"*({'at war' if result['at_war'] else 'peacetime'} soldier food rate applied)*",
            ]
            if result.get("notes"):
                parts.append("\n*" + "; ".join(result["notes"]) + "*")
            text = "".join(parts)
            embed = embeds.info("Nation Revenue", text)
            await interaction.followup.send(embed=embed, ephemeral=True)
        except Exception as e:
            await interaction.followup.send(f"Error calculating revenue: `{str(e)}`", ephemeral=True)

    @discord.ui.button(label="Timers", style=discord.ButtonStyle.secondary, emoji="⏱️")
    async def timers_button(self, interaction: discord.Interaction, button: Button):
        """Locutus TurnTimer: city / project / beige / vacation (turns left)."""
        nation = self.nation
        num_cities = len(nation.get("cities") or [])
        # Locutus: city timer only meaningful at 10+ cities (120-turn cooldown)
        city_cd = CITY_TIMER_TURNS if num_cities >= 10 else CITY_TIMER_TURNS
        city_left = turns_remaining(nation.get("turns_since_last_city"), city_cd)
        proj_left = turns_remaining(nation.get("turns_since_last_project"), PROJECT_TIMER_TURNS)
        projects = int(nation.get("projects") or 0)
        slots = project_slot_cap(nation)
        beige = int(nation.get("beige_turns") or 0)
        vacation = int(nation.get("vacation_mode_turns") or 0)

        lines = [
            f"**City:** {format_turns_timer(city_left)} ({num_cities} cities)",
            f"**Project:** {format_turns_timer(proj_left)} | slots **{projects}/{slots}**",
            f"**Beige:** {beige} turns" + (f" (~{beige * 2}h)" if beige else " (none)"),
            f"**Vacation:** {vacation} turns" + (f" (~{vacation * 2}h)" if vacation else " (none)"),
        ]
        embed = embeds.info("Nation Timers", "\n".join(lines))
        await interaction.response.send_message(embed=embed, ephemeral=True)

    @discord.ui.button(label="Projects", style=discord.ButtonStyle.secondary, emoji="🏗️")
    async def projects_button(self, interaction: discord.Interaction, button: Button):
        """List owned projects by full name."""
        nation = self.nation
        owned = owned_projects(nation)
        count = int(nation.get("projects") or 0)
        slots = project_slot_cap(nation)
        if owned:
            listing = "\n".join(f"• {p}" for p in owned)
            body = f"**{count}/{slots}** slots\n\n{listing}"
        else:
            body = f"**{count}/{slots}** slots\n\n*No projects found (or API flags empty).*"
        embed = embeds.info("Projects", body)
        await interaction.response.send_message(embed=embed, ephemeral=True)

    # ---- Tabs: Overview / Cities / Wars (they edit this message instead of posting a new one) ----

    def _mark_active(self, name: str) -> None:
        for key, button in (
            ("overview", self.overview_tab),
            ("cities", self.cities_tab),
            ("wars", self.wars_tab),
        ):
            button.style = (
                discord.ButtonStyle.primary if key == name else discord.ButtonStyle.secondary
            )
        show_pages = name == "cities" and self._city_pages > 1
        for item in (self._prev_page, self._next_page):
            if show_pages and item not in self.children:
                self.add_item(item)
            elif not show_pages and item in self.children:
                self.remove_item(item)
        self._prev_page.disabled = self._city_page <= 0
        self._next_page.disabled = self._city_page >= self._city_pages - 1

    async def _show_cities(self, interaction: discord.Interaction) -> None:
        self._mark_active("cities")
        embed = whois_tabs.build_cities_embed(self.nation, self._cities, self._city_page)
        await interaction.edit_original_response(embed=embed, view=self)

    async def _go_prev_page(self, interaction: discord.Interaction):
        await interaction.response.defer()
        self._city_page = max(0, self._city_page - 1)
        await self._show_cities(interaction)

    async def _go_next_page(self, interaction: discord.Interaction):
        await interaction.response.defer()
        self._city_page = min(self._city_pages - 1, self._city_page + 1)
        await self._show_cities(interaction)

    @discord.ui.button(label="Overview", style=discord.ButtonStyle.primary, emoji="🏠", row=1)
    async def overview_tab(self, interaction: discord.Interaction, button: Button):
        await interaction.response.defer()
        self._mark_active("overview")
        embed = self.overview_embed or interaction.message.embeds[0]
        await interaction.edit_original_response(embed=embed, view=self)

    @discord.ui.button(label="Cities", style=discord.ButtonStyle.secondary, emoji="🏙️", row=1)
    async def cities_tab(self, interaction: discord.Interaction, button: Button):
        await interaction.response.defer()
        try:
            self._cities = await whois_tabs.fetch_cities(
                interaction.client.pw_client, self.nation["id"]
            )
        except Exception as e:
            await interaction.followup.send(
                embed=embeds.error("Cities Unavailable", f"Could not load the cities: `{e}`"),
                ephemeral=True,
            )
            return
        self._city_page = 0
        self._city_pages = whois_tabs.page_count(self._cities)
        await self._show_cities(interaction)

    @discord.ui.button(label="Wars", style=discord.ButtonStyle.secondary, emoji="⚔️", row=1)
    async def wars_tab(self, interaction: discord.Interaction, button: Button):
        await interaction.response.defer()
        try:
            wars = await whois_tabs.fetch_wars(interaction.client.pw_client, self.nation["id"])
        except Exception as e:
            await interaction.followup.send(
                embed=embeds.error("Wars Unavailable", f"Could not load the wars: `{e}`"),
                ephemeral=True,
            )
            return
        self._mark_active("wars")
        embed = whois_tabs.build_wars_embed(self.nation, wars)
        await interaction.edit_original_response(embed=embed, view=self)




class Link(commands.Cog):
    def __init__(self, bot: commands.Bot):
        self.bot = bot

    async def _fetch_all_members(self, guild: discord.Guild) -> list[discord.Member]:
        return [m async for m in guild.fetch_members(limit=None)]

    @commands.Cog.listener()
    async def on_member_join(self, member: discord.Member):
        config = await database.get_alerts_config(member.guild.id)
        alliance_id = config.get("alliance_id") if config else None
        if not alliance_id:
            return

        try:
            nations = await self.bot.pw_client.get_alliance_members(alliance_id)
        except Exception:
            return

        def normalize(s: str) -> str:
            return s.strip().lower().lstrip("@").split("#")[0]

        candidates = {normalize(member.name)}
        if member.global_name:
            candidates.add(normalize(member.global_name))

        for nation in nations:
            tag = nation.get("discord")
            if tag and normalize(tag) in candidates:
                try:
                    await database.link_nation(member.guild.id, member.id, nation["id"])
                    try:
                        await member.send(
                            f"Welcome to Evergreen! I automatically linked your Discord "
                            f"to your nation **{nation['nation_name']}** based on your "
                            f"P&W profile. Use `/whois` anytime to check it, or `/link` "
                            f"if this was wrong."
                        )
                    except discord.Forbidden:
                        pass
                except Exception:
                    pass
                return

    @app_commands.command(name="link", description="Link a Discord member to their P&W nation")
    @app_commands.describe(
        nation="Nation ID, full nation URL, or exact nation name",
        member="Who to link (defaults to yourself; linking others needs Admin or MA)",
    )
    async def link(self, interaction: discord.Interaction, nation: str, member: discord.Member = None):
        await interaction.response.defer()
        target = member or interaction.user
        if target.id != interaction.user.id:
            if not await user_can_link_others(self.bot, interaction):
                await interaction.followup.send(
                    embed=embeds.error(
                        "Permission Denied",
                        "Only Administrators or the registered MA role can link other members.",
                    )
                )
                return

        try:
            nation_data = await resolve_nation(self.bot.pw_client, nation)
        except Exception as e:
            await interaction.followup.send(
                embed=embeds.error("Lookup Failed", f"Error contacting the P&W API: `{e}`")
            )
            return

        if not nation_data:
            await interaction.followup.send(
                embed=embeds.error("Nation Not Found", f"Couldn't find a nation matching `{nation}`.")
            )
            return

        existing_owner_id = await database.get_discord_id_for_nation(nation_data["id"])
        if existing_owner_id and existing_owner_id == target.id:
            await interaction.followup.send(
                embed=embeds.success(
                    "Already Linked",
                    f"{target.mention} is already linked to **{nation_data['nation_name']}**. Nothing changed.",
                )
            )
            return
        if existing_owner_id and existing_owner_id != target.id:
            await interaction.followup.send(
                embed=embeds.error(
                    "Already Linked",
                    f"**{nation_data['nation_name']}** is already linked to <@{existing_owner_id}>. "
                    f"Unlink that account first with `/unlink` before linking it here.",
                )
            )
            return

        if target.id == interaction.user.id:
            stored_tag = nation_data.get("discord")
            candidates = {normalize_discord_tag(target.name)}
            if target.global_name:
                candidates.add(normalize_discord_tag(target.global_name))
            if not stored_tag or normalize_discord_tag(stored_tag) not in candidates:
                await interaction.followup.send(
                    embed=embeds.error(
                        "Discord Tag Mismatch",
                        f"**{nation_data['nation_name']}**'s P&W profile has "
                        f"`{stored_tag or 'no Discord set'}` on file, which doesn't match your account. "
                        f"Update your Discord username on your P&W nation page, or ask an Admin/MA to link it for you.",
                    )
                )
                return

        try:
            await database.link_nation(interaction.guild_id, target.id, nation_data["id"])
        except Exception as e:
            await interaction.followup.send(
                embed=embeds.error("Save Failed", f"Found the nation but couldn't save the link: `{e}`")
            )
            return

        await interaction.followup.send(
            embed=embeds.success(
                "Account Linked",
                f"{target.mention} is now linked to **{nation_data['nation_name']}** "
                f"(led by {nation_data['leader_name']}).",
            )
        )

    @app_commands.command(name="unlink", description="Remove a nation link")
    @app_commands.describe(member="Who to unlink (defaults to yourself; unlinking others needs Admin or MA)")
    async def unlink(self, interaction: discord.Interaction, member: discord.Member = None):
        await interaction.response.defer(ephemeral=True)
        target = member or interaction.user

        if target.id != interaction.user.id:
            if not await user_can_link_others(self.bot, interaction):
                await interaction.followup.send(
                    embed=embeds.error(
                        "Permission Denied",
                        "Only Administrators or the registered MA role can unlink other members.",
                    )
                )
                return

        try:
            await database.unlink_nation(target.id)
        except Exception as e:
            await interaction.followup.send(embed=embeds.error("Unlink Failed", str(e)))
            return

        await interaction.followup.send(
            embed=embeds.success("Unlinked", f"{target.mention}'s nation link has been removed.")
        )

    @app_commands.command(name="whois", description="Show a full nation profile")
    @app_commands.describe(
        member="Discord member (must be linked)",
        nation="Nation ID, name, or URL (for unlinked / enemy nations)",
    )
    async def whois(
        self,
        interaction: discord.Interaction,
        member: discord.Member = None,
        nation: str = None,
    ):
        await interaction.response.defer()

        if not member and not nation:
            await interaction.followup.send(
                embed=embeds.error(
                    "Missing Input",
                    "Provide either a **Discord member** or a **nation ID / name / URL**.",
                )
            )
            return

        if member and nation:
            await interaction.followup.send(
                embed=embeds.error(
                    "Too Many Inputs",
                    "Provide either a member **or** a nation, not both.",
                )
            )
            return

        discord_user = None
        nation_data = None

        try:
            print("=== WHOIS STARTED ===")
            if member:
                nation_id = await database.get_nation_for_user(member.id)
                if not nation_id:
                    await interaction.followup.send(
                        embed=embeds.info("Not Linked", f"{member.mention} has not linked a nation.")
                    )
                    return
                print(f"=== Fetching nation {nation_id} ===")
                nation_data = await self.bot.pw_client.get_nation(nation_id)
                print("=== Nation fetched successfully ===")
                discord_user = member
            else:
                print(f"=== Resolving nation {nation} ===")
                nation_data = await resolve_nation(self.bot.pw_client, nation)
                print("=== Nation resolved ===")

            if not nation_data:
                await interaction.followup.send(
                    embed=embeds.error("Nation Not Found", "Could not find that nation.")
                )
                return

            off_wars = nation_data.get("offensive_wars") or []
            def_wars = nation_data.get("defensive_wars") or []
            off_count = sum(1 for w in off_wars if (w.get("turns_left") or 0) > 0)
            def_count = sum(1 for w in def_wars if (w.get("turns_left") or 0) > 0)

            embed = build_nation_embed(
                nation=nation_data,
                off_count=off_count,
                def_count=def_count,
                discord_user=discord_user
            )
            view = whois_persistent.build_view(
                nation_data, "overview", user_id=getattr(discord_user, "id", 0)
            )
            await interaction.followup.send(embed=embed, view=view)

        except Exception as e:
            print(f"=== WHOIS ERROR: {e} ===")
            await interaction.followup.send(
                embed=embeds.error("Lookup Failed", f"Error contacting the P&W API: `{e}`")
            )
            return

    @app_commands.command(
        name="autolink",
        description="Bulk-link every alliance member by matching P&W's stored Discord username",
    )
    @app_commands.describe(alliance_id="P&W alliance ID to pull members from (defaults to the configured one)")
    async def autolink(self, interaction: discord.Interaction, alliance_id: int = None):
        if not await user_can_link_others(self.bot, interaction):
            await interaction.response.send_message(
                embed=embeds.error(
                    "Permission Denied",
                    "Only Administrators or the registered MA role can run bulk linking.",
                ),
                ephemeral=True,
            )
            return

        await interaction.response.defer()

        if alliance_id is None:
            config = await database.get_alerts_config(interaction.guild_id)
            alliance_id = config.get("alliance_id") if config else None
        if not alliance_id:
            await interaction.followup.send(
                embed=embeds.error(
                    "No Alliance Set", "Provide `alliance_id`, or set one first with `/alerts alliance`."
                )
            )
            return

        try:
            members = await self.bot.pw_client.get_alliance_members(alliance_id)
        except Exception as e:
            await interaction.followup.send(embed=embeds.error("Lookup Failed", f"P&W API error: `{e}`"))
            return

        try:
            guild_members = await asyncio.wait_for(
                self._fetch_all_members(interaction.guild), timeout=30
            )
        except asyncio.TimeoutError:
            await interaction.followup.send(
                embed=embeds.error(
                    "Timed Out",
                    "Fetching the member list took too long (30s+). This may be a "
                    "Discord API or bot-permissions issue — check that the bot has "
                    "'View Server Members' permission and Members Intent is enabled.",
                )
            )
            return
        except Exception as e:
            await interaction.followup.send(
                embed=embeds.error("Member Fetch Failed", f"`{type(e).__name__}: {e}`")
            )
            return

        def normalize(s: str) -> str:
            bare = s.strip().lower().lstrip("@").split("#")[0]
            return bare

        member_lookup: dict[str, discord.Member] = {}
        for m in guild_members:
            member_lookup[normalize(m.name)] = m
            if m.global_name:
                member_lookup[normalize(m.global_name)] = m

        linked, skipped_no_discord, not_found = [], [], []

        for nation in members:
            discord_tag = nation.get("discord")
            if not discord_tag or not discord_tag.strip():
                skipped_no_discord.append(nation["nation_name"])
                continue
            match = member_lookup.get(normalize(discord_tag))
            if not match:
                not_found.append(f"{nation['nation_name']} (`{discord_tag}`)")
                continue

            try:
                await database.link_nation(interaction.guild_id, match.id, nation["id"])
                linked.append(f"{match.mention} → **{nation['nation_name']}**")
            except Exception:
                not_found.append(f"{nation['nation_name']} (`{discord_tag}`) — save failed")

        lines = [
            f"**Searched {len(guild_members)} server members** against {len(members)} alliance nations.\n"
            f"**Linked:** {len(linked)} | **No Discord set on nation:** {len(skipped_no_discord)} | **Not found in server:** {len(not_found)}"
        ]

        if linked:
            lines.append("\n**Linked:**\n" + "\n".join(linked[:20]))
            if len(linked) > 20:
                lines.append(f"*+{len(linked) - 20} more*")

        if not_found:
            lines.append("\n**Could not match (check manually):**\n" + "\n".join(not_found[:15]))
            if len(not_found) > 15:
                lines.append(f"*+{len(not_found) - 15} more*")

        await interaction.followup.send(embed=embeds.success("Auto-Link Complete", "\n".join(lines)))


async def setup(bot: commands.Bot):
    bot.add_dynamic_items(whois_persistent.WhoisButton)
    await bot.add_cog(Link(bot))
