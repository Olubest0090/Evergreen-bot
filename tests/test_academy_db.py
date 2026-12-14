"""
Tests for utils/academy_db.py against an in-memory fake of the REST layer.

The fake enforces the two database rules the real schema enforces (one open
session per member per exam, one submission per session) so the duplicate and
race guards can be exercised without Supabase.
"""
import asyncio
import os
import sys
import unittest

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

from utils import academy_db as db  # noqa: E402


class FakeRest:
    def __init__(self):
        self.t = {n: [] for n in (
            "acad_settings", "acad_subjects", "acad_questions", "acad_exams", "acad_exam_questions",
            "acad_sessions", "acad_answers", "acad_submissions", "acad_answer_marks", "acad_grades")}
        self.ids = {}
        self.calls = []

    def _match(self, row, params):
        for k, v in (params or {}).items():
            if k in ("select", "order", "limit", "on_conflict"):
                continue
            op, _, val = v.partition(".")
            cell = row.get(k)
            if op == "eq" and str(cell) != val:
                return False
        return True

    async def __call__(self, method, table, *, params=None, body=None, prefer=None):
        await asyncio.sleep(0)  # yield, so gather() really interleaves
        self.calls.append((method, table, params))
        rows = self.t[table]
        if method == "GET":
            if table == "acad_exam_questions" and params and "question:acad_questions(*)" in params.get("select", ""):
                out = []
                for r in rows:
                    if self._match(r, params):
                        q = next(x for x in self.t["acad_questions"] if x["id"] == r["question_id"])
                        out.append({"position": r["position"], "question": q})
                return sorted(out, key=lambda r: r["position"])
            out = [dict(r) for r in rows if self._match(r, params)]
            if params and params.get("select") not in (None, "*"):
                cols = params["select"].split(",")
                out = [{c: r.get(c) for c in cols} for r in out]
            if params and "order" in params:
                col, _, d = params["order"].partition(".")
                out.sort(key=lambda r: r.get(col) or 0, reverse=(d == "desc"))
            if params and "limit" in params:
                out = out[: int(params["limit"])]
            return out
        if method == "POST":
            items = body if isinstance(body, list) else [body]
            made = []
            for item in items:
                row = dict(item)
                self._unique(table, row)
                if table not in ("acad_answers", "acad_exam_questions", "acad_answer_marks", "acad_settings"):
                    self.ids[table] = self.ids.get(table, 0) + 1
                    row.setdefault("id", self.ids[table])
                if table == "acad_sessions":
                    row.setdefault("status", "in_progress")
                    row.setdefault("current_index", 1)
                if table == "acad_submissions":
                    row.setdefault("status", "pending")
                rows.append(row)
                made.append(dict(row))
            return made if prefer and "representation" in prefer else None
        if method == "PATCH":
            hit = [r for r in rows if self._match(r, params)]
            for r in hit:
                r.update(body)
            return [dict(r) for r in hit] if prefer and "representation" in prefer else None
        if method == "DELETE":
            hit = [r for r in rows if self._match(r, params)]
            for r in hit:
                rows.remove(r)
            return [dict(r) for r in hit]
        raise AssertionError(method)

    def _unique(self, table, row):
        if table == "acad_sessions":
            for r in self.t[table]:
                if (r["status"] == "in_progress" and r["guild_id"] == row["guild_id"]
                        and r["discord_user_id"] == row["discord_user_id"] and r["exam_id"] == row["exam_id"]):
                    raise db.AcademyDBError(409, "duplicate key", "test")
        if table == "acad_submissions":
            if any(r["session_id"] == row["session_id"] for r in self.t[table]):
                raise db.AcademyDBError(409, "duplicate key", "test")
        if table == "acad_exam_questions":
            for r in self.t[table]:
                if r["exam_id"] == row["exam_id"] and (r["position"] == row["position"] or r["question_id"] == row["question_id"]):
                    raise db.AcademyDBError(409, "duplicate key", "test")


def questions():
    return [
        {"id": 11, "position": 1, "qtype": "mcq", "question": "Q1", "options": ["a", "b"], "marks": 2,
         "guidance": "SECRET-GUIDE", "correct_answer": "B"},
        {"id": 12, "position": 2, "qtype": "long", "question": "Q2", "options": None, "marks": 5,
         "guidance": "expected", "correct_answer": None},
    ]


class DbTests(unittest.IsolatedAsyncioTestCase):
    def setUp(self):
        self.fake = FakeRest()
        self._orig = db._req
        db._req = self.fake

    def tearDown(self):
        db._req = self._orig

    async def test_session_is_created_once_and_resumed(self):
        s1, c1 = await db.create_session(1, 100, 7, questions())
        s2, c2 = await db.create_session(1, 100, 7, questions())
        self.assertTrue(c1)
        self.assertFalse(c2)
        self.assertEqual(s1["id"], s2["id"])
        self.assertEqual(len(self.fake.t["acad_answers"]), 2)  # snapshot written once

    async def test_two_members_get_separate_sessions(self):
        a, _ = await db.create_session(1, 100, 7, questions())
        b, _ = await db.create_session(1, 200, 7, questions())
        self.assertNotEqual(a["id"], b["id"])

    async def test_member_view_never_contains_key_or_guidance(self):
        s, _ = await db.create_session(1, 100, 7, questions())
        rows = await db.get_member_answers(s["id"])
        self.assertEqual(len(rows), 2)
        for r in rows:
            self.assertNotIn("correct_answer", r)
            self.assertNotIn("guidance", r)
        self.assertNotIn("SECRET-GUIDE", repr(rows))
        full = await db.get_full_answers(s["id"])
        self.assertEqual(full[0]["correct_answer"], "B")  # IA view still has it

    async def test_cannot_save_into_someone_elses_session(self):
        s, _ = await db.create_session(1, 100, 7, questions())
        self.assertFalse(await db.save_answer(s["id"], 999, 1, "A"))
        self.assertTrue(await db.save_answer(s["id"], 100, 1, "A"))
        full = await db.get_full_answers(s["id"])
        self.assertEqual(full[0]["answer"], "A")

    async def test_cannot_change_answers_after_submit(self):
        s, _ = await db.create_session(1, 100, 7, questions())
        await db.save_answer(s["id"], 100, 1, "B")
        self.assertTrue(await db.claim_session_for_submit(s["id"], 100))
        self.assertFalse(await db.save_answer(s["id"], 100, 1, "A"))
        self.assertEqual((await db.get_full_answers(s["id"]))[0]["answer"], "B")

    async def test_only_owner_can_submit(self):
        s, _ = await db.create_session(1, 100, 7, questions())
        self.assertFalse(await db.claim_session_for_submit(s["id"], 999))
        self.assertTrue(await db.claim_session_for_submit(s["id"], 100))

    async def test_double_click_submit_only_one_wins(self):
        s, _ = await db.create_session(1, 100, 7, questions())
        results = await asyncio.gather(*[db.claim_session_for_submit(s["id"], 100) for _ in range(5)])
        self.assertEqual(results.count(True), 1)

    async def test_reopen_after_failed_submission(self):
        s, _ = await db.create_session(1, 100, 7, questions())
        await db.claim_session_for_submit(s["id"], 100)
        await db.reopen_session(s["id"])
        self.assertEqual((await db.get_session(s["id"]))["status"], "in_progress")
        self.assertTrue(await db.claim_session_for_submit(s["id"], 100))

    async def test_one_submission_per_session(self):
        s, _ = await db.create_session(1, 100, 7, questions())
        payload = {"guild_id": 1, "session_id": s["id"], "discord_user_id": 100, "exam_id": 7,
                   "exam_title": "T", "total_marks": 7}
        await db.create_submission(payload)
        with self.assertRaises(db.AcademyDBError):
            await db.create_submission(payload)

    async def test_only_first_grader_finalizes(self):
        sub = await db.create_submission({"guild_id": 1, "session_id": 1, "discord_user_id": 100,
                                          "exam_id": 7, "exam_title": "T", "total_marks": 7})
        r = await asyncio.gather(
            db.finalize_submission(sub["id"], new_status="graded", grader_id=1, score=5, feedback="a"),
            db.finalize_submission(sub["id"], new_status="graded", grader_id=2, score=7, feedback="b"),
            db.finalize_submission(sub["id"], new_status="resubmit_requested", grader_id=3, score=None, feedback="c"),
        )
        self.assertEqual(r.count(True), 1)
        row = self.fake.t["acad_submissions"][0]
        self.assertNotEqual(row["status"], "pending")

    async def test_snapshot_is_renumbered_and_isolated_from_later_edits(self):
        qs = questions()
        qs[0]["position"], qs[1]["position"] = 1, 4  # gap, as if two questions were removed
        s, _ = await db.create_session(1, 100, 7, qs)
        positions = [r["position"] for r in await db.get_member_answers(s["id"])]
        self.assertEqual(positions, [1, 2])
        qs[0]["question"] = "EDITED LATER"
        self.assertEqual((await db.get_member_answers(s["id"]))[0]["question"], "Q1")

    async def test_exam_question_order_and_duplicates(self):
        self.fake.t["acad_questions"] += [dict(q, active=True) for q in questions()]
        self.assertEqual(await db.add_exam_question(7, 11), 1)
        self.assertEqual(await db.add_exam_question(7, 12), 2)
        with self.assertRaises(ValueError):
            await db.add_exam_question(7, 11)
        got = await db.get_exam_questions(7)
        self.assertEqual([q["id"] for q in got], [11, 12])

    async def test_inactive_questions_are_left_out(self):
        self.fake.t["acad_questions"] += [dict(questions()[0], active=True), dict(questions()[1], active=False)]
        await db.add_exam_question(7, 11)
        await db.add_exam_question(7, 12)
        self.assertEqual([q["id"] for q in await db.get_exam_questions(7)], [11])

    async def test_errors_raise_instead_of_looking_like_no_rows(self):
        async def boom(*a, **k):
            raise db.AcademyDBError(500, "server down", "x")
        db._req = boom
        with self.assertRaises(db.AcademyDBError):
            await db.get_open_session(1, 100, 7)


if __name__ == "__main__":
    unittest.main()
