"""Best-effort accounting for completed Codex items across dispatch attempts."""
from collections import Counter
import json
import os
from pathlib import Path
import re
import shlex

# Copied from ChimesERP scripts/dev_efficiency.py.
TEST = re.compile(r"\b(pytest|unittest|vitest|playwright|npm (?:run )?test|node --test)\b")
SECRET = re.compile(r"""(?:\bsk-|\bBearer\s+|token\s*=\s*)["']?[^\s"'&;]+""", re.I)
POLL = re.compile(r"\bwatch\s|\buntil\b.*?;\s*do\s+sleep\b", re.S)
SLEEP = re.compile(r"\bsleep\s+(\d+(?:\.\d+)?)\b")
PATCH = re.compile(r"^\*\*\* (?:Update File|Add File|Delete File|Move to): (.+)$", re.M)


def iter_events(paths):
    for path in paths:
        try:
            with Path(path).open("rb") as stream:
                for line in stream:
                    try:
                        event = json.loads(line)
                    except (ValueError, RecursionError):
                        continue
                    if isinstance(event, dict):
                        yield event
        except OSError:
            continue


def unwrap(command):
    if command.startswith("/bin/zsh -lc "):
        try:
            return shlex.split(command)[2]
        except (ValueError, IndexError):
            return command.removeprefix("/bin/zsh -lc ").strip("'")
    return command


def segments(command):
    lexer = shlex.shlex(command, posix=True, punctuation_chars=";&|>\n")
    lexer.whitespace = " \t\r"
    lexer.whitespace_split = True
    lexer.commenters = ""
    words = []
    for word in lexer:
        if word and all(c in ";&|\n" for c in word):
            if words:
                yield words
                words = []
        else:
            words.append(word)
    if words:
        yield words


def operands(args, takes_value):
    args = iter(args)
    for arg in args:
        if arg == "--":
            yield from args
            break
        if arg in takes_value:
            next(args, None)
        elif arg and not arg.startswith("-"):
            yield arg


def read_paths(tool, args):
    if tool in ("rg", "grep"):
        files = list(operands(args, {"-A", "-B", "-C", "-m", "-g", "-t", "--glob", "--type"}))
        if "-e" not in args and "--regexp" not in args:
            files = files[1:]
        return files if len(files) == 1 and files[0] not in (".", "..") and not files[0].endswith("/") else []
    if tool == "sed" and "-n" in args:
        return script_targets(args)
    if tool in ("cat", "nl", "head", "tail", "less", "bat"):
        return list(operands(args, {"-n", "-c", "--lines", "--bytes", "--line-range",
                                    "-b", "-w", "-s"} if tool != "cat" else set()))
    return []


def script_targets(args):
    # A positional expression precedes the files unless supplied by option.
    options = {"-e", "-f", "-pe", "-ne", "-pie", "-ipe"}
    files = list(operands(args, options))
    return files if options.intersection(args) else files[1:]


def writes(tool, args):
    if tool == "tee":
        return list(operands(args, set()))
    if tool in ("sed", "perl") and any(re.match(r"^-[a-zA-Z]*i", a) for a in args):
        return script_targets(args)
    return None


def top(counts, key):
    result = []
    for value, n in counts.most_common(5):
        masked = SECRET.sub("[REDACTED]", value)
        result.append({key: masked[:160] if key == "command" else masked, "n": n})
    return result


def scan(paths):
    reads, repeated, tests = Counter(), Counter(), Counter()
    seen = set()
    edited = False
    polls = exploration = 0

    def edit(files):
        nonlocal edited
        edited = True
        seen.clear()
        for path in files:
            if isinstance(path, str) and path:
                reads.pop(os.path.normpath(path), None)

    for event in iter_events(paths):
        item = event.get("item")
        if event.get("type") != "item.completed" or not isinstance(item, dict):
            continue
        if item.get("type") == "file_change":
            changes = item.get("changes")
            if isinstance(changes, list):
                edit(c.get("path") for c in changes if isinstance(c, dict))
            continue
        raw = item.get("command")
        if item.get("type") != "command_execution" or not isinstance(raw, str):
            continue
        command = unwrap(raw).strip()
        if re.search(r"(?:^|[;&|])\s*apply_patch\b", command):
            edit(PATCH.findall(command))
            continue
        if POLL.search(command) or any(float(n) >= 5 for n in SLEEP.findall(command)):
            polls += 1
        try:
            parts = list(segments(command))
        except ValueError:
            continue
        normalized = " ".join(command.split())
        counted_test = False
        for part in parts:
            words = []
            redirects = []
            tokens = iter(part)
            for token in tokens:
                if token in (">", ">>"):
                    target = next(tokens, "")
                    if target and target != "/dev/null":
                        redirects.append(target)
                else:
                    words.append(token)
            if words:
                tool, args = os.path.basename(words[0]), words[1:]
                files = read_paths(tool, args)
                if files and not edited:
                    exploration += 1
                for path in files:
                    path = os.path.normpath(path)
                    reads[path] += 1
                    if reads[path] > 2:
                        repeated[path] += 1
                targets = writes(tool, args)
                if targets is not None:
                    edit(targets)
                elif not counted_test and TEST.search(" ".join(words)):
                    if normalized in seen:
                        tests[normalized] += 1
                    seen.add(normalized)
                    counted_test = True
            if redirects:
                edit(redirects)
    return {
        "repeat_reads": sum(repeated.values()), "repeat_reads_top": top(repeated, "path"),
        "repeat_tests": sum(tests.values()), "repeat_tests_top": top(tests, "command"),
        "polls": polls, "reads_before_first_edit": exploration,
    }


def reason(waste):
    kinds = [
        ("repeated tests", waste["repeat_tests"]),
        ("repeated reads", waste["repeat_reads"]),
        ("polling", waste["polls"]),
        ("long exploration", waste["reads_before_first_edit"] > 40),
    ]
    return ", ".join(name for name, present in kinds if present) or "no waste found: scope or rounds"
