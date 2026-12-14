"""
Discord UI for Evergreen Academy: exam taking, submission and IA grading.

Everything a member sees is ephemeral (private). All state lives in the
database, never in the view, so a restart loses nothing: the member just
runs /academy exam again and resumes where they stopped.
"""

import logging
import os
import re
from datetime import datetime, timezone

import discord

from utils import academy_db, database, embeds
from utils import academy_logic as L

log = logging.getLogger("evergreen-academy")

# Academy only runs in these servers. Default = the Evergreen main server id that
# already appears in cogs/ai.py (AI_KNOWLEDGE_SHARE_GUILDS default).
ACADEMY_GUILD_IDS = {
    int(x) for x in re.findall(r"\d+", os.environ.get("ACADEMY_GUILD_IDS", "1465001021767155984"))
}

# The previous Academy cog already sent submissions to this IA channel (env override
# ACADEMY_SUBMISSION_CHANNEL_ID). It stays the fallback so nothing needs re-configuring;
# /academy-admin settings overrides it.
FALLBACK_GRADING_CHANNEL_ID = int(os.environ.get("ACADEMY_SUBMISSION_CHANNEL_ID", "1581764993341456677") or 0)

VIEW_TIMEOUT = 840  # seconds; Discord interaction tokens last 15 minutes
GRADE_OPEN_ID = "academy:grade:open"


# ---------------------------------------------------------------------------
# Permissions
# ---------------------------------------------------------------------------

def guild_ok(guild_id: int | None) -> bool:
    return bool(guild_id) and int(guild_id) in ACADEMY_GUILD_IDS


async def is_ia(interaction: discord.Interaction) -> bool:
    """IA role (from /govrole) or server Administrator. Fails closed on any error."""
    user = interaction.user
    if not isinstance(user, discord.Member) or not interaction.guild_id:
        return False
    if user.guild_permissions.administrator:
        return True
    try:
        role_id = await database.get_guild_role(interaction.guild_id, "IA")
    except Exception as e:  # database hiccup or unexpected response: deny
        log.warning("[academy] IA role lookup failed: %s: %s", type(e).__name__, e)
        return False
    return bool(role_id) and any(r.id == int(role_id) for r in user.roles)


async def grading_channel(guild: discord.Guild):
    """The IA channel: the /academy-admin settings value, else the older configured channel."""
    settings = await academy_db.get_settings(guild.id)
    cid = settings.get("grading_channel_id") if settings else None
    channel = guild.get_channel(int(cid)) if cid else None
    if channel is None and FALLBACK_GRADING_CHANNEL_ID:
        channel = guild.get_channel(FALLBACK_GRADING_CHANNEL_ID)
    return channel


def _epoch(iso: str | None) -> int:
    try:
        return int(datetime.fromisoformat(str(iso).replace("Z", "+00:00")).timestamp())
    except (TypeError, ValueError):
        return int(datetime.now(timezone.utc).timestamp())


def progress_bar(done: int, total: int, width: int = 10) -> str:
    if total <= 0:
        return ""
    filled = round(width * done / total)
    return "▰" * filled + "▱" * (width - filled)


# ---------------------------------------------------------------------------
# Base views
# ---------------------------------------------------------------------------

class OwnerView(discord.ui.View):
    """A view only its owner can press. Used for every private Academy screen."""

    def __init__(self, owner_id: int, timeout: float = VIEW_TIMEOUT):
        super().__init__(timeout=timeout)
        self.owner_id = int(owner_id)
        self.last_interaction: discord.Interaction | None = None

    async def interaction_check(self, interaction: discord.Interaction) -> bool:
        if interaction.user.id != self.owner_id:
            await interaction.response.send_message("This screen belongs to someone else.", ephemeral=True)
            return False
        if not guild_ok(interaction.guild_id):
            await interaction.response.send_message("Evergreen Academy isn't available here.", ephemeral=True)
            return False
        self.last_interaction = interaction
        return True

    async def on_timeout(self) -> None:
        li = self.last_interaction
        if li is None:
            return
        try:
            await li.edit_original_response(view=None)
        except discord.HTTPException:
            pass

    async def on_error(self, interaction: discord.Interaction, error: Exception, item) -> None:
        log.exception("[academy] view error", exc_info=error)
        msg = "Something went wrong. Your saved answers are safe. Please try again."
        try:
            if interaction.response.is_done():
                await interaction.followup.send(msg, ephemeral=True)
            else:
                await interaction.response.send_message(msg, ephemeral=True)
        except discord.HTTPException:
            pass


class GradeBase(OwnerView):
    """Grading screens: owner AND still authorised as IA on every click."""

    async def interaction_check(self, interaction: discord.Interaction) -> bool:
        if not await super().interaction_check(interaction):
            return False
        if not await is_ia(interaction):
            await interaction.response.send_message("Only IA can grade examinations.", ephemeral=True)
            return False
        return True


class SafeModal(discord.ui.Modal):
    async def on_error(self, interaction: discord.Interaction, error: Exception) -> None:
        log.exception("[academy] modal error", exc_info=error)
        msg = "Something went wrong. Please try again."
        try:
            if interaction.response.is_done():
                await interaction.followup.send(msg, ephemeral=True)
            else:
                await interaction.response.send_message(msg, ephemeral=True)
        except discord.HTTPException:
            pass


# ---------------------------------------------------------------------------
# Exam taking
# ---------------------------------------------------------------------------

def question_embed(rows: list[dict], index: int) -> discord.Embed:
    row = rows[index - 1]
    answered = sum(1 for r in rows if (r.get("answer") or "").strip())
    lines = [f"**{L.truncate(row['question'], 3000)}**"]
    if row["qtype"] == "mcq":
        lines.append("")
        lines.extend(f"**{L.LETTERS[i]})** {o}" for i, o in enumerate(row.get("options") or []))
    embed = discord.Embed(
        title=f"Question {index} of {len(rows)} · {L.fmt_marks(row['marks'])} mark(s)",
        description="\n".join(lines),
        color=embeds.BRAND_COLOR,
    )
    embed.add_field(name="Type", value=L.QTYPE_LABEL.get(row["qtype"], "?"), inline=True)
    embed.add_field(name="Progress", value=f"{progress_bar(answered, len(rows))} {answered}/{len(rows)} answered", inline=True)
    current = row.get("answer")
    if current:
        shown = L.option_text(row, current) if row["qtype"] in ("mcq", "tf") else current
        embed.add_field(name="Your answer so far", value=L.truncate(shown, 1000), inline=False)
    embed.set_footer(text="Evergreen Academy · answers save as you go")
    return embed


class _McqSelect(discord.ui.Select):
    def __init__(self, row: dict):
        opts = [
            discord.SelectOption(
                label=f"{L.LETTERS[i]}) {o}"[:100], value=L.LETTERS[i],
                default=(row.get("answer") == L.LETTERS[i]),
            )
            for i, o in enumerate(row.get("options") or [])
        ]
        super().__init__(placeholder="Choose your answer", min_values=1, max_values=1, options=opts, row=0)
        self.position = int(row["position"])

    async def callback(self, interaction: discord.Interaction):
        v: ExamView = self.view
        await interaction.response.defer()
        await save_and_advance(interaction, v, self.position, self.values[0])


class _TfButton(discord.ui.Button):
    def __init__(self, value: bool, row: dict):
        chosen = row.get("answer") == ("true" if value else "false")
        super().__init__(
            label="True" if value else "False",
            style=discord.ButtonStyle.success if chosen else discord.ButtonStyle.secondary,
            row=0,
        )
        self.value = "true" if value else "false"
        self.position = int(row["position"])

    async def callback(self, interaction: discord.Interaction):
        v: ExamView = self.view
        await interaction.response.defer()
        await save_and_advance(interaction, v, self.position, self.value)


class _WriteButton(discord.ui.Button):
    def __init__(self, row: dict):
        has = bool((row.get("answer") or "").strip())
        super().__init__(
            label="Edit my answer" if has else "Write my answer",
            emoji="✏️", style=discord.ButtonStyle.primary, row=0,
        )
        self.row_data = row

    async def callback(self, interaction: discord.Interaction):
        v: ExamView = self.view
        await interaction.response.send_modal(AnswerModal(v, self.row_data))


class _NavButton(discord.ui.Button):
    def __init__(self, label: str, target: int, disabled: bool):
        super().__init__(label=label, style=discord.ButtonStyle.secondary, disabled=disabled, row=1)
        self.target = target

    async def callback(self, interaction: discord.Interaction):
        v: ExamView = self.view
        await interaction.response.defer()
        await render_exam(interaction, v.session_id, v.owner_id, self.target)


class _ReviewButton(discord.ui.Button):
    def __init__(self):
        super().__init__(label="Review & submit", emoji="📋", style=discord.ButtonStyle.success, row=1)

    async def callback(self, interaction: discord.Interaction):
        v: ExamView = self.view
        await interaction.response.defer()
        await render_exam(interaction, v.session_id, v.owner_id, 1, review=True)


class ExamView(OwnerView):
    def __init__(self, session_id: int, owner_id: int, rows: list[dict], index: int):
        super().__init__(owner_id)
        self.session_id = session_id
        self.rows = rows
        self.index = index
        row = rows[index - 1]
        if row["qtype"] == "mcq":
            self.add_item(_McqSelect(row))
        elif row["qtype"] == "tf":
            self.add_item(_TfButton(True, row))
            self.add_item(_TfButton(False, row))
        else:
            self.add_item(_WriteButton(row))
        self.add_item(_NavButton("◀ Back", index - 1, disabled=index <= 1))
        self.add_item(_NavButton("Next ▶", index + 1, disabled=index >= len(rows)))
        self.add_item(_ReviewButton())


class AnswerModal(SafeModal):
    def __init__(self, view: ExamView, row: dict):
        super().__init__(title=f"Question {row['position']}"[:45])
        long = row["qtype"] == "long"
        limit = L.LONG_MAX if long else L.SHORT_MAX
        existing = (row.get("answer") or "")[:limit] or None
        self.answer = discord.ui.TextInput(
            label="Your answer", required=True, max_length=limit, default=existing,
            style=discord.TextStyle.paragraph if long else discord.TextStyle.short,
            placeholder="Type your answer here",
        )
        self.add_item(self.answer)
        self.view_ref = view
        self.position = int(row["position"])

    async def on_submit(self, interaction: discord.Interaction):
        await interaction.response.defer()
        await save_and_advance(interaction, self.view_ref, self.position, self.answer.value.strip())


async def save_and_advance(interaction: discord.Interaction, view: ExamView, position: int, answer: str) -> None:
    ok = await academy_db.save_answer(view.session_id, interaction.user.id, position, answer)
    if not ok:
        await interaction.edit_original_response(
            embed=embeds.error("Exam closed", "This attempt is no longer open, so your answer was not saved."),
            view=None,
        )
        return
    total = len(view.rows)
    if view.index < total:
        await render_exam(interaction, view.session_id, view.owner_id, view.index + 1)
    else:
        await render_exam(interaction, view.session_id, view.owner_id, 1, review=True)


async def render_exam(interaction: discord.Interaction, session_id: int, owner_id: int,
                      index: int, review: bool = False) -> None:
    """Draw a question (or the review page) from the database. Interaction must be deferred."""
    session = await academy_db.get_session(session_id)
    if not session or int(session["discord_user_id"]) != int(owner_id) or session["status"] != "in_progress":
        await interaction.edit_original_response(
            embed=embeds.info("Exam closed", "This attempt is no longer open."), view=None)
        return
    rows = await academy_db.get_member_answers(session_id)
    if not rows:
        await interaction.edit_original_response(embed=embeds.error("Exam", "No questions found."), view=None)
        return
    if review:
        view = ReviewView(session_id, owner_id, rows)
        embed = review_embed(rows)
    else:
        index = max(1, min(index, len(rows)))
        await academy_db.set_current_index(session_id, index)
        view = ExamView(session_id, owner_id, rows, index)
        embed = question_embed(rows, index)
    view.last_interaction = interaction
    await interaction.edit_original_response(embed=embed, view=view)


# ---- review & submit ---------------------------------------------------------

def review_embed(rows: list[dict]) -> discord.Embed:
    lines = []
    missing = 0
    for r in rows:
        ans = (r.get("answer") or "").strip()
        if ans:
            shown = L.option_text(r, ans) if r["qtype"] in ("mcq", "tf") else ans
            lines.append(f"✅ **Q{r['position']}** {L.truncate(r['question'], 55)}\n   ↳ {L.truncate(shown.replace(chr(10), ' '), 70)}")
        else:
            missing += 1
            lines.append(f"⚠️ **Q{r['position']}** {L.truncate(r['question'], 55)}\n   ↳ *not answered*")
    done = len(rows) - missing
    tail = (
        "\n\nEverything is answered. Check your answers, then submit."
        if not missing else f"\n\n**{missing} question(s) still need an answer** before you can submit."
    )
    embed = discord.Embed(
        title="Review your answers",
        description=L.truncate("\n".join(lines), 3600) + tail,
        color=embeds.INFO_COLOR,
    )
    embed.add_field(name="Progress", value=f"{progress_bar(done, len(rows))} {done}/{len(rows)}", inline=False)
    embed.set_footer(text="Evergreen Academy · you cannot change answers after submitting")
    return embed


class _JumpSelect(discord.ui.Select):
    def __init__(self, rows: list[dict]):
        opts = [
            discord.SelectOption(
                label=f"Q{r['position']} · {L.truncate(r['question'], 70)}"[:100],
                value=str(r["position"]),
                description=("answered" if (r.get("answer") or "").strip() else "not answered"),
            )
            for r in rows[:25]
        ]
        super().__init__(placeholder="Go back to a question…", options=opts, row=0)

    async def callback(self, interaction: discord.Interaction):
        v: ReviewView = self.view
        await interaction.response.defer()
        await render_exam(interaction, v.session_id, v.owner_id, int(self.values[0]))


class ReviewView(OwnerView):
    def __init__(self, session_id: int, owner_id: int, rows: list[dict]):
        super().__init__(owner_id)
        self.session_id = session_id
        self.rows = rows
        self.add_item(_JumpSelect(rows))
        unanswered = any(not (r.get("answer") or "").strip() for r in rows)

        submit = discord.ui.Button(label="Submit exam", emoji="📨", style=discord.ButtonStyle.success,
                                   disabled=unanswered, row=1)
        submit.callback = self._submit
        back = discord.ui.Button(label="Back to questions", style=discord.ButtonStyle.secondary, row=1)
        back.callback = self._back
        discard = discord.ui.Button(label="Discard attempt", style=discord.ButtonStyle.danger, row=2)
        discard.callback = self._discard
        for b in (submit, back, discard):
            self.add_item(b)

    async def _back(self, interaction: discord.Interaction):
        await interaction.response.defer()
        await render_exam(interaction, self.session_id, self.owner_id, 1)

    async def _submit(self, interaction: discord.Interaction):
        await interaction.response.defer()
        view = ConfirmView(self.owner_id, self.session_id, mode="submit")
        view.last_interaction = interaction
        await interaction.edit_original_response(
            embed=embeds.warning(
                "Submit this exam?",
                "Once submitted your answers are locked and sent to IA for grading. "
                "You can't change them afterwards.",
            ),
            view=view,
        )

    async def _discard(self, interaction: discord.Interaction):
        await interaction.response.defer()
        view = ConfirmView(self.owner_id, self.session_id, mode="discard")
        view.last_interaction = interaction
        await interaction.edit_original_response(
            embed=embeds.warning("Discard this attempt?", "Your saved answers for this attempt will be thrown away. You can start again later."),
            view=view,
        )


class ConfirmView(OwnerView):
    def __init__(self, owner_id: int, session_id: int, mode: str):
        super().__init__(owner_id)
        self.session_id = session_id
        self.mode = mode
        yes = discord.ui.Button(
            label="Yes, submit" if mode == "submit" else "Yes, discard",
            style=discord.ButtonStyle.success if mode == "submit" else discord.ButtonStyle.danger,
        )
        yes.callback = self._yes
        no = discord.ui.Button(label="Go back", style=discord.ButtonStyle.secondary)
        no.callback = self._no
        self.add_item(yes)
        self.add_item(no)

    async def _no(self, interaction: discord.Interaction):
        await interaction.response.defer()
        await render_exam(interaction, self.session_id, self.owner_id, 1, review=True)

    async def _yes(self, interaction: discord.Interaction):
        await interaction.response.defer()
        for item in self.children:
            item.disabled = True  # stop a second click while we work
        try:
            await interaction.edit_original_response(view=self)
        except discord.HTTPException:
            pass
        self.stop()
        if self.mode == "discard":
            ok = await academy_db.abandon_session(self.session_id, interaction.user.id)
            await interaction.edit_original_response(
                embed=embeds.info("Attempt discarded", "Run `/academy exam` to start again.") if ok
                else embeds.error("Exam", "This attempt was already closed."),
                view=None,
            )
            return
        await submit_exam(interaction, self.session_id)


class BeginView(OwnerView):
    def __init__(self, owner_id: int, session_id: int):
        super().__init__(owner_id)
        self.session_id = session_id
        begin = discord.ui.Button(label="Begin exam", emoji="▶️", style=discord.ButtonStyle.success)
        begin.callback = self._begin
        self.add_item(begin)

    async def _begin(self, interaction: discord.Interaction):
        await interaction.response.defer()
        await render_exam(interaction, self.session_id, self.owner_id, 1)


# ---- starting an exam ------------------------------------------------------------

async def start_exam(interaction: discord.Interaction, exam_id: int) -> None:
    """Begin or resume an exam. Interaction must already be deferred."""
    gid, uid = interaction.guild_id, interaction.user.id

    def fail(title: str, text: str):
        return interaction.edit_original_response(embed=embeds.error(title, text), view=None)

    exam = await academy_db.get_exam(gid, exam_id)
    if not exam or not exam["active"]:
        return await fail("Exam unavailable", "That exam isn't open right now.")

    if await grading_channel(interaction.guild) is None:
        return await fail("Exams aren't open yet",
                          "The IA grading channel isn't set (or I can't see it), so submissions would have nowhere to go. "
                          "An administrator can fix this with `/academy-admin settings`.")

    open_session = await academy_db.get_open_session(gid, uid, exam_id)
    if open_session:
        await render_exam(interaction, open_session["id"], uid, int(open_session.get("current_index") or 1))
        return

    last = await academy_db.latest_submission(gid, uid, exam_id)
    if last and last["status"] in ("pending", "graded") and not exam.get("allow_retake"):
        if last["status"] == "pending":
            return await fail("Already submitted", f"Your submission **{L.make_ref(last['id'])}** is waiting for IA to grade it.")
        return await fail("Already completed",
                          f"You've already completed this exam (**{L.make_ref(last['id'])}**). "
                          "Ask IA if you need to retake it.")

    questions = await academy_db.get_exam_questions(exam_id)
    if not questions:
        return await fail("Exam unavailable", "This exam has no active questions yet.")
    questions = questions[: L.MAX_EXAM_QUESTIONS]

    session, created = await academy_db.create_session(gid, uid, exam_id, questions)
    if not created:  # lost a race with a double click: just resume
        await render_exam(interaction, session["id"], uid, int(session.get("current_index") or 1))
        return

    total = sum(int(q["marks"]) for q in questions)
    text = (exam.get("instructions") or "").strip()
    desc = (
        (text + "\n\n" if text else "")
        + f"**{len(questions)} question(s) · {total} mark(s)**\n"
        "• Your answers save as you go. You can close this and carry on later with `/academy exam`.\n"
        "• You'll review everything before submitting. Submitted answers can't be changed.\n"
        "• IA marks your exam by hand and you'll get your result by DM."
    )
    view = BeginView(uid, session["id"])
    view.last_interaction = interaction
    await interaction.edit_original_response(
        embed=discord.Embed(title=exam["title"], description=L.truncate(desc, 3800), color=embeds.BRAND_COLOR),
        view=view,
    )


# ---------------------------------------------------------------------------
# Submission
# ---------------------------------------------------------------------------

async def submit_exam(interaction: discord.Interaction, session_id: int) -> None:
    """Lock the session, create the submission and send it to IA. Interaction already deferred."""
    gid, uid = interaction.guild_id, interaction.user.id
    session = await academy_db.get_session(session_id)
    if not session or int(session["discord_user_id"]) != uid:
        await interaction.edit_original_response(embed=embeds.error("Submit", "That attempt isn't yours."), view=None)
        return

    full = await academy_db.get_full_answers(session_id)
    if not full or any(not (r.get("answer") or "").strip() for r in full):
        await interaction.edit_original_response(
            embed=embeds.error("Submit", "Some questions are still unanswered."), view=None)
        return

    # Duplicate-submission guard: only ONE caller can flip in_progress -> submitted.
    if not await academy_db.claim_session_for_submit(session_id, uid):
        await interaction.edit_original_response(
            embed=embeds.info("Already submitted", "This exam was already submitted. Check `/academy progress`."),
            view=None)
        return

    try:
        exam = await academy_db.get_exam(gid, int(session["exam_id"]))
        subject = await academy_db.get_subject(gid, int(exam["subject_id"])) if exam else None
        try:
            nation_id = await database.get_nation_for_user(uid)
        except Exception:
            nation_id = None
        sub = await academy_db.create_submission({
            "guild_id": gid, "session_id": session_id, "discord_user_id": uid,
            "discord_username": str(interaction.user), "nation_id": nation_id,
            "exam_id": int(session["exam_id"]), "exam_title": exam["title"] if exam else "Exam",
            "subject_name": subject["name"] if subject else None,
            "total_marks": sum(int(r["marks"]) for r in full),
        })
    except Exception:
        log.exception("[academy] creating submission failed; reopening session %s", session_id)
        try:
            await academy_db.reopen_session(session_id)
        except Exception:
            log.exception("[academy] could not reopen session %s", session_id)
        await interaction.edit_original_response(
            embed=embeds.error("Submit failed", "Something went wrong, and nothing was submitted. Your answers are safe: try again."),
            view=None)
        return

    # Automatic assist for multiple choice / true-false. IA can override every mark.
    auto_rows = []
    for r in full:
        am = L.auto_mark(r)
        if am:
            auto_rows.append({
                "submission_id": sub["id"], "position": r["position"], "marks_awarded": am[0],
                "verdict": am[1], "feedback": None, "auto": True, "graded_by": None,
                "updated_at": datetime.now(timezone.utc).isoformat(),
            })
    try:
        await academy_db.upsert_answer_marks(auto_rows)
    except Exception:
        log.exception("[academy] auto-marks failed for %s (IA can still mark by hand)", sub["id"])

    delivered = await post_submission(interaction.client, interaction.guild, sub, full)
    ref = L.make_ref(sub["id"])
    note = (
        "IA has received it and will grade it by hand. You'll get your result by DM."
        if delivered else
        "It's saved, but I couldn't post it to the IA channel just now. An administrator can re-send it."
    )
    await interaction.edit_original_response(
        embed=embeds.success("Exam submitted", f"Reference: **{ref}**\n{note}\nTrack it any time with `/academy progress`."),
        view=None)


def header_embed(sub: dict, *, status: str | None = None, auto_line: str | None = None,
                 color: int = embeds.WARNING_COLOR) -> discord.Embed:
    ref = L.make_ref(sub["id"])
    uid = int(sub["discord_user_id"])
    embed = discord.Embed(title=L.truncate(f"📝 {ref} · {sub['exam_title']}", 250), color=color)
    embed.add_field(name="Member", value=f"<@{uid}> ({sub.get('discord_username') or '?'})\nID `{uid}`", inline=True)
    nation = sub.get("nation_id")
    embed.add_field(
        name="P&W nation",
        value=f"[{nation}](https://politicsandwar.com/nation/id={nation})" if nation else "Not linked",
        inline=True,
    )
    embed.add_field(name="Subject", value=sub.get("subject_name") or "—", inline=True)
    embed.add_field(name="Submitted", value=f"<t:{_epoch(sub.get('submitted_at'))}:F>", inline=True)
    embed.add_field(name="Total marks", value=str(sub["total_marks"]), inline=True)
    embed.add_field(name="Reference", value=f"`{ref}`", inline=True)
    if auto_line:
        embed.add_field(name="Auto-marking assist (MCQ / true-false only)", value=auto_line, inline=False)
    embed.add_field(name="Status", value=status or "⏳ Awaiting IA grading", inline=False)
    embed.set_footer(text="Evergreen Academy · IA only")
    return embed


def auto_summary(full_rows: list[dict]) -> str | None:
    got = mx = 0.0
    n = 0
    for r in full_rows:
        am = L.auto_mark(r)
        if am:
            n += 1
            got += am[0]
            mx += float(r["marks"])
    if not n:
        return None
    return f"{L.fmt_marks(got)}/{L.fmt_marks(mx)} across {n} question(s). Suggestion only: IA can change any mark."


async def post_submission(client: discord.Client, guild: discord.Guild, sub: dict, full_rows: list[dict]) -> bool:
    """Post the submission to the IA channel. Returns False if it could not be delivered."""
    try:
        channel = await grading_channel(guild)
        if channel is None:
            log.warning("[academy] grading channel missing for guild %s", guild.id)
            return False
        header = await channel.send(
            embed=header_embed(sub, auto_line=auto_summary(full_rows)),
            view=GradeOpenView(),
            allowed_mentions=discord.AllowedMentions.none(),
        )
        await academy_db.set_submission_message(sub["id"], channel.id, header.id)
        blocks = [L.question_block(r, include_key=True) for r in full_rows]
        pages = L.chunk_blocks(blocks, 3800)
        for i, page in enumerate(pages, start=1):
            await channel.send(
                embed=discord.Embed(
                    title=f"{L.make_ref(sub['id'])} · answers ({i}/{len(pages)})",
                    description=page, color=embeds.INFO_COLOR),
                allowed_mentions=discord.AllowedMentions.none(),
            )
        return True
    except (discord.HTTPException, academy_db.AcademyDBError) as e:
        log.warning("[academy] posting submission %s failed: %s", sub.get("id"), e)
        return False


# ---------------------------------------------------------------------------
# IA grading
# ---------------------------------------------------------------------------

class GradeOpenView(discord.ui.View):
    """Persistent button under every submission in the IA channel."""

    def __init__(self):
        super().__init__(timeout=None)

    @discord.ui.button(label="Open grading panel", emoji="📝", style=discord.ButtonStyle.primary, custom_id=GRADE_OPEN_ID)
    async def open(self, interaction: discord.Interaction, button: discord.ui.Button):
        if not guild_ok(interaction.guild_id):
            return await interaction.response.send_message("Evergreen Academy isn't available here.", ephemeral=True)
        if not await is_ia(interaction):
            return await interaction.response.send_message("Only IA can grade examinations.", ephemeral=True)
        await interaction.response.defer(ephemeral=True)
        try:
            sub = await academy_db.get_submission_by_message(interaction.message.id)
            if not sub:
                return await interaction.followup.send("I can't find that submission.", ephemeral=True)
            embed, view = await build_grade_panel(interaction, sub["id"])
            if view is not None:
                view.last_interaction = interaction
            await interaction.followup.send(embed=embed, view=view, ephemeral=True) if view \
                else await interaction.followup.send(embed=embed, ephemeral=True)
        except Exception:
            log.exception("[academy] opening grade panel failed")
            await interaction.followup.send("Couldn't open the grading panel. Try again.", ephemeral=True)


async def build_grade_panel(interaction: discord.Interaction, sub_id: int, note: str | None = None):
    sub = await academy_db.get_submission(interaction.guild_id, sub_id)
    if not sub:
        return embeds.error("Grading", "Submission not found."), None
    if sub["status"] != "pending":
        label = "graded" if sub["status"] == "graded" else "sent back for resubmission"
        return embeds.info("Already closed", f"{L.make_ref(sub_id)} was already {label}."), None
    answers = await academy_db.get_full_answers(sub["session_id"])
    marks = await academy_db.get_answer_marks(sub_id)
    by_pos = {int(m["position"]): m for m in marks}
    awarded = L.total_awarded(marks)
    lines = []
    for a in answers:
        m = by_pos.get(int(a["position"]))
        if m:
            tag = f"{L.VERDICT_ICON[m['verdict']]} {L.fmt_marks(m['marks_awarded'])}/{L.fmt_marks(a['marks'])}" + (" (auto)" if m.get("auto") else "")
        else:
            tag = f"⬜ –/{L.fmt_marks(a['marks'])}"
        lines.append(f"**Q{a['position']}** {tag} · {L.truncate(a['question'], 50)}")
    desc = (
        (f"{note}\n\n" if note else "")
        + f"Member: <@{sub['discord_user_id']}>\n"
        + f"Marked so far: **{L.fmt_marks(awarded)} / {sub['total_marks']}** · "
        + f"{len(marks)}/{len(answers)} questions marked\n\n"
        + "\n".join(lines)
    )
    embed = discord.Embed(title=f"Grading {L.make_ref(sub_id)} · {sub['exam_title']}"[:250],
                          description=L.truncate(desc, 3900), color=embeds.WARNING_COLOR)
    embed.set_footer(text="Pick a question to mark it. Auto marks (MCQ/TF) are only suggestions.")
    return embed, GradePanelView(interaction.user.id, sub_id, answers, by_pos)


class _QuestionSelect(discord.ui.Select):
    def __init__(self, answers: list[dict], by_pos: dict):
        opts = []
        for a in answers[:25]:
            m = by_pos.get(int(a["position"]))
            opts.append(discord.SelectOption(
                label=f"Q{a['position']} · {L.truncate(a['question'], 70)}"[:100],
                value=str(a["position"]),
                description=(f"{L.fmt_marks(m['marks_awarded'])}/{L.fmt_marks(a['marks'])}" if m else "not marked yet"),
                emoji=L.VERDICT_ICON[m["verdict"]] if m else "⬜",
            ))
        super().__init__(placeholder="Choose a question to mark…", options=opts, row=0)

    async def callback(self, interaction: discord.Interaction):
        v: GradePanelView = self.view
        await interaction.response.defer()
        embed, view = await build_question_panel(interaction, v.sub_id, int(self.values[0]))
        if view is not None:
            view.last_interaction = interaction
        await interaction.edit_original_response(embed=embed, view=view)


class GradePanelView(GradeBase):
    def __init__(self, owner_id: int, sub_id: int, answers: list[dict], by_pos: dict):
        super().__init__(owner_id)
        self.sub_id = sub_id
        self.add_item(_QuestionSelect(answers, by_pos))
        finish = discord.ui.Button(label="Finish grading", emoji="🏁", style=discord.ButtonStyle.success, row=1)
        finish.callback = self._finish
        resub = discord.ui.Button(label="Request resubmission", style=discord.ButtonStyle.danger, row=1)
        resub.callback = self._resub
        self.add_item(finish)
        self.add_item(resub)

    async def _finish(self, interaction: discord.Interaction):
        sub = await academy_db.get_submission(interaction.guild_id, self.sub_id)
        if not sub or sub["status"] != "pending":
            return await interaction.response.send_message("This submission is already closed.", ephemeral=True)
        answers = await academy_db.get_full_answers(sub["session_id"])
        marks = await academy_db.get_answer_marks(self.sub_id)
        missing = L.ungraded_positions(answers, marks)
        if missing:
            return await interaction.response.send_message(
                "Mark every question first. Still unmarked: " + ", ".join(f"Q{p}" for p in missing), ephemeral=True)
        await interaction.response.send_modal(FinishModal(self.sub_id))

    async def _resub(self, interaction: discord.Interaction):
        await interaction.response.send_modal(ResubmitModal(self.sub_id))


async def build_question_panel(interaction: discord.Interaction, sub_id: int, position: int):
    sub = await academy_db.get_submission(interaction.guild_id, sub_id)
    if not sub or sub["status"] != "pending":
        return embeds.info("Already closed", "This submission is no longer open."), None
    answers = await academy_db.get_full_answers(sub["session_id"])
    row = next((a for a in answers if int(a["position"]) == position), None)
    if not row:
        return embeds.error("Grading", "Question not found."), None
    marks = {int(m["position"]): m for m in await academy_db.get_answer_marks(sub_id)}
    m = marks.get(position)
    body = L.question_block(row, include_key=True, answer_limit=2500)
    if m:
        body += f"\n\n**Current mark:** {L.VERDICT_ICON[m['verdict']]} {L.fmt_marks(m['marks_awarded'])}/{L.fmt_marks(row['marks'])}"
        if m.get("auto"):
            body += " (automatic suggestion)"
        if m.get("feedback"):
            body += f"\n**Your feedback:** {L.truncate(m['feedback'], 300)}"
    embed = discord.Embed(title=f"{L.make_ref(sub_id)} · Question {position}", description=L.truncate(body, 3900),
                          color=embeds.INFO_COLOR)
    return embed, QuestionGradeView(interaction.user.id, sub_id, position, int(row["marks"]))


class QuestionGradeView(GradeBase):
    def __init__(self, owner_id: int, sub_id: int, position: int, max_marks: int):
        super().__init__(owner_id)
        self.sub_id, self.position, self.max_marks = sub_id, position, max_marks
        for label, style, handler in (
            (f"Full marks ({max_marks})", discord.ButtonStyle.success, self._full),
            ("Zero", discord.ButtonStyle.danger, self._zero),
            ("Marks + feedback", discord.ButtonStyle.primary, self._custom),
            ("◀ Back to list", discord.ButtonStyle.secondary, self._back),
        ):
            b = discord.ui.Button(label=label, style=style)
            b.callback = handler
            self.add_item(b)

    async def _store(self, interaction, awarded: float, feedback: str | None = None):
        await academy_db.upsert_answer_marks([{
            "submission_id": self.sub_id, "position": self.position, "marks_awarded": awarded,
            "verdict": L.verdict_for(awarded, self.max_marks), "feedback": feedback or None,
            "auto": False, "graded_by": interaction.user.id,
            "updated_at": datetime.now(timezone.utc).isoformat(),
        }])

    async def _show_list(self, interaction, note=None):
        embed, view = await build_grade_panel(interaction, self.sub_id, note)
        if view is not None:
            view.last_interaction = interaction
        await interaction.edit_original_response(embed=embed, view=view)

    async def _full(self, interaction: discord.Interaction):
        await interaction.response.defer()
        await self._store(interaction, float(self.max_marks))
        await self._show_list(interaction, f"Saved: Q{self.position} full marks.")

    async def _zero(self, interaction: discord.Interaction):
        await interaction.response.defer()
        await self._store(interaction, 0.0)
        await self._show_list(interaction, f"Saved: Q{self.position} zero marks.")

    async def _custom(self, interaction: discord.Interaction):
        await interaction.response.send_modal(MarksModal(self))

    async def _back(self, interaction: discord.Interaction):
        await interaction.response.defer()
        await self._show_list(interaction)


class MarksModal(SafeModal):
    def __init__(self, view: QuestionGradeView):
        super().__init__(title=f"Mark question {view.position}"[:45])
        self.view_ref = view
        self.marks = discord.ui.TextInput(label=f"Marks (0 to {view.max_marks})", max_length=6, required=True,
                                          placeholder="e.g. 1.5")
        self.feedback = discord.ui.TextInput(label="Feedback for the member", required=False, max_length=500,
                                             style=discord.TextStyle.paragraph)
        self.add_item(self.marks)
        self.add_item(self.feedback)

    async def on_submit(self, interaction: discord.Interaction):
        try:
            value = float(self.marks.value.strip().replace(",", "."))
        except ValueError:
            return await interaction.response.send_message("Marks must be a number.", ephemeral=True)
        v = self.view_ref
        if not 0 <= value <= v.max_marks:
            return await interaction.response.send_message(f"Marks must be between 0 and {v.max_marks}.", ephemeral=True)
        await interaction.response.defer()
        await v._store(interaction, round(value, 2), self.feedback.value.strip())
        await v._show_list(interaction, f"Saved: Q{v.position} = {L.fmt_marks(value)}/{v.max_marks}.")


class FinishModal(SafeModal):
    def __init__(self, sub_id: int):
        super().__init__(title="Finish grading")
        self.sub_id = sub_id
        self.feedback = discord.ui.TextInput(label="Overall feedback (optional)", required=False,
                                             max_length=1000, style=discord.TextStyle.paragraph)
        self.add_item(self.feedback)

    async def on_submit(self, interaction: discord.Interaction):
        await interaction.response.defer()
        await complete_submission(interaction, self.sub_id, outcome="graded", feedback=self.feedback.value.strip())


class ResubmitModal(SafeModal):
    def __init__(self, sub_id: int):
        super().__init__(title="Request resubmission")
        self.sub_id = sub_id
        self.reason = discord.ui.TextInput(label="What should the member fix?", required=True,
                                           max_length=1000, style=discord.TextStyle.paragraph)
        self.add_item(self.reason)

    async def on_submit(self, interaction: discord.Interaction):
        await interaction.response.defer()
        await complete_submission(interaction, self.sub_id, outcome="resubmit_requested", feedback=self.reason.value.strip())


async def complete_submission(interaction: discord.Interaction, sub_id: int, *, outcome: str, feedback: str) -> None:
    """Close a submission (graded or sent back). Interaction already deferred; IA already verified."""
    if not await is_ia(interaction):  # re-check: roles can change while a panel is open
        await interaction.edit_original_response(embed=embeds.error("Grading", "You're not authorised to grade."), view=None)
        return
    sub = await academy_db.get_submission(interaction.guild_id, sub_id)
    if not sub:
        await interaction.edit_original_response(embed=embeds.error("Grading", "Submission not found."), view=None)
        return
    answers = await academy_db.get_full_answers(sub["session_id"])
    marks = await academy_db.get_answer_marks(sub_id)
    score = L.total_awarded(marks) if outcome == "graded" else None
    if outcome == "graded" and L.ungraded_positions(answers, marks):
        await interaction.edit_original_response(embed=embeds.error("Grading", "Some questions are still unmarked."), view=None)
        return

    # Atomic: only the first IA to finish wins; a second click or second grader is refused.
    won = await academy_db.finalize_submission(
        sub_id, new_status=outcome, grader_id=interaction.user.id, score=score, feedback=feedback or None)
    if not won:
        await interaction.edit_original_response(
            embed=embeds.info("Already closed", "Someone already finished this submission."), view=None)
        return

    by_pos = {int(m["position"]): m for m in marks}
    breakdown = [{"position": int(a["position"]), "max": a["marks"],
                  "awarded": float(by_pos[int(a["position"])]["marks_awarded"]) if int(a["position"]) in by_pos else None,
                  "verdict": by_pos[int(a["position"])]["verdict"] if int(a["position"]) in by_pos else None,
                  "auto": by_pos[int(a["position"])].get("auto") if int(a["position"]) in by_pos else None,
                  "feedback": by_pos[int(a["position"])].get("feedback") if int(a["position"]) in by_pos else None}
                 for a in answers]
    try:
        await academy_db.insert_grade(sub_id, interaction.user.id, outcome, score, int(sub["total_marks"]),
                                      feedback or None, breakdown)
    except Exception:
        log.exception("[academy] grade history insert failed for %s", sub_id)

    ref = L.make_ref(sub_id)
    if outcome == "graded":
        status = f"✅ Graded by <@{interaction.user.id}> · **{L.fmt_marks(score)} / {sub['total_marks']}**"
        color = embeds.SUCCESS_COLOR
    else:
        status = f"🔁 Resubmission requested by <@{interaction.user.id}>"
        color = embeds.ERROR_COLOR
    await _update_header(interaction, sub, status, color)
    dm_ok = await _dm_member(interaction.client, sub, answers, by_pos, outcome, score, feedback, interaction.user.id)
    tail = "" if dm_ok else "\n⚠️ I couldn't DM the member (DMs closed). They can see the result in `/academy progress`."
    await interaction.edit_original_response(
        embed=embeds.success("Grading complete" if outcome == "graded" else "Resubmission requested",
                             f"{ref} is closed.{tail}"),
        view=None)


async def _update_header(interaction, sub: dict, status: str, color: int) -> None:
    try:
        channel = interaction.guild.get_channel(int(sub["grading_channel_id"])) if sub.get("grading_channel_id") else None
        if channel is None or not sub.get("grading_message_id"):
            return
        msg = await channel.fetch_message(int(sub["grading_message_id"]))
        await msg.edit(embed=header_embed(sub, status=status, color=color), view=None)
    except discord.HTTPException as e:
        log.warning("[academy] could not update grading header: %s", e)


async def _dm_member(client, sub, answers, by_pos, outcome, score, feedback, grader_id) -> bool:
    ref = L.make_ref(sub["id"])
    if outcome == "graded":
        lines = []
        for a in answers:
            m = by_pos.get(int(a["position"]))
            if not m:
                continue
            line = f"{L.VERDICT_ICON[m['verdict']]} **Q{a['position']}** {L.fmt_marks(m['marks_awarded'])}/{L.fmt_marks(a['marks'])}"
            if m.get("feedback"):
                line += f" — {L.truncate(m['feedback'], 160)}"
            lines.append(line)
        desc = (
            f"Exam: **{sub['exam_title']}**\nScore: **{L.fmt_marks(score)} / {sub['total_marks']}**\n\n"
            + "\n".join(lines)
            + (f"\n\n**IA feedback:** {L.truncate(feedback, 800)}" if feedback else "")
            + "\n\n*This is the marking of this exam only. Graduation and membership decisions are made by Evergreen government.*"
        )
        embed = discord.Embed(title=f"Your result · {ref}", description=L.truncate(desc, 4000), color=embeds.SUCCESS_COLOR)
    else:
        desc = (f"Exam: **{sub['exam_title']}**\nIA asked you to resubmit.\n\n**Reason:** {L.truncate(feedback, 1500)}\n\n"
                "Run `/academy exam` in the Evergreen server to start a new attempt.")
        embed = discord.Embed(title=f"Resubmission requested · {ref}", description=desc, color=embeds.WARNING_COLOR)
    embed.set_footer(text=f"Graded by IA · {embeds.FOOTER_TEXT}")
    try:
        user = await client.fetch_user(int(sub["discord_user_id"]))
        await user.send(embed=embed)
        return True
    except discord.HTTPException:
        return False
