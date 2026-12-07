# 執行紀錄與每日 CPU 帳（job_runs）

V3.1-T5（#422）。這份文件說明 `job_runs` 表存什麼、每日 CPU 預算怎麼運作，以及 Owner 怎麼把
**程式測得 CPU** 和 **Vercel 計費的 Active CPU** 對帳。

## 為什麼有這張表

Vercel Hobby 的 runtime log 只保留 1 小時，過了就無法查證「那一輪做了什麼」。`job_runs` 是
唯一能長期追查的紀錄（保留 180 天）。V3.1 起市場資料更新**只剩使用者手動觸發與新增當下補齊**，
沒有任何排程——所以閒置期間這張表**沒有任何一列**，這本身就是「系統沒有自動抓資料」的證據。

## 每一列

| 欄位 | 內容 |
|---|---|
| `job` | `consensus_refresh`（分析師資料）、`option_analysis`（選擇權分析）、`scenario_refresh`（劇本庫刷新） |
| `trigger` | `auto_fill`（新增缺資料項目當下補齊）、`manual_single`、`manual_all`（掃描的每個批次也是一列） |
| `scan_run_id`、`scope` | 掃描批次帶掃描 id；scope 例如 `all`、`watch`、`scenario`、`analyst_data` |
| `budget_day` | 每日預算的日界線（見下） |
| `started_at`／`finished_at` | 開始與結束（沒有 `finished_at`＝被平台中止或仍在跑） |
| `attempted`／`succeeded`／`failed`／`skipped`／`remaining` | 處理數與剩餘待辦 |
| `outcome`／`stopped_reason` | `complete`／`partial`／`failed`；停止原因（`group_limit`、`time_budget`、`daily_cpu_budget`、`rate_limited`、`error`…） |
| `upstream_requests`／`upstream_detail` | 實際送出的上游 HTTP 請求數與來源分項（`yahoo_options`、`yahoo_analyst`、`cboe`、`yfinance`…） |
| `elapsed_seconds`／`cpu_seconds` | 經過時間與**程式測得 CPU** |
| `cpu_over_budget` | 放行後實際超出預算的部分（單檔成本容忍） |
| `detail` | 小型 JSON（逐檔狀態與秒數、失敗摘要），上限 16 KB，超過留截斷標記 |

資料不含 owner、劇本或任何使用者資料。SU／SA 可以在管理頁或 `GET /api/superuser/job-runs` 查最近 N 筆
（預設 20、上限 200，可依 `job`、`trigger` 篩選）。每日摘要信有一節「市場資料更新紀錄」，沒有任何一列的日子會明講「無市場資料更新」。

## 每日 CPU 預算（共同預算，沒有例外入口）

- **每日 300 秒程式測得 CPU**（環境變數 `DAILY_CPU_BUDGET_SECONDS`，≤ 0 ＝只記錄不擋）。不是每次掃描 300 秒。
- 選擇權劇本庫（補齊、單筆、刷新全部）、機會掃描、單筆刷新、分析師資料更新、缺失補齊**全部**走同一個守門
  （`api_app/job_runs.py::Gate.start()`）與同一份帳（`cpu_used`）。
- 日界線與既有每日上游上限相同：`consensus_cache.trading_day`（美東日期對應的交易日；週六日併入前一個週五），
  下一個交易日的美東零時恢復。
- 守門：今日已用（已結束動作的 CPU ＋ 進行中動作的預留）達到預算就拒絕，回傳停止原因與可恢復時間，**不插入任何列、不打任何上游**。
  已完成的結果與未完成的工作都保留，等使用者手動繼續。
- 進行中的動作先預留預估成本，所以預算只剩一個單位時，並行的兩個請求只有一個會通過。
- **單檔成本容忍**：放行後實際 CPU 超出預算的部分記為 `cpu_over_budget`；已用達到預算就一律不再放行，所以超出量只可能
  來自已放行的那幾個單位。超出量顯示在管理頁，不能形成無限制的例外。
- 超過函式上限（330 秒）仍沒結束的動作視為被平台中止，以預留成本入帳，不會永遠占著預算。
- 分析師資料每日上游上限（900）與全站 vendor fuse（2000）是另外兩道保護，數字暫時不動。

### 已接上守門的入口（V3.1-T0／#430）

| 入口 | 被拒絕時的回應 | 已完成的結果／待辦 |
|---|---|---|
| 劇本庫單筆刷新（手動）`POST /api/scenarios/{id}/refresh` | 429，`stage: daily_cpu_budget`、`resume_at`、`used`、`budget` | 舊結果原樣；缺失仍是缺失 |
| 劇本庫新增補齊（`auto_fill`） | 同上 | 同上 |
| 劇本庫「刷新全部」／分批續跑 `POST /api/scenarios/refresh-run` | 200，`stopped_reason: daily_cpu_budget`、`budget`、原樣的 `remaining`（前端停止續跑並顯示恢復時間） | 已落地的保留、`remaining` 保留 |
| 分析師資料手動更新（全部）`POST /api/opportunity/consensus/update` | 200，`stopped_reason: daily_cpu_budget`、`budget`、`remaining` | 同上 |
| 分析師資料單檔重試 | 429，`stage: daily_cpu_budget` | 同上 |
| 加入我的關注、自訂清單新增代號（補齊） | 加入／儲存本身成功，回應 `auto_fill.*.status: daily_cpu_budget` 與 `resume_at` | 缺失仍是缺失，額度恢復後手動更新 |
| 機會「刷新全部」掃描、機會單筆刷新 | 由 #425 接上同一個守門 | — |

拒絕不留執行紀錄、不吃預算；被拒絕的動作 0 上游請求（`tests/test_refresh_lifecycle.py`、
`tests/test_api_consensus_update.py` 逐入口驗證）。

## 程式測得 CPU ≠ Vercel Active CPU

`cpu_seconds` 是 `time.process_time()` 的差值：整個 Python 行程在那段時間用掉的 CPU。**它不是 Vercel 計費的 Active CPU**，
兩者可能差一個係數（計費方式、冷啟動、共用行程等）。本專案的任何畫面、欄位與報告都標「程式測得 CPU」，不宣稱兩者相等。

### Owner 對帳步驟（一次即可，之後換算係數寫在這裡）

1. 選一週（例如連續 7 天，期間有幾次手動掃描或刷新）。
2. 在 Vercel 後台 → 專案 → Usage，讀那一週的 **Active CPU**（Hobby 方案 API 讀不到，只有 Owner 在後台看得到）。
3. 用 SU／SA 在管理頁（或 `GET /api/superuser/job-runs?limit=200`）把同一週所有列的 `cpu_seconds` 加總。
4. 換算係數 ＝ Vercel Active CPU ÷ 程式測得 CPU 合計。把係數與日期記在下面。
5. 在讀過一次後台之前，#429 的「CPU 用量」項目一律是 NOT VERIFIED。

| 日期 | 期間 | 程式測得 CPU 合計 | Vercel Active CPU | 係數 | 記錄者 |
|---|---|---|---|---|---|
| （尚未對帳） | | | | | |

## 預算數值的調整

300 秒是初始保護值，不是永久上限。待 Butterfly 停用（#421）與引擎效能實測（#427）完成後，由 Owner 依實際用量決定是否調整。
