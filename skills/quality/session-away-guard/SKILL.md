---
name: session-away-guard
loop: platform
pdca: do
description: >
  PreToolUse hook (Bash, PowerShell) that runs gstack's destructive-command check and lets a
  session go on when nobody watches it: after 20 minutes with no owner message in that session,
  or no keyboard or mouse input on the Mac, an "ask" becomes a warning and the command runs,
  and a short list of dangerous kinds (force push, history rewrite, cloud deletes, a discard in
  a main checkout) gets a deny instead; a "deny" stays a deny. A cleanup of git worktrees
  (.worktrees/, .claude/worktrees/) or of temp outputs (~/.local/state, the scratchpad) never
  asks. Owns `sk worktree rm`. A global hook in data/global-hooks.json (sk hooks install); no
  slash command.
tags: [quality, safety, hook, unattended]
version: 1.2.0
user_invocable: false
---

# session-away-guard

A wrapper around gstack's destructive-command check (`destructive-guard-hook`).
The check stays gstack's. This hook decides what happens to its "ask": a session that nobody
watches never waits for a person.

## Why

Owner 2026-11-29: 「做自動版，門檻 20 分鐘」. On 2026-11-28 the 24 h run stopped at
08:18 on an "ask" for `git checkout -- <file>`. Nobody was at the Mac, and the
session waited 14 h 22 min. The launcher `sk night` fixed one session at a time,
but only when the owner remembered to use it. This hook replaces it.

Owner 2026-12-07: 「好，照這三點改」, after 「我手機不一定收得到啊」. On 12-05 at 10:14 the
ChimesERP dispatcher session asked about `rm -rf $O`, its own scan output under
`~/.local/state/chimeserp-qa/qa24/`, and waited 38.5 h until 12-07 00:45. The owner was at the
Mac in another window, so the keyboard-and-mouse rule said that someone was there. Nobody had
typed in that session since 03:27. A push notification does not help: the phone does not always
get it. Three rules came from this: the session's own messages count, temp outputs never ask,
and the dangerous kinds get a deny instead of an ask when nobody watches.

## Rules

Somebody watches the session when both are true: keyboard or mouse input on the Mac in the
last 20 min, and a message that the owner typed in this session in the last 20 min.

| Case | "ask" commands (`rm -rf dir`, DROP TABLE, `git checkout --` in a worktree) | Dangerous kinds (below) | "deny" commands (recursive delete of `/` or `~`) |
|---|---|---|---|
| Somebody watches the session | Ask | Ask | Deny |
| No owner message in this session for 20 min | Warning, the command runs, one log line | Deny, one log line | Deny |
| No keyboard or mouse input for 20 min | Warning, the command runs, one log line | Deny, one log line | Deny |
| No transcript (old payload) | The keyboard-and-mouse rule only | | Deny |
| Neither readable (not macOS, no transcript) | Ask | Ask | Deny |
| Anybody, and the command only cleans git worktrees or temp outputs | Warning, the command runs, one log line | | Deny |

- An owner message is a prompt with `origin.kind` "human" in the transcript (`presence.py`):
  typed, an accepted suggestion, or a message queued while the session worked. Task
  notifications, messages of other sessions, the usage-limit continuation and slash commands
  (a /loop wake-up) do not count. A subagent reads the transcript of its parent session.
- The dangerous kinds (`unattended_policy.py`): `git push --force` or `--delete`; a rewrite of
  git history or a reflog expire; `kubectl delete`; terraform or pulumi destroy, a cloud CLI
  delete, helm uninstall, `docker volume rm`; IFS or base64 obfuscation; a discard of
  uncommitted changes (`git reset --hard`, `checkout -- paths`, `restore`, `clean -f`,
  `stash drop`) in a main checkout or in a folder that the hook cannot read. The owner and the
  other sessions keep uncommitted work in the main checkout. A discard in a linked worktree
  runs with a warning. Each part of the command is checked by itself, so a force push after
  an `rm -r` is found too. The deny tells the session the reason at once: do other work, and
  list the step in the report for the owner.
- In the log from 11-29 to 12-09 (195 commands that ran without an ask), none was a push, a
  history rewrite or a cloud delete, and each git discard ran in a linked worktree.
- The threshold is `SK_AWAY_MINUTES` (default 20), for both rules. The hook reads the environment of
  the Claude Code process, so `SK_AWAY_MINUTES=5 claude` sets it for one session.
- A session that sets `GSTACK_SESSION_KIND` keeps that kind. The hook does not change it.
- The log is `~/.local/state/sk/away-guard.log`: time, label, folder, session id
  (8 characters), command. Labels: `away <n>m` (no Mac input), `unattended <n>m` (no owner
  message in the session; `20+m` when none in the window), `cleanup` (worktrees or temp
  outputs; `worktree` before 12-07), `deny <kind> (<why>)`. The hook masks secrets and cuts each
  command to 300 characters. Read it in the morning to see which commands ran without an ask,
  and which steps a deny left for the owner.

### Worktree and temp-output cleanup (owner 2026-11-29: 「改成不跳確認」; 2026-12-07)

On the night of 11-28, 15 asks waited 29 h in total, also while the owner was at the
Mac in another window. Most came from a session that cleaned its own worktrees.
`scripts/worktree_cleanup.py` lets such a command run when all of these are true:

- Each part of the command that the gstack check asks about removes or resets a folder
  inside `<repo>/.worktrees/<name>` or `<repo>/.claude/worktrees/<name>`: `git worktree
  remove`, `git checkout/restore/reset/clean/switch/stash` run in a worktree, or `rm` of
  paths in a worktree. Never the main checkout, `.worktrees/*`, or a path with `..` out.
- Or it is an `rm` of paths in a temp-output folder: two levels or more below
  `~/.local/state` (`~/.local/state/<app>/<name>`; not `~/.local/state/sk`, which holds the
  rivendell logs and run records), a folder in `/tmp`, or a folder in this session's own
  `/private/tmp/claude-<uid>/<project>/<session>/` (the scratchpad; not another session's).
  A `git` command in a temp folder still asks.
- Each such path is a literal, a variable set in the command, or a `for` loop over literal
  values. A path from `$(...)` or `read` is unknown, and the check asks.
- No other process has its working folder in that worktree (an executor, a dev server).
  Temp-output folders are not checked for this.
- The command has no backticks, process substitution, eval, sudo, `sh -c`, `find -exec`,
  or heredoc that goes to an interpreter.

A loop that reads its paths from a log uses `sk worktree rm` instead
(`~/.claude/skills/session-away-guard/scripts/worktree_rm.py [--branch] [--discard] <path>...`).
It checks each real path when it runs: a linked worktree in one of the two folders, not in
use, no uncommitted change to a tracked file (unless `--discard`). It removes the `.venv`
and `node_modules` links, removes the worktree, and with `--branch` deletes the branch when
HEAD or origin/main holds it. The gstack check does not ask about this command.

## Installation

`data/global-hooks.json` lists the hook with a `supersedes` field. Run `./bin/sk deploy`,
then `./bin/sk hooks install`. The install does three things:

1. It registers this hook.
2. It removes gstack's own registration of `destructive-guard-hook`. With both hooks
   registered, gstack's "ask" outranks the warning of this hook.
3. It sets `gstack-config set destructive_guard off`, so that gstack setup does not
   register its hook again. This hook turns the check on for its own child with
   `GSTACK_DESTRUCTIVE_GUARD=on`.

`sk check` fails its [Global hooks] section when this hook is missing, when gstack's
hook is registered again, or when the gstack switch is on.

A running Claude Code session loads a changed hook registration in about one second
(checked 2026-11-29 with Claude Code 2.1.332). A restart is not necessary.

## Other parts of an unattended night

- Remote Control: `"remoteControlAtStartup": true` in `~/.claude/settings.json` puts each
  new session in the Claude app, so PushNotification reaches the phone. In a running
  session, type `/remote-control` (`/rc`).
- Sleep: on AC power this Mac does not sleep (`pmset -g custom`: sleep 0). On battery it
  sleeps after 1 minute. Keep it on AC power for a night run.

## Test

```bash
python3 skills/quality/session-away-guard/scripts/away_guard_hook_test.py -v
python3 skills/quality/session-away-guard/scripts/worktree_cleanup_test.py -v
python3 skills/quality/session-away-guard/scripts/presence_test.py -v
python3 skills/quality/session-away-guard/scripts/unattended_policy_test.py -v
```

The hook tests run gstack's real check. They skip when gstack is not installed. One hook test
replays the 12-05 command.
