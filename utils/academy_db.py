"""
Database layer for Evergreen Academy.

Uses the SAME Supabase connection as utils/database.py (service key, REST
over aiohttp). Differences from the older helpers, on purpose:

  * every response status is checked; a failed request RAISES
    AcademyDBError and is never mistaken for "no rows" or "true"
    (known issue 1 in docs/DATABASE.md);
  * state changes that must happen once (submit, finish grading) are
    conditional updates (`status=eq.in_progress`), so two clicks racing
    cannot both win. PostgREST has no transactions, so this is the guard.

Only acad_* tables are touched (the older academy_* tables are left alone).
"""

import json as _json
import logging
from datetime import datetime, timezone

log = logging.getLogger("evergreen-academy")

# Member-facing reads never select correct_answer or guidance.
MEMBER_ANSWER_COLS = "position,question_id,qtype,question,options,marks,answer"


class AcademyDBError(RuntimeError):
    def __init__(self, status: int, body: str, what: str = ""):
        super().__init__(f"Academy DB error {status} {what}: {body[:300]}")
        self.status = status
        self.body = body


async def _req(method: str, table: str, *, params=None, body=None, prefer: str | None = None):
    from utils import database  # imported late so tests can run without aiohttp

    session = database._session
    if session is None:
        raise AcademyDBError(0, "database client not initialised", table)
    headers = {"Prefer": prefer} if prefer else None
    url = f"{database._base_url}/rest/v1/{table}"
    async with session.request(method, url, params=params, json=body, headers=headers) as resp:
        text = await resp.text()
        if resp.status >= 400:
            raise AcademyDBError(resp.status, text, f"{method} {table}")
        if not text:
            return None
        try:
            return _json.loads(text)
        except ValueError:
            return None


async def _rows(method, table, **kw) -> list[dict]:
    data = await _req(method, table, **kw)
    return data if isinstance(data, list) else []


def _ts() -> str:
    return datetime.now(timezone.utc).isoformat()


def _eq(value) -> str:
    return f"eq.{value}"


# ---- settings --------------------------------------------------------------

async def get_settings(guild_id: int) -> dict | None:
    rows = await _rows("GET", "acad_settings", params={"guild_id": _eq(guild_id), "select": "*"})
    return rows[0] if rows else None


async def set_grading_channel(guild_id: int, channel_id: int) -> None:
    await _req(
        "POST", "acad_settings", params={"on_conflict": "guild_id"},
        body={"guild_id": guild_id, "grading_channel_id": channel_id, "updated_at": _ts()},
        prefer="resolution=merge-duplicates,return=minimal",
    )


# ---- subjects & materials ----------------------------------------------------

async def list_subjects(guild_id: int, include_inactive: bool = False) -> list[dict]:
    params = {"guild_id": _eq(guild_id), "select": "*", "order": "sort_order.asc,id.asc"}
    if not include_inactive:
        params["active"] = "eq.true"
    return await _rows("GET", "acad_subjects", params=params)


async def get_subject(guild_id: int, subject_id: int) -> dict | None:
    rows = await _rows("GET", "acad_subjects",
                       params={"guild_id": _eq(guild_id), "id": _eq(subject_id), "select": "*"})
    return rows[0] if rows else None


async def create_subject(guild_id: int, slug: str, name: str, description: str | None, sort_order: int = 0) -> dict:
    rows = await _rows(
        "POST", "acad_subjects",
        body={"guild_id": guild_id, "slug": slug, "name": name, "description": description, "sort_order": sort_order},
        prefer="return=representation",
    )
    return rows[0]


async def set_subject_active(guild_id: int, subject_id: int, active: bool) -> bool:
    rows = await _rows("PATCH", "acad_subjects",
                       params={"guild_id": _eq(guild_id), "id": _eq(subject_id)},
                       body={"active": active}, prefer="return=representation")
    return bool(rows)


async def list_materials(guild_id: int, subject_id: int | None = None, include_inactive: bool = False) -> list[dict]:
    params = {"guild_id": _eq(guild_id), "select": "*", "order": "id.asc"}
    if subject_id is not None:
        params["subject_id"] = _eq(subject_id)
    if not include_inactive:
        params["active"] = "eq.true"
    return await _rows("GET", "acad_materials", params=params)


async def add_material(guild_id: int, subject_id: int, title: str, url: str, doc_type: str, keywords: str | None) -> dict:
    rows = await _rows(
        "POST", "acad_materials",
        body={"guild_id": guild_id, "subject_id": subject_id, "title": title, "url": url,
              "doc_type": doc_type, "keywords": keywords},
        prefer="return=representation",
    )
    return rows[0]


async def set_material_active(guild_id: int, material_id: int, active: bool) -> bool:
    rows = await _rows("PATCH", "acad_materials",
                       params={"guild_id": _eq(guild_id), "id": _eq(material_id)},
                       body={"active": active}, prefer="return=representation")
    return bool(rows)


# ---- questions ----------------------------------------------------------------

async def create_question(guild_id: int, created_by: int, **fields) -> dict:
    body = {"guild_id": guild_id, "created_by": created_by, **fields}
    rows = await _rows("POST", "acad_questions", body=body, prefer="return=representation")
    return rows[0]


async def get_question(guild_id: int, question_id: int) -> dict | None:
    rows = await _rows("GET", "acad_questions",
                       params={"guild_id": _eq(guild_id), "id": _eq(question_id), "select": "*"})
    return rows[0] if rows else None


async def list_questions(guild_id: int, subject_id: int | None = None, include_inactive: bool = True, limit: int = 50) -> list[dict]:
    params = {"guild_id": _eq(guild_id), "select": "id,subject_id,qtype,question,marks,difficulty,active",
              "order": "id.asc", "limit": str(limit)}
    if subject_id is not None:
        params["subject_id"] = _eq(subject_id)
    if not include_inactive:
        params["active"] = "eq.true"
    return await _rows("GET", "acad_questions", params=params)


async def set_question_active(guild_id: int, question_id: int, active: bool) -> bool:
    rows = await _rows("PATCH", "acad_questions",
                       params={"guild_id": _eq(guild_id), "id": _eq(question_id)},
                       body={"active": active}, prefer="return=representation")
    return bool(rows)


# ---- exams --------------------------------------------------------------------

async def create_exam(guild_id: int, created_by: int, slug: str, title: str, subject_id: int,
                      instructions: str | None, allow_retake: bool) -> dict:
    rows = await _rows(
        "POST", "acad_exams",
        body={"guild_id": guild_id, "created_by": created_by, "slug": slug, "title": title,
              "subject_id": subject_id, "instructions": instructions, "allow_retake": allow_retake,
              "active": False},
        prefer="return=representation",
    )
    return rows[0]


async def list_exams(guild_id: int, include_inactive: bool = False) -> list[dict]:
    params = {"guild_id": _eq(guild_id), "select": "*", "order": "id.asc"}
    if not include_inactive:
        params["active"] = "eq.true"
    return await _rows("GET", "acad_exams", params=params)


async def get_exam(guild_id: int, exam_id: int) -> dict | None:
    rows = await _rows("GET", "acad_exams",
                       params={"guild_id": _eq(guild_id), "id": _eq(exam_id), "select": "*"})
    return rows[0] if rows else None


async def set_exam_active(guild_id: int, exam_id: int, active: bool) -> bool:
    rows = await _rows("PATCH", "acad_exams",
                       params={"guild_id": _eq(guild_id), "id": _eq(exam_id)},
                       body={"active": active}, prefer="return=representation")
    return bool(rows)


async def exam_question_links(exam_id: int) -> list[dict]:
    return await _rows("GET", "acad_exam_questions",
                       params={"exam_id": _eq(exam_id), "select": "question_id,position", "order": "position.asc"})


async def add_exam_question(exam_id: int, question_id: int) -> int:
    """Append a question; returns its position. Retries once if two staff add at once."""
    for attempt in range(2):
        links = await exam_question_links(exam_id)
        if any(int(l["question_id"]) == int(question_id) for l in links):
            raise ValueError("That question is already in this exam.")
        position = (max((int(l["position"]) for l in links), default=0)) + 1
        try:
            await _req("POST", "acad_exam_questions",
                       body={"exam_id": exam_id, "question_id": question_id, "position": position},
                       prefer="return=minimal")
            return position
        except AcademyDBError as e:
            if e.status == 409 and attempt == 0:
                continue
            raise
    raise RuntimeError("unreachable")


async def remove_exam_question(exam_id: int, question_id: int) -> bool:
    rows = await _rows("DELETE", "acad_exam_questions",
                       params={"exam_id": _eq(exam_id), "question_id": _eq(question_id)},
                       prefer="return=representation")
    return bool(rows)


async def get_exam_questions(exam_id: int) -> list[dict]:
    """Active questions of an exam in order, as flat dicts that include `position`."""
    rows = await _rows(
        "GET", "acad_exam_questions",
        params={"exam_id": _eq(exam_id), "select": "position,question:acad_questions(*)",
                "order": "position.asc"},
    )
    out = []
    for r in rows:
        q = r.get("question")
        if isinstance(q, dict) and q.get("active"):
            out.append({**q, "position": int(r["position"])})
    return out


# ---- sessions & answers -----------------------------------------------------------

async def get_open_session(guild_id: int, user_id: int, exam_id: int) -> dict | None:
    rows = await _rows("GET", "acad_sessions", params={
        "guild_id": _eq(guild_id), "discord_user_id": _eq(user_id), "exam_id": _eq(exam_id),
        "status": "eq.in_progress", "select": "*"})
    return rows[0] if rows else None


async def get_session(session_id: int) -> dict | None:
    rows = await _rows("GET", "acad_sessions", params={"id": _eq(session_id), "select": "*"})
    return rows[0] if rows else None


async def create_session(guild_id: int, user_id: int, exam_id: int, questions: list[dict]) -> tuple[dict, bool]:
    """Start a session and snapshot the questions. Returns (session, created).

    If the member already has an open session (or two clicks raced), the unique
    index rejects the second insert and the existing session is returned.
    """
    try:
        rows = await _rows("POST", "acad_sessions",
                           body={"guild_id": guild_id, "discord_user_id": user_id, "exam_id": exam_id},
                           prefer="return=representation")
    except AcademyDBError as e:
        if e.status == 409:
            existing = await get_open_session(guild_id, user_id, exam_id)
            if existing:
                return existing, False
        raise
    session = rows[0]
    # Renumber 1..n so a question deactivated later never leaves a gap for the member.
    snapshot = [{
        "session_id": session["id"], "position": i, "question_id": q["id"],
        "qtype": q["qtype"], "question": q["question"], "options": q.get("options"),
        "marks": q["marks"], "guidance": q.get("guidance"), "correct_answer": q.get("correct_answer"),
    } for i, q in enumerate(questions, start=1)]
    try:
        await _req("POST", "acad_answers", body=snapshot, prefer="return=minimal")
    except Exception:
        await abandon_session(session["id"], user_id)  # never leave a half-built session behind
        raise
    return session, True


async def get_member_answers(session_id: int) -> list[dict]:
    """The member's view of a session. Never includes the answer key or guidance."""
    return await _rows("GET", "acad_answers", params={
        "session_id": _eq(session_id), "select": MEMBER_ANSWER_COLS, "order": "position.asc"})


async def get_full_answers(session_id: int) -> list[dict]:
    """IA view: includes answer key and guidance. Only call for authorised graders."""
    return await _rows("GET", "acad_answers", params={
        "session_id": _eq(session_id), "select": "*", "order": "position.asc"})


async def save_answer(session_id: int, user_id: int, position: int, answer: str) -> bool:
    """Save an answer only while the session is still open and belongs to this user."""
    session = await get_session(session_id)
    if not session or int(session["discord_user_id"]) != int(user_id) or session["status"] != "in_progress":
        return False
    await _req("PATCH", "acad_answers",
               params={"session_id": _eq(session_id), "position": _eq(position)},
               body={"answer": answer, "answered_at": _ts()}, prefer="return=minimal")
    return True


async def set_current_index(session_id: int, index: int) -> None:
    await _req("PATCH", "acad_sessions", params={"id": _eq(session_id), "status": "eq.in_progress"},
               body={"current_index": index}, prefer="return=minimal")


async def abandon_session(session_id: int, user_id: int) -> bool:
    rows = await _rows("PATCH", "acad_sessions",
                       params={"id": _eq(session_id), "discord_user_id": _eq(user_id), "status": "eq.in_progress"},
                       body={"status": "abandoned"}, prefer="return=representation")
    return bool(rows)


async def claim_session_for_submit(session_id: int, user_id: int) -> bool:
    """Atomically flip in_progress -> submitted. True for exactly one caller."""
    rows = await _rows("PATCH", "acad_sessions",
                       params={"id": _eq(session_id), "discord_user_id": _eq(user_id), "status": "eq.in_progress"},
                       body={"status": "submitted", "submitted_at": _ts()}, prefer="return=representation")
    return bool(rows)


async def reopen_session(session_id: int) -> None:
    """Undo a claim when creating the submission failed, so the member loses nothing."""
    await _req("PATCH", "acad_sessions", params={"id": _eq(session_id), "status": "eq.submitted"},
               body={"status": "in_progress", "submitted_at": None}, prefer="return=minimal")


# ---- submissions ---------------------------------------------------------------------

async def create_submission(payload: dict) -> dict:
    rows = await _rows("POST", "acad_submissions", body=payload, prefer="return=representation")
    return rows[0]


async def get_submission(guild_id: int, submission_id: int) -> dict | None:
    rows = await _rows("GET", "acad_submissions",
                       params={"guild_id": _eq(guild_id), "id": _eq(submission_id), "select": "*"})
    return rows[0] if rows else None


async def get_submission_by_message(message_id: int) -> dict | None:
    rows = await _rows("GET", "acad_submissions",
                       params={"grading_message_id": _eq(message_id), "select": "*"})
    return rows[0] if rows else None


async def set_submission_message(submission_id: int, channel_id: int, message_id: int) -> None:
    await _req("PATCH", "acad_submissions", params={"id": _eq(submission_id)},
               body={"grading_channel_id": channel_id, "grading_message_id": message_id},
               prefer="return=minimal")


async def list_submissions(guild_id: int, status: str | None = None, user_id: int | None = None, limit: int = 25) -> list[dict]:
    params = {"guild_id": _eq(guild_id), "select": "*", "order": "id.desc", "limit": str(limit)}
    if status:
        params["status"] = _eq(status)
    if user_id is not None:
        params["discord_user_id"] = _eq(user_id)
    return await _rows("GET", "acad_submissions", params=params)


async def latest_submission(guild_id: int, user_id: int, exam_id: int) -> dict | None:
    rows = await _rows("GET", "acad_submissions", params={
        "guild_id": _eq(guild_id), "discord_user_id": _eq(user_id), "exam_id": _eq(exam_id),
        "select": "id,status", "order": "id.desc", "limit": "1"})
    return rows[0] if rows else None


async def get_answer_marks(submission_id: int) -> list[dict]:
    return await _rows("GET", "acad_answer_marks", params={
        "submission_id": _eq(submission_id), "select": "*", "order": "position.asc"})


async def upsert_answer_marks(rows: list[dict]) -> None:
    if not rows:
        return
    await _req("POST", "acad_answer_marks", params={"on_conflict": "submission_id,position"},
               body=rows, prefer="resolution=merge-duplicates,return=minimal")


async def finalize_submission(submission_id: int, *, new_status: str, grader_id: int,
                              score: float | None, feedback: str | None) -> bool:
    """Atomically move pending -> graded / resubmit_requested. True for exactly one caller."""
    rows = await _rows("PATCH", "acad_submissions",
                       params={"id": _eq(submission_id), "status": "eq.pending"},
                       body={"status": new_status, "graded_by": grader_id, "graded_at": _ts(),
                             "final_score": score, "feedback": feedback},
                       prefer="return=representation")
    return bool(rows)


async def insert_grade(submission_id: int, grader_id: int, outcome: str, score: float | None,
                       total_marks: int, feedback: str | None, breakdown: list[dict]) -> None:
    await _req("POST", "acad_grades",
               body={"submission_id": submission_id, "grader_id": grader_id, "outcome": outcome,
                     "score": score, "total_marks": total_marks, "feedback": feedback,
                     "breakdown": breakdown},
               prefer="return=minimal")
