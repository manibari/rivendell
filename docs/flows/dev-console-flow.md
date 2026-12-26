# User flow: development console (RIV-062)

The owner approved this flow on 2026-12-25: 「照三省架構開始做」「UX flow 要這樣處理」.
On 2026-12-26 the names became plain: 「不要用州府這種感覺的好嗎」. The old names are in the design, "Names before 2026-12-26".
On 2026-12-27 the owner agreed to 19 gates in five parts (「我覺得可以了」). The table of the gates in the design is the source.
Mockup: `apps/dashboard-web/mockups/dev-console/console.html`. Design: `docs/design/2026-12-25-dev-console-sd.md`.

## The first page

The owner opens the console on the list of all projects: one row for each project. A click opens the 總覽 of that project: three
numbers (還沒做完, 等你處理, 這週做完), the cards that the owner follows, then the 19 gates in five parts: 需求, 準備, 開發, 合併, 上線.
The records on GitHub, and on this Mac the run records and the worktrees, say at which gate a card is.

## Main path

```mermaid
flowchart TD
    subgraph P1[一、需求]
        G1[1 釐清需求<br/>drafter] -->|No, asks again| G1
        G1 -->|the owner agrees,<br/>or it comes from the system QA| G2[2 開票<br/>drafter]
        G2 -->|No acceptance items: writes again| G2
        G2 -->|It has acceptance items| G3{3 審票<br/>gate}
        G3 -->|No| G2
    end
    subgraph P2[二、準備]
        G4{4 系統設計<br/>developer} -->|With a screen: the drawing is there| G5{5 看畫面<br/>owner}
        G5 -->|No| G4
        G4 -->|No screen| G6[6 派工<br/>dispatcher]
        G5 -->|Yes| G6
    end
    subgraph P3[三、開發]
        G7[7 寫程式<br/>developer] --> G8{8 測試<br/>developer}
        G8 -->|No, the same session repairs it now| G7
        G8 -->|Yes| G9{9 互審<br/>another maker}
        G9 -->|Yes| G10{10 逐條驗收<br/>QA}
        G10 -->|Yes| G11[11 等同組的票<br/>dispatcher]
    end
    subgraph P4[四、合併：the whole branch]
        G12{12 合併前測試<br/>dispatcher} -->|Yes| G13[13 合併<br/>dispatcher]
        G13 -->|main changed, or the merge stopped or was refused| G12
        G13 --> G14{14 整體 QA<br/>system QA}
    end
    subgraph P5[五、上線：one version]
        G15[15 出版本<br/>dispatcher] -->|No, again| G15
        G15 -->|Yes| G16{16 部署<br/>dispatcher}
        G16 -->|No: the version before,<br/>then again| G16
        G16 -->|Yes| G17{17 上線檢查<br/>dispatcher}
        G17 -->|Yes| G18{18 上線後 QA<br/>system QA}
        G18 -->|Yes| G19[19 結案<br/>dispatcher]
    end
    G3 -->|Yes| G4
    G4 -->|The ticket is not clear| G2
    G6 -->|A team starts it| G7
    G7 -->|The session stopped| G6
    G8 -->|No, and no session| G6
    G9 -->|No| G6
    G10 -->|No| G6
    G11 -->|All cards of the branch passed,<br/>and it is not a draft| G12
    G12 -->|No: the cards that caused it| G6
    G12 -->|No: the other cards wait| G11
    G14 -->|A fault of this merge: revert it| G6
    G14 -.->|An old fault or a new need: the drafter writes a new ticket| G1
    G14 -->|Yes| G15
    G17 -->|No: the version before| G6
    G18 -->|A severe fault of this version: the version before| G6
    G18 -.->|Another fault or a new need: the drafter writes a new ticket| G1
```

The diagram says where each card goes. A dotted line is a new ticket: the card itself goes on to the next gate. A card at gate 6 waits; a card at gate 7 has somebody who writes it now. A card that goes to gate 6
because a check failed stands first there; a card whose writer only stopped keeps its normal place.

## Side paths (not often)

| The owner clicks | The page shows | A message there goes to |
|---|---|---|
| One of the five parts | One column for each gate, with its cards and how many are 在做, 在等, 卡住, 等你 and 暫緩 | nobody; a click opens a card |
| A gate with many cards | 6 cards, then 「還有 N 張」 | nobody |
| 設定 | The models of each person, which cards a team takes, 加一組 | nobody |
| A card | Its own page: the three times, its gate, who works on it, the 19 gates, its issue, branch and version, the record, and its talk. At gate 5 also its drawings | the session that holds the card, or the drafter about this card |

「總覽」 goes back in one click.

## Rules for the screen

- Each project has its own people, rules and chat. The page shows one project at a time.
- Orange means one thing: the owner must do something. On the list of projects it marks the project.
- A card that waits for the owner stays at its gate: at gate 5 because its drawing has no answer, at each other gate with the flag `owner:decide`. The order of the states applies: a held card or a card in work is not 等你. 需求 lists all cards with the state 等你, with the question, the choices and a link to the ticket.
- The numbers of the gates 2 to 19 on 總覽 add up to 還沒做完. Gate 1 counts talks that have no ticket yet.
- A written ticket never stands before 需求. The ordered rules of the design ("Where a card is, from its records") decide its gate.
- On a phone, one level is visible at a time. The input is at the bottom when a session is selected; on 總覽 and 需求 it is the one of the drafter.
- The talk is the real Claude Code in the page. The talk of a ticket opens on the page of its card; a new need opens on 需求.
  When the page closes, the talk goes on. The same card opens it again.
