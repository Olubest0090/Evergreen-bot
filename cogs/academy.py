"""Evergreen Academy: study materials, exams, and IA-led grading."""
import os
import random
import discord
from discord import app_commands
from discord.ext import commands

from utils import database
from utils import academy_database as adb

SUBMISSION_CHANNEL_ID = int(os.getenv("ACADEMY_SUBMISSION_CHANNEL_ID", "1581764993341456677"))
KNOWLEDGE_CHANNEL_ID = int(os.getenv("AI_KNOWLEDGE_CHANNEL_ID", "0") or 0)
KNOWLEDGE_SOURCE_GUILD_ID = int(os.getenv("ACADEMY_KNOWLEDGE_GUILD_ID", "0") or 0)
EXAM_QUESTION_COUNT = int(os.getenv("ACADEMY_QUESTION_COUNT", "10"))
MAX_EXAM_QUESTIONS = 25

def _clean(text: str, limit: int = 1000) -> str:
    return (text or "").strip()[:limit]

class AnswerView(discord.ui.View):
    def __init__(self, cog, subject_id: int, questions: list[dict]):
        super().__init__(timeout=1800)
        self.cog = cog
        self.subject_id = subject_id
        self.questions = questions
        self.answers = {}
        self.index = 0
        self.message = None
        self._render_buttons()

    def _render_buttons(self):
        self.clear_items()
        q = self.questions[self.index]
        options = q.get("options") or []
        for i, option in enumerate(options[:4]):
            button = discord.ui.Button(
                label=f"{chr(65+i)}. {str(option)[:65]}",
                style=discord.ButtonStyle.primary,
                custom_id=f"academy_answer_{self.index}_{i}",
                row=i // 2
            )
            async def callback(interaction, choice=i):
                self.answers[self.index] = choice
                await interaction.response.defer()
                await self._advance()
            button.callback = callback
            self.add_item(button)

        if self.index > 0:
            back = discord.ui.Button(label="Previous", style=discord.ButtonStyle.secondary, row=2)
            async def back_cb(interaction):
                self.index -= 1
                await interaction.response.edit_message(embed=self._embed(), view=self._refresh())
            back.callback = back_cb
            self.add_item(back)

        next_button = discord.ui.Button(
            label="Next" if self.index < len(self.questions)-1 else "Submit exam",
            style=discord.ButtonStyle.success, row=2
        )
        async def next_cb(interaction):
            if self.index < len(self.questions)-1:
                self.index += 1
                await interaction.response.edit_message(embed=self._embed(), view=self._refresh())
            else:
                await self._submit(interaction)
        next_button.callback = next_cb
        self.add_item(next_button)

    def _refresh(self):
        self._render_buttons()
        return self

    def _embed(self):
        q = self.questions[self.index]
        chosen = self.answers.get(self.index)
        lines = []
        for i, option in enumerate(q.get("options") or []):
            mark = " ✅" if chosen == i else ""
            lines.append(f"**{chr(65+i)}.** {option}{mark}")
        embed = discord.Embed(
            title=f"Evergreen Academy Exam — {self.index+1}/{len(self.questions)}",
            description=f"{q['prompt']}\n\n" + "\n".join(lines),
            color=discord.Color.green()
        )
        embed.set_footer(text=f"Answered {len(self.answers)} of {len(self.questions)} • Your answers are private")
        return embed

    async def _advance(self):
        if self.index < len(self.questions)-1:
            self.index += 1
            self._render_buttons()
            if self.message:
                await self.message.edit(embed=self._embed(), view=self)
        else:
            self._render_buttons()
            if self.message:
                await self.message.edit(embed=self._embed(), view=self)

    async def _submit(self, interaction):
        if len(self.answers) != len(self.questions):
            await interaction.response.send_message(
                f"You have answered {len(self.answers)} of {len(self.questions)} questions. Answer every question before submitting.",
                ephemeral=True
            )
            return
        answer_rows = []
        auto_score = 0
        max_score = 0
        for idx, q in enumerate(self.questions):
            choice = self.answers[idx]
            points = int(q.get("points") or 1)
            max_score += points
            correct = q.get("correct_option")
            is_correct = correct is not None and int(correct) == choice
            if is_correct:
                auto_score += points
            answer_rows.append({
                "question_id": q["id"], "prompt": q["prompt"],
                "selected_option": choice,
                "selected_text": (q.get("options") or [])[choice],
                "auto_correct": is_correct if correct is not None else None,
                "points": points
            })
        try:
            row = await adb.create_submission(
                interaction.guild_id, interaction.user.id, self.subject_id,
                answer_rows, auto_score, max_score
            )
        except Exception:
            await interaction.response.send_message("I couldn't save your submission. Please try again later.", ephemeral=True)
            return
        if not row:
            await interaction.response.send_message("Submission was not saved. Please contact IA.", ephemeral=True)
            return

        self.stop()
        for item in self.children:
            item.disabled = True
        await interaction.response.edit_message(
            content="Your exam has been submitted to Internal Affairs for review. Your result is not final until IA grades it.",
            embed=None, view=self
        )
        await self.cog.notify_ia(interaction.guild, row, interaction.user)

class GradeModal(discord.ui.Modal):
    def __init__(self, cog, submission_id: int, max_score: int):
        super().__init__(title=f"Grade submission #{submission_id}")
        self.cog = cog
        self.submission_id = submission_id
        self.max_score = max_score
        self.score = discord.ui.TextInput(label=f"Final score (0–{max_score})", max_length=6)
        self.feedback = discord.ui.TextInput(label="Feedback to member", style=discord.TextStyle.paragraph, required=True, max_length=1000)
        self.add_item(self.score)
        self.add_item(self.feedback)

    async def on_submit(self, interaction: discord.Interaction):
        try:
            score = int(str(self.score.value).strip())
            if score < 0 or score > self.max_score:
                raise ValueError
            row = await adb.grade_submission(
                interaction.guild_id, self.submission_id, interaction.user.id,
                score, _clean(self.feedback.value)
            )
            if not row:
                await interaction.response.send_message("This submission was already graded or could not be found.", ephemeral=True)
                return
            await interaction.response.send_message(
                f"Submission #{self.submission_id} graded: **{score}/{self.max_score}**. The member has been notified.",
                ephemeral=True
            )
            member = interaction.guild.get_member(int(row["user_id"]))
            if member:
                try:
                    await member.send(
                        f"Your Evergreen Academy exam has been graded.\n"
                        f"**Score:** {score}/{self.max_score}\n**Feedback:** {row.get('feedback') or 'No feedback supplied.'}"
                    )
                except discord.Forbidden:
                    pass
        except ValueError:
            await interaction.response.send_message(f"Enter a whole-number score between 0 and {self.max_score}.", ephemeral=True)

class ReviewView(discord.ui.View):
    def __init__(self, cog, submission_id: int, max_score: int):
        super().__init__(timeout=None)
        self.cog = cog
        self.submission_id = submission_id
        self.max_score = max_score

    @discord.ui.button(label="Grade submission", style=discord.ButtonStyle.success)
    async def grade(self, interaction: discord.Interaction, button: discord.ui.Button):
        if not await self.cog.is_ia(interaction):
            await interaction.response.send_message("Only Internal Affairs can grade Academy exams.", ephemeral=True)
            return
        await interaction.response.send_modal(GradeModal(self.cog, self.submission_id, self.max_score))

class Academy(commands.Cog):
    def __init__(self, bot):
        self.bot = bot

    async def is_ia(self, interaction):
        if not interaction.guild_id or not interaction.user:
            return False
        role_id = await database.get_guild_role(interaction.guild_id, "IA")
        if role_id:
            return any(role.id == role_id for role in getattr(interaction.user, "roles", []))
        return interaction.user.guild_permissions.administrator

    async def get_knowledge_guild_id(self):
        if KNOWLEDGE_SOURCE_GUILD_ID:
            return KNOWLEDGE_SOURCE_GUILD_ID
        channel = self.bot.get_channel(KNOWLEDGE_CHANNEL_ID) if KNOWLEDGE_CHANNEL_ID else None
        return channel.guild.id if channel else None

    async def notify_ia(self, guild, submission, member):
        channel = guild.get_channel(SUBMISSION_CHANNEL_ID)
        if channel is None:
            try:
                channel = await guild.fetch_channel(SUBMISSION_CHANNEL_ID)
            except (discord.NotFound, discord.Forbidden, discord.HTTPException):
                return
        embed = discord.Embed(
            title=f"Academy submission #{submission['id']}",
            description=f"**Member:** {member.mention} (`{member.id}`)\n"
                        f"**Subject:** <@&0> / Subject ID `{submission['subject_id']}`\n"
                        f"**Objective auto-score:** {submission['auto_score']}/{submission['max_score']}\n"
                        f"**Status:** Awaiting IA review",
            color=discord.Color.orange()
        )
        embed.set_footer(text="Auto-score is provisional. IA must review and assign the final score.")
        answers = submission.get("answers") or []
        for i, answer in enumerate(answers[:10], 1):
            embed.add_field(
                name=f"Q{i}. {str(answer.get('prompt') or '')[:180]}",
                value=f"Selected: {str(answer.get('selected_text') or '')[:300]}\n"
                      f"Auto-mark: {answer.get('auto_correct') if answer.get('auto_correct') is not None else 'Manual review'}",
                inline=False
            )
        await channel.send(embed=embed, view=ReviewView(self, int(submission["id"]), int(submission["max_score"])))

    academy_group = app_commands.Group(name="academy", description="Evergreen learning and examinations")

    @academy_group.command(name="home", description="Open the Evergreen Academy dashboard")
    async def home(self, interaction: discord.Interaction):
        subjects = await adb.list_subjects(interaction.guild_id)
        embed = discord.Embed(
            title="Evergreen Academy",
            description="Learn Evergreen policies and Politics & War mechanics, then take an examination.",
            color=discord.Color.green()
        )
        if subjects:
            embed.add_field(name="Available subjects", value="\n".join(f"• **{s['name']}** — {s.get('description') or 'No description'}" for s in subjects[:15]), inline=False)
        else:
            embed.add_field(name="Subjects", value="No subjects have been published yet. Internal Affairs can add them.", inline=False)
        embed.add_field(name="Commands", value="`/academy study` — browse learning material\n`/academy exam` — take a subject exam\n`/academy policy` — Saplings to Bloom requirements", inline=False)
        await interaction.response.send_message(embed=embed, ephemeral=True)

    @academy_group.command(name="study", description="Search the approved Evergreen learning material")
    @app_commands.describe(question="What do you want to learn?")
    async def study(self, interaction: discord.Interaction, question: str):
        await interaction.response.defer(ephemeral=True, thinking=True)
        source_guild = await self.get_knowledge_guild_id()
        if not source_guild:
            await interaction.followup.send("The shared Milcom knowledge channel is not configured. Please notify an administrator.", ephemeral=True)
            return
        try:
            rows = await database.list_ai_knowledge(source_guild, limit=150)
        except Exception:
            rows = []
        terms = {w.lower() for w in question.split() if len(w) > 2}
        ranked = []
        for row in rows:
            content = row.get("content") or ""
            score = sum(content.lower().count(term) for term in terms)
            if score:
                ranked.append((score, row))
        ranked.sort(key=lambda x: x[0], reverse=True)
        if not ranked:
            await interaction.followup.send("I couldn't find a relevant passage in the approved shared learning material. Try different wording or ask IA to add a guide.", ephemeral=True)
            return
        chunks = []
        for _, row in ranked[:3]:
            body = (row.get("content") or "")[:1200]
            url = row.get("url")
            chunks.append(body + (f"\n[Open learning material]({url})" if url else ""))
        embed = discord.Embed(title="Evergreen Academy — Study", description=f"**Your question:** {question[:500]}\n\n" + "\n\n---\n\n".join(chunks), color=discord.Color.green())
        await interaction.followup.send(embed=embed, ephemeral=True)

    @academy_group.command(name="exam", description="Start an examination for a subject")
    @app_commands.describe(subject="The subject you want to be examined on")
    async def exam(self, interaction: discord.Interaction, subject: str):
        subjects = await adb.list_subjects(interaction.guild_id)
        match = next((s for s in subjects if s["name"].lower() == subject.lower()), None)
        if not match:
            names = ", ".join(s["name"] for s in subjects) or "No subjects published"
            await interaction.response.send_message(f"Subject not found. Available: {names}", ephemeral=True)
            return
        questions = await adb.list_questions(interaction.guild_id, int(match["id"]))
        questions = [q for q in questions if isinstance(q.get("options"), list) and len(q["options"]) >= 2]
        if not questions:
            await interaction.response.send_message("There are no exam questions for this subject yet.", ephemeral=True)
            return
        random.shuffle(questions)
        questions = questions[:max(1, min(EXAM_QUESTION_COUNT, MAX_EXAM_QUESTIONS, len(questions)))]
        view = AnswerView(self, int(match["id"]), questions)
        await interaction.response.send_message(embed=view._embed(), view=view, ephemeral=True)
        view.message = await interaction.original_response()

    @academy_group.command(name="policy", description="Show the current Saplings-to-Bloom requirements")
    async def policy(self, interaction: discord.Interaction):
        embed = discord.Embed(
            title="Saplings → Bloom: Current Requirements",
            description=(
                "This is the current IA announcement:\n\n"
                "• Applies to Saplings with fewer than 20 cities (under C20).\n"
                "• Saplings are encouraged to raid.\n"
                "• At least **$250,000,000 deposited in the bank** is required before taking the Bloom test.\n"
                "• Once that bank requirement is reached, the member may take the test for upgrade to Bloom.\n"
                "• Grants are unavailable to members under C20; full access requires meeting the requirements.\n\n"
                "The announcement does not specify a pass mark or automatic promotion. IA reviews and grades exams for now."
            ),
            color=discord.Color.green()
        )
        embed.set_footer(text="The stated purpose is training, not punishment. Access remains limited until requirements are met.")
        await interaction.response.send_message(embed=embed, ephemeral=True)

    admin_group = app_commands.Group(name="academy-admin", description="Manage Academy subjects and questions")

    @admin_group.command(name="add-subject", description="Create an Academy subject")
    async def add_subject(self, interaction: discord.Interaction, name: str, description: str):
        if not await self.is_ia(interaction):
            await interaction.response.send_message("Only IA (or a server administrator if no IA role is registered) can manage Academy content.", ephemeral=True)
            return
        try:
            row = await adb.add_subject(interaction.guild_id, _clean(name, 80), _clean(description, 500))
            await interaction.response.send_message(f"Subject created: **{row['name']}** (ID `{row['id']}`).", ephemeral=True)
        except Exception as exc:
            await interaction.response.send_message(f"Could not create subject: {str(exc)[:300]}", ephemeral=True)

    @admin_group.command(name="add-question", description="Add a multiple-choice exam question")
    async def add_question(self, interaction: discord.Interaction, subject_id: int, prompt: str,
                           option_a: str, option_b: str, correct_option: str,
                           option_c: str = "", option_d: str = "", explanation: str = ""):
        if not await self.is_ia(interaction):
            await interaction.response.send_message("Only IA (or a server administrator if no IA role is registered) can manage Academy content.", ephemeral=True)
            return
        options = [_clean(option_a, 200), _clean(option_b, 200)]
        if option_c.strip(): options.append(_clean(option_c, 200))
        if option_d.strip(): options.append(_clean(option_d, 200))
        correct = {"A": 0, "B": 1, "C": 2, "D": 3}.get(correct_option.upper())
        if correct is None or correct >= len(options):
            await interaction.response.send_message("Correct option must be A, B, C, or D matching an option you supplied.", ephemeral=True)
            return
        try:
            row = await adb.add_question(interaction.guild_id, subject_id, _clean(prompt, 1000),
                                         options, correct, _clean(explanation, 500))
            await interaction.response.send_message(f"Question added (ID `{row['id']}`).", ephemeral=True)
        except Exception as exc:
            await interaction.response.send_message(f"Could not add question: {str(exc)[:300]}", ephemeral=True)

async def setup(bot: commands.Bot):
    await bot.add_cog(Academy(bot))
