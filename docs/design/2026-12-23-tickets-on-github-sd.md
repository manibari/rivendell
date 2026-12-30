# RIV-049 Tickets on GitHub issues: system design

Date: 2026-12-23. Owner decision: 「GitHub issue 當唯一來源」 (rivendell only).
This document replaces, for rivendell, the rule "the tracker file is the source" of `spine-roadmap`.

## Why

- 19 of 47 tickets waited for acceptance, the oldest for three weeks. Nothing showed the queue to the owner.
- GitHub shows the queue, sends a notice, and lets the owner accept a ticket on the phone.

## Decisions

| Subject | Decision |
|---|---|
| Source of a ticket | One GitHub issue in the repo of `git remote get-url origin`. No other writable copy. |
| Ticket ID | `RIV-NNN` stays. Commits, changelog and deliveries cite it. The issue number is not the ID. |
| Issue title | `RIV-NNN SLUG: <English title>` |
| Issue body | Line 1: `zh: <中文標題>`. Then `module: <blueprint module>`, `version: <x.y.z or ->`, then the note. |
| Status | open issue with no status label = open. Label `status:in-progress`. Label `status:review` = 待驗收. Closed as completed = done. Closed as not planned = dropped. |
| Acceptance | The owner closes the issue. No tool and no agent closes an issue as completed. |
| Module | Label `module:<id>`. |
| New ID | The highest `RIV-NNN` in all issue titles (open and closed) plus 1. |
| `TODOS.md` | A generated snapshot. Its first lines say: 「快照；以 GitHub issues 為準」 and the time. Only `tickets.py export` writes it. |
| Deliveries | `docs/development/deliveries.md` stays in Git. `sources` names the issue URL. `verified_on` is the date the issue was closed; `tickets.py sync-accepted` sets it. |
| GitHub not readable | The command stops with exit 2 and says "tickets not readable". It never uses the snapshot as the source. |

## Parts

| Part | File | Does | Does not |
|---|---|---|---|
| Ticket client | `scripts/tickets.py` | `list`, `show`, `new`, `set-status`, `export`, `sync-accepted`, `import-todos` | close an issue as completed |
| GitHub access | `gh` CLI, called from one function `gh_json()` | every read and write of issues | — |
| Release | `scripts/release.py` | reads the ticket from `tickets.py`, sets `status:review`, comments the version on the issue, writes VERSION, CHANGELOG and the delivery | edit `TODOS.md` by hand |
| Entry | `bin/sk tickets <subcommand>` | calls `scripts/tickets.py` | — |

Only writer of issue state: `scripts/tickets.py`. Only writer of `TODOS.md`: `tickets.py export`.

## Flow

1. New work: `sk tickets new --slug S --title T --zh Z --module M --body-file <file.md> [--note N]` checks the form, creates the issue, and prints `RIV-NNN` and the URL (`sk tickets form` prints the empty form).
2. Work starts: `sk tickets set-status RIV-NNN in-progress`.
3. Merge: `release.py --ticket RIV-NNN ...` sets `status:review`, comments `released in x.y.z (<commit>)`, then runs `export`.
4. Owner closes the issue on GitHub.
5. `sk tickets sync-accepted` (nightly in `sk maintain`) sets `verified_on` on each delivery whose tickets are all closed as completed, then runs `export`.

## Migration (one time, `import-todos`)

- Reads each ticket line of the old `TODOS.md`. `--dry-run` prints the issues it would create and changes nothing.
- `[ ]` → open. `[~]` → `status:in-progress`. `[r]` → `status:review`. `[x]` → created, then closed as completed with the comment "accepted before the migration, see the note". `[-]` → closed as not planned.
- Skips a ticket whose `RIV-NNN` is already in an issue title, so a second run adds nothing.
- The closing of `[x]` tickets in the migration is the one case where the tool closes as completed; it copies an acceptance that the owner already gave.

## Not in this ticket

- The 開發進度 page reads the snapshot or the API. It has no code today.
- GitHub Projects boards, milestones, issue templates.
- Other repos. Their tickets stay where they are.

## Risks

- The repo is public. A ticket note is public text, as `TODOS.md` already is. Do not put a customer name, a key or an amount of a customer in a ticket.
- The GitHub API has a rate limit. `list` uses one paged call, not one call for each ticket.
- Two sessions that create a ticket in the same second can get the same ID. `new` reads the IDs again after the create and stops with an error if two issues have the same ID.
