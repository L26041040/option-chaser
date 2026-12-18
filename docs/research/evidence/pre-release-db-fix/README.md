# PRE-RELEASE-DB-FIX 證據（Epic #468；回報#190）

報告：[`../../pre-release-db-fix.md`](../../pre-release-db-fix.md)。腳本只連本機測試 Postgres（`OC_TEST_DATABASE_URL`，有 localhost 斷言），會 TRUNCATE 共識／掃描相關表——**絕對不要指向 Production**。沒有任何 Production 存取。

| 檔案 | 內容 |
|---|---|
| `measure_leaderboard_reads.py`、`leaderboard_reads_before.json`、`leaderboard_reads_after.json` | DB-01：Production 規模種子（500 檔、Production 列大小）上，一次排行榜請求的 SQL 次數與讀取位元組；before＝在暫時 worktree 以基準 `4e182ed` 量，after＝修好後；回應位元組相同 |
| `capacity_simulation.py`、`capacity_{weekly,daily}_{pruned,noprune}.json` | DB-03／DB-04：逐日模擬每週 52 週／每天 150 天的全量掃描，每天跑與 Production 相同的維護（`delete` 模式），VACUUM FULL 後量表大小，結束時量冷啟動與最新版本查詢。不可壓縮填充；單位大小對齊 Production（版本 +7%、鏡像 +3%） |
| `bench_coldstart_backfill.after.out.json` | 回報#188 的 `bench_coldstart_backfill.py` 對新回填 SQL 重跑（鏡像未修剪的最壞情況）：175 → 72 ms @ 252 列／檔 |
| `repro_prune_resurrection.after.out.json` | 回報#188 的 `repro_prune_resurrection.py` 對修好的程式重跑：11 → 3 → 3（原 11 → 3 → 11） |
| `migration-rehearsal-db03.json` | `scripts/v31_migration_rehearsal.py`（V3 `45a4eb1` → 目前版本）：`all_pass: true` |
| `rollback-rehearsal-v32-db03.json` | `scripts/v32_rollback_rehearsal.py`（V3.1 `6e2620b` ↔ 目前版本）：14 項通過 |

DB-02 的請求數量測在單元測試裡（`src/useScan.throttle.test.tsx`，模擬 10 分鐘背景掃描與用戶端驅動掃描），不產生檔案。
