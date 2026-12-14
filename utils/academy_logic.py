"""
Pure helpers for Evergreen Academy. No Discord and no database imports, so
everything here can be unit tested on its own.
"""

import re

LETTERS = "ABCDEFGHIJ"
QTYPE_LABEL = {
    "mcq": "Multiple choice",
    "tf": "True / False",
    "short": "Short answer",
    "long": "Written answer",
}
DOC_TYPE_LABEL = {
    "official": "Official Evergreen document",
    "mechanics": "General P&W mechanics",
    "community": "Community strategy (not official policy)",
}
SHORT_MAX = 400
LONG_MAX = 3500
MAX_EXAM_QUESTIONS = 25  # Discord select menus hold 25 options


# ---- references -----------------------------------------------------------

def make_ref(submission_id: int) -> str:
    return f"ACA-{int(submission_id):05d}"


def parse_ref(text: str) -> int | None:
    m = re.fullmatch(r"\s*(?:ACA-)?0*(\d{1,9})\s*", (text or "").upper())
    return int(m.group(1)) if m else None


# ---- text helpers ---------------------------------------------------------

def truncate(text: str | None, limit: int) -> str:
    text = (text or "").strip()
    if len(text) <= limit:
        return text
    return text[: max(limit - 1, 0)].rstrip() + "…"


def is_http_url(url: str) -> bool:
    return bool(re.fullmatch(r"https?://[^\s<>]+", (url or "").strip()))


def chunk_blocks(blocks: list[str], limit: int = 3800) -> list[str]:
    """Pack text blocks into messages of at most `limit` characters."""
    out: list[str] = []
    cur = ""
    for block in blocks:
        block = block if len(block) <= limit else block[: limit - 1] + "…"
        if cur and len(cur) + 2 + len(block) > limit:
            out.append(cur)
            cur = block
        else:
            cur = f"{cur}\n\n{block}" if cur else block
    if cur:
        out.append(cur)
    return out


# ---- question building -------------------------------------------------------

def parse_options(raw: str) -> list[str]:
    """One option per line. Leading 'A)', 'B.', '1-' or bullets are stripped."""
    options = []
    for line in (raw or "").splitlines():
        line = re.sub(r"^\s*(?:[-*•]|\(?[A-Ja-j0-9]{1,2}[\).:\-])\s+", "", line).strip()
        if line:
            options.append(line)
    if not 2 <= len(options) <= len(LETTERS):
        raise ValueError("Give between 2 and 10 options, one per line.")
    if any(len(o) > 100 for o in options):
        raise ValueError("Each option must be 100 characters or fewer.")
    return options


def normalise_key(qtype: str, raw: str | None, option_count: int = 0) -> str | None:
    """Validate the answer key typed by staff. Returns the stored code or None."""
    raw = (raw or "").strip()
    if qtype in ("short", "long"):
        return None
    if not raw:
        raise ValueError("This question type needs a correct answer.")
    if qtype == "tf":
        v = raw.lower()
        if v in ("true", "t", "yes"):
            return "true"
        if v in ("false", "f", "no"):
            return "false"
        raise ValueError("For true/false, the correct answer must be True or False.")
    letter = raw.upper()[:1]
    if letter not in LETTERS[:option_count]:
        raise ValueError(f"The correct answer must be a letter from A to {LETTERS[option_count - 1]}.")
    return letter


def option_text(row: dict, code: str | None) -> str:
    """Readable text for a stored answer code."""
    if code is None or code == "":
        return ""
    qtype = row.get("qtype")
    if qtype == "tf":
        return "True" if code == "true" else "False"
    if qtype == "mcq":
        options = row.get("options") or []
        idx = LETTERS.find(code)
        if 0 <= idx < len(options):
            return f"{code}) {options[idx]}"
        return str(code)
    return str(code)


# ---- marking ----------------------------------------------------------------

def auto_mark(row: dict) -> tuple[float, str] | None:
    """Automatic assist for MCQ and true/false. None = needs a human."""
    if row.get("qtype") not in ("mcq", "tf"):
        return None
    key = row.get("correct_answer")
    if not key:
        return None
    marks = float(row.get("marks") or 0)
    ans = row.get("answer")
    if ans is not None and ans == key:
        return marks, "correct"
    return 0.0, "incorrect"


def verdict_for(awarded: float, max_marks: float) -> str:
    if awarded <= 0:
        return "incorrect"
    if awarded >= max_marks:
        return "correct"
    return "partial"


def fmt_marks(value) -> str:
    try:
        v = float(value)
    except (TypeError, ValueError):
        return "0"
    return str(int(v)) if v == int(v) else f"{v:.2f}".rstrip("0").rstrip(".")


def total_awarded(mark_rows: list[dict]) -> float:
    return sum(float(r.get("marks_awarded") or 0) for r in mark_rows)


def ungraded_positions(answer_rows: list[dict], mark_rows: list[dict]) -> list[int]:
    done = {int(r["position"]) for r in mark_rows}
    return [int(a["position"]) for a in answer_rows if int(a["position"]) not in done]


VERDICT_ICON = {"correct": "✅", "partial": "🟡", "incorrect": "❌"}


# ---- grading post -------------------------------------------------------------

def question_block(row: dict, *, include_key: bool, answer_limit: int = 3000) -> str:
    """One question for the IA channel / grading panel."""
    pos = row["position"]
    head = f"**Q{pos}** · {QTYPE_LABEL.get(row.get('qtype'), '?')} · {fmt_marks(row.get('marks'))} mark(s)"
    lines = [head, truncate(row.get("question"), 600)]
    if row.get("qtype") == "mcq":
        for i, o in enumerate(row.get("options") or []):
            lines.append(f"{LETTERS[i]}) {o}")
    ans = row.get("answer")
    shown = option_text(row, ans) if row.get("qtype") in ("mcq", "tf") else (ans or "")
    lines.append("**Answer:** " + (truncate(shown, answer_limit) if shown else "*(no answer)*"))
    if include_key:
        if row.get("qtype") in ("mcq", "tf") and row.get("correct_answer"):
            lines.append("**Key:** " + option_text(row, row["correct_answer"]))
        if row.get("guidance"):
            lines.append("**Guidance:** " + truncate(row["guidance"], 500))
    return "\n".join(lines)


# ---- document search ----------------------------------------------------------

_WORD = re.compile(r"[a-z0-9]+")
_STOP = frozenset(
    "the and for with from that this what which who how when where why are was were have has "
    "can will not you your our show give get want need find link document guide where "
    "please me i to of in on a an is it about".split()
)


def keywords(text: str) -> list[str]:
    return [w for w in _WORD.findall((text or "").lower()) if w not in _STOP and (len(w) > 2 or w in {"ma", "ia", "ea", "fa"})]


def score_material(material: dict, query_terms: list[str]) -> float:
    hay_title = " ".join(keywords(material.get("title") or ""))
    hay_kw = " ".join(keywords(material.get("keywords") or ""))
    score = 0.0
    for t in query_terms:
        if t in hay_title:
            score += 3.0
        if t in hay_kw:
            score += 2.0
    return score


def search_materials(materials: list[dict], query: str, limit: int = 5) -> list[dict]:
    terms = keywords(query)
    if not terms:
        return []
    scored = [(score_material(m, terms), m) for m in materials]
    scored = [s for s in scored if s[0] > 0]
    scored.sort(key=lambda s: s[0], reverse=True)
    return [m for _, m in scored[:limit]]
