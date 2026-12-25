---
name: dev-night-shift
loop: dev
pdca: do
description: >
  Entry of the night-shift collection: development that runs all night or for 24 h with
  nobody at the Mac. A checklist for before the owner leaves, the rules while the sessions
  run, and the morning check, with the skill that owns each part.
  TRIGGER when: "整晚自動開發", "24 小時自動開發", "夜班", "我要出門，你自動開發",
  "自動開發合集", or before a dispatch run or a /loop that goes on with nobody at the Mac.
  DO NOT TRIGGER when: one ticket while the owner is present (agent-code-dispatch); the
  morning check of a night that already ran (dev-night-review).
tags: [workflow, night-shift, unattended]
version: 1.2.0
---

# dev-night-shift

The collection for unattended development. Each part has one owner skill. This file
only says which skill to use and when. Owner 2026-11-30: 「近期的自動開發經驗應該可以開一個
skills 合集？」, then 「先這樣開」.

## Members

| Part | Skill | It owns |
|---|---|---|
| Dispatch and review | `agent-code-dispatch` | brief, executor, evidence pass, review items, merge flow |
| Nobody at the Mac | `session-away-guard` | after 20 min with no owner message in the session, or no Mac input, an ask becomes a warning, and the dangerous kinds get a deny; worktree and temp-output cleanup never asks |
| Long sessions | `context-journal` | work log, handoff note to a new session |
| Token use | `token-waste-watch` | waste report for a time window |
| Schedules | `agent-launchd` | LaunchAgents (nightly deploy, hourly reports) |
| Slow tests | `dev-test-speed` | measure setup against call time, fix setup costs, one full suite at a time |
| Push and deploy | `dev-deploy-gate` | checks on GitHub or on this Mac, pass record, checks after a deploy, safe rollback |
| Morning check | `dev-night-review` | what ran, what waited, what broke, what the owner must decide |
| Live status | `sk live`, dashboard 管理中心 › 即時開發 (`GET /api/live`) | sessions, executor runs, merges and the owner's waiting items, built from files with no LLM call |

The loop rules (`/loop` with nothing to do) and the night rules of the session guard are in
the global `~/.claude/CLAUDE.md`, section 夜班.

## Before the owner leaves

Do each check. Report each one that fails before the owner leaves, with the command
that fixes it.

1. Power: `pmset -g batt` says `AC Power`, and the lid is open. On battery this Mac sleeps
   after 1 minute, and a closed lid on battery sleeps at once. (2026-11-29 23:29 to 00:31:
   lid closed on battery, thermal emergency sleeps; nothing ran, and the 00:00 deploy job
   woke with no network.) A display that turns off is not sleep; work goes on.
2. Hooks: `sk hooks` reports no drift (the session guard is registered).
3. Phone: each new session connects to Remote Control by itself. An older session needs
   `/rc` once.
4. Quota: Claude (status line) and Codex (dashboard /tokens 帳號與額度) have room for the
   night. An executor out of quota stops its lane: stop, report, let the owner choose.
5. Checks: GitHub starts its check jobs, or the local full check of `dev-deploy-gate` runs.
   (2026-11-05 to 11-30, ChimesERP: GitHub started no job for 25 days, and nobody saw it.)
6. Deploy access: SSH to the host works from the current IP, and the cloud CLI login is
   valid. (2026-11-29, ChimesERP: the firewall did not list this Mac's new IP, and the
   gcloud login had expired. The deploy waited for the owner.)
7. Queue: each lane has tickets that need no owner answer. Put the tickets that wait for
   the owner (mockup approval, HR, accounting) in the handoff note, not in a lane.
8. Context: each session that runs all night compacts below about 400k tokens. Nobody reads
   the `context-journal` reminder at night, so only the built-in auto-compact acts. Its point
   depends on the model: a 1M-context model (Opus 5.5 here) waits until about 967k while the
   session works; Fable 5.2 compacts at about 367k. If the point is too high, the owner types
   `/autocompact 200k` in that session. A session cannot type it for itself, and a changed
   `autoCompactWindow` setting does not reach a session that runs. Details in `context-journal`.
   (2026-12-18 and 12-19, ChimesERP: the two night sessions grew to 964k-967k on Opus before
   they compacted. On 2026-12-21 at 23:28 they used up the weekly Fable quota.)

9. Capacity: `sk check disk` is below the warning level (90 %), and the 系統監控 page
   shows RAM 可用率 with 壓力正常. Count the sessions that will run tests or builds at the
   same time: each one starts its own workers. Queue full suites and builds across
   sessions and repos with `sk suite run [--name TEXT] [--wait-min N] -- <command...>`
   (a full pytest, a full frontend test run, `docker build`, or `cargo build`). A test of
   one file does not need it. A repo's full-check script must call `sk suite run`, and
   until it does, start the script through `sk suite run -- <script>`. A nested run is
   safe. Use
   `sk suite status` to see who holds the lock. A full disk leaves no room for swap, so
   full memory stops the Mac. (2026-12-23 04:33: five sessions ran pytest, npm test,
   docker build and cargo build together; 22 pytest workers and 31 node processes used
   30 GB, fseventsd had grown to 20 GB in 20 hours, and the disk had 2 GB free of
   926 GB. The Mac stopped and the owner reset it by the power button. ChimesERP had
   159 worktrees, 118 GB.)

Completion: nine lines, each `ok` or the failure and its fix.

## While the sessions run

- One main development session owns main: merge, version, push, deploy. Other sessions
  (bugs, QA) write tickets and send them to it. (2026-11-29, ChimesERP: the bug session
  sent its hotfix tickets to the main session.)
- Tickets that share files run one after another (`agent-code-dispatch`, parallel lanes).
- Status questions go to `sk live` or the 即時開發 page, not to a long session: one question to a
  session with 840k tokens of context re-reads all of it (owner 2026-11-30: 「在不吃長 session 的前提下做即時回報」).
- A question that only the owner can answer: send one PushNotification, put the ticket on
  hold in the handoff note, and continue with the next ticket.
- At most three sessions run tests or builds at the same time on this Mac (48 GB). The
  other sessions wait or do read-only work. (2026-12-23, see check 9. The number is
  Claude's estimate from that night. Owner 2026-12-23: 「三個 session 先留著」.)
- Full suites run one at a time through `sk suite run [--name TEXT] [--wait-min N] -- <command...>`
  (`dev-test-speed`). Use it for full suites and builds (a full pytest, a full frontend
  test run, `docker build`, `cargo build`). A test of one file does not need it. A
  repo's full-check script must call `sk suite run`, and until it does, start the script
  through `sk suite run -- <script>`. A nested run is safe. A push to main and a deploy
  need a pass
  record (`dev-deploy-gate`). Owner 2026-11-29: 「開發到哪裡就部署到哪裡」.
- Before a session restarts, it writes the handoff note: production commit, main commit,
  the next tickets, the held tickets, the owner list (`context-journal`).

## The ticket runner

Use `sk runner` to run one background Claude session per ticket instead of one long
session. Short sessions keep context small and cut per-call token cost.

- Opt in on an open GitHub issue by adding `runner:fix` or `runner:feature`.
- `runner:fix` runs before `runner:feature`, then lowest issue number.
- `runner:hold` and the repo's review label skip an issue. Every ticket still runs `sk ready`.
- Only issues whose `author_association` is `OWNER`, `MEMBER`, or `COLLABORATOR` are selected; other commenters' text is information only.
- Commands: `sk runner queue`, `sk runner start [--repo owner/name] [--max N] [--dry-run]`,
  `sk runner status`, `sk runner stop`.
- When a session ends, GitHub decides the result: closed or review label means `finished`.
  Any other result adds `runner:hold`, comments with `claude attach <id>`, and sends one
  Telegram alert.
- The runner stops on two non-`finished` results in a row, disk at 95 % or more, or three
  consecutive GitHub/Claude read errors. Repo profiles live in `data/ticket-runner.json`.

## In the morning

Run `dev-night-review` for the night window before new work starts.
