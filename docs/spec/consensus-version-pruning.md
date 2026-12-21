# 共識版本修剪（FINAL-B5／#463，P4；隨 V3.4 發布）

> ⚠️ **已被 Owner 裁決 D4 取代（DATA-OPTIMIZATION-TICKETS-001，2026-12-22；Epic #486）**：**全部歷史共識版本與明細版本永久保留**（Point-in-Time 研究資料），容量改以無損內容去重控制（DO-08 #494）。
> 本文「切 `delete` 時保留最新 3 版＋30 天」的版本刪除規則**不得啟用**；`CONSENSUS_VERSION_PRUNE` 維持 `dry_run`，直到 DO-08 修訂修剪規則（使其不可能刪除任何版本）。
> V3 鏡像的修剪亦暫緩（D5）。新規格：`docs/spec/data-optimization.md` §8。以下內容保留原貌供追溯。

> ✅ **DB-03（#471，Epic #468；回報#190）已修好審查發現的兩個切 `delete` 前置缺口**（PRE-RELEASE-DB-AUDIT-001，`docs/research/pre-release-db-audit.md` §4、§9）：
> ①冷啟動 legacy 回填不再讓刪掉的版本復活（只補比該檔最新版本更新的鏡像列）；②V3 相容鏡像 `consensus_snapshots` 納入同一次修剪，**每檔每個來源只留最新一列**（Owner 裁決：方案 B）。
> 修好後的實測與容量模擬見 §5、§6 與 `docs/research/pre-release-db-fix.md`。`CONSENSUS_VERSION_PRUNE` 仍預設 `dry_run`；Owner 看過部署後第一份 dry-run 報告即可決定是否切 `delete`（不必等三天）。
>
> **狀態：已施工（`claude/context-mhpwv6`），尚未部署；Production 一律不在本輪清理。** Owner 裁決（FINAL-CLOSURE-IMPLEMENTATION-001）：
> 只採 P4，**正式取代 V3.1「共識版本永久不修剪」的舊規則**；P1／P2／P3 不施工。實作：`api_app/consensus_prune.py`；
> 測試：`tests/test_consensus_prune.py`（記憶體＋Postgres）；Owner 手動入口：`scripts/prune_consensus_versions.py`。

## 1. 為什麼

每次手動刷新一檔，`consensus_versions`＋`consensus_detail_versions` 就永久多一個版本（回報#186 量測：快照約 2.3 KB＋明細約 4.8 KB，
含索引約 5.2 KB／檔）。每週一次全掃（503 檔）＝每次 +2.6 MB；**一年 +135 MB**（模擬見 §5），與原始事件保存（首次補存 53 MB）加起來會吃掉免費儲存。

## 2. 引用盤點（哪些地方會用到一個共識版本）

| 引用處 | 讀法 | 保護原因 |
|---|---|---|
| `consensus_published`（已發布指標） | 排行榜、展開明細、歷史走勢（60 個月序列存在版本自己的 JSON 裡） | `published` |
| 每個 (symbol, 來源) 最新的 N 個版本 | 尚未發布的新版本、必要的回滾版本 | `latest_n`（預設 3） |
| `scenarios.origin.consensus_snapshot_id`（含封存劇本） | 機會原始推薦的依據（#433／#435：永久） | `scenario_origin` |
| `opportunity_analysis.consensus_snapshot_id` | 目前策略結果所依據的共識版本（歷史分析依據） | `analysis` |
| 未完成掃描：`scan_runs.frozen_consensus`／`frozen_scope`、`scan_items` 的暫存結果 | 跨日續跑要用同一版 | `open_scan` |
| 計算時間在保留期內 | 近期稽核與回溯 | `retention`（預設 30 天） |
| 計算時間讀不懂 | 不冒險 | `unparseable` |

**V3 形狀的相容鏡像**（DB-03 起納入修剪，Owner 裁決＝方案 B：每檔只留最新必要的一列）：
- `consensus_details` 本來就每檔一列（主鍵 `symbol`），**不碰**。
- `consensus_snapshots`（主鍵 `(symbol, as_of)`）每次共識更新都會多一列；V3 回滾程式只讀「每檔、每個來源 `as_of` 最大的那一列」
  （`DISTINCT ON (symbol) … ORDER BY symbol, as_of DESC`），並以 `ON CONFLICT (symbol, as_of)` 寫入。
  可刪的鏡像列必須**同時**滿足：(a) 同檔同來源有 `as_of` 更大的列（它不是 V3 會讀的那一列）；(b) 版本表有一個 `(as_of, computed_at)` 不早於它的版本（冷啟動回填永遠不會再需要它）。
  **必要例外**：尚未被回填的 V3 時代鏡像列（(b) 不成立）一律保留——它們是回滾資料來源；有掃描進行中時整次不刪。每檔每個來源最新的一列永遠保留。
- 冷啟動回填的規則同步收緊：只補「比該檔最新版本 `(as_of, computed_at)` 更新」的鏡像列／明細（第一次從 V3 遷移＝還沒有版本＝全補；回滾期間 V3 寫的新列＝更新＝補回，含同一天被 V3 覆寫、`computed_at` 較新的那一列；已被修剪刪掉的舊版本不會被補回）。
`consensus_published`、`scenarios`、`opportunity_analysis` 的任何一列都**不會被修改**，修剪只刪版本表的列。

## 3. 規則（優先序＝每個版本計入第一個成立的原因）

只有「沒有任何引用、不在每個 (symbol, 來源) 最新 N 個內、計算時間早於保留期限」的版本可以刪；快照與明細（同一個 `snapshot_id`）一起刪。

| 設定 | 環境變數 | 預設／下限 |
|---|---|---|
| 模式 | `CONSENSUS_VERSION_PRUNE` = `off`／`dry_run`／`delete` | **`dry_run`**（打錯字也是 dry_run，不會變成 delete） |
| 保留天數 | `CONSENSUS_VERSION_RETENTION_DAYS` | 30／下限 7（低於下限＝用預設） |
| 保留最新版本數 | `CONSENSUS_VERSION_KEEP_LATEST` | 3／下限 2 |

## 4. 安全與可控

- **冪等**：刪除原語依 id 刪、不存在略過；第二次執行刪 0 筆。
- **dry-run 預設**：沿用既有每日維護排程（`/api/cron/cleanup-abandoned-owners`：`run_retention` 之後呼叫 `data_lifecycle.run_consensus_version_maintenance`，結果以回應頂層 `consensus_versions` 回報；`run_retention` 本身的回傳契約不變），不新增排程、服務或費用；
  預設每天只盤點並記錄「預計刪幾筆、省多少」，Owner 看過之後才把 `CONSENSUS_VERSION_PRUNE` 設成 `delete`。
- **執行紀錄**：每次（含 dry-run）寫一列 `maintenance_runs`（`run_id`、模式、時間、完整報告 JSON；保留 400 天）。
  報告：總版本數與容量、各保護原因筆數、預計／實際刪除筆數與容量、刪除後剩餘。
  DB-03 起報告多了鏡像欄位：`mirror_rows_total`／`mirror_bytes_total`／`mirror_deletable_rows`／`mirror_deletable_bytes`／`mirror_deleted_rows`／`mirror_rows_after`；鏡像修剪與版本刪除在**同一個交易**裡（同一個 scan-running 守門、同一列執行紀錄）。
- **有掃描正在進行（`running`／`running_v2`）時整次不刪**（`skipped_reason=scan_running`，仍盤點與記錄）。
- **同一個交易內重新確認**：刪除前在交易內重新盤點引用，只刪「重新確認後仍然無人引用」的候選——盤點之後才新增的引用不會被誤刪（有測試）。
- **舊原語**：`Storage.prune_consensus_versions(keep)`（V3.1 收尾留下、沒有保留期限與重新確認）仍只准離線使用，`test_consensus_publish_boundary.py` 照舊釘住它的危險。
- Owner 離線檢視：`DATABASE_URL=… python scripts/prune_consensus_versions.py`（零刪除）；`--confirm` 才刪。

## 5. 一致性驗證與容量模擬（本機 Postgres，不碰 Production）

- 一致性（`tests/test_consensus_prune.py`）：清理前後，已發布版本的快照與明細、各檔最新版本、劇本原始推薦引用、策略結果依據的讀取結果**逐項相同**；
  未完成掃描凍結的版本在掃描結束前一律保留、結束後才可刪；V3 相容鏡像：修剪前後 V3 讀取結果相同、每檔最新一列永遠在（DB-03，見 §6）。
- 容量模擬（`docs/research/evidence/final-closure/prune_simulation.py`，每週一次 503 檔全掃、持續 52 週，30 天／保留 3 個，VACUUM FULL 後量）：

| 週 | 不修剪（版本數） | 修剪後版本數 | 修剪後大小 | 不修剪大小（推算） |
|---|---|---|---|---|
| 1 | 503 | 503 | 2.6 MB | 2.6 MB |
| 13 | 6,539 | 2,515 | 12.6 MB | 33.8 MB |
| 26 | 13,078 | 2,515 | 12.7 MB | 67.6 MB |
| 52 | 26,156 | 2,515 | 12.7 MB | **135.2 MB** |

修剪後在第 13 週進入穩態（每檔約 5 個版本：最新 3 個＋30 天內的 2 個），**不再隨時間成長**。

> ⚠ 上表是回報#187 的本機合成大小（每版本 5.17 KB）。DB-03 之後改用 Production 實測單位大小（每版本快照＋明細 8.54 KB、鏡像 2.90 KB）、不可壓縮填充重跑，見下節。

## 6. DB-03（#471）之後：鏡像納入、冷啟動不復活（2026-12-17；回報#190）

規則見 §2 末段（鏡像：每檔每來源只留最新一列；必要例外＝尚未回填的 V3 時代列）。證據：`docs/research/pre-release-db-fix.md`、`docs/research/evidence/pre-release-db-fix/`。

- **11 → 3 → 3**：審查時重現的「修剪後冷啟動 11 → 3 → 11」（8 個 `legacy:` 版本復活）修好後，同一支重現腳本得 11 → 3 → 3、復活 0 個、鏡像 11 → 1（`repro_prune_resurrection.after.out.json`；單元測試 `test_pruned_versions_do_not_come_back_after_cold_starts_11_to_3_to_3`）。
- **V3 回滾相容**：V3 程式對鏡像的讀取（每檔每來源 `as_of` 最大一列）修剪前後逐位元組相同；V3→V3.1 遷移演練 8 步全通過、V3.1↔V3.2 回滾演練 14 項通過（`migration-rehearsal-db03.json`、`rollback-rehearsal-v32-db03.json`）；回滾期間 V3 寫的新列（含同日覆寫）回來時被補回。
- **容量（本機模擬，503 檔，修剪全開）**：每週一次 52 週：不修剪 26,659 版本／334 MB → 修剪 2,515 版本、鏡像 503 列、這幾張表合計 35.7 MB（第 26 週起持平）；每天一次 150 天：不修剪 75,953 版本／946 MB（約第 160 天越過 Neon 1 GB）→ 修剪 15,593 版本、193 MB（180 天窗口滿約 204 MB 後持平）。
- **查詢與冷啟動**：修剪後每檔版本數封頂，最新版本查詢 5.7–26 ms（不修剪 36–94 ms）；冷啟動 `_ensure_schema` 11–19 ms（不修剪 31–52 ms）。
- **仍是 `dry_run` 預設**；Owner 看過部署後第一份 dry-run 報告（含 `mirror_*` 欄位）即可決定切 `delete`，不必等三天。尚未在 Production 驗證。
