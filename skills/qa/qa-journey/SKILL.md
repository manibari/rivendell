---
name: qa-journey
loop: dev
pdca: check
description: >
  Persona-driven journey QA — simulate a REAL user (with limited knowledge and patience)
  completing an end-to-end task through the UI, and report UX friction, not bugs.
  The simulated user may only act on what is visible on screen (no direct URL jumps),
  and every violation is logged to a friction ledger (WIRING_GAP / LOST / DEAD_END /
  CONTEXT_LOSS / UNLABELED). Orthogonal to gstack-qa: gstack-qa answers "does each
  feature work", qa-journey answers "can a human actually get through the flow".
  TRIGGER when: user says "/qa-journey", "旅程測試", "走一遍使用者流程", "模擬使用者",
  "UX 體驗測試", "persona QA", or complains that QA feels like a disconnected feature
  checklist; also after a user-flow diagram exists and needs live validation.
  DO NOT TRIGGER when: hunting functional bugs page-by-page (use gstack-qa / qa-only),
  writing test code (use qa-testing), planning test cases from a diff (use qa-planner),
  or designing the flow diagram itself (use user-flow).
when_to_use: when a web app needs end-to-end UX validation through a persona's eyes — task completion, navigation wiring, and friction measurement rather than functional bug hunting
version: 1.2.0
tags: [quality, ux, journey, persona]
languages: all
user_invocable: true
---

# QA Journey — Persona-Driven Journey Testing

Functional QA tests **nodes** (does each page work). UX dies on the **edges** (can the
user get from step A to step B without getting lost). This skill walks the app as a
specific persona with a specific task, under constraints that force human-like
navigation, and produces a **friction report** — a measurable account of where a real
user would get stuck.

**Announce at start:** "I'm using the qa-journey skill to walk this flow as [persona]."

## Why the constraints matter (read this before running)

An agent that has read the codebase navigates by omniscience: it jumps straight to
`/invoices/new` because it knows that route exists. A real user cannot do that — they
can only click what the UI shows them. Every time you are *forced* to cheat (jump a
URL, guess a hidden route), you have found a **wiring gap**: a step the product never
connected for the user. The cheat ledger IS the UX report. Do not avoid cheating by
being clever; cheat when stuck, and **record it**.

## Step 0 — HARD GATE: load persona + journey (do not skip)

1. **Persona card**: look for `docs/personas/*.md` in the target project.
   - Found → Read the card. Use ONLY its **rule layer** (規則層) to drive behavior;
     the narrative layer is background color, not instructions.
   - Not found → create one now from
     [references/persona-card-template.md](references/persona-card-template.md).
     Ask the user 3 things (who is the user, what task, how tech-savvy) and fill the
     rule layer with concrete values. Save to the target project's `docs/personas/`.
2. **Journey source**: look for `docs/flows/*.md` (user-flow Mermaid diagrams).
   - Found → the happy path of the relevant flow becomes the journey's expected route.
   - Not found → derive a one-line task journey from the persona's goal. Note in the
     report that no flow SoT existed (that itself is a finding).
3. **Entry point + completion check**: from the persona card. If the card lacks a
   verifiable completion check, stop and fix the card first — "walked around a bit"
   is not a journey.

## Step 1 — Compile the persona into run rules

Translate card fields into the session's operating rules. The card is data; this table
is the compiler:

| Card field (rule layer) | Becomes |
|---|---|
| 目標 (task language) | The ONE task to complete; completion check = pass/fail |
| 知識邊界: 不知道 | Forbidden actions (typically: direct URL nav, internal feature names in search) |
| 耐心閾值 | Numeric triggers for LOST / DEAD_END events |
| 在乎什麼 | Severity weighting when scoring friction events |

Baseline constraints (apply regardless of persona, unless the card overrides):

- **Entry point only**: navigate directly to the entry URL once. After that, every
  navigation must originate from a visible, clickable element on the current screen.
- **No source peeking**: do not consult the codebase, sitemap, or route files during
  the walk. What the screen shows is all you know.
- **Carry state**: you have a memory of what you did ("I just created invoice #123").
  If a later step can't find earlier output, that's a CONTEXT_LOSS event, not a retry.

## Step 2 — Walk the journey, keep the ledger

Use the browser harness (`/gstack-browse` if available, otherwise Playwright/headless
Chrome directly). At each step: screenshot, decide as the persona would, act, record.

Ledger event types:

| Event | Definition | When to record |
|---|---|---|
| `LOST` | Couldn't find the entry to the next step within patience threshold | After N failed scans of the screen (N from persona card, default 2) |
| `DEAD_END` | Gave up on a path; no visible way forward or back | After patience exhausted (default 3 attempts); then allowed ONE cheat to continue |
| `WIRING_GAP` | Forced to jump a URL / use out-of-persona knowledge to proceed | Every single cheat, no exceptions — this is the核心 metric |
| `CONTEXT_LOSS` | Output of a previous step not reachable/visible in the current step | e.g. created a record, next screen can't find it |
| `UNLABELED` | Acted on an element only because of prior knowledge — its label alone would not have told a new user what it does | Judgment call; screenshot required |

Each ledger entry: step number, screen (screenshot path), what the persona was trying
to do, what happened, event type. Functional bugs found along the way (500s, broken
buttons) go in a separate list — they are gstack-qa territory, report them but do not
let them dominate the friction narrative.

A task that hands off to another role (submit, then approve, then notify) ends only when the last role acts.
Switch to each role and walk it to the end; record who saw what at each hand-off.
(2026-11-27, ChimesERP: a leave request reached the approver's inbox. Only walking the approval showed that a
notify-only step looked like a signature.)

## Step 2a — Measure, do not only look

A walk finds the friction a person feels. It misses defects that a screenshot hides: a list under the next field, a
caret that jumps, a file drop that the page ignores, an error 1700 px above the button. Measure them with the shared
probes in `scripts/probes/` (usage, config, and the table of kinds: [references/probes.md](references/probes.md)):

- `page-probes.cjs` visits every route as each role, at 1440 and 375 px, and writes one JSON line per finding with a
  crop. With `--interact` it opens lists, types in the middle of fields, drops a file, and presses submit on empty
  new-record forms.
- `journey.cjs` runs a role-day script (steps, clicks, scrolls, screenshots) so the same day can be repeated after
  each release.
- `dead-links.py` checks every literal in-app link against the routes (Next.js app router).

Calibrate before you trust a kind: after any probe change, run `tests/probes.browser.test.mjs` (each kind has a
known-bad and a known-good page). Open the crops of a kind that had a false positive before you open a ticket for it.
(2026-11-27, ChimesERP: 189 routes x 4 roles; five tickets came from probe findings; six false-positive patterns
were found and fixed: the End key on macOS, fast typing, numeric fields, horizontal scroll rows, a drop zone far up the
tree, a pan/zoom canvas.)

## Step 2c — Compare with the system it replaces, and find what you sent

A page that loads and has its buttons can still be wrong. When the product replaces another system (a port), the old
system is the reference. Do these before you report "no bugs".

1. **Field parity.** For each ported form, one table: old field (label, required, rule) | new field or 「缺」. Let a
   read-only executor read both repositories; open a sample of its `path:line` rows yourself.
2. **Function parity.** List every page of the old system (each `page.tsx` or route). For each: who uses it, the new
   page or 「缺」, how a person reaches it from the new home (menu path, or 「只能打網址」), and missing flow steps
   (who approves, reply, notify, calendar, export, print). Check each 「缺」 yourself: a page may exist under another
   name or only in another deployment.
3. **Tabs land where they say.** The `tabProbe` of `page-probes.cjs` clicks each tab of a tab bar and checks that the
   page marks the same tab current. A row of shortcuts marks nothing, so the probe skips it.
4. **Seed each flow first.** A role with no trips never opens a trip page. Before a role day, create the records the
   day needs (through the API as that role) and approve them as the approver role.
5. **Submit, then find it.** Each role day ends with: find each record this role sent (my list of the area, 我送出的,
   the approver's inbox) and check that the row says what it is (purpose, date), not only the form name.

6. **Check each save.** A click on 儲存 or 送出 passes even when the form refuses to save. Follow each save with an
   `expect` on the result page (the new record's name), so a refused save fails the step. (2026-11-28: the sales day
   showed 建立商機 as passed for two runs; the form had refused it because 業態 was empty.)

7. **A flow that crosses roles through approvals: write a scenario script.** API calls in order, one PASS or FAIL
   line per check, and the ticket that covers each known defect. It reruns in seconds after each fix and shows which
   tickets still fail. Keep the screens covered by the role days and the crawl. Helpers: `scripts/scenario/scenario.py`
   (`call`, `check`, `summary`; see its README). (2026-11-28, ChimesERP: procure to
   pay, leave, and the monthly expense report: 18 of 25 checks pass, the 7 failures name 5 open tickets.)

(2026-11-28, ChimesERP: six role days passed; the owner found in one minute that the 費用報支 tab jumped to this
month, the expense report missed ten hr fields, and 1 對 1 went to HR instead of the manager. Steps 1 to 5 then found
the domestic trips missing from the trip list, three identical request summaries, and nine missing hr functions.)

## Step 2b — Keep the app up for the whole walk

A journey (or a batch of acceptance journeys) can run for many minutes. The app must
stay up the whole time, and a crash mid-walk must not cost you the steps already done.

1. **Start in the background, log to a file.** Launch the server / worker with Bash
   `run_in_background`, stdout and stderr redirected to a log file with line-buffered
   output (e.g. `PYTHONUNBUFFERED=1`) — buffered output shows nothing when you look.
2. **Wait with Monitor, not a hand-rolled loop.** Use Monitor with an until-condition
   (port listening, health endpoint 200, a "ready" line in the log). Do not write
   `while ...; do sleep` polling or foreground sleeps.
3. **Crash mid-walk → stop, restart, resume.** If a step errors because the app died or
   hung: TaskStop the background task, clear stray processes on its port
   (`lsof -i :<port>`), restart via step 1, and resume from the last ledger step — do
   not restart the whole journey. Log the crash in the functional-bugs list.
4. **One screenshot per step, numbered.** Save as `<NN>-<step>.png` in one directory
   so the journey log can link each step to its evidence.
5. **Several journeys = a checklist with a denominator.** When validating N journeys
   against a work package's acceptance criteria, mark each one pass / fail / not run,
   with its screenshot, and report `passed/N`. A journey that did not run is 未判讀,
   never counted as passed.
6. **Clean up.** At the end, TaskStop everything you started and confirm the ports are
   free — stray uvicorn / worker processes break the next session.

## Step 3 — Friction report

Write to `reports/qa-journey-<flow>-<persona>-YYYY-MM-DD.md` in the target project
(or print inline for interactive runs). ALWAYS use this structure:

```markdown
# Journey Report: <task> as <persona>
- Completion: DONE / ABANDONED at step N (completion check: pass/fail)
- Steps taken: N (expected from flow SoT: M)
- Friction score: X events — WIRING_GAP n / LOST n / DEAD_END n / CONTEXT_LOSS n / UNLABELED n

## Wiring gaps (接線 backlog — highest value section)
每個 WIRING_GAP 一條：從哪個畫面、想去哪、為什麼過不去、建議接線（入口/導引/預設值）

## Journey log
逐步：screenshot + persona 內心話（我在找什麼、我點了什麼、為什麼）

## Functional bugs (hand off to gstack-qa / fix flow)
```

The wiring-gap section is the deliverable: it maps 1:1 to "缺的不多，是沒串" work items
— each gap is a candidate lever: wire existing parts together before you build new ones.

## Step 4 — Regression across releases

Journey definitions (persona card + flow) live in the target repo and are stable
across releases. Re-running the same journey after changes gives comparable friction
scores. When re-running, diff against the previous report: gaps closed, gaps opened,
step count delta. A UX regression = friction score went up on an unchanged journey.

## Boundaries

- One path per run, by design. To know whether each control of the whole system is tested,
  and how many are not, use `qa-feature-tree`.
- This skill does not fix anything — report only (like qa-only). Fixes route to the
  normal implement → gstack-review pipeline, using the wiring-gap backlog as input.
- Persona cards are product assets owned by the target project (`docs/personas/`),
  not by this skill. This skill only ships the template.
- Future consumers of the same persona card (user-flow role branching, agentic-worker
  prompts via agent-persona) read other projections of the card — do not overwrite
  sections you don't own.
