# PRE-RELEASE-DB-FIX 施工與量測報告（回報#190）

> 2026-12-17（台灣）。Epic **#468**：DB-01 #469 → DB-02 #470 → DB-03 #471 → DB-04 #472。分支 `claude/context-mhpwv6`；**沒有開 PR、沒有合併、沒有部署、沒有關票、沒有碰 Production DB**。
> `ANALYST_EVENT_ARCHIVE` 維持 OFF；`CONSENSUS_VERSION_PRUNE`、`SCAN_RECORD_PRUNE` 預設 `dry_run`（部署後不會刪任何東西，直到 Owner 看過報告後手動切 `delete`）。
> 基準＝回報#188 的實測（`docs/research/pre-release-db-audit.md`＋`evidence/pre-release-db-audit/`）；不重做完整資料庫健檢。
> 標記：**【實測】** 本機 Postgres／單元測試實際執行；**【模型】** 由實測單位大小與頻率推算；**【假設】** 輸入值。Production 的真實數字要等部署後第一份 dry-run 報告（`maintenance_runs`）。
> 證據目錄：[`evidence/pre-release-db-fix/`](evidence/pre-release-db-fix/)。

## 1. 施工內容與 commit

| 工單 | Commit | 內容 |
|---|---|---|
| （順手修）契約樣本 | `f1fb299` | `contracts/opportunity_detail_sample.json` 在基準 `4e182ed` 就已過期（#460 把 Benchmark 別名成 StoneX，樣本沒重產）；用既有腳本重產，只變 `analyst_key` 與內容雜湊 `snapshot_id` |
| DB-01 #469 | `85b81a1` | 排行榜每種資料一次請求只讀一次：更新狀態讀 1 次、版本比對只看識別（`latest_consensus_versions`）、分析結果只讀螢幕上的（`opportunity_analyses_for`）、`scheduled` 只算螢幕上的 |
| DB-02 #470 | `c6681e5` | 掃描期間排行榜重讀改為 leading＋trailing 60 秒節流；完成／暫停／中止立即；隱藏分頁不重讀、回到前景補一次；進度輪詢仍 10 秒 |
| DB-03 #471 | `739db04` | 冷啟動回填只補比該檔最新版本更新的鏡像列（不再復活）；V3 相容鏡像每檔每來源只留最新一列（方案 B，同一個修剪交易）；報告多 `mirror_*` 欄位 |
| DB-04 #472 | `605ea8d` | `scan_runs`／`scan_items` 保留 180 天，接既有每日 cron，預設 `dry_run`；未完成與最近一次發布永遠保留 |

增量讀取方案評估：排行榜是跨股票排名＋分頁（`picks_rank`、`trends`），只讀「有變動的股票」需要新端點與前端合併，**不是低成本方案**，依裁決直接採用節流。

## 2. 改善前後量化比較

### 2.1 排行榜每次載入（DB-01）【實測】

本機 Postgres、Production 規模種子（500 檔、Production 實測列大小、螢幕上 40 筆分析結果）；同一份資料、同一個回應（171,923 B 逐位元組相同）；改善前＝在暫時 git worktree 以基準 `4e182ed` 量測。位元組為值大小估計（JSONB 以 `json.dumps` 計），不是 TCP 流量。

| 項目 | 改善前 | 改善後 | 變化 |
|---|---|---|---|
| SQL 敘述數 | 19 | **16** | −3 |
| 讀取量 | 7,286,878 B（7.29 MB） | **3,543,282 B（3.54 MB）** | **−51.4%**（目標約 3.5 MB ✅） |
| 已發布＋最新完整快照 | 3,657,626 + 1,808,836 B（3 次） | 1,848,791 B（2 次） | 最新版本只比識別（14,238 B），只有「最新≠已發布」的才補讀完整快照 |
| 更新狀態 | 145,412 B（4 次） | 36,353 B（1 次） | 每請求 1 次 |
| 背景分析結果 | 1,423,416 B | 1,392,312 B | 只讀螢幕上的 |
| 展開一檔明細 | 讀全部分析結果 | 只讀該檔（`opportunity_analyses_for`） | 有測試固定（read-count） |

⚠ 種子把全部 40 筆分析結果都放在螢幕上（保守）；Production 的分析結果多於一頁，**實際改善會比表上更大**。

### 2.2 掃描期間的請求與流量（DB-02）

掃描狀態輪詢仍是每 10 秒一次（360 次／小時，酬載很小，**不變**）。排行榜重讀：

| 項目 | 改善前 | DB-01 後 | DB-01＋DB-02 後 |
|---|---|---|---|
| 排行榜重讀次數／小時（一直在看掃描） | 360【實測：每次輪詢有新成果就重讀；單元測試 59 次輪詢＝59 次重讀】 | 360 | **≤ 61**（60 秒窗口＋完成時 1 次）【實測：10 分鐘模擬 59 次輪詢 → 掃描中 ≤ 10 次重讀＋完成時 1 次；用戶端驅動 20 批 → 2 次，原 21 次】 |
| 每小時從 Neon 讀出 | 360 × 7.29 MB ≈ **2.62 GB**【模型：實測單次×次數；與回報#188 的 2.58 GB 一致】 | 360 × 3.54 MB ≈ 1.28 GB | ≤ 61 × 3.54 MB ≈ **0.22 GB**（**−92%**） |
| 看一次 1.5 小時的每週全掃 | ≈ 3.9 GB（Neon 免費 5 GB／月的 79%） | ≈ 1.9 GB | ≈ 0.32 GB |

其他行為【實測，`src/useScan.throttle.test.tsx` 7 項】：沒有新成果 → 0 次重讀；窗口內的新成果合併成一次尾端重讀（不漏）；暫停／完成／中止立即更新；隱藏分頁 0 次、回到前景補 1 次；卸載後 0 個計時器、0 個請求。

### 2.3 版本與鏡像容量成長（DB-03＋DB-04）【實測：本機模擬，Production 單位大小 ±7%】

`evidence/pre-release-db-fix/capacity_simulation.py`：503 檔、不可壓縮的隨機填充（舊腳本用重複字元，會被 TOAST 壓到近零，已改）、每個模擬日跑與 Production 相同的維護（版本修剪 30 天／留 3 個＋鏡像修剪＋掃描紀錄 180 天，`delete` 模式），`VACUUM FULL` 後量表大小。單位大小校準：每版本快照＋明細 9.1 KB（Production 8.54 KB，+7%）、鏡像 3.0 KB（2.90 KB，+3%）。

**每週一次全掃，52 週**

| | 不修剪 | 修剪（DB-03＋DB-04） |
|---|---|---|
| 版本數（第 52 週） | 26,659 | **2,515**（每檔 5 個，第 4 週起穩定） |
| 鏡像 `consensus_snapshots` 列數 | 26,659（每次共識更新多一列） | **503**（每檔 1 列） |
| `scan_runs` | 53 | 26（180 天窗口） |
| 這幾張表合計 | **334 MB** | **35.7 MB**（第 26 週起持平） |

**每天一次全掃（含週末，比實際保守），150 天**

| | 不修剪 | 修剪 |
|---|---|---|
| 版本數 | 75,953 | 15,593（每檔 31 個，30 天窗口） |
| 鏡像列數 | 75,953 | 503 |
| 合計 | **946 MB**（約 6.2 MB／天，**第 160 天左右越過 Neon 1 GB**【模型：線性外推】） | **193 MB**（仍以 0.34 MB／天成長，全來自掃描項目，到 180 天窗口滿約 **204 MB** 後持平【模型】） |

與回報#188 模型的「fixed」情境一致：版本＋鏡像＋掃描紀錄這一塊的穩態約 33 MB（每週）【模型】對 35.7 MB【實測】，差 8%。

### 2.4 冷啟動回填與復活

| 項目 | 改善前（回報#188） | 改善後 |
|---|---|---|
| 修剪後冷啟動 | 版本 **11 → 3 → 11**（8 個 `legacy:` 版本復活）【實測，`repro_prune_resurrection`】 | **11 → 3 → 3**，復活 0 個；鏡像 11 → 1【實測，同一支腳本，`repro_prune_resurrection.after.out.json`；單元測試 `test_pruned_versions_do_not_come_back_after_cold_starts_11_to_3_to_3`】 |
| 回填（什麼都不插入）耗時，鏡像未修剪的最壞情況 | 每檔 7／52／252 列：1.8／47.0／175.4 ms | 1.5／52.3／**72.0** ms【實測，同一支腳本、新 SQL；52 列的 47→52 在雜訊內】 |
| 修剪後鏡像（每檔 1 列）的冷啟動 `_ensure_schema` 全程 | — | 每週 **11.1 ms**、每天 **18.8 ms**；不修剪同情境 31.4／51.9 ms【實測，模擬結束時量】 |

### 2.5 最新版本查詢效率【實測，模擬結束時量，503 檔】

| 情境（每檔版本數） | 只比識別 `latest_consensus_versions` | 完整快照 `latest_consensus_snapshots` |
|---|---|---|
| 每週修剪（5） | 5.7 ms | 13.3 ms |
| 每週不修剪（53） | 36.4 ms | 42.8 ms |
| 每天修剪（31） | 26.1 ms | 29.8 ms |
| 每天不修剪（151） | 94.2 ms | 128.1 ms |

（回報#188：每檔 3→52 個版本，完整查詢 8.4→110 ms。）修剪把每檔版本數固定在 5／31 以內，所以這條查詢的時間也封頂；排行榜現在只對「最新≠已發布」的少數檔案才讀完整快照。

### 2.6 Neon 免費額度長期預測

| 資源（免費額度） | 現況（Production 實測，回報#188） | 預測（修剪全開的穩態／不處理） |
|---|---|---|
| 儲存（1 GB／project） | 約 130 MB（`neondb` 99.4 MB） | 版本＋鏡像＋掃描紀錄這一塊：每週一次約 +36 MB 後持平【實測模擬】；每天一次約 +204 MB 後持平【實測＋模型】。不修剪：每週 +334 MB／年、每天約 160 天越過 1 GB【實測＋模型】 |
| 流出（5 GB／月） | 約 1.49 GB／30 天 | 看掃描（每週 1.5 小時）一次：改善前 ≈ 3.9 GB → 改善後 ≈ 0.32 GB【模型】；非掃描日的單次載入 7.29 → 3.54 MB【實測】 |
| 運算（100 CU-h／月） | 8.1 CU-h／30 天 | 本輪不改變運算模型（只減少重複讀取）；未重測 |

⚠ **以上「修剪全開」的數字需要 Owner 把兩個旗標切成 `delete` 之後才會發生；在那之前（部署預設 dry-run），容量仍會成長，只是「切 delete」已經安全。** Production 的第一份 dry-run 報告會給出真實的預計回收量，這是目前最重要的未驗證項目。

## 3. 資料一致性與回歸測試

| 測試 | 結果 |
|---|---|
| 排行榜讀取路徑 `tests/test_leaderboard_read_path.py`（5 情境 × 13 請求的逐位元組黃金檔，**由未修改的基準程式產生**，記憶體＋Postgres；讀取次數；展開一檔不讀全部；最新版本排序與完整讀取一致） | 14 通過 |
| 契約 `tests/test_storage_contract.py`（兩種 adapter，含新方法與新 `purge_scan_runs` 契約） | 全通過（23 s） |
| DB-03 `tests/test_consensus_prune.py`（11→3→3、V3 讀取逐位元組相同、首次遷移每列只補一次、回滾期間同日覆寫被撿回、鏡像刪除不超過回填需要、掃描進行中等待） | 全通過 |
| DB-04 `tests/test_scan_prune.py`（兩 adapter＋Postgres 並行：DELETE 前被改成未完成的掃描不被刪、清理迴圈×背景掃描來回切換、被清掉的掃描的 wake 是 no-op、掃描狀態與橫幅不受影響、cron 回傳 `scan_records`） | 全通過 |
| 回歸群組（直接相關）：`test_api_opportunity_{leaderboard,detail,search,selection,settings,watchlist,consensus}`、`test_consensus_{publish_boundary,rotation,versions_contract}`、`test_opportunity_analysis`、`test_api_consensus_update`、`test_dual_class`、`test_no_coverage`、`test_analyst_events`、`test_save_as_scenario_origin`、`test_price_quote_pipeline`、`test_api_scan`、V3.4 背景掃描 `test_scan_{background,capacity,progressive,pure,resume_v33,wake}`、`test_refresh_lifecycle`、`test_scale07_treasury_cron`、`test_db_hygiene_002`、`test_pb08_anonymous_lifecycle`、`test_pb07_synthetic_load`、`test_security_{fix01,fix02,345b}`、`test_identity_reliability_001`、`test_unified_identity_001` | **全通過**（Postgres 對照；最長一組 1547 s） |
| 回滾演練 `scripts/v31_migration_rehearsal.py`（V3 `45a4eb1` → 目前版本，8 步含「V3 程式讀已遷移的庫」「回滾後再升級」「V3 應用在 V3.1 資料上不 500」） | `all_pass: true` |
| 回滾演練 `scripts/v32_rollback_rehearsal.py`（V3.1 `6e2620b` ↔ 目前版本，A–E） | 14 項通過 |
| 前端：`npm run typecheck`；`npx vitest run` | 乾淨；82 檔 / 1672 項通過 |
| Playwright `e2e/opportunity.spec.ts`（iPhone＋Desktop；期望值已改成 Owner 核准的新行為） | 27 通過、5 略過（此後前端沒有再改動） |

**沒有跑的**：完整後端測試集（本輪授權的是「直接相關回歸」；完整 CI 留到 #467）、Playwright 其餘規格。

測試過程發現的非本輪問題：
1. `test_opportunity_detail_sample_matches_the_live_response` 在基準就紅（#460 之後的樣本過期）——已重產（`f1fb299`）。
2. 記憶體 adapter 的 `create_scan_run`：同一代已有未完成掃描時，連「已結束」的新掃描也建不起來（Postgres 的部分唯一索引只約束未完成列）。只影響測試建檔順序，沒有改，列為 P3。

## 4. 剩餘風險與未驗證事項

1. **Production 真實回收量未驗證**：沒有 Production 存取；本輪全部是本機模擬。部署後第一份 `maintenance_runs` dry-run 報告才是真值（版本、鏡像、掃描紀錄各一份）。
2. **清理旗標預設都是 dry_run**：部署後容量仍會成長，直到 Owner 切 `delete`；切換後的刪除不可還原（但只刪無引用且過期的；V3 回滾所需的最新鏡像列、未完成與最近發布的掃描永遠保留）。
3. **必要例外**：尚未被回填的 V3 時代鏡像列不修剪（它們是回滾的資料來源）；在 Production 第一次回填完成後它們才變成可修剪——所以首次 `delete` 後鏡像會分兩段縮小。
4. 排行榜量測的種子是本機合成（Production 規模與列大小，非 Production 資料）；位元組是值大小估計；改善比例在 Production 可能更大（分析結果多於一頁）。
5. 節流的代價：掃描中新成果最多晚 60 秒出現（Owner 已核准）；隱藏分頁不更新、回到前景補一次。
6. 每日 cron 多了鏡像修剪＋掃描紀錄清理：本機是毫秒級，Production 的 cron 耗時未實測；失敗互相隔離（`scan_records` 失敗只回 `{"error": …}`，不影響其他步驟）。
7. 容量模擬的每日情境含週末（每天一次），比實際保守；單位大小因 TOAST 分塊比 Production 大 3–7%。
8. 不施工項（依裁決）：P2-2 冷啟動 DDL 鎖、P2-5 選擇權鏈快照保留、全部 P3；`ANALYST_EVENT_ARCHIVE` 仍是 OFF，Yahoo 條款授權仍未確認。
9. V3.4 的 Vercel Queue 實際投遞仍是 NOT VERIFIED（本輪沒碰）。
10. Preview 與 Production 共用同一個 Neon DB（回報#172 起的既知狀態）：Preview 上不要開掃描或 `delete` 旗標。
