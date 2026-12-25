# User flow: development console (RIV-062)

The owner approved this flow on 2026-12-25: 「照三省架構開始做」「UX flow 要這樣處理」.
Mockup: `apps/dashboard-web/mockups/dev-console/console.html`. Design: `docs/design/2026-12-25-dev-console-sd.md`.

## The first page

The owner opens the console on the overview: one row for each project. A click on a row opens the stations and the chat
of that project. A card stands at the station where it is now: 中書省, 門下省, 尚書省 (地方, 中央), 御史臺 (地方, 中央). GitHub holds the station.

## Main path

```mermaid
flowchart TD
    A([Owner opens the console]) --> P[Overview: select a project]
    P --> B[中書省 of this project]
    B --> C{What does the owner say?}
    C -->|A question| D[中書省 answers. No ticket]
    C -->|A bug or a need| G[中書省 asks until it understands,<br/>says 我的理解, the owner agrees,<br/>then it opens the cards]
    G --> H{門下省: is the ticket reasonable?}
    H -->|No, first time| G
    H -->|No, second time| I[中書省 asks the owner]
    I --> G
    H -->|Yes| J[尚書省 assigns the card to a 州]
    J --> K[地方 1, 刺史 of 尚書省:<br/>does the card]
    K --> L{地方 2, 監察御史 of 御史臺:<br/>is this card correct?}
    L -->|No, first time| K
    L -->|No, second time| J
    L -->|Yes| V{Did all cards of<br/>this branch pass?}
    V -->|No| K
    V -->|Yes, the whole branch| M[中央 1, 都省 of 尚書省:<br/>merges into main]
    M --> Q{中央 2, 侍御史 of 御史臺:<br/>is the whole system correct?}
    Q -->|No: revert the merge| K
    Q -->|Yes| R[中央 3, 都省 of 尚書省:<br/>release, live, card closed]
    R --> O[The page shows the live version]
```

## Side paths (not often)

| The owner clicks | The panel shows | A message there goes to |
|---|---|---|
| 門下省 | Three 給事中 with their cards | the 給事中 that the owner selects |
| 地方 | One row for each 州: 刺史 and 監察御史 with their cards | nobody; a click opens one 州, and there the owner selects its 刺史 or its 監察御史 |
| 中央 | Three steps: merge, check of the whole system, live | the 侍御史, when the owner selects it. 都省 is a program |
| A person | The session: model, job, tickets | that session |
| A card | The page of its step, with the card marked, its issue, pull request, version and labels | the session that holds the card |

「總覽」 goes back to the board in one click.

## Rules for the screen

- Each project has its own offices, people, rules and chat. The page shows one project at a time.
- The console opens on the overview of all projects. Orange on a row means that the project needs the owner.
- A card that waits for the owner stays at its station with the flag `owner:decide`. 中書省 lists all of them, with the question, the choices and a link to the ticket.
- Orange means one thing: the owner must do something.
- On a phone, one level is visible at a time. The input is at the bottom when a session is selected; on 總覽 and 中書省 it is the one of 中書省.
