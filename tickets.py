"""
Interview tickets for new recruits.

/ticket setup  (admin only)
    Posts the "EVERGREEN Interview ticket" embed with a Create Ticket
    button in the channel where the command is run.

Create Ticket button
    Creates a private channel named interview-<username> inside an
    "Interview" category (any category whose name starts with "interview",
    archive categories are skipped; one is created if none exists).
    Only the applicant, the staff roles (Everlord, Coordinator, Steward,
    Seed Bearer) and the bot can see it. The bot then posts the welcome /
    induction embed. One open ticket per person.

/interview questions set   (staff or admin)
    Sets the FULL welcome / induction message (not just the questions).
    Supports placeholders: {alliance_link} {reviewer} {edit_url}
/interview questions view  (staff or admin)
/interview questions reset (staff or admin)  - back to the built-in message

Closing a ticket: staff simply delete the channel in Discord.

A ticket is recognised by its channel topic ("evergreen-ticket:<discord user id>").
Custom message is stored in the interview_settings table (questions column).
If the table is missing, the built-in message is used.
"""

import re

import discord
from discord import app_commands
from discord.ext import commands

from utils import database, embeds

CREATE_BUTTON_ID = "evergreen_ticket:create"
TICKET_TOPIC_PREFIX = "evergreen-ticket:"
EDIT_URL = "https://politicsandwar.com/nation/edit/"
INTERVIEW_CATEGORY_NAME = "Interview"
MAX_CHANNELS_PER_CATEGORY = 50
MAX_MESSAGE_LEN = 3500  # keeps the welcome embed under Discord's 4096 limit

# Compared after lower-casing and stripping everything except letters
# and digits, so "Seed Bearer", "seedbearer" and "🌱 Seed-Bearer" all match.
STAFF_ROLE_KEYS = {"everlord", "coordinator", "steward", "seedbearer"}
# Roles pinged when a ticket opens (same as the Locutus welcome message).
PING_ROLE_KEYS = {"everlord", "seedbearer"}

DEFAULT_QUESTIONS = """Q1. Are you able to check Politics & War and Discord on a daily basis?

Q2. What is your timezone?

Q3. Are you willing to take part in raiding and military actions as part of learning the game and growing your nation?

Q4. What made you choose EVERGREEN over other alliances?

Q5. Have you played Politics and War before? If so, which alliances were you part of and for how long? If not, what about the game interests you most?

Q6. What strengths, skills, or activity can you contribute to EVERGREEN?

Q7. If required, are you willing to fight alliance enemies and follow war plans during conflicts?

Q8. Alliance wars may require sacrificing money or infrastructure for the greater good. Are you prepared to prioritize alliance objectives when necessary?

Q9. **OPSEC (Operational Security)** refers to sensitive alliance information. All content within this Discord is considered OPSEC and must not be shared outside the alliance. Do you understand and accept this rule?

Q10. Are you willing to follow leadership decisions and orders, particularly during wartime?

Q11. If you choose to leave the alliance in the future, do you agree to clear any outstanding obligations first?"""

# Kept so other code that imports QUESTIONS keeps working.
QUESTIONS = DEFAULT_QUESTIONS

# Built-in full template (used when no custom message is stored).
# Placeholders: {alliance_link} {reviewer} {edit_url}
DEFAULT_WELCOME_TEMPLATE = """# Welcome to the Evergreen induction process!

If you haven't yet, please apply to the alliance in game by going to the alliance page, and clicking Join: {alliance_link}

After doing so please complete the following steps:

1. Go to "[Edit]({edit_url})" in-game. At the bottom you'll find a place to enter your discord ID. Paste it in there and press "Save Changes".

2. Return here and type the following command into chat:
`/register nation:Your nation name`
This links your nation to our system.

^ This command must be typed manually and exactly. **Do not copy-paste it**, and ensure your nation name is spelled correctly.

3. Answer these questions here to complete your interview:

```
{questions}
```

Once you complete all steps, {reviewer} will review your application and proceed with the next stage.

**Welcome to the Evergreen.**"""


def _key(text: str) -> str:
    return re.sub(r"[^a-z0-9]", "", text.lower())


def _roles_by_key(guild: discord.Guild, keys: set[str]) -> list[discord.Role]:
    return [r for r in guild.roles if _key(r.name) in keys]


def _find_existing_ticket(guild: discord.Guild, user_id: int) -> discord.TextChannel | None:
    topic = f"{TICKET_TOPIC_PREFIX}{user_id}"
    for channel in guild.text_channels:
        if channel.topic == topic:
            return channel
    return None


def _channel_name(user: discord.abc.User) -> str:
    clean = re.sub(r"[^a-z0-9-]", "", user.name.lower())[:80]
    return f"interview-{clean or user.id}"


# ---------------------------------------------------------------- categories

def _interview_categories(guild: discord.Guild) -> list[discord.CategoryChannel]:
    """Categories whose name starts with 'interview' (emoji/punctuation ignored).
    Archive categories are skipped."""
    out = []
    for cat in guild.categories:
        k = _key(cat.name)
        if k.startswith("interview") and "archive" not in k:
            out.append(cat)
    return out


async def _pick_interview_category(
    guild: discord.Guild, staff_roles: list[discord.Role]
) -> discord.CategoryChannel | None:
    for cat in _interview_categories(guild):
        if len(cat.channels) < MAX_CHANNELS_PER_CATEGORY:
            return cat

    # None exists (or all are full): create one.
    existing = len(_interview_categories(guild))
    name = INTERVIEW_CATEGORY_NAME if existing == 0 else f"{INTERVIEW_CATEGORY_NAME} {existing + 1}"
    overwrites = {
        guild.default_role: discord.PermissionOverwrite(view_channel=False),
        guild.me: discord.PermissionOverwrite(
            view_channel=True, send_messages=True, embed_links=True, manage_channels=True
        ),
    }
    for role in staff_roles:
        overwrites[role] = discord.PermissionOverwrite(view_channel=True, send_messages=True)
    try:
        return await guild.create_category(name, overwrites=overwrites, reason="Interview tickets")
    except discord.HTTPException as e:
        print(f"[tickets] could not create the {name} category: {e}")
        return None


# ----------------------------------------------------------------- questions / welcome message

def _table_url() -> str:
    return f"{database._base_url}/rest/v1/interview_settings"


async def load_questions(guild_id: int) -> str:
    """Custom full welcome message for this server, or empty string for built-in."""
    try:
        params = {"guild_id": f"eq.{guild_id}", "select": "questions"}
        async with database._session.get(_table_url(), params=params) as resp:
            if resp.status != 200:
                return ""
            data = await resp.json()
        if data and (data[0].get("questions") or "").strip():
            return data[0]["questions"]
    except Exception as e:
        print(f"[tickets] could not load custom welcome message: {e}")
    return ""


async def _save_questions(guild_id: int, text: str | None, user_id: int) -> None:
    """text=None clears the custom message (back to the default)."""
    url = f"{_table_url()}?on_conflict=guild_id"
    payload = {"guild_id": guild_id, "questions": text, "updated_by": user_id}
    headers = {"Prefer": "resolution=merge-duplicates,return=minimal"}
    async with database._session.post(url, json=payload, headers=headers) as resp:
        if resp.status in (200, 201, 204):
            return
        body = await resp.text()
        if resp.status == 404 or "interview_settings" in body:
            raise RuntimeError(
                "The interview_settings table doesn't exist yet. "
                "Create it once on your Railway Postgres, then try again."
            )
        raise RuntimeError(f"Database error {resp.status}: {body[:200]}")


def _is_staff(interaction: discord.Interaction) -> bool:
    if interaction.permissions.administrator:
        return True
    member = interaction.user
    roles = getattr(member, "roles", [])
    return any(_key(r.name) in STAFF_ROLE_KEYS for r in roles)


# ------------------------------------------------------------------ welcome

async def _alliance_url(guild_id: int) -> str | None:
    try:
        config = await database.get_alerts_config(guild_id)
    except Exception as e:
        print(f"[tickets] could not read alliance id: {e}")
        return None
    alliance_id = config.get("alliance_id") if config else None
    if not alliance_id:
        return None
    return f"https://politicsandwar.com/alliance/id={alliance_id}"


def build_welcome_embed(
    applicant: discord.abc.User,
    alliance_url: str | None,
    reviewer_mention: str,
    custom_template: str = "",
) -> discord.Embed:
    alliance_link = f"[Alliance page]({alliance_url})" if alliance_url else "the alliance page"

    if custom_template and custom_template.strip():
        # Full custom message. Support a few placeholders.
        # Keep any ``` code fences the staff put around the questions so they
        # render as a proper Discord code block (the box you want).
        description = (
            custom_template
            .replace("{alliance_link}", alliance_link)
            .replace("{reviewer}", reviewer_mention)
            .replace("{edit_url}", EDIT_URL)
            .replace("{applicant}", applicant.name)
            .replace("{questions}", DEFAULT_QUESTIONS)
        )
    else:
        # Built-in structured template – questions go inside a code fence,
        # so strip any ``` that might be inside the questions themselves.
        safe_questions = DEFAULT_QUESTIONS.replace("```", "'''")
        description = DEFAULT_WELCOME_TEMPLATE.format(
            alliance_link=alliance_link,
            edit_url=EDIT_URL,
            questions=safe_questions,
            reviewer=reviewer_mention,
        )

    embed = discord.Embed(
        title=f"Welcome to Evergreen 🍃 {applicant.name}",
        description=description[:4096],
        color=discord.Color.green(),
    )
    embed.set_footer(text=embeds.FOOTER_TEXT)
    return embed


async def create_ticket(interaction: discord.Interaction) -> None:
    guild = interaction.guild
    if guild is None:
        return await interaction.response.send_message("This only works in a server.", ephemeral=True)

    await interaction.response.defer(ephemeral=True)
    user = interaction.user

    existing = _find_existing_ticket(guild, user.id)
    if existing:
        return await interaction.followup.send(
            f"You already have an open ticket: {existing.mention}", ephemeral=True
        )

    staff_roles = _roles_by_key(guild, STAFF_ROLE_KEYS)
    if not staff_roles:
        print(f"[tickets] no staff roles found in guild {guild.id} (looked for {sorted(STAFF_ROLE_KEYS)})")
        return await interaction.followup.send(
            "I couldn't find the staff roles (Everlord, Coordinator, Steward, Seed Bearer), "
            "so I didn't open a ticket. Please tell an admin.",
            ephemeral=True,
        )

    visible = discord.PermissionOverwrite(
        view_channel=True,
        send_messages=True,
        read_message_history=True,
        attach_files=True,
        embed_links=True,
    )
    overwrites = {
        guild.default_role: discord.PermissionOverwrite(view_channel=False),
        user: visible,
        guild.me: discord.PermissionOverwrite(
            view_channel=True, send_messages=True, embed_links=True, manage_channels=True
        ),
    }
    for role in staff_roles:
        overwrites[role] = visible

    # Tickets go under an "Interview" category; fall back to the ticket room's category.
    category = await _pick_interview_category(guild, staff_roles)
    if category is None:
        category = getattr(interaction.channel, "category", None)

    try:
        channel = await guild.create_text_channel(
            _channel_name(user),
            category=category,
            overwrites=overwrites,
            topic=f"{TICKET_TOPIC_PREFIX}{user.id}",
            reason=f"Interview ticket for {user}",
        )
    except discord.HTTPException as e:
        print(f"[tickets] could not create channel: {e}")
        return await interaction.followup.send(
            "I couldn't create your ticket channel. Please tell an admin to check "
            "my Manage Channels permission.",
            ephemeral=True,
        )

    ping_roles = [r for r in staff_roles if _key(r.name) in PING_ROLE_KEYS]
    seed_bearer = next((r for r in staff_roles if _key(r.name) == "seedbearer"), None)
    reviewer = seed_bearer.mention if seed_bearer else "Seedbearer"

    alliance_url = await _alliance_url(guild.id)
    custom_template = await load_questions(guild.id)
    embed = build_welcome_embed(user, alliance_url, reviewer, custom_template)
    mentions = " ".join([user.mention] + [r.mention for r in ping_roles])

    try:
        await channel.send(
            content=mentions,
            embed=embed,
            allowed_mentions=discord.AllowedMentions(users=True, roles=True),
        )
    except discord.HTTPException as e:
        print(f"[tickets] could not post welcome embed in #{channel.name}: {e}")

    await interaction.followup.send(f"Your ticket is ready: {channel.mention}", ephemeral=True)


class TicketCreateView(discord.ui.View):
    """Persistent view: one fixed custom_id, so the button keeps working
    after every restart/redeploy."""

    def __init__(self):
        super().__init__(timeout=None)

    @discord.ui.button(label="Create Ticket", style=discord.ButtonStyle.primary, custom_id=CREATE_BUTTON_ID)
    async def create(self, interaction: discord.Interaction, button: discord.ui.Button):
        try:
            await create_ticket(interaction)
        except Exception as e:
            import traceback

            traceback.print_exc()
            msg = f"Something went wrong opening your ticket: `{str(e)[:150]}`"
            if interaction.response.is_done():
                await interaction.followup.send(msg, ephemeral=True)
            else:
                await interaction.response.send_message(msg, ephemeral=True)


class Tickets(commands.Cog):
    def __init__(self, bot: commands.Bot):
        self.bot = bot

    async def cog_load(self):
        self.bot.add_view(TicketCreateView())

    ticket_group = app_commands.Group(
        name="ticket",
        description="Interview ticket tools",
        default_permissions=discord.Permissions(administrator=True),
        guild_only=True,
    )

    @ticket_group.command(name="setup", description="Post the Create Ticket button in this channel")
    async def setup_panel(self, interaction: discord.Interaction):
        embed = discord.Embed(
            title="EVERGREEN Interview ticket",
            description="click the button below to create a ticket",
            color=discord.Color.green(),
        )
        embed.set_footer(text=embeds.FOOTER_TEXT)
        try:
            await interaction.channel.send(embed=embed, view=TicketCreateView())
        except discord.HTTPException as e:
            return await interaction.response.send_message(
                f"I couldn't post here: `{e}`. Check that I can send messages in this channel.",
                ephemeral=True,
            )
        await interaction.response.send_message("Ticket panel posted.", ephemeral=True)

    # ---- /interview questions set | view | reset ----
    # Now sets the FULL welcome / induction message (not only the questions).

    interview_group = app_commands.Group(
        name="interview",
        description="Interview settings",
        guild_only=True,
    )
    questions_group = app_commands.Group(
        name="questions",
        description="The full welcome / induction message shown in new tickets",
        parent=interview_group,
    )

    @questions_group.command(
        name="set",
        description="Set the FULL welcome message (not just questions). Use \\n or attach a .txt",
    )
    @app_commands.describe(
        message="The full welcome text. Use \\n for new lines. Placeholders: {alliance_link} {reviewer} {edit_url}",
        file="Or attach a .txt file with the full message",
    )
    async def questions_set(
        self,
        interaction: discord.Interaction,
        message: str = None,
        file: discord.Attachment = None,
    ):
        if not _is_staff(interaction):
            return await interaction.response.send_message(
                "Only admins and staff (Everlord, Coordinator, Steward, Seed Bearer) can do this.",
                ephemeral=True,
            )
        await interaction.response.defer(ephemeral=True)

        text = message or ""
        if file is not None:
            if file.size > 30_000:
                return await interaction.followup.send("That file is too big (max 30 KB).", ephemeral=True)
            try:
                text = (await file.read()).decode("utf-8", errors="replace")
            except Exception as e:
                return await interaction.followup.send(f"Couldn't read the file: `{e}`", ephemeral=True)
        text = text.replace("\\n", "\n").strip()

        if not text:
            return await interaction.followup.send(
                "Give me the full welcome message in `message`, or attach a .txt file.\n"
                "Placeholders you can use: `{alliance_link}` `{reviewer}` `{edit_url}`",
                ephemeral=True,
            )
        if len(text) > MAX_MESSAGE_LEN:
            return await interaction.followup.send(
                f"Too long ({len(text)} characters). The limit is {MAX_MESSAGE_LEN} so it fits in the ticket embed.",
                ephemeral=True,
            )
        try:
            await _save_questions(interaction.guild_id, text, interaction.user.id)
        except Exception as e:
            return await interaction.followup.send(f"Couldn't save: {e}", ephemeral=True)

        preview = text[:1500]
        await interaction.followup.send(
            f"Full welcome message updated. New tickets will use it.\n"
            f"```\n{preview.replace('```', chr(39) * 3)}\n```\n"
            "Use `/interview questions view` to see the whole thing.",
            ephemeral=True,
        )

    @questions_group.command(name="view", description="View the current full welcome message")
    async def questions_view(self, interaction: discord.Interaction):
        if not _is_staff(interaction):
            return await interaction.response.send_message(
                "Only admins and staff can do this.", ephemeral=True
            )
        await interaction.response.defer(ephemeral=True)
        text = await load_questions(interaction.guild_id)
        if text:
            label = "Custom full welcome message"
            body = text
        else:
            label = "Welcome message (built-in default)"
            body = DEFAULT_WELCOME_TEMPLATE.format(
                alliance_link="[Alliance page](...)",
                edit_url=EDIT_URL,
                questions=DEFAULT_QUESTIONS,
                reviewer="@Seed Bearer",
            )
        await interaction.followup.send(
            f"**{label}:**\n```\n{body[:1800].replace('```', chr(39) * 3)}\n```",
            ephemeral=True,
        )

    @questions_group.command(name="reset", description="Go back to the built-in full welcome message")
    async def questions_reset(self, interaction: discord.Interaction):
        if not _is_staff(interaction):
            return await interaction.response.send_message(
                "Only admins and staff can do this.", ephemeral=True
            )
        await interaction.response.defer(ephemeral=True)
        try:
            await _save_questions(interaction.guild_id, None, interaction.user.id)
        except Exception as e:
            return await interaction.followup.send(f"Couldn't reset: {e}", ephemeral=True)
        await interaction.followup.send("Back to the built-in full welcome message.", ephemeral=True)


async def setup(bot: commands.Bot):
    await bot.add_cog(Tickets(bot))
