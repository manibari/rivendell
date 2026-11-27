# 共用網頁 QA 探針

這組工具把頁面巡檢、角色日常劇本與 Next.js App Router 靜態連結檢查放在同一目錄。頁面探針量測瀏覽器實際畫面，輸出 JSONL 與元素裁切圖；劇本逐步記錄結果、點擊數、捲動數與截圖；連結檢查掃描原始碼中的站內連結。

## 設定與執行

先複製 `scripts/probes/example.config.json` 到目標專案，填入 `baseUrl`、驗證資料與可選欄位。設定中的相對路徑以設定檔所在目錄為準。

| 欄位 | 用途 |
| --- | --- |
| `baseUrl` | 受測網站的根網址。 |
| `playwright` | 可選；目標專案的 `@playwright/test` 或 `playwright` 套件路徑。未填時從目前工作目錄的 `node_modules` 依序解析這兩個套件。 |
| `auth.storageStateDir` | 每個角色一份 `<role>.json`，作為 Playwright storage state。 |
| `auth.cookie` 與 `auth.tokenDir` | 另一種驗證方式；cookie 填 `name`、`domain`、`path`，token 目錄各放一份 `<role>.token`。兩種驗證方式擇一。 |
| `noInteract` | 路徑正規表示式字串陣列；符合的頁面只做被動量測，不點擊、輸入或派送拖放事件。劇本也會拒絕在該頁操作。 |
| `viewport` | 以寬度為鍵的預設值，可指定 `height`、`deviceScaleFactor`、`hasTouch`、`isMobile`。未指定高度時手機用 812、其他用 900。 |

```sh
node scripts/probes/page-probes.cjs <role> <width> <routes-file> <out-dir> --interact --config <config.json>
node scripts/probes/journey.cjs <journey.json> <out-dir> --config <config.json>
python3 scripts/probes/dead-links.py <frontend/src>
```

`--interact` 可省略，省略時巡檢只做被動量測及上傳拖放檢查。路由檔每行一條路徑；已記在 `visited-<role>-<width>.txt` 的路徑會略過。結果寫入 `findings-<role>-<width>.jsonl`、`crops/`。劇本格式見 `scripts/probes/journeys/example-day.json`；每步寫入 `<id>.jsonl` 並留截圖。靜態連結檢查遇到死連結時結束碼為 1；`${id}` 可對應動態路由，`${a}-${b}` 這類同一段內的組合會略過，`/api/` 也略過。

## Finding kinds

| Kind | 量測方式 |
| --- | --- |
| `A-element-off-screen` | 手機寬度下檢查操作元件右緣是否超過視窗；排除可橫向捲動列、隱藏溢出的畫布與表格。 |
| `A-list-behind-other-element` | 打開下拉清單，以 `elementFromPoint` 檢查選項中心是否被其他元素蓋住。 |
| `B-field-not-editable-in-place` | 在輸入欄中間插字並比對結果；明確設定游標、放慢打字，數字 `inputmode` 使用數字。 |
| `C-upload-without-drop` | 從檔案欄往上最多 12 層派送 `dragover`，檢查是否有節點接住拖放。 |
| `G-leaked-code-text` | 掃描可見文字節點中的 i18n 鍵、`undefined`、`NaN` 等程式字樣，排除程式碼區塊。 |
| `K-page-error` | 收集瀏覽器頁面例外、console error 與非 401 的 API 4xx/5xx。 |
| `K-blank-page` | 主內容少於 15 字且沒有標題時回報。 |
| `K-submit-no-reaction` | 新增頁的送出按鈕沒有導頁、API 寫入或可見錯誤時回報；原生 `required` 欄位驗證不算。 |
| `K-error-out-of-view` | 送出後有驗證錯誤，但所有錯誤都在視窗外時回報。 |

此外沿用來源腳本的 `A-page-wider-than-phone`（整頁寬度超出手機）、`A-list-cut-by-viewport`（清單超出視窗）、`I-session-expired`（轉到登入頁）與 `K-page-failed`（載入或探測失敗）。

## 校正與判讀

每次改動探針後，都要跑 `node --test scripts/probes/tests/probes.browser.test.mjs`：每個 kind 有已知壞頁與已知好頁，並涵蓋橫向捲動列、溢出隱藏的縮放畫布、原生 `required`、距檔案欄六層的拖放區與數字輸入欄。靜態連結檢查另跑 `python3 -m pytest -q scripts/probes/tests/test_dead_links.py`。若某 kind 出現誤報，先由人查看對應裁切圖，再決定是否開票；修正後增補校正頁。受測系統的測試資料若預期回傳 403，也須先由人判讀。

ChimesERP 第一輪實例為 189 條路由、4 個角色；這組巡檢與角色劇本的發現進入 ERP-869、ERP-870、ERP-871、ERP-872、ERP-873。這些數字是來源案例，不是其他專案的門檻或預期值。

| `E-tab-lands-elsewhere` | `--interact` | A tab of a tab bar (a nav or tablist that marks one item current) opens a page where another tab, or none, is marked current. Shortcut rows are skipped. |
