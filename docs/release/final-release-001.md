# FINAL-RELEASE-001（#467）發布紀錄：V3.4 ＋ Epic #455～#457 ＋ Epic #468

> Owner 於 OPTION-CHASER-FINAL-RELEASE-001 授權 #467 整合交付（2026-12-18 台灣）。基準＝回報 #187～#190、分支 `claude/context-mhpwv6`。
> 這份文件記錄**發布前**能確定的事（範圍、遷移審查、環境變數、回滾、驗收清單）；Production 驗收結果與部署識別碼放在 #467 的 issue 留言與回報#191（部署後的 commit 不再改 master，避免多餘的重新部署）。

## 1. 範圍（相對 V3.3 `100f0c4`：33 個 commit、167 個檔案）

| 項目 | 內容 |
|---|---|
| V3.4（Epic #451） | #452 背景持久化掃描（Vercel Queues `scan-wake`）、#453 劇本庫手機熱區 ≥44×44、#454 修改計算參數後自動重新分析一次 |
| Epic #455（A） | #458 Alpaca（不採用）、#459 共識人數差異調查（維持 12 個月） |
| Epic #456（B） | #436 原始事件保存（已施工，**旗標 OFF**，Owner 延期）、#460 券商別名＋3 筆、#461 雙股別 R2 合併共識（白名單 GOOG/GOOGL、FOX/FOXA、NWS/NWSA）、#462 無分析師覆蓋狀態、#463 P4 版本修剪（**預設 dry_run**） |
| Epic #457（C） | #464 手機展開箭頭、#465 「歷史共識排名（PR）」、#466 Trend Chart（無門檻線、桌面 1/3/5 年） |
| Epic #468 | #469 排行榜重複讀取（7.29 → 3.54 MB）、#470 掃描中排行榜重讀 ≤ 60 秒、#471 修剪後冷啟動不復活＋鏡像每檔留最新、#472 掃描紀錄 180 天（**預設 dry_run**） |
| 版本標籤 | 設定頁 `RELEASE_VERSION` V3.3 → **V3.4**（單一常數，`src/version.ts`） |

**不在本次**：#269 / SCALE-18；#436 的實際啟用（`ANALYST_EVENT_ARCHIVE` 維持 OFF，Yahoo 條款授權未確認）；任何實際資料清理。

## 2. Schema migration 審查

- 沒有任何 `ALTER … DROP`、`DROP TABLE`、`TRUNCATE`。新增只有兩張表（`CREATE TABLE IF NOT EXISTS`）：`maintenance_runs`（修剪／清理執行紀錄；`maintenance_runs_job_idx`）、`analyst_events`（#436 原始事件；旗標 OFF 時沒有人寫）。V3.4 的背景任務狀態是 `scan_runs.v32` 內的 JSON（`bg` 鍵），不是新欄位或新表。
- 冷啟動的 legacy 回填 SQL 改為只補「比該檔最新版本更新」的鏡像列／明細（#471）：Production 的鏡像與版本表由 V3.1 起雙寫，同一時間點的列互相對得上 → 預期插入 0 列；已用 V3→V3.1 遷移演練（8 步 `all_pass`）與 V3.1↔V3.2 回滾演練（14 項）驗證。
- 所有 DELETE 都只存在於預設 `dry_run` 的維護程式裡（`consensus_prune`、`scan_prune`、`maintenance_runs` 400 天保留）；沒有任何旗標被打開。
- Production 實測基準（部署前，唯讀）：`neondb` 99.4 MB；版本 3,568、鏡像 `consensus_snapshots` 3,179 列＋`consensus_details` 503 列、`scan_runs` 1、`scan_items` 503、未完成掃描 0；`maintenance_runs`、`analyst_events` 尚不存在。

## 3. 環境變數（Production；只看名稱與設定狀態，沒有讀取任何值）

| 名稱 | 狀態 | 發布後行為 |
|---|---|---|
| `CRON_SECRET` | 已設（Production、sensitive） | 排程與 Queue 消費者呼叫內部端點必要；缺少 → 消費者拒絕呼叫 |
| `SUPERUSER_PASSWORD`／`SUPERADMIN_PASSWORD` | 已設（Production＋Preview＋Development） | 不變 |
| Neon 整合（`DATABASE_URL` 等） | Production／Preview／Development **同一組** | Preview 與 Production 共用同一個資料庫（既知狀態）→ 不要在 Preview 啟動掃描或開清理旗標 |
| `ANALYST_EVENT_ARCHIVE` | **未設** | 預設 OFF |
| `CONSENSUS_VERSION_PRUNE` | **未設** | 預設 `dry_run` |
| `SCAN_RECORD_PRUNE` | **未設** | 預設 `dry_run` |
| `OC_SCAN_BACKGROUND` | **未設** | 預設開啟背景掃描（`off` 為關閉開關） |

Queue 不需要另外設環境變數（用 Vercel 自動提供的 OIDC 權杖；是否真的送得出去**只能在 Production 實測**，見 §5）。新增依賴：`@vercel/queue 0.12.0`（npm，TypeScript 消費者 `api/queues/scan-wake.ts`）、`vercel-queue==0.11.4`（Python，只在送訊息時才 import）。沒有新增付費服務。

## 4. 回滾方案

- **回滾目標**：V3.3 Production 部署 `dpl_A9E5wY5M5cEyYCLTE6Kvi4dzFkYe`（commit `100f0c4`，`isRollbackCandidate: true`）。更早：V3.2 `dpl_9gHg6yswfkhmD7ABDvPxCpxufqDa`。
- **順序**：① 先暫停掃描（`POST /api/opportunity/scan/pause`；Queue 訊息綁部署 ID，回滾後新部署送出的訊息仍屬於新部署）→ ② Vercel 回滾（儀表板 Instant Rollback，或 `request_rollback`）→ ③ 回報。
- **資料相容**：本次沒有破壞性 schema 變更；新表舊程式看不到、不受影響；`scan_runs.v32.bg` 是額外的 JSON 鍵，V3.3 程式讀 `v32` 時忽略未知鍵（V3.3 對未完成掃描回到前端驅動）；V3 形狀的相容鏡像仍由 V3.4 雙寫，回滾後 V3.3 讀到的是同一份。V3.3 未動過的資料不需要還原。
- **停止條件**：發布後出現重大回歸（登入／劇本／既有分析結果遺失、排行榜 500、未預期的資料刪除）→ 立即暫停掃描並回滾，不等 Owner 驗收。

## 5. Production 驗收（代理人能驗與必須由 Owner 驗的分界）

代理人**沒有** Super User／Super Admin 密碼（不索取、不使用）；以下標「Owner」的項目需要登入才看得到或才能觸發。

| # | 項目 | 誰驗 | 方法 |
|---|---|---|---|
| 1 | 建置／部署／三個正式網域同一 commit、`/api/health`、DB 指紋不變 | 代理人 | Vercel API＋公開 `/api/health` |
| 2 | Schema migration 完成（`maintenance_runs` 建立、舊資料筆數不變） | 代理人 | Neon 唯讀 SQL |
| 3 | Cron 排程正常（無 401、排程註冊、`cleanup-abandoned-owners` 產生三類 dry-run 報告） | 代理人 | Vercel 執行紀錄＋`maintenance_runs` 唯讀查詢 |
| 4 | 登入、劇本、既有分析結果完整 | 代理人（筆數）＋Owner（登入後逐項） | 劇本／分析結果筆數前後對照；登入流程 Owner |
| 5 | 排行榜、篩選、策略計算、雙股別即時資料、PR 表述、Trend Chart、手機展開收合 | Owner（排行榜為 SU/SA 頁） | Owner 清單（回報#191 §8） |
| 6 | 關瀏覽器後背景掃描持續＋Vercel Queue 實際投遞與恢復 | Owner 觸發、代理人讀證據 | Owner 按一次「刷新全部」；代理人在 1 小時內讀 `scan-wake` 執行紀錄（Hobby 只保留 1 小時） |
| 7 | 60 秒排行榜節流、10 秒進度更新 | Owner（看掃描時的網路請求） | 瀏覽器開發者工具 Network |
| 8 | 版本／鏡像／掃描紀錄三類 dry-run 報告 | 代理人 | `maintenance_runs` 唯讀查詢 |
| 9 | Neon 容量與流量 | 代理人 | `describe_project`＋唯讀 SQL |

成本控制：**不會**為了驗收啟動全量掃描——Production 目前沒有未完成掃描；掃描只在 Owner 親自按「刷新全部」時發生一次（505 檔）。

## 6. 旗標與禁止事項

`ANALYST_EVENT_ARCHIVE` OFF；`CONSENSUS_VERSION_PRUNE=dry_run`；`SCAN_RECORD_PRUNE=dry_run`；不新增付費服務；不啟用任何實際資料清理；Owner 最終驗收前**不關任何 issue**。
