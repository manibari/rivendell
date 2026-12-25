# User flow: development console (RIV-062)

The owner approved this flow on 2026-12-25: 「照三省架構開始做」「UX flow 要這樣處理」.
Mockup: `apps/dashboard-web/mockups/dev-console/console.html`. Design: `docs/design/2026-12-25-dev-console-sd.md`.

## The first page

The owner opens the console on the overview: one row for each project. A click on a row opens the stations and the chat
of that project. A card stands at the station where it is now: 中書省, 門下省, 尚書省 (地方, 中央), 御史臺 (地方, 中央). GitHub holds the station.

## Main path

```mermaid
flowchart TD
    A([Owner opens the console]) --> P[Select a project:<br/>the last one is open]
    P --> B[中書省 of this project]
    B --> C{What does the owner say?}
    C -->|A question| D[中書省 answers. No ticket]
    C -->|A bug or a need| G[中書省 writes one ticket<br/>for each subject]
    G --> H{門下省: is the ticket reasonable?}
    H -->|No, first time| G
    H -->|No, second time| I[中書省 asks the owner]
    I --> G
    H -->|Yes| J[尚書省: reads the ticket<br/>and assigns it]
    J --> K[The developer of one team writes]
    K --> L{The QA of the same team:<br/>is the work correct?}
    L -->|No, first time| K
    L -->|No, second time| J
    L -->|Yes| M[Merge, release, acceptance]
    M --> N[Sessions of the ticket are cleared]
    N --> O[中書省 reports to the owner]
```

## Side paths (not often)

| The owner clicks | The panel shows | A message there goes to |
|---|---|---|
| 門下省 | Tickets in review, tickets returned with the reason | 門下省 |
| 尚書省 | Tickets in work, by team | 尚書省, for example "do this one first" |
| A person | The session: model, job, tickets | that session |
| A ticket | Who did which step, for how long | the ticket, as a comment |

「回中書」 is on every side path and goes back to the main path in one click.

## Rules for the screen

- Each project has its own three offices, people, rules and chat. The page shows one project at a time.
- The console opens on the 中書省 chat of the last project. An orange dot on another project name means that it needs the owner.
- A decision for the owner comes from the 中書省 of that project only, one at a time, with a link to the ticket.
- Orange means one thing: the owner must do something.
- On a phone, one level is visible at a time. 「跟中書省說」 is always at the bottom.
