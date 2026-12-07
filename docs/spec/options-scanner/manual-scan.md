# 手動全量掃描與續跑（V3.1-T8／#425）

> **REVISION-005**：選擇權步驟只分析唯一基準到期日（#432 已施工，見 CONTEXT.md「Baseline Expiry」）；發布為單一交易、排行榜只讀已發布的共識版本（#435 已施工，見 CONTEXT.md「Consensus Version」）；逾時不覆蓋舊結果（#434 已施工：掃描發布遇到逾時的股票改走 `settle_attempt`，見 CONTEXT.md「Attempt Settlement」）。本文件在 #439 施工時對齊；裁決見 [`shared-calculator-correctness.md`](shared-calculator-correctness.md)。

Epic #420。取代「每天自動輪替／背景分析」（歷史文件：[`daily-rotation.md`](daily-rotation.md)、
[`background-analysis.md`](background-analysis.md)；規則見 `CONTEXT.md` 的 Refresh Trigger）。
實作：`api_app/scan.py`（純函式）、`api_app/main.py`（`/api/opportunity/scan*`）、
`api_app/storage/*`（`scan_runs`／`scan_items`）；前端 `src/ScanPanel.tsx`、`src/useScan.ts`、`src/scanUi.ts`。

## 1. 兩個不同的動作

| 動作 | 做什麼 | 重抓／重算 |
|---|---|---|
| **刷新全部** | 開一個**新**掃描（新 id、完整範圍）；`scope=all`（完整）或 `watch`（只有我的關注） | 一律重新抓取，**不因「今天已更新」而跳過** |
| **繼續上次掃描** | 接續**同一個**掃描 id，只處理剩餘待辦 | 已完成的股票 **0 次重抓、0 次重算** |

- 全站同時至多一個未完成（`running`／`interrupted`）的掃描（`scan_runs_one_open_idx` 部分唯一索引）。已有未完成的
  卻要開新的 → `409 { stage: "scan_open", scan }`；使用者只能繼續它，或**二次確認後放棄**再開新的。
- **沒有自動繼續、沒有排程、沒有伺服器自我串接**：前端在使用者按下之後依回應一批一批往下做（沿用「更新分析師資料」
  的既有續跑模式），直到發布、中斷或錯誤；離開頁面就不再送請求，伺服器看到進度停了 120 秒（`STALE_RUNNING`）把掃描
  標為中斷（`page_closed`），進度保留，使用者回來手動繼續。
- **沒有固定檔數**：沒有「每日／每次最多 N 檔」的分析上限，也沒有取代它們的參數。能做多少由每日 CPU 預算、上游保護與
  單批時間決定，做不完的留在待辦。靜態斷言：`tests/test_api_scan.py::test_there_is_no_fixed_analysis_cap_anywhere`。

## 2. 流程（五步）與狀態

```
(1) 更新分析師資料 → (2) 依按下者目前的兩道門檻篩選、凍結名單 → (3)(4) 取得選擇權資料並計算策略 → (5) 統一發布
```

- 步驟 1：`analyst`；範圍＝現有更新範圍（`scope=watch` 則只有我的關注）。進度來自逐檔狀態（`consensus_refresh_states`
  的最後成功時間 ≥ 掃描起點），不是另外累加的計數器。
- 步驟 2：走完分析師資料後凍結名單＝系統推薦（系統預設門檻）∪ 我的關注 ∪ 按下者個人門檻入選，**全部都分析**；來源重疊
  合併一筆；同一次掃描、相同股票＋相同分析條件只分析一次；**續跑使用凍結的範圍，不重新篩選**。
- 步驟 3–4：`options`；每次呼叫處理一批（單批時間預算 `refresh_run_budget`），每檔處理完就寫入 `scan_items`。
- 步驟 5：所有項目走完才**一次發布**（見第 6 節）。**掃描期間排行榜持續回上一版已發布的結果**；中斷或放棄的掃描不發布。
- 狀態：`running` → `interrupted`（可繼續）／`complete`／`partial`／`abandoned`。

處理順序（只是順序，不是上限；`scan.order`）：我的關注中尚無資料者 → 系統推薦 → 其他關注 → 個人門檻入選；同層預估成本
小的先（大型股排後面，避免一檔吃掉全部預算），最後依代號。

## 3. 資料（進度紀錄，不是工作佇列）

- `scan_runs`：`scan_id`、`scope`、`owner_id`／`owner_role`、`started_at`／`updated_at`、`step`、`status`、`analyst_since`、
  `budget_day`、`interrupt_reason`／`resume_at`、`metrics`、`frozen_scope`、`published_at`／`finished_at`。
- `scan_items`：`scan_id`＋`symbol`、`status`（`pending`／`done`／`failed`／`cooldown`）、`origin`、`position`、
  `result_state`、`attempts`、`next_try_at`、`record`（**暫存的新結果**，發布前不寫進排行榜用的 `opportunity_analyses`）、
  `cpu_seconds`、`error`。

## 4. API（只有 SU／SA）

- `GET /api/opportunity/scan`（**0 上游請求**，只讀資料庫）→ `{scan, last_published, budget, market_open, can_start, source}`。
  前端進頁讀一次；只有「別的分頁／裝置正在跑」才每 5 秒輪詢，沒有人在跑就不輪詢。
- `POST /api/opportunity/scan`：`{scope}` 開新掃描；`{scan_id}` 繼續；`{scope, abandon_scan_id}` 放棄舊的再開新的 →
  `{scan, budget, market_open, stopped_reason, message, done}`，每次處理一批。
- `POST /api/opportunity/scan/abandon {scan_id}`：標 `abandoned`，暫存結果不發布、已發布的排行榜不變。
- 排行榜回應多一個 `scan`＝最近一次**已發布**的掃描（含 `banner`），供頂端標示。

## 5. 預算與中斷

**每日 300 秒程式測得 CPU**（`time.process_time()`；**不是** Vercel 計費的 Active CPU，畫面與文件都這樣標示），與劇本庫、
單筆刷新、全部刷新、分析師資料更新、補齊**共用同一份帳本**（`api_app/job_runs.py`，無劇本庫例外）。掃描的做法：

- 每批開始前過 `Gate.start`（預算已用盡直接拒絕，0 上游）；處理每一檔**之前**檢查剩餘預算 ≥ 這一檔的預估成本
  （上次的 `cpu_seconds`，沒算過用保守預設 2.0 秒；推薦股實測平均 1.59 秒、最大 4.27 秒），不夠就停，**進行中的那一檔
  不中斷**，超出預算的部分記在 `cpu_over_budget`（單檔成本容忍，有紀錄、不是無限制入口）。
- 安全上限保留：分析師資料每日上游呼叫 900、vendor fuse 2000。

| 中斷原因 | 畫面說明 | 可恢復時間 |
|---|---|---|
| `daily_cpu` | 今日程式測得 CPU 預算已用完 | 下一個預算日界線 |
| `upstream_cap` | 分析師資料今日上游上限已用完 | 下一個預算日界線 |
| `vendor_fuse` | 今日全站報價查詢預算已用完 | 下一個預算日界線 |
| `rate_limited` | 報價來源限流暫停中 | 上游封鎖窗結束（`Retry-After`／預設 60 秒）；時間未到時繼續被拒絕、0 次上游 |
| `cooldown` | 剩餘股票都在冷卻中（近期報價不足） | 冷卻最早結束時間 |
| `page_closed` | 頁面關閉或離開 | 隨時可手動繼續 |
| `error` | 發生錯誤 | 隨時可手動繼續 |

單批時間用完只是換下一批，**不算中斷**。中斷時保留已完成的結果與未完成的工作，**不會自動繼續**。

## 6. 發布與資料保護

- 發布時：有更新的股票換成新結果；失敗、逾時、報價不足、無法計算的股票**保留上一版結果與各自的原始時間**，只加上最近一次
  嘗試（`last_attempt`），結果與時間不被本次嘗試覆蓋；掃描期間別的操作寫入更新的結果不倒退。
- 報價不足（Yahoo 盤前／休市歸零買價）的股票：這次掃描的終局，列入「報價不足」，由使用者稍後再按；15 分鐘冷卻內不重打。
- 休市時（美東非常規交易時段）按「刷新全部」會先提醒，可選「仍要開始」；提醒不阻擋、不自動行動。

## 7. 完成率（分開記錄，防止灌水）

`scan.compute_metrics`：

- **分析師資料更新完成率**＝本次掃描已成功更新 ÷ 範圍內總數；
- **選擇權有效分析完成率**＝推薦母體中「有效完成」÷ 推薦母體總數。**分母是凍結名單裡通過系統預設門檻的全部股票，不因失敗、
  未完成或任何原因縮小**；待計算、計算中、報價不足、逾時、失敗、無法計算都不算完成（狀態目錄 `status_catalogue`，
  見 [`../quote-validity-and-times.md`](../quote-validity-and-times.md)）；`scope=watch` 沒有推薦母體，分母是這次關注清單全部；
- **整體掃描完成狀態**：分析師資料 100% 更新且每一檔都是有效完成＝`complete`，其餘＝`partial`。
- 分析師資料沒更新完整時，真正的推薦母體尚未確定：`analyst_incomplete`，選擇權完成率標「暫以現有資料計算」，整體不得是
  `complete`。

排行榜頂端標示（`scan.banner`）：「完整結果」／「部分結果：N 檔已更新、M 檔沿用上次結果」／「不完整：分析師資料未全部更新，
推薦母體未確定」；不完整優先於部分。目標：選擇權有效分析完成率 ≥ 95%（目標 100%），**以 Production 實測驗收（#429）**。

## 8. 每日用量估算與校準

估算式：`推薦股數 × 單檔平均 CPU`（實測 1.59 秒）＋分析師資料步驟的 CPU（I/O 為主）；300 秒預算約可處理 ~187 檔推薦股的
選擇權分析。實際推薦母體大小、掃描一輪的總 CPU 與是否一天內做得完，**尚未在 Production 實測（NOT VERIFIED，#429）**；
`job_runs` 每批一列（`scan_run_id`、`cpu_seconds`、`stopped_reason`）供對帳，預算值可用 `daily_cpu_budget_seconds` 調整。
分析師資料每日上游 900 次上限下，同一天第二次完整掃描會在步驟 1 以 `upstream_cap` 中斷——這是設計，不是缺陷。

## 9. 測試對照

`tests/test_scan_pure.py`（純規則）、`tests/test_api_scan.py`（開始／續跑／中斷／放棄／預算／發布／0 重抓／無固定上限）、
`tests/test_storage_contract.py`（`scan_runs`／`scan_items` 雙後端契約）、`src/scanUi.test.ts`／`src/ScanPanel.test.tsx`
（文案與 UI 行為）、`e2e/opportunity.spec.ts`（手機＋桌面：發布前 DOM 不動、中斷不自動繼續、休市提醒）。

## 10. 未做／風險

- `timed_out` 結果狀態與錯誤文案的統一在 #428；排行榜若仍有「自動計算」措辭，#428 一併檢查。
- 假日以平日近似（沿用 `consensus_cache.trading_day()`），只影響休市標示。
- 掃描一輪的真實耗時、Cboe／Yahoo 上游在 Production 的行為，本機無法驗證（#429）。
