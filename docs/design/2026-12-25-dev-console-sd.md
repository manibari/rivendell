# RIV-062 Development console: system design

Date: 2026-12-25. The owner approved the structure: 「中書(擬稿) -> 門下(把關) -> 尚書(執行)」,
「我基本上只跟中書講話，由中書主辦操事」, 「門下是在審 票本身是否合理」「而不是執行是否合理」, 「QA 規 尚書」,
「開發跟 QA 應該要是同一組的前後關係吧」「就像 太守 <-> 刺史 的關係」.
Second decision of the same day: 「每個專案有自己的一套體制」「不要讓所有專案都共用一套體系」「這樣太亂」.
Flow: `docs/flows/dev-console-flow.md`. Mockup: `apps/dashboard-web/mockups/dev-console/console.html`.

## Words

| English term (code, documents) | Chinese on the screen | Meaning |
|---|---|---|
| court | 一套三省 | The three offices, the people, the rules and the chat of one project. |
| drafter | 中書省 | Talks with the owner. Writes tickets. Reports. |
| gate | 門下省 | Decides if a ticket is reasonable. Can return it. |
| executive | 尚書省 | Reads an approved ticket and assigns it. Holds the teams of its project. |
| team | 組 | One developer and one QA. The work goes forward from the developer to the QA and comes back when it does not pass. |
| seat | 組員 | A named place, for example `Gemini 1`. It has a job: 開發 or QA. |
| session | session | The memory behind a seat for one ticket. |
| stack | 手上的票 | The tickets of a seat: in work and waiting. |

A seat stays. A session belongs to one ticket and ends with it.

## Decisions

| Subject | Decision | Why |
|---|---|---|
| One court for each project | Each project has its own drafter, gate, executive, people, rules and chat. Nothing is shared: no common drafter, no ticket that goes to another project. The page shows one project at a time. | Owner decision. One shared set is a mess. |
| Hand-off | Only a ticket (GitHub issue) goes from one office to the next. | No office needs the memory of another. |
| Memory of drafter, gate, executive | None. Each wake starts a new session, reads a short status page and the last messages, and ends. | A long session reads itself again at each step. |
| Memory of a seat | One session for each ticket. It stays until the ticket passes QA, then it is cleared. | The writer needs its context when QA returns the work. |
| Gate and QA | The gate reads the ticket only. QA reads the work only. | Owner decision. |
| Developer and QA | They are a fixed pair in one team. The QA uses another executor than the developer. The QA does the cross review before the merge and the acceptance after it, each in a new session. The first return goes to the developer. The second return goes to 尚書省, because the QA does not report to the person it checks. | Owner decision. A fixed pair needs no search for a reviewer, and no one reviews their own work. |
| Work that needs no judgement | A program does it: the queue, the next ticket, the send to QA, the clearing. | It uses no tokens. |
| First project | rivendell. ChimesERP comes after the trial. | Owner decision. |

## Measured cost of one wake (2026-12-25, one sample each)

| How the session starts | Input tokens |
|---|---|
| `claude -p` with all settings, tools and rules (5 turns, it tried to read files) | 118,678 |
| `claude -p` with a short `--system-prompt`, `--tools ""`, `--strict-mcp-config`, `--setting-sources ""` (1 turn) | 706 |

The two runs did not do the same work, so the ratio is not a saving. It shows that a wake can be small.
The drafter thus gets its facts from the program, as text in the prompt, and not from tools.

## Parts

| Part | Place | Does | Does not |
|---|---|---|---|
| Org read model | `platform/console/org.py` | Joins issues, runner state, code-run records and `claude agents` of one project into offices, teams (developer and QA) and stacks | write anything |
| Console API | `apps/dashboard-api/routes/console.py` | `GET /api/console/{project}/org`, `.../ticket/{id}`, `GET` and `POST .../chat/{thread}`. Each route has the project in its path | hold business rules |
| Drafter | `platform/console/drafter.py` | One wake: classify the message, answer, or draft tickets for its own project | run commands, write code |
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
Two returns of one ticket: the drafter asks the owner.

## Data

| Data | Owner of the write | Place |
|---|---|---|
| Ticket, gate result, status | `scripts/tickets.py` | GitHub issue |
| Chat messages | drafter part of the console API | `~/.local/state/sk/console/<project>/chat.db` (SQLite), this Mac only, one file for each project |
| Rules of a court: people, gate questions, limits, labels | a person | `.sk/court.json` in the repo of that project |
| Run of a session | runner, `code-run` | `~/.local/state/sk/runner/`, `~/.local/state/sk/code-runs/` (exist) |

Chat messages never go to GitHub by themselves. rivendell is a public repo: the drafter puts no customer name,
key or amount of a customer in a ticket, and `scripts/tickets.py` checks the draft before the create.

## The way of a card and its checks

Owner 2026-12-25 and 2026-12-26: 「這才是我要的機械檢查」「不然 chimeserp 積票問題會再發生」「部署完成後，卡片才算結案」
「尚書省分兩塊，一個管地方(branch)，一個館中央(merge 到 main)」「部署應該要回到尚書台，這是後，大 QA 是充當御史台的角色」
「中書省擬玩卡，哪就往下派了，不應該還在中書省看到狀態」.

A card is at one station only. When it goes on, it leaves the page of the station before.

| Page | Station | Who | What happens | Limit that a program enforces |
|---|---|---|---|---|
| 中書省 | draft | drafter model | Splits one plan into cards, asks the owner | At most 3 cards of a project wait for the owner |
| 門下省 | gate | one session for each card, 3 at the same time | Is the card itself reasonable? | A card with no pass does not go on |
| 尚書・地方 | assign | program | Gives the card to a team, decides who repairs a returned card | Only to a team with a free place |
| 尚書・地方 | 太守 | developer of the team | Writes on the branch of the team | 1 card in work; no next card while 2 cards wait for the 刺史 |
| 尚書・地方 | 刺史 | QA of the team, another model | Checks this one card | 1 card in check |
| 尚書・中央 | merge | program | One card at a time: newest main, tests, merge | No card without the pass of the 刺史 |
| 御史台 | big QA | a model that did not write the card | Acceptance of the card and a check of the whole product after the merge: old functions, access, data, speed | It changes no code |
| 尚書・中央 | release, live | program | Version, deployment, health check, close | No card without the pass of 御史台 |

- 御史台 does not belong to 尚書省. 尚書 does not judge its own result.
- A fault that 尚書・中央 or 御史台 finds goes back to 尚書・地方, and the 刺史 checks the repair again. The centre repairs nothing.
- 15 cards at most from merge to live. At the limit 尚書・地方 assigns no new card.
- `sk code exec` refuses a run that breaks a limit. There is no option to skip. Only a pull request that edits
  `.sk/court.json` changes a limit.
- Session: a new card opens a new session. A card that returns to the same team continues its session. A card that goes to
  another team starts a new session there.
- Return: the first return goes to the same team, the second to a team with another model. The owner can choose differently.
- No action for 30 min of awake time: the program starts the step again one time, then the card waits for the owner.
- `sk loop check` lists each card that breaks a rule and exits 1. `sk check` calls it, and the overview shows it.
- GitHub and the run records are the only facts. The program computes the place of a card; it keeps no second list.

Open, not decided by the owner:

1. Branch. Owner: 「理論上一組是一個 branch」. Proposal: one work folder for each team, with a short branch `team-1/<card>` for
   each card. With one long branch, a returned card stops the cards after it and cannot go to another team.
2. Deployment. Proposal: merge, 御史台 and release for each card; live in one batch each night. A small fix, and a card that
   changes the tables, goes live alone.

## Pages of a project

Owner 2026-12-26: 「一頁太多資訊了」「進入專案第一頁應該是看每張卡在哪」「如果我要看細節就是到對應的流程頁看」.
Every project has the same pages: 每張卡在哪, then one page for each office. The first page is a board:
one column for each station (中書省, 門下省, 尚書・地方, 中央合併, 御史台, 中央發版), with the cards in it. The overview shows the
same columns for each project. A card always looks like a card (owner: 「卡片就是卡片的概念」); no dots and lines. A click on a card opens the page of its station with the card marked. There is no separate card page.
One input at the bottom of each page talks to the office of that page.

## Overview and skills

- The first page lists all projects, one row each: the station of each card, the queue, the passed
  tickets of today, and what waits for the owner. A row opens the project. The overview only reads; it assigns no work.
- The skills page shows which project uses which skill at which step (擬票, 審票, 開發, QA, 上線), and the skills that no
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
RIV-064 moves the rivendell part to `.sk/court.json`. ChimesERP keeps its entry until it has its own court.

## Safety

- The dashboard is open on the local network. Every route of `/api/console` needs a login (`get_current_user`). `POST` also checks the origin.
- The drafter and the gate run with no tools. Text in a ticket or a message cannot start a command.
- A ticket by a person who is not a collaborator is never run (RIV-061).
- The page starts no command with text from the browser as a shell string.

## Talk to a person

`codex exec resume <session>` continues a Codex or a Gemini session, and `claude --resume <id>` a Claude session.
A message that arrives while a run is in progress waits until the run ends. The panel says so.

## Tickets and order

| Order | Ticket | Result for the owner |
|---|---|---|
| 1 | RIV-061 runner | Approved tickets run one after another, each in a new session |
| 2 | RIV-064 org read model and API | Real data for the chart |
| 3 | RIV-065 org chart page | The owner sees who does what, on real data |
| 4 | RIV-066 gate | An unreasonable ticket goes back before work starts |
| 5 | RIV-067 drafter chat | The owner says a need, a ticket appears |
| 6 | RIV-068 talk to a person | A click on a face opens that session |
| 6 | RIV-070 loop gate | One ticket for each team; a program refuses the next one |
| 7 | RIV-071 overview and RIV-072 skills page | All projects on one page; skills by project and step |
| 8 | RIV-069 trial | Three small rivendell tickets go through the full line; tokens for each ticket against the week of 2026-12-18 |

RIV-064 and RIV-066 touch different files and can run at the same time. ChimesERP starts after RIV-069.

## Not in this design

Drag and drop of tickets, a chat history on GitHub, ChimesERP.
