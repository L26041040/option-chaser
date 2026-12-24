# DATA-OPTIMIZATION-001 證據

報告：[`../../data-optimization-research.md`](../../data-optimization-research.md)。2026-12-22 (台灣)。

| 檔案 | 內容 | 怎麼來的 |
|---|---|---|
| `prod-readonly.json` | Production 唯讀量測：表大小、JSON 欄位占比、文字／儲存比、序列去重比例、dry-run 報告、Neon 本期用量、Vercel 標頭 | Neon MCP `run_sql`（只有 SELECT）＋`describe_project`；curl 只看標頭 |
| `prod-probes.json` | Production 延遲探針：靜態檔 vs `/api/health` 配對、Vercel 冷啟動 vs Neon 喚醒拆分 | curl（只打靜態檔、`/api/health`、不存在的 `/api` 路徑；0 寫入） |
| `latency-baseline.json` | 分析師頁 B／C／D／E 延遲（真瀏覽器＋本機真後端，Production 規模種子），四種網路／資料庫設定，各 5 次 | `scripts/data_opt_latency.mjs` ＋ `scripts/data_opt_latency_server.py` |
| `latency-prefetch.json` | 原型：身分與設定不再排隊（Playwright 攔截模擬前端已有資料） | 同上，`OC_VARIANT=prefetch` |
| `latency-layer1.json` | 原型：排行榜只讀摘要層欄位（量測站 `--layer1`） | 同上，`OC_CONFIGS=tw-emulated-layer1` |
| `latency-layer1-prefetch-swr.json` | 原型：摘要層＋不排隊＋排行榜記憶體快取（第一次 B 是未快取，其餘是快取） | 同上，`OC_VARIANT=prefetch,swr` |
| `layer1-experiment-local.json`／`-neon-emulated.json` | 摘要層等價實驗：4 種策略類型×排序的回應**逐位元組相同**，資料庫位元組與伺服器時間 | `scripts/data_opt_layer_experiment.py` |
| `storage-experiment.json` | pglz vs lz4、序列內容去重、12 位有效數字 | `scripts/data_opt_storage_experiment.py`（本機暫存表，跑完即刪） |
| `growth-model.json` | 1／3／5 年容量（四種保存方式 × 每月／每週） | `scripts/data_opt_growth_model.py`（純算術，單位大小取自 `prod-readonly.json`） |

重跑：`npm run build` → `PLAYWRIGHT_CHROMIUM_PATH=/opt/pw-browsers/chromium node scripts/data_opt_latency.mjs out.json`（第一次含 `db-local` 會重建本機 `ocdataopt` 並灌種子，約 30 秒）；
其餘腳本直接以 `PYTHONPATH=. .venv/bin/python scripts/<name>.py out.json` 執行。全部只連 127.0.0.1 的本機 Postgres；量測站有行程內網路閘（只准 loopback）與金絲雀。
