"""Database helpers for the Academy cog.

Uses the bot's existing Supabase REST session initialized by utils.database.
This is deliberately isolated from the existing alliance/economy tables.
"""
from utils import database

def _api(table: str) -> str:
    if not database._session or not database._base_url:
        raise RuntimeError("Database client is not initialized")
    return f"{database._base_url}/rest/v1/{table}"

async def _request(method: str, table: str, *, params=None, payload=None, prefer=None):
    headers = {}
    if prefer:
        headers["Prefer"] = prefer
    async with database._session.request(
        method, _api(table), params=params, json=payload, headers=headers
    ) as resp:
        body = await resp.text()
        if resp.status not in (200, 201, 204):
            raise RuntimeError(f"Academy database error ({resp.status}): {body[:500]}")
        if not body:
            return []
        try:
            import json
            return json.loads(body)
        except ValueError:
            return []

async def list_subjects(guild_id: int):
    return await _request("GET", "academy_subjects", params={
        "guild_id": f"eq.{guild_id}", "active": "eq.true",
        "select": "id,name,description,created_at", "order": "name.asc"
    })

async def add_subject(guild_id: int, name: str, description: str):
    rows = await _request("POST", "academy_subjects", payload={
        "guild_id": guild_id, "name": name, "description": description, "active": True
    }, prefer="return=representation")
    return rows[0] if rows else None

async def add_question(guild_id: int, subject_id: int, prompt: str,
                       options: list[str], correct_option: int | None,
                       explanation: str, points: int = 1):
    rows = await _request("POST", "academy_questions", payload={
        "guild_id": guild_id, "subject_id": subject_id, "prompt": prompt,
        "options": options, "correct_option": correct_option,
        "explanation": explanation, "points": points, "active": True
    }, prefer="return=representation")
    return rows[0] if rows else None

async def list_questions(guild_id: int, subject_id: int, limit: int = 100):
    return await _request("GET", "academy_questions", params={
        "guild_id": f"eq.{guild_id}", "subject_id": f"eq.{subject_id}",
        "active": "eq.true",
        "select": "id,subject_id,prompt,options,correct_option,explanation,points",
        "order": "id.asc", "limit": str(limit)
    })

async def create_submission(guild_id: int, user_id: int, subject_id: int,
                            answers: list[dict], auto_score: int, max_score: int):
    rows = await _request("POST", "academy_submissions", payload={
        "guild_id": guild_id, "user_id": user_id, "subject_id": subject_id,
        "answers": answers, "auto_score": auto_score, "max_score": max_score,
        "status": "pending"
    }, prefer="return=representation")
    return rows[0] if rows else None

async def get_submission(guild_id: int, submission_id: int):
    rows = await _request("GET", "academy_submissions", params={
        "guild_id": f"eq.{guild_id}", "id": f"eq.{submission_id}", "select": "*", "limit": "1"
    })
    return rows[0] if rows else None

async def list_pending(guild_id: int, limit: int = 20):
    return await _request("GET", "academy_submissions", params={
        "guild_id": f"eq.{guild_id}", "status": "eq.pending",
        "select": "*", "order": "submitted_at.asc", "limit": str(limit)
    })

async def grade_submission(guild_id: int, submission_id: int, grader_id: int,
                           score: int, feedback: str):
    rows = await _request("PATCH", "academy_submissions", params={
        "guild_id": f"eq.{guild_id}", "id": f"eq.{submission_id}",
        "status": "eq.pending"
    }, payload={
        "status": "graded", "graded_by": grader_id, "final_score": score,
        "feedback": feedback
    }, prefer="return=representation")
    return rows[0] if rows else None
