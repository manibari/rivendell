# RIV-062 Development console: system design

Date: 2026-12-25. The owner approved the structure: 「中書(擬稿) -> 門下(把關) -> 尚書(執行)」,
「我基本上只跟中書講話，由中書主辦操事」, 「門下是在審 票本身是否合理」「而不是執行是否合理」, 「QA 規 尚書」,
「開發跟 QA 應該要是同一組的前後關係吧」「就像 太守 <-> 刺史 的關係」.
Second decision of the same day: 「每個專案有自己的一套體制」「不要讓所有專案都共用一套體系」「這樣太亂」.
Flow: `docs/flows/dev-console-flow.md`. Mockup: `apps/dashboard-web/mockups/dev-console/console.html`.
That mockup is from before the 19 gates; RIV-065 replaces it with the one that the owner approved on 2026-12-27.

Third decision, 2026-12-26: plain names (「不要用州府這種感覺的好嗎，之前用這個是因為要讓你好理解」), an overview with three numbers and the
place of each ticket, and a settings page. The owner on the names, the dispatcher and the settings page: 「可以，把設計文件改成這一版」.
After that the owner described a new overview (see 總覽).

Fourth decision, 2026-12-26 and 2026-12-27: 19 gates in five parts, five states, the record and the time of each card (see "The 19 gates").
The owner: 「我覺得你的區域邊界不明確 / 感受不到是一關一關的感覺」「你不要把應關卡省略掉好不好」, then on the mockup 「我覺得可以了」, and on the
real tickets of the trial page 「目前看起來正確」.

The quotes above are the first words of the owner. Later decisions changed them; the text below holds the last one.

## Words

| English term (code, documents) | Chinese on the screen | Meaning |
|---|---|---|
| court | 專案的設定 | The people, the rules and the limits of one project (`.sk/court.json`) |
| drafter | 需求 (the step), 需求助理 (the person) | Talks with the owner, writes the cards |
| gate | 審票, 審票員 | Decides if a card is reasonable. Can return it. Does not choose who does it |
| dispatcher | 調度 | A program. Gives a card to a team, takes a branch that passed, merges it, takes it live |
| team | 組 | One developer and one QA. It has one branch at a time |
| developer | 開發 | Does the cards of its team |
| QA | QA | Checks one card of its team |
| system QA | 整體 QA | Checks the whole system after each merge |
| part | 需求, 準備, 開發, 合併, 上線 | Five groups of gates. Each part is one page |
| step at a gate, "the 19 gates" | 關 | One of the 19 steps of a card. The word "gate" alone means the person of gate 3 (審票) |
| state | 排隊, 處理中, 卡住, 等你, 暫緩 | What happens to the card at its gate now |
| record | 走過的紀錄 | One line for each result at a gate: time, gate, who, model, result, reason |
| stock | 排隊 at 審票 or 派工 | Open tickets that nobody works on |
| session | session | The memory behind a person for one card |

A person stays. A session belongs to one card and ends with it.

## Decisions

| Subject | Decision | Why |
|---|---|---|
| One court for each project | Each project has its own people, rules and talk. Nothing is shared: no common drafter, no card that goes to another project. The page shows one project at a time | Owner decision. One shared set is a mess |
| Hand-off | Only a card (GitHub issue) goes from one step to the next | No step needs the memory of another |
| Memory of the drafter | One Claude Code session for each ticket, and a fresh one for each new need. The history is the session file of Claude Code | It must understand before it writes |
| Memory of the gate and the dispatcher | None. Each card starts a new session or a program | The card holds all they need |
| Memory of developer and QA | One session for each card, until the card passes | The writer needs its context when the work returns |
| Gate and QA | The gate reads the card only. The QA reads the work only | Owner decision |
| Nobody checks their own work | QA and system QA each use another executor than the one that wrote the card. The program refuses the same one | Owner decision |
| Work that needs no judgement | A program does it: the queue, the next card, the send to QA, the merge, the clearing | It uses no tokens |
| First project | rivendell. ChimesERP comes after the trial | Owner decision |

## Measured cost of one wake (2026-12-25, one sample each)

| How the session starts | Input tokens |
|---|---|
| `claude -p` with all settings, tools and rules (5 turns, it tried to read files) | 118,678 |
| `claude -p` with a short `--system-prompt`, `--tools ""`, `--strict-mcp-config`, `--setting-sources ""` (1 turn) | 706 |

The two runs did not do the same work, so the ratio is not a saving. It shows that a wake can be small.
The gate thus gets its facts from the program, as text in the prompt. The drafter is different: it is a full Claude Code session, because
the owner wants it to read and understand (see "A skin on Claude Code").

## Parts

| Part | Place | Does | Does not |
|---|---|---|---|
| Org read model | `platform/console/org.py` | Joins issues, runner state, code-run records and `claude agents` of one project into teams (developer and QA), places and stock | write anything |
| Console API | `apps/dashboard-api/routes/console.py` | `GET /api/console/{project}/org`, `.../ticket/{id}`; WebSocket `.../terminal/{person}/{issue number or new need}` for a talk, on its own origin (see Safety), where the person is `drafter` or a session of a run record; `GET` and `POST .../plan/{talk}` for the draft cards of one talk and the agreement. Each route has the project in its path | hold business rules |
| Talk identity and approval | `platform/console/talks.py`, `platform/console/trust.py` | Resolve issues and needs, check the main checkout and approved files before each start. `~/.local/state/sk/console/talks.db` stores need IDs and status plus owner approvals | store conversation text or secrets |
| Drafter | `platform/console/drafter.py` | Starts `claude` in tmux, connects its terminal to the WebSocket, keeps the draft of `sk tickets plan`. The console, not the agent, opens the agreed cards, through `scripts/tickets.py` | hold a prompt loop, a memory or a second copy of the talk |
| Gate | `platform/console/gate.py` | `sk ready` first, then one wake with the five questions below | look at code or results |
| Runner | `scripts/ticket_runner.py` (RIV-061) | Starts one executive session for each approved ticket, watches it, clears it | select tickets that the gate did not pass |
| Page | `apps/dashboard-web/src/app/dev/console/` | The org chart and the chat panel | decide a status by itself |

## The five questions of the gate

These are the first set, for rivendell. Each project keeps its own list in its `.sk/court.json`.

1. Is this what the owner asked for?
2. Is it already done, or is there a ticket for it?
3. Can a person check when it is done?
4. Is it one subject, small enough for one ticket?
5. Does it say who may see it and which data it changes?

A program checks that the text for 3 and 5 is there (`sk ready`). The gate judges the content.
Result: label `gate:passed`, or label `gate:returned` and one comment with the reason.
Two returns of one card: it keeps `gate:returned` and gets the flag `owner:decide`; the drafter asks the owner.

## Data

| Data | Owner of the write | Place |
|---|---|---|
| Ticket, gate result, status | `scripts/tickets.py` | GitHub issue |
| Talk | Claude Code | Its session file, this Mac only. The console keeps the list of open new needs. It computes the ID of a drafter talk from the project, `drafter` and the issue number; the ID of a developer or a QA is in its run record |
| Rules of a court: people, gate questions, limits, labels | a person | `.sk/court.json` in the repo of that project |
| Run of a session | runner, `code-run` | `~/.local/state/sk/runner/`, `~/.local/state/sk/code-runs/` (exist) |

The talk never goes to GitHub by themselves. rivendell is a public repo: the drafter puts no customer name,
key or amount of a customer in a ticket, and `scripts/tickets.py` checks the draft before the create.

## Names before 2026-12-26

The first design used the names of the Sui and Tang offices, to make the structure easy to understand. The screen does not use
them now. The quotes of the owner in this file keep the words that they used.

| Old name | Name now |
|---|---|
| 中書省, 中書舍人 | drafter, 需求助理 |
| 門下省, 給事中 | gate, 審票員 |
| 尚書省, 都省 | dispatcher, 調度 |
| 地方, 州 | the part 開發, team, 組 |
| 中央 | the parts 合併 and 上線 |
| 刺史 (in the first quotes 太守) | developer, 開發 |
| 監察御史 (in the first quotes 刺史) | QA |
| 侍御史, 御史臺 | system QA, 整體 QA |

## Who decides what

Owner 2026-12-26: 「地方跟中央的關係是什麼，是由尚書台統一調度，還是分權」「地方的卡片跟模型，由誰來調度分配？」「不可能是門下吧」
「中書跟門下應該要用不同的模型嗎，或是我自己可以設定」.

One dispatcher gives the work; each team does its own part.

| Who | Decides | Cannot |
|---|---|---|
| Owner | The model of each person, and which cards a team takes (page 設定) | - |
| Drafter | What the cards say, after the owner agrees | Open a card with no agreement |
| Gate | Is the card reasonable? | Choose a team or a model |
| Dispatcher (program) | Which team gets a card, when a branch merges, which version goes live | Change the result of a QA |
| Team | How it does the work in its own branch | Take a card by itself, or touch main |
| QA, system QA | Passed or returned | Check work of the same model that wrote it |

The dispatcher selects a team by three facts: it has a free place, it takes this kind of card (all, small, or large and schema
changes), and cards of one subject go to the same team. The team has a model, so the choice of the team is the choice of the model.

## A skin on Claude Code

Owner 2026-12-26: 「不要自己寫一套 claude code, 而是單純的套皮」「相關設定用 .claude 或是什麼方式進行」
「我在系統上的對話本質上是跟 claude code 對話」.

Owner 2026-12-27, after a mockup that drew the talk as chat balloons: 「而且 claude code 是長這樣嗎？」 and then
「直接把真的 Claude Code 放進網頁」. This replaces the first plan, in which the page drew the events of `claude -p`.

- The console has no AI code of its own: no prompt loop, no memory, no tools. It shows the terminal of the `claude` program.
- The drafter is one agent file in the repository of the project: `.claude/agents/drafter.md` (role, model, permitted tools).
  A project changes its people with a pull request. The same files work in the terminal: `claude --agent drafter`.
- One talk is one tmux session on the dedicated `-L sk-drafter` socket with one interactive `claude` process.
  The console starts it in manual mode with a PreToolUse guard because the owner's settings allow commands such as `ssh` without a question.
  The page shows it with xterm.js (MIT) through a WebSocket.
  tmux keeps the process when the page closes. The next page connects to the same talk.
- There is one drafter for each project, and one talk for each ticket. Each new need also has its own talk, on the page 需求. The button
  「說新的事」 starts a fresh one with a new random ID (UUID version 4), so an ID is never used again, also after a restart. The talk stays in a list on
  that page until its cards are open or the owner closes it. After that, the talk about a card is the talk of its ticket, which starts from the issue.
  The talk of a ticket is on the page of its card and shows the ticket ID as its name.
- The session ID of a talk with the drafter comes from the project, the word `drafter` and the number of the GitHub issue or the ID of the new need
  (UUID version 5). It does not use the ticket ID (`RIV-NNN`), because a person can change the title of an issue or use an ID twice.
  The console keeps only the list of the new needs that are not finished. The tmux name has the same three parts.
  The session of a developer or a QA is another session: the console takes its ID from the run record of that person and that round, never from this rule.
  The first start uses `--session-id`, each later start `--resume`. The owner can continue the same talk in a terminal.
  When a talk resumes with `--resume`, Claude Code replays the role text recorded at the first start.
  This is a known limitation. Changes to `.claude/agents/drafter.md` take effect only in new talks.
- A talk ends when the hook has recorded `idle` for at least 30 minutes and every attached tmux client's last
  activity (`client_activity`, including typing and scrolling) is at least that old. It starts again with `--resume`.
  Known limitation: Claude Code can ask “Trust this folder?” before the first hook runs. There is no state file
  yet, so `end_idle` leaves that talk open until the owner responds or stops it.
  Two open talks used 258 MB and 305 MB of memory (2026-12-27, one reading each, soon after the start; a long
  talk is not measured). A talk that works, or that waits for an answer to a permission question, does not end.
- Skills, hooks and CLAUDE.md of the project work as they are.
- A developer with Codex or Gemini: the same rule, through `sk code exec`.
- Measured 2026-12-26 with `claude -p` and a test file of 5 lines (Claude Code 2.1.358, opus): 「登入很慢」 gave two questions and
  no ticket (2.6 s). The answer in the same session gave one more question, because the system was not named (6.5 s).

Trial 2026-12-27 on this Mac, with one real ticket (one sample each):

| Check | Result |
|---|---|
| Open a card and start the talk | Ready in 0.6 s; 0.1 s when it was already open |
| A question about the ticket | It read the issue and answered in 6 s |
| Close the page and open it again | The same talk, with the answer |
| Width 375, 1024 and 1440 | The text uses the new width; the page does not scroll sideways |
| No key, another web site, another host name, an unknown project, a ticket ID with other characters | Refused |

Not measured: typing and scrolling on a real phone, Chinese input with an input method, and many talks at the same time.

Where it runs:

| Machine | Needs |
|---|---|
| The one that runs the work | Claude Code with a login, `tmux`, `gh` with a login, the repositories, `sk`; Codex CLI for Codex and Gemini |
| A phone or another computer that only looks and talks | A browser |

`sk doctor` checks the first row and names what is missing. The console does not install or log in to anything.

### The talk shows everything

Owner 2026-12-26: 「我的對話要完全跟 claude code 一致，現在很多系統的問題都是對話會卡在 ... 我完全看不到思考的過程跟脈絡，只知道你打了一個錯的答案」.

- The real program shows the thought, each command, its result, the status line with seconds and tokens, and its own questions.
  The page adds only a title bar: which person, which ticket, and a button that hides the talk.
- When Claude Code gets a new version, the page needs no change. The next start of a talk uses the new version.
- Esc, `/` commands, Shift+Tab and the permission questions work as in a terminal, because it is one.
- When the connection stops, the page says 「連線斷了，正在確認 Claude Code 還在不在」 and tries again. It says 「還在跑」 only after the server
  found the process in tmux. When there is no process, for example after a restart of the Mac, it says 「已經停了」 and has a button that
  starts the talk again with `--resume`. When the server does not answer, it says 「連不到這台 Mac，不知道還在不在跑」.
- Codex and Gemini: the page shows the output of their run. Their own terminal programs are not in this design.

What it costs:

- A phone has no Esc, Tab or arrow keys. The page needs a row of buttons for them. Long text is harder to scroll than on a page.
- The server cannot mask a secret on a terminal, because the text arrives as pieces with control codes. Thus only the owner
  sees a talk, after a login. A talk never goes to a log, to GitHub or to a page without a login.
- The page cannot read a decision from the terminal. A decision that a program needs has its own command (see the next section).

## The drafter understands before it writes

Owner 2026-12-26: 「中書省的定位要跟 claude code 一樣，不要我講一句就開一個 ticket, 要足夠聰明完整理解我的涵義後才開票」.

1. It reads the code, the open and closed issues, and the data model first. It does not ask what it can find.
2. It asks what is not clear, at most two questions at a time. A question of the owner gets an answer and no ticket.
3. It writes 「我的理解」 and the cards that it plans to open. The owner corrects it in the talk, or agrees.
4. The drafter gives its plan to the console with one permitted command, `sk tickets plan`. The command keeps a draft on this Mac
   and writes nothing to GitHub. The page shows the draft cards next to the terminal, with the button 「對，開票」.
   A draft belongs to one talk: the console gives the process its talk ID, and the command stores it with the draft. Each change of the
   draft makes a new revision. The button sends the talk ID and the revision that the owner saw. When the draft changed after that, the
   console opens nothing and shows the new one. A revision opens its cards one time only, also after a second click.
   One agreement opens all cards of the plan as GitHub issues. The agent has no permission to open an issue; the console opens
   them after the button. Thus the rule does not depend on the model. `sk tickets plan` does not exist yet (RIV-081).
   One exception: a new need or an old fault that the system QA found. The console opens that issue without the button, because the owner said so.
   The limit of 3 waiting cards does not stop it.

## A new project

Owner 2026-12-26: 「應該是要設定名稱，然後跟中書省討論完後，開第一張 ticket」.

1. The owner gives a name, or the address of a repository that exists. A name that exists is refused.
2. The console adds the project to its list as a draft, and makes an empty folder on this Mac for it. This is the project that the
   terminal accepts, so the talk can start before there is a repository. The drafter uses the standard agent file of rivendell until
   the project has its own (`claude --agents`, nothing is written in the folder). When the owner closes the draft, the console removes it
   from the list; it removes the folder only when it is empty.
   The talk with the drafter starts: whose problem, how it is done today, the one thing of the first version, who may see the data.
3. The owner agrees. Only then the console creates the private GitHub repository, the labels, `.sk/court.json`, the agent files
   and the first issue. A talk that ends before this leaves nothing on GitHub.
4. For a repository that exists, step 3 is one pull request with the missing files. It changes no other file.

## The form of a ticket

Owner 2026-12-26: 「你有沒有先定義清楚票的格式啊」. Counted on that day: all 876 open tickets of ChimesERP have the same sections;
none of the 48 of rivendell has a section or a check box. One form for all projects, taken from ChimesERP's sections, while
the three fixed lines (`資料流`, `權限`, `不做`) under `### 規格說明` are new and not yet in existing ChimesERP tickets.
Running `sk tickets check` on a project other than rivendell stays a read-only report; it changes nothing.

Proposal of Claude on 2026-12-26, shown to the owner.

Title: `<ID> [<area>] <one sentence: what is different after the work>`. The text is Traditional Chinese, because the owner
reads the card. The area is the kind of work (`FE`, `BE`, `DOC`), as in ChimesERP. It is not the module.

| Section | Content | Required |
|---|---|---|
| `### 目的分類` | Who gets what from it, in one sentence | Always |
| `### 背景與目的` | The words of the owner, quoted. A bug also has 重現步驟, 預期, 實際 | Always |
| `### 規格說明` | What changes. Three fixed lines: `資料流：碰到／沒碰（…）`, `權限：碰到／沒碰（…）`, `不做：…` | Always |
| `### 相依性` | Only the reason of a dependency. The dependency itself is the GitHub link "blocked by" | When there is one |
| `### 驗收標準 (AC)` | 1 to 7 check boxes. Each one is a result that a person can see or a command can show | Always |

The rule: a fact that GitHub has a field for is not in the text. One fact, one place.

Three checks, each with its own subject:

1. Form, by a program, before the issue exists. The console and `sk tickets new` refuse a ticket with a missing section, no
   check box, or no answer for 資料流 and 權限. For a person on github.com the same sections are an issue form
   (`.github/ISSUE_TEMPLATE/ticket.yml`; GitHub writes each field as a `###` heading), and blank issues are off.
2. Sense, by the gate: the questions of `.sk/court.json`.
3. Result, by QA and system QA: each check box, with what they saw.

A card that is too large (more than 7 check boxes, or two subjects) goes back to the drafter to be split.

Commands (all sharing one rule set in `scripts/ticket_form.py`):

- `sk tickets form`: prints the empty Traditional Chinese form.
- `sk tickets new --slug <S> --title <T> --zh <Z> --module <M> --body-file <file.md> [--note <N>]`: checks the title and the
  body file before any GitHub call. Without `--body-file` (or with `--note` alone), it prints the empty form and exits 2.
  When any error is found, it prints all findings at once and exits 2 without creating an issue or changing any file.
- `sk tickets check [--repo <owner/name>] [--summary|--json]`: reads all pages of open issues (read-only; for any project
  other than rivendell it stays a report and changes nothing), checks each one against the form, and prints total read,
  correct count, invalid count, a finding-count summary table sorted by ticket count, and findings per ticket (`--summary`
  prints only the first line and the table). When GitHub does not answer or the list is incomplete, it reports `未判讀` and
  exits 2.
- `sk check issues [--repo <owner/name>] [--json|--summary]`: checks repo metadata profiles (`data/issue-check.json`) using
  the section rules from `scripts/ticket_form.py`.
- `sk ready <TICKET>`: pre-dispatch check using the criteria and flow-answer rules from `scripts/ticket_form.py`.

Error vs. warning:

- **Error (blocks)**: missing, empty, or placeholder-only (`_No response_`, `N/A`, 「待補」) required section; duplicate
  section; title with no sentence; missing or invalid `資料流：`, `權限：`, or `不做：`; zero check boxes in
  `驗收標準 (AC)`; or missing `重現步驟`, `預期`, `實際` in `背景與目的` on a Bug (`type: Bug` or label `kind:fix`). An error
  causes `sk tickets new` to refuse with exit code 2 (zero GitHub writes) and `sk tickets check` to count the ticket as
  invalid and exit 1.
- **Warning (advisory, does not block)**: wrong order of the required sections (placing `相依性` in another position gives
  no finding), more than 7 check boxes in `驗收標準 (AC)`, or missing `重現步驟`, `預期`, `實際` when the ticket kind is not
  known. Warnings are printed so the author sees them, but do not refuse `sk tickets new` and do not mark a ticket invalid in
  `sk tickets check`.

## GitHub is the truth

Owner 2026-12-26: 「你的系統要跟 github 高度聯動，github 就是你的票務的真實資訊」「要定義清楚，尤其要跟 github 既有功能整合清楚」.

- The console has no ticket table of its own. It reads GitHub and writes to GitHub. The short cache (45 s) is not a source.
- A button or a program changes GitHub first. The screen changes only after GitHub accepted the change.
- When GitHub cannot be read, the page says so and shows the time of the last read. It does not show "0 cards".
- A change that a person makes on GitHub itself shows on the next read.
- Only the state of a program on this Mac is not on GitHub: session, minutes, memory, stalled or not.

### Each fact and its GitHub feature

| Fact | GitHub feature | Rule |
|---|---|---|
| Card | Issue | One subject. The number of GitHub is the key; the ID in the title is the name |
| One plan of the drafter with 2 or more cards | Parent issue with sub-issues | The parent has no station. It closes when all its cards are closed |
| Feature, bug, other | Issue type `Feature`, `Bug`, `Task` | Each card takes the same gates. A fix that touches no 資料流 and no 權限 is the short line: its tests cover its own area only, and it can merge by day |
| A card that needs another one first | "Blocked by" link | The dispatcher does not assign a card with an open blocker |
| Station | Label, one station label (`gate:*` or `status:*`) at most | Table below |
| Team | Label `team:1`, `team:2` | Models have no GitHub account, so not the assignee |
| Module | Label `module:*` | From the blueprint |
| Order | Label `priority:high`, else none; then the issue number | A returned card goes first |
| The person who is responsible | Assignee | A real person only, never a model |
| Waits for the owner | Label `owner:decide` | A flag, not a station: the card keeps its station. With a comment that says the question and the choices |
| A date that was promised | Milestone | Not a version, and not a stage of the project |
| Work on a card | Branch `team-1/<subject>` for several cards, one pull request that lists them, draft while the developer works | `refs #N` in the text. No "closes", and no link in the box "Development": both can close the issue at the merge, before the deployment |
| Result of a check | The commit status decides. The comment holds the reasons. Status on the last commit: `sk/tests`, `sk/qa` (QA) | A new commit has no status, so an old pass is never used for new code |
| Merge | Merge commit of the pull request | The dispatcher, one at a time |
| System QA | Commit status `sk/censor` on the merge commit, and a comment on the issue | |
| Version | Tag and release; the notes list the issues | |
| What is live | Deployment `production` with its status | The number next to the project name comes from here, not from the release |
| End of a card | Issue closed as `completed`, after the deployment succeeded | Not done: `not planned`. The same as another one: `duplicate`, with the link |

| Label | Gate, when no rule before the labels applies |
|---|---|
| `gate:returned` | 2. A plan that is not agreed is not an issue yet |
| `gate:waiting` | 3 |
| `gate:passed` | 4 |
| `status:queued`, `status:returned` | 6 |
| `status:in-progress` | None. Only a proof of work puts a card at 7 |
| `status:qa` | 9 |
| `status:passed` | 11 |
| `status:merge` | 12 |
| `status:review` | 10. It means "in main, waits for acceptance" |
| `status:release` | 15, or another gate from 14 to 19 as rule 19 says |

Labels are the weakest evidence. They are for old cards from before the records, so they need no proof, and they count only where the rules in
"Where a card is, from its records" name them. For a new card the programs refuse a label of a later gate without the passes before it. A return of the gate always leaves its comment `Gate:`, so the label `gate:returned` alone counts only for a card with no record.
A project can have its own label names; `stations` in `.sk/court.json` maps them. An issue with
sub-issues is a plan, not a card, and has no station. A move to a station removes the label of the
station before, also a `gate:*` label. `sk loop check` reports a card with two station labels.
`scripts/tickets.py` reads only the old form today (title, three header lines); RIV-076 changes it before the old form goes.

### What GitHub enforces, and what only our program enforces

Checked on 2026-12-26 with the login of the owner:

| | rivendell (public, personal account) | ChimesERP (private, organization) |
|---|---|---|
| Issue type, sub-issues, blocked by, milestone, deployment, commit status | Yes | Yes |
| Used today | None of them; 49 open issues | Type, milestone and assignee on all 876; blocked by and sub-issues on none |
| Rules for `main` (a pull request is necessary, named statuses must pass, no force push) | On since 2026-12-26 (ruleset 30510178): pull request, no force push, no deletion, nobody can bypass it | Refused by GitHub (403): needs a paid plan |
| Releases, deployments, issue form | None yet | None yet |

- rivendell: the ruleset gets `sk/tests` and `sk/qa` as necessary statuses when the programs write them. Then GitHub refuses
  a merge with no check, also when our hook does not run.
- ChimesERP: the owner decided on 2026-12-26 not to add protection now. Only our hooks and programs refuse there.
- The account `manibari` is the account of the AI (owner 2026-12-26). No GitHub App is necessary. Two rules follow:
  1. A comment or a label from this account is never a decision of the owner. The owner decides in the console, after a
     login; the console writes the decision to the issue with the words of the owner. A program does not remove `owner:decide`
     because of a comment of the AI account.
  2. An approval of a pull request is not possible, because the same account writes it. The check is the comment and the
     commit status, with the model that wrote and the model that checked.

Not used: Projects (a second place for the station, and the login has no permission for it) and Discussions (the talk is in
Claude Code).

## The 19 gates

Owner 2026-12-25 to 2026-12-27: 「這才是我要的機械檢查」「不然 chimeserp 積票問題會再發生」「部署完成後，卡片才算結案」「上線後就不 QA 了嗎」.
A card is at one gate only. The numbers of the limits are proposals; the owner saw them and did not decide them yet.

| Part | Gate | Who | Passed when | Not passed | Unit | Program today |
|---|---|---|---|---|---|---|
| 一、需求 | 1 釐清需求 | drafter | The owner agrees with 我的理解. A need from the system QA does not need this | Asks again | talk | No (RIV-067, RIV-081) |
| | 2 開票 | drafter | The issue has acceptance items | Writes again | card | `scripts/tickets.py` |
| | 3 審票 | gate | The five questions pass | 2 | card | `sk gate` |
| 二、準備 | 4 系統設計 | developer | It says which data changes and who may see it; with a screen, the drawing is on the issue | The ticket is not clear: 2. Something is missing: stays | card | No (a person or Claude does it) |
| | 5 看畫面 | owner | The owner says yes. A card with no screen skips it | 4 | card | No (a person or Claude shows it) |
| | 6 派工 | dispatcher | A team starts the card | Waits for a team | card | No (RIV-070) |
| 三、開發 | 7 寫程式 | developer | The change is committed | The same developer continues; a session that stopped: 6 | card | `sk code exec` |
| | 8 測試 | developer | All tests pass, and the developer opened the pull request (not a draft) | 7 while the same session repairs it now, else 6 | card | Tests of the project |
| | 9 互審 | another maker | Each item passes | 6, first in the queue | card | `sk pr review` |
| | 10 逐條驗收 | QA | Each acceptance item has evidence | 6, first in the queue | card | No (RIV-070) |
| | 11 等同組的票 | dispatcher | All cards of the branch passed gate 10, and the pull request is not a draft | Waits | card | No (RIV-070) |
| 四、合併 | 12 合併前測試 | dispatcher | Each card has a current pass of gates 9 and 10, newest main is added with no conflict, and the tests pass | The cards that caused it: 6, first in the queue. The others: 11 | branch | `sk pr merge` checks it |
| | 13 合併 | dispatcher | It is in main | 12 | branch | `sk pr merge` |
| | 14 整體 QA | system QA | The whole system works | A fault of this merge: it is reverted, then 6. An old fault or a new need goes to the drafter | branch | No |
| 五、上線 | 15 出版本 | dispatcher | main has the version that holds the card: its tag or its release commit. The number was given at the merge | Does it again | version | `sk release` |
| | 16 部署 | dispatcher | The deployment succeeded | The version before, then again | version | No |
| | 17 上線檢查 | dispatcher | The site answers with the correct version | The version before, then 6 | version | No |
| | 18 上線後 QA | system QA | Each card is walked on the live site (in a project that records this gate; without the list `records` it does) | A severe fault that this version brought: the version before, then 6. Other faults go to the drafter | card | No |
| | 19 結案 | dispatcher | The issue is closed | - | card | `sk tickets accept` |

- **Gate 7 holds only a card that somebody writes now.** All other work that is ready for a writer waits at gate 6, also the work of a writer that stopped.
  Work is ready for a writer when its ticket passed gate 3; begun work on a ticket with no pass waits at gate 3 (open point 9). Owner 2026-12-27, about the cards that stood at 寫程式:
  「寫程式 82 張，是在等還在已經在寫」「還在等的為什麼不是在派工」. On that day 2 of the 82 had a writer.
- "Writes now" has two proofs: a live run record of a writer for this ticket, or a worktree whose branch names the ticket and that
  changed in the last 20 minutes (a Claude session that writes by itself leaves no run record). The branch must name exactly this ticket; a branch of several cards proves nothing for one card, there only the run record counts. A live run record of any gate comes before the proof from the worktree; of two live runs, the one that started last decides. When the run record says that the run
  ended, only a change after that end counts as the second proof. A session that is known to be stopped is thus never a writer. A run that only reads, for example a scout, is not a writer.
- The column "Not passed" says where a card goes. A card that goes to gate 6 because a check failed stands first there; a card whose writer only stopped keeps its normal place. At the first return the dispatcher gives it to the
  same team, and the session continues; at the second return a team with another model gets it, with a new session. The card shows 退回重做 and its round. A card whose writer only stopped shows 寫到一半; that is no return.
- Gate 4 leaves a record that says if the card has a screen. Gate 4 always needs the design (which data changes, who may see it). With a screen, the drawing must also be on the issue. Without one, the card goes to 6.
- After two returns the card leaves its branch (see "Card, branch, main, version").
- Today a version is made at the merge, so gate 15 comes right after 13 in time. The console shows a card with a version at the gate
  that its records give. The order of the table is the target.

### The state of a card

The first rule that is true decides.

| Order | State | Rule |
|---|---|---|
| 1 | 暫緩 | The issue has the hold label of the project. When somebody works on it all the same, `sk loop check` reports a fault |
| 2 | 處理中 | Somebody works on the card at its gate now: a writer, a reviewer, a QA or a program |
| 3 | 等你 | At gate 5 a drawing has no answer, or the issue has `owner:decide` |
| 4 | 卡住 | A session stopped two times one after the other with no result, and since then no run of that gate ended well and no work commit came; or the card is at gate 8, 9, 10 or 12 with an open pull request and nothing changed for 24 h |
| 5 | 排隊 | All others. The card says what it waits for |


At gate 6 a long wait is 排隊, not 卡住: the time on the card shows it. When a writer stops, the card goes to gate 6. The tests of gate 8 run in the session
of the writer, so they stop with it. For the stop count the gates 7 and 8 are one, and 12 and 13 are one, and commits with no session and no pull request never put a card at 8. When a review or an acceptance stops, the card stays at gate 9 or 10; on a draft it goes to 6 as each unfinished card. A merge that stops goes back to gate 12. In each case the program starts it again one time; after the second stop it is 卡住 there.
The owner gets messages for 卡住, 等你 and 結案 only.

### Where a card is, from its records

**The table of rules below is the only source for the gate of a card.** The table of the 19 gates and the flow diagram say what the people and the
programs do next; the label table and the stock table only give names. When a sentence somewhere else seems to say something different, this table is right.

The console computes the gate from GitHub and the run records. It never guesses a gate that has no record: such a gate shows 沒有紀錄.

A result of gate 8, 9, 10 or 12 is **current** when no work commit of the ticket came after it. A work commit names the ticket and changes the
work; a merge of main into the branch, a release commit, and a commit that
changes only the ticket list or the delivery list (`TODOS.md`, `docs/development/`) are not work commits. Evidence of the QA is also not work: a commit
whose title starts with `docs(qa)` and that changes only files below `docs/` or pictures, in a pull request, on a branch and in main. With a program file in it, it is work. Such a commit in main also does not put the ticket "in main".
A commit that is only on a branch, with no open pull request of the ticket, counts as work only when it is newer than the last merge of the ticket, if there is one.
(On 2026-12-27 ChimesERP had 3,376 commits with evidence of the QA on one branch, and old branches of work that never came to main. Without this limit 139 cards stood at a wrong gate.) For a ticket with no merge, the rules 14 to 22 decide:
work that somebody began on a ticket that the gate never checked does not take it past gate 3. This is a choice of the design (open point 9). The owner saw the page with this result on 2026-12-27 and said
「目前看起來正確」 about the page as a whole, not about these cards. A move of the card to another branch also ends its results of these gates. An older result stays in the record of the card, but
no rule below reads it. Thus each repair needs a new review and a new acceptance. Only current results count, and of these the newest one of
each gate; at gate 9 the newest one of each model.
A pass of gate 12 is also not current after main or the branch changed, or after the merge stopped or was refused: the branch is tested again. A failure of gate 12 stays current until a work commit of the card (or as the next lines say), or until the card moves to another branch.
A failure of gate 12 names the cards that caused it. Only these are "failed"; the other cards of the branch wait at gate 11 for them, until each of these has a work commit or left the branch; then rule 8 decides as always. When the
cause is not known, all cards of the branch are "failed", and a work commit of one of them ends the failure for all.
"Failed" means: at gate 14 a fault of this merge, at gate 17 every failed check, at gate 18 a severe fault that this version brought. It is current until a work
commit or a newer merge of the ticket. At gates 14 and 18 all other faults and each new need go to the drafter, and the result of the card is a pass. The drafter works on them at gate 1 as on each need, but without the question to the owner, and writes a new issue at gate 2. From then on the new issue has its own way. A severe fault that was there before this version also goes to the drafter, and its issue gets `priority:high`: the version before has it too, so going back does not help.

N is the newest record of the gates 2 to 5 together: only this one counts in the rules 14 to 18. At gate 2 only the rewrite of a returned ticket is
such a record; the drafter leaves it when the ticket is written again.

The first rule that is true decides.

| Order | Fact | Gate |
|---|---|---|
| 1 | Somebody works on it now | The gate of that work: 7 for a writer, 8 for its test run, 9 for a review, 10 for an acceptance, and for each other gate the work that the table of the 19 gates names there (for example 12 and 13 the merge program, 14 the system QA, 16 the deployment). When a writer runs its tests, the card is at 8. A run with a purpose that is not in that table does not count |
| 2 | A current result of gate 8, 9, 10, 12, 14, 17 or 18 is "failed" | 6, 退回重做, also when its new writer stopped |
| 3 | Its writer or its test run (gate 7 or 8) stopped with no result, and after that came no work commit and no run of these gates that ended well | 6, 寫到一半 |
| 4 | Open pull request, still a draft, and gate 8 (when recorded), 9 or 10 has no current pass for the card (as in rules 5 to 7). A card with all of them goes on to rule 8: the pull request became a draft again for the repair of another card | 6, 寫到一半 |
| 5 | Open pull request; the project records gate 8, and there is no current pass of it | 8 |
| 6 | Open pull request; no current review, or a review that was started has no current pass yet | 9 |
| 7 | Open pull request; no current acceptance, or one with open items | 10 |
| 8 | Open pull request; another card of the branch is before gate 11, or the pull request is still a draft | 11 |
| 9 | Open pull request; a current pass of gate 12 | 13 |
| 10 | Open pull request | 12 |
| 11 | The ticket was merged before, and a newer work commit is not in main | 6, 寫到一半 |
| 12 | In main; no current acceptance, or one with open items | 10 |
| 13 | In main | The first gate from 14 to 18 that the project records and that has no pass after the merge. After 18: 19 |
| 14 | N is a return of gate 3 or 4. With no N, the label `gate:returned` is that return | 2 |
| 15 | N is a rewrite of the ticket | 3 |
| 16 | N is a drawing that waits for the owner, or a pass of gate 4 that says that the card has a screen | 5 |
| 17 | N is a "no" of the owner to a drawing | 4 |
| 18 | N is a "yes" of the owner to a drawing, or a pass of gate 4 that says that the card has no screen | 6 |
| 19 | A label of gate 6 or later in the label table | The gate of that label. When the project records gate 8 and the card has no pass of it, the labels of the gates 9, 11 and 12 give 8. `status:review` and `status:release` do not: they say that the work is in main, and work in main does not go back to gate 8. For `status:release`: the first gate from 14 to 18 that the project records and that has no pass, or 19 |
| 20 | Gate 3 has a pass, from its record or else its label, and a work commit is on a branch | 6, 寫到一半 |
| 21 | Gate 3 has a pass, from its record or else its label | 4 |
| 22 | None of these, also `gate:waiting` or `status:in-progress` alone | 3 |

"Open pull request" comes before "in main": a ticket that was merged and has a new open pull request is in its next round.
"The project records" a gate when `.sk/court.json` names it in the list `records`. Without the list: 15 and 18. The list is only for gates 8 and 14 to 18:
one of these that the project does not record never holds a card that waits. Work that runs now is different: rule 1 shows it at each gate, also there. No program records 8, 14, 16 and 17 yet, so today they hold no waiting card, and a card after them has no proof of them:
the page shows 沒有紀錄 at each one and never 「過了」. The owner saw this on the real tickets on 2026-12-27 (「目前看起來正確」). The ticket that
builds the program of a gate also adds the gate to `records`; from then on a card cannot pass it without a pass.
A record counts only with its fixed form: `Gate:`, `Reviewer:` and `Verdict:`, `Acceptor:` and `Acceptance:`, or the forms that the project
names in `.sk/court.json` (a fixed start of the first line, or words that the first line must contain). "In main" means that a work commit of the ticket, or the merge of its branch, is on main. Git on main proves three more records: the last commit of the ticket (7), its merge (13) and the first version that holds that merge (15: its tag, or its release commit in a project that makes no tags).
Each program leaves one such comment on the issue at its gate.

### The time of a card

Owner 2026-12-27: 「我要在票上加一個時間功能」, 「現在先這樣，讓我知道花多久」. There is no due date and no reminder.

| Time | From | To |
|---|---|---|
| 開票到現在 | The issue was created | Now, or the time it closed |
| 在這一關 | The newest record of another gate; without one, the time the issue was created | Now, or the time it closed |
| 花最久的一關 | The sum of the steps of each gate; the step that is not finished counts for the gate where the card is, up to now or the time it closed | The gate with the largest sum |

- The time of a step is the time from the record before it to its own record. The first step starts when the issue was created. Work and waiting are together; the records cannot
  separate them. The page says so.
- The list of the 19 gates shows the month, day, hour and minute when each gate was passed (owner 2026-12-27: 「幾月幾號幾點完成」).
- The steps go by the time of the records, not by the number of the gate; each minute counts one time only. The version record (15) is not a step in the
  three times: today the program makes it minutes after the merge, before the gates 14 and 16 to 18. It shows in the list of the gates with its own time.
- A gate with no record adds its time to the next gate that has one. For the same reason 在這一關 can start too early when the gate before left no record; it is never too short.
- With no record at all, 開票到現在 still shows, and the other two say 沒有紀錄. They do not show 0.
- A card on a page shows 在這一關. The page of a card shows the three times and the record with the hour and the minute.

### How the owner follows a card

- The search field on each page finds a card by its number or its words, closed cards too.
- 「追蹤這張」 keeps the card at the top of 總覽 with its gate and its last result.
- The page of a card shows the 19 gates, what happens now, what comes next, and the record.
- At gate 5 the drawings of the card are on its page, at the desktop and the phone width.
- A gate shows its number of cards and how many are 在做, 在等, 卡住, 等你 and 暫緩.

### Card, branch, main, version

Owner 2026-12-25 and 2026-12-26: 「理論上一組是一個 branch」「通常是多個 ticket 對到一個 branch」「如果是一對一，那我就不用 branch 了啊」
「上線最後要上哪個版本，應該也是看版本號吧」. Several cards share one branch. A branch that is merged gives main one version.
Counted on 2026-12-26: of the last 109 merges of ChimesERP, 106 held one ticket, and each one made a version (v0.781.118).

| Step | Unit | Why |
|---|---|---|
| Gates 7 and 8, developer | One card, in the branch of the team. Its commits name the card | The work of one card can be taken out again |
| Gate 10, QA | One card | Is this card correct? A passed card waits in the branch (`status:passed`) |
| Gates 12 and 13, dispatcher | The whole branch, one at a time, when all its cards passed | One pull request that lists its cards. The version number is given here |
| Gate 14, system QA | main after that merge | It finds what is correct alone and wrong together |
| Gates 15 to 17, dispatcher | One version | The newest version that the system QA passed. It holds each version below it |

- The dispatcher puts cards of one subject in one branch, for example one plan of the drafter. Proposal: 5 cards at most, and one day at most.
- A card that does not pass after two rounds leaves the branch: a new branch from main gets the commits of the cards that passed,
  and is reviewed again. The card goes to the next branch. It does not stop the others.
- A schema change or a hotfix has a branch of its own.
- After the merge the branch is deleted. The next one starts from the newest main.
- 「先上到這版」 takes a lower version live now. A version cannot be left out.
- Which version is live comes from the GitHub deployment. Today both repositories have tags, and no record of what is live.
- One pull request for each branch, with one itemized review for each card. The owner confirmed it on 2026-12-26
  (「可以，改成每個 branch 一個 PR」); it replaces 「每張票走一個 PR」 of 2026-12-23. In use since version 0.23.0 (RIV-078).

| Gate | Limit that a program enforces |
|---|---|
| 1 and 2, drafter | While 3 cards of a project wait for the owner, the drafter opens no new card. The issues from the system QA are the exception. A card in work can still get `owner:decide` |
| 3, gate | One session for each card, 3 at the same time. A card with no pass does not go on |
| 7, developer | 1 card in work for each team; no next card while 2 cards of that team wait at gate 9 or 10 |
| 10, QA | 1 card in check for each team, the others wait; a waiting card is a fault only after 30 min with no check in that team. The model is not the model that wrote the card |
| 12 and 13, merge | One branch at a time: newest main, tests, merge. The next one waits for the result of the system QA (open proposal 3). No branch with a card that did not pass. The status `sk/qa` belongs to the branch: at gate 12 the program writes it on the newest commit when each card of the branch has a current pass of gates 9 and 10, and only then the merge can start. Thus a repair of one card needs a new check of that card only; the tests of gate 12 run on the whole branch. The program finds a conflict at gate 12, when it adds newest main; that is a failed result of gate 12. A merge that GitHub refuses at gate 13 goes back to gate 12, which then finds the conflict |
| 14, system QA | Checks after each merge: acceptance, old functions, access, data, speed. It changes no code. The model is not the model that wrote the card |
| 15 to 19 | Version, deployment, health check, QA on the live site, close. When the project records gate 14, no card without its pass |

- The system QA finds two kinds of things. A fault of this merge (an acceptance item, an old function, access, data, speed) stops the
  release. A new need, or an old fault that this merge did not make, does not stop it: the program sends it to 需求 by itself
  (owner 2026-12-26: 「你的整體QA 玩一定會有新的需求，自動拋到需求處寫票啊」). The drafter looks for the same ticket first, writes the
  issue with a link to the merge and the label `from:system-qa`, and the gate checks it as every other one. The owner is asked
  only when the drafter cannot decide it. The number is on the page 合併, so the owner sees what came back.
- A fault of this merge that the system QA finds goes to gate 6, and the QA checks the repair again. It repairs nothing.
- 15 cards at most from merge to live. At the limit the dispatcher assigns no new card.
- `sk code exec` refuses a run that breaks a limit. There is no option to skip. Only a pull request that edits
  `.sk/court.json` changes a limit.
- Session: a new card opens a new session. A card that returns to the same team continues its session. In another team it starts
  a new session.
- Return: the first return goes to the same team, the second to a team with another model. The owner can choose differently.
- No action of a session for 30 min of awake time: the program starts the step again one time, then the card is 卡住 and the owner gets a message.
- `sk loop check` lists each card that breaks a rule and exits 1. `sk check` calls it, and the overview shows it.

Open, not decided by the owner:

1. The size of a branch (5 cards, one day). `sk pr open` warns above 5 cards; it does not refuse.
2. Deployment. Proposal: one batch each night. A version holds all versions before it, so an urgent card takes the earlier
   ones live too.
3. The next merge waits until the system QA checked the last one. Then a fault belongs to one branch only, and the program
   reverts that branch by a pull request. The card with the fault goes to gate 6; the others go into the next branch. It is slower: the checks of the system QA set the number of merges in a day.
4. A fault after the deployment. Proposal: the health check fails, the program puts the version before back, and the cards of the version that failed go to gate 6 (gates 17 and 18). It opens no other card.
5. How the owner gets a message for `owner:decide`: GitHub sends none for an action of the same account.
6. What always goes to the owner. Proposal: money amounts, who may see what, deleting data, a card with 3 returns.
7. (Decided: `main` of rivendell is protected; ChimesERP is not, for now.)
8. The gates 14, 16, 17 and 18 have no program. The ticket that builds one also decides, and writes here: where the cards with no fault go
   when a merge or a version is taken back, which passes end then, how the limit of 15 cards counts the cards that are still in work, and which of the two
   people of the system QA checks a card. Until then the rules above use the records that exist (today 13, 15 and 18).
9. A ticket that the gate never checked, but with begun work on a branch: at 3 (now) or at 6? At 3, no team continues work on a ticket that nobody checked.
   At 6, the dispatcher could give out an unchecked ticket. On 2026-12-27 a comparison moved 106 cards of ChimesERP from 3 to 6; some of them
   had only evidence of the QA. The owner was asked on 2026-12-27.

## Hundreds of cards

Owner 2026-12-26: 「uiux 要考量到極端狀況，現在 chimeserp 剛好合適，積壓幾百張 ticket」.

- Each open ticket is at one of the gates 2 to 19. Gate 1 holds talks, not tickets; an agreed plan counts there until its issues exist. `scripts/tickets.py` refuses an issue without acceptance items. An issue that a person wrote by hand without them stands at 3, and the gate returns it.
  An issue that closed as `not planned` or `duplicate` leaves the flow: it has no gate and does not count as done. A plan (an issue with sub-issues) and the pinned issue 「每日重點」 are not cards.
  Stock is the cards that wait at gate 3 or 6 (owner: 「票都寫好了，還沒排進來，這應該要在開發端卡住吧」「是沒審，還是還沒輪到」
  「都不該在需求前面啊」). The rules in "Where a card is, from its records" decide the gate; this table only gives the words on the
  screen for the cards that these rules put at gate 3 or 6:

  | The ticket | Gate | Shown as |
  |---|---|---|
  | Written, no result of gate 3 | 3 審票 | 還沒審過 |
  | "In progress", but no session and no record | 3 審票 | 標「進行中」，但找不到程式，重新審票 |
  | Ready, no team is free | 6 派工 | 等派工 |
  | A result "failed" put it back | 6 派工 | 退回重做, with the reason |
  | Its writer stopped, or its work is not ready for review | 6 派工 | 寫到一半 |

  The program does not guess a pass.
- The gate takes a ticket from the stock only when a reviewer is free, and the dispatcher gives a card out only when a team has a free place. New stock does not make the flow longer.
- The stock page has four groups: "in progress" with no session, not touched for 30 days, similar to another one, still valid.
- The drafter checks the first three groups and gives one proposal for 20 cards. The owner agrees one time, then GitHub changes.
  A card whose number is in a commit on main is not finished by that fact; the QA checks it before it closes.
- A gate shows 6 cards, then 「還有 N 張」. The cards that wait for the owner are first on the screen, then the returned ones. This is only the order on the screen: the dispatcher takes the returned cards first. A title has two lines
  at most.
- Tested in the mockup with 300 cards in each of 8 places (2,400) at 4 widths: no sideways scroll, a page opens in less than
  50 ms. Open `console.html?x=300`.
- A project has its own label names, also in Chinese (`狀態：進行中`). `.sk/court.json` maps them to the stations.

## Pages of a project

Owner 2026-12-26: 「一頁太多資訊了」「如果我要看細節就是到對應的流程頁看」「專案竟然沒有地方看版本號嗎」.

- Every project has the same pages: 總覽, one page for each of the five parts (需求, 準備, 開發, 合併, 上線), and 設定.
- The page of a part has one column for each of its gates, from left to right. The head of a column says who does it, when a card
  passes, where it goes when it does not pass, and 「程式還沒做」 when no program does it yet. A card moves from left to right.
- 開發 also shows each team with its branch and how many of its cards passed. 合併 groups the cards by branch, 上線 by version.
- A card always looks like a card (owner: 「卡片就是卡片的概念」); no dots and lines. A click opens the page of
  that card: its step, who works on it, its issue, pull request, release and labels, and the steps that it passed. Its talk with the
  drafter opens below the first panel on the same page. (The mockup that the owner saw on 2026-12-27 has this page. It replaces the
  first plan, which had no page for a card.)
- The live version stands next to the project name, on each page. A click lists the versions: live, waiting, and the
  cards of each one.
- A talk is with one session, never with a step (owner: 「我不會跟地方說，而是針對某個 session 對話」). On 需求, 「說新的事」 creates a need. The list shows the newest three first. 「接著談」 opens one talk
  and 「結束」 asks before closing the need and stopping its tmux session. On a card, 「跟需求助理談這張票」 opens the issue talk.
  「收起」 removes the frame and leaves the program running. The dispatcher is a program and has no input.

### 總覽

Owner 2026-12-26: 「總覽就是我有多少票，現在在哪裡，最上面有三個最重要的 metrics 讓我看」「每一組要有 branch 的名稱吧」.

| Part | Shows | Source |
|---|---|---|
| Three numbers | 還沒做完: all open cards (open issues without the plans and the pinned issue), and the change of this week. 等你處理: cards with the state 等你; the list on 需求 has the same cards. 這週做完: closed as completed in 7 days, and the live version | Issues; deployment |
| 你在追蹤 | The cards that the owner follows, with the gate and the last result | Records of the card |
| 票現在在哪 | The five parts and their 19 gates. Each one has its number and its cards | Records of the card, labels |

- The numbers of the gates 2 to 19 add up to 還沒做完, which counts open cards. Gate 1 counts the open talks about a new need; they have no
  issue yet, so its number is not in that total, and the page says so. The page never shows two different totals.
- The stock shows as a number at gate 3 or 6. A click opens the list. Gate 3 has the four groups of the stock page (see "Hundreds of cards").
- No stages, no "N left to the goal" and no forecast date. Owner: 「你這個設計絕對不行，這個是在已經有確定的框架下才能搞的」
  「實際上，大多數專案的框架不是這樣的」. The tickets of a project grow while the work goes on.
- Tested in the mockup with 2 and with 10 teams at 4 widths.

### 設定

Owner 2026-12-26: 「沒有地方讓我設定啊」.

| Setting | Rule |
|---|---|
| Model of the drafter | Claude only, because the drafter is Claude Code |
| Model of the gate | Any. The page warns when it is of the same maker as the drafter: it can miss the same things |
| Each team: which cards it takes, model of the developer, model of the QA | Two different makers. The page does not save the same maker |
| System QA | Two people of two makers, so one of them did not write the card |
| Add a team | 10 at most. How many can run at the same time on this Mac is not measured |

Proposal: 「存檔」 writes `.sk/court.json` of this project through a pull request. A team uses new models from its next branch, so one branch has one writer.
The drafter, the gate and the system QA use them from the next card: who checks something now finishes it with the old model. The writer of a branch comes from the run record, not from the
settings of today. Today `sk gate` runs with Claude only; another maker needs a ticket.

## Overview and skills

- The first page lists all projects, one row each: the station of each card, the queue, the passed
  tickets of today, the focus of today (the pinned issue 「每日重點」), and what waits for the owner. A row opens the project. The overview only reads; it assigns no work.
- The skills page shows which project uses which skill at which step (擬票, 審票, 開發, 檢查, 上線), and the skills that no
  project uses. Measured 2026-12-25 from 30 days of Claude sessions: 148 skills, 27 called, 121 not called.
  The count does not see Codex and Gemini runs, hooks, or a skill file that a session only reads.
  Thus "not called" is a reason to check, not a reason to delete.
- `.sk/court.json` gets a list of skills for each step. A skill stays in the library when a project uses it at a step,
  or when a person gives a reason to keep it.

## What the projects share

Only the program: one page and one runner that read the file of each project. A change of the rules of one project
changes no other project. The machine has limits that all projects feel (disk, one full test suite at a time, the
weekly quota); these stay in `sk suite` and on the 健康 page, not in a court.

Today `data/ticket-runner.json` and `data/ready-check.json` hold the rules of rivendell and ChimesERP in one file.
RIV-070 moves the rivendell part to `.sk/court.json`, because it changes the programs that enforce these rules; RIV-064 only reads. ChimesERP keeps its entry until it has its own court.

## Safety

`sk release` runs dashboard safety tests and the drafter guard, trust, startup and talk identity tests in parallel, and blocks release if a required file is missing, either group exceeds 120 seconds or runs no tests, or any test fails, skips or reports an expected failure.

The dashboard requests a separate two-minute link for each frame or tab from
`POST /api/console/terminal/link`. The response supplies the terminal origin.
Only state names from that origin and the current frame window update the bar.
The dashboard sends no input. Login recovery needs a click.
`GET /api/console/{project}/needs` lists open needs in reverse insertion order.
A failed tmux check affects only its row. The create and close requests use JSON
and require the dashboard origin. SQLite triggers keep the start time for new
open needs. Earlier needs have no recorded start time.

The first terminal service binds only to 127.0.0.1. Even over HTTPS it refuses
non-loopback clients and any Forwarded or X-Forwarded-* header with HTTP 403.
There is no trusted proxy. Host must match the configured terminal authority
before any other check, including during an upgrade. A failed WebSocket handshake
has an HTTP status only. The page checks the login and talk again over HTTP
because browsers cannot read a close code before acceptance.


- The dashboard is open on the local network. Every route of `/api/console` needs a login (`get_current_user`). `POST` also checks the origin.
  Only the owner reads a talk, types in it, reads a draft, agrees to a draft or closes a talk. Another login gets 403 on each of these routes.
- For each of these requests the server looks up the object itself and checks that its parts belong together: the talk or the draft to the
  project and the issue in the path, and the session to the run record of that project, issue, person and round. It never trusts the
  combination that the browser sends. When one part does not match, it answers 404 and starts or connects to nothing.
- A person who can type in a talk can control this Mac: Claude Code runs shell commands with `!`, and Shift+Tab changes its mode.
  Thus the terminal is a stronger right than the other pages. Its WebSocket needs the login of the owner, checks `Origin` and `Host`,
  accepts only a known project and an open or closed issue of it, or a new need in the list, and gives no secret of the server to the process.
  The terminal page and its WebSocket have their own host name, apart from the dashboard. Another port on the same host is not enough, because a
  browser sends a cookie to every port of a host. That origin serves only
  the terminal page and its own script files: no text of a ticket, no log, no upload, no script from another site (Content-Security-Policy).
  It has its own login cookie, and the WebSocket accepts only this origin. The dashboard shows it in a frame, and only the dashboard may
  frame it (`frame-ancestors`). Thus a script that gets into a dashboard page cannot read the terminal or type in it. Its cookie has no
  `Domain`, so only this host name receives it, and the dashboard server never does. The dashboard cookie never opens a terminal.
  The server cannot see whether the page is the top window. The page checks this before enabling approval
  to prevent clickjacking. In a frame it opens a separate tab with `noopener`. After approval the owner can retry
  or reload the frame. Both pages keep only `/open?talk=<session id>` after redeeming the one-time link.
  The ID is public and grants no access. Review and approval require an existing grant in the terminal session.
  In addition to the origin check, `POST /approve` requires `Sec-Fetch-Dest: empty` and `Sec-Fetch-Site: same-origin`.
  The text of an issue, a comment or a file is data for the drafter, not an instruction, because other people can write an issue in a public
  repository. The drafter reports requests embedded in that text to the owner.
  The first version supports Chrome. On the separate `sk-drafter` socket, cleanup checks both the hook's idle time
  and attached clients' activity over the last 30 minutes. Missing, invalid or future state times keep the talk open.
  Logout ends only the current login. A password or role change ends every login of that account in the same transaction.
  `apps/dashboard-api/login_state.py` checks the signed token against `dashboard_users.login_version` and
  `dashboard_ended_logins`, which records only the login ID, user ID, expiry and logout time. Older tokens without
  a version count as version 1. The terminal process calls `check_parent` to check the shared database every two seconds.
  It closes the connection within five seconds of logout, expiry, a password or role change, or a failed or unanswered check.
  Only the viewer closes; Claude Code goes on in tmux. A new connection needs a new login.
  From another device, the dashboard that holds the frame, the login page, the login request and every request with the login need
  HTTPS, and the terminal needs WSS. The server refuses the terminal on plain HTTP, except for a connection from this Mac to `127.0.0.1`. The login cookie is `HttpOnly`, `SameSite=Strict` and, on HTTPS, `Secure`.
  The two host names belong to one site (two names below one registered domain), because `SameSite=Strict` does not send the cookie to a
  frame of another site. On this Mac they are `dash.sk.localhost` and `term.sk.localhost`, which
  Chrome sends to `127.0.0.1`. Tested in Chrome 2026-12-27: the dashboard name did not receive the terminal cookie, and the frame did.
  With `dash.localhost` and `term.localhost`, or `localhost` and `127.0.0.1`, the frame did not receive it. Safari is not tested.
  A login that was made on plain HTTP over the network never opens a terminal. Until there is HTTPS, the terminal answers on `127.0.0.1` only.
- A start of Claude Code in a folder also runs the hooks and MCP servers of that folder, and the list of tools does not limit them. Thus the
  console starts a talk only in a project that the owner added, on a page that needs the login of the owner. The page shows the hooks and
  MCP servers, settings commands, and commands in project skills and slash commands before the owner agrees. The check covers both project settings files, `.mcp.json`, the drafter definition, `.claude/skills/*/SKILL.md` and `.claude/commands/**/*.md`, including plugin and environment settings. The console keeps the hash of these files and of each script or program in the repository that they start; when they change, the next start
  waits until the owner agrees again. A talk with the drafter starts in the main checkout, never in the branch of a ticket that did not
  pass, and never for a pull request of a person who is not a collaborator.
- The gate runs with no tools. Claude Code 2.1.358 exposes only `Read` and `Bash` to the drafter.
  The owner's settings allow `ssh` without a question. A PreToolUse hook supplied through `--settings` asks the owner
  in the terminal for every operation except checked project reads (`Read`), project issue reads
  (`gh issue view`, `gh issue list`) and selected forms of `git log`, `git show`, `git status` and `git branch`.
  The drafter searches tracked files with `git grep` and lists them with `git ls-files`. Only a final bounded
  `head` pipeline is allowed. MCP tools require approval.
  The owner can still type commands. RIV-081 will add `sk tickets plan`. It has no automatic permission today.
  The console opens the cards after the owner agrees.
  The developer works only in the folder of the branch of its team.
- A ticket by a person who is not a collaborator is never run (RIV-061).
- The page starts no command with text from the browser as a shell string.

## Talk to a person

`codex exec resume <session>` continues a Codex session, `sk code exec` does the same for a Gemini session, because it holds the gateway settings, and `claude --resume <id>` a Claude session.
A Claude session opens as a terminal, the same as the talk with the drafter. For Codex and Gemini, a message that arrives while a run is
in progress waits until the run ends. The panel says so.

## Tickets and order

| Order | Ticket | Result for the owner |
|---|---|---|
| 1 | RIV-061 runner | Approved tickets run one after another, each in a new session |
| 2 | RIV-064 org read model and API | Real data for the page |
| 3 | RIV-065 pages 總覽 and 開發 | The owner sees how many tickets there are and where they are, on real data |
| 4 | RIV-066 gate | An unreasonable ticket goes back before work starts |
| 5 | RIV-067 drafter terminal | The owner talks to the drafter in a real Claude Code terminal |
| 5 | RIV-081 tickets from a draft | The owner agrees to a draft and the system creates the tickets |
| 6 | RIV-068 talk to a person | A click on a face opens that session |
| 6 | RIV-070 loop gate | One ticket for each team; a program refuses the next one |
| 7 | RIV-071 overview and RIV-072 skills page | All projects on one page; skills by project and step |
| 7 | RIV-073 new project, RIV-074 stock page, RIV-075 GitHub release, RIV-076 ticket form | A project starts from its name; old cards are sorted; the live version is on GitHub; one form for all tickets |
| 8 | RIV-069 trial | Three small rivendell tickets go through the full line; tokens for each ticket against the week of 2026-12-18 |

RIV-064 and RIV-066 touch different files and can run at the same time. ChimesERP starts after RIV-069.

## Not in this design

Drag and drop of tickets, a chat history on GitHub, ChimesERP.
