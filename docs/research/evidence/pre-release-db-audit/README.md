# PRE-RELEASE-DB-AUDIT-001 證據

報告：[`../../pre-release-db-audit.md`](../../pre-release-db-audit.md)。所有腳本只連本機測試 Postgres（`OC_TEST_DATABASE_URL`，腳本內有 localhost 斷言），
會 TRUNCATE 共識相關表——**絕對不要指向 Production**。Production 的數字只來自唯讀查詢，摘要在 `prod_measurements.json`。

| 檔案 | 內容 | 結果 |
|---|---|---|
| `prod_measurements.json` | Production 唯讀量測摘要（容量、列數、文字大小、索引、14 項完整性檢查、Neon 用量） | 不含使用者資料、owner id、email |
| `repro_prune_resurrection.py` → `.out.json` | #463 修剪後模擬冷啟動 | 11 → 3 → **11**（8 個 `legacy:` 復活） |
| `repro_coldstart_ddl_lock.py` → `.out.json` | 已存在欄位的 `ADD COLUMN IF NOT EXISTS` 是否仍搶 ACCESS EXCLUSIVE | 是；排在後面的 SELECT 等 2.5 秒 |
| `bench_version_growth.py` → `.out.json` | 每檔版本數 3／7／26／52 時排行榜兩條查詢的時間 | 最新版本查詢 8.4 → 110 ms（線性）；以 id 讀 6～10 ms |
| `bench_coldstart_backfill.py` → `.out.json` | 冷啟動 legacy 回填（無插入）隨鏡像列數的成本 | 1.8 → 47 → 175 ms |
| `count_leaderboard_reads.py` → `.out.json` | 一次排行榜請求的 Storage 呼叫次數 | `latest_consensus_snapshots` ×2（含一次固定 503 檔）＋by-id ×1、refresh states ×3 |
| `growth_model.py` → `.out.json` | 1／3／5 年 Storage、每月 Network、Compute 模型 | 見報告 §8 |

執行：`PYTHONPATH=. OC_TEST_DATABASE_URL=postgresql://postgres@127.0.0.1:55432/octest .venv/bin/python <script>`（`growth_model.py`、`count_leaderboard_reads.py` 不需要資料庫）。
