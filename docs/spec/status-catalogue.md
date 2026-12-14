# 統一狀態目錄（V3.1-T9／#428；V3.2 修訂）

> **V3.2（2026-12-08 Owner 裁決；Epic #442、施工票 #443）**：掃描改為逐檔發布（[`options-scanner/manual-scan.md`](options-scanner/manual-scan.md)
> 第 2、6、7 節）。排行榜每一列多一個**單檔狀態**（共識與策略的版本關係），對到下表既有代碼，不另造平行的狀態系統；
> 若施工需要新代碼，照本文件末「如何新增狀態」走完整流程。意義有變的代碼在目錄表內標「V3.2」。
>
> | 單檔狀態 | 對應代碼 | 標準文案 | 排名 |
> |---|---|---|---|
> | 一致 | 計算面／結果面既有代碼（`done`、`no_candidates`…） | 依代碼 | `done` 且有正報酬最佳策略才參與 |
> | 策略為上一版 | `needs_reanalysis` | 待重新分析 | 不參與 |
> | 尚未分析 | `pending`（在未完成掃描的待辦中）／`no_data`（不在待辦中） | 尚未分析（`pending`）／尚無資料（`no_data`） | 不參與 |
> | 更新失敗 | `failed`／`timed_out`／`quote_insufficient`／`unavailable`＋`last_attempt` | 依代碼 | 保留結果與已發布共識同版本且符合門檻才參與 |
>
> 沒有合格策略、無獲利策略、方向不明確、資料不足、策略已停用等終態**不得**被當成「尚未分析」。

> **REVISION-005**：#431 的報價健全性是合約／候選層的稽核關卡（`filter_stages`），沒有新增每檔狀態；#432 起新結果不再產生「選擇權到期日不足」；「部分完成」見 #434。本文件在 #439 施工時對齊；裁決見 [`options-scanner/shared-calculator-correctness.md`](options-scanner/shared-calculator-correctness.md)。

Epic #420。後端 `api_app/status_catalogue.py` 是代碼、分組、「是否算有效完成」與標準文案的唯一來源；前端 `src/statusCatalogue.ts`
是對應文案表；兩邊靠 `contracts/status_catalogue.json`（`scripts/gen_status_catalogue.py` 產生）逐字對齊。

## 目錄

| 分組 | 代碼 | 文案 | 有效完成 | 可達性證據 |
|---|---|---|---|---|
| 資料 | `no_data` | 尚無資料 | — | `WatchlistPanel.test.tsx`（watchStatus） |
| 資料 | `filling` | 補齊中 | — | `OpportunityPage.test.tsx`（加入關注時） |
| 資料 | `fill_failed` | 補齊失敗 | — | `statusCatalogue.test.ts`（含冷卻中） |
| 資料 | `no_data` ＋ 快照旗標 `no_coverage`（**FINAL-B4／#462**） | 無分析師覆蓋 | 是（分母不縮小） | `tests/test_no_coverage.py`；Yahoo 成功回應、`financialData` 存在、沒有 history 模組、平均目標價與人數皆空；**不重試**，與「資料不足」「失敗」分開 |
| 資料 | `needs_reanalysis` | 待重新分析 | 否 | `tests/test_status_reachable.py`（**V3.2**：觸發條件改為「結果的共識版本 ≠ 已發布版本，或版本未知」，取代「平均目標價改變」） |
| 計算 | `done` | 已完成 | 是 | 同上 |
| 計算 | `queued` | 計算中 | 否 | 同上 |
| 計算 | `pending` | 待計算（**V3.2** 文案改「尚未分析」：已發布共識、在掃描待辦中、尚無策略結果） | 否 | 同上 |
| 計算 | `failed` | 計算失敗 | 否 | 同上 |
| 計算 | `timed_out` | 計算逾時 | 否 | 同上＋`test_a_timed_out_family_is_never_reported_as_no_qualified_strategy` |
| 計算 | `quote_insufficient` | 報價不足 | 否 | 同上 |
| 計算 | `unavailable` | 無法計算 | 否 | 同上 |
| 計算 | `partial` | 部分完成 | 否 | `test_status_reachable.py`（`reach_partial`）；規則見 `tests/test_timeout_keeps_previous.py`（#434：沒有完整舊結果時，已算完的部分可看、不排名） |
| 結果 | `no_candidates` | 沒有合格策略 | 是 | 同上 |
| 結果 | `expiry_insufficient` | 選擇權到期日不足 | 是 | 同上（#432 起新結果不再產生；只留給舊紀錄，舊紀錄同時標「待重新分析」） |
| 結果 | `no_profitable_strategy` | 目標價成立仍無獲利策略 | 是 | 同上 |
| 結果 | `direction_unclear` | 方向不明確 | 是 | 同上 |
| 結果 | `strategy_disabled` | 策略已停用，僅保留歷史結果 | — | 同上 |
| 掃描 | `scan_running`／`scan_interrupted`／`scan_abandoned`；**V3.4（#452，已施工）新增** `scan_waiting_budget`／`scan_waiting_rate_limit`／`scan_paused`（畫面層級 phase：`background_running`／`waiting_budget`／`waiting_rate_limit`／`paused`／`retrying`／`interrupted_error`；資料庫狀態值不變） | 掃描中／掃描中斷（可繼續）／已放棄；**V3.4**：背景掃描中／等待每日額度恢復／等待上游限流解除／手動暫停／異常中斷（`scan_interrupted` 收窄為異常中斷）／已放棄 | — | 同上（`ScanPanel.test.tsx`） |
| 發布 | `publish_complete`／`publish_partial`／`publish_incomplete` | 完整結果／部分結果／不完整 | — | 同上（**V3.2**：不再描述「一次發布的那份結果」，改描述掃描結束時的涵蓋程度，顯示在掃描進度區；排行榜頂端橫幅移除） |
| 時間 | `option_quote_time_unknown` | 選擇權報價時間未知 | — | `dataTimes.test.ts` |

不算有效完成的：待計算、計算中、計算逾時、報價不足、計算失敗、無法計算、待重新分析——#425 的選擇權有效分析完成率不計它們，
分母也不因它們縮小。

## 計算逾時（F5）

引擎對單腿與 Spread 超過 `ANALYSIS_SOFT_DEADLINE`（45 秒）時，該策略類型標 `timed_out`。過去存下來的結果沒有任何逾時紀錄，排行榜
把它顯示成「這個策略類型沒有合格策略」。現在：

- `opportunity_search.family_statuses()`：這個策略類型有策略逾時 → `family_status.code = timed_out`（文案「計算逾時」）——優先於
  其他沒有最佳策略的原因，因為結果不完整；
- 排行榜每一列帶 `result_state`（目錄代碼）與 `valid_completion`；逾時是 `false`；
- 掃描：這一檔的 `result_state = timed_out`，不計入有效完成，發布時照常保存這份（不完整的）結果。

## 如何新增狀態

先在 `STATUSES` 加一筆（代碼、分組、文案、是否有效完成）→ 跑 `scripts/gen_status_catalogue.py` → 前端 `statusCatalogue.ts` 加同一個代碼與文案
→ 在 `tests/test_status_reachable.py`（後端可產生）或前端測試（純畫面）登記可達性證據。少任何一步，`tests/test_status_catalogue.py`、
`tests/test_status_reachable.py`、`src/statusCatalogue.test.ts` 會失敗。
