#!/usr/bin/env python3
"""Block direct pushes using only local Git metadata."""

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
    command = HEREDOC.sub("\n", command)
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


def pushes(command, cwd):
    previous = cwd
    stack = []   # pushd and popd
    shells = []  # the state outside each open subshell
    unknown = False  # a cd went to a directory that is not there yet
    for args in segments(command):
        # `cd <dir>` earlier in the command moves the later commands. A subshell end is
        # not tracked: the hook then checks the push in the directory of the last cd.
        if args in (["("], [")"]):
            if args == ["("]:
                shells.append((cwd, previous, list(stack), unknown))
            elif shells:
                cwd, previous, stack, unknown = shells.pop()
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
        while args and (args[0] in ("command", "exec", "env", "sudo", "--", "then", "do", "if", "!")
                        or re.match(r"\w+=", args[0])):
            args.pop(0)
        if not args:
            continue
        program = Path(args.pop(0)).name
        if program in ("bash", "sh", "zsh"):
            for i, flag in enumerate(args[:-1]):
                if flag.startswith("-") and "c" in flag:
                    yield from ((None if unknown else d, a) for d, a in pushes(args[i + 1], directory))
                    break
        if program == "eval":
            yield from ((None if unknown else d, a) for d, a in pushes(" ".join(args), directory))
        if program in ("xargs", "nohup", "time", "caffeinate", "timeout"):
            # The rest of the line is the command that runs.
            rest = args[:]
            if program == "xargs":
                # xargs options can take values; find the command word.
                while rest and Path(rest[0]).name != "git":
                    rest.pop(0)
            else:
                valued = {"timeout": ("-s", "--signal", "-k", "--kill-after"),
                          "caffeinate": ("-t", "-w"), "time": ("-o", "-f", "--output", "--format")}.get(program, ())
                while rest and (rest[0].startswith("-") or re.fullmatch(r"\d+(\.\d+)?[smhd]?", rest[0])):
                    if rest.pop(0) in valued and rest:
                        rest.pop(0)
            if rest and Path(rest[0]).name == "git":
                yield from ((None if unknown else d, a) for d, a in pushes(shlex.join(rest), directory))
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
        if "push" not in command:
            return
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
    except Exception as exc:
        log(f"error {now} {type(exc).__name__}")


if __name__ == "__main__":
    main()
