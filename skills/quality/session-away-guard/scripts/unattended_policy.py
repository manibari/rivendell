"""Which commands does a session that nobody watches refuse, instead of running them?

Owner 2026-12-07 「好，照這三點改」: a session that nobody watches never waits for a person.
A command that gstack's check asks about runs with a warning, except the kinds below. They get a
deny. A deny gives the session the reason at once, so it does other work and goes on.

Usage: AWAY_PAYLOAD=<hook payload> ASK_REASON=<gstack's ask output> \\
       python3 unattended_policy.py <guard hook> <why nobody watches>
Exit 0 and print two lines when the command gets a deny: the kind, then the decision JSON.
Exit 1 in all other cases: the hook lets the command run with a warning.

The kinds that get a deny:
  force-push, push-delete  git push --force or --delete: it changes the remote, and nobody checks it.
  history                  a rewrite of git history or a reflog expire: it removes the way back.
  kubectl, cloud           kubectl delete; terraform or pulumi destroy, a cloud CLI delete, helm
                           uninstall, docker volume rm.
  obfuscation              IFS word splitting or base64 to a shell: the check cannot see the command.
  discard                  git reset --hard, checkout -- paths, restore, clean -f or stash drop in a
                           main checkout. The owner and the other sessions keep uncommitted work there.
                           In a linked worktree (.worktrees/, .claude/worktrees/, or any folder whose
                           git dir differs from the common dir) the discard runs with a warning.
gstack's check names one kind for the whole command. Each part of the command is checked again by
itself, so that a force push behind an `rm -r` is found too.
"""
from __future__ import annotations

import json
import os
import shlex
import subprocess
import sys

import worktree_cleanup as wc

DENY = (
    ("force-push", "git force-push", "a force push rewrites the remote history"),
    ("push-delete", "git push --delete", "it deletes a branch or a tag on the remote"),
    ("history", "rewrites git history", "it rewrites git history or expires the reflog"),
    ("kubectl", "kubectl delete", "it deletes Kubernetes resources"),
    ("cloud", "deletes cloud or cluster resources", "it deletes cloud or cluster resources or a Docker volume"),
    ("obfuscation", "Shell obfuscation detected", "the check cannot see what the command runs"),
)
DISCARD = ("git reset --hard", "discards all uncommitted changes", "discards uncommitted changes",
           "git clean -f", "git stash drop")
DISCARD_WHY = "it discards uncommitted changes in a main checkout, where the owner and other sessions keep their work"


def kind(reason: str) -> str:
    for name, text, _ in DENY:
        if text in reason:
            return name
    return "discard" if any(text in reason for text in DISCARD) else ""


def main_checkout(folder: str | None) -> bool:
    """True unless folder is inside a linked worktree. An unknown folder counts as a main checkout."""
    if not folder:
        return True
    if wc.worktree_root(folder):
        return False
    try:
        res = subprocess.run(["git", "-C", folder, "rev-parse", "--path-format=absolute",
                              "--git-dir", "--git-common-dir"], capture_output=True, text=True, timeout=10)
    except (OSError, subprocess.SubprocessError):
        return True
    dirs = res.stdout.split("\n")[:2]
    return res.returncode != 0 or len(dirs) != 2 or os.path.realpath(dirs[0]) == os.path.realpath(dirs[1])


class Scan(wc.Analysis):
    """Each part of the command that gstack asks about, with its kind and, for a discard, its folder."""

    def __init__(self, guard: str, cwd: str, reason_of) -> None:
        super().__init__(guard, cwd, asks=None)
        self.reason_of = reason_of
        self.found: list[tuple[str, str | None, str]] = []

    def kind_of(self, words: list[str]) -> str:
        self.checks += 1
        if self.checks > wc.MAX_CHECKS:
            raise wc.Unknown("too many parts to check")
        return kind(self.reason_of(self.guard, shlex.join(words), self.cwd))

    def segment(self, seg: list[str], reader: wc.Reader) -> None:
        if wc.harmless(seg):
            return
        try:
            bindings = reader.bindings(seg)
            expanded = [[reader.expand(w, b) for w in seg] for b in bindings]
        except wc.Unknown:
            found = self.kind_of(seg)
            if found:
                self.found.append((found, None, shlex.join(seg)))
            return
        for words in expanded:
            found = self.kind_of(words)
            if not found:
                continue
            folder = None
            if found == "discard" and words[0] == "git":
                try:
                    folder = wc.git_targets(words, reader)[0]
                except wc.Unknown:
                    folder = None
            self.found.append((found, folder, shlex.join(words)))


def decide(payload: dict, guard: str, whole_reason: str, reason_of=wc.gstack_reason) -> tuple[str, str] | None:
    """(kind, detail) when the command gets a deny, else None."""
    whole = kind(whole_reason)
    if whole and whole != "discard":
        return whole, ""
    command = str((payload.get("tool_input") or {}).get("command", ""))
    cwd = str(payload.get("cwd") or "")
    try:
        if not os.path.isabs(cwd):
            raise wc.Unknown("no working folder in the payload")
        scan = Scan(guard, cwd, reason_of)
        scan.run(wc.strip_heredocs(command, strict=False), wc.Reader(os.path.normpath(cwd)))
    except wc.Unknown:
        return ("discard", "the folder is not known") if whole == "discard" else None
    for found, folder, part in scan.found:
        if found != "discard":
            return found, part
        if main_checkout(folder):
            return found, folder or f"the folder of `{part[:120]}` is not known"
    if whole == "discard" and not any(found == "discard" for found, _, _ in scan.found):
        return "discard", "the folder is not known"
    return None


def deny_json(found: str, detail: str, why_away: str) -> str:
    what = DISCARD_WHY if found == "discard" else next(w for n, _, w in DENY if n == found)
    reason = (f"rivendell session-away-guard: denied, because nobody watches this session ({why_away}) "
              f"and {what}" + (f" ({detail})" if detail else "") + ". "
              "Do not run it in another form. Go on with other work, and list this step in your report "
              "for the owner. A discard in a linked worktree (.worktrees/ or .claude/worktrees/) is allowed. "
              "Logged in ~/.local/state/sk/away-guard.log.")
    return json.dumps({"hookSpecificOutput": {"hookEventName": "PreToolUse", "permissionDecision": "deny",
                                              "permissionDecisionReason": reason}}, ensure_ascii=False)


def main(argv: list[str]) -> int:
    try:
        payload = json.loads(os.environ.get("AWAY_PAYLOAD") or "{}")
        ask = os.environ.get("ASK_REASON") or ""
        try:
            whole_reason = str(json.loads(ask)["hookSpecificOutput"].get("permissionDecisionReason") or "")
        except (ValueError, KeyError, TypeError, AttributeError):
            whole_reason = ask
        result = decide(payload, argv[1], whole_reason)
    except Exception:  # noqa: BLE001 - a failure here lets the command run with a warning, as before
        return 1
    if not result:
        return 1
    print(result[0])
    print(deny_json(result[0], result[1], argv[2] if len(argv) > 2 else "nobody watches"))
    return 0


if __name__ == "__main__":
    sys.exit(main(sys.argv))
