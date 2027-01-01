---
name: agent-code-dispatch
loop: dev
pdca: do
description: >
  Give one scoped coding ticket to an executor (Qwen, Codex, Gemini, or a Claude
  subagent) in its own git worktree, then review the work before it reaches the user.
  Claude plans and reviews; the executor writes the code. The default executor is a rule
  in the global CLAUDE.md (開發分工); the user can name another executor for one ticket.
  Owns `scripts/code-run` (the launcher; `sk code` on the owner's machine), the GMI
  proxy that lets codex drive Qwen (127.0.0.1:8004), and the Chimes GPT Gateway setup
  that lets codex drive Gemini.
  TRIGGER when: a ticket or planned change is ready to implement and the next step is
  writing code; or the user says "派給 Qwen", "給 Codex 寫", "這張 Claude 寫", "用 Qwen 做",
  "qwen 開發", "派給 Gemini", "給 Gemini 寫", "gemini 開發", "同步用 gemini",
  "dispatch to qwen", "run this on codex", "換人寫", or asks to compare executors on a
  ticket.
  DO NOT TRIGGER when: Codex is wanted as a second-opinion review or consult
  (gstack-codex); 3+ independent investigations in parallel (agent-dispatch); an LLM
  provider inside a product app (that is the app's own provider code).
tags: [workflow, agents]
version: 2.13.0
languages: all
---

# agent-code-dispatch

Claude is the planner and the reviewer. An executor writes the code. Codex also
does the read-only work around it: the scout before the brief (step 1b) and the
evidence pass before the review (step 5a). The user receives the work only after
Claude reviewed it. The procedure is the same for every executor; only step 3
changes.

## Pick the executor

1. The user named an executor for this ticket ("這張給 Codex 寫"): use it for this ticket only.
2. The user said to change the default ("之後都用 Codex"): edit the default line in
   `~/.claude/CLAUDE.md` (section 開發分工; add the section if it is missing), then use it.
3. Else: use the default from that line. If there is no such line (a new machine or
   another user), ask the user once which executor to use, and offer to add the line.
4. Parallel lanes. When that line allows gemini next to the default (owner 2026-11-02:
   「開發 ticket 可以同步用 gemini」) and two or more independent tickets are ready,
   give some tickets to gemini and run them at the same time as the default lane.
   One ticket goes to one executor. Name the executor of each ticket in the report.
   Independent means that the Scope lists share no file. Tickets of one area run one
   after another. (2026-11-28, ChimesERP: ERP-913, 914 and 916 changed the expense pages
   at the same time. They conflicted, and 914 took 3 rounds and 3 versions.)

| Executor | How it runs | Account / cost |
|---|---|---|
| `qwen` | `code-run exec --executor qwen` (codex CLI + GMI proxy) | GMI per-token, price not recorded |
| `codex` | `code-run exec --executor codex` (codex CLI) | ChatGPT account logged in to `~/.codex` when the run starts; weekly quota |
| `gemini` | `code-run exec --executor gemini` (codex CLI + Chimes GPT Gateway, no proxy) | Company gateway key; no quota, but the company pays per token (see below); default model `gemini-4-neon` (no `-m`); spare `-m gemini-4-argon` |
| `claude` | Agent tool (a fresh agent, never `fork`), `isolation: "worktree"`, brief as the prompt | Claude session quota |

Gemini cost (RIV-043, owner 2026-12-14: 「由於沒上限，我發現我一直都沒有預估到這一塊」). The gateway
has no quota, so no limit shows the cost. The dashboard 管理中心 › Token 用量 shows it as
「gateway 價目等值」, from the price list in `platform/monitoring/usage/token_usage_gemini.py`.
From 2026-12-16 to 12-22, a neon run cost a median of $3.96 (210 runs, mean $5.42). A Codex run
cost a median of $0.58 at the gpt-6-sol API list price (259 runs, mean $1.03), but Codex uses
the ChatGPT subscription quota. Neon has a higher price per token and reads less from the cache.
The executor rule in the global CLAUDE.md stays as it is until the owner changes it.

Do not switch the executor by yourself. Quota used up means the run's own `error` in `summary.json`, not a quota reading. If the executor cannot run (no key,
proxy down, quota used up), stop and tell the user the error and the
alternatives. The user picks.

Claude writes code directly, without a brief, only for: a small fix found in
the review gate, and rivendell configuration and operations. State it in the report.
Code that Claude writes directly gets a cross review too (step 5c); it is not exempt.
(2026-12-23, rivendell RIV-046: Claude wrote a worktree cleanup rule and ran it with no
second reader. It removed two shared environment worktrees of ChimesERP.)

## Executor notes

The first comparison (2026-10-06, Yellow-Chick, one ticket):

| | Codex gpt-6-sol | Qwen3.8-27B |
|---|---|---|
| Time | about 5 min | about 27 min |
| Tokens (incl. cache) | about 1.3 M | about 4.2 M |
| Tests | 24, all pass | 33, all pass |
| Defects | 0 | 2 |

The two Qwen defects:

1. It wrote user-facing strings in English. The UI language is Traditional Chinese.
2. Its sandbox could not reach the database. It did not report this. It replaced a
   project-wide guard with a stub in its test file, so the tests passed.

One sample is not a benchmark. But defect 2 is the kind that passes every test.
Thus the review gate in step 5 is mandatory for every executor, Claude included.

Gemini (2026-11-02): only a smoke task so far (fix one function, add one function):
`gemini-4-argon` finished in 22 s with about 36k tokens. No ticket comparison yet.
Codex prints `Model metadata for gemini-... not found` as an `error` item at the
start. It uses fallback metadata; the run continues. The summary `error` stays empty.

Gemini models (2026-12-04): the gateway key has `gemini-4-neon`, `gemini-4-argon`,
`gemini-4-hydrogen` and `gemini-3.8-flash`. From 2026-12-02 12:00 to 12-04 in ChimesERP,
neon stalled in 2 of 131 runs and argon in 16 of 96 (other tickets, so not a strict
comparison). The default is neon, and argon is the spare (owner 2026-12-04). Hydrogen and
3.8-flash passed one smoke task each (21 s and 36 s); they have no ticket runs.
Completion is not acceptance: the run files do not show which tickets the review sent
back, because one worktree takes several tickets.

Do not give any executor these tickets without a design from Claude first:
schema migrations, auth, permissions, secrets, deploy scripts, design across modules.

## Setup (one time)

- qwen: the user stores the GMI key in the Keychain. Ask the user to open
  `scripts/set-gmi-key.command` in Finder. It needs a TTY, so the `!` prefix
  does not work. Never type or paste the key for the user.
  Check: `python3 "${CLAUDE_SKILL_DIR}/scripts/code-run" key-check` prints `key found`.
- codex: `codex login` done in `~/.codex`. A codex run spends the weekly quota of the
  account logged in to `~/.codex` when the run starts. `/tokens` shows every account
  and suggests the next one; that suggestion is not the executor's account. Read the
  row of the account logged in to `~/.codex`. qwen runs (`~/.codex-qwen`) and gemini
  runs (`~/.codex-gemini`) use no ChatGPT quota.
- gemini: the administrator gives the user a personal gateway key (`sk-...`).
  The user stores it with `scripts/set-gateway-key.command` (Keychain item
  `sk-chimes-gateway-key`), the same way as the GMI key. Paste the key one time:
  a double paste stores a key that the gateway refuses (`token_not_found_in_db`).
  Check: `code-run key-check --executor gemini` prints `key found`.
  `code-run` gives the key to codex only. It sets `shell_environment_policy.exclude`,
  because without it `env` in a model command prints the key (seen 2026-11-02).
  Gateway: `https://gpt-gateway.chimes.ai/v1` (LiteLLM, Responses API with streaming).
- claude: nothing.

Port 8004 belongs to the GMI proxy (`data/ports.conf`).

## Procedure

### 0. Small task: no dispatch

A change of one file and fewer than 30 lines does not get its own run. Make it during the review
gate of the same module, or add it to the next brief of that module. A run costs a median of 4.4M to
5.7M tokens (ChimesERP ERP-3317, weeks of 2026-12-03 and 12-10), mostly to read the module again.
(Owner 2026-12-17, ERP-3318.)

### 1. Make a worktree

```bash
git -C <repo> worktree add .claude/worktrees/<executor>-<slug> -b <executor>/<slug>
```

The executor never works in the main tree or in a tree that another session
uses. For `claude`, the Agent tool makes the worktree.

### 1b. Scout the repo (read-only, Codex)

Before you write the brief, let Codex read the repo. Then write the brief from
the scout notes, not from your own file reads. (Owner 2026-11-23: Codex takes
more of the reading work. Claude keeps the talk with the user and the decisions.
Trial to 2026-11-30.)

Skip the scout when the ticket changes one or two files that you already read.

```bash
codex exec -s read-only -C <repo> -o <scratchpad>/scout-<slug>.md - < <scratchpad>/scout-q-<slug>.md
```

Run it with `run_in_background`. The question file holds:

- Context, 200 words maximum: what the user confirmed, what is out of scope,
  the acceptance. Codex cannot see this conversation.
- The rule: "Read only. Do not change files. Answer in Traditional Chinese."
- The output, 400 words maximum:
  1. The files to change, with `path:line` and the current behavior.
  2. The tests that cover them, and the test command.
  3. The guards and the AGENTS.md or CLAUDE.md rules that apply.
  4. Open questions for the user.
  5. What the run needs from outside the ticket's area: code in other modules that
     reads or calls what changes, job or scheduler registries, changes of another
     open ticket, and packages that the repo does not have.
  Mark each item as evidence (a `path:line` or a command output) or as a guess.

Read the notes. Open two or three of the `path:line` references yourself. Ask
the user the open questions before you dispatch. The scout does not decide the
scope. Claude decides it.

### 2. Write the brief

Write the brief to the scratchpad as `brief-<slug>.md`. Use this order:

```markdown
# Rules (read first)
- UI strings, error messages that users see, and README text: Traditional Chinese.
  Code, comments, commit-style text: English.
- Change only the files in "Scope". If you must change another file, stop and say why.
- Do not change shared test infrastructure: conftest, fixtures, guards, CI config,
  skip markers. Do not replace a guard with a stub.
- Do not change the expected values of existing tests. If an existing test fails
  because of your new code, fix your code; do not stop for it. Stop and report the
  test and the old and new values only when the fix needs a change to the test
  (an expected value, a guard) or to a file outside "Scope".
  Exception: the brief says that the behavior changes on purpose.
- If a test cannot run (no database, no network, missing tool), stop.
  Report the command and the exact error. Do not make the test pass another way.
  A test path that you typed wrong is not this case: find the right file and continue.
- Do not commit. Do not add dependencies.
- Do not start a browser, Playwright, whisper, or a GPU model. Claude runs them
  outside the sandbox.

# Goal
<one paragraph: what the user gets>

# User task (a ticket that adds or changes a screen or a flow)
<who uses it, what they want done, the steps in their order; what the user must not have to decide>

# Reference (a ticket that adds or changes a screen)
<the product screen to copy that the owner named or approved (path to the screenshot), and what to copy from it>

# Do not (a ticket that adds or changes a screen)
<the prohibited patterns of the project's UI handbook that this screen could fall into>

# Scope
<files or directories the executor may change>

# Acceptance
<observable results, one per line>

# Test command
<the exact command; say if it needs a service>

# Claude runs after review
<commands that cannot run in the sandbox (see "Sandbox limits"); omit if none>

# Report
End with: files changed, test command output (last 20 lines), anything you could not do.
```

#### Sandbox limits (qwen, codex, gemini)

The codex sandbox blocks access to the macOS window server and to the GPU.
These commands fail at start inside it. Do not put them in "Test command" or
"Acceptance". Put them under "Claude runs after review", and run them in step 5.

- Playwright, or any other browser launch. Chrome stops in `_RegisterApplication`
  with exit 134, and macOS writes a crash report for each launch.
- Programs that use the GPU: PyTorch on MPS (`torch.backends.mps.is_available()`
  is False in the sandbox), whisper-cli (stopped at start 8 times on 2026-10-09),
  local image or video models.
- `uv run`: the sandbox cannot write `~/.cache/uv`. Run `uv sync` in the worktree
  before dispatch, and give `.venv/bin/python ...` commands.
- `ps`, and other setuid programs (`/bin/ps` is `-rwsr-xr-x root`). The sandbox
  refuses to run them: `Operation not permitted: 'ps'`. Thus a test that counts or
  reads processes fails inside. Run that test in step 5. (2026-11-03, Gemini: all 4
  tests of a process-group guard failed in the sandbox and passed outside it.)
- Vitest when `frontend/node_modules` is a symlink to another checkout: vite writes
  `node_modules/.vite-temp/` and the target is outside the writable root (EPERM).
  Tell the executor not to run vitest, and run it in step 5. (2026-11-04, Yggdrasil:
  both the Codex and the Gemini lane stopped on it.)

Backend tests do not prove the screen works. Step 5 walks the changed screens with the
real API (a live spec on a scratch `*_test` database). (2026-11-04, Yggdrasil question
rounds: every backend test passed, but the frontend sent the body through `JSON.stringify`
twice, so every answer got 422; and 「下一關」 kept the old round's done card because the
router reused the component. Only the browser walk found both.)

(2026-10-11: a brief told Codex to run Playwright "and stop if the browser cannot
start". Codex ran 128 tests anyway. All failed, and Chrome crashed 16 times.)

#### A scope that lets the run finish

The executor obeys "stop and say why". Thus a scope that is too narrow stops the run in
the first minutes. (2026-10-28, ChimesERP: one brief did not list three registry files,
and three port briefs allowed only new files. Four rounds stopped and went out again.)

- Find the repo guards that fail when an entry is missing: i18n key parity, label maps,
  page goals, audit action names, writer lists. Put each guard and its entry files in the
  brief, in "Scope" or in a "Guards" section.
- Let the executor change the ticket's own entry points: the home card, the menu item,
  the route registration.
- When the ticket replaces or extends existing pages of one area, let the executor change
  that area's existing files. It lists each existing file it changed, with one line why.
  A table keeps its existing writer module.
- Put in "Scope" the files of scout item 5. (2026-11-28, ChimesERP: of 91 rounds, 5
  stopped at the start for a missing input. Three needed a file outside "Scope": a jobs
  registry, the readers of a changed table in another module, a screen of another area.
  One needed the fix of another open ticket, and one needed packages. A sixth stop was a
  real design question, which is a correct stop.)

#### Check the brief before dispatch

- Every path in the brief exists. (2026-10-28, mops_dbs: a brief named a README that
  did not exist.)
- No path in "Scope" is a symlink: run `ls -l` on each one and name only the real file.
  (2026-11-30, rivendell: a brief listed `apps/dashboard-legacy/lib/tokens_quota.py`, a
  symlink to `platform/monitoring/usage/token_quota.py`, as a re-export file. Codex wrote a
  9-line import file into it and replaced the 710-line module.)
- A gemini ticket is small: at most 5 files in "Scope", each at most 300 lines (global
  CLAUDE.md, 開發分工). Count them from the scout (step 1b). When the work needs more,
  give it to codex. (2026-11-28, ChimesERP: ERP-934 went to gemini and changed 29 files
  and 942 lines with a migration. It deleted 6 assertions, which Claude put back.)
- The worktree holds the changes of each ticket that this one needs. Merge them in first,
  or wait. (2026-11-28, ChimesERP: ERP-876 needed the ERP-875 fix in `orders.py`.)
- Each package that the work needs imports in the worktree. The brief does not allow new
  dependencies, so the executor stops when one is missing. (2026-11-28, ChimesERP:
  ERP-829 needed parsers for PDF, Word and PowerPoint files, and none was installed.)
- Read the repo `AGENTS.md`. If it asks for a step that the sandbox cannot do (a tracker
  call, a database port), the brief tells the executor not to do it and says who does it.
  (2026-10-28, ChimesERP: a round stopped on the repo's own tracker step.)
- The change extends; it does not widen. Do not add values to an existing response
  field. Do not change existing CLI output lines, because other programs parse them. Add
  a new field or a new line. (2026-10-28: mops_dbs; and ChimesERP ERP-317, where new
  values in two existing fields broke existing tests.)
- Run `sk ready <TICKET> [--kind feature|fix]` before dispatch (`scripts/ready_check.py`,
  profiles in `data/ready-check.json`). No new feature starts when more than 15 tickets
  wait for acceptance (owner 2026-12-24: 「可以，五項都開票派工，上限 15 張」). A fix
  (`--kind fix` where issues have no type, or issue type `Bug` or `Task` where
  `kind_from_type` is set) can still start; in repos with `kind_from_type`, a missing or
  unknown type is a feature and a disagreeing `--kind` is ignored. A later round of a
  ticket that already has an exit-0 `summary.json` in the same repo is not a start
  (`code-run` passes `--started`, skipping `waiting-limit` while other checks still run).
  Every Chimes-ERP issue needs at least one task box (`- [ ]` or `- [x]`) with text under
  `驗收標準`, and both lines below with one side chosen (delete the other side; a list
  mark before and a note after are fine):
  ```
  資料流：碰到 / 沒碰
  權限：碰到 / 沒碰
  ```
  `manibari/rivendell` is in mode `enforce` and requires `--kind feature|fix`.
  `Chimes-AI-Projects/Chimes-ERP` is in mode `warn` until its sessions write the two
  lines.

#### A ticket that edits documents

When a brief asks the executor to shorten or correct a document (SKILL.md, README, a
design doc), the executor can remove facts with the old text. (2026-11-16, rivendell
prompt audit: Codex removed the default classDef table of mermaid-theme.md and the 429
rate-limit facts of subtitle-file. Only the review found them, and Claude put them back.)

- Put this rule in the brief: "Keep every fact: a number, a date, a command, a path, a
  table row, an incident note. If you remove a sentence, list it in the report with one
  line why."
- In the review, read each `-` line of the diff. Find each removed fact in the new text
  or in the executor's list. Put back each fact that is in neither.

### 3. Run in the background

qwen, codex, or gemini:

```bash
python3 "${CLAUDE_SKILL_DIR}/scripts/code-run" exec --executor <qwen|codex|gemini> -C <worktree> --brief-file <brief> (--ticket <ID> [--kind feature|fix] | --no-ticket <reason>) [--size S|M|L] [--network]
```

Ready check (RIV-058). `code-run exec` calls `scripts/ready_check.py --dir <C>` before
it creates the run directory. Pass `--ticket <ID>` for ticket work (`manibari/rivendell`
requires `--kind feature|fix`; in repos with `kind_from_type`, the issue type decides
and a disagreeing `--kind` is ignored). Do not pass `--kind fix` for a later round of a
ticket that already finished a run with exit 0 in the same repo: `code-run` finds that
`summary.json` and passes `--started` so `waiting-limit` does not apply while other
checks still run (a failed run with non-zero exit is not a start). Pass `--no-ticket
<reason>` with a non-empty reason for non-ticket work such as a scout or an acceptance
run. In mode `enforce`, missing both options or a check failure stops the run. In mode
`warn`, `code-run` prints the warning on stderr and continues. The summary JSON records
`ticket`, `no_ticket_reason`, `repo`, and `kind`.

Cost record (ERP-3318, 2026-12-17). `--size` sets the recorded token budget: S 3M, M 6M (default),
L 12M; `--budget-tokens N` overrides it. The budget never stops a run. code-run appends a short
"Cost rules" block to the prompt (read a file once, no repeated tests, no sleep loops). `summary.json`
gets `size`, `budget_tokens`, `used_tokens`, `over_budget`, `over_reason` and `waste`
(`repeat_reads`, `repeat_tests`, `polls`, `reads_before_first_edit`, top paths and commands; no
command output). The scan is in `scripts/code_run_waste.py`. A brief of a module that had runs before
can start with a shared module context block (ChimesERP: `scripts/module_context.py <dirs>`), so the
executor does not explore the module again.

Run it with `run_in_background`. Do not poll. The command prints the run
directory first and a JSON summary last (exit, seconds, usage, error, changed
files). Run files are in `~/.local/state/sk/code-runs/<stamp>-<executor>-<dir>/`.
`--network` lets the sandbox reach a local database or dev server.
A watchdog samples the run every 10 s. The run is alive while, in the last
minute (`--idle-min 1`), codex wrote an event, its process tree used CPU (a
command runs, or the model streams; long thinking counts), or it received bytes.
For gemini the default is 3 min: through the gateway it often sends no bytes for
60 to 120 s before a long reply. (2026-11-03 to 11-05: 16 of 38 gemini runs stopped on
the 1 min limit; codex runs at the same time did not. The owner approved 3 min on
2026-11-05.) The summary records the limit as `idle_min`.
All three still for the limit is a stall: the watchdog stops codex and every
command it started, then continues once in the same worktree (`--retries 1`,
the brief plus a "read git diff first" note). The summary lists `attempts` and
`stalls`; `error` starts with `stalled:` or `timeout:` (90 min, `--timeout-min`)
only when the last attempt failed. A run that exits 0 and was not stopped has an
empty `error`; a codex error that it recovered from ("Reconnecting... 1/5") goes to
`warning`. (Before 2026-12-04 it went to `error`, and the live board showed 10
finished runs as 執行失敗.) The owner (2026-10-12): 15 min was too long,
time is money. Note: when codex waits on a long command it posts status lines,
which count as movement; the total limit still applies.

On a laptop, prefix the command with `caffeinate -i` so idle sleep cannot stop
the run. A closed lid on battery still sleeps the machine; tell the user to keep
it open. (2026-10-14: the Mac slept from 11:53 to 13:04 during a run; the
watchdog then reported a 2239 s stall and the round ended with no report.
`pmset -g log | grep -E 'Sleep|Wake'` shows such gaps.)

claude: call the Agent tool with `isolation: "worktree"`,
`run_in_background: true`, and the brief as the prompt. Do not do the work in
this session.

Long checks are background tasks too. Start a full test suite with
`run_in_background`, not with `nohup` or `&`. A detached process sends no completion
notice, and session cleanup can stop it. Do not start an executor round in a worktree
while a full suite reads that worktree. Start the round when the suite ends.

#### Several tickets at the same time: no fork

A `fork` subagent copies the whole conversation into each of its calls. In the
week of 2026-10-21, two ChimesERP sessions gave each ticket to a fork ("<ID> brief
and Codex run"). Each fork started with 270k to 620k tokens of context and made
47 to 85 calls. The 79 forks read 2.4 billion tokens: 57% of that week's usage.

- Write each brief in the main session. Start each qwen, codex, or gemini run from the
  main session with `code-run exec` in the background. Runs can overlap; each one
  has its own worktree.
- A lane that needs its own agent (the `claude` executor, or a long review) gets a
  fresh agent (`subagent_type` general-purpose or claude) with the brief path and
  the steps in its prompt. The brief holds everything the lane needs.
- Do the review gate (step 5) in the main session, one run at a time.

### 4. Read the result

Read the report (`last.md`, or the subagent result) and `summary.json`.
If `error` is set, report it to the user and stop. Then read
`git -C <worktree> status --short` and `git -C <worktree> diff --stat`.
For a diff of fewer than about 50 lines, read the full diff and skip step 5a.
Then look for the possible bugs of step 5a yourself, with the same five kinds.

### 5. Review gate (mandatory, every executor)

#### 5a. Evidence pass (read-only, a second executor)

Before you check the items, let a second executor collect the evidence for them.
The pass collects facts. It does not approve. Claude approves. The pass also runs at
night and in a batch. (2026-11-28 night, ChimesERP: 48 tickets merged with no evidence
pass. The next day the pass sent all nine tickets of one batch back for another round.)

| The code was written by | The evidence pass |
|---|---|
| gemini, qwen, or claude | Codex |
| codex | a new `codex exec`, not the session that wrote the code |

```bash
codex exec -s read-only -C <worktree> -o <scratchpad>/evidence-<slug>.md - < <scratchpad>/evidence-q-<slug>.md
```

Run it with `run_in_background`. The question file holds the brief path, the
base branch, and this request: "Read only. For each of the six items below, write
one row: item | evidence (`path:line`, a diff hunk, or a command output) | pass,
fail, or unknown. Do not run the full test suite. Write the test command.
Then list at most five possible bugs that the tests do not cover. Look for five
kinds: logic errors, edge cases (empty, zero, one, duplicate, time zone), error
paths, data written to the wrong place, and security (input checks, secrets,
permissions). One row each: `path:line` | the input or the case | why it fails |
evidence or guess. Write 「無」 when you find none."

The six items check that the executor kept to the brief. The possible bugs look
for errors that the tests do not reach. (2026-11-24: in 14 days and 148 sessions,
no review looked for bugs outside the tests.)

Then do the six items below with the table:

- Item 4 (tests): run the tests yourself, as before. The pass does not replace it.
- Open each `fail` and `unknown` row. Read the hunks that the row points to.
- Check a sample of the `pass` rows. Always check item 6 when the diff changes a
  test file.
- Open each possible-bug row. Confirm it (read the hunk, or run the case) or
  reject it with one reason. A confirmed bug is a defect for step 6.
- In the report, write which rows you checked yourself.

#### Screen first (before step 3)

A ticket that adds or changes a screen or a user flow does not go to an executor before the owner saw the target:
a mockup (the `mockup` skill) or before/after screenshots (inject the CSS on the real page), next to the reference
product. Write the approved reference in the brief. (2026-11-25, ChimesERP: in one afternoon the owner sent back the
expense tabs copied 1:1 from hr forms, trip forms side by side, pill buttons everywhere, and the calendar arrows:
「你有沒有搞清楚啊」. The manual reading page, shown first as before/after screenshots, passed in one round.)

#### 5b. The review items

Check each item (item 7 only for a screen change, item 8 only for a change of who sees what). Write the result
of each item in your report.

1. Scope: every changed file is in "Scope".
2. Guards: no change to conftest, fixtures, guards, skip markers, CI config, or
   mocks of a shared check. Search the diff for `skip`, `xfail`, `monkeypatch`,
   `mock`, and `return True`.
3. Language: user-facing strings are Traditional Chinese.
4. Tests: run the test command and the "Claude runs after review" commands
   yourself, outside the sandbox. Do not trust the executor report for this.
   Then run the cross-module tests of the repo, for every pull request, also a small one. Run
   them here, and again in step 6 after `origin/main` is merged into the branch: the guards (one writer, rounding, registered jobs,
   page inventory) and the recorded baselines that compare an API or a data flow with a stored
   text. Tests of the changed area do not include them. Put the command and its result in the
   review record. A repo keeps this list in one file with one command; until that exists, name
   the test files in the brief. (2026-12-25, ChimesERP: three merged pull requests broke five
   guards, and later one filter on a list API broke the recorded baseline. Each time only the
   full check before the deploy found it, and the deploy waited. ChimesERP ticket: ERP-3880.)
5. Claim versus fact: each claim in the report agrees with the diff and your test run.
6. Changed expectations: list each `-` line in an existing test that holds an
   expected value (`assertEqual`, `assert ==`, `expect(...)`). For each one, the
   brief must say that this behavior changes. If not, the executor made the test
   agree with a defect. Fix the code, not the test.
   (2026-10-08: Qwen changed an expected 5M to 4M. The code counted "no model"
   as a model. All tests passed.)
   A changed money amount (pay, tax, price, an invoice or expense total) also needs the
   owner's OK of the new value before the merge. Quote it in the review record.
   (2026-11-28, ChimesERP ERP-928: the brief said "no new money rule", but the tests
   changed the expected pay of a part month from 1290 to 1333. It merged with no OK.)
7. Screen (a ticket that changes a screen): screenshots at the target widths next to the reference in the
   brief. Check the user task's steps in order, alignment, spacing, corner radius, hierarchy, and every item of
   "Do not". Show the owner the screenshots with the result.
8. Permissions (a change of what a role sees or may do): sort each gate into one of three cases.
   - The role decides (an HR page, an admin page): the screen gates before any request.
   - The record decides (contacts of one deal, approvals of one quote): the screen calls the API as usual. On a
     403 only, it shows one grey line and hides the edit buttons. The screen cannot know this from the role.
   - Any other error (404, 5xx, network): the normal load error, never the permission text.
   Walk the changed pages with each affected role and count the 403 calls before and after.
   (2026-11-27, ChimesERP ERP-871: round 1 gated record-scoped blocks by role, so a 專案經理 lost contacts that
   the backend let them read. Only the role walk showed it.)

After an auto-fix in the review (`ruff --fix`, `eslint --fix`), read the diff of the
imports. `ruff --fix` removes an import that a module keeps only for its side effect,
for example a registry import. Keep such an import with `# noqa: F401`.
(2026-10-28, ChimesERP: `ruff --fix` removed the import that registered an approval flow.)

#### 5c. Cross review: the writer never reviews its own code, and each one says who it is

This section applies to every repo. Copy the exact comment, pull request, and commit layouts
from [references/review-form.md](references/review-form.md). Both the merge tool and the
nightly audit read those layouts. (2026-12-24: the audit read 19 Chimes-ERP pull requests;
16 had a review in another layout, so no tool could read it.)

Owner 2026-12-24 (RIV-055) 「我不可能自己合併驗收，這樣完全無法動作」
「所以後來才會走列點審查制」「驗收也走列點審查，通過就由 AI 關票」.
The owner reads the nightly audit and samples reviews and acceptances.
Neither merge nor close needs the owner's OK.

Owner 2026-12-23: 「Codex, gemini, claude, qwen 四人之間寫的要互審，並說明自己是誰(模型版本)」
「審查結果以留言貼在 issue 上」「未來如果別人寫的時候，也要確認對方是誰」.

- Who reviews whom (every repo): the reviewer is a different executor from the writer.
  When two executors write parts of one change (an executor wrote it, Claude changed it in
  the review), each writer's part needs a reviewer that did not write it. Two writers need
  two reviewers, each with its own comment. (2026-12-24, rivendell pull requests 62 and 64:
  codex and claude each wrote a part; only codex reviewed, and the part of codex had no
  review. The nightly audit found it after the merge.)

  | Written by | Reviewed by (default) |
  |---|---|
  | codex | claude |
  | claude | codex |
  | gemini | codex |
  | qwen | codex |

  Another pairing is correct when the reviewer is not the writer. The evidence pass of
  step 5a by a second `codex exec` collects facts; it is not the cross review of code
  that codex wrote.
- Writer identity: name the writer with its model in the commit message (`Written by: codex
  (gpt-6.3-astra, reasoning medium)`) and in the pull request ("Who wrote it"). Take the
  model from what the run printed, not from memory and not from a rule file. A config
  file and a `-m` option say which model was asked for; the run log says which model
  ran. For codex, the log of the run starts with `model:` and `reasoning effort:`
  (`stderr.log` or `events.jsonl` in the run directory). For claude, it is the model of
  the session (for example `claude-fable-5-2`). Give the reviewer the path of the run
  record in its question. When no record of the run exists, write `model unknown` for
  the writer and say which record was missing. (2026-12-23, rivendell RIV-049: Claude wrote "codex (gpt-6-sol)" in
  a commit, a pull request and three reports, from the rule in the global CLAUDE.md. The
  run log and `~/.codex/config.toml` said `gpt-6.3-astra`.)
- Reviewer identity: the reviewer states the model it runs on in the `Reviewer:` line
  ([references/review-form.md](references/review-form.md)). If it cannot tell, it writes
  `model unknown`; it does not copy a name from the table above.
- Confirmation of the writer: before the review, the reviewer confirms who wrote the code. It reads the commit
  message and the run record and repeats the writer and the model. When a person or an
  agent outside these four wrote the code, the reviewer names the git author and the
  GitHub login, and says that it could not confirm a model. An author that nobody can
  name stops the review: ask the owner.
- Form and verdict: follow [references/review-form.md](references/review-form.md) for the
  exact review comment, acceptance comment, pull request body, and commit lines. Only a
  full pass permits a merge. When a review requests changes, Claude confirms or rejects
  each required change on the failed lines, as in step 5a.
- Where to post: the main session posts the review; a read-only reviewer cannot. Post the full text,
  with the reviewer line and the verdict, as a comment on the pull request
  (`gh pr comment <n> --body-file <file>`) and as a comment on the ticket's issue
  (`gh issue comment <n> --body-file <file>`; where the tickets are not GitHub issues, on
  the ticket's record in the repo's tracker). Add the model from the run log when the
  reviewer wrote `model unknown`. Wait a few seconds between two comments: GitHub
  refuses comments that come too fast. Under the 2026-12-23 rule the owner read the review
  when closing the issue. A legacy review
  without items posts with a warning and cannot authorize a merge.

Repos with the `sk pr` helper (such as rivendell) can run and post GitHub reviews with
these commands. For a Codex review, include the writer's run record path in the focus file,
and read the log beside the output at `review.md.log`. For a Claude review, write
`review.md` directly. Use `sk pr post` for GitHub tickets to post either review:

    sk pr review --ticket "$ticket" --writer "$writer" --base origin/main --focus-file focus.md --out review.md
    sk pr post --ticket "$ticket" --pr "$number" --file review.md

### 6. Decide

Two lanes (owner 2026-12-23: 「請大家後續用 github 當標準版控，開發流程與 QA 基本上要走完全套」
「正式的晚上跑，hotfix 但沒碰到資料流或是權限的可以做區域審查完後上」). Both lanes use one pull
request per branch, the cross review of step 5c and the identity lines.

| Lane | Which ticket | Review | When |
|---|---|---|---|
| Full | a feature, and each change that touches the dataflow or permissions | the full development flow and the full QA | at night (`dev-night-shift`) |
| Fast | a hotfix that touches neither | a review of its own area (「區域審查」), then it can go | the owner named no time |

Confirmed by the owner (2026-12-23: 「兩點都對」):

- The dataflow is the schema and migrations, which table a change writes, an API or a
  field that another module reads, jobs, import and export, and money amounts.
  Permissions are login, roles, and who sees or does what.
- The changed files decide the lane, not the writer. When in doubt, use the full lane.

Claude's reading, not yet confirmed by the owner:

- A review of its own area means: the review gate of step 5b stays in full (scope, guards,
  language, tests, claims, changed expectations), and the tests are those of the changed
  area. What the fast lane leaves out is the earlier stages (requirement, design, mockup),
  the full QA run, and the wait for the night.
- The fast lane can merge in the day.

- All items pass: tell the user the result. Commit only if the user asks.
- Use one pull request per branch. Group tickets on one subject. Merge the whole branch.
  Owner 2026-12-26 「通常是多個 ticket 對到一個 branch」「如果是一對一，那我就不用 branch 了啊」「可以，改成每個 branch 一個 PR」.
  Proposal only: 5 tickets at most, one day at most. Give each schema change or hotfix its own branch.
  Review and accept each ticket separately. Give the branch one version. List all its tickets.
  Use feature if any ticket is a feature. Keep ChimesERP's own release flow until its own ticket changes it.
  Never push work, releases or snapshots to main.
  Former owner rule 2026-12-23: 「每張票走一個 PR，連到它的 issue，不再直接推 main」, then 「這太重要了，請務必讓所有目前在開發中的
  流程都要加入」. The global CLAUDE.md also recorded that rule. A ticket that is not merged yet
  follows the new rule now; a merged ticket is not done again. Where the tickets are not GitHub
  issues (a tracker in the product), the pull request names the ticket ID, and the review
  goes to the pull request and to the ticket's record in that tracker.
  If a repo has its own release command, keep its flow in step 6 until its own ticket changes it.
  The main session (Claude) does each step, in this order:
  1. Do the review gate of step 5b on the worktree (scope, guards, language, tests).
  2. Name each affected ticket in the commit. Include `Written by:` and the model. Push the branch.
  3. Open the PR. List one ticket per line, e.g. `Ticket: RIV-070, refs #94.` for GitHub. Describe changes, tests and writers with models.
     Include "Review: in the comments". Repeat `--ticket` for open, release and merge.
     Do not write `closes`, `fixes` or `resolves` before the issue number: GitHub would
     close the issue at the merge, before acceptance. Only the owner could close
     under the 2026-12-23 rule.
     For GitHub, this pushes and opens the PR (steps 2 and 3). Omit `--footer-file` without a footer.

         sk pr open --ticket "$ticket" --writer "$writer" --summary-file summary.md --tests "$tests" --footer-file footer.md

  4. Run step 5c for each ticket on the pushed branch. Post it (step 5c, last item).
     For a shared PR, put `Ticket: <ID>` directly below the reviewer identity.
  5. `Verdict: changes needed`: fix, commit, push, and run the cross review again on the
     new commits. The reviewer of a fix is not the writer of that fix.
     After two failed rounds, defer the failed ticket to the next branch. First split
     any commit that mixes passed and failed tickets. Start a new branch from main.
     Cherry-pick only the passed tickets' commits. Open a new PR and review that branch again.
  6. After all tickets pass, merge `origin/main` into the work branch to update VERSION.
     On a shared PR, exempt only verified clean merges of two parents. Push other merges
     with ticket IDs and writers. Repeat step 4 for affected tickets on each new commit
     unless local Git verifies that a `release: ` or `docs: ticket snapshot after ` commit
     changes only the files in step 7. Run the cross-module tests of step 5b item 4 on
     this tree. On failure, return to step 5. Then record the commit
     (`BASE=$(git rev-parse HEAD)`) and run the release on the branch
     (`scripts/release.py`), so the version, the changelog, the delivery and the ticket
     snapshot are commits of the same pull request. `scripts/release.py` runs the same
     PR review check as `sk pr merge` before writing anything and refuses if the open PR
     lacks passing reviews.
  7. The release commits are output of the script, not written code, so they get no
     cross review. Check them instead: `git diff --stat $BASE..HEAD` names only the files
     that the repo's release command writes (rivendell: VERSION, CHANGELOG.md, the
     deliveries ledger and TODOS.md). Any other file stops the merge.
  8. Push the branch and the tag, then immediately run
     `sk pr merge --ticket "$ticket" --pr "$pr"` (formerly `gh pr merge --merge`).
     Use `--dry-run` to inspect the checks (exit 0 on pass, 1 on failure). It works in any repo from the current
     directory, using that repo's ticket pattern in `scripts/gate-repos.json` (or `[A-Z][A-Z0-9]*-\d+` when unlisted).
     For one ticket the PR body must have a `Ticket: <ID>` line, or a `refs #<n>` line with the ticket ID in the first 10 lines. Each writer needs a different executor
     to review their part. Two writers on one ticket need two distinct reviewers. Each reviewer's
     latest review for that ticket must pass after its last non-exempt commit. Then update the local main from origin. If main moved
     between the release and the merge and GitHub reports a conflict, stop and tell the
     user. If an unmerged branch already has a version not in `origin/main` and a product
     file changed after that tag, `scripts/release.py` can tag a newer version that
     supersedes the unshipped one (marking the old delivery `not_shipped` and keeping the
     old tag untouched). Once a version is in `origin/main`, only an acceptance return
     (`status:in-progress`) allows a new version.
- A small defect: fix it yourself and say what you fixed.
- A larger defect: give the same executor one fix round with a new brief that
  lists the findings. If the second round fails too, stop and ask the user
  which executor to use next.
- A lane never pushes to main, never restarts a shared server, and never records a
  merge approval. This applies to an executor and to a fresh agent. Under the former rule, a merge approval
  quoted the user's words about these tickets, from this decision. An older quote
  about other tickets did not count. (2026-10-26, ChimesERP: a background lane pushed
  to main, restarted the dev site, and recorded its own approval with a quote from the
  day before.)
- (Before 2026-12-23 the merge was local and went to main by a push. The flow above
  replaces the push; the versioning rules below stay.) The 2026-12-23 rule required owner approval. After the itemized review passes, do the merge flow of `spine-versioning` ("The
  merge flow for one branch"): each ticket to `review`, one new version, the release record,
  the blueprint, generated data, then push the work branch and merge through the pull request. (2026-10-28 to 11-01: ChimesERP and TWstock
  merged tickets with no new version, and the developer pages disagreed.)
- Write the review record in the body of the merge commit, so that git keeps who
  checked the ticket and how. When the ticket merges through a PR, put the same
  block in the PR body. (2026-11-24: the result was only in the chat and in a
  temporary folder, and most repos merge with no PR.)

      Review (agent-code-dispatch step 5):
      - Executor: codex. Evidence pass: codex (a new exec).
      - Items 1-6: pass. Item 6: no expected value changed.
      - Claude checked: item 4 (ran the tests), rows 5 and 6, 2 of 4 pass rows.
      - Possible bugs: 3 listed; 1 confirmed and fixed (app/x.py:42), 2 rejected.
      - Tests: <command> -> <result>
      - Fix rounds: 0

- After the push and branch merge, remove the branch worktree and its local branch with
  `~/.claude/skills/session-away-guard/scripts/worktree_rm.py --branch <path>` (`sk worktree rm`). It keeps a
  worktree that a process uses or that has uncommitted tracked changes, and a branch that main does not hold.
  It does not stop for a confirmation (owner 2026-11-29 「改成不跳確認」); `git worktree remove --force` in a
  command that reads its path from `$(...)` does. Delete the remote branch if it was pushed. (2026-11-23,
  ChimesERP: 305 worktrees used 91 GB of a disk with 91 GB free; the owner: 「清」.)
- A worktree that other worktrees use (they link their `.venv` or `node_modules` to it,
  or scripts load tools from it) is a shared environment, not a lane. Put an empty
  `.worktree-keep` file in it and add `.worktree-keep` to `.git/info/exclude`.
  `sk clean --worktrees` (each Sunday in `sk maintain`) removes a worktree with no changed
  file that was idle for 3 days and keeps its branch. It keeps a worktree with
  `.worktree-keep` and one that a different worktree links into. Git ignores `.venv` and
  `node_modules`, so "no changed file" does not mean "nobody uses it". Before a rule
  deletes something, find who reads it. (2026-12-23, ChimesERP: the first run of the rule
  removed `claude-merge-1031`, the `.venv` and `node_modules` of every lane, and
  `claude-manual-steps`, the Playwright of 32 QA scripts. All lane tests, two runs and one
  gate failed. No commit was lost.)

### 6b. Acceptance

After release, an executor who wrote no part of the ticket checks each acceptance
criterion. Use the step 5c item format with unique item names, one per criterion. Start the
file with `Acceptor: <executor> (<model>)` and end it with `Acceptance: pass`
or `Acceptance: fail`. If any criterion cannot be judged, use the
[open item reasons and verdict rules](references/review-form.md#2-acceptance-comment)
to decide when to end with `Acceptance: open`. Run `sk tickets accept RIV-NNN --file acceptance.md --pr N`.
Omit `--pr N` only when the delivery records the writers. The ticket must be open,
in review and versioned. The tool posts the evidence. On pass it closes as completed.
On failure it returns the ticket to in-progress. Fix and repeat the review.

### 6c. One table for the owner's tickets

Owner tickets (a hotfix or a system change that the owner asked for) are due the same day. Keep
them in one table from the request until production:

| Ticket | State | Next step | Who does it | Due | Checked at |
|---|---|---|---|---|---|

- One session keeps the table. Each row names one session or the owner for the next step, and
  a clock time. "Waiting" with no name and no time is not a state.
- Check each row every 2 hours against the source: the pull request, the ticket and its files,
  the version on production. Write the time of the check.
- Before you write "waits for X", open X and see that it is not there. (2026-12-25, ChimesERP:
  a report said that three tickets waited for sketches. The sketches existed; only the
  attachment was missing.)
- A row past its time: do the step now, give it to another executor within the rules, or tell
  the owner the reason and a new date on the same day.

### 7. Report to the user (Traditional Chinese)

Result first. Then the executor, the six review items, time, tokens, and the
defects found. Also write: scout yes or no, the evidence-pass executor, the rows
you checked yourself, the possible bugs (listed, confirmed, rejected), and the
number of fix rounds. (Trial to 2026-11-30: these
numbers and the weekly quota of both sides decide if the scout and the evidence
pass stay.)

## Commands

```bash
CR="${CLAUDE_SKILL_DIR}/scripts/code-run"
python3 "$CR" exec --executor <qwen|codex|gemini> -C <dir> --brief-file <file>
                  [--ticket <ID> [--kind feature|fix] | --no-ticket <reason>]
                  [-m <model>] [--network] [--idle-min 1 (gemini 3)] [--retries 1]
                  [--timeout-min 90] [--all-skills]
# Skills not in scripts/executor-skills-keep.txt are off for the run (about 1.6K tokens
# less per request, 2026-11-23). --all-skills keeps every skill for one run.
python3 "$CR" proxy start|stop|status     # GMI proxy for qwen
python3 "$CR" key-check                   # GMI key for qwen
sk ready <TICKET> [--repo owner/name] [--dir <path>] [--kind feature|fix] [--started] [--json]
```

Where rivendell's `sk` is installed, `sk code <args>` runs the same script.
`--executor` has no default: the default lives only in the CLAUDE.md rule. The
proxy starts on the first qwen run and keeps running; stop it with `proxy stop`. A qwen run uses
`CODEX_HOME=~/.codex-qwen`, so `/tokens` counts it under the Qwen source.

## Files

- `scripts/pr_rule_hook.py`: blocks direct pushes to the default branch in all repos.
  Each entry in `scripts/gate-repos.json` sets a repo's `ticket` pattern and gated `actions`
  (`merge`, `close`, `approve`); the legacy list form gates all three. For `close` outside
  rivendell, the hook directs the user to that repo's own acceptance tool (`sk tickets accept`
  is rivendell only). For one ticket, both merge and acceptance with `--pr` require a PR body line like
  `Ticket: RIV-055, refs #68.`, or a `refs #<n>` line with the ticket ID in the first 10 lines.
- Repo-level `scripts/pr_flow.py`: runs `sk pr open` (rivendell only), `sk pr review`,
  `sk pr post`, and `sk pr merge` in the current repo.

- `scripts/code-run`: launcher (executor choice, proxy lifecycle, run directory).
- `scripts/qwen_codex_proxy.py`: Responses-stream shim for GMI. Tests:
  `python3 -m unittest qwen_codex_proxy_test` in `scripts/`.
- `scripts/code_run_liveness.py`: the watchdog's signals (events, process-tree CPU,
  bytes received). Tests: `python3 -m unittest code_run_liveness_test` in `scripts/`.
- `scripts/set-gmi-key.command`: stores the GMI key in the Keychain.
