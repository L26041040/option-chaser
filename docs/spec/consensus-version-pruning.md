# 共識版本修剪（V3.5 FINAL-B5／#463，P4）

> ⚠ **PRE-RELEASE-DB-AUDIT-001（2026-12-16）**：切 `delete` 前必須先修兩個缺口——①冷啟動 legacy 回填會讓刪掉的版本復活（已重現）；②V3 相容鏡像 `consensus_snapshots` 不在修剪範圍、無上限成長。另外本文 §1、§5 的容量模擬用的是本機合成大小，Production 實測每版本（快照＋明細）8.54 KB＋鏡像 2.90 KB，原數字低估約 2.2 倍。詳見 `docs/research/pre-release-db-audit.md` §4、§9。**修正工單：DB-03（#471，Epic #468）**——回填只補比最新版本更新的鏡像列、鏡像納入修剪並保留每檔最新一列，完成後以實測大小重算本文 §1、§5 的模擬。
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

**V3 形狀的相容鏡像**（`consensus_snapshots`／`consensus_details`）永遠只有最新值、不隨版本成長，**不碰**——V3 回滾不受影響。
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
- **有掃描正在進行（`running`／`running_v2`）時整次不刪**（`skipped_reason=scan_running`，仍盤點與記錄）。
- **同一個交易內重新確認**：刪除前在交易內重新盤點引用，只刪「重新確認後仍然無人引用」的候選——盤點之後才新增的引用不會被誤刪（有測試）。
- **舊原語**：`Storage.prune_consensus_versions(keep)`（V3.1 收尾留下、沒有保留期限與重新確認）仍只准離線使用，`test_consensus_publish_boundary.py` 照舊釘住它的危險。
- Owner 離線檢視：`DATABASE_URL=… python scripts/prune_consensus_versions.py`（零刪除）；`--confirm` 才刪。

## 5. 一致性驗證與容量模擬（本機 Postgres，不碰 Production）

- 一致性（`tests/test_consensus_prune.py`）：清理前後，已發布版本的快照與明細、各檔最新版本、劇本原始推薦引用、策略結果依據的讀取結果**逐項相同**；
  未完成掃描凍結的版本在掃描結束前一律保留、結束後才可刪；V3 相容鏡像表筆數不變。
- 容量模擬（`docs/research/evidence/final-closure/prune_simulation.py`，每週一次 503 檔全掃、持續 52 週，30 天／保留 3 個，VACUUM FULL 後量）：

| 週 | 不修剪（版本數） | 修剪後版本數 | 修剪後大小 | 不修剪大小（推算） |
|---|---|---|---|---|
| 1 | 503 | 503 | 2.6 MB | 2.6 MB |
| 13 | 6,539 | 2,515 | 12.6 MB | 33.8 MB |
| 26 | 13,078 | 2,515 | 12.7 MB | 67.6 MB |
| 52 | 26,156 | 2,515 | 12.7 MB | **135.2 MB** |

修剪後在第 13 週進入穩態（每檔約 5 個版本：最新 3 個＋30 天內的 2 個），**不再隨時間成長**。
