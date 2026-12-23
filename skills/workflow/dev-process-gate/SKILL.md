---
name: dev-process-gate
loop: dev
pdca: plan
description: >
  Enforce development workflow: requirement → user-flow → wireframe → mockup → development → QA testing.
  TRIGGER when: user asks to build a feature, create a page, or implement UI functionality
  without providing requirements or design artifacts first, OR when development is complete
  and no tests have been written yet.
  DO NOT TRIGGER when: requirements/flows already exist and tests are written, or task is
  a bug fix, refactor, CLI tool, or backend-only change with no UI.
tags: [meta]
version: 1
source: manual
user_invocable: false
---

# Development Process Gate

Ensure the team follows the design-first workflow before writing code.

## Workflow Stages

```
0. Demand          1. Requirement  →  2. User Flow  →  3. Design           →  4. Mockup           →  5. System Design    →  6. Development                              →  7. QA           →  8. CI/CD
   /gstack-            /requirement      /user-flow     /gstack-design-        /mockup →               /system-design          /planning-with-files →                       /gstack-qa          /ci-pipeline
   office-hours                                         consultation +         /gstack-design-html                             /gstack-plan-eng-review →                    /qa-dataflow
                                                        /gstack-design-                                                                        /agent-code-dispatch
                                                        shotgun
```

## Instructions

When the user requests a new feature or page, check what artifacts exist before proceeding.

### Step 1: Detect Existing Artifacts

Look for these in the current project:

| Stage | Look for | Location |
|-------|---------|----------|
| Demand validation | Office-hours design doc | `docs/design-*.md` |
| Requirement | User stories, acceptance criteria | `docs/requirements/` |
| User Flow | Mermaid flowcharts, screen inventory | `docs/flows/` |
| Design | Design consultation + shotgun outputs | `docs/design/` |
| Mockup | Finalized static HTML | `docs/mockups/` |
| QA Testing | Test files matching the feature | `tests/`, `__tests__/`, `*Tests/` |

Also check if the user mentioned or linked any of these in their message.

### Step 2: Report Status & Guide

Report what's missing and suggest the next step:

**If no office-hours design doc and feature is new:**
> Before writing requirements, let's validate the "why".
> I'll run `/gstack-office-hours` to check demand reality and narrowest wedge.

**If no requirement:**
> Before building, let's define what we're building.
> I'll use `/requirement` to create user stories and scope.

**If requirement exists but no flow:**
> Requirements look good. Let's map the user journey next.
> I'll use `/user-flow` to create a flowchart.

**If flow exists but no design direction:**
> Flow is defined. Let's align on design system and brand before sketching.
> I'll use `/gstack-design-consultation` to set direction, then `/gstack-design-shotgun` to generate variants.

**If design direction exists but no finalized mockup:**
> Design direction is set. Let's lock the static layout.
> I'll use `/mockup` → `/gstack-design-html` to produce finalized HTML.

**If all design stages complete but no system design (`docs/design/*-sd.md`):**
> The screens are settled but the system isn't. Before task breakdown I'll use `/system-design`
> to lock the data model, module boundaries, interface contracts, and the target 功能關係圖.
> When this feature touches schema / cross-module handoff / a new store, do not skip this
> stage on your own initiative. Skip it only when the user says so (owner decision 2026-11-16).
> Small internal-logic changes: `/system-design` Step 0 will mark it Skip and say why.

**If system design exists but no implementation plan:**
> Design artifacts are ready. Let's plan the implementation.
> I'll use `/planning-with-files` → `/gstack-plan-eng-review` (and `/gstack-plan-design-review` for UI tasks).

**If an implementation plan exists but no code yet:**
> The plan is ready. I'll give each ticket to an executor with `/agent-code-dispatch`.
> The executor writes the code in its own worktree. I review each result before you get it.
> The default executor is a rule in `~/.claude/CLAUDE.md` (開發分工).

**If development is complete but no tests:**
> Implementation looks done. Before we call it finished, let's verify it works.
> I'll use `/gstack-qa` for headless browser flow tests and `/gstack-design-review` for visual consistency.

Specifically check:
1. **Acceptance criteria coverage** — each criterion in the requirement should have at least one test
2. **UI behavior tests** — key user interactions from the user-flow should be tested (use gstack-qa for web, XCUITest for iOS)
3. **Unit tests** — core logic added during development should have unit tests

**If all stages complete including tests but no CI:**
> Tests look good. I notice this project has no CI config (`.github/workflows/`).
> Consider running `/ci-pipeline` to generate a GitHub Actions workflow.

This is a suggestion, not a hard gate — skip if the user is not interested.

**If all stages complete including tests:**
> Feature is complete with tests. Ready for code review.
> Run **gstack-review** for a final check if desired.

### Step 3: Respect Overrides

If the user explicitly says to skip a stage (e.g., "just code it", "skip wireframe"), comply but note:

> Skipping wireframe stage as requested. You can always revisit with `/user-flow`.

Do NOT block the user — this is guidance, not a hard gate.

### Why the early stages matter

A feature that ships with no written rules comes back as many small fix tickets. In
ChimesERP (2026-12-09 to 12-22) four modules had 76 to 183 fix commits each and 4 to 10
feat commits. Each fix was one rule that nobody wrote before the build: a state, a role,
an error path, an edge value. `spine-roadmap` rule 8 has the numbers and the measure.

### When NOT to Gate

Skip this check entirely for:
- Bug fixes and patches
- Refactoring or code cleanup
- CLI tools, scripts, configs
- Backend-only changes with no UI
- Tasks where the user provides complete specs in their message
