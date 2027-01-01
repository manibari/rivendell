# Deliveries

One JSON block records each delivery. A ticket is accepted only when the owner sets `verified_on`.
Use `work_ids` to link tickets, `sources` to name requirement evidence, and `deployments` only for evidenced deployments.

```json
{
  "id": "riv-009-1201",
  "title": "管理中心與開發中心的地基：即時看板、token 入庫、登入、版本關卡",
  "version": "0.4.0",
  "delivered_on": "2026-12-01",
  "verified_on": "2026-12-23",
  "work_ids": [
    "RIV-009",
    "RIV-010",
    "RIV-011",
    "RIV-013",
    "RIV-012",
    "RIV-003"
  ],
  "sources": [
    "TODOS.md"
  ],
  "deployments": [],
  "release": {
    "previous_version": "0.3.0",
    "kind": "minor",
    "requirement_source": "TODOS.md#RIV-009"
  }
}
```

```json
{
  "id": "riv-032-1201",
  "title": "排程程式用的唯讀 token",
  "version": "0.4.1",
  "delivered_on": "2026-12-01",
  "verified_on": "2026-12-23",
  "work_ids": [
    "RIV-032"
  ],
  "sources": [
    "TODOS.md"
  ],
  "deployments": [
    {
      "environment": "local-development",
      "deployed_on": "2026-12-01",
      "evidence": "sk check liveness on 2026-12-01: agent_runs_readable ok with the script token; viewer GET 200, POST 403"
    }
  ],
  "release": {
    "previous_version": "0.4.0",
    "kind": "patch",
    "requirement_source": "TODOS.md#RIV-032"
  }
}
```

```json
{
  "id": "riv-033-1201",
  "title": "登入密碼腳本：說明打字不會顯示，出錯時視窗不關",
  "version": "0.4.2",
  "delivered_on": "2026-12-01",
  "verified_on": "2026-12-23",
  "work_ids": [
    "RIV-033"
  ],
  "sources": [
    "TODOS.md"
  ],
  "deployments": [],
  "release": {
    "previous_version": "0.4.1",
    "kind": "patch",
    "requirement_source": "TODOS.md#RIV-033"
  }
}
```

```json
{
  "id": "riv-004-1201",
  "title": "管理中心與開發中心兩區外框：側欄切換、新網址、舊網址自動轉址",
  "version": "0.5.0",
  "delivered_on": "2026-12-01",
  "verified_on": "2026-12-23",
  "work_ids": [
    "RIV-004"
  ],
  "sources": [
    "TODOS.md"
  ],
  "deployments": [],
  "release": {
    "previous_version": "0.4.2",
    "kind": "minor",
    "requirement_source": "TODOS.md#RIV-004"
  }
}
```

```json
{
  "id": "riv-037-1201",
  "title": "測試用的 build 資料夾過期時，不再擋住正式 build",
  "version": "0.5.1",
  "delivered_on": "2026-12-01",
  "verified_on": "2026-12-23",
  "work_ids": [
    "RIV-037"
  ],
  "sources": [
    "TODOS.md"
  ],
  "deployments": [],
  "release": {
    "previous_version": "0.5.0",
    "kind": "patch",
    "requirement_source": "TODOS.md#RIV-037"
  }
}
```

```json
{
  "id": "riv-005-1201",
  "title": "管理中心新增即時開發頁：各專案的 session、派出的 agent 數、執行任務與需要處理的事",
  "version": "0.6.0",
  "delivered_on": "2026-12-01",
  "verified_on": "2026-12-23",
  "work_ids": [
    "RIV-005"
  ],
  "sources": [
    "TODOS.md"
  ],
  "deployments": [],
  "release": {
    "previous_version": "0.5.1",
    "kind": "minor",
    "requirement_source": "TODOS.md#RIV-005"
  }
}
```

```json
{
  "id": "riv-039-1201",
  "title": "排程、部署與 port、專案三頁的頁面標題改成和側欄同名",
  "version": "0.6.1",
  "delivered_on": "2026-12-01",
  "verified_on": "2026-12-23",
  "work_ids": [
    "RIV-039"
  ],
  "sources": [
    "TODOS.md"
  ],
  "deployments": [],
  "release": {
    "previous_version": "0.6.0",
    "kind": "patch",
    "requirement_source": "TODOS.md#RIV-039"
  }
}
```

```json
{
  "id": "riv-040-1201",
  "title": "管理中心側欄拿掉沒有作用的「所有專案」選單",
  "version": "0.6.2",
  "delivered_on": "2026-12-01",
  "verified_on": "2026-12-23",
  "work_ids": [
    "RIV-040"
  ],
  "sources": [
    "TODOS.md"
  ],
  "deployments": [],
  "release": {
    "previous_version": "0.6.1",
    "kind": "patch",
    "requirement_source": "TODOS.md#RIV-040"
  }
}
```

```json
{
  "id": "riv-041-1202",
  "title": "API 不再被側欄每 5 秒一次的讀取塞滿，電腦忙的時候畫面也讀得出來",
  "version": "0.6.3",
  "delivered_on": "2026-12-02",
  "verified_on": "2026-12-23",
  "work_ids": [
    "RIV-041"
  ],
  "sources": [
    "TODOS.md"
  ],
  "deployments": [],
  "release": {
    "previous_version": "0.6.2",
    "kind": "patch",
    "requirement_source": "TODOS.md#RIV-041"
  }
}
```

```json
{
  "id": "riv-043-1214",
  "title": "Token 用量頁的 Gemini 照公司 gateway 價目估花費，不再是 $0",
  "version": "0.6.4",
  "delivered_on": "2026-12-14",
  "verified_on": "2026-12-23",
  "work_ids": [
    "RIV-043"
  ],
  "sources": [
    "TODOS.md"
  ],
  "deployments": [],
  "release": {
    "previous_version": "0.6.3",
    "kind": "patch",
    "requirement_source": "TODOS.md#RIV-043"
  }
}
```

```json
{
  "id": "riv-044-1217",
  "title": "專案用量照 repo 分，不再把 ChimesERP 和 PTI-ARES 併成 Chimes",
  "version": "0.6.5",
  "delivered_on": "2026-12-17",
  "verified_on": null,
  "work_ids": [
    "RIV-044"
  ],
  "sources": [
    "TODOS.md"
  ],
  "deployments": [],
  "release": {
    "previous_version": "0.6.4",
    "kind": "patch",
    "requirement_source": "TODOS.md#RIV-044"
  }
}
```

```json
{
  "id": "riv-047-1223",
  "title": "系統監控頁顯示磁碟可用空間和使用率",
  "version": "0.7.0",
  "delivered_on": "2026-12-23",
  "verified_on": "2026-12-23",
  "work_ids": [
    "RIV-047"
  ],
  "sources": [
    "TODOS.md"
  ],
  "deployments": [],
  "release": {
    "previous_version": "0.6.5",
    "kind": "minor",
    "requirement_source": "TODOS.md#RIV-047"
  }
}
```

```json
{
  "id": "riv-049-1223",
  "title": "票改由 GitHub issues 管理",
  "version": "0.8.0",
  "delivered_on": "2026-12-23",
  "verified_on": "2026-12-25",
  "work_ids": [
    "RIV-049"
  ],
  "sources": [
    "https://github.com/manibari/rivendell/issues/57"
  ],
  "deployments": [],
  "release": {
    "previous_version": "0.7.0",
    "kind": "minor",
    "requirement_source": "https://github.com/manibari/rivendell/issues/57"
  }
}
```

```json
{
  "id": "riv-050-1223",
  "title": "每張票一個 PR、互審並報上身分；全套線與快線",
  "version": "0.9.0",
  "delivered_on": "2026-12-23",
  "verified_on": "2026-12-25",
  "work_ids": [
    "RIV-050"
  ],
  "sources": [
    "https://github.com/manibari/rivendell/issues/58"
  ],
  "deployments": [],
  "release": {
    "previous_version": "0.8.0",
    "kind": "minor",
    "requirement_source": "https://github.com/manibari/rivendell/issues/58"
  }
}
```

```json
{
  "id": "riv-051-1224",
  "title": "直接推 main 會被擋下；sk pr 開 PR、跑互審、貼留言",
  "version": "0.10.0",
  "delivered_on": "2026-12-24",
  "verified_on": "2026-12-25",
  "work_ids": [
    "RIV-051"
  ],
  "sources": [
    "https://github.com/manibari/rivendell/issues/61"
  ],
  "deployments": [],
  "release": {
    "previous_version": "0.9.0",
    "kind": "minor",
    "requirement_source": "https://github.com/manibari/rivendell/issues/61"
  }
}
```

```json
{
  "id": "riv-052-1224",
  "title": "sk tickets check：列出資料不齊的 issue；issue 資料齊全的規則",
  "version": "0.11.0",
  "delivered_on": "2026-12-24",
  "verified_on": "2026-12-25",
  "work_ids": [
    "RIV-052"
  ],
  "sources": [
    "https://github.com/manibari/rivendell/issues/63"
  ],
  "deployments": [],
  "release": {
    "previous_version": "0.10.0",
    "kind": "minor",
    "requirement_source": "https://github.com/manibari/rivendell/issues/63"
  }
}
```

```json
{
  "id": "riv-053-1224",
  "title": "擋推送的檢查會跟著指令裡的 cd 判斷",
  "version": "0.11.1",
  "delivered_on": "2026-12-24",
  "verified_on": "2026-12-25",
  "work_ids": [
    "RIV-053"
  ],
  "sources": [
    "https://github.com/manibari/rivendell/issues/65"
  ],
  "deployments": [],
  "release": {
    "previous_version": "0.11.0",
    "kind": "patch",
    "requirement_source": "https://github.com/manibari/rivendell/issues/65"
  }
}
```

```json
{
  "id": "riv-054-1224",
  "title": "每晚稽核：列出沒照 PR 與互審規則走的合併",
  "version": "0.12.0",
  "delivered_on": "2026-12-24",
  "verified_on": "2026-12-25",
  "work_ids": [
    "RIV-054"
  ],
  "sources": [
    "https://github.com/manibari/rivendell/issues/67"
  ],
  "deployments": [],
  "release": {
    "previous_version": "0.11.1",
    "kind": "minor",
    "requirement_source": "https://github.com/manibari/rivendell/issues/67"
  }
}
```

```json
{
  "id": "riv-055-1224",
  "title": "合併與驗收走列點審查並由工具檢查；驗收通過由 AI 關票",
  "version": "0.13.0",
  "delivered_on": "2026-12-24",
  "verified_on": "2026-12-24",
  "work_ids": [
    "RIV-055"
  ],
  "sources": [
    "https://github.com/manibari/rivendell/issues/68"
  ],
  "deployments": [],
  "release": {
    "previous_version": "0.12.0",
    "kind": "minor",
    "requirement_source": "https://github.com/manibari/rivendell/issues/68"
  }
}
```

```json
{
  "id": "riv-060-1225",
  "title": "dev-test-speed：碰 SQL 行為的測試要在正式環境的資料庫引擎上跑",
  "version": "0.14.0",
  "delivered_on": "2026-12-25",
  "verified_on": null,
  "work_ids": [
    "RIV-060"
  ],
  "sources": [
    "https://github.com/manibari/rivendell/issues/75"
  ],
  "deployments": [],
  "release": {
    "previous_version": "0.13.0",
    "kind": "minor",
    "requirement_source": "https://github.com/manibari/rivendell/issues/75"
  }
}
```

```json
{
  "id": "riv-059-1225",
  "title": "sk suite run：全機一次只跑一套重測試",
  "version": "0.15.0",
  "delivered_on": "2026-12-25",
  "verified_on": null,
  "work_ids": [
    "RIV-059"
  ],
  "sources": [
    "https://github.com/manibari/rivendell/issues/74"
  ],
  "deployments": [],
  "release": {
    "previous_version": "0.14.0",
    "kind": "minor",
    "requirement_source": "https://github.com/manibari/rivendell/issues/74"
  }
}
```

```json
{
  "id": "riv-056-1225",
  "title": "合併把關工具支援各專案，擋法依專案和動作設定",
  "version": "0.16.0",
  "delivered_on": "2026-12-25",
  "verified_on": null,
  "work_ids": [
    "RIV-056"
  ],
  "sources": [
    "https://github.com/manibari/rivendell/issues/71"
  ],
  "deployments": [],
  "release": {
    "previous_version": "0.15.0",
    "kind": "minor",
    "requirement_source": "https://github.com/manibari/rivendell/issues/71"
  }
}
```

```json
{
  "id": "riv-057-1225",
  "title": "列點審查格式成為所有專案共用的一份範本",
  "version": "0.17.0",
  "delivered_on": "2026-12-25",
  "verified_on": null,
  "work_ids": [
    "RIV-057"
  ],
  "sources": [
    "https://github.com/manibari/rivendell/issues/72"
  ],
  "deployments": [],
  "release": {
    "previous_version": "0.16.0",
    "kind": "minor",
    "requirement_source": "https://github.com/manibari/rivendell/issues/72"
  }
}
```

```json
{
  "id": "riv-058-1225",
  "title": "sk ready：派工前檢查待驗收上限與票的必要內容",
  "version": "0.18.0",
  "delivered_on": "2026-12-25",
  "verified_on": null,
  "work_ids": [
    "RIV-058"
  ],
  "sources": [
    "https://github.com/manibari/rivendell/issues/73"
  ],
  "deployments": [],
  "release": {
    "previous_version": "0.17.0",
    "kind": "minor",
    "requirement_source": "https://github.com/manibari/rivendell/issues/73"
  }
}
```

```json
{
  "id": "riv-063-1225",
  "title": "standby session takes over a stalled night run",
  "version": "0.19.0",
  "delivered_on": "2026-12-25",
  "verified_on": null,
  "work_ids": [
    "RIV-063"
  ],
  "sources": [
    "https://github.com/manibari/rivendell/issues/83"
  ],
  "deployments": [],
  "release": {
    "previous_version": "0.18.0",
    "kind": "minor",
    "requirement_source": "https://github.com/manibari/rivendell/issues/83"
  }
}
```

```json
{
  "id": "riv-061-1225",
  "title": "排程程式：一張票開一個 session，做完自動關，再接下一張",
  "version": "0.20.0",
  "delivered_on": "2026-12-25",
  "verified_on": null,
  "work_ids": [
    "RIV-061"
  ],
  "sources": [
    "https://github.com/manibari/rivendell/issues/81"
  ],
  "deployments": [],
  "release": {
    "previous_version": "0.19.0",
    "kind": "minor",
    "requirement_source": "https://github.com/manibari/rivendell/issues/81"
  }
}
```

```json
{
  "id": "riv-062-1226",
  "title": "開發主控台的設計：三省一臺、票的格式、GitHub 對照",
  "version": "0.21.0",
  "delivered_on": "2026-12-26",
  "verified_on": null,
  "work_ids": [
    "RIV-062"
  ],
  "sources": [
    "https://github.com/manibari/rivendell/issues/82"
  ],
  "deployments": [],
  "release": {
    "previous_version": "0.20.0",
    "kind": "minor",
    "requirement_source": "https://github.com/manibari/rivendell/issues/82"
  }
}
```

```json
{
  "id": "riv-066-1226",
  "title": "門下省審票：五個問題，不合理就退回",
  "version": "0.22.0",
  "delivered_on": "2026-12-26",
  "verified_on": null,
  "work_ids": [
    "RIV-066"
  ],
  "sources": [
    "https://github.com/manibari/rivendell/issues/87"
  ],
  "deployments": [],
  "release": {
    "previous_version": "0.21.0",
    "kind": "minor",
    "requirement_source": "https://github.com/manibari/rivendell/issues/87"
  }
}
```

```json
{
  "id": "riv-077-1226",
  "title": "main 的檢查恢復綠燈",
  "version": "0.22.1",
  "delivered_on": "2026-12-26",
  "verified_on": null,
  "work_ids": [
    "RIV-077"
  ],
  "sources": [
    "https://github.com/manibari/rivendell/issues/103"
  ],
  "deployments": [],
  "release": {
    "previous_version": "0.22.0",
    "kind": "patch",
    "requirement_source": "https://github.com/manibari/rivendell/issues/103"
  }
}
```

```json
{
  "id": "riv-078-1226",
  "title": "每個 branch 一個 PR，每張票各自審查",
  "version": "0.23.0",
  "delivered_on": "2026-12-26",
  "verified_on": null,
  "work_ids": [
    "RIV-078"
  ],
  "sources": [
    "https://github.com/manibari/rivendell/issues/105"
  ],
  "deployments": [],
  "release": {
    "previous_version": "0.22.1",
    "kind": "minor",
    "requirement_source": "https://github.com/manibari/rivendell/issues/105"
  }
}
```

```json
{
  "id": "riv-079-1226",
  "title": "主控台設計改成新版：一般用語、四站總覽、調度、設定頁",
  "version": "0.23.1",
  "delivered_on": "2026-12-26",
  "verified_on": null,
  "work_ids": [
    "RIV-079"
  ],
  "sources": [
    "https://github.com/manibari/rivendell/issues/107"
  ],
  "deployments": [],
  "release": {
    "previous_version": "0.23.0",
    "kind": "patch",
    "requirement_source": "https://github.com/manibari/rivendell/issues/107"
  }
}
```

```json
{
  "id": "riv-080-1227",
  "title": "主控台的對話改成網頁裡真的 Claude Code",
  "version": "0.23.2",
  "delivered_on": "2026-12-27",
  "verified_on": null,
  "work_ids": [
    "RIV-080"
  ],
  "sources": [
    "https://github.com/manibari/rivendell/issues/109"
  ],
  "deployments": [],
  "release": {
    "previous_version": "0.23.1",
    "kind": "patch",
    "requirement_source": "https://github.com/manibari/rivendell/issues/109"
  }
}
```

```json
{
  "id": "riv-064-1227",
  "title": "主控台讀得到 GitHub 上每張票在哪一關、誰在做",
  "version": "0.24.0",
  "delivered_on": "2026-12-27",
  "verified_on": null,
  "work_ids": [
    "RIV-064"
  ],
  "sources": [
    "https://github.com/manibari/rivendell/issues/85"
  ],
  "deployments": [],
  "release": {
    "previous_version": "0.23.2",
    "kind": "minor",
    "requirement_source": "https://github.com/manibari/rivendell/issues/85"
  }
}
```

```json
{
  "id": "riv-083-1227",
  "title": "設計文件改成 19 關、五種狀態、每張票的時間",
  "version": "0.24.1",
  "delivered_on": "2026-12-27",
  "verified_on": null,
  "work_ids": [
    "RIV-083"
  ],
  "sources": [
    "https://github.com/manibari/rivendell/issues/113"
  ],
  "deployments": [],
  "release": {
    "previous_version": "0.24.0",
    "kind": "patch",
    "requirement_source": "https://github.com/manibari/rivendell/issues/113"
  }
}
```

```json
{
  "id": "riv-084-1227",
  "title": "主控台算得出每張票在第幾關、什麼狀態、花多久",
  "version": "0.25.0",
  "delivered_on": "2026-12-27",
  "verified_on": null,
  "work_ids": [
    "RIV-084"
  ],
  "sources": [
    "https://github.com/manibari/rivendell/issues/114"
  ],
  "deployments": [],
  "release": {
    "previous_version": "0.24.1",
    "kind": "minor",
    "requirement_source": "https://github.com/manibari/rivendell/issues/114"
  }
}
```

```json
{
  "id": "riv-061-1227",
  "title": "排程只做審過的票，關不掉的 session 會停下來，退回的票可以再出版本",
  "version": "0.25.1",
  "delivered_on": "2026-12-27",
  "verified_on": null,
  "work_ids": [
    "RIV-061",
    "RIV-064",
    "RIV-066",
    "RIV-085"
  ],
  "sources": [
    "https://github.com/manibari/rivendell/issues/81",
    "https://github.com/manibari/rivendell/issues/85",
    "https://github.com/manibari/rivendell/issues/87",
    "https://github.com/manibari/rivendell/issues/118"
  ],
  "deployments": [],
  "release": {
    "previous_version": "0.25.0",
    "kind": "patch",
    "requirement_source": "https://github.com/manibari/rivendell/issues/81"
  }
}
```

```json
{
  "id": "riv-065-1227",
  "title": "主控台正式頁面：總覽、五個部分的 19 關、每張票自己的一頁",
  "version": "0.26.0",
  "delivered_on": "2026-12-27",
  "verified_on": null,
  "work_ids": [
    "RIV-065"
  ],
  "sources": [
    "https://github.com/manibari/rivendell/issues/86"
  ],
  "deployments": [],
  "release": {
    "previous_version": "0.25.1",
    "kind": "minor",
    "requirement_source": "https://github.com/manibari/rivendell/issues/86"
  }
}
```

```json
{
  "id": "riv-088-1227",
  "title": "結案的票照日期排，看得到今天結了哪些、各花多久",
  "version": "0.27.0",
  "delivered_on": "2026-12-27",
  "verified_on": null,
  "work_ids": [
    "RIV-088"
  ],
  "sources": [
    "https://github.com/manibari/rivendell/issues/123"
  ],
  "deployments": [],
  "release": {
    "previous_version": "0.26.0",
    "kind": "minor",
    "requirement_source": "https://github.com/manibari/rivendell/issues/123"
  }
}
```

```json
{
  "id": "riv-082-1227",
  "title": "補上兩種少見的密碼寫法，畫面上也遮起來",
  "version": "0.27.1",
  "delivered_on": "2026-12-27",
  "verified_on": null,
  "work_ids": [
    "RIV-082"
  ],
  "sources": [
    "https://github.com/manibari/rivendell/issues/112"
  ],
  "deployments": [],
  "release": {
    "previous_version": "0.27.0",
    "kind": "patch",
    "requirement_source": "https://github.com/manibari/rivendell/issues/112"
  }
}
```

```json
{
  "id": "riv-086-1227",
  "title": "主控台多了「用量」頁：看得到哪個帳號快用完、各專案用了多少、哪張票最花",
  "version": "0.28.0",
  "delivered_on": "2026-12-27",
  "verified_on": null,
  "work_ids": [
    "RIV-086"
  ],
  "sources": [
    "https://github.com/manibari/rivendell/issues/119"
  ],
  "deployments": [],
  "release": {
    "previous_version": "0.27.1",
    "kind": "minor",
    "requirement_source": "https://github.com/manibari/rivendell/issues/119"
  }
}
```

```json
{
  "id": "riv-089-1227",
  "title": "驗過但判不出來的票顯示「卡住」，寫出缺什麼、下一步誰做",
  "version": "0.29.0",
  "delivered_on": "2026-12-27",
  "verified_on": null,
  "work_ids": [
    "RIV-089"
  ],
  "sources": [
    "https://github.com/manibari/rivendell/issues/126"
  ],
  "deployments": [],
  "release": {
    "previous_version": "0.28.0",
    "kind": "minor",
    "requirement_source": "https://github.com/manibari/rivendell/issues/126"
  }
}
```

```json
{
  "id": "riv-090-1227",
  "title": "一張票格式寫錯，不再讓全部的票讀不到，審票也會退回它",
  "version": "0.29.1",
  "delivered_on": "2026-12-27",
  "verified_on": null,
  "work_ids": [
    "RIV-090"
  ],
  "sources": [
    "https://github.com/manibari/rivendell/issues/129"
  ],
  "deployments": [],
  "release": {
    "previous_version": "0.29.0",
    "kind": "patch",
    "requirement_source": "https://github.com/manibari/rivendell/issues/129"
  }
}
```

```json
{
  "id": "riv-086-1227",
  "title": "用量頁的總數和「Token 用量」頁一致，點票一定進到那張票的頁面",
  "version": "0.29.2",
  "delivered_on": "2026-12-27",
  "verified_on": null,
  "work_ids": [
    "RIV-086"
  ],
  "sources": [
    "https://github.com/manibari/rivendell/issues/119"
  ],
  "deployments": [],
  "release": {
    "previous_version": "0.29.1",
    "kind": "patch",
    "requirement_source": "https://github.com/manibari/rivendell/issues/119"
  }
}
```

```json
{
  "id": "riv-087-1228",
  "title": "主控台「健康」頁：先處理哪一件、24 小時走勢、最近 7 天的當機與錯誤",
  "version": "0.30.0",
  "delivered_on": "2026-12-28",
  "verified_on": null,
  "work_ids": [
    "RIV-087"
  ],
  "sources": [
    "https://github.com/manibari/rivendell/issues/120"
  ],
  "deployments": [],
  "release": {
    "previous_version": "0.29.2",
    "kind": "minor",
    "requirement_source": "https://github.com/manibari/rivendell/issues/120"
  }
}
```

```json
{
  "id": "riv-087-1228",
  "title": "健康頁只算 7 天內讀不到的紀錄，寬螢幕排法照設計圖",
  "version": "0.30.1",
  "delivered_on": "2026-12-28",
  "verified_on": null,
  "work_ids": [
    "RIV-087"
  ],
  "sources": [
    "https://github.com/manibari/rivendell/issues/120"
  ],
  "deployments": [],
  "release": {
    "previous_version": "0.30.0",
    "kind": "patch",
    "requirement_source": "https://github.com/manibari/rivendell/issues/120"
  }
}
```

```json
{
  "id": "riv-091-1229",
  "title": "票很多時，點卡片馬上換頁",
  "version": "0.30.2",
  "delivered_on": "2026-12-29",
  "verified_on": null,
  "work_ids": [
    "RIV-091"
  ],
  "sources": [
    "https://github.com/manibari/rivendell/issues/133"
  ],
  "deployments": [],
  "release": {
    "previous_version": "0.30.1",
    "kind": "patch",
    "requirement_source": "https://github.com/manibari/rivendell/issues/133"
  }
}
```

```json
{
  "id": "riv-067-1229",
  "title": "在網頁裡用真的 Claude Code 跟需求助理談票",
  "version": "0.31.0",
  "delivered_on": "2026-12-29",
  "verified_on": null,
  "work_ids": [
    "RIV-067"
  ],
  "sources": [
    "https://github.com/manibari/rivendell/issues/88"
  ],
  "deployments": [],
  "release": {
    "previous_version": "0.30.2",
    "kind": "minor",
    "requirement_source": "https://github.com/manibari/rivendell/issues/88"
  }
}
```

```json
{
  "id": "riv-076-1229",
  "title": "票的格式統一，開票前由程式檢查",
  "version": "0.32.0",
  "delivered_on": "2026-12-29",
  "verified_on": null,
  "work_ids": [
    "RIV-076"
  ],
  "sources": [
    "https://github.com/manibari/rivendell/issues/102"
  ],
  "deployments": [],
  "release": {
    "previous_version": "0.31.0",
    "kind": "minor",
    "requirement_source": "https://github.com/manibari/rivendell/issues/102"
  }
}
```

```json
{
  "id": "riv-092-0101",
  "title": "審查全過才標版本，不再有空號",
  "version": "0.32.1",
  "delivered_on": "2027-01-01",
  "verified_on": null,
  "work_ids": [
    "RIV-092"
  ],
  "sources": [
    "https://github.com/manibari/rivendell/issues/137"
  ],
  "deployments": [],
  "release": {
    "previous_version": "0.32.0",
    "kind": "patch",
    "requirement_source": "https://github.com/manibari/rivendell/issues/137"
  }
}
```

```json
{
  "id": "riv-093-0101",
  "title": "審查記住審的是哪一版，之後的改動要重審",
  "version": "0.32.2",
  "delivered_on": "2027-01-01",
  "verified_on": null,
  "work_ids": [
    "RIV-093"
  ],
  "sources": [
    "https://github.com/manibari/rivendell/issues/138"
  ],
  "deployments": [],
  "release": {
    "previous_version": "0.32.1",
    "kind": "patch",
    "requirement_source": "https://github.com/manibari/rivendell/issues/138"
  }
}
```

```json
{
  "id": "riv-094-0101",
  "title": "電腦忙時測試不再誤報失敗",
  "version": "0.32.3",
  "delivered_on": "2027-01-01",
  "verified_on": null,
  "work_ids": [
    "RIV-094"
  ],
  "sources": [
    "https://github.com/manibari/rivendell/issues/140"
  ],
  "deployments": [],
  "release": {
    "previous_version": "0.32.2",
    "kind": "patch",
    "requirement_source": "https://github.com/manibari/rivendell/issues/140"
  }
}
```

```json
{
  "id": "riv-095-0101",
  "title": "暫緩的票在開發頁要顯示暫緩",
  "version": "0.32.4",
  "delivered_on": "2027-01-01",
  "verified_on": null,
  "work_ids": [
    "RIV-095"
  ],
  "sources": [
    "https://github.com/manibari/rivendell/issues/142"
  ],
  "deployments": [],
  "release": {
    "previous_version": "0.32.3",
    "kind": "patch",
    "requirement_source": "https://github.com/manibari/rivendell/issues/142"
  }
}
```
