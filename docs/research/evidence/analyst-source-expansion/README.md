# ANALYST-SOURCE-EXPANSION-RESEARCH-001 證據目錄

研究報告：[`../../analyst-source-expansion-research.md`](../../analyst-source-expansion-research.md)。**只讀外部、不連資料庫、不改正式程式。**

| 檔案 | 內容 | 入庫 |
|---|---|---|
| `yahoo_events_dump.py` | 用 repo 既有 `YahooClient` 把 Yahoo `upgradeDowngradeHistory` 原始事件倒成 JSON（每檔間隔 1.5 秒） | ✅ |
| `firms.py` | **研究用**券商名稱正規化（品牌字根＋少數別名；不是正式程式，第一詞後備規則在正式環境不可用） | ✅ |
| `compare_benzinga_yahoo.py` | Benzinga 衍生歷史標題資料集 × Yahoo 事件的跨來源比對（兩輪配對、±3 天、目標價 ±0.5%） | ✅ |
| `benzinga_vs_yahoo.json` / `.txt` | 比對結果（逐檔計數、吻合／不同／僅單邊、前 8 筆未配對事件；標題截斷 90 字） | ✅ |
| `yahoo_staleness_vs_consensus.txt` | Yahoo 事件史在 12／18／24／36 個月窗內的券商數 vs Yahoo 自家共識人數 | ✅ |
| `yahoo_history_headroom.txt` | 事件史深度 vs 60 個月序列所需的 72 個月（含連續覆蓋起點） | ✅ |
| `nasdaq_vs_yahoo_AAPL.txt` | AAPL 的 Nasdaq（Zacks 轉載）券商名單與共識 vs Yahoo 事件史（僅 AAPL 一檔） | ✅ |
| `yahoo_events.json`（約 0.9 MB）、`nq_AAPL_*.json` | 第三方原始回應 | ❌ `.gitignore`（Yahoo 條款禁止散布；api.nasdaq.com robots 全禁）；重現請重跑下方指令 |
| `raw_analyst_ratings.jsonl`（440 MB） | HF 上的 Benzinga 衍生標題資料集 | ❌ 只放在本機暫存，**不入庫** |

## 重現

```bash
# 1) Yahoo 事件（約 1 分鐘；Owner 已採認個人使用 Yahoo，見 #389 LIVE-DATA-DELIVERY-001）
PYTHONPATH=. .venv/bin/python docs/research/evidence/analyst-source-expansion/yahoo_events_dump.py \
  AAPL MSFT NVDA AMZN GOOGL GOOG COF WMT AVGO JPM BABA TSM NVO ASML WDFC ERIE EXPD NWSA FDS LKQ
mv yahoo_events.json docs/research/evidence/analyst-source-expansion/

# 2) Benzinga 衍生資料集（HF 公開下載；沙箱實測 7.3 秒）
curl -L -o /tmp/raw_analyst_ratings.jsonl \
  https://huggingface.co/datasets/khaihernlow/massive-stock-news-analysis-db-for-nlpbacktests/resolve/main/data/raw_analyst_ratings.jsonl

# 3) 比對
cd docs/research/evidence/analyst-source-expansion
../../../../.venv/bin/python compare_benzinga_yahoo.py /tmp/raw_analyst_ratings.jsonl
```

注意：Yahoo 回應會隨時間變動（同一檔相隔幾分鐘就可能差幾列，見 `free-analyst-price-target-sources.md` §0），
重跑的數字會略有出入；比例與結論應一致。
