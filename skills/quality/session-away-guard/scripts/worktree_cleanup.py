"""Is an "ask" command only the cleanup of git worktrees or of temp outputs?

Owner 2026-11-29 「改成不跳確認」: on the night of 11-28, most of 15 asks came from a
session that cleaned its own worktrees (`git worktree remove --force`,
`git checkout -- .` or `git reset --hard` in a merge worktree, `rm -rf` of a lane),
and each ask waited 20 min to 11 h.

Owner 2026-12-07 「好，照這三點改」: on 12-05 at 10:14 the ChimesERP dispatcher session
asked about `rm -rf $O` (O=~/.local/state/chimeserp-qa/qa24/scan-2001r2, its own scan
output) and waited 38.5 h. A delete of temp outputs does not ask either.

Usage: AWAY_PAYLOAD=<hook payload JSON> python3 worktree_cleanup.py <guard hook>
Exit 0 and print the folder names when the command is only a cleanup.
Exit 1 and print the reason in all other cases, so that the check asks as before.

The answer is yes only when all of these are true:
  - The gstack check asks about at least one part (segment) of the command.
  - Each segment that it asks about removes or resets a folder inside a worktree:
    <repo>/.worktrees/<name> or <repo>/.claude/worktrees/<name>. Known forms:
    git worktree remove; git checkout, restore, reset, clean, switch or stash run
    in a worktree; rm of paths in a worktree.
    Or it is an rm of paths inside a temp-output folder (temp_root): a folder two
    levels below ~/.local/state (not ~/.local/state/sk, which holds rivendell's logs
    and run records), a folder in /tmp, or a folder in this session's own
    /private/tmp/claude-<uid>/<project>/<session>/ folder (the scratchpad).
  - Each path in those segments is known: a literal, a variable set in the command,
    or a `for` loop over literal values. A path that comes from $(...) or `read`
    is unknown, and the check asks. `sk worktree rm` checks such paths when it runs.
  - No other process has its working folder in that worktree (an executor or a
    dev server that still runs there). Temp-output folders are not checked.
Backticks, process substitution, eval, sudo, sh -c and a heredoc that goes to an
interpreter make the whole command unknown.
"""
from __future__ import annotations

import itertools
import json
import os
import re
import shlex
import subprocess
import sys

UNSAFE = re.compile(r"<\(|>\(|\beval\b|\bsudo\b|\b(?:ba|z)?sh\s+-c\b|\bfind\b[^;&|]*-(?:exec|delete)\b")
HEREDOC = re.compile(r"<<(-?)\s*(['\"]?)([A-Za-z_][A-Za-z0-9_]*)\2")
INTERPRETERS = {"bash", "sh", "zsh", "python", "python3", "node", "ruby", "perl", "osascript",
                "psql", "mysql", "sqlite3", "bun", "deno", "php"}
SHELLS = {"bash", "sh", "zsh"}
FD_REDIRECT = re.compile(r"\d*>&\d+|&>>?")
SEPARATORS = {";", "&&", "||", "|", "&", "|&", ";;", "(", ")"}
LEADING = {"do", "then", "else", "elif", "!", "{", "}", "time", "command", "builtin", "if", "while", "until"}
SKIP = {"fi", "done", "esac"}
# Words the gstack check never needs to see: they cannot delete or reset anything.
HARMLESS = {"echo", "printf", "true", "false", ":", "ls", "cat", "head", "tail", "wc", "grep", "egrep",
            "cut", "tr", "date", "test", "[", "[[", "basename", "dirname", "pwd", "sleep", "export",
            "set", "local", "read", "wait", "jq", "column"}
GIT_READ = {"log", "status", "diff", "show", "rev-parse", "fetch", "merge-base", "describe",
            "ls-files", "rev-list", "cat-file", "for-each-ref", "symbolic-ref"}
GIT_IN_WORKTREE = {"checkout", "restore", "reset", "clean", "switch", "stash"}
ASSIGN = re.compile(r"^([A-Za-z_][A-Za-z0-9_]*)=(.*)$", re.S)
VAR = re.compile(r"\$\{([A-Za-z_][A-Za-z0-9_]*)\}|\$([A-Za-z_][A-Za-z0-9_]*)")
MAX_CHECKS = 80
MAX_BINDINGS = 64
# ~/.local/state/<name> folders that are not temp outputs: rivendell's logs and run records.
STATE_KEEP = {"sk"}


class Unknown(Exception):
    """A part of the command that this script cannot read."""


def worktree_root(path: str) -> str | None:
    """The <repo>/.worktrees/<name> or <repo>/.claude/worktrees/<name> folder that holds path."""
    parts = path.split(os.sep)
    for i, part in enumerate(parts[:-1]):
        name = parts[i + 1]
        if not name or any(c in name for c in "*?["):
            continue
        if part == ".worktrees" or (part == "worktrees" and i > 0 and parts[i - 1] == ".claude"):
            return os.sep.join(parts[: i + 2])
    return None


def temp_root(path: str, session_id: str = "") -> str | None:
    """The temp-output folder that holds path, or None. See the module docstring."""
    parts = os.path.normpath(path).split(os.sep)
    state = os.path.join(os.path.expanduser("~"), ".local", "state").split(os.sep)
    if parts[: len(state)] == state:
        rest = parts[len(state):]
        if len(rest) >= 2 and rest[0] not in STATE_KEEP:
            return os.sep.join(state + rest[:2])
        return None
    for tmp in (["", "private", "tmp"], ["", "tmp"]):
        if parts[: len(tmp)] != tmp:
            continue
        rest = parts[len(tmp):]
        if not rest or not rest[0]:
            return None
        if rest[0].startswith("claude-"):  # claude-<uid>/<project>/<session>/<name>
            if len(rest) >= 4 and session_id and rest[2] == session_id:
                return os.sep.join(tmp + rest[:4])
            return None
        return os.sep.join(tmp + rest[:1])
    return None


def strip_heredocs(command: str, strict: bool = True) -> str:
    """The command without heredoc bodies. A body that goes to an interpreter is unknown
    when strict. When not strict, a body that goes to a shell stays in, as commands."""
    lines, out, i = command.split("\n"), [], 0
    while i < len(lines):
        line = lines[i]
        marks = list(HEREDOC.finditer(line))
        out.append(HEREDOC.sub(" ", line))
        i += 1
        for m in marks:
            before = re.split(r"&&|\|\||[;|&(]", line[: m.start()])[-1].split()
            word = os.path.basename(next((w for w in before if not ASSIGN.match(w)), ""))
            if strict and word in INTERPRETERS:
                raise Unknown(f"a heredoc goes to {word}")
            start = i
            while i < len(lines) and (lines[i].lstrip("\t") if m.group(1) else lines[i]) != m.group(3):
                i += 1
            if i >= len(lines):
                raise Unknown(f"heredoc {m.group(3)} has no end")
            if word in SHELLS:
                out.extend(lines[start:i])
            i += 1
    return "\n".join(out)


def backtick_outside_single_quotes(text: str) -> bool:
    """A backtick runs a command, also inside double quotes. Only single quotes keep it literal."""
    quote, escaped = "", False
    for c in text:
        if escaped:
            escaped = False
        elif quote == "'":
            quote = "" if c == "'" else quote
        elif c == "\\":
            escaped = True
        elif c == "`":
            return True
        elif c == '"':
            quote = "" if quote == '"' else '"'
        elif c == "'" and not quote:
            quote = "'"
    return False


def pull_substitutions(text: str) -> tuple[str, list[str]]:
    """Replace each $(...) with $__SUBST__ and $((...)) with $__ARITH__; return the $(...) bodies."""
    out, bodies, i = [], [], 0
    while i < len(text):
        if text.startswith("$(", i):
            arith = text.startswith("$((", i)
            depth, j = 1, i + 2
            while j < len(text) and depth:
                depth += {"(": 1, ")": -1}.get(text[j], 0)
                j += 1
            if depth:
                raise Unknown("$( has no end")
            if not arith:
                bodies.append(text[i + 2: j - 1])
            out.append("$__ARITH__" if arith else "$__SUBST__")
            i = j
        else:
            out.append(text[i])
            i += 1
    return "".join(out), bodies


def segments(text: str) -> list[list[str]]:
    text = FD_REDIRECT.sub(" ", text).replace("\n", " ; ")
    lex = shlex.shlex(text, posix=True, punctuation_chars=";&|()")
    lex.whitespace_split = True
    try:
        tokens = list(lex)
    except ValueError as exc:
        raise Unknown(f"cannot split the command: {exc}") from exc
    out, cur, skip_next = [], [], False
    for tok in tokens:
        if tok in SEPARATORS:
            if cur:
                out.append(cur)
            cur = []
        elif skip_next:
            skip_next = False
        elif re.fullmatch(r"\d*>>?|<", tok):
            skip_next = True  # the file name after a redirect
        elif re.match(r"\d*>>?|<", tok):
            continue
        else:
            cur.append(tok)
    if cur:
        out.append(cur)
    return out


class Reader:
    def __init__(self, cwd: str) -> None:
        self.cwd: str | None = cwd
        self.vars: dict[str, list[str]] = {"HOME": [os.path.expanduser("~")]}

    def copy(self) -> "Reader":
        r = Reader(self.cwd or "/")
        r.cwd, r.vars = self.cwd, dict(self.vars)
        return r

    def names(self, words: list[str]) -> set[str]:
        return {m.group(1) or m.group(2) for w in words for m in VAR.finditer(w)} - {"PWD"}

    def bindings(self, words: list[str]) -> list[dict[str, str]]:
        names = sorted(self.names(words))
        missing = [n for n in names if n not in self.vars]
        if missing:
            raise Unknown(f"${missing[0]} is not known")
        combos = list(itertools.islice(itertools.product(*(self.vars[n] for n in names)), MAX_BINDINGS + 1))
        if len(combos) > MAX_BINDINGS:
            raise Unknown("too many values")
        return [dict(zip(names, c)) for c in combos]

    def expand(self, tok: str, binding: dict[str, str]) -> str:
        def sub(m: re.Match) -> str:
            name = m.group(1) or m.group(2)
            if name == "PWD":
                if not self.cwd:
                    raise Unknown("the working folder is not known after cd")
                return self.cwd
            return binding[name]
        tok = VAR.sub(sub, tok)
        if "$" in tok:
            raise Unknown(f"cannot read {tok!r}")
        if tok == "~" or tok.startswith("~/"):
            tok = self.vars["HOME"][0] + tok[1:]
        return tok

    def values(self, tok: str) -> list[str]:
        return [self.expand(tok, b) for b in self.bindings([tok])]

    def absolute(self, path: str, base: str | None) -> str:
        if not os.path.isabs(path):
            if base is None:
                raise Unknown("the working folder is not known after cd")
            path = os.path.join(base, path)
        return os.path.normpath(path)

    def assign(self, name: str, value: str) -> None:
        try:
            self.vars[name] = list(dict.fromkeys(self.values(value)))
        except Unknown:
            self.vars.pop(name, None)  # a later use of it is unknown


def rm_targets(words: list[str], reader: Reader) -> list[str]:
    args, opts_done = [], False
    for w in words[1:]:
        if not opts_done and w == "--":
            opts_done = True
        elif not opts_done and w.startswith("-"):
            continue
        else:
            args.append(w)
    if not args:
        raise Unknown("rm with no path")
    out = []
    for a in args:
        path = reader.absolute(a, reader.cwd)
        glob = re.search(r"[*?\[]", path)
        if glob:
            path = os.path.dirname(path[: glob.start()] + "x")
        elif a.endswith("/"):
            path = os.path.realpath(path)
        else:
            path = os.path.join(os.path.realpath(os.path.dirname(path)), os.path.basename(path))
        out.append(path)
    return out


def git_targets(words: list[str], reader: Reader) -> list[str]:
    i, base = 1, reader.cwd
    while i < len(words) and words[i].startswith("-"):
        w = words[i]
        if w == "-C" and i + 1 < len(words):
            base = reader.absolute(words[i + 1], base)
            i += 2
        elif w == "-c" and i + 1 < len(words):
            i += 2
        elif w.startswith(("--git-dir", "--work-tree", "--namespace")):
            raise Unknown(f"git {w}")
        else:
            i += 1
    if i >= len(words):
        raise Unknown("git with no subcommand")
    sub, rest = words[i], words[i + 1:]
    if sub == "worktree" and rest[:1] == ["remove"]:
        paths = [w for w in rest[1:] if not w.startswith("-")]
        if len(paths) != 1:
            raise Unknown("git worktree remove needs one path")
        return [os.path.realpath(reader.absolute(paths[0], base))]
    if sub in GIT_IN_WORKTREE:
        if base is None:
            raise Unknown("the working folder is not known after cd")
        return [os.path.realpath(base)]
    raise Unknown(f"git {sub} is not a worktree cleanup")


def harmless(words: list[str]) -> bool:
    if os.path.basename(words[0]) in HARMLESS:
        return True
    if words[0] == "git":
        rest = [w for w in words[1:] if not w.startswith("-")]
        sub = rest[1] if len(words) > 2 and words[1] == "-C" and len(rest) > 1 else (rest[0] if rest else "")
        if sub in GIT_READ or (sub == "worktree" and "remove" not in words) or \
                (sub == "branch" and "--show-current" in words):
            return True
    return False


class Analysis:
    def __init__(self, guard: str, cwd: str, asks, session_id: str = "") -> None:
        self.guard, self.cwd, self.asks, self.session = guard, cwd, asks, session_id
        self.roots: list[str] = []
        self.temps: list[str] = []
        self.checks = 0

    def check(self, words: list[str]) -> bool:
        self.checks += 1
        if self.checks > MAX_CHECKS:
            raise Unknown("too many parts to check")
        return self.asks(self.guard, shlex.join(words), self.cwd)

    def run(self, text: str, reader: Reader) -> None:
        text, bodies = pull_substitutions(text)
        for body in bodies:
            self.run(body, reader.copy())
        loops: list[str] = []
        for seg in segments(text):
            while seg and seg[0] in LEADING:
                seg = seg[1:]
            if not seg or seg[0] in SKIP:
                if seg and seg[0] == "done" and loops:
                    reader.vars.pop(loops.pop(), None)
                continue
            if seg[0] == "for" and len(seg) >= 3 and seg[2] == "in":
                values: list[str] = []
                try:
                    for v in seg[3:]:
                        values += reader.values(v)
                    reader.vars[seg[1]] = values
                except Unknown:
                    reader.vars.pop(seg[1], None)
                loops.append(seg[1])
                continue
            if seg[0] in ("case", "select"):
                raise Unknown(f"{seg[0]} is not read")
            if all(ASSIGN.match(t) for t in seg):
                for t in seg:
                    reader.assign(*ASSIGN.match(t).groups())
                continue
            while seg and ASSIGN.match(seg[0]):
                seg = seg[1:]
            if not seg:
                continue
            if seg[0] in ("cd", "pushd", "popd"):
                self.change_folder(seg, reader)
                continue
            if seg[0] == "read":
                for name in seg[1:]:
                    reader.vars.pop(name, None)
                continue
            self.segment(seg, reader)

    def change_folder(self, seg: list[str], reader: Reader) -> None:
        if seg[0] == "popd" or len(seg) < 2:
            reader.cwd = reader.vars["HOME"][0] if seg[0] == "cd" and len(seg) < 2 else None
            return
        try:
            folders = {reader.absolute(v, reader.cwd) for v in reader.values(seg[1])}
            reader.cwd = folders.pop() if len(folders) == 1 else None
        except Unknown:
            reader.cwd = None

    def segment(self, seg: list[str], reader: Reader) -> None:
        """An unknown word matters only in a segment that the check asks about."""
        if harmless(seg):
            return
        try:
            bindings = reader.bindings(seg)
            expanded = [[reader.expand(w, b) for w in seg] for b in bindings]
        except Unknown:
            if self.check(seg):
                raise
            return
        for words in expanded:
            if not self.check(words):
                continue
            if words[0] == "rm":
                targets = rm_targets(words, reader)
            elif words[0] == "git":
                targets = git_targets(words, reader)
            else:
                raise Unknown(f"{words[0]} is not a worktree cleanup")
            for t in targets:
                root = worktree_root(t)
                if root:
                    self.roots.append(root)
                    continue
                temp = temp_root(t, self.session) if words[0] == "rm" else None
                if not temp:
                    raise Unknown(f"{t} is not inside a worktree or temp-output folder")
                self.temps.append(temp)


def gstack_reason(guard: str, command: str, cwd: str) -> str:
    """The reason of gstack's ask for the command, or "" when it does not ask."""
    payload = json.dumps({"tool_name": "Bash", "tool_input": {"command": command}, "cwd": cwd})
    env = {k: v for k, v in os.environ.items() if k != "GSTACK_SESSION_KIND"}
    env.update(GSTACK_DESTRUCTIVE_GUARD="on", CLAUDE_CODE_ENTRYPOINT="cli")
    out = subprocess.run([guard], input=payload, capture_output=True, text=True, env=env, timeout=10).stdout
    if '"permissionDecision":"ask"' not in out:
        return ""
    try:
        return str(json.loads(out)["hookSpecificOutput"].get("permissionDecisionReason") or "ask")
    except (ValueError, KeyError, TypeError, AttributeError):
        return "ask"


def gstack_asks(guard: str, command: str, cwd: str) -> bool:
    return bool(gstack_reason(guard, command, cwd))


def busy_folders() -> list[str]:
    """Working folders of the other processes (not this hook and the processes above it)."""
    table = subprocess.run(["ps", "-axo", "pid=,ppid="], capture_output=True, text=True, timeout=10).stdout
    parent = {int(a): int(b) for a, b in (line.split() for line in table.splitlines() if line.strip())}
    mine, pid = set(), os.getpid()
    while pid > 1 and pid not in mine:
        mine.add(pid)
        pid = parent.get(pid, 1)
    proc = subprocess.Popen(["lsof", "-nP", "-d", "cwd", "-Fpn"], stdout=subprocess.PIPE,
                            stderr=subprocess.DEVNULL, text=True)
    mine.add(proc.pid)
    out, _ = proc.communicate(timeout=20)
    folders, current = [], 0
    for line in out.splitlines():
        if line.startswith("p"):
            current = int(line[1:])
        elif line.startswith("n") and current not in mine:
            folders.append(os.path.realpath(line[1:]))
    return folders


def in_use(roots: list[str], folders: list[str]) -> str | None:
    for root in roots:
        real = os.path.realpath(root)
        for folder in folders:
            if folder == real or folder.startswith(real + os.sep):
                return root
    return None


def cleanup_roots(payload: dict, guard: str, asks=gstack_asks, busy=busy_folders) -> list[str]:
    """The worktree and temp-output folders that the command cleans. Unknown when it does more."""
    if payload.get("tool_name") not in ("Bash", "PowerShell"):
        raise Unknown("not a shell command")
    command = str((payload.get("tool_input") or {}).get("command", ""))
    cwd = str(payload.get("cwd") or "")
    if not os.path.isabs(cwd):
        raise Unknown("no working folder in the payload")
    text = strip_heredocs(command)
    if UNSAFE.search(text) or backtick_outside_single_quotes(text):
        raise Unknown("backticks, process substitution, eval, sudo, sh -c or find -exec")
    analysis = Analysis(guard, cwd, asks, str(payload.get("session_id") or ""))
    analysis.run(text, Reader(os.path.normpath(cwd)))
    if not analysis.roots and not analysis.temps:
        raise Unknown("the check asks about the whole command, not about one part")
    roots = sorted(set(analysis.roots))
    if roots:
        busy_root = in_use(roots, busy())
        if busy_root:
            raise Unknown(f"another process works in {busy_root}")
    return roots + sorted(set(analysis.temps) - set(roots))


def main(argv: list[str]) -> int:
    try:
        payload = json.loads(os.environ.get("AWAY_PAYLOAD") or "{}")
        roots = cleanup_roots(payload, argv[1])
    except Unknown as exc:
        print(f"no: {exc}")
        return 1
    except Exception as exc:  # noqa: BLE001 - any failure means "ask as before"
        print(f"no: {type(exc).__name__}: {exc}")
        return 1
    home, session = os.path.expanduser("~"), str(payload.get("session_id") or "")
    names = []
    for r in roots:
        if not temp_root(r, session):
            names.append(os.path.basename(r))
        else:
            names.append("~" + r[len(home):] if r.startswith(home + os.sep) else r)
    print(" ".join(re.sub(r"[^A-Za-z0-9._/~-]", "_", n) for n in names))
    return 0


if __name__ == "__main__":
    sys.exit(main(sys.argv))
