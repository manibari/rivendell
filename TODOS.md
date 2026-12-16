# TODOS

Tickets of rivendell, with fixed IDs (`RIV-NNN`). This file is the source of the 開發中心 › 開發進度 page
(`docs/design/2026-11-30-rivendell-centers-sd.md`). A ticket is created here before code; a merged ticket is
`review` (待驗收) until the owner accepts it; only the owner closes a ticket (spine-roadmap, spine-dev-center).

Line format: `- [status] **RIV-NNN SLUG: title** — zh: <中文標題>; module: <blueprint module>; version: <x.y.z or ->; note`.
`zh` is the short Traditional Chinese title that the 開發進度 page shows; the bold title stays English.
Status: ` ` open, `~` in progress, `r` review (merged, waits for the owner), `x` done (accepted), `-` dropped.
Old ROADMAP.md IDs stay as aliases in the note (`alias R1b`). ROADMAP.md becomes a view of this file.

## 管理中心 and 開發中心 (owner 2026-11-30: 「可以，開發」)

- [x] **RIV-001 TODOS-FILE: TODOS.md with fixed ticket IDs** — zh: TODOS.md 固定編號的票; module: dev.tickets; version: -; Claude
- [x] **RIV-002 BLUEPRINT-FILE: docs/development/blueprint.json with module IDs** — zh: 開發藍圖檔：模組與編號; module: dev.blueprint; version: -; Claude, from docs/architecture/repository-layout.md
- [r] **RIV-003 VERSION-GATE: pre-push version gate and deliveries ledger** — zh: push 前的版本檢查與交付紀錄; module: release; version: 0.4.0; alias ROADMAP 「rivendell 自身裝 version pre-push gate」; codex; commit 0f2a9d9
- [r] **RIV-012 LOGIN: JWT login, owner account CLI, /api/* guard, /api/ping, login page** — zh: 帳號密碼登入與 API 保護; module: dashboard.auth; version: 0.4.0; codex; commit 9dfe5bb; owner: 「這邊就用 jwt 登入就好」
- [r] **RIV-032 SCRIPT-TOKEN: read-only token for local scripts; sk check and workflow-retro send it as Bearer** — zh: 本機腳本用的唯讀憑證; module: dashboard.auth; version: 0.4.1; codex; commit 519e6a6; needs RIV-012 (both scripts get 401 after the login)
- [r] **RIV-033 PASSWORD-PROMPT-HINT: the password script says that typing shows nothing and keeps its window open after an error** — zh: 設定密碼時提示打字不會顯示; module: dashboard.auth; version: 0.4.2; Claude; owner 2026-12-01: 「為什麼還是沒有顯示密碼的部分」
- [r] **RIV-037 TSCONFIG-TEST-BUILDS: TypeScript skips the test build folders, so a stale .next-e2e cannot stop the production build** — zh: 過期的測試 build 不再擋住正式 build; module: dashboard.web; version: 0.5.1; Claude; found at the RIV-004 deploy 2026-12-01 (web down about 12 min)
- [ ] **RIV-034 OAUTH-GOOGLE: sign in with Google; the first sign-in of an allowed email makes its account** — zh: 用 Google 帳號登入; module: dashboard.auth; version: -; codex; needs RIV-012; branch codex/riv-034-oauth-google commit 213bdab, accepted by Claude, waits for the prod deploy (owner 2026-12-01: 「Google Cloud Console 先等到我部署到 prod 再處理好了」); owner 2026-12-01: 「直接點選 google 帳號登入」「讀完之後自動建立好對應的帳號，以後用那個登入就好」
- [ ] **RIV-035 OAUTH-META: sign in with Meta (Facebook Login) on the RIV-034 provider frame** — zh: 用 Meta 帳號登入; module: dashboard.auth; version: -; codex; needs RIV-034; owner action: a Meta developer app
- [ ] **RIV-036 OAUTH-APPLE: sign in with Apple on the RIV-034 provider frame** — zh: 用 Apple 帳號登入; module: dashboard.auth; version: -; codex; needs RIV-034; owner action: Apple Developer Program membership and an HTTPS address (Apple refuses localhost)
- [r] **RIV-004 CENTERS-SHELL: two areas, /ops and /dev route prefixes, sidebar switch, redirects, account menu** — zh: 管理中心與開發中心兩區外框; module: dashboard.web; version: 0.5.0; codex; commit 53e0681; needs RIV-012; owner 2026-12-01: 「可以，合併 RIV-004」
- [r] **RIV-005 OPS-LIVE-PAGE: 管理中心 › 即時開發 page, with executor agents counted per session** — zh: 即時開發頁，含每個 session 派出的 agent 數; module: monitoring.live; version: 0.6.0; codex; commit 34be4eb; needs RIV-004; owner 2026-12-01: 「每個 session 開多少 agent」「可以，合併 RIV-004，接著派 RIV-005」「合併繼續」
- [ ] **RIV-006 DEV-PROGRESS-PAGE: 開發中心 › 開發進度 page and /api/dev/tickets** — zh: 開發進度頁; module: dev.tickets; version: -; codex; needs RIV-001, RIV-004
- [ ] **RIV-007 DEV-VERSIONS-PAGE: 開發中心 › 版本與交付 page and /api/dev/versions** — zh: 版本與交付頁; module: release; version: -; alias ROADMAP 「dashboard footer 顯示 VERSION」; codex; needs RIV-003, RIV-004
- [ ] **RIV-008 DEV-BLUEPRINT-PAGE: 開發中心 › 開發藍圖 page and /api/dev/blueprint** — zh: 開發藍圖頁; module: dev.blueprint; version: -; codex; needs RIV-002, RIV-004
- [ ] **RIV-038 SKILL-TREEMAP-READABLE: 開發中心 › Skill 總覽 資料夾 treemap: an unlabeled black cell, frontend and knowledge labels on top of each other, white labels on light cells (docs, qa)** — zh: Skill 總覽資料夾圖的標籤看得清楚; module: dashboard.web; version: -; codex; seen with real data at the RIV-004 deploy 2026-12-01
- [r] **RIV-039 PAGE-TITLES-MATCH-NAV: the page headings of 排程, 部署與 port and 專案 say the sidebar label (now Agent 管理, 部署管理, 專案管理)** — zh: 頁面標題與側欄名稱一致; module: dashboard.web; version: 0.6.1; codex; commit 861552b; found in the manual rewrite 2026-12-01; owner 2026-12-01: 「你自動開票自動開發」「我建議是先開小票」
- [r] **RIV-040 DEAD-PROJECT-SELECT: remove the 所有專案 select from the 管理中心 sidebar; it has no change handler and does nothing** — zh: 拿掉側欄沒有作用的專案選單; module: dashboard.web; version: 0.6.2; codex; commit 31bca65; found in the manual rewrite 2026-12-01; a project switcher comes back as its own ticket when the project-based UI is designed
- [~] **RIV-014 SKILLS-FOLD-IN: write the mechanisms and lessons of this work into skills** — zh: 把這次的機制與教訓寫進 skills; module: skills; version: -; Claude; owner: 「相關打磨與機制也都要併入 skills」

## Dashboard speed and live status (2026-11-30)

- [r] **RIV-010 LIVE-BOARD: live development board builder, GET /api/live, sk live** — zh: 即時開發看板後端與 sk live; module: monitoring.live; version: 0.4.0; commit 82a8e1a
- [r] **RIV-011 TOKEN-ROWS: token usage rows in SQLite, incremental ingest** — zh: Token 用量存進資料庫; module: monitoring.usage; version: 0.4.0; commit 6cd872e
- [r] **RIV-009 TOKEN-ROLLUP: daily rollup tables for the all-time view** — zh: Token 每日加總表; module: monitoring.usage; version: 0.4.0; commit 0383735
- [r] **RIV-013 QUOTA-CHILD: quota refresh and account observer in child processes** — zh: 額度更新改在子程序執行; module: monitoring.usage; version: 0.4.0; commit 82104bf
- [ ] **RIV-015 QUOTA-FROM-ROWS: quota windows read usage.db instead of rescanning JSONL; slim usage.db (drop the unused covering index, drop jsonl_file_cache)** — zh: 額度改讀資料庫，並精簡 usage.db; module: monitoring.usage; version: -; codex
- [ ] **RIV-016 SQLITE-CLOSE: close the SQLite connections behind about 1,500 ResourceWarning lines in the API tests** — zh: 關閉 API 測試中沒關的資料庫連線; module: dashboard.api; version: -; codex
- [r] **RIV-041 API-HANG-UNDER-LOAD: the API stops answering, even /api/ping, while the machine is loaded, and the web stays up** — zh: 電腦忙的時候 API 不再回應; module: dashboard.api; version: 0.6.3; codex; commit 821d9c8; cause (Claude, 03:55): the sidebar and the 排程 page call GET /api/agents every 5 s with no in-flight check; one call takes 0.4 s alone and 30 s under load, so the calls pile up (269 of 400 requests) and fill the thread pool; fix: one shared build with a 5 s cache, and the pages skip a poll while one is open or the tab is hidden; found 2026-12-02 03:19 (load 78 to 103, swap 27 GB, ChimesERP lanes): the watchdog restarted the API at 03:21 and 03:38; the hung process held 284 connections, its event loop waited for the GIL, and /api/agents ran git log children (zombies); a new process answered in 0.02 s at the same load; second cause (Claude, 04:10): launchd throttles a job with no ProcessType; the same code took 60 s for /api/live under launchd and 5 s from a shell; com.sk.dashboard.api and .web plists now have ProcessType Interactive (hand edit on this Mac, backup in the session scratchpad), and /api/live took 1.5 s at load 79; RIV-042 puts the setting in the repo
- [ ] **RIV-042 SERVICE-PLIST-PRIORITY: the dashboard service plists come from the repo with ProcessType Interactive** — zh: dashboard 服務的優先順序寫進 repo; module: dashboard.api; version: -; codex; needs RIV-041; no repo code writes com.sk.dashboard.{api,web,watchdog}.plist today (installed by hand 2026-08-03), so a new machine gets the throttled default again; sk check flags a dashboard plist with no ProcessType
- [r] **RIV-043 GEMINI-GATEWAY-PRICE: the Token 用量 page gives Gemini a cost from the company gateway's price list, not $0** — zh: Gemini 用量用 gateway 價目估花費; module: monitoring.usage; version: 0.6.4; codex; commit a12037f; owner 2026-12-14: 「由於沒上限，我發現我一直都沒有預估到這一塊，調整一下」; the gateway has no quota, so the page showed 「公司 gateway，不計費用」 and $0; prices from the gateway's /v1/model/info (2026-12-14); 30 days to 12-14: neon 1.20 B uncached input, 9.82 B cached input, 80 M output
- [r] **RIV-044 PROJECT-NAME-BY-REPO: the 專案用量 table has one row for each repo, not for each group folder or scratchpad** — zh: 專案用量照 repo 分，不再是 Chimes、Personal 這種上層資料夾; module: monitoring.usage; version: 0.6.5; codex, Claude fixed the name of a nested repo (NPI-DFM-Agent/platform) in review; commit ec638a6; owner 2026-12-17: 「這分法不對吧」; cause: the naming was written for the old Mac's `~/code/<repo>`, and this Mac has `~/Code/<group>/<repo>`, so ChimesERP and PTI-ARES showed as one row 「Chimes」 ($79,739), and scratchpad folders (rel-wt, platform, chain) showed as their own projects
- [r] **RIV-045 MEMORY-INDEX-SIZE: sk maintain keeps each Claude MEMORY.md small enough to load in full** — zh: 每晚檢查記憶索引大小，太大就縮短; module: platform.monitoring; version: -; Claude (rivendell operations, no executor); owner 2026-12-17: 「記憶索引要定期清吧」; cause: Claude Code loads only the first 24.4 KB, and the ChimesERP index was 35 KB, so new sessions did not see 49 of 189 entries; over 20 KB, the nightly step shortens the longest entries to 18 KB and moves the full text to the memory file; it removes no entry

## From ROADMAP.md (open items, IDs kept as aliases)

- [ ] **RIV-017 FLOWVIEW-SUSPENSE: FlowView Suspense fix as one byte-exact commit** — zh: FlowView 載入修正單獨成一個 commit; module: dashboard.web; version: -; alias R1b
- [ ] **RIV-018 FAMILY-FISCAL-SECRET: family-fiscal production SECRET_KEY fail-loud and a new key** — zh: family-fiscal 正式環境缺金鑰時直接報錯，並換新金鑰; module: projects; version: -; alias R3; owner action for the key
- [ ] **RIV-019 CONTAINERS-REBUILD: rebuild chimesflow-db and spms containers from the ~/code context** — zh: 從 ~/code 重建 chimesflow-db 與 spms 容器; module: deployment; version: -; alias R5
- [ ] **RIV-020 WSL-OPS: WSL clone, OPS_KEY and HEALTH_KEY env, crontab** — zh: WSL 端的複本、金鑰設定與排程; module: deployment; version: -; alias R2a; owner action about 30 min
- [ ] **RIV-021 AGENT-FAIL-ALERT: launchd agent exit not 0 sends a phone alert** — zh: 排程 agent 失敗時推播到手機; module: agents; version: -; alias R2b; Telegram is not configured
- [ ] **RIV-022 DUAL-STATE-ZERO: doctor, harvest, sales-material-health with exit 1 but output** — zh: doctor、harvest、sales-material-health 有輸出卻回報失敗; module: agents; version: -; alias W22-2
- [ ] **RIV-023 SKELETON-FIRST-PRODUCT: first real product from product-skeleton (ic-yms)** — zh: 用產品骨架做第一個真正的產品 (ic-yms); module: spine; version: -; alias ROADMAP skeleton
- [ ] **RIV-024 SKELETON-FRONTEND: skeleton frontend half (Next.js and same-origin proxy)** — zh: 產品骨架的前端; module: spine; version: -; alias ROADMAP skeleton; waits for a real need
- [ ] **RIV-025 SPINE-P2: spine-deploy, spine-swagger, spine-settings, spine-api-keys** — zh: spine 第二批：部署、API 文件、設定、API 金鑰; module: spine; version: -; alias ROADMAP spine P2
- [ ] **RIV-026 SCRAPER-SPINE: mops packages become a skill; audit against a second scraper** — zh: MOPS 爬蟲套件變成 skill，並用第二個爬蟲驗證; module: spine; version: -; alias ROADMAP #16-18
- [ ] **RIV-027 WORKFLOW-CONTRACT: SKILL.md frontmatter inputs and outputs** — zh: SKILL.md 標明輸入與輸出; module: skills; version: -; alias W4-1
- [ ] **RIV-028 WORKFLOW-CARDS: dashboard card wall of workflows** — zh: Dashboard 的工作流程卡片牆; module: dashboard.web; version: -; alias W4-2; needs RIV-027
- [ ] **RIV-029 WORKFLOW-RUN: one-click run from a card into the agent log view** — zh: 從卡片一鍵執行工作流程; module: dashboard.web; version: -; alias W4-3; needs RIV-012 (a write action needs the login)
- [ ] **RIV-030 SKILL-RETIRE: retire skills with a delete test** — zh: 退役 skill 前先跑刪除測試; module: skills; version: -; alias W4-4
- [ ] **RIV-031 INVOCATION-SPLIT: model-invoked or user-invoked per skill (description load)** — zh: 每個 skill 標明由模型或使用者觸發; module: skills; version: -; alias W4-5
