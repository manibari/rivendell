"""Claude Code hook. Keep compatible with system Python 3.9."""
import json
import os
from pathlib import Path
import re
import sys
import time

EVENTS = {
    "SessionStart": "idle", "UserPromptSubmit": "working",
    "PreToolUse": "working", "PostToolUse": "working",
    "PermissionRequest": "asking", "Notification": "asking",
    "Stop": "idle", "SessionEnd": "ended",
}
LIMIT = 65536
GIT_FLAGS = {
    "--oneline", "--stat", "--shortstat", "--name-only", "--name-status",
    "--no-patch", "--no-color", "--decorate", "--no-decorate", "--graph",
    "--all", "--reverse", "--first-parent", "--no-merges", "-p", "-s",
    "--no-ext-diff", "--no-textconv",
}
NUMBER = r"[1-9][0-9]{0,18}"


def state_dir():
    return Path.home() / ".local/state/sk/console/talks"


def atomic_json(path, value):
    path.parent.mkdir(mode=0o700, parents=True, exist_ok=True)
    tmp = path.with_name(os.urandom(16).hex() + ".tmp")
    fd = os.open(tmp, os.O_WRONLY | os.O_CREAT | os.O_EXCL, 0o600)
    try:
        with os.fdopen(fd, "wb") as stream:
            stream.write(json.dumps(value).encode())
        os.replace(tmp, path)
    finally:
        tmp.unlink(missing_ok=True)


def record(event, asking):
    session = os.environ["DRAFTER_SESSION_ID"]
    name = event["hook_event_name"]
    state = "asking" if asking else EVENTS[name]
    if name == "Notification" and event.get("notification_type") == "idle_prompt":
        state = "idle"
    atomic_json(state_dir() / (session + ".json"),
                dict(state=state, event=name, time=time.time()))


def public(relative):
    for part in relative.parts:
        name = part.casefold()
        if (name in (".git", ".netrc", "..") or name.startswith((".env", "id_", "credentials"))
                or name.endswith((".pem", ".key"))):
            return False
    return True


UNCLEAR = "看不懂的寫法"
OUTSIDE = "檔案在專案外面"
PRIVATE = "可能是機密檔案"


class Ask(Exception):
    pass


def unknown(kind, name):
    label = re.sub(r"[^A-Za-z0-9_.-]", "", name)[:30]
    raise Ask(f"不在清單裡的{kind}：{label}" if label else UNCLEAR)


def checked(root, cwd, value):
    if not isinstance(value, str) or not value or value.startswith("~"):
        raise Ask(UNCLEAR)
    path = cwd / value
    try:
        relative = path.relative_to(root)
        if ".." in relative.parts:
            raise Ask(OUTSIDE)
        if not public(relative):
            raise Ask(PRIVATE)
        target = path.resolve(strict=True)
        resolved = target.relative_to(root)
    except ValueError:
        raise Ask(OUTSIDE) from None
    if not public(resolved):
        raise Ask(PRIVATE)
    return target


WORD = re.compile(
    r"""(?:(?:--[a-z-]+=)?(?:'[^']*'|"[^"$`\\!]*")|[A-Za-z0-9_./-][A-Za-z0-9_./=,:-]*)"""
)
COUNT = r"[1-9][0-9]{0,2}"
REV = r"(?:HEAD|main|[0-9a-fA-F]{7,40})"


def parse(command):
    if not command or any(ord(c) < 32 or ord(c) == 127 for c in command):
        raise Ask(UNCLEAR)
    words, quoted, tail = [], set(), []
    current = words
    pos = 0
    while pos < len(command):
        char = command[pos]
        if char == " ":
            pos += 1
            continue
        if char in ";&":
            raise Ask("一次有好幾個指令")
        if char == "|":
            if current is tail:
                raise Ask("一次有好幾個指令")
            current = tail
            pos += 1
            continue
        match = WORD.match(command, pos)
        if not match:
            raise Ask(UNCLEAR)
        word = match[0]
        pos = match.end()
        if pos < len(command) and command[pos] not in " |;&":
            raise Ask(UNCLEAR)
        if word[-1] in "'\"":
            start = word.index(word[-1])
            if current is words:
                quoted.add(len(current))
            word = word[:start] + word[start + 1:-1]
        elif "," in word and not (words[-1:] == ["--json"] or word.startswith("--json=")):
            raise Ask(UNCLEAR)
        elif ":" in word and words[:2] != ["git", "show"]:
            raise Ask(UNCLEAR)
        current.append(word)
    if current is tail and not (
            (len(tail) == 2 and tail[0] == "head" and re.fullmatch("-" + COUNT, tail[1]))
            or (len(tail) == 3 and tail[:2] == ["head", "-n"] and re.fullmatch(COUNT, tail[2]))):
        raise Ask(UNCLEAR)
    if not words:
        raise Ask(UNCLEAR)
    return words, quoted, tail


def issue(args, repo):
    seen = set()
    verb = None
    items = iter(args)
    for word in items:
        if verb is None and word in ("view", "list"):
            verb = word
            if verb == "view" and not re.fullmatch(NUMBER, next(items, "")):
                return False
            continue
        key, sep, value = word.partition("=")
        if key == "-R":
            key = "--repo"
        if key in seen:
            return False
        seen.add(key)
        if key == "--repo":
            if (value if sep else next(items, "")) != repo:
                return False
        elif verb == "view" and word == "--comments":
            continue
        elif verb and (key == "--json" or verb == "list"):
            if not sep:
                value = next(items, "")
            rules = {"--json": r"[A-Za-z]+(?:,[A-Za-z]+)*", "--state": "open|closed|all",
                     "--limit": COUNT, "--label": r"[^-].*", "--search": r"[^-].*"}
            if key not in rules or not re.fullmatch(rules[key], value):
                return False
        else:
            return False
    return verb is not None


def paths_ok(paths):
    for path in paths:
        if not path or ":" in path or "\\" in path:
            return False
        if path.startswith(("/", "~")) or ".." in path:
            raise Ask(OUTSIDE)
        if not public(Path(path)):
            raise Ask(PRIVATE)
    return True


def grep(args):
    items = iter(args)
    for word in items:
        if word in ("--heading", "--break", "--count", "--files-with-matches", "--name-only"):
            continue
        if word in ("-A", "-B", "-C"):
            if not re.fullmatch(r"[0-9]{1,2}", next(items, "")):
                return False
        elif re.fullmatch(r"-[niwlcIEF]+", word):
            continue
        elif re.fullmatch(r"-[niwlcIEF]*e", word):
            return bool(next(items, "")) and next(items, None) is None
        else:
            return bool(word) and not word.startswith("-") and next(items, None) is None
    return False


def history(verb, args, quoted):
    items = iter(enumerate(args, 2))
    for index, word in items:
        if word in GIT_FLAGS or re.fullmatch(
                r"(?:-n?|-{2}max-count=)[1-9][0-9]{0,5}|HEAD~[0-9]{0,4}|" + REV, word):
            continue
        if word == "-n":
            if not re.fullmatch(NUMBER, next(items, (0, ""))[1]):
                return False
            continue
        if verb == "show":
            rev, sep, path = word.partition(":")
            if not sep or not re.fullmatch(REV, rev) or not paths_ok([path]):
                return False
            continue
        key, sep, value = word.partition("=")
        if key == "--format" and sep and re.fullmatch(r"[A-Za-z0-9% :,-]+", value):
            continue
        if not sep:
            index, value = next(items, (0, ""))
        if key in ("--since", "--until"):
            if not re.fullmatch(r"[0-9]{4}-[0-9]{2}-[0-9]{2}", value):
                return False
        elif key not in ("--author", "--grep") or index not in quoted or not value:
            return False
    return True


def command_ok(command, repo):
    words, quoted, _ = parse(command)
    if words[:2] == ["gh", "issue"]:
        return issue(words[2:], repo)
    verbs = ("log", "show", "ls-files", "grep", "status", "branch")
    if words[0] != "git" or len(words) < 2 or words[1] not in verbs:
        unknown("指令", words[0])
    if words in (["git", "status", "--short"], ["git", "branch", "--show-current"]):
        return True
    verb, args = words[1], words[2:]
    if verb == "ls-files" and "--" not in args:
        return not any(arg.startswith("-") for arg in args) and paths_ok(args)
    if "--" in args:
        cut = args.index("--")
        if not paths_ok(args[cut + 1:]):
            return False
        args = args[:cut]
    if verb == "ls-files":
        return not args
    if verb == "grep":
        return grep(args)
    return verb in ("log", "show") and history(verb, args, quoted)


def allowed(event):
    root = Path(os.environ["DRAFTER_FOLDER"]).resolve(strict=True)
    repo = os.environ["DRAFTER_REPO"]
    if not root.is_dir() or not re.fullmatch(r"[A-Za-z0-9-]+/[A-Za-z0-9_.-]+", repo):
        return False
    cwd = checked(root, root, event["cwd"])
    tool, data = event["tool_name"], event["tool_input"]
    if not isinstance(data, dict) or not cwd.is_dir() or not Path(event["cwd"]).is_absolute():
        return False
    if tool == "Bash":
        return (cwd == root and isinstance(data.get("description", ""), str)
                and type(data.get("timeout", 0)) is int and data.keys() <= {"command", "description", "timeout",
                                                 "run_in_background", "dangerouslyDisableSandbox"}
                and data.get("dangerouslyDisableSandbox", False) is False
                and data.get("run_in_background", False) is False
                and command_ok(data["command"], repo))
    if tool == "Read":
        return (data.keys() <= {"file_path", "offset", "limit", "pages"}
                and all(type(data.get(k, 0)) is int for k in ("offset", "limit"))
                and isinstance(data.get("pages", ""), str)
                and checked(root, cwd, data["file_path"]).is_file())
    unknown("工具", tool)


def answer(allow=False, reason=UNCLEAR):
    output = dict(hookEventName="PreToolUse", permissionDecision="allow" if allow else "ask")
    if not allow:
        output["permissionDecisionReason"] = reason
    return {"hookSpecificOutput": output}


def unique(pairs):
    result = dict(pairs)
    if len(result) != len(pairs):
        raise ValueError
    return result


def invalid(value):
    raise ValueError


def handle(raw):
    try:
        if len(raw) > LIMIT:
            return answer()
        event = json.loads(raw, object_pairs_hook=unique, parse_constant=invalid)
        name = event["hook_event_name"]
        if (name not in EVENTS or event["session_id"] != os.environ["DRAFTER_SESSION_ID"]
                or not re.fullmatch(r"[a-f0-9]{8}(?:-[a-f0-9]{4}){3}-[a-f0-9]{12}", event["session_id"])):
            return answer()
        result = {}
        if name == "PreToolUse":
            try:
                result = answer(allowed(event))
            except Ask as exc:
                result = answer(False, str(exc))
            except BaseException:
                result = answer()
        try:
            record(event, result.get("hookSpecificOutput", {}).get("permissionDecision") == "ask")
        except BaseException:
            if result and result["hookSpecificOutput"]["permissionDecision"] == "ask":
                return answer()
        return result
    except BaseException:
        return answer()


if __name__ == "__main__":
    try:
        print(json.dumps(handle(sys.stdin.buffer.read(LIMIT + 1))))
    except BaseException:
        print(json.dumps(answer()))
