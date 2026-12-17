"""Change the bot footer from "Evergreen MILCOM" to "Evergreen Tech".

Run from the repo root:  python apply_footer_tech.py

Edits exactly two lines and nothing else:
  utils/embeds.py   FOOTER_TEXT = "Evergreen MILCOM"            (used by every shared embed)
  cogs/link.py      embed.set_footer(text="Evergreen MILCOM")   (the one hardcoded footer)

Each file is checked first (the old line must appear exactly once). A backup named
<file>.bak_footer is written before any change. Safe to run twice.
"""
import shutil
import sys

NEW = "Evergreen Tech"

EDITS = [
    ("utils/embeds.py",
     'FOOTER_TEXT = "Evergreen MILCOM"',
     f'FOOTER_TEXT = "{NEW}"'),
    ("cogs/link.py",
     'embed.set_footer(text="Evergreen MILCOM")',
     f'embed.set_footer(text="{NEW}")'),
]


def main() -> int:
    plan = []
    for path, old, new in EDITS:
        try:
            with open(path, encoding="utf-8") as fh:
                text = fh.read()
        except FileNotFoundError:
            print(f"STOP: {path} not found. Run this from the repo root (~/evergreen-bot).")
            return 1
        if new in text and old not in text:
            print(f"already done: {path}")
            continue
        count = text.count(old)
        if count != 1:
            print(f"STOP: expected the line below exactly once in {path}, found {count}:\n  {old}")
            print("Nothing was changed.")
            return 1
        plan.append((path, old, new, text))

    for path, old, new, text in plan:
        shutil.copyfile(path, path + ".bak_footer")
        with open(path, "w", encoding="utf-8") as fh:
            fh.write(text.replace(old, new))
        print(f"changed: {path}  (backup: {path}.bak_footer)")

    print("Done." if plan else "Nothing to do.")
    return 0


if __name__ == "__main__":
    sys.exit(main())
