# V3.5 發布驗收（停點 1）：雙策略比較、行情與分析師資料解耦

> Owner 尚未授權合併與部署。這份文件記錄發布前能確定的事；授權後的 PR／合併 SHA、部署 ID 與 Production 驗收結果
> 放在 #479 的 issue 留言與該次回報（部署後不為了回填而再改 master）。

## 1. 範圍（相對 master `6e52900`＝目前正式版）

| 工單 | 內容 |
|---|---|
| #480 PERF-01 | 資料抽取基準研究（文件，無產品程式） |
| #481 PERF-02 | 「刷新行情」與分析師資料更新分開；掃描模式 `quotes`／`analyst`；分割偵測；每月自動更新接線（**預設關閉**） |
| #482 UX-01 | 展開卡片底部收合箭頭 |
| #483 UX-02 | 劇本庫 Call / Put 與 Spread 最佳收益率並列、可依任一類排序 |
| #484 FIX-01 | 後端計時測試競態（只改測試） |
| #485 PERF-03 | 結論：沒有值得施工的項目 |
| #495 UX-03 | 分析師排行榜雙策略並列、排序移出掃描設定、展開區兩類最佳並列、其他合格策略自己的類型切換 |
| #496 UX-04 | 「我的關注 → ＋ 新增」直接可見 |

## 2. 相容性（發布前查核）

- **沒有 schema 變更**：`git diff origin/master HEAD` 在 `api_app`／`option_chaser` 沒有任何 `CREATE／ALTER／DROP／ADD COLUMN／CREATE INDEX`。
  儲存層唯一的行為改動：`update_scan_run` 不再改寫已放棄（`abandoned`）掃描的狀態。
- **沒有依賴、排程、`vercel.json`、Queue consumer 變更**（`package*.json`、`pyproject.toml`、`api/` 未動）。
- 新增的環境變數只有 `ANALYST_AUTO_UPDATE`：**不設＝關閉**，本次發布不啟用。
- 新資料全部放在既有欄位的 JSON 裡：`scan_runs.v32` 的掃描模式、分析結果的 `quote`、劇本 `origin.scenario.strategies`、
  `system_settings` 的自動更新頻率。舊版讀到這些鍵會忽略。
- 金融公式、PR、Decimal 精度、最佳策略選取規則未改。
- 旗標維持：`ANALYST_EVENT_ARCHIVE` OFF（未設）、`CONSENSUS_VERSION_PRUNE=dry_run`、`SCAN_RECORD_PRUNE=dry_run`。

## 3. 回滾演練（【實測】本機 Postgres，不是 Production）

`scripts/v35_rollback_rehearsal.py`：正式版 `6e52900` 與 V3.5 兩套真實程式共用一個資料庫
（正式版建資料 → V3.5 升級 → 正式版讀回 → V3.5 再升級），15/15 通過；結果在
`docs/research/evidence/v35/rollback-rehearsal.json`。

- 回滾後舊版讀 V3.5 留下的排行榜、明細、共識、劇本全部 200；金融結果與回滾前一致。
- **唯一的代價**：回滾時若留著一筆做到一半的「只更新分析師資料」掃描又直接按「繼續」，舊版不認得這個模式，
  會在更新完分析師資料後**多抓一輪選擇權行情**（不報錯、資料不遺失）。所以回滾步驟先放棄未完成掃描。

## 4. 發布計畫（需 Owner 授權）

1. 重新確認目前 Production（部署 ID、commit、DB 指紋）並記下回滾目標。施工端最後一次唯讀查到（2026-12-23）：
   `6e52900`＝`dpl_CdBm6N7bAKfLuXaKg3hie7jA2Y4U`（READY、可回滾）。
2. 發布前確認沒有做到一半的掃描（有的話請 Owner 決定：等它做完，或放棄）。
3. 開 PR → CI → merge commit 合併到 master → Vercel 自動部署。
4. 代理人驗：部署 READY、三個正式網域同一 commit、`/api/health`、DB 指紋不變、排程未被改動、旗標狀態。
5. Owner 實機驗（需要登入／iPhone，代理人做不到）：見 §6。
6. 驗收通過後才解除 #479 的相依、接 #487；工單依 Owner 指示關閉。

不做：不啟用 `ANALYST_AUTO_UPDATE`、不為驗收啟動全量掃描、不開 Preview（與 Production 共用資料庫）。

## 5. 回滾方式

1. 有進行中的掃描：先暫停，再放棄（§3 的原因）。
2. 把 Production 指回發布前的部署（上面的 `dpl_CdBm6N7bAKfLuXaKg3hie7jA2Y4U`；Vercel Instant Rollback／
   `request_rollback`）。沒有資料遷移，不需要動資料庫。
3. 停止條件：登入、劇本或既有分析結果遺失、排行榜或劇本庫 500、設定儲存壞掉、頁面空白 → 立即回滾。

## 6. Owner 發布後實機驗收（iPhone）

- 設定頁底部版本顯示 V3.5。
- 劇本庫：每列同時看到 Call / Put 與 Spread 收益率；點任一欄排序；剛「存成劇本」的兩欄寫「尚未計算」，按重新整理後出現數字。
- 分析師：收合卡片兩類收益率、切換排序不需要等掃描；展開後兩類最佳並列；「其他合格策略」可切換類型；底部箭頭收合。
- 我的關注：「＋ 新增」→ 加入、移除。
- 掃描設定：只剩掃描範圍、門檻與分析師資料更新；「刷新行情」照常完成。

## 7. 測試結果

【實測】2026-12-23，本機。最後一次產品程式改動＝`d832e77`，之後的 commit 只有文件與截圖。

| 項目 | 跑在哪一版 | 結果 |
|---|---|---|
| 後端＋Postgres 全量（含儲存契約） | `bf45f84`（之後後端、後端測試、依賴、`vercel.json` 零改動） | 198 檔、4111 測試：4101 通過、10 跳過、0 失敗 |
| Vitest | `d832e77` | 85 檔、1778 通過 |
| TypeScript／Build | `d832e77` | 通過 |
| Playwright（iPhone＋Desktop，API 為 mock） | `d832e77` | 232 通過、24 跳過、0 失敗、0 flaky |
| 真瀏覽器＋本機真後端整合（假行情） | `d832e77` | 20/20 |
| 回滾演練（本機 Postgres） | `bf45f84` | 15/15（§3） |

- 後端 10 個跳過：記憶體假體沒有舊表、或鎖語意只存在於 Postgres 的案例；對應的 Postgres 版本都有跑。
- Playwright 24 個跳過：20 個是另一種裝置的專屬案例，4 個是只在要產生驗收截圖時才跑的案例。

全量回歸之後的前端改動（改完已重跑前端四項與整合驗證）：

- `283bbd5` 排行榜頁尾的黑色橢圓點（V3.2 起正式版就有）。
- `b9ea4f1`／`1b697dd` 設定頁版本標籤 V3.5。
- `d832e77` 桌機依 Spread 排序時兩個履約價被「…」切掉（正式版也會切；雙策略欄位讓這格更窄）。改為換行，列高不變（120 px）。

截圖（`docs/research/evidence/v35/final/`）：`analyst-board-desktop1280.png`、`analyst-board-mobile390.png`、
`library-desktop1280.png`、`library-mobile390.png`、`analyst-390-others-calls.png`。

開 PR 後的 review 修正（2026-12-24）：第一次分析逾時、沒算完的策略類型原本顯示「無合格策略」，改為「尚未計算」
（`api_app/main.py`，不改 schema；回滾到舊版時多出的鍵會被忽略）。相關 4 個測試檔含 Postgres 後端：688 個、0 失敗、6 跳過。

尚未驗證：實機 iPhone（§6）、Vercel 上的部署與 Queue 投遞、真實上游資料的雙策略結果、GitHub CI（開 PR 時才跑）。
