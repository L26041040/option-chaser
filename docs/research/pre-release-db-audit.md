# 發布前資料庫總體審查（OPTION-CHASER-PRE-RELEASE-DB-AUDIT-001）

> 日期：2026-12-16（台灣）｜基準：`claude/context-mhpwv6` @ `e156824`（回報#187，V3.4＋最終施工）｜性質：**只研究、量測、設計**，
> 沒有修改程式、Schema 或 Production DB；`ANALYST_EVENT_ARCHIVE` 維持關閉、`CONSENSUS_VERSION_PRUNE` 維持預設 `dry_run`。
> 證據：[`evidence/pre-release-db-audit/`](evidence/pre-release-db-audit/)（Production 唯讀量測摘要、3 支本機重現腳本、2 支本機量測腳本、成長模型）。
> **後續（回報#189）**：Owner 採認 §11 的 1～4 項，開成 Epic **#468**：DB-01（#469）、DB-02（#470）、DB-03（#471）、DB-04（#472）；#467 被四張全部阻擋。路線見 `docs/spec/final-roadmap.md` §8。
> **施工結果（回報#190，2026-12-17）**：DB-01～DB-04 已施工並量測——排行榜 7.29 → 3.54 MB、掃描中重讀 ≤ 每 60 秒、修剪後冷啟動 11→3→3、鏡像每檔 1 列、掃描紀錄 180 天（皆 `dry_run` 預設）；前後對照與剩餘風險見 [`pre-release-db-fix.md`](pre-release-db-fix.md)。本文其餘內容保持審查當時的原貌。
> 標記：**【實測】** Production 唯讀查詢或本機 Postgres 實際執行；**【模型】** 由實測單位大小推算；**【假設】** 頻率、倍數等輸入值。

---

## 0. 結論（先講重點）

| 等級 | 數量 | 一句話 |
|---|---|---|
| **P0** | **0** | Production 參照完整性 14 項檢查全為 0；沒有發現資料遺失、權限外洩或一致性破壞。 |
| **P1** | **3** | ①#463 修剪刪掉的版本會在下一次冷啟動被 legacy 回填「復活」（**已重現**）；②V3 相容鏡像 `consensus_snapshots` 沒有任何保留機制，每次全掃 +1.46 MB；③排行榜每載入一次從 Neon 搬 **7.15 MB**，掃描進行中頁面每 10 秒重讀一次——**看掃描 1 小時 ≈ 2.58 GB**，免費方案每月 5 GB 用完會停機（HTTP 402）。 |
| **P2** | 5 | 掃描紀錄從未清理、冷啟動 DDL 拿 ACCESS EXCLUSIVE 鎖、冷啟動回填成本隨鏡像成長、最新版本查詢隨版本數線性變慢、選擇權快照保留政策決定使用者成長上限。 |
| **P3** | 7 | 重複索引、未用索引、外鍵、TOAST 壓縮法、備份 schema、results 帳本保留、文件小誤差——**不建議施工**。 |

**#467 判定**：**可以整合交付，但要附兩個條件**——
1. **`CONSENSUS_VERSION_PRUNE` 必須維持 `dry_run`**，直到 P1-1／P1-2 修好（否則切 `delete` 也收不回快照版本，而且每天製造刪除→復活的寫入翻攪）。
2. **P1-3（排行榜流量）建議在 #467 一併修正**：V3.4 的背景掃描讓「開著頁面看掃描」變成常態，現況每週一次掃描、每次看 30 分鐘就會到 **7.07 GB／月**【模型】，超過免費 5 GB。是否併入 #467，請 Owner 裁決（§11）。

---

## 1. 方法與資料來源

- **Production 唯讀**（Neon MCP `run_sql`，只有 `SELECT`／系統目錄／不執行的 `EXPLAIN`）：38 張表的列數、heap／TOAST／索引大小、`pg_stat_user_tables`／`pg_stat_user_indexes`、
  各 JSONB 欄位的文字長度（psycopg 預設以**文字格式**接收結果，所以 `octet_length(col::text)` 就是實際傳輸位元組）、14 項參照完整性計數、專案用量。
  沒有 `EXPLAIN ANALYZE`、沒有寫入、沒有壓力測試。摘要：[`prod_measurements.json`](evidence/pre-release-db-audit/prod_measurements.json)。
- **Neon 方案**：官方文件 *Neon plans*（Last updated 2026-12-11），以及專案設定（`free_v3`、`branch_logical_size_limit` 1 GiB、history 21,600 秒）。
- **本機 Postgres（`127.0.0.1:55432/octest`，合成資料）**：
  [`repro_prune_resurrection.py`](evidence/pre-release-db-audit/repro_prune_resurrection.py)、
  [`repro_coldstart_ddl_lock.py`](evidence/pre-release-db-audit/repro_coldstart_ddl_lock.py)、
  [`bench_version_growth.py`](evidence/pre-release-db-audit/bench_version_growth.py)、
  [`bench_coldstart_backfill.py`](evidence/pre-release-db-audit/bench_coldstart_backfill.py)、
  [`count_leaderboard_reads.py`](evidence/pre-release-db-audit/count_leaderboard_reads.py)（測試 app 實際計數 Storage 呼叫）；
  每支都有對應的 `.out.json`。
- **成長模型**：[`growth_model.py`](evidence/pre-release-db-audit/growth_model.py) → [`growth_model.out.json`](evidence/pre-release-db-audit/growth_model.out.json)。
- 單一主 Agent、沒有子代理；技能預設的「Explore 子代理＋暫存 HTML 報告」依 Owner 指令改為直接盤點並寫進本文件。

---

## 2. 現行資料庫架構

### 2.1 架構圖（依領域分組；實線＝程式層的引用，**資料庫層沒有任何外鍵**）

```mermaid
flowchart LR
  subgraph ID["身分與權限（owner-scoped）"]
    owners --- browser_identities
    owners --- owner_settings & owner_credentials & owner_verifications
    identity_tombstones
    main_account -.-> owners
    owner_merge_archive
    role_sessions
    superuser_audit_log
    feedback
  end
  subgraph SC["劇本庫（owner-scoped）"]
    scenarios --> current_results
    scenarios --> results
    scenarios --> snapshots
    scenarios --> events
    diagnostics
  end
  subgraph CON["分析師共識（全站共用）"]
    consensus_versions --- consensus_detail_versions
    consensus_published -->|snapshot_id| consensus_versions
    consensus_snapshots["consensus_snapshots（V3 相容鏡像）"]
    consensus_details["consensus_details（V3 相容鏡像）"]
    consensus_refresh_state
    consensus_refresh_leases
    analyst_events["analyst_events（#436，旗標 OFF，尚未部署）"]
    maintenance_runs["maintenance_runs（#463，尚未部署）"]
  end
  subgraph OPP["機會頁與掃描（全站共用）"]
    opportunity_analysis -->|consensus_snapshot_id| consensus_versions
    scan_runs --> scan_items
    scan_runs -->|frozen_consensus／frozen_scope| consensus_versions
    job_runs
    system_settings
  end
  scenarios -->|origin.consensus_snapshot_id| consensus_versions
  subgraph MKT["行情快取與運維（全站共用）"]
    rate_cache
    dividend_cache
    treasury_year_cache
    chain_backoff
    iv_observations
    iv_backfill_runs
    contract_iv_history
    operational_metrics
    rate_limits
  end
```

### 2.2 資料表用途、生命週期與保留機制【實測＋程式閱讀】

| 表 | 用途 | 形狀 | 成長驅動 | 保留機制 | 判定 |
|---|---|---|---|---|---|
| `snapshots` | 每次劇本分析的完整選擇權鏈快照（raw-data 下載、歷史依據） | 每劇本 ≤11 份 | 劇本數 × 分析次數 | 每日 cron：最新＋30 天內至多 10 份 | 受控；**最大表**（38.5 MB） |
| `current_results` | 劇本目前完整 view（明細頁熱路徑） | 每劇本 1 列 | 劇本數 | 隨劇本刪除 | 受控 |
| `results` | 分析事實帳本（不再帶 view） | append-only | 分析次數 | **無**（約 2.2 KB／次） | 慢速無上限（P3） |
| `events` | 劇本領域事件 | append | 操作 | 180 天 | 受控 |
| `diagnostics` | 應用診斷 | 全域最新 200 筆 | — | trim-on-write | 受控 |
| `consensus_versions`／`consensus_detail_versions` | 共識版本（排行榜、走勢、原始推薦、掃描凍結依據） | 每次刷新 +1 | 刷新次數 × 檔數 | #463 修剪（**預設 dry-run**） | **P1-1** |
| `consensus_published` | 已發布版本指標 | 每檔 1 列 | 檔數 | — | 受控 |
| `consensus_snapshots` | V3 相容鏡像（V3 程式只讀每檔最新一列） | 每 (symbol, as_of) 1 列 | 刷新日數 × 檔數 | **無** | **P1-2** |
| `consensus_details` | V3 相容鏡像 | 每檔 1 列 | 檔數 | — | 受控 |
| `consensus_refresh_state`／`_leases` | 刷新狀態、處理中鎖 | 每檔 1 列 | 檔數 | lease 逾時 | 受控 |
| `opportunity_analysis` | 每檔最新一份策略結果 | 每檔 1 列 | 曾分析過的檔數（≤503） | — | 受控（上限約 4.3 MB） |
| `scan_runs`／`scan_items` | 全量掃描進度與逐檔紀錄 | 每次掃描 1＋503 列 | 掃描次數 | 註解寫「保留 180 天」，**實際從未呼叫清理** | **P2-1** |
| `job_runs` | CPU 帳、執行紀錄 | 每次動作 1 列 | 操作 | 180 天（`job_runs.py`） | 受控 |
| `maintenance_runs` | 修剪執行紀錄（尚未部署） | 每日 1 列 | 天數 | 400 天 | 受控 |
| `analyst_events` | #436 原始事件（旗標 OFF、尚未部署） | 每事件 1 列 | 事件數 | 無（設計上永久） | 啟用時 +53.1 MB、+7 MB／年 |
| `owners`／`browser_identities` | 身分 | — | 訪客 | 匿名 owner 清理 cron | 受控 |
| `identity_tombstones` | 作廢憑證墓碑 | — | 作廢次數 | 400 天 | 受控 |
| `role_sessions`／`superuser_audit_log` | 舊角色 session／稽核 | — | — | 30／180 天 | 受控 |
| `operational_metrics`／`rate_limits` | 指標、限流計數 | — | — | 30 天／視窗後 1 小時 | 受控 |
| `iv_observations`／`contract_iv_history` | 歷史 IV | 每 (symbol, 日)／每合約 | 劇本 ticker 數 | 無 | 慢速（< 3 MB／年，P3） |
| 其他 11 張單列／小表 | 設定與快取 | — | — | — | 受控 |

### 2.3 重複儲存與相容結構（**不直接判為冗餘**）

| 結構 | 用途 | 判定 |
|---|---|---|
| `consensus_snapshots`／`consensus_details` | 回滾到 V3（`45a4eb1`）時舊程式讀「每檔最新一列」；V3.1+ 只在冷啟動 legacy 回填時讀它 | **保留**；但鏡像的**歷史列**（非每檔最新）沒有任何讀者——V3 的唯一讀取是 `DISTINCT ON (symbol) … ORDER BY as_of DESC`（`git show 45a4eb1` 確認）——是 P1-1／P1-2 的修剪對象 |
| `results` vs `current_results` | 事實帳本 vs 目前 view（SCALE-16 刻意分離） | 合理；舊列 view 已清（Production 0 列帶 view） |
| `oc_backup_owner_consolidation_001`、`oc_backup_test_owners_20261027` schema | Owner 保留的回滾備份 | 0.7 MB，保留（Owner 決定） |
| `rice_bootcamp` database（同一 Neon project） | 與本專案無關 | 7.9 MB，共用 1 GB 額度；Owner 自行決定 |

---

## 3. 容量分布【實測，2026-12-16】

- **整個 project 邏輯大小 130.2 MB**（= Owner 先前快照 129.64 MB）：`neondb` 99.4 MB、`postgres` 7.9、`rice_bootcamp` 7.9、`template0／1` 15.0。
- `neondb` 內：`public` 89.7 MB、`pg_catalog` 9.0、`neon_auth` 0.3、兩個備份 schema 0.7。
- `public` 前 7 大（合計 85.3 MB＝95%）：

| 表 | 列數 | 總大小 | 其中 TOAST | 每列 |
|---|---:|---:|---:|---:|
| `snapshots` | 162 | 38.5 MB | 38.3 MB | 237 KB（壓縮後內容 158 KB；文字 956 KB） |
| `current_results` | 25 | 12.9 MB | 12.7 MB | 514 KB（view 文字 443 KB） |
| `consensus_versions` | 3,568 | 10.6 MB | 8.6 MB | 2.96 KB（3,065 列是 legacy 回填） |
| `consensus_snapshots`（鏡像） | 3,180 | 9.2 MB | 8.0 MB | 2.90 KB（9 個交易日） |
| `consensus_detail_versions` | 1,006 | 5.6 MB | 5.2 MB | 5.59 KB（文字 14.5 KB） |
| `results` | 257 | 4.9 MB | 4.0 MB | 活資料約 1.9 KB；其餘是清掉舊 view 後可重用的 TOAST 空間 |
| `consensus_details`（鏡像） | 503 | 3.6 MB | 3.4 MB | — |

- **索引合計約 2.6 MB**，最大是 `consensus_versions` 兩個（各約 0.32 MB）。索引不是容量問題。
- 可重用空間：`snapshots` 實體 38.5 MB vs 活資料約 25.7 MB——差額是保留期清理後留下、之後寫入會重用的 TOAST 空間，**不是外洩**。

---

## 4. 資料生命週期與成長模型

### 4.1 單位成長【實測單位 × 【假設】頻率】

| 事件 | 新增 | 來源 |
|---|---:|---|
| 一次全量掃描（503 檔共識刷新） | 版本 1.49 MB＋明細 2.81 MB＋鏡像 1.46 MB＋掃描紀錄 0.38 MB＝**6.13 MB** | 實測每列大小 |
| 一個劇本（目前平均 6.5 份快照） | 2.27 MB（保留上限時 3.34 MB） | 實測 |
| 一次劇本分析 | `results` 約 2.2 KB（快照受保留期限制） | 實測 |
| #436 原始事件啟用 | 首次 +53.1 MB，之後 +7 MB／年 | `final-roadmap-data-quality.md` 本機實測 |

> 回報#186／`consensus-version-pruning.md` 的模擬用了本機合成大小（每版本 5.17 KB，不修剪每年 135 MB）；Production 實測每版本（快照＋明細）是 **8.54 KB**，再加上沒被計入的鏡像 2.90 KB。**原模擬低估約 2.2 倍**，§8 以本文數字為準。

### 4.2 #463 修剪是否足夠？——**不夠**，三個缺口

1. **刪了會復活（P1-1）**：`_MIGRATIONS` 的 legacy 回填在**每一次冷啟動**把「鏡像裡有、版本表沒有同 (symbol, as_of, computed_at)」的列補成 `legacy:` 版本。修剪刪掉的舊版本，鏡像那列還在，下次冷啟動就被補回來。
2. **鏡像沒人管（P1-2）**：修剪刻意不碰 V3 鏡像，而鏡像每個交易日每檔一列、永久累積。
3. **掃描紀錄沒人管（P2-1）**：`purge_scan_runs()` 存在、有測試，但**沒有任何呼叫端**（`grep` 全 repo 只有定義與測試）。

其他持續成長來源都已受控（§2.2）；`results` 帳本與歷史 IV 雖無上限，但每年 < 10 MB（P3）。

---

## 5. 查詢效率與主要瓶頸

### 5.1 熱路徑盤點（程式閱讀＋實測）

| 路徑 | 讀取 | 判定 |
|---|---|---|
| 劇本清單 `latest_summaries` | `current_results` 不選 view | ✅ 已窄化（SCALE-16） |
| 劇本明細 `latest_result` | 一列 view（443 KB 文字） | ✅ 一次一列，合理 |
| raw-data 下載 | 一份鏈快照（956 KB） | ✅ 只在使用者明確下載時 |
| 掃描狀態輪詢 `GET /api/opportunity/scan` | `scan_runs` 一兩列（< 2 KB） | ✅ 輕 |
| **排行榜 `GET /api/opportunity/leaderboard`** | 見 5.2 | ❌ **主要瓶頸** |
| 共識明細 `get_consensus_detail` | 索引反向掃描 LIMIT 1 | ✅ |

### 5.2 排行榜：每載入一次 7.15 MB【實測呼叫次數 × 實測每列位元組】

`count_leaderboard_reads.py` 對一次請求實際計數（記憶體 Storage，呼叫序列與 Postgres 相同）：

| Storage 呼叫 | 次數 | 每次檔數 | Production 每次位元組 |
|---|---:|---|---:|
| `consensus_snapshots_by_id`（已發布版本） | 1 | 全部已發布（503） | 1,786,476 |
| `latest_consensus_snapshots`（只為了 `_mark_newer_consensus` 比對「有沒有更新版」） | 1 | 母體＋關注（預設 503） | 1,786,476 |
| `latest_consensus_snapshots`（`_default_recommended` 在一致性讀取**之外**再算一次預設推薦） | 1 | **503（固定 S&P 500）** | 1,786,476 |
| `opportunity_analyses`（全部列、全部欄位） | 1 | 全部 | 1,388,918 |
| `consensus_refresh_states` | 3 | 全表 | 3 × 41,642 |
| `consensus_details_by_ids`（列上走勢） | 1 | 關注 7＋本頁 10 | 17 × 14,495 |
| 其他（指標、設定、掃描列） | — | — | 約 35 KB |
| **合計** | | | **≈ 7.15 MB** |

- 同一份 503 檔共識 JSON 被讀了**三次**；其中兩次只需要版本識別與少數欄位。
- **掃描期間**：`useScan` 每 10 秒輪詢狀態，已發布簽章（共識數、策略數）一變就重讀整個排行榜——V3.2 逐檔發布讓它**幾乎每次輪詢都變**（`OpportunityPage.tsx`：「成果每發布一檔就重讀排行榜」，沒有節流）。頁面可見時：**每小時 360 次 × 7.15 MB ≈ 2.58 GB**。
- 版本數成長的伺服器端成本【本機實測，`bench_version_growth.py`】：`latest_consensus_snapshots` 的 `DISTINCT ON` 需要排序該檔所有版本——每檔 3／7／26／52 個版本時 **8.4／13.3／40.9／110 ms**（線性）；以 id 讀取固定 6～10 ms。Production 計畫相同（Bitmap Index Scan → Sort → Unique，只做 `EXPLAIN`）。

### 5.3 冷啟動成本【本機實測】

- **legacy 回填**（每次冷啟動都跑、即使什麼都不插入）：鏡像每檔 7／52／252 列時 **1.8／47／175 ms**（`bench_coldstart_backfill.py`）。
- **DDL 鎖**：`ALTER TABLE … ADD COLUMN IF NOT EXISTS`（欄位早已存在）仍要 **ACCESS EXCLUSIVE**；若另一交易正持有該表的鎖，冷啟動會排隊，**排在它後面的一般 SELECT 也被卡住**（`repro_coldstart_ddl_lock.py`：DDL 等滿 3 秒 lock_timeout，後面的 SELECT 等了 2.5 秒）。Production 沒設 `lock_timeout`。

### 5.4 索引

- 沒有缺失索引會造成全表掃描的熱路徑（主鍵＋`consensus_versions_symbol_idx` 涵蓋）。
- `results_scenario_idx` 與 `results_pkey` **完全相同**（74 KB，每次插入多寫一份）——P3。
- `scan_runs_started_idx` 掃描次數 0——表極小，P3。
- N+1：清理 cron 已改成一次查主帳號（既有修正）；排行榜是「重複讀同一份」，不是 N+1。

---

## 6. 一致性與可靠性

| 項目 | 結果 |
|---|---|
| **參照完整性**【Production 實測】 | 14 項全為 0：孤兒 results／current_results／snapshots／events／scan_items／identities、無 owner 劇本、owner 不一致、懸空發布指標、缺明細的指標、懸空 origin（目前 0 個劇本帶 origin）、懸空分析依據、current 無對應快照。 |
| 交易邊界 | 15 個 `transaction()`／`snapshot_read()` 區塊**只包資料庫操作**，沒有包上游請求（逐一閱讀 `main.py` 2812／3198／3449／3487／5251／5354／5567／6094／6110／6514、`consensus_cache.py` 471／1037、`consensus_prune.py` 175；`data_lifecycle.py` 372／393 是 Owner 手動執行的一次性修復）。持鎖時間毫秒級，這是 P2-2 只列 P2 的原因。 |
| 掃描發布 × 版本修剪 × 背景掃描同時發生 | 修剪：有 `running`／`running_v2` 掃描整次不刪；刪除前在同一交易重新盤點引用；新版本受 `latest_n`＋30 天保護；發布只會往前移（`FOR UPDATE`）。背景掃描在檢查之後才開始的情形：它凍結的是目前已發布／最新版本，本來就受保護。**唯一能讓修剪結果失效的是 P1-1 的冷啟動回填**——不破壞讀取正確性（復活的是舊、未發布、沒人引用的版本，排行榜永遠讀指標或最新），但讓容量控制失效並製造每日寫入翻攪。 |
| 理論殘餘競態（P3） | 另存劇本與指標移動、修剪三者在同一瞬間，且被引用版本已超過 30 天又不在最新 3 個——需要該檔 30 天沒刷新卻又有 3 個更新的未發布版本，實務上不會發生；後果只是 origin 指到已刪版本（無外鍵、不影響其他資料）。 |
| 背景掃描中斷與恢復 | `scan_runs.v32.bg` 是唯一真相；部分唯一索引保證同時至多一個未完成掃描；交易都短。沒有發現新問題。 |
| Schema migration 與回滾 | 純加法遷移、冪等；回滾到 V3 依賴鏡像「每檔最新一列」——P1-1／P1-2 的修法**必須保住這一列**。另外 P2-2 的鎖行為。 |
| 使用者資料隔離 | 應用層隔離（`require_owner`＋每條 owner-scoped 查詢帶 `owner_id`）；DB 只有一個角色、沒有 RLS——單一應用程式的合理設計，Production 無 owner 不一致資料。 |
| 外鍵 | 全庫 0 個外鍵（CLAUDE.md 記載的「FKs deferred」）。完整性由交易＋清理原語＋稽核 SQL 維持，實測乾淨；新增外鍵屬 P3（回滾 V3 時舊程式的刪除順序可能被外鍵擋下，風險大於效益）。 |

---

## 7. Neon 免費方案（官方文件 2026-12-11）與目前用量

| 項目 | 免費上限 | 目前（12/1–12/15，【實測】） | 換算 30 天 |
|---|---|---|---|
| Storage | **1 GB／project**（帳號合計 20 GB） | 130.2 MB（12.7%） | — |
| History（instant restore） | 6 小時、最多 1 GB 變更 | 先前快照 10.93 MB | 受寫入量影響，遠低於上限 |
| Compute | **100 CU-hours／月**（0.25 CU、5 分鐘無活動就休眠、不可關） | 活躍 57,440 秒＝15.96 小時＝**3.99 CU-h** | **≈ 8.1 CU-h（8%）** |
| Network transfer（egress） | **5 GB／月**；用完 **compute 停機、HTTP 402，到下個月 1 日** | **738.2 MB** | **≈ 1.49 GB（30%）** |

超過 Storage：寫入失敗（可讀）；超過 Compute 或 Network：整個資料庫停機——**網路流量是最先撞到、後果最重的那一條**。

---

## 8. 長期預測（1／3／5 年）

【假設】：每週掃描 52 次／年、每日掃描 252 次／年；「使用者 ×N」＝劇本數 ×N（Storage）且操作量 ×N（Network、Compute）；修正後版本保留每週約 5、每日約 22 個／檔，鏡像只留每檔最新，掃描紀錄 180 天。

### 8.1 Storage（MB；上限 1,024；不含 #436）【模型】

| 情境 | 1 年 | 3 年 | 5 年 |
|---|---:|---:|---:|
| 每週掃描・現況（dry-run，什麼都不刪） | 426 | **1,069 ✗** | 1,713 ✗ |
| 每週掃描・切 delete 但未修 P1-1／P1-2 | 294 | 645 | 996 |
| **每週掃描・修正後** | **140** | **145** | **150** |
| 每日掃描・現況 | **1,653 ✗** | 4,750 ✗ | 7,848 ✗ |
| 每日掃描・切 delete 但未修 | 1,007 | 2,688 ✗ | 4,369 ✗ |
| **每日掃描・修正後** | **250** | **255** | **260** |
| 每週・修正後・使用者 ×5／×10 | 377／673 | 403／726 | 430／779 |
| 每日・修正後・使用者 ×10 | 783 | 836 | 889 |
| ＋#436 原始事件啟用 | +60（第 1 年）、之後每年 +7 | | 每日・修正後・×10・5 年＝**977** |

- 每日掃描、現況：約 **7 個月**撞到 1 GB；每週掃描、現況：約 **2.9 年**。
- 修正後，**容量上限改由使用者人數決定**（選擇權鏈快照每劇本 1.5～2.6 MB）：×10 使用者＋每日掃描＋#436 約 0.98 GB，貼近上限。

### 8.2 Network transfer（GB／月；上限 5）【模型，以實測 1.49 GB／30 天為基準】

| 情境 | 不看掃描 | 每次掃描看 10 分鐘 | 每次掃描看 30 分鐘 |
|---|---:|---:|---:|
| 每週掃描・×1・現況 | 1.49 | 3.35 | **7.07 ✗** |
| 每週掃描・×1・修正後 | 0.73 | 0.88 | 1.18 |
| 每日掃描・×1・現況 | 1.49 | **10.50 ✗** | 28.53 ✗ |
| 每日掃描・×1・修正後 | 0.73 | 1.46 | 2.93 |
| 每週・×5 現況／修正後 | **7.45 ✗**／3.64 | 9.31 ✗／3.79 | 13.03 ✗／4.09 |
| 每週・×10 現況／修正後 | 14.90 ✗／**7.28 ✗** | — | — |

- 「修正後」＝排行榜去掉兩次重複的 503 檔讀取（7.15 → 3.48 MB／次）＋掃描期間至多每 60 秒重讀一次（**每看 1 小時 2.58 → 0.21 GB**）。基準縮放假設目前流量以排行榜為主（見 §13）。
- 修正後仍可支撐約 **6 倍**目前使用量；到 ×10 仍會超過——那時要嘛再削排行榜（例如只讀需要的分析結果欄位），要嘛升級方案（不在本輪範圍）。

### 8.3 Compute（CU-h／月；上限 100）【模型】

| 情境 | ×1 | ×5 | ×10 |
|---|---:|---:|---:|
| 每週掃描 | 12.8 | 45.0 | 85.3 |
| 每日掃描 | 19.1 | 51.3 | **91.5** |

上界估計（假設互動時間隨人數線性相加、不重疊）；cron 每天 5 次喚醒（約 3.1 CU-h／月）是固定底。×10 逼近上限但未超過。

### 8.4 History

6 小時視窗內的寫入量：一次全掃約 6 MB 資料（含 WAL 開銷估 15～20 MB）；P1-1 未修時每天「刪除→冷啟動復活」的翻攪會再加數十 MB。距 1 GB 上限很遠，不是瓶頸。

---

## 9. 問題清單（P0～P3）

### P1-1　修剪刪掉的共識版本，冷啟動時被 legacy 回填復活

- **位置**：`api_app/storage/postgres.py` `_MIGRATIONS` 第 728–745 行（兩句 `INSERT … SELECT … WHERE NOT EXISTS`）× `api_app/consensus_prune.py`；表 `consensus_versions`、`consensus_snapshots`。
- **條件**：`CONSENSUS_VERSION_PRUNE=delete` 且被刪版本在鏡像有同 (symbol, as_of, computed_at) 的列（每檔每個交易日最後一次刷新都是）——也就是**幾乎所有**可修剪的版本。
- **證據【本機實測】**：一檔 11 個版本 → 修剪後 3 個 → 模擬冷啟動後 **11 個，其中 8 個 `legacy:` id 復活**（`repro_prune_resurrection.out.json`）。復活的只有快照、沒有明細；隔天修剪又刪、冷啟動又補，形成每日翻攪。
- **影響**：修剪只回收明細（每版本 5.6 KB），快照版本（3.0 KB）照樣永久累積；dry-run 報告的「預計回收」也因此失真。讀取正確性不受影響。
- **修法（建議）**：
  (a) legacy 回填只補「比該檔版本表最新一筆還新」的鏡像列——保住「V3 回滾期間寫進鏡像的資料，回到 V3.1+ 時補進來」的原始目的，舊列不再復活；
  (b) 修剪同一交易內順手刪除鏡像中「不是該檔最新 as_of」且早於保留期限的列（V3 只讀每檔最新一列，回滾不受影響）。
- **效益**（與 P2-1 合計）：每週掃描 3 年 645 → 145 MB；每日掃描 3 年 2,688 → 255 MB【模型】；冷啟動回填維持 ~2 ms。
- **成本／風險**：約 20～40 行 SQL＋Postgres 測試（修剪後冷啟動不復活、V3 形狀讀取仍拿到每檔最新、V3 回滾期間的新列仍被補回）。觸及每次冷啟動的遷移 SQL，需在本機 rehearsal（既有 `scripts/v31_migration_rehearsal.py`）跑一次。
- **#467**：不阻擋（預設 dry-run）；**但未修前不得切 `delete`**，並建議修正後再請 Owner 看 dry-run 報告。

### P1-2　V3 相容鏡像 `consensus_snapshots` 無上限成長

- **位置**：`save_consensus_snapshot`（`postgres.py` 1423–1439）每 (symbol, as_of) 一列；全 repo 沒有任何刪除。
- **證據【實測】**：Production 9 個交易日已 3,180 列／9.2 MB；每次全掃（不同交易日）+503 列／1.46 MB。
- **影響**：每日掃描 368 MB／年、每週 76 MB／年【模型】。
- **修法**：與 P1-1 (b) 同一處；只保留每檔最新 as_of（或保留期內）。
- **#467**：同 P1-1。

### P1-3　排行榜每載入 7.15 MB，掃描期間每 10 秒重讀——網路額度與停機風險

- **位置**：`api_app/main.py` `opportunity_leaderboard`（5219–5300）、`_default_recommended`（2608）、`_mark_newer_consensus`（5372）、`consensus_cache._items`（824）；前端 `src/useScan.ts`（`POLL_MS = 10_000`）＋`src/OpportunityPage.tsx`（`onPublished`／`onUpdate: refresh`）。
- **條件**：每次打開／重整機會頁；掃描進行中頁面可見時每次輪詢只要有新發布就重讀（逐檔發布下幾乎每次）。
- **證據【實測】**：呼叫計數（503 檔快照讀三次）＋Production 每列文字大小；目前月中已用 738 MB。
- **影響**：§8.2——每週掃描每次看 30 分鐘就 7.07 GB／月；用完 5 GB **整站停機到下個月**。
- **修法（不改 API 契約）**：
  (a) 後端：`_mark_newer_consensus` 改讀版本識別（symbol、snapshot_id、as_of、computed_at），只對「真的有更新版」的少數檔再讀完整快照；`_default_recommended` 在同一次請求重用已讀到的資料，不再另讀 503 檔——每次 7.15 → 約 3.5 MB；
  (b) 前端：掃描期間重讀排行榜節流為至多每 60 秒一次（狀態輪詢照舊 10 秒，進度數字照常即時）；
  (c)（可延後）`opportunity_analyses()` 只讀需要的檔與欄位。
- **效益**：看掃描每小時 2.58 → 0.21 GB；每週掃描×看 30 分鐘 7.07 → 1.18 GB／月【模型】。
- **成本／風險**：(a) 後端兩處、中等；需比對修正前後排行榜回應逐欄位相同（既有 `test_api_opportunity_*` 與契約樣本）。(b) 一個常數＋節流，**改變「每發布一檔就立即重讀」的既有行為**（最多延遲 60 秒）——需 Owner 同意。
- **#467**：**建議併入**；否則至少在 #467 交付說明中提醒「掃描時不要長時間開著機會頁」。

### P2

| # | 問題 | 位置／證據 | 效益 | 成本／風險 | #467 |
|---|---|---|---|---|---|
| P2-1 | `scan_runs`／`scan_items` 從未清理（註解說 180 天） | `purge_scan_runs` 無呼叫端；每次掃描 0.38 MB【實測】；另外它目前以 `started_at` 刪、**沒排除未完成掃描** | 每日掃描 3 年約 −240 MB | 接到每日 cron＋排除 open 狀態，約 10 行＋測試；低 | 建議順手 |
| P2-2 | 冷啟動 DDL 每次拿 ACCESS EXCLUSIVE | `_MIGRATIONS` 所有 `ALTER TABLE`；本機重現 | 消除「冷啟動排隊卡住讀取」的尾端延遲 | 方案：只在 schema 版本不同時跑遷移，或先查 catalog；但必須保住 V3 回滾後再前滾的回填——設計需謹慎 | 不建議在 #467 |
| P2-3 | 冷啟動回填成本隨鏡像成長 | 1.8 → 175 ms【本機】 | P1-1／P1-2 修好就自動解決 | — | 隨 P1 |
| P2-4 | 最新版本查詢隨版本數線性變慢 | 8 → 110 ms【本機】 | 修剪生效後自動有界 | — | 隨 P1 |
| P2-5 | 選擇權鏈快照保留政策（最新＋10 份／30 天）決定使用者成長上限 | 每劇本 1.5～2.6 MB【實測】 | 例如改 5 份／14 天：×10 使用者約省 200 MB | 產品決策（raw-data 歷史下載價值）；不屬發布前 | 不在 #467 |

### P3（不建議施工）

1. `results_scenario_idx` 與主鍵重複（74 KB）——刪它要在 Production 下 DDL，效益可忽略。
2. `scan_runs_started_idx` 未使用——表極小。
3. 補外鍵——目前完整性實測乾淨；外鍵可能讓回滾舊程式的刪除順序失敗。
4. TOAST 改 lz4——未在真實資料上量過壓縮率，屬猜測。
5. 備份 schema（0.7 MB）、`rice_bootcamp`（7.9 MB）——Owner 自行整理，與程式無關。
6. `results` 帳本與歷史 IV 無保留期——每年 < 10 MB。
7. 文件小誤差：`api_app/consensus_prune.py` 模組說明仍寫「→ `data_lifecycle.run_retention`」（回報#187 最後一個修正已改規格與部署文件，模組說明漏改）——下次碰這個檔時一併改。

---

## 10. 改善前後的預期效益（摘要）

| 指標 | 現況 | 修正 P1-1／P1-2／P1-3＋P2-1 後 |
|---|---|---|
| Storage（每週掃描，3 年） | 1,069 MB（超過） | 145 MB |
| Storage（每日掃描，1 年） | 1,653 MB（超過） | 250 MB |
| 排行榜每次載入的 DB 流量 | 7.15 MB | ≈ 3.5 MB |
| 看掃描 1 小時的 DB 流量 | 2.58 GB | 0.21 GB |
| 每週掃描、每次看 30 分鐘 | 7.07 GB／月（超過） | 1.18 GB／月 |
| 冷啟動回填（每日掃描 1 年後） | ~175 ms | ~2 ms |
| 可支撐的使用量倍數（先撞到的是網路） | ≈ 3 倍內（不看掃描） | ≈ 6 倍 |

---

## 11. 建議施工與不施工

**建議施工（請 Owner 裁決是否併入 #467）**

| 順序 | 項目 | 理由 |
|---|---|---|
| 1 | **P1-3 (a)** 排行榜去掉重複讀取（後端、不改契約） | 影響最大的流量來源，風險可用既有回應比對測試鎖住 |
| 2 | **P1-3 (b)** 掃描期間重讀節流 60 秒 | 單一常數；但改變即時更新行為，需 Owner 同意 |
| 3 | **P1-1＋P1-2** 回填只補較新的鏡像列＋修剪同時整理鏡像 | 讓 #463 真的有效；之後才能切 `delete` |
| 4 | **P2-1** 掃描紀錄清理接上每日 cron（排除未完成掃描） | 10 行、兌現既有註解 |

**不施工**：P2-2（設計需謹慎，延後）、P2-5（產品決策）、全部 P3。不新增服務、不換資料庫、不加 Redis、不改金融引擎。

---

## 12. #467 整合交付判定

- **具備整合交付條件**：沒有 P0；Production 完整性乾淨；所有發現都不會讓 #467 這次部署當下出錯。
- **附帶條件**：①`CONSENSUS_VERSION_PRUNE` 維持 `dry_run` 直到 P1-1／P1-2 修好；②P1-3 建議同批修正，否則交付說明需提醒網路額度風險；③Owner 決定是否把 §11 的 1～4 併入 #467（若併入，#467 的完整 CI 會一起涵蓋）。

---

## 13. 未驗證事項與研究限制

1. **流量組成未逐項實測**：免費方案沒有分日／分查詢的流量 API，也沒有 `pg_stat_statements`（Production 只有 `plpgsql`）；「目前流量以排行榜為主」是推論。本月 738 MB 也包含先前發布驗收時的人工查詢。
2. 排行榜每次 7.15 MB 是「實測呼叫次數 × Production 每列文字大小」，不是在 Production 上量到的 wire bytes（沒有在 Production 跑壓力或大量讀取）；psycopg 以文字格式傳輸 JSONB 是依其預設行為，協定開銷未計。
3. 呼叫計數在記憶體 Storage 上量；Postgres adapter 呼叫同一組方法，但未以 TCP 位元組計數器在 Postgres 上重跑。
4. 本機基準（8～110 ms）是開發機 Postgres，Neon 0.25 CU 實際會更慢；只用來看**成長斜率**。
5. 冷啟動 DDL 鎖的實際發生頻率未知（Vercel 冷啟動次數、當下是否有交易持鎖都沒有量測）。
6. Compute 模型把互動時間隨人數線性相加，是上界；實際喚醒時間會重疊。
7. V3.4 背景掃描與 `maintenance_runs`、`analyst_events` 尚未部署，相關數字是本機或模型值。
8. 「使用者 ×N」同時代表劇本數與操作量；若只是同一批劇本操作變多，Storage 幾乎不變（快照有保留上限），只有 Network／Compute 會放大。
