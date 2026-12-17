#!/usr/bin/env python3
"""Apply the Evergreen Mentor upgrade to cogs/ai.py. Run inside ~/evergreen-bot.

Safe: checks every change first, writes nothing if any check fails, keeps a backup.
"""
import pathlib
import py_compile
import re
import shutil
import sys

TARGET = pathlib.Path("cogs/ai.py")
BACKUP = pathlib.Path("cogs/ai.py.bak_mentor")


def main() -> None:
    if not TARGET.exists():
        sys.exit("cogs/ai.py not found. Run this from inside ~/evergreen-bot.")
    for needed in ("utils/mentor_persona.py", "utils/knowledge_clean.py"):
        if not pathlib.Path(needed).exists():
            sys.exit(f"{needed} is missing. Unzip the package into ~/evergreen-bot first.")
    src = TARGET.read_text(encoding="utf-8")
    if "mentor_persona" in src:
        print("Already patched. Nothing to do.")
        return
    out = src

    def regex_once(pattern: str, repl: str, label: str, flags: int = 0) -> None:
        nonlocal out
        new, n = re.subn(pattern, lambda m: repl, out, flags=flags)
        if n != 1:
            sys.exit(f"STOP: expected 1 match for {label}, found {n}. Nothing was changed.")
        out = new

    def text_once(old: str, new: str, label: str) -> None:
        regex_once(re.escape(old), new, label)

    regex_once(
        r"^from utils import database\n",
        "from utils import database\n"
        "from utils.mentor_persona import SYSTEM_CORE_MENTOR, SYSTEM_CASUAL_MENTOR\n"
        "from utils.knowledge_clean import clean_knowledge\n",
        "imports", re.MULTILINE,
    )
    regex_once(
        r"^SYSTEM_CORE = \(\n.*?\n\)\n(?=\nSYSTEM_TACTICAL = \()",
        "SYSTEM_CORE = SYSTEM_CORE_MENTOR\n",
        "SYSTEM_CORE", re.MULTILINE | re.DOTALL,
    )
    regex_once(
        r"^SYSTEM_CASUAL = \(\n.*?\n\)\n(?=\n_TACTICAL_RE = )",
        "SYSTEM_CASUAL = SYSTEM_CASUAL_MENTOR\n",
        "SYSTEM_CASUAL", re.MULTILINE | re.DOTALL,
    )
    text_once("MAX_KNOWLEDGE_CHARS = 4_000", "MAX_KNOWLEDGE_CHARS = 6_000", "MAX_KNOWLEDGE_CHARS")
    text_once("KNOWLEDGE_MAX_CHUNKS = 8", "KNOWLEDGE_MAX_CHUNKS = 10", "KNOWLEDGE_MAX_CHUNKS")
    text_once("MAX_REPLY_CHARS = 600", "MAX_REPLY_CHARS = 1800", "MAX_REPLY_CHARS")
    text_once(
        '"temperature": 0.55,\n        "max_tokens": GROQ_MAX_TOKENS,',
        '"temperature": 0.4,\n        "max_tokens": GROQ_MAX_TOKENS,',
        "groq temperature",
    )
    text_once(
        "            for content, url in rows:\n                await database.add_ai_knowledge(",
        "            for content, url in rows:\n"
        "                content = await clean_knowledge(llm_generate_ex, session, content)\n"
        "                await database.add_ai_knowledge(",
        "knowledge ingest",
    )

    shutil.copyfile(TARGET, BACKUP)
    TARGET.write_text(out, encoding="utf-8")
    try:
        py_compile.compile(str(TARGET), doraise=True)
    except py_compile.PyCompileError as e:
        shutil.copyfile(BACKUP, TARGET)
        sys.exit(f"Patched file failed to compile, restored the original: {e}")
    print("Done. Backup saved as cogs/ai.py.bak_mentor")
    print("Next: git add -A && git commit -m 'Mentor AI upgrade' && git push")


if __name__ == "__main__":
    main()
