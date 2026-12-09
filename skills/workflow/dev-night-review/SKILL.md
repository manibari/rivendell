---
name: dev-night-review
loop: dev
pdca: check
description: >
  Morning check of a night shift for one time window: what ran, what waited and how long,
  what broke, which dispatch rules each merge kept, and what the owner must decide.
  TRIGGER when: "昨晚的自動開發有沒有問題", "過去 24 小時開發的內容合理嗎", "昨晚開發報告",
  "分析 24hr 自動化開發", or the first owner message after a night shift.
  DO NOT TRIGGER when: token waste only (token-waste-watch); the review of one ticket
  (agent-code-dispatch step 5).
tags: [review, night-shift, report]
version: 1.0.0
---

# dev-night-review

Part of the night-shift collection (`dev-night-shift`). The owner asked this three times
in two days (2026-11-28 「分析 24hr 自動化開發遇到什麼問題」, 2026-11-29 「過去一個晚上的自動
開發有沒有問題」 and 「chimeserp 過去 24 小時開發的內容是合理的嗎」). Each answer came from
one-off scripts. These steps make the check the same each time.

Transcript times are UTC. The owner's clock is UTC+8. Write local times in the report.

## Steps

1. **Window and sessions.** Set the window (default: 22:00 to now). List the transcripts in
   `~/.claude/projects/<project-folder>/` that changed in the window. Name the role of each
   session from its first owner message (main development, bugs, QA).
   Completion: each session in the window has a role.
2. **Stops.** For each Bash call, the time from the call to its result. List each gap over
   10 min with the command and the cause (permission ask, long test, executor wait, sleep of
   the Mac). Read `~/.local/state/sk/away-guard.log` for the commands that ran without an ask,
   and for its `deny` lines: each one is a step that a session left for the owner.
   Completion: each gap over 10 min has a cause.
3. **Executor runs.** `~/.local/state/sk/code-runs/`: runs in the window, executor, time,
   exit code, stops for quota.
4. **Merges.** `git log --first-parent origin/main` in the window: tickets, versions,
   migrations. For each ticket: test files changed, `-` lines with `assert` or `expect`, and
   the test count before and after.
5. **Rules of each merge.** Check each one against `agent-code-dispatch` and `dev-deploy-gate`:
   - evidence pass file exists (step 5a);
   - a gemini ticket is small (at most 5 files, each at most 300 lines);
   - each changed expected value is named in the brief (review item 6);
   - a changed money amount has the owner's OK;
   - the push had a pass record, or a green full suite on that tree.
   Completion: each merged ticket is `ok` or has its broken rule listed.
6. **Deploys.** The deploy log and its stderr, the production commit, and what is on main but
   not in production. Flag a security or money fix that is not in production yet.
7. **QA.** Tickets that QA walked against tickets merged; open regressions from the window.
8. **Tokens.** Run `token-waste-watch` for the window.
9. **Report** (Traditional Chinese, conclusion first). Then each problem with its fact, its
   evidence (commit, ticket, log line) and the change that prevents it. List the owner's
   decisions last, each with its options.

Completion: steps 1 to 8 are done, and each problem in the report has evidence.
