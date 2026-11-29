---
name: session-away-guard
loop: platform
pdca: do
description: >
  PreToolUse hook (Bash, PowerShell) that runs gstack's destructive-command check and lets a
  session go on when nobody is at the Mac: after 20 minutes with no keyboard or mouse input,
  an "ask" becomes a warning and the command runs; a "deny" stays a deny. A global hook in
  data/global-hooks.json (sk hooks install); no slash command.
tags: [quality, safety, hook, unattended]
version: 1.0.0
user_invocable: false
---

# session-away-guard

A wrapper around gstack's destructive-command check (`destructive-guard-hook`).
The check stays gstack's. This hook only tells it whether a person can answer.

## Why

Owner 2026-11-29: 「做自動版，門檻 20 分鐘」. On 2026-11-28 the 24 h run stopped at
08:18 on an "ask" for `git checkout -- <file>`. Nobody was at the Mac, and the
session waited 14 h 22 min. The launcher `sk night` fixed one session at a time,
but only when the owner remembered to use it. This hook replaces it.

## Rules

| Who is at the Mac | "ask" commands (`git checkout --`, `git reset --hard`, `rm -rf dir`, DROP TABLE) | "deny" commands (recursive delete of `/` or `~`) |
|---|---|---|
| Keyboard or mouse input in the last 20 min | Ask, as before | Deny |
| No input for 20 min or more | Warning, the command runs, one log line | Deny |
| Idle time not readable (not macOS) | Ask | Deny |

- The threshold is `SK_AWAY_MINUTES` (default 20). The hook reads the environment of
  the Claude Code process, so `SK_AWAY_MINUTES=5 claude` sets it for one session.
- A session that sets `GSTACK_SESSION_KIND` keeps that kind. The hook does not change it.
- The log is `~/.local/state/sk/away-guard.log`: time, idle minutes, folder, session id
  (8 characters), command. The hook masks secrets and cuts each command to 300 characters.
  Read it in the morning to see which commands ran without an ask.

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
```

The test runs gstack's real check. It skips when gstack is not installed.
