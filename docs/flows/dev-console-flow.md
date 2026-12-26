# User flow: development console (RIV-062)

The owner approved this flow on 2026-12-25: 「照三省架構開始做」「UX flow 要這樣處理」.
On 2026-12-26 the names became plain: 「不要用州府這種感覺的好嗎」. The old names are in the design, "Names before 2026-12-26".
Mockup: `apps/dashboard-web/mockups/dev-console/console.html`. Design: `docs/design/2026-12-25-dev-console-sd.md`.

## The first page

The owner opens the console on the list of all projects: one row for each project. A click opens the 總覽 of that project: three
numbers (還沒做完, 等你處理, 這週做完), then where the tickets are: 需求, 審票, 開發, 合併上線. GitHub holds the station.

## Main path

```mermaid
flowchart TD
    A([Owner opens the console]) --> P[All projects: select one]
    P --> B[總覽 of this project:<br/>three numbers, where the tickets are]
    B --> C{What does the owner say<br/>to the drafter?}
    C -->|A question| D[The drafter answers. No ticket]
    C -->|A bug or a need| G[需求: the drafter asks until it understands,<br/>says 我的理解, the owner agrees,<br/>then the cards are opened]
    G --> H{審票: is the ticket reasonable?}
    H -->|No, first time| G
    H -->|No, second time| I[The drafter asks the owner]
    I --> G
    H -->|Yes| J[調度: the program gives the card<br/>to a team with a free place]
    J --> K[開發: the developer does the card<br/>in the branch of the team]
    K --> L{QA of the team:<br/>is this card correct?}
    L -->|No, first time| K
    L -->|No, second time| J
    L -->|Yes| V{Did all cards of<br/>this branch pass?}
    V -->|No| K
    V -->|Yes, the whole branch| M[合併上線 1: the program<br/>merges into main]
    M --> Q{合併上線 2, system QA:<br/>is the whole system correct?}
    Q -->|No: revert the merge| K
    Q -.->|A new need: by itself,<br/>it does not stop the release| G2[需求: the drafter writes the ticket]
    G2 --> H
    Q -->|Yes| R[合併上線 3: the program<br/>releases, live, card closed]
    R --> O[The page shows the live version]
```

## Side paths (not often)

| The owner clicks | The page shows | A message there goes to |
|---|---|---|
| 審票 | Three 審票員 with their cards | the one that the owner selects |
| 開發 | One row for each team, with its branch and its cards in four columns | nobody; a click opens one team, and there the owner selects its developer or its QA |
| 合併上線 | Three steps: merge, system QA, live | the system QA, when the owner selects it. The other steps are a program |
| 還沒審, or 停住 | The open tickets that nobody works on, in four groups | the drafter, who gives one proposal for 20 cards |
| 設定 | The models of each person, which cards a team takes, 加一組 | nobody |
| A card | Its own page: its step, who works on it, its issue, pull request, version and labels, the steps that it passed, and its talk | the session that holds the card, or the drafter about this card |

「總覽」 goes back in one click.

## Rules for the screen

- Each project has its own people, rules and chat. The page shows one project at a time.
- Orange means one thing: the owner must do something. On the list of projects it marks the project.
- A card that waits for the owner stays at its station with the flag `owner:decide`. 需求 lists all of them, with the question, the choices and a link to the ticket.
- The numbers of the four places on 總覽 add up to 還沒做完.
- A written ticket never stands before 需求. Not checked: at 審票. Passed and no free team, or stopped: at 開發.
- On a phone, one level is visible at a time. The input is at the bottom when a session is selected; on 總覽 and 需求 it is the one of the drafter.
- The talk is the real Claude Code in the page. The talk of a ticket opens on the page of its card; a new need opens on 需求.
  When the page closes, the talk goes on. The same card opens it again.
