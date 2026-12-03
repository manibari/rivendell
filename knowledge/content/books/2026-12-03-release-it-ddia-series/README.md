---
title: 導讀：為什麼 dashboard 會卡住，以及這兩本書在講什麼
series: Release It! 與 DDIA 學習系列
part: 0
book: Release It! 2nd ed. (Michael T. Nygard, 2018)；Designing Data-Intensive Applications 1st ed. (Martin Kleppmann, 2017)
source: book
reliability: Claude 依書的內容整理，沒有逐頁對照原書；章節與用詞以原書為準
date: 2026-12-03
tags: [reliability, stability, data-systems, reading-guide]
---

# 導讀：為什麼 dashboard 會卡住，以及這兩本書在講什麼

**一句話**：2026-12-02 晚上 dashboard 讀不出來，原因不是哪一行程式寫錯，而是「一個慢的呼叫，把大家共用的資源佔滿」。這兩本書在講的就是這件事：*Release It!* 教你系統在正式環境怎麼垮、怎麼擋住；*DDIA* 教你資料和排程怎麼拆，才不會互相拖累。

## 這週發生的事，用書裡的名字來看

| 你看到的現象 | 書裡的名字 | 在第幾篇 |
|---|---|---|
| 側欄每 5 秒要一次資料，上一次還沒回來就再送 | 蜂擁 (Dogpile)、自我阻斷 (Self-denial attack) | 第 3 篇 |
| `/api/agents` 平常 0.4 秒，電腦忙時變 30 秒，執行緒全部卡在等它 | 緩慢回應 (Slow responses)、執行緒卡死 (Blocked threads) | 第 2 篇 |
| 一支 API 慢，結果所有頁面都讀不出來 | 連鎖反應、串聯失效 (Cascading failure) | 第 1 篇 |
| macOS 把 dashboard 當背景程式限速，ChimesERP 8 條 lane 把 CPU 吃光 | 容量失衡 (Unbalanced capacities) | 第 3、5 篇 |
| 自動重啟程式每 10 分鐘重開一次 API，開完幾分鐘又塞住 | 讓它崩潰 (Let it crash) 只做了一半 | 第 5 篇 |
| 修好後用「每 20 秒測一次、測 10 分鐘」來確認 | 用百分位數看效能 | 第 6 篇 |
| `trip-atlas-otp` 容器吃 925% CPU、10.9 GB，沒有上限 | 隔離艙 (Bulkhead) 沒做 | 第 5 篇 |
| ChimesERP 三條 lane 同時改報銷頁面，互相衝突 | 遺失更新、沒有單一寫入者 | 第 9 篇 |

## 兩本書的定位

- **Release It!**（Michael T. Nygard，第二版 2018）：作者是處理過大量正式環境事故的架構師。前半本列出系統崩潰的常見樣式（反模式），再給對應的防護做法（模式）。這系列的第 1 到 5 篇。
- **Designing Data-Intensive Applications**（Martin Kleppmann，第一版 2017，簡稱 DDIA）：講資料系統的原理，從儲存、複製、交易，到批次和串流。這系列只挑跟「排程怎麼拆、怎麼解耦」有關的章節，在第 6 到 9 篇。複製 (replication) 和分割 (partitioning) 等章節跟你現在的瓶頸關係較小，可以之後再讀。

## 閱讀順序

1. [系統是怎麼垮的：整合點與連鎖反應](01-integration-points.md)
2. [慢比掛更可怕：執行緒卡死與無止盡等待](02-blocked-threads-slow-responses.md)
3. [自己打垮自己：蜂擁、容量失衡、力量放大器](03-self-inflicted-load.md)
4. [防護模式（上）：逾時、斷路器、快速失敗](04-timeouts-circuit-breakers.md)
5. [防護模式（下）：隔離艙、背壓、調速器、穩態](05-bulkheads-back-pressure.md)
6. [先量再說：負載、百分位數與尾延遲](06-measure-load-and-latency.md)
7. [批次處理：不可變的輸入、可以重跑的輸出](07-batch-processing.md)
8. [訊息佇列與日誌：讓上下游脫鉤](08-queues-and-logs.md)
9. [鎖與時間的陷阱：租約、圍欄令牌、遺失更新](09-locks-and-time.md)
10. [收尾：排程拆分與解耦的檢查清單](10-checklist.md)

每篇大約 5 分鐘。每篇最後有「在你的系統裡找找看」，可以拿來對照自己的專案。

## 這系列跟 skill 的關係

同樣的內容，我另外寫成兩個給 Claude 用的 skill（英文）：

- `backend-stability-patterns`：寫或審查「會呼叫外部東西」的程式碼時，逐項檢查逾時、重試、隔離；服務在負載下卡住時，照步驟找原因。
- `backend-job-coordination`：設計排程、佇列、批次工作時，檢查拆分方式、重跑安全、共用資料的保護。

這系列是給你讀的；skill 是我之後開票、審查時會照著做的。
