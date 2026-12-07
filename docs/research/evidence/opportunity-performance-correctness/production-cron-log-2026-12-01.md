# 正式站排程紀錄（Vercel runtime log 的 `cron-summary` 行）

來源：Vercel runtime log，專案 `option-chaser`，Production。Hobby 方案只保留 1 小時，
以下是當時讀到並記下的內容。時間為 UTC；美東時間（EST）＝UTC−5。

## 2026-11-30 18:05 UTC（13:05 ET，盤中）

```
cron-summary {"elapsed_seconds": 242.1, "consensus": {"processed": 182, "remaining": 321,
 "stopped_reason": null, "upstream_calls_today": 182, "daily_cap": 900, "skipped": []}}
```

只有分析師資料；還沒抓完，所以沒有選擇權背景分析。

## 2026-11-30 20:00 UTC 那一輪

沒有讀到（讀取時已超過 1 小時保留期）。由累計呼叫數 504 = 182 + 182 + 140 推斷它處理了 182 檔。

## 2026-11-30 22:58 UTC（17:58 ET，收盤後）

```
cron-summary {"elapsed_seconds": 187.8, "consensus": {"processed": 140, "succeeded": 139,
 "failed": 1, "skipped_count": 363, "remaining": 0, "stopped_reason": null,
 "upstream_calls_today": 504, "daily_cap": 900, "skipped": null},
 "option_analysis": {"queued": 25, "stopped_reason": "budget", "processed": []}}
```

分析師資料抓完；剩餘預算不到 75 秒，背景分析一檔都沒開始。

## 2026-12-01 05、07、09 UTC 三輪

沒有讀到（保留期已過）。

## 2026-12-01 11:55 UTC（06:55 ET，**盤前**）

```
cron-summary {"elapsed_seconds": 37.4, "consensus": {"processed": 1, "succeeded": 0,
 "failed": 1, "skipped_count": 502, "remaining": 0, "stopped_reason": null,
 "upstream_calls_today": 505, "daily_cap": 900, "skipped": null},
 "option_analysis": {"queued": 25, "stopped_reason": null, "processed": [
  {"symbol": "APO",  "origin": "recommended", "status": "no_candidates", "elapsed_seconds": 2.333, "cpu_seconds": 0.652, "families": {}},
  {"symbol": "BAC",  "origin": "recommended", "status": "no_candidates", "elapsed_seconds": 2.79,  "cpu_seconds": 0.105, "families": {}},
  {"symbol": "BALL", "origin": "recommended", "status": "no_candidates", "elapsed_seconds": 0.951, "cpu_seconds": 0.343, "families": {}},
  {"symbol": "BLK",  "origin": "recommended", "status": "no_candidates", "elapsed_seconds": 3.181, "cpu_seconds": 1.811, "families": {}},
  {"symbol": "CAH",  "origin": "recommended", "status": "no_candidates", "elapsed_seconds": 1.506, "cpu_seconds": 0.463, "families": {}},
  {"symbol": "CFG",  "origin": "recommended", "status": "no_candidates", "elapsed_seconds": 2.365, "cpu_seconds": 1.495, "families": {}},
  {"symbol": "CLX",  "origin": "recommended", "status": "done",          "elapsed_seconds": 0.894, "cpu_seconds": 0.113, "families": {"vertical-spread": 1, "single-leg": 3}},
  {"symbol": "COF",  "origin": "recommended", "status": "no_candidates", "elapsed_seconds": 2.245, "cpu_seconds": 1.161, "families": {}},
  {"symbol": "CPT",  "origin": "recommended", "status": "done",          "elapsed_seconds": 0.636, "cpu_seconds": 0.125, "families": {"vertical-spread": 1, "single-leg": 2}},
  {"symbol": "DUK",  "origin": "recommended", "status": "no_candidates", "elapsed_seconds": 1.271, "cpu_seconds": 0.44,  "families": {}},
  {"symbol": "EG",   "origin": "recommended", "status": "no_candidates", "elapsed_seconds": 0.877, "cpu_seconds": 0.293, "families": {}},
  {"symbol": "EQT",  "origin": "recommended", "status": "no_candidates", "elapsed_seconds": 1.331, "cpu_seconds": 0.214, "families": {}},
  {"symbol": "ESS",  ...（log 工具在這裡截斷，其餘 13 檔沒有讀到）
```

25 檔（當天的全部額度）在這一輪一次用完，全部用的是盤前報價。

## Owner 從正式資料庫觀察到的同一輪（Owner 提供，本研究無法直接讀正式資料庫）

- 25 檔完成分析嘗試，合計 CPU 約 12.6 秒。
- 7 檔有策略、18 檔「無合格策略」；18 檔之中 17 檔在其他到期日有合格候選。
- 7 檔有結果的股票中，4 檔存的候選到期日早於分析師目標月份。
