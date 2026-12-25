#!/usr/bin/env python3
"""Check direct pushes and gated GitHub commands locally."""

from datetime import datetime
import json
import os
from pathlib import Path
import re
import shlex
import subprocess
import sys


def log(message):
    try:
        directory = Path(os.environ.get("SK_STATE_DIR", "~/.local/state/sk")).expanduser()
        directory.mkdir(parents=True, exist_ok=True)
        with (directory / "pr-rule.log").open("a", encoding="utf-8") as stream:
            print(" ".join(message.splitlines()), file=stream)
    except OSError:
        pass


def mask(command):
    command = re.sub(r"(?i)(https?://)[^/\s]+@", r"\1***@", command)
    return re.sub(r"(?i)(?:ghp_|sk-|bearer\s+)[^\s'\";&|]+", "***", command)


HEREDOC = re.compile(r"<<-?[ \t]*(?:'([^'\n]+)'|\"([^\"\n]+)\"|([^\s'\"<>|;&()]+))[^\n]*\n.*?^\t*(?:\1|\2|\3)[ \t]*$",
                     re.S | re.M)


def segments(command):
    # The body of a here-document is data, not a command.
    command = HEREDOC.sub(lambda match: match[0].split("\n", 1)[0], command)
    lexer = shlex.shlex(command.replace("\\\n", ""), posix=True, punctuation_chars=";&|()\n")
    lexer.whitespace = " \t\r"
    lexer.whitespace_split = True
    lexer.commenters = ""
    words = []
    comment = False
    try:
        for token in lexer:
            if comment or token.startswith("#"):
                comment = "\n" not in token
                if comment:
                    continue
            if re.fullmatch(r"[;&|()\n]+", token):
                if words:
                    yield words
                words = []
                # A subshell has its own directory: tell the caller where it starts and ends.
                yield from ([char] for char in token if char in "()")
            else:
                words.append(token)
    except ValueError:
        # Preserve visible destinations when quoting is incomplete.
        raw = command.replace('"', '').replace("'", "")
        yield from (part.split() for part in re.split(r"[;&|()\n]", raw))
        return
    if words:
        yield words


ALL_ACTIONS = ("merge", "close", "approve")
RIVENDELL = "manibari/rivendell"


class GateRequired(Exception):
    pass


def load_gate_repos():
    path = Path(__file__).with_name("gate-repos.json")
    data = json.loads(path.read_text(encoding="utf-8"))
    if isinstance(data, list):
        return {repo.lower(): set(ALL_ACTIONS) for repo in data}
    if isinstance(data, dict):
        return {repo.lower(): set(entry.get("actions", ())) for repo, entry in data.items()}
    raise ValueError("Invalid gate-repos.json")


def gate_reason(repo, action):
    target_zh = repo or "未知儲存庫"
    target_en = repo or "unknown repo"
    if action == "merge":
        command = "sk pr merge"
        return (f"{target_zh} 請透過列點審查指令 {command} / "
                f"Use {command} for itemized review in {target_en}")
    if action == "approve":
        command = "sk pr post"
        return (f"{target_zh} 請透過列點審查指令 {command} / "
                f"Use {command} for itemized review in {target_en}")
    if repo == RIVENDELL:
        command = "sk tickets accept"
        return (f"{target_zh} 請透過列點審查指令 {command} / "
                f"Use {command} for itemized review in {target_en}")
    if repo is None:
        return ("未知儲存庫請透過該儲存庫的驗收工具關閉議題 / "
                "Use the repo's acceptance tool to close issues in unknown repo")
    return (f"{repo} 請透過該儲存庫自己的驗收工具關閉議題 / "
            f"Use the repo's own acceptance tool to close the issue in {repo}")


def gh_gate(args):
    while args and args[0].startswith("-"):
        if args.pop(0) == "--hostname" and args:
            args.pop(0)
    if not args:
        return
    if args[:2] == ["pr", "merge"]:
        return "merge", None
    if args[:2] == ["pr", "review"] and any(
            flag in ("-a", "--approve") or flag.startswith("--approve=") for flag in args[2:]):
        return "approve", None
    if args[:2] == ["issue", "close"]:
        reasons = [args[idx + 1] if arg in ("--reason", "-r") and idx + 1 < len(args)
                   else arg.partition("=")[2] for idx, arg in enumerate(args)
                   if arg in ("--reason", "-r") or arg.startswith(("--reason=", "-r="))]
        if reasons != ["not planned"]:
            return "close", None
    if args[0] == "api":
        for arg in args[1:]:
            path = arg.partition("?")[0].rstrip("/")
            if re.search(r"(?:^|/)pulls/\d+/merge$", path):
                return "merge", path
            if re.search(r"(?:^|/)issues/\d+$", path) and any(
                    field == "--input" or field.startswith("--input=") or
                    re.fullmatch(r"(?:(?:-f|-F|--field|--raw-field)=?)?(?:state=closed|state_reason=completed)",
                                 field, re.I) for field in args[1:]):
                return "close", path


def origin_repo(directory):
    # Git can rewrite github.com to a local SSH alias.
    for args in (("remote", "get-url", "origin"), ("config", "--get", "remote.origin.url")):
        origin = subprocess.run(["git", *args], cwd=directory, capture_output=True, text=True)
        match = re.fullmatch(r"(?:https?://|ssh://)?(?:[^/@]+@)?github\.com(?::\d+)?[/:]([\w.-]+/[\w.-]+)/?",
                             origin.stdout.strip(), re.I)
        if match:
            return match[1]


def parse_gh_repo_assignment(token):
    if not token.startswith("GH_REPO="):
        return False, None
    value = token.partition("=")[2]
    if re.search(r"[$`]", value):
        return False, None
    return True, value or None


def check_gh(args, directory, unknown, gh_repo=None):
    repo = None
    words = []
    while args:
        arg = args.pop(0)
        if arg in ("-R", "--repo") and args:
            repo = args.pop(0)
        elif arg.startswith("--repo="):
            repo = arg.partition("=")[2]
        elif arg.startswith("-R") and len(arg) > 2:
            repo = arg[2:].lstrip("=")
        else:
            words.append(arg)
    gate = gh_gate(words)
    if not gate:
        return
    action, path = gate
    literal = re.search(r"(?:^|/)repos/([\w.-]+/[\w.-]+)/", path or "")
    if not repo and literal:
        repo = literal[1]
    if not repo and gh_repo:
        repo = gh_repo
    gates = load_gate_repos()
    if not repo:
        if unknown:
            if any(action in actions for actions in gates.values()):
                raise GateRequired(None, action)
            return
        repo = origin_repo(directory)
        if not repo:
            return
    repo = re.sub(r"^https?://", "", repo.lower()).rstrip("/").removeprefix("github.com/").removesuffix(".git")
    if action in gates.get(repo, ()):
        raise GateRequired(repo, action)


def pushes(command, cwd, unknown=False, gh_repo=None):
    previous = cwd
    stack = []   # pushd and popd
    shells = []  # the state outside each open subshell
    exported_repo = gh_repo
    shell_repo = gh_repo
    for args in segments(command):
        # `cd <dir>` earlier in the command moves the later commands. A subshell end is
        # not tracked: the hook then checks the push in the directory of the last cd.
        if args in (["("], [")"]):
            if args == ["("]:
                shells.append((cwd, previous, list(stack), unknown, exported_repo, shell_repo))
            elif shells:
                cwd, previous, stack, unknown, exported_repo, shell_repo = shells.pop()
            continue
        if args and args[0] in ("cd", "pushd", "popd"):
            target = args[1] if len(args) > 1 else ""
            if args[0] == "popd":
                if stack:
                    cwd, previous = stack.pop(), cwd
            elif target == "-":
                cwd, previous = previous, cwd
            elif args[0] == "pushd" and not target:
                if stack:  # a bare pushd swaps the two top directories
                    stack[-1], cwd, previous = cwd, stack[-1], cwd
            elif target and target != "--" and not (cwd / Path(target).expanduser()).is_dir():
                # The directory is not there now. The cd fails and the shell stays, or
                # the same command makes the directory first (a clone). The hook cannot
                # tell, so the repo of a later push is unknown.
                unknown = True
            elif target and target != "--":
                if args[0] == "pushd":
                    stack.append(cwd)
                cwd, previous = cwd / Path(target).expanduser(), cwd
            continue
        directory = cwd
        cmd_repo = exported_repo
        assigned_repo = None
        had_gh_repo_assign = False
        had_wrapper = False
        while args:
            wrapper = Path(args[0]).name
            if args[0] in ("--", "then", "do", "if", "!"):
                args.pop(0)
            elif re.match(r"\w+=", args[0]):
                token = args.pop(0)
                is_literal, value = parse_gh_repo_assignment(token)
                if is_literal:
                    cmd_repo = value
                    if not had_wrapper:
                        had_gh_repo_assign = True
                        assigned_repo = value
            elif wrapper in ("command", "exec", "env", "sudo"):
                had_wrapper = True
                args.pop(0)
                while args and args[0].startswith("-"):
                    option = args.pop(0)
                    if option == "--":
                        break
                    if wrapper == "env":
                        if option in ("-", "-i", "--ignore-environment"):
                            cmd_repo = None
                            continue
                        if option in ("-u", "--unset") and args:
                            if args.pop(0) == "GH_REPO":
                                cmd_repo = None
                            continue
                        if option.startswith("--unset="):
                            if option.partition("=")[2] == "GH_REPO":
                                cmd_repo = None
                            continue
                        if option.startswith("-u") and len(option) > 2:
                            if option[2:] == "GH_REPO":
                                cmd_repo = None
                            continue
                    if option in ("-u", "-g", "-C", "--user", "--group", "--unset", "--chdir") and args:
                        args.pop(0)
            else:
                break
        if not args:
            if had_gh_repo_assign:
                shell_repo = assigned_repo
                if exported_repo is not None:
                    exported_repo = assigned_repo
            continue
        program = Path(args.pop(0)).name
        if program == "export":
            unexport = False
            options = True
            for word in args:
                if options and word == "--":
                    options = False
                elif options and word.startswith("-"):
                    if "n" in word[1:]:
                        unexport = True
                else:
                    options = False
                    if word == "GH_REPO":
                        exported_repo = None if unexport else shell_repo
                    elif word.startswith("GH_REPO="):
                        is_literal, value = parse_gh_repo_assignment(word)
                        if is_literal:
                            shell_repo = value
                            exported_repo = None if unexport else value
            continue
        if program == "unset":
            function_only = False
            options = True
            for word in args:
                if options and word == "--":
                    options = False
                elif options and word.startswith("-"):
                    if "f" in word[1:] and "v" not in word[1:]:
                        function_only = True
                else:
                    options = False
                    if not function_only and word == "GH_REPO":
                        exported_repo = None
                        shell_repo = None
            continue
        if program in ("bash", "sh", "zsh"):
            for i, flag in enumerate(args[:-1]):
                if flag.startswith("--") and flag != "--":
                    continue
                if not re.fullmatch(r"-[a-zA-Z]+", flag):
                    break
                if "c" in flag:
                    yield from pushes(args[i + 1], directory, unknown, cmd_repo)
                    break
        if program == "eval":
            yield from pushes(" ".join(args), directory, unknown, cmd_repo)
        if program in ("xargs", "nohup", "time", "caffeinate", "timeout"):
            # The rest of the line is the command that runs.
            rest = args[:]
            if program == "xargs":
                # xargs options can take values; find the command word.
                while rest and rest[0].startswith("-"):
                    if rest.pop(0) in ("-I", "-n", "-P", "-L", "-s", "-E", "-J") and rest:
                        rest.pop(0)
            else:
                valued = {"timeout": ("-s", "--signal", "-k", "--kill-after"),
                          "caffeinate": ("-t", "-w"), "time": ("-o", "-f", "--output", "--format")}.get(program, ())
                while rest and (rest[0].startswith("-") or re.fullmatch(r"\d+(\.\d+)?[smhd]?", rest[0])):
                    if rest.pop(0) in valued and rest:
                        rest.pop(0)
            if rest:
                yield from pushes(shlex.join(rest), directory, unknown, cmd_repo)
        if program == "gh":
            check_gh(args, directory, unknown, cmd_repo)
        if program != "git":
            continue
        has_options = bool(args and args[0].startswith("-"))
        while args and args[0].startswith("-"):
            opt = args.pop(0)
            if opt.startswith("-C"):
                path = opt[2:] or (args.pop(0) if args else "")
                directory /= Path(path).expanduser()
            elif opt in ("-c", "--git-dir", "--work-tree", "--namespace", "--config-env") and args:
                args.pop(0)
        if args and args[0] == "push":
            yield None if unknown else directory, args[1:]
        elif has_options and args[1:2] == ["push"]:
            # An unknown global option may consume the word before push.
            yield None if unknown else directory, args[2:]


def target(args, default, branch):
    refs = []
    remote = False
    bulk = False
    options = True
    words = iter(args)
    for word in words:
        if options and word == "--":
            options = False
        elif options and word.startswith("-"):
            if word in ("--delete", "--dry-run") or re.fullmatch(r"-[fquvnd]*[nd][fquvnd]*", word):
                return None
            if word in ("--all", "--branches", "--mirror"):
                bulk = True
            if word in ("-o", "--push-option", "--receive-pack", "--exec", "--repo"):
                next(words, None)
            if word.split("=")[0] == "--repo":
                remote = True
            if word == "--tags":
                refs.append("refs/tags/*")
        elif not remote:
            remote = True
        else:
            refs.append(word)

    if bulk:
        return "refs/heads/" + default
    if not refs:
        return "HEAD" if branch == default else None
    names = {default, "main", "master"}
    specs = iter(refs)
    for spec in specs:
        if spec == "tag":
            next(specs, None)
            continue
        spec = spec.lstrip("+")
        # A colon inside ${...} does not divide the source from the destination.
        spec = re.sub(r"\$\{[^}]*\}", "$X", spec)
        if re.search(r"[$`]", spec.split(":")[-1]):
            # The destination is not readable here. Deny when there are commits to send.
            # A refspec built with a command substitution that has spaces is cut into
            # words before this point, so it is denied too. Write the names literally.
            return "HEAD"
        if spec.startswith(":") and spec != ":":
            continue
        dest = spec.split(":")[-1].removeprefix("refs/heads/")
        if dest in names or (dest == "HEAD" and branch == default):
            return "HEAD"
        if spec in (":", "refs/heads/*:refs/heads/*", "*:*"):
            return "refs/heads/" + default
        if not dest.startswith("refs/tags/") and re.search(r"[\s$'\"{}]", dest):
            if any(re.search(rf"(?<![\w-]){re.escape(name)}(?![\w-])", dest) for name in names):
                return "HEAD"
    return None


def check(directory, args):
    def git(*words):
        result = subprocess.run(["git", *words], cwd=directory, capture_output=True,
                                text=True, env={**os.environ, "GIT_NO_LAZY_FETCH": "1"})
        return result.stdout.strip() if not result.returncode else ""

    if not git("remote", "get-url", "origin"):
        return None
    default = git("symbolic-ref", "refs/remotes/origin/HEAD").removeprefix("refs/remotes/origin/") or "main"
    branch = git("branch", "--show-current")
    tip = target(args, default, branch)
    if tip:
        count = int(git("rev-list", "--count", f"origin/{default}..{tip}"))
        if count:
            return Path(git("rev-parse", "--show-toplevel")).name, branch or "HEAD", count


def main():
    now = datetime.now().astimezone().isoformat()
    try:
        payload = json.load(sys.stdin)
        command = payload["tool_input"]["command"]
        for directory, args in pushes(command, Path(payload.get("cwd") or ".")):
            if directory is None:
                # No repo to read: deny a push that can reach the default branch.
                if target(args, "main", "main"):
                    reason = ("每張票走一個 PR，不直接推 main。這個指令先切到一個還不存在的資料夾，看不出推送的是哪個 repo；"
                              "請把推送單獨下成一個指令，推票的分支並執行 sk pr open。 / One PR per ticket. "
                              "This command changes to a directory that does not exist yet, so the repo of the "
                              "push is unknown. Run the push as its own command: push the ticket branch and run sk pr open.")
                    log(f"{now} unknown-repo - 0 {mask(command)[:300]}")
                    print(json.dumps({"hookSpecificOutput": {"hookEventName": "PreToolUse",
                                      "permissionDecision": "deny", "permissionDecisionReason": reason}},
                                     ensure_ascii=False))
                    return
                continue
            try:
                result = check(directory, args)
            except (ValueError, FileNotFoundError) as exc:
                log(f"error {now} {type(exc).__name__}")
                continue
            if not result:
                continue
            repo, branch, count = result
            reason = (f"每張票走一個 PR，不直接推 main。已擋下 {count} 個提交，請推送票的分支並執行 sk pr open。"
                      f" / One PR per ticket. No direct pushes to main. Blocked {count} commits. "
                      "Push the ticket branch and run sk pr open.")
            log(f"{now} {mask(repo)} {mask(branch)} {count} {mask(command)[:300]}")
            print(json.dumps({"hookSpecificOutput": {"hookEventName": "PreToolUse",
                              "permissionDecision": "deny", "permissionDecisionReason": reason}},
                             ensure_ascii=False))
            return
    except GateRequired as gate:
        repo, action = gate.args
        reason = gate_reason(repo, action)
        print(json.dumps({"hookSpecificOutput": {"hookEventName": "PreToolUse",
                          "permissionDecision": "deny", "permissionDecisionReason": reason}},
                         ensure_ascii=False))
    except Exception as exc:
        log(f"error {now} {type(exc).__name__}")


if __name__ == "__main__":
    main()
