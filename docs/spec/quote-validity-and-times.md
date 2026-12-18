# 報價有效性、五種時間與休市標示（V3.1-T2／#423）

> **REVISION-005**：報價健全性與 `lastTradeDate`／`contractSize` 保存已由 #431 施工（第 1b 節）；裁決見 [`options-scanner/shared-calculator-correctness.md`](options-scanner/shared-calculator-correctness.md)。

Epic #420。實作：`api_app/quote_quality.py`、`api_app/market_session.py`、`api_app/status_catalogue.py`、
`option_chaser/data/quote_time.py`；前端 `src/dataTimes.ts`、`src/Leaderboard.tsx`。

## 1. 報價有效性（為什麼不能把「沒有報價」寫成「沒有策略」）

Yahoo 盤前（以及休市、上游異常時段）把選擇權買價歸零；引擎第一道過濾要求 `bid > 0`，整個到期日被濾光，
結果被寫成「目前沒有符合流動性與報價條件的合約」。研究 F1：正式站 2026-12-01 盤前那一輪 25 檔有 18 檔、
本機 11 檔樣本 9 檔「無合格策略」（盤中 0 檔）。

**檢查**：`quote_quality.assess(snap, target_month)`——六點規則選中的到期日（與引擎同一個函式、同一個資料日）
裡，有有效買價（`bid` 不是空值且 > 0）的合約比例。低於 `MIN_VALID_BID_RATIO`（**0.5**）＝報價不足
（`quote_insufficient`）。`_analyze()` 在跑引擎之前檢查，所以機會掃描、背景分析、補齊、劇本刷新全部遵守。

**門檻的由來**（技術參數，不是產品門檻，可設定：`create_app(quote_min_valid_ratio=…)`／環境變數
`QUOTE_MIN_VALID_RATIO`）：研究盤中樣本（2026-12-01，12 檔）選中到期日有買價的比例 65%–94%（最低 EG 65%、
CPT 74%、BALL 79%）；盤前幾乎全部歸零（DUK 盤前 5 個到期日合計只有 9 張合格 Put）。0.5 離盤中最低的 65% 有
餘裕、離盤前近乎 0 很遠。另一份真實鏈佐證（`tests/fixtures/real_chain_JPM_2026-11-22.json`，休市時段 yfinance 凍結收盤報價）：
近月視窗（含週選）69%、2027-01 視窗 78%、2027-06 視窗 85%——近月視窗因深度價外的買價為 0 而最低，仍高於 0.5。
盤前精確比例研究沒量到，所以用盤前／盤中各一份 DUK 形狀 fixture 校準
（`tests/test_quote_times_and_quality.py`）。沒有可交易的到期日（或選中到期日沒有合約）時沒有東西可判斷，
視為足夠，交給引擎既有的空結果分支。

**報價不足時**：
1. 這次分析不寫成結果——**保留上一份結果完全不變**（結果、`computed_at`、`chain_as_of`、結果裡的五種時間）；
2. 另記這次嘗試：`attempted_at`、`status = quote_insufficient`、`error`（原因與比例）、`next_retry_at`；
3. **計入實際上游請求預算**：請求已經發生，`upstream_requests` 照常計數（不扣的設計已被 REVISION-002 反轉）；
4. **重試冷卻 15 分鐘**（`QUOTE_RETRY_COOLDOWN_SECONDS` 可設定）：冷卻內再刷新同一檔 0 次上游，回
   `next_retry_at` 與原因（劇本刷新 429、`stage = quote_insufficient`；機會搜尋的 `failures[].reason =
   quote_insufficient`；補齊 `option.status = quote_insufficient`）。冷卻狀態存在 `system_settings` 的
   `quote_attempt:<SYMBOL>`；之後有一次足夠的結果就清掉；
5. 同一次掃描內不立即重打同一檔（冷卻即擋）；掃描結尾把它列入「報價不足」，由使用者稍後再按。

## 1b. 報價健全性（V3.1-T10／#431，共用計算機）

第 1 節處理「整條鏈沒有報價」；這一節處理「有報價但不可信」。規則只在 `option_chaser/filters.py`，單腿、價差、蝶式三條路
都經過 `apply_filters(..., spot=, underlying=)`：

| 關卡（`filter_stages` 標籤） | 類別 | 判準 |
|---|---|---|
| 合約規格非標準（調整後或非 100 股） | A | 來源申報 `contractSize` 不是 REGULAR；或 OCC 代號根是「標的＋數字」（例 `AAPL1`） |
| 合約規格未確認 | A | OCC 代號根對不上標的；或不是 OCC 代碼而來源也沒申報 REGULAR。**不假定為標準 100 股** |
| 報價越過價格界線（Ask 低於內含價值或 Bid 高於上界） | A | Ask < 內含價值 − max(0.05, 1%×內含價值)；Bid > 上界 + max(0.05, 1%×上界)（Call 上界＝股價、Put 上界＝履約價） |
| 以矛盾報價買進（單腿） | A | 這張合約的 Ask 與同期同類型某張合約構成可執行矛盾 |
| `pair_report.removed_quote_conflict`（價差） | A | 買腿的 Ask 或賣腿的 Bid 是被牽涉的價格面 |

可執行矛盾（`executable_conflicts`，同期同類型**所有**配對，不只相鄰）：應較貴的（低履約價 Call／高履約價 Put）Ask 低於
應較便宜的 Bid 超過一跳；或應較貴的 Bid − 應較便宜的 Ask 超過履約價差一跳。兩邊的價格面都記下，不判定誰錯、不刪合約、
不改原始報價；不使用「刪掉最可疑那張再重算」的貪婪演算法。代價（Owner 已接受）：與凍結報價相矛盾的正常合約也會被擋下，
例如 #169 的 CLX 120P——量測證據見 #439 的 12 檔重放表。

合約規格的確認依據：Yahoo／yfinance 申報 `contractSize`；Cboe 不申報，靠 OCC 代號根等於標的（OCC 對調整後合約一律改用
新的代號根）。舊快照沒有 `contract_size` 時同樣以代號根判定。

最後成交時間：Yahoo `lastTradeDate`（epoch 秒）、yfinance `lastTradeDate`、Cboe 每筆 `last_trade_time`（只採信帶時區的）
存進 `OptionContract.last_trade_time`；只當「最後成交」顯示，**不**進入第 2 節的任何時間欄位，也沒有 5 天的 `MAX_AGE`
（遠月幾個月沒成交是常態，照實顯示、不因舊而排除）。

## 2. 五種時間（互不冒充）

| 時間 | 意義 | 來源 | 欄位 |
|---|---|---|---|
| 分析師目標價發布時間 | 最新一筆與中位數（共識內各目標價的 `published_on`） | 既有共識資料（新增衍生欄位 `latest_published_on`；`median_published_on` 既有） | `times.target_published_latest／_median` |
| 股票現價時間 | 標的現價的時間戳 | Yahoo `quote.regularMarketTime`（Cboe 資料層的 `last_trade_time`，需帶時區） | `times.spot_time`、`ChainSnapshot.spot_as_of` |
| 選擇權報價時間 | 選擇權 bid／ask 報價的實際時間 | **目前 Yahoo 與 Cboe 的真實回應都沒有**（見下）；沒有就是 `null` | `times.option_quote_time`、`ChainSnapshot.option_quote_time` |
| 資料抓取時間 | 這次向上游抓取的時間 | 既有 `fetched_at`（`chain_as_of`） | `times.fetched_at` |
| 分析完成時間 | 引擎算完、結果寫入的時間 | 既有 `computed_at` | `times.computed_at` |

**三條不得互相冒充的規則**：股票現價時間不得冒充選擇權報價時間；最後成交時間（Yahoo 選擇權列的
`lastTradeDate`、Cboe 每筆的 `last_trade_time`）不得冒充 bid／ask 報價時間；抓取時間不得冒充任何行情時間。
原本把 `chain_as_of`（＝抓取時間）當「報價日期」顯示的地方改標「抓取時間」。

**上游實際提供什麼**（只檢查現有回應，不研究、不更換來源）：
- Yahoo v7 options：`quote.regularMarketTime`（股票）；選擇權列只有 `lastTradeDate`（最後成交，不用）。
  → 股票現價時間有值、選擇權報價時間一律 `null`。
- Cboe 延遲報價：頂層 `timestamp`（整份報價檔的資料時間，真實格式 `"2026-08-01 03:43:59"`，**無時區**）；
  每筆 `last_trade_time`（最後成交，不用）。→ 無時區＝格式不明，一律 `null`；只有帶明確時區才採信。

**「可靠」的判斷規則**（`quote_time.reliable_time`，全部符合才採信）：解析得出來（ISO 8601 字串或 epoch 秒）；
帶明確時區；不在未來（容許 2 分鐘）；與抓取時間差距不超過 5 天（涵蓋休市長週末的凍結報價）。

**顯示**：選擇權報價時間 `null` → 「選擇權報價時間未知」，**仍顯示**抓取時間與股票現價時間（各自標示）。列上簡短標籤
「抓取 … ／選擇權報價時間未知」；股票現價時間只標在股價旁（tooltip），不標在選擇權結果上；展開區完整列出五種。

**更新失敗**：保留上一份有效結果與它的原始五種時間，不被本次嘗試的時間覆蓋；失敗嘗試另記 `last_attempt`
（時間、結果、原因、`next_retry_at`），顯示「最近嘗試失敗於…」或「最近嘗試…因選擇權報價不足沒有更新」。

## 3. 休市顯示（只依選擇權報價時間）

- `market_open`：美東現在是不是常規交易時段（平日 09:30 ≤ 時間 < 16:00，EST／EDT 由 `zoneinfo` 處理）。**只看
  時鐘，不是資料時間**；排行榜 API 回傳，供 #425 在「刷新全部」開始前提醒使用者。
- `recency`（結果相對最近一個常規時段，**只依選擇權報價時間**；不得用股票現價時間、最後成交時間或抓取時間）：

  | kind | 意義 | 畫面 |
  |---|---|---|
  | `latest_session` | 市場開著，且報價屬目前這個時段 | 不加註 |
  | `last_valid` | 報價屬最近一個時段，現在休市（週末、假日、盤前盤後、美東跨日後到開盤前） | 「上次有效結果（選擇權報價時間…）」 |
  | `older` | 報價時間已知，早於最近一個時段 | 「資料時間較舊（選擇權報價時間…）」 |
  | `unknown` | 選擇權報價時間未知（目前多半如此） | 「上次抓取結果（選擇權報價時間未知）」＋抓取時間；不宣稱最新、也不宣稱屬於最近時段 |

- **不維護假日表**（沿用 `consensus_cache.trading_day()`）：假日以平日近似，後果只是標示（多標一次「資料時間較舊」），
  不觸發任何動作。美東日期跨日**不會**讓前一個交易日仍屬最近時段的結果變成較舊或失效。
- 休市期間打開機會頁與劇本庫：0 次上游請求，只讀已保存資料。

## 4. 狀態與「過期」

- 記錄狀態新增 `quote_insufficient`（報價不足）；畫面狀態新增 `quote_insufficient`、`needs_reanalysis`。
- **取消依日期判定的「過期」**（`STATUS_STALE` 移除）：沒有任何自動動作會因為過期而重算（#430），每天美東 00:00
  全部結果同時變「過期」是不誠實的。改成兩種標示：**待重新分析**（算結果時的輸入——平均目標價、目標月份、啟用的策略
  類型——與現在不同；只有使用者手動刷新才重算；**V3.4-C（#454）起**，劇本庫編輯計算參數會在儲存後自動單筆重新分析一次，見 [`options-scanner/v3.4-usability.md`](options-scanner/v3.4-usability.md) 第 4 節）與**資料時間較舊**（純標籤，見 `recency`）。不新增任何自動動作。
- 更新失敗或報價不足但保留了上一份結果時，這份結果的狀態不變（輸入沒變就仍是「已完成」），另帶 `last_attempt`。

## 5. 狀態目錄與「有效完成」

`api_app/status_catalogue.py`（#425 完成率、#428 狀態文案共用）：

- **算有效完成**（以有效報價得到的明確結果）：已完成、真正無合格策略、選擇權到期日不足、目標價成立仍無獲利策略（無正報酬）、
  方向不明確。
- **不算**：待計算、計算中、計算逾時、報價不足、計算失敗、無法計算、待重新分析。

排行榜每一列帶 `valid_completion`。完成率的分母永遠是這一輪應該分析的全部股票，不因為某些狀態「不算」而縮小。

## 6. 未做／風險

- 選擇權報價時間在現況下幾乎一律「未知」：保護結果正確性的是第 1 節的報價有效性檢查（bid > 0 的比例），不是時間標籤。
- 劇本詳細頁只多一行「選擇權報價時間未知」與時間的名稱標示（抓取時間）；劇本沒有分析師發布時間的概念，不顯示。
- 盤前比例的精確校準與正式站驗收（11 檔樣本盤中手動掃描一次，「無合格策略」≤ 1 檔）在 #429。
