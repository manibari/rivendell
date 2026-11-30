# rivendell 管理中心 and 開發中心 (SD)

Status: approved by the owner 2026-11-30 (「可以，開發」). Date: 2026-11-30.
Owner: 「你也幫 rivendell 本身做一個管理中心跟開發中心吧」, then 「做」.
Standard: `spine-dev-center` (Yellow-Chick shape, PTI-ARES content).

## 1. Goal

The dashboard has two areas:

- 管理中心: what runs on this Mac now (sessions, executors, tokens, schedules, health, ports).
- 開發中心: rivendell's own development (what it is, what work is open, what shipped).

The owner reads both without asking a long Claude session (owner: 「在不吃長 session 的前提下做即時回報」).

## 2. Decisions

| # | Decision | Reason |
|---|---|---|
| D1 | The mode is the route prefix: `/ops/*` for 管理中心, `/dev/*` for 開發中心. Old routes redirect. | spine-dev-center rule 1; old bookmarks keep working. |
| D2 | A JWT login (spine-auth core: HS256, bcrypt, one access token) with one owner account; fixed roles owner and viewer (spine-rbac simplest tier). Every `/api/*` route needs the token except the login and an unauthenticated `/api/ping` for the watchdog. | Owner: 「直接用我們常用的權限管理系統 + 管理中心 + 開發中心 的模式」, 「這邊就用 jwt 登入就好，反正我就本地端，偶爾連外網看狀況」, 「反正權限不是重點，重點是好讀好看」. |
| D7 | Readability first: each page goes to the owner as screenshots at 1440 px and 375 px before it merges; DESIGN.md rules apply; one main fact per card, status color only for a real status. | Owner: 「重點是好讀好看」. |
| D3 | 開發中心 sources are files in Git: `docs/development/blueprint.json`, `TODOS.md`, `VERSION`, `CHANGELOG.md`, `docs/development/deliveries.md` (spine-roadmap light-tier format; changed from `.jsonl` on 2026-11-30 so that the fleet has one format). The API reads them through an allow-list. | spine-dev-center "A new system: the first day"; one writer (git commits). |
| D4 | Tickets get fixed IDs `RIV-NNN`. `ROADMAP.md` becomes a view of the open tickets; its old IDs (`R1b`, `W22-2`) stay as aliases in the ticket text. | spine-roadmap light tier. |
| D5 | One version for each merged ticket (feature = MINOR, other = PATCH), checked by a pre-push gate. | spine-versioning owner rule 2026-10-31. Today `VERSION` is 0.3.0, there are no tags, and no gate exists. |
| D6 | 助理 (`/avatar`) stays outside both areas. | It is a tool for the owner, not a status or a development page. |

## 3. Page map

| Area | Page | Route | Source (API) | Today |
|---|---|---|---|---|
| 管理中心 | 總覽 | `/ops` | `/api/overview` | `/` |
| 管理中心 | 即時開發 (new) | `/ops/live` | `/api/live` (exists, 82a8e1a) | none |
| 管理中心 | Token 用量 | `/ops/tokens` | `/api/tokens*` | `/tokens` |
| 管理中心 | 排程 (Agent) | `/ops/agents` | `/api/agents` | `/agents` |
| 管理中心 | 系統健康 (監控, 磁碟, 排程健康, 錯誤, Git, SSOT) | `/ops/health/*` | `/api/health*` | `/health/*` |
| 管理中心 | 部署與 port | `/ops/ports` | `/api/ports` | `/ports` |
| 管理中心 | 專案 | `/ops/projects` | `/api/projects*` | `/projects` |
| 開發中心 | 開發進度 (new) | `/dev/progress` | `/api/dev/tickets` (new, reads `TODOS.md`) | none |
| 開發中心 | 版本與交付 (new) | `/dev/versions` | `/api/dev/versions` (new, reads `VERSION`, `CHANGELOG.md`, `deliveries.md`) | none |
| 開發中心 | 開發藍圖 (new) | `/dev/blueprint` | `/api/dev/blueprint` (new, reads `blueprint.json`) | `docs/architecture/*.html` |
| 開發中心 | 技能庫 (總覽, 依角色, Harvest) | `/dev/skills*`, `/dev/harvest` | `/api/skills*`, `/api/harvest` | `/skills*`, `/harvest` |
| 開發中心 | 工作流程 | `/dev/workflow/*` | `/api/capabilities/playbooks/*` | `/projects/rivendell/workflow/*` |
| 開發中心 | 文件 | `/dev/docs/*` | `/api/docs/*` | `/docs/*` |

The sidebar shows one area at a time, with a switch at the top (管理中心 / 開發中心). Below 768 px the
switch is a segmented control in the top bar (DESIGN.md phone rule).

## 4. 即時開發 page

- Top: 「需要處理」 rows (waiting sessions, a tool call over 10 min, failed or no-result runs), each with
  its project and age.
- One card per active project: sessions (status, since, running call, context size), executor runs
  (running first, at most 8, then 「另有 N 個已完成」), the last 5 merges, the scheduled deploy line.
- Refresh every 15 s; the API caches for 5 s. The page shows the build time of the data.
- A source that the API cannot read shows as a red line (spine-dev-center rule 7).

## 5. 開發中心 links (rule 10)

Each ticket names one blueprint module. A blueprint box lists its tickets with status. A version
lists its tickets. Deep links: `/dev/progress?ticket=RIV-004`, `/dev/blueprint?m=<module>`,
`/dev/versions?version=0.4.0`.

## 6. Tickets

| ID | Ticket | Who | Needs |
|---|---|---|---|
| RIV-001 | TODOS.md with fixed IDs; ROADMAP.md open items move in | Claude (documents) | done |
| RIV-002 | `docs/development/blueprint.json`: modules with IDs, from `docs/architecture/repository-layout.md` | Claude (design) | RIV-001 |
| RIV-003 | Pre-push version gate and the deliveries ledger | codex | RIV-001 |
| RIV-012 | JWT login, owner account CLI, `/api/*` guard, `/api/ping`, login page | codex | auth scout |
| RIV-004 | Shell: two areas, route prefixes, sidebar switch, redirects, account menu | codex | RIV-012 |
| RIV-005 | 管理中心 › 即時開發 page | codex | RIV-004 |
| RIV-006 | 開發中心 › 開發進度 page and `/api/dev/tickets` | codex | RIV-001, RIV-004 |
| RIV-007 | 開發中心 › 版本與交付 page and `/api/dev/versions` | codex | RIV-003, RIV-004 |
| RIV-008 | 開發中心 › 開發藍圖 page and `/api/dev/blueprint` | codex | RIV-002, RIV-004 |
| RIV-009 | Token daily rollup tables (all-time view in about 1 s) | codex | running |

Done before this SD: live board builder and `/api/live` (82a8e1a), token rows in SQLite (6cd872e).

## 7. Open questions for the owner (answered 2026-11-30: all yes; see D2, D7)

1. Is the page map in section 3 right (skills and harvest in 開發中心, 助理 outside)?
2. D2: keep the existing write controls on the LAN as they are, or hide them until a login exists?
3. The mockup: `docs/mockups/2026-11-30-rivendell-centers.html`.
