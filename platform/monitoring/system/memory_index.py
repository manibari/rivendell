"""Keep each Claude memory index (MEMORY.md) small enough to load in full.

Claude Code loads only the first 24.4 KB of MEMORY.md and drops the rest. On
2026-12-17 the ChimesERP index was 35 KB, so new sessions did not see 49 of
its 189 entries. The owner: 「記憶索引要定期清吧」.

`sk maintain` runs this every night with --fix; without --fix it only reports.
Over LIMIT bytes, --fix shortens the longest entries to their first clause until
the index is at TARGET bytes. It first copies the full line into the memory file
of that entry, so no text is lost. It never removes an entry. Exit 1 means that an
index is still over LIMIT (a person or a session must regroup it).
"""
from __future__ import annotations

import os
import re
import sys
from pathlib import Path

LIMIT = 20_000
TARGET = 18_000
MIN_HOOK = 24  # a shorter hook stays as it is
ENTRY = re.compile(r"^(- \[.*?\]\(([^)/]+\.md)\).*?) — (.+)$")
MARK = "Full index line (moved by sk maintain): "


def size(lines: list[str]) -> int:
    return len(("\n".join(lines) + "\n").encode())


def first_clause(hook: str) -> str:
    """Cut at the first clause end that leaves a useful hook."""
    for m in re.finditer(r"[;；。]\s*|\.\s+", hook):
        if m.start() >= MIN_HOOK:
            return hook[: m.start()].rstrip()
    return hook


def shorten(index: Path) -> int:
    """Shorten the longest entries. Return how many changed."""
    before = index.read_text()
    lines = before.splitlines()
    changed: list[tuple[Path, str]] = []
    for i in sorted(range(len(lines)), key=lambda n: -len(lines[n].encode())):
        if size(lines) <= TARGET:
            break
        m = ENTRY.match(lines[i])
        if not m:
            continue
        hook, topic = first_clause(m[3]), index.parent / m[2]
        if hook == m[3] or not topic.is_file():
            continue
        changed.append((topic, lines[i]))
        lines[i] = f"{m[1]} — {hook}"
    for topic, line in changed:
        text = topic.read_text()
        if line not in text:
            topic.write_text(f"{text.rstrip()}\n\n{MARK}{line}\n")
    if index.read_text() != before:
        raise RuntimeError("index changed during the cleanup; left as it was")
    if changed:
        tmp = index.with_name(".MEMORY.md.tmp")
        tmp.write_text("\n".join(lines) + "\n")
        os.replace(tmp, index)
    return len(changed)


def main(argv: list[str]) -> int:
    root = Path(os.environ.get("SK_CLAUDE_PROJECTS", Path.home() / ".claude/projects"))
    indexes = sorted({p.resolve() for p in root.glob("*/memory/MEMORY.md")})
    if not indexes:
        print(f"  未判讀：{root} 底下找不到記憶索引")
        return 2
    still_over = 0
    for index in indexes:
        n = index.stat().st_size
        if n <= LIMIT:
            continue
        name = index.parent.parent.name
        if "--fix" not in argv:
            print(f"  超過 {LIMIT} bytes：{name}（{n}）")
            still_over += 1
            continue
        try:
            count = shorten(index)
        except (OSError, RuntimeError) as exc:
            print(f"  未處理：{name}（{exc}）")
            still_over += 1
            continue
        now = index.stat().st_size
        print(f"  已縮短 {count} 條：{name}（{n} -> {now}）")
        if now > LIMIT:
            print(f"  仍超過上限，需要人工合併：{name}（{now}）")
            still_over += 1
    print(f"  檢查 {len(indexes)} 份記憶索引，{still_over} 份超過上限")
    return 1 if still_over else 0


if __name__ == "__main__":
    sys.exit(main(sys.argv[1:]))
