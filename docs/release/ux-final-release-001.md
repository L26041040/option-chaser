# UX-FINAL-RELEASE-001 發布紀錄：分析師頁 UX（#474／#475）＋ FIX-01（#476）＋ FIX-02（#477）

> Owner 於 OPTION-CHASER-UX-FINAL-RELEASE-001 授權「開票 → 修復 → 完整回歸 → 合併 → 正式部署」（2026-12-21 台灣）。
> 這份文件記錄**發布前**能確定的事；PR／合併 SHA、新的部署 ID 與 Production 驗證結果放在 #475／#476／#477 的 issue 留言與回報#197（部署後的 commit 不再改 master，避免多餘的重新部署）。

## 1. 範圍（相對 master `5d25e36`＝V3.4，PR #473）

| 項目 | 內容 |
|---|---|
| #474 UX-01 | 機會頁改名「分析師」；導覽「劇本庫｜分析師｜設定」；垃圾桶入口搬進劇本庫頁；舊劇本保存文字不改寫 |
| #475 UX-02 | 頁首只剩「掃描設定」「刷新全部」；六項設定收進預設收合的面板；手機方案 C（收合卡片 151 px、5 檔完整可見）；迷你 Trend Chart（`YYYY/MM` 橫軸）；PR 六級文字配色 |
| #476 FIX-01 | 劇本庫手機頂欄：Super User／Super Admin 在窄手機溢出（右側徽章＋重新整理成組、< 430 px 徽章簡寫 SU／SA） |
| #477 FIX-02 | smoke「持久登入」間歇失敗＝測試競態（只改 e2e：等正式程式登入後自己的那次重新載入） |

53 個檔案（不含截圖證據）。**後端只有 3 個檔共 4 行使用者可見文案**（`api_app/main.py` 兩條錯誤訊息、`digest.py` 一行、`opportunity_search.py` 劇本來源標籤）。

## 2. 不變項目（審查結果）

- **沒有 schema 變更**：`git diff origin/master HEAD -- api_app` 沒有任何 `CREATE／ALTER／DROP／INSERT／DELETE`。
- **沒有設定、依賴、排程變更**：`vercel.json`、`package.json`／lockfile、`pyproject.toml` 都沒動；沒有新增環境變數。
- 金融公式、API 契約、PR 的計算／篩選／排序、V3.4 背景掃描（Queues `scan-wake`）與持久化機制：未動。
- 旗標維持：`ANALYST_EVENT_ARCHIVE` OFF（未設）、`CONSENSUS_VERSION_PRUNE=dry_run`、`SCAN_RECORD_PRUNE=dry_run`、`OC_SCAN_BACKGROUND` 預設開。不啟用任何實際資料清理。
- Preview 與 Production 共用同一個 Neon 資料庫（既知）：不開 Preview、不在 Preview 做任何掃描或寫入。

## 3. 發布前記錄（唯讀，2026-12-21 台灣）

- 目前 Production：`dpl_DTuTwKnyevt79Jv6iKeyupi96EeL`，commit `5d25e362f02ed92cf377aec7a034cb7a26fba6f8`（PR #473，V3.4），READY，`isRollbackCandidate: true`；與 master 一致。
- **回滾目標＝上述 V3.4 部署**（發布後它是上一版）。更早：V3.3 `dpl_A9E5wY5M5cEyYCLTE6Kvi4dzFkYe`（`100f0c4`）。
- 分支 `claude/context-mhpwv6` 相對 master：領先、master 沒有分支沒有的 commit（可乾淨合併，沿用歷來的 merge commit）。

## 4. 回滾

- 沒有 schema／資料遷移，回滾只需要把 Production 指回上一版部署（儀表板 Instant Rollback 或 `request_rollback`）。
- **進行中的掃描**：回滾前先暫停掃描（`POST /api/opportunity/scan/pause`）——V3.4 背景掃描的 Queue 訊息綁部署；本次沒有改掃描程式，所以回滾不改變掃描資料的相容性。
- 停止條件：登入／劇本／既有分析結果遺失、排行榜 500、設定儲存壞掉、頁面空白 → 立即回滾，不等 Owner 驗收。

## 5. 驗收分界

代理人驗：建置與部署狀態、三個正式網域同一 commit、`/api/health`、DB 指紋不變、資料筆數前後一致（唯讀）、排程與背景掃描沒有被碰、旗標狀態。
Owner 驗（需要登入或實機）：分析師頁與 PR 配色、手機卡片資訊密度、Trend Chart 觸控讀數、卡片展開與既有操作、掃描設定與儲存、劇本庫與垃圾桶、登入持久化、背景掃描與進度持久化（清單見回報#197）。

成本控制：**不會**為了驗收啟動全量掃描。
