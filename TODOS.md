# TODOS

Tickets of rivendell, with fixed IDs (`RIV-NNN`). This file is the source of the 開發中心 › 開發進度 page
(`docs/design/2026-11-30-rivendell-centers-sd.md`). A ticket is created here before code; a merged ticket is
`review` (待驗收) until the owner accepts it; only the owner closes a ticket (spine-roadmap, spine-dev-center).

Line format: `- [status] **RIV-NNN SLUG: title** — module: <blueprint module>; version: <x.y.z or ->; note`.
Status: ` ` open, `~` in progress, `r` review (merged, waits for the owner), `x` done (accepted), `-` dropped.
Old ROADMAP.md IDs stay as aliases in the note (`alias R1b`). ROADMAP.md becomes a view of this file.

## 管理中心 and 開發中心 (owner 2026-11-30: 「可以，開發」)

- [x] **RIV-001 TODOS-FILE: TODOS.md with fixed ticket IDs** — module: dev.tickets; version: -; Claude
- [x] **RIV-002 BLUEPRINT-FILE: docs/development/blueprint.json with module IDs** — module: dev.blueprint; version: -; Claude, from docs/architecture/repository-layout.md
- [r] **RIV-003 VERSION-GATE: pre-push version gate and deliveries ledger** — module: release; version: 0.4.0; alias ROADMAP 「rivendell 自身裝 version pre-push gate」; codex; commit 0f2a9d9
- [r] **RIV-012 LOGIN: JWT login, owner account CLI, /api/* guard, /api/ping, login page** — module: dashboard.auth; version: 0.4.0; codex; commit 9dfe5bb; owner: 「這邊就用 jwt 登入就好」
- [r] **RIV-032 SCRIPT-TOKEN: read-only token for local scripts; sk check and workflow-retro send it as Bearer** — module: dashboard.auth; version: 0.4.1; codex; commit 519e6a6; needs RIV-012 (both scripts get 401 after the login)
- [r] **RIV-033 PASSWORD-PROMPT-HINT: the password script says that typing shows nothing and keeps its window open after an error** — module: dashboard.auth; version: 0.4.2; Claude; owner 2026-12-01: 「為什麼還是沒有顯示密碼的部分」
- [r] **RIV-037 TSCONFIG-TEST-BUILDS: TypeScript skips the test build folders, so a stale .next-e2e cannot stop the production build** — module: dashboard.web; version: 0.5.1; Claude; found at the RIV-004 deploy 2026-12-01 (web down about 12 min)
- [ ] **RIV-034 OAUTH-GOOGLE: sign in with Google; the first sign-in of an allowed email makes its account** — module: dashboard.auth; version: -; codex; needs RIV-012; branch codex/riv-034-oauth-google commit 213bdab, accepted by Claude, waits for the prod deploy (owner 2026-12-01: 「Google Cloud Console 先等到我部署到 prod 再處理好了」); owner 2026-12-01: 「直接點選 google 帳號登入」「讀完之後自動建立好對應的帳號，以後用那個登入就好」
- [ ] **RIV-035 OAUTH-META: sign in with Meta (Facebook Login) on the RIV-034 provider frame** — module: dashboard.auth; version: -; codex; needs RIV-034; owner action: a Meta developer app
- [ ] **RIV-036 OAUTH-APPLE: sign in with Apple on the RIV-034 provider frame** — module: dashboard.auth; version: -; codex; needs RIV-034; owner action: Apple Developer Program membership and an HTTPS address (Apple refuses localhost)
- [r] **RIV-004 CENTERS-SHELL: two areas, /ops and /dev route prefixes, sidebar switch, redirects, account menu** — module: dashboard.web; version: 0.5.0; codex; commit 53e0681; needs RIV-012; owner 2026-12-01: 「可以，合併 RIV-004」
- [r] **RIV-005 OPS-LIVE-PAGE: 管理中心 › 即時開發 page, with executor agents counted per session** — module: monitoring.live; version: 0.6.0; codex; commit 34be4eb; needs RIV-004; owner 2026-12-01: 「每個 session 開多少 agent」「可以，合併 RIV-004，接著派 RIV-005」「合併繼續」
- [ ] **RIV-006 DEV-PROGRESS-PAGE: 開發中心 › 開發進度 page and /api/dev/tickets** — module: dev.tickets; version: -; codex; needs RIV-001, RIV-004
- [ ] **RIV-007 DEV-VERSIONS-PAGE: 開發中心 › 版本與交付 page and /api/dev/versions** — module: release; version: -; alias ROADMAP 「dashboard footer 顯示 VERSION」; codex; needs RIV-003, RIV-004
- [ ] **RIV-008 DEV-BLUEPRINT-PAGE: 開發中心 › 開發藍圖 page and /api/dev/blueprint** — module: dev.blueprint; version: -; codex; needs RIV-002, RIV-004
- [ ] **RIV-038 SKILL-TREEMAP-READABLE: 開發中心 › Skill 總覽 資料夾 treemap: an unlabeled black cell, frontend and knowledge labels on top of each other, white labels on light cells (docs, qa)** — module: dashboard.web; version: -; codex; seen with real data at the RIV-004 deploy 2026-12-01
- [ ] **RIV-039 PAGE-TITLES-MATCH-NAV: the page headings of 排程, 部署與 port and 專案 say the sidebar label (now Agent 管理, 部署管理, 專案管理)** — module: dashboard.web; version: -; codex; found in the manual rewrite 2026-12-01; owner 2026-12-01: 「你自動開票自動開發」「我建議是先開小票」
- [ ] **RIV-040 DEAD-PROJECT-SELECT: remove the 所有專案 select from the 管理中心 sidebar; it has no change handler and does nothing** — module: dashboard.web; version: -; codex; found in the manual rewrite 2026-12-01; a project switcher comes back as its own ticket when the project-based UI is designed
- [~] **RIV-014 SKILLS-FOLD-IN: write the mechanisms and lessons of this work into skills** — module: skills; version: -; Claude; owner: 「相關打磨與機制也都要併入 skills」

## Dashboard speed and live status (2026-11-30)

- [r] **RIV-010 LIVE-BOARD: live development board builder, GET /api/live, sk live** — module: monitoring.live; version: 0.4.0; commit 82a8e1a
- [r] **RIV-011 TOKEN-ROWS: token usage rows in SQLite, incremental ingest** — module: monitoring.usage; version: 0.4.0; commit 6cd872e
- [r] **RIV-009 TOKEN-ROLLUP: daily rollup tables for the all-time view** — module: monitoring.usage; version: 0.4.0; commit 0383735
- [r] **RIV-013 QUOTA-CHILD: quota refresh and account observer in child processes** — module: monitoring.usage; version: 0.4.0; commit 82104bf
- [ ] **RIV-015 QUOTA-FROM-ROWS: quota windows read usage.db instead of rescanning JSONL; slim usage.db (drop the unused covering index, drop jsonl_file_cache)** — module: monitoring.usage; version: -; codex
- [ ] **RIV-016 SQLITE-CLOSE: close the SQLite connections behind about 1,500 ResourceWarning lines in the API tests** — module: dashboard.api; version: -; codex

## From ROADMAP.md (open items, IDs kept as aliases)

- [ ] **RIV-017 FLOWVIEW-SUSPENSE: FlowView Suspense fix as one byte-exact commit** — module: dashboard.web; version: -; alias R1b
- [ ] **RIV-018 FAMILY-FISCAL-SECRET: family-fiscal production SECRET_KEY fail-loud and a new key** — module: projects; version: -; alias R3; owner action for the key
- [ ] **RIV-019 CONTAINERS-REBUILD: rebuild chimesflow-db and spms containers from the ~/code context** — module: deployment; version: -; alias R5
- [ ] **RIV-020 WSL-OPS: WSL clone, OPS_KEY and HEALTH_KEY env, crontab** — module: deployment; version: -; alias R2a; owner action about 30 min
- [ ] **RIV-021 AGENT-FAIL-ALERT: launchd agent exit not 0 sends a phone alert** — module: agents; version: -; alias R2b; Telegram is not configured
- [ ] **RIV-022 DUAL-STATE-ZERO: doctor, harvest, sales-material-health with exit 1 but output** — module: agents; version: -; alias W22-2
- [ ] **RIV-023 SKELETON-FIRST-PRODUCT: first real product from product-skeleton (ic-yms)** — module: spine; version: -; alias ROADMAP skeleton
- [ ] **RIV-024 SKELETON-FRONTEND: skeleton frontend half (Next.js and same-origin proxy)** — module: spine; version: -; alias ROADMAP skeleton; waits for a real need
- [ ] **RIV-025 SPINE-P2: spine-deploy, spine-swagger, spine-settings, spine-api-keys** — module: spine; version: -; alias ROADMAP spine P2
- [ ] **RIV-026 SCRAPER-SPINE: mops packages become a skill; audit against a second scraper** — module: spine; version: -; alias ROADMAP #16-18
- [ ] **RIV-027 WORKFLOW-CONTRACT: SKILL.md frontmatter inputs and outputs** — module: skills; version: -; alias W4-1
- [ ] **RIV-028 WORKFLOW-CARDS: dashboard card wall of workflows** — module: dashboard.web; version: -; alias W4-2; needs RIV-027
- [ ] **RIV-029 WORKFLOW-RUN: one-click run from a card into the agent log view** — module: dashboard.web; version: -; alias W4-3; needs RIV-012 (a write action needs the login)
- [ ] **RIV-030 SKILL-RETIRE: retire skills with a delete test** — module: skills; version: -; alias W4-4
- [ ] **RIV-031 INVOCATION-SPLIT: model-invoked or user-invoked per skill (description load)** — module: skills; version: -; alias W4-5
