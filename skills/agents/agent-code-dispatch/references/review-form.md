# Review and Identity Forms

These forms apply to every repo.
Both the merge tool (`scripts/pr_flow.py`) and the nightly audit (`scripts/rule_audit.py`) read these exact layouts.
(2026-12-24: the audit read 19 Chimes-ERP pull requests; 16 had a review in another layout, so no tool could read it.)

Valid executor names: `codex`, `gemini`, `claude`, `qwen`.

## Shared Item Rules

These rules apply to both the cross review comment and the acceptance comment (`parse_form` and `EVIDENCE` in `scripts/pr_flow.py`).

- Put the identity line first. Do not put a heading, a list marker, or prose before it.
- The optional second line is `Ticket: <ID>`. It must match the ticket under review or acceptance.
  Require it for each review on a PR with several tickets. Keep it optional for acceptance.
- After the identity and optional ticket, put only items before the ending line. Do not add headings, prose, or dividers. Put any writer confirmation inside an item line.
- Format each item line as `- [pass] <item> — <evidence>` or `- [fail] <item> — <evidence>`.
- Use the long dash (`—`, U+2014) with one space on each side (` — `). Do not use `-`, `--`, or `–`.
- Use lowercase `pass` or `fail` inside the brackets.
- Keep every `<item>` name non-empty and unique (case-insensitive). Do not repeat an item name.
- Include valid `<evidence>` on every item line. At least one of these three must appear after ` — `:
  - A path with a line number (for example `scripts/pr_flow.py:32`).
  - Non-empty text in backticks (for example `` `python3 -m unittest scripts/pr_flow_test.py` ``). Empty or space-only backticks do not count.
  - A filename with an extension (for example `review-form.md`).
- Put the ending line last. Do not add prose or a bullet list after it.
- Put required changes on the `[fail]` lines. A passing ending cannot contain any `[fail]` line.

## 1. Cross Review Comment

Rules (`parse_form(text)`):

- First line: `Reviewer: <executor> (<model>, <reasoning level if it has one>)`. Use one valid executor name, a space, and a non-empty model inside parentheses.
- Keep the full 40 or 64 hex digits from `sk pr form` or `sk pr review` on the Commit line after Ticket (after Reviewer if Ticket is absent).
- Five required item names (case-insensitive): `scope`, `guards`, `tests`, `claims`, `possible bugs`. Extra unique items are allowed.
- Last line: `Verdict: pass` or `Verdict: changes needed`.
- Only a full pass permits a merge.

Template:

```markdown
Reviewer: <executor> (<model>)
Commit: <full hash from the generated form>
- [pass] scope — <evidence>
- [pass] guards — <evidence>
- [pass] tests — <evidence>
- [pass] claims — <evidence>
- [pass] possible bugs — <evidence>
Verdict: pass
```

Correct example:

```markdown
Reviewer: codex (gpt-6.3-astra, reasoning medium)
Commit: <full hash from the generated form>
- [pass] scope — Confirmed writer claude (`claude-fable-5-2`). Only `SKILL.md` and `references/review-form.md` changed.
- [pass] guards — Item parser rules match `scripts/pr_flow.py:32`.
- [pass] tests — `python3 -m unittest scripts/pr_flow_test.py` passed.
- [pass] claims — Refused layouts match `scripts/pr_flow.py:51` and `scripts/pr_flow.py:67`.
- [pass] possible bugs — No heading or prose sits before `Reviewer:` or after `Verdict:`.
Verdict: pass
```

Refused layouts:

| Layout | Reason the tool refuses it |
|---|---|
| `## Cross review` before `Reviewer: ...` | First non-empty line does not start with `Reviewer:`. |
| `- Reviewer: Claude Fable 5.2 (claude-fable-5-2)` | List marker before `Reviewer:`, and spaces before `(` fail the identity pattern. |
| `Reviewed by: codex read-only` | Wrong prefix and missing `(<model>)`; must start with `Reviewer: <executor> (<model>)`. |
| `Reviewer: claude (claude-fable-5-2)` then `Verdict: pass` with no item lines | Missing all five required items. |
| `- [pass] scope - review-form.md` | Short hyphen `-` instead of long dash with spaces (` — `). |
| Only four items (missing `possible bugs`) | Missing a required item (`scope`, `guards`, `tests`, `claims`, `possible bugs`). |
| Two `- [pass] tests — ...` lines | Repeated item name (`tests`). |
| `- [pass] scope — looks good` | No valid evidence (`path:line`, backticks, or filename with extension). |
| `- [fail] tests — failed in pr_flow_test.py` with `Verdict: pass` | Passing verdict cannot contain a `[fail]` item. |
| Prose or a bullet list after `Verdict: changes needed` | Last non-empty line is not the `Verdict:` line. |

## 2. Acceptance Comment

Rules (`parse_form(text, acceptance=True)`):

- First line: `Acceptor: <executor> (<model>)`.
- Middle lines: at least one item line using the shared item rules, with unique item names (one per acceptance criterion). The five cross-review item names are not required.
- Last line: `Acceptance: pass`, `Acceptance: fail`, or `Acceptance: open`.
- For acceptance only, use `- [open: production] <item> — <expected> / <actual> / <evidence>` when you cannot judge an item. The same evidence and unique name rules apply.
- Use `production` for someone with production access, `test-env` for someone who can prepare test data, `full-tests` for the person running the full suite, `not-built` for development work that goes back to gate 6, or `owner` for the owner's decision.
- Any failed item requires `Acceptance: fail`. Otherwise, any open item requires `Acceptance: open`. The tool posts the open record and reports the open count. The ticket stays open with its current status.

Template:

```markdown
Acceptor: <executor> (<model>)
- [pass] <criterion 1> — <evidence>
- [pass] <criterion 2> — <evidence>
Acceptance: pass
```

Correct example:

```markdown
Acceptor: codex (gpt-6.3-astra, reasoning medium)
- [pass] four forms ready to copy — `references/review-form.md` defines review, acceptance, PR body, and commit forms.
- [pass] parser agreement — `scripts/pr_flow.py:32` accepts each correct example and refuses each invalid layout.
- [pass] fact retention — Every date, command, path, and owner quote remains in `SKILL.md:490`.
Acceptance: pass
```

Refused layouts:

| Layout | Reason the tool refuses it |
|---|---|
| `## Acceptance` before `Acceptor: ...` | First non-empty line does not start with `Acceptor:`. |
| `Reviewer: codex (gpt-6.3-astra)` or `Verdict: pass` | Wrong role or ending; acceptance requires `Acceptor:` and `Acceptance: pass`, `Acceptance: fail`, or `Acceptance: open`. |
| `Acceptor: codex (gpt-6.3-astra)` then `Acceptance: pass` with no item lines | Missing item lines; at least one item is required. |
| `- [pass] forms — all checked` | No valid evidence (`path:line`, backticks, or filename with extension). |
| Two `- [pass] forms — ...` lines | Repeated item name (`forms`). |
| `- [fail] forms — missing table in review-form.md` with `Acceptance: pass` | Passing acceptance cannot contain a `[fail]` item. |

Example review for one ticket on a shared branch:

```text
Reviewer: codex (gpt-6.3-astra, reasoning medium)
Ticket: RIV-070
Commit: <full hash from the generated form>
- [pass] scope — `git show abc1234` covers the ticket.
- [pass] guards — `check_pr_ticket` checks the ID.
- [pass] tests — `python3 -m unittest scripts/pr_flow_test.py` passed.
- [pass] claims — `git diff --stat` matches the file list.
- [pass] possible bugs — `parse_form` rejects duplicate items.
Verdict: pass
```

## 3. Pull Request Body

Rules (`check_pr_ticket`, `writers`, `writer_names`, and `CLOSING` in `scripts/pr_flow.py`):

- For several tickets use form A once per ticket on separate lines. For example,
  `Ticket: RIV-070, refs #94.` then `Ticket: RIV-071, refs #95.`. Use form B only for one ticket.
  Name all affected IDs in each work commit. Include the writer and model.
  After two failed rounds, split any commit that mixes passed and failed tickets.
  Start a new branch from main. Cherry-pick only the commits for tickets that passed.
  Open a new PR for those tickets and review the new branch again.
- Ticket line, form A: `Ticket: <TICKET>` or `Ticket: <TICKET>, refs #<n>.` (exact `Ticket:` prefix; when `refs #<n>.` is present, include the comma, space, and trailing period).
- Ticket line, form B: a standalone `refs #<n>` line (case-insensitive) anywhere in the body, plus `<TICKET>` as a standalone token in the first 10 lines.
- No issue-closing keywords: do not use `closes #N`, `fixes #N`, or `resolves #N` (`CLOSING` in `scripts/pr_flow.py:21`).
- Writers section: add a `## Who wrote it` heading (matched case-insensitively until the next `#` heading). Put one line per writer, and start each line with the executor name (an optional `- ` or `* ` bullet is allowed): `- claude (claude-opus-5-6): <part>`.

Template (ticket form A):

```markdown
Ticket: <TICKET>, refs #<n>.

## What changes
<short summary>

## Who wrote it
- <executor> (<model>): <part>

## Review
In the comments.

## Tests
<test command>
```

Template (ticket form B, top lines):

```markdown
<TICKET>: <short summary>
refs #<n>
```

Correct example (ticket form A):

```markdown
Ticket: RIV-057, refs #72.

## What changes
Move copy-ready review and identity forms to `references/review-form.md`.

## Who wrote it
- claude (claude-opus-5-6): step 5c and `references/review-form.md`
- codex (gpt-6.3-astra, reasoning medium): parser checks

## Review
In the comments.

## Tests
python3 -m unittest scripts/pr_flow_test.py
```

Correct example (ticket form B):

```markdown
RIV-057: move review forms to `references/review-form.md`.
refs #72

## Who wrote it
- claude (claude-opus-5-6): step 5c and `references/review-form.md`
```

Refused layouts:

| Layout | Reason the tool refuses it |
|---|---|
| `Author: claude (claude-opus-5-6)` under `## Who wrote it` | Writer line does not start with an executor name (`Author` is unknown). |
| `- The skill text: claude (claude-opus-5-6)` under `## Who wrote it` | Writer line starts with `The skill text`, not an executor name. |
| `Ticket: RIV-057, refs #72` (no trailing period, no standalone `refs #72` line) | Form A requires a trailing period after `refs #<n>.`. |
| `refs #72` with `RIV-057` on line 12 | Form B requires the ticket ID in the first 10 lines. |
| `RIV-057` on line 1 with no `Ticket:` line and no `refs #<n>` line | Ticket ID alone fails both accepted forms. |
| `Fixes #72` or `Closes #72` anywhere in the body | Issue-closing keywords are refused before merge. |

## 4. Commit Line

Rules (`writers` and `writer_names` in `scripts/pr_flow.py`; `writers` in `scripts/rule_audit.py`):

- Put `Written by: <executor> (<model>)` on its own line in the commit message.
- When another executor edits the branch in review, add `Changed in review by: <executor> (<model>)`.
- Start the value after the colon with a valid executor name (`codex`, `gemini`, `claude`, `qwen`), followed by the model from the run log inside parentheses.

Template:

```text
<commit subject>

Written by: <executor> (<model>)
```

Correct example:

```text
docs(agent-code-dispatch): move review forms to references/review-form.md

Written by: claude (claude-opus-5-6)
Changed in review by: codex (gpt-6.3-astra, reasoning medium)
```

Refused layouts:

| Layout | Reason the tool refuses it |
|---|---|
| `Author: claude (claude-opus-5-6)` | Wrong prefix; parser reads only `Written by:` and `Changed in review by:`. |
| `Written by: The skill text: claude (claude-opus-5-6)` | Value does not start with an executor name (`The` is unknown). |
| `Written by: gpt-6.3-astra` | Starts with a model name instead of an executor name. |
| `Written by: claude and human` | Includes an unknown writer (`human`). |
