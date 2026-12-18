# FINAL-ROADMAP 研究與量測證據（#458／#459／#460／#461／#462／#463）

**只讀外部、不連資料庫、不改正式程式。** 第三方原始回應（`yahoo_universe.json`、`alpaca_*.jsonl`／`alpaca_run*.log`）一律 gitignored，不入庫。

| 檔案 | 用途 | 入庫 |
|---|---|---|
| `alpaca_news_probe.py` | #458：Alpaca News API 探測（憑證只讀環境變數，不輸出） | ✅ |
| `compare_alpaca_yahoo.py`、`alpaca_vs_yahoo.txt` | #458：Alpaca × Yahoo 逐事件比對與合併效果 | ✅ |
| `yahoo_universe_dump.py` | #459–#463：S&P 500 母體一次只讀倒檔（每檔 1 個 quoteSummary 請求，間隔 1.2 秒） | ✅ |
| `yahoo_universe.json`、`alpaca_events.jsonl`、`alpaca_run*.log` | 原始回應／日誌 | ❌ |

Alpaca 探測在 GitHub Actions 上執行（`research-alpaca-probe.yml`，推送觸發，已於研究結束後移除）；重現需要把工作流還原並確認 secrets 仍在。
