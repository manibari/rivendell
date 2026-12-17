#!/usr/bin/env python3
"""Check the human-written sections of a session handoff without echoing its contents."""
from pathlib import Path
import re
import sys

# Keep in sync with code_run_waste.SECRET. Each skill can be deployed alone.
SECRET = re.compile(r"""(?:\bsk-|\bBearer\s+|token\s*=\s*)["']?[^\s"'&;]+""", re.I)
GOAL = "在做什麼"
NEXT = "下一步"
ACTIVE = "In progress"
ITEM = re.compile(r"^(?:[-+*]|\d+[.)])\s+(?:\[[ xX]\]\s*)?(.*)$")
PLACEHOLDER = re.compile(r"^(?:todo\b|tbd\b|fixme\b|placeholder\b|待填|待補|未填|n/a$|none$|無$)", re.I)
REFERENCE = re.compile(
    r"\b[A-Z][A-Z0-9]+-\d+\b|#\d+\b|"
    r"(?:\bbranch\b|分支)\s*[:=：]?\s*`?[\w.-]+|"
    r"(?:^|[\s`(])(?:[~.\w-]*/)+[\w.-]+|"
    r"\b[\w-]+\.[a-zA-Z][\w-]*\b|\b(?:Dockerfile|Makefile)\b"
)


def gaps(note):
    section = None
    goal = step = reference = legacy_reference = has_active = False
    lines = note.splitlines()
    written = len(lines)
    for index, line in enumerate(lines):
        line = line.strip()
        if line == "---" or line.startswith("## 機械現況"):
            written = index
            break
        if line.startswith("## "):
            section = line[3:].strip()
            if section == "進行中":
                section = ACTIVE
            has_active |= section == ACTIVE
            continue
        if section not in (GOAL, NEXT, ACTIVE):
            continue
        item = ITEM.match(line)
        content = (item.group(1) if item else line).strip(" *_`[]<>")
        if not re.search(r"\w", content) or PLACEHOLDER.match(content):
            continue
        if section == GOAL:
            goal = True
        if section == NEXT and item:
            step = True
        if section == ACTIVE and item:
            reference |= bool(REFERENCE.search(content))
        elif section == GOAL or (section == NEXT and item):
            legacy_reference |= bool(REFERENCE.search(content))
    if not goal:
        yield "Fill in the goal."
    if not step:
        yield "Add a next-steps list item."
    if not (reference if has_active else legacy_reference):
        yield "Name a file path, branch or task ID in an in-progress item."
    if written > 120:
        yield "Shorten the written part of the handoff to 120 lines or fewer."
    if SECRET.search(note):
        yield "Remove key-like strings from the handoff."


def main(path):
    try:
        errors = list(gaps(Path(path).read_text(encoding="utf-8")))
    except (OSError, UnicodeError):
        errors = ["Cannot read the handoff note."]
    print("\n".join(errors) or "handoff ok")
    return int(bool(errors))


if __name__ == "__main__":
    sys.exit(main(sys.argv[1]))
