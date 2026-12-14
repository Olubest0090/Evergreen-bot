"""Unit tests for utils/academy_logic.py (pure functions, no Discord or database)."""
import os
import sys
import unittest

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

from utils import academy_logic as L  # noqa: E402


class RefTests(unittest.TestCase):
    def test_round_trip(self):
        self.assertEqual(L.make_ref(12), "ACA-00012")
        self.assertEqual(L.parse_ref("ACA-00012"), 12)
        self.assertEqual(L.parse_ref("aca-12"), 12)
        self.assertEqual(L.parse_ref("12"), 12)
        self.assertIsNone(L.parse_ref("hello"))
        self.assertIsNone(L.parse_ref(""))


class OptionTests(unittest.TestCase):
    def test_strips_labels(self):
        self.assertEqual(L.parse_options("A) one\nB. two\n- three\n"), ["one", "two", "three"])

    def test_keeps_plain_text_starting_with_number(self):
        self.assertEqual(L.parse_options("5 barracks\n3 drydocks"), ["5 barracks", "3 drydocks"])

    def test_limits(self):
        with self.assertRaises(ValueError):
            L.parse_options("only one")
        with self.assertRaises(ValueError):
            L.parse_options("\n".join(f"opt{i}" for i in range(11)))
        with self.assertRaises(ValueError):
            L.parse_options("ok\n" + "x" * 101)


class KeyTests(unittest.TestCase):
    def test_tf(self):
        self.assertEqual(L.normalise_key("tf", " True "), "true")
        self.assertEqual(L.normalise_key("tf", "no"), "false")
        with self.assertRaises(ValueError):
            L.normalise_key("tf", "maybe")

    def test_mcq(self):
        self.assertEqual(L.normalise_key("mcq", "b", 4), "B")
        with self.assertRaises(ValueError):
            L.normalise_key("mcq", "E", 4)
        with self.assertRaises(ValueError):
            L.normalise_key("mcq", "", 4)

    def test_written_has_no_key(self):
        self.assertIsNone(L.normalise_key("long", "anything"))
        self.assertIsNone(L.normalise_key("short", None))


class MarkingTests(unittest.TestCase):
    def row(self, **kw):
        base = {"qtype": "mcq", "correct_answer": "B", "answer": "B", "marks": 2}
        base.update(kw)
        return base

    def test_auto_correct_and_wrong(self):
        self.assertEqual(L.auto_mark(self.row()), (2.0, "correct"))
        self.assertEqual(L.auto_mark(self.row(answer="A")), (0.0, "incorrect"))

    def test_written_never_auto_marked(self):
        self.assertIsNone(L.auto_mark(self.row(qtype="long")))
        self.assertIsNone(L.auto_mark(self.row(qtype="short")))

    def test_no_key_means_human(self):
        self.assertIsNone(L.auto_mark(self.row(correct_answer=None)))

    def test_tf(self):
        self.assertEqual(L.auto_mark({"qtype": "tf", "correct_answer": "true", "answer": "true", "marks": 1}), (1.0, "correct"))

    def test_verdict(self):
        self.assertEqual(L.verdict_for(0, 5), "incorrect")
        self.assertEqual(L.verdict_for(2.5, 5), "partial")
        self.assertEqual(L.verdict_for(5, 5), "correct")

    def test_totals_and_missing(self):
        marks = [{"position": 1, "marks_awarded": 2}, {"position": 3, "marks_awarded": "1.5"}]
        self.assertEqual(L.total_awarded(marks), 3.5)
        answers = [{"position": 1}, {"position": 2}, {"position": 3}]
        self.assertEqual(L.ungraded_positions(answers, marks), [2])

    def test_fmt(self):
        self.assertEqual(L.fmt_marks(3.0), "3")
        self.assertEqual(L.fmt_marks(2.5), "2.5")
        self.assertEqual(L.fmt_marks(None), "0")


class DisplayTests(unittest.TestCase):
    def test_option_text(self):
        row = {"qtype": "mcq", "options": ["x", "y"]}
        self.assertEqual(L.option_text(row, "B"), "B) y")
        self.assertEqual(L.option_text({"qtype": "tf"}, "true"), "True")
        self.assertEqual(L.option_text(row, None), "")

    def test_block_hides_key_for_members_and_shows_for_ia(self):
        row = {"position": 1, "qtype": "mcq", "question": "Q?", "options": ["a", "b"], "marks": 2,
               "answer": "A", "correct_answer": "B", "guidance": "because"}
        member = L.question_block(row, include_key=False)
        ia = L.question_block(row, include_key=True)
        self.assertNotIn("Key", member)
        self.assertNotIn("because", member)
        self.assertIn("**Key:** B) b", ia)
        self.assertIn("because", ia)

    def test_chunking_respects_limit(self):
        blocks = ["x" * 1000] * 10
        pages = L.chunk_blocks(blocks, 3800)
        self.assertTrue(all(len(p) <= 3800 for p in pages))
        self.assertEqual(sum(p.count("x") for p in pages), 10000)

    def test_truncate(self):
        self.assertEqual(L.truncate("abc", 10), "abc")
        self.assertEqual(len(L.truncate("a" * 50, 10)), 10)


class SearchTests(unittest.TestCase):
    mats = [
        {"title": "Raiding Guide", "keywords": "raid loot pirate"},
        {"title": "Military Affairs Manual", "keywords": "mmr warchest"},
        {"title": "Saplings Graduation", "keywords": "bloom bank"},
    ]

    def test_finds_by_title_and_keyword(self):
        self.assertEqual(L.search_materials(self.mats, "show me the raiding guide")[0]["title"], "Raiding Guide")
        self.assertEqual(L.search_materials(self.mats, "what is mmr")[0]["title"], "Military Affairs Manual")
        self.assertEqual(L.search_materials(self.mats, "bloom")[0]["title"], "Saplings Graduation")

    def test_no_match(self):
        self.assertEqual(L.search_materials(self.mats, "cooking recipes"), [])
        self.assertEqual(L.search_materials(self.mats, "the and"), [])

    def test_url_check(self):
        self.assertTrue(L.is_http_url("https://docs.google.com/document/d/abc"))
        self.assertFalse(L.is_http_url("javascript:alert(1)"))
        self.assertFalse(L.is_http_url("https://a b"))


if __name__ == "__main__":
    unittest.main()
