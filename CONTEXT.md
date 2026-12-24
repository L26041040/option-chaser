# Option Chaser — 領域詞彙（ubiquitous language）

這份檔案給接手的人與 AI 一份**共用的名字**。規則：程式碼、issue、
commit、對話裡指同一件事時，用同一個詞；這裡沒有的概念要新增時，
先加進這裡再開始寫程式。

架構詞彙（module／interface／depth／seam／adapter／leverage／
locality）依 `/codebase-design` skill 的定義，不在這裡重複。

---

## 核心領域名詞

**Scenario（劇本）** — 使用者的一個主張：某個標的、某個目標年月、
某個目標價位（可選最好／最壞價位）。時間語意是**月級**的
（`target_month`，YYYY-MM），刻意不存在可填單一日期的欄位。

**Chain Snapshot（快照）** — 某一時刻抓下來的整條選擇權鏈。是所有
計算的輸入；一經抓取即為不可變事實。

**Lean Fetch（精簡抓取，V3.1-T6／#426）** — 只抓引擎之後會用的到期日，而不是整條鏈：第一個
請求取得全部到期日清單，再用六點規則（與引擎同一個函式、同一個資料日）選出至多 5 個，只抓這些
（每檔請求數 ≤ 1 ＋ 選中的到期日數）。機會掃描、背景分析、補齊預設精簡；**劇本路徑預設仍完整抓取**
（「原始資料」分頁與 CSV 要整份快照可供稽核）。總開關 `OPTION_CHAIN_LEAN_FETCH`、劇本路徑開關
`OPTION_CHAIN_LEAN_SCENARIOS`。詳見 `docs/research/v3.1-performance-measurements.md`。

**Scenario Origin（機會原始推薦，V3.1-T12／#433）** — 從機會排行榜「存成劇本」時，後端（`POST
/api/opportunity/save-as-scenario`，只指名股票、策略類型與候選）把**已發布**結果裡被點的那一列原樣存進劇本的
`origin`（JSONB，唯讀）：推薦策略、各腿、基準到期日與錨點差距、成本、損益兩平、條件收益率、共識摘要與版本
（`consensus_snapshot_id`）、資料時間、選擇權來源、選取規則、保存當時的劇本條件。0 次上游請求、0 次重新計算，
建立後**不自動補齊**；畫面標「來自機會的基準到期日分析」，完整計算機分析照實寫「尚未產生」，使用者按「重新整理」
才跑。重新分析或修改劇本都不覆蓋 `origin`（Postgres UPDATE 不碰這一欄）；條件改過另標「劇本條件已修改」。
劇本引用的共識版本不清除。

**PR 白話（V3.1-T16／#437；FINAL-C2／#465 修訂）** — 全站統一叫「**歷史共識排名（PR）**」，比較對象一定寫出來：PR90＝「目前共識比自身歷史
約90%的有效月份更集中（約位於自身有效歷史月份的前 10%）。」（`prSentence`；「前 N%」只在 PR ≥ 50 補上；說明文字同時講清楚：只和這檔股票自己的
過去比、不是各股票之間的排名、也不代表目標價會不會達成）。有效月份不足（`insufficient_history`）照實說不足、
不排序。分歧率＝目前各家券商目標價的分散程度；PR＝目前分歧率在自身歷史中的位置。Trend Chart 的 **PR 門檻線**由
後端 `consensus.percentile_threshold` 用同一個 midrank 函式換算成分歧率界線（含／不含等號），前端只畫。
【**最終路線（2026-12-15 開票，尚未施工）**：名稱將統一為「**歷史共識排名（PR）**」，PR90 可補充為「約位於自身有效歷史月份的前 10%」（#465）；Trend Chart **不再畫門檻線**（#466，篩選邏輯不變）。數學定義、門檻、取整與 API 語意都不變。見 `docs/spec/final-roadmap.md`。】

**Yield Verify（收益率驗算明細，V3.1-T17／#438）** — 每個推薦策略第一層的可驗算表：各腿合約代碼、買賣、Bid／Ask、
實際採用的權利金（買 Ask、賣 Bid）、最後成交時間（不是報價時間），合約乘數、每口成本、損益兩平、目標價、到期
達標時的合約價值、淨獲利、條件收益率。數字全部是共用計算機序列化的值（`store._candidate` 的 `multiplier`／
`baseline_value`／`value_per_contract`／`pnl_per_contract`、`_leg` 的 `premium`），機會只投影、前端只顯示。
**V3.3 修訂（Epic #446／#449，已施工、待 Owner 驗收）**：機會頁不再顯示這份驗算表（完整策略分析交給劇本庫，見「Opportunity Page／Scenario
Library 定位」）；後端照常保存與回傳，資料契約不刪。

**Consensus Version（共識版本，V3.1-T14／#435）** — 每次分析師資料計算是一個版本，以唯一、不可覆寫的 `snapshot_id`
識別（來源、股票、日期、計算時間、內容的雜湊；同一天手動刷新多次是多個版本）；快照與明細同一個 id、同一個交易寫入。
版本存在**新表** `consensus_versions`／`consensus_detail_versions`；V3 形狀的 `consensus_snapshots`／`consensus_details`
（主鍵 `(symbol, as_of)`／`symbol`）**維持原樣**，V3.1 同一個交易裡把「最新值」寫進去當**相容鏡像**（V3.1 自己不讀它）——
所以遷移是純加法，回滾到 V3 程式時舊程式照常讀寫，不需要任何資料庫復原（V3 回滾期間寫的列，下次 V3.1 冷啟動回填進版本表）。
**已發布版本**＝`consensus_published` 指標表（每檔一列）：排行榜、展開明細、推薦名單只讀這一版，在一次 REPEATABLE READ
一致性讀取裡讀完。**沒有指標（從沒發布過）或指標指向不存在的版本＝尚未發布**：畫面標「分析師資料（日期）尚未發布」、
不顯示共識數字、推薦名單不出現，**不退回讀最新版冒充已發布**（`unpublished_as_of`）；第一次發布在掃描發布交易或
單筆刷新時才發生。凍結名單時（篩選與版本凍結讀同一個時間點）綁定**整個掃描範圍**每一檔的最新版
（`scan_runs.frozen_consensus`；入選的另有 `frozen_scope[].snapshot_id`），選擇權分析只用那一版（跨日續跑也不重讀最新）；
發布時結果列、指標（被分析的＝結果實際使用的版本；沒被分析的＝**凍結的那一版，不重讀發布當下的最新版**，掃描期間別的
操作已發布更新版本就不倒退）與掃描標記在**單一資料庫交易**完成，交易內鎖住結果列，較舊的掃描不蓋掉較新的結果
（成功結果比 `computed_at`，失敗／逾時紀錄比嘗試時間）。機會結果記 `consensus_snapshot_id`（#435 之前的舊結果＝版本未知）。
「待重新分析」仍依**最新**版本的平均目標價判斷。**版本不再自動清理**（收集引用與刪除之間沒有鎖，會刪掉剛被引用的版本）；
容量成本與離線清理見 `docs/v3.1-production-acceptance-plan.md`。
**V3.2 修訂（逐檔發布，2026-12-08 Owner 裁決，#443）**：一致性範圍縮小到單一股票——分析師資料完成一檔就在同一個交易裡寫入版本並移動
該檔指標（只往較新移動）；掃描不再凍結整個範圍的版本（`frozen_consensus` 只用於轉換 V3.1 未完成掃描）；「待重新分析」改依
版本識別：結果的 `consensus_snapshot_id` ≠ 已發布版本（或未知）＝策略為上一版、不排名。見 `docs/spec/options-scanner/manual-scan.md`。

**Attempt Settlement（嘗試結算，V3.1-T13／#434）** — 所有寫入點（單筆、補齊、掃描發布、劇本庫刷新）共用的規則
（`opportunity_analysis.settle_attempt`；劇本庫在 `_refresh` 同一個語意）：一次嘗試只要不是**全部策略類型都完整
算完**就不是成功的嘗試——有上一份完整結果就沿用它與原始時間，另記嘗試（「計算逾時」、原因、時間、未完成的策略
類型）；沒有完整舊結果時，至少算完一個的存成「部分完成」（可看、**不進正式排行榜**、不算有效完成），一個都沒算完
的照舊各自標「計算逾時」。不混用兩次分析的不同策略類型。上游失敗與報價不足走既有的 `failure_record`。

**Quote Insufficient（報價不足，V3.1-T2／#423）** — 抓到的鏈裡，六點規則選中的到期日有有效買價
（bid > 0）的合約不到 50%（休市、盤前、上游暫時沒有報價）。**不是「沒有策略」**：這次不寫成結果、保留上一份結果完全不變、
另記這次嘗試、計入上游請求預算、15 分鐘重試冷卻（冷卻內 0 次上游）。見 `docs/spec/quote-validity-and-times.md`。

**Quote Soundness（報價健全性，V3.1-T10／#431）** — 共用計算機（`option_chaser/filters.py`）的唯一一份規則，劇本庫與機會
一起適用：(1) **合約規格**——只有確認是標準合約的才進得了有效排名（`contract_spec`：來源申報 `contractSize` 非 REGULAR、
OCC 代號根是「標的＋數字」＝非標準；代號根對不上或非 OCC 又沒申報＝規格未確認），**不明規格不假定為標準 100 股**；
(2) **單張可確認的不合理報價**——Ask 低於內含價值、Bid 高於上界（容忍 max(0.05, 1%)），排除；(3) **可執行矛盾
（Executable Contradiction）**——同期同類型兩張合約以可成交價格（Bid 對 Ask）比較出的矛盾；不判定哪張錯、兩張都不刪、
原始報價不改，只有**正好以矛盾價格面成交**的候選（買在被牽涉的 Ask、賣在被牽涉的 Bid）不參與有效排名（Owner 採認的
保守規則）。Ask 對 Ask 的單調性（FB5-03）仍只是品質標示。不因成交量、未平倉、最後成交舊而排除；不設收益率上限。
`OC_QUOTE_SOUNDNESS=0` 關閉 (2)(3)。**最後成交時間**（`last_trade_time`）只當「最後成交」顯示，永遠不是報價時間。

**五種時間（V3.1-T2／#423）** — 分析師目標價發布時間、股票現價時間、選擇權報價時間、資料抓取時間、分析完成時間，
各自獨立、不互相冒充：股票現價時間、最後成交時間、抓取時間都不得當成選擇權 bid／ask 的報價時間。選擇權上游沒有可靠
報價時間（目前 Yahoo 與 Cboe 的真實回應都沒有）＝「選擇權報價時間未知」。休市標示（上次有效結果／資料時間較舊）
只依選擇權報價時間；沒有依日期判定的「過期」。

**Manual Scan（手動全量掃描，V3.1-T8／#425）** — 機會頁唯一的資料更新入口，使用者手動按「刷新全部」：依序更新分析師資料
→ 篩選並凍結名單 → 取得選擇權資料並計算策略 → 統一發布。進度存在 `scan_runs`／`scan_items`（進度紀錄，不是工作佇列），
全站同時至多一個未完成掃描。**「刷新全部」開新掃描（重抓一切）、「繼續上次掃描」接續同一個掃描（已完成的 0 次重抓、
0 次重算）——兩個不同的動作**；【V3.3 以前：沒有自動繼續、沒有排程；**V3.4 取代（Epic #451／#452）**：開始後由背景任務持續到完成，額度／限流恢復後自動接續，仍不會自動建立新掃描】。掃描期間排行榜維持上一版，走完才一次發布；中斷（每日 CPU 預算、
上游上限、限流、關頁、錯誤）保留已完成結果與待辦、顯示原因與可恢復時間。**沒有任何固定分析檔數**：做多少由每日 CPU 預算
決定。完成率分開記錄（分析師資料更新、選擇權有效分析、整體狀態），推薦母體分母不因失敗縮小。見
`docs/spec/options-scanner/manual-scan.md`。
**V3.2 修訂（Progressive Publishing，逐檔增量發布，Epic #442／#443）**：取消全量階段屏障——每檔「更新分析師資料 → 發布共識 → 篩選 →
（入選）選擇權分析 → 發布策略」，兩種工作並行推進、誰都不等誰走完；中斷以工作為單位（分析師上游上限只擋分析師資料，選擇權
照做）；放棄只停止剩餘工作、不撤回已發布成果；排行榜每列標單檔狀態（一致／策略為上一版／尚未分析／更新失敗），只有一致的列
參與排名。「刷新全部」與「繼續上次掃描」的區別、手動原則、共用 CPU 帳本、無固定檔數、完成率定義不變。


**Status Catalogue（統一狀態目錄，V3.1-T9／#428）** — 全站唯一的狀態代碼表（`api_app/status_catalogue.py`）：資料面（尚無資料、
補齊中、補齊失敗、待重新分析）、計算面（已完成、計算中、待計算、計算失敗、**計算逾時**、報價不足、無法計算）、明確結果
（沒有合格策略、到期日不足、無正報酬、方向不明確、策略已停用）、掃描面、發布面、時間面；每個代碼有標準文案與「是否算有效完成」旗標。
前端文案表 `src/statusCatalogue.ts` 靠 `contracts/status_catalogue.json` 與後端逐字對齊。**計算逾時**＝引擎超過安全上限、
這個策略類型本輪沒算完——絕不顯示成「沒有合格策略」，也不算有效完成。見 `docs/spec/status-catalogue.md`。

**Candidate（候選）** — 一組具體可下單的部位（Spread 的買腿＋賣腿，
或單腿），連同它的估值與排名資訊。

**Analysis（分析）** — 拿一份 Chain Snapshot 對一個 Scenario 跑完
引擎，產出 View（見下）。同一份快照重跑必得同一結果。

**View（檢視）** — 一次 Analysis 的完整序列化結果，前後端之間的契約
本體（`store.serialize_result`）。前端零金融計算：每個顯示的數字都
已由引擎算好。

**Baseline Expiry／Baseline Selection（基準到期日／基準候選）** —
主圖與劇本卡片頭條數字所採用的那一組。清單的「最高收益率」與 Step 2
主圖必須同一口徑。
**機會的用法（V3.1-T11／#432，12 個月公平比較）**：基準到期日＝離目標月份（目前月份 + 12）錨點
（第三個星期五）最近的掛牌到期日，等距取較晚，**不限制晚於目標月份、不設差距上限**。機會向共用計算機
送 `expiry_scope="baseline"` 的請求——只抓、只窮舉這一期（每檔最多 2 次主要上游請求），單腿與 Spread
同一期；不依收益率、候選數或策略類型改選，基準期沒有合格策略就照實回報。結果記下錨點與天數差
（`expiry_selection`），選取規則版本 `selection_rule`；舊規則（到期日不得早於目標月份）的結果
標「待重新分析」。劇本庫與手動分析仍是六點視窗（預設 `window`）。同一快照下，計算機在基準期的
結果與機會逐欄位相同（`tests/test_baseline_expiry_scope.py`，12 條真實鏈）。

---

## 策略與方向（Initial V2，spec #217）

**Strategy Family（策略家族）** — 使用者在建立／編輯劇本時勾選的層級，
也是 `Scenario.strategies` 實際持久化的詞彙。首版三個：Call / Put、
Vertical Spread、Butterfly。使用者永遠只選到這一層，不接觸下面的
Subtype。

**Subtype（子型）** — Family 底下的具體結構（`long-call`、`long-put`、
`bull-call-spread`、`bear-put-spread`、call／put butterfly）。**由
backend 在分析當下展開**（family × Direction × 啟用集合），不落盤、
不進畫面選項；新增 subtype 不得讓前端多一個 tab 或 checkbox。既有
資料裡的 subtype 字串由**全站唯一一張靜態對照表**映射回 Family，
不做資料遷移。每個候選帶著它實際的 subtype 代碼。

**Scenario Bet Ranking（劇本下注排名）** — 本產品的定位：回答「如果
我的價格劇本成立，哪一個 Candidate 的成功情境報酬最好」。**不是**
risk-adjusted return、return on risk capital、max-loss efficiency、
portfolio optimization 或 suitability engine。報酬分母是今天實際投入
的成本（worst executable entry 的 net debit）；失敗情境不是排名維度。
推論：**不存在 unbounded max-profit 概念**——包絡量一律在既有的
scenario／到期日搜尋區間內導出，不掃描整個 underlying price domain
取教科書式的理論極值。

**Direction（方向，衍生三態）** — 看漲／看跌／持平，由 `target_price`
相對 spot 於**分析當下**算出。**永不落盤、不進事件**（它會隨 spot
改變，不是使用者存下來的偏好）。沒有容忍帶：極接近但不等於現價的
方向性劇本本來就合法。

**Eligibility（可選／不可選）** — 某個 Family 在某個劇本下能不能用。
在 backend 以 **subtype 為單位**判定，Family 層是「旗下任一啟用
subtype eligible」的 OR 投影。不可選的 Family 在畫面上要看得到並
說明原因；**frontend 只渲染 verdict，永不自行計算 eligibility**。
這是事實陳述，不是推薦、不是評語（見「名詞紀律」）。

**Profit Region（獲利區間）** — 非單調結構（Butterfly）兩個損益兩平
點所夾的區間。既有的保本 suffix 掃描只對**單調** payoff 成立，對
Butterfly 會誤報「永遠不損益兩平」，因此非單調家族改報這個區間；
單調家族的掃描邏輯逐位元不變。

**Per-family Representative（家族代表候選）** — 每個 Family 各自的
代表候選與其劇本報酬，落盤成 `family → {representative, best_return}`
的 map（additive 加欄位）。既有的 scalar `best_return` 與
`representative_candidate` **保留**，語意＝**跨 family 冠軍**——劇本
卡片頭條數字與詳細頁預設打開的主圖永遠是它，兩邊同一口徑。

**Family Tab（家族分頁，T11／#229 落地）** — 詳細頁呈現多 Family 並存
的機制：每個使用者啟用的 Family 各一個分頁，內部維持既有「依到期日
分組」結構完全不變；同一 Family 底下多個 Subtype 的候選在**同一個
排名池**裡競爭（依 `baseline_return` 合併重排），不依 Subtype 分區。
不可選的 Family 一樣有分頁、點得進去，內容顯示 Eligibility 給的原因
——facts-only，不隱藏、不反灰。**分頁選取獨立於「跨 family 冠軍」**：
切換分頁只換下面的排名內容，詳細頁最上方的摘要卡與主圖固定顯示冠軍
候選，不隨分頁切換而改變（沿用 QA1-06「主圖就是主圖，不跟著別處的
互動改變」既有原則，延伸到 Family 這個新維度）。只有一個 Family 時
完全不畫分頁列——這正是「口徑升級」對既有單一 Family 劇本的隱形性
保證：畫面逐位元不變，升級只在真的有多個 Family 並存時才看得出來。

⚠ **T11 施工時確認、需一併記住的既有事實**：`Scenario.strategies`
只要選了 `vertical-spread` 或 `single-leg`，`AnalysisRequest.strategies`
展開後恆是 2 個 subtype（該 family 的正反兩個方向），其中被 Direction
擋下的那個是 `status="skipped_direction"`——這代表 `view.results` 的
**第一筆不保證是冠軍**（`request.strategies` 的展開順序固定，不看
方向；被擋下的那個可能排在陣列前面）。任何要找「這次分析真正該顯示
的候選」的程式碼，都必須逐一掃過 `view.results` 找 `status==="ok"`
的那些再比大小，不能只取 `results[0]`——`family.ts::championCandidate()`
就是這個規則的落地。

---

## Refresh（刷新）語意

**Refresh Run（一輪刷新）** — 一次使用者動作所涵蓋的整批劇本刷新，
是一個**深模組**，也是一次 serverless invocation 的工作單位。Run 內
同 symbol 的 Chain 只抓一次（純記憶體去重，見 ADR-0001）。

**V3.5 預告（Epic #479，只開票、未施工）** — 分析師頁的資料更新會拆成三類、各自有狀態與時間：
**行情刷新（「刷新行情」）**＝目前股價＋選擇權行情，使用已保存的共識重算；**分析師資料更新**＝個別券商目標價與共識，
手動＋可關閉的低頻自動。屆時下面「沒有任何自動排程」的規則**僅就分析師資料**放寬。施工並發布前，下列規則照舊。
規格 `docs/spec/options-scanner/v3.5-refresh-decoupling.md`。

**Refresh Trigger（刷新時機）** — 規則來源 `api_app/refresh_rules.py`
（V3.1-T0／#430，取代舊的「只有兩種」）：**沒有分析資料才自動補齊；
已有分析資料，必須由使用者手動要求刷新。** 抓上游或重新分析的合法
觸發只有三種（**V3.4-C／#454 新增第 4 種：編輯劇本的計算參數**，見下），其他一切動作都是**唯讀**（0 次上游請求、0 次引擎呼叫）。
第 3 種「手動全部」的掃描一旦開始，**V3.4-A／#452 起**由背景任務持續到完成（使用者不必維持頁面；仍不會自動建立新掃描）：
1. **補齊（auto_fill）**——只在「新增」動作當下、只在**缺資料**時、只補
   缺的那一部分：建立劇本（只那一筆）、加入「我的關注」（缺分析師資料補
   分析師資料、缺選擇權分析補選擇權分析）、自訂清單新增代號（只補這些新
   代號缺的分析師資料）。同一項目併發只抓一次；最多一次嘗試、沒有背景
   重試；失敗後冷卻 15 分鐘（沿用 #398）；已有結果一律 no-op。
2. **手動單筆（manual_single）**——使用者明確要求刷新某一個項目，只處理它。
3. **手動全部（manual_all）**——使用者明確要求刷新某功能的全部：劇本庫的
   頂部「刷新全部」（全部未過期劇本）、「更新分析師資料」（S&P 500 ∪ 自訂
   清單 ∪ 我的關注，上限 600 檔，**不因「今天已更新」而跳過**）、機會頁的
   「刷新全部」掃描（#425）。

唯讀動作：登入、開站、重新整理、切換頁面、展開明細、排序、篩選、修改設定
（含機會設定與 SA 的策略政策）、**編輯劇本的備註或儲存未改變的參數**（編輯劇本的**計算參數**——目標價、目標月份、最高／最低價位、啟用策略集合——
**V3.4-C／#454 起**儲存後自動單筆重新分析一次，取代 #430「編輯只儲存」）。沒有任何會自動建立新掃描或自動更新行情的排程
（`vercel.json` 的排程只有利率快取預熱、匿名擁有者清理、每日摘要三個維護排程，加上 V3.4-A 的 `scan-watchdog`——每天兩次、只補送遺失的喚醒並就地推進**已授權**掃描，絕不建立新掃描；續跑本身由 Vercel Queues 訊息驅動，Neon 的 `scan_runs.v32.bg` 才是任務狀態的唯一真相），
機會頁沒有行情輪詢（V3.4 起掃描進行中進度區可唯讀讀取背景任務狀態，只讀資料庫、0 上游）。三種觸發都先通過同一份**每日程式測得 CPU 預算**守門
（`api_app/job_runs.py`，預設 300 秒，所有入口一視同仁）；用盡就不啟動、
0 上游，已完成的結果與未完成的工作都保留，額度恢復後：V3.3 以前等使用者手動繼續；**V3.4-A（#452）起由背景任務自動接續**（手動暫停、重試用盡的異常中斷、7 天無進展除外；異常中斷先自動重試 5／15／45 分鐘最多 3 次）。

**有分析資料／缺失／待重新分析** — *有分析資料*：該項目已存在一份分析
結果（含「已完成但沒有合格策略」這類明確結果）；*缺失*：沒有任何結果；
*待重新分析（stale_params）*：結果存在，但產生它時的輸入（目標價、目標
月份、最佳與最差價、啟用的策略集合）和目前設定不同。編輯劇本：只改備註或儲存未改變的參數 → 只儲存設定；**改了計算參數 → 儲存後自動單筆重新分析一次**
（V3.4-C／#454，取代 #430「編輯只儲存」）。分析完成前舊結果保留並標成待重新分析／更新中（卡片清掉 headline，舊結果只放在標示「舊參數
結果」的區塊）；它**不是**缺失，不走「補齊」。

**Continuation（續跑）** — 一個 Refresh Run 若在 server 端時間預算內
沒跑完，回傳「已完成的 rows ＋ remaining ids」，由前端自動再發一次
請求接續。分段是 60 秒函式上限的安全閥，不是常態路徑。

**Partial Success（部分成功）** — 一個 Refresh Run 裡，成功的劇本
照常落地更新，失敗的劇本保留舊資料並亮既有失敗燈號、可單卡重試
（2026-08-24 裁示 P2-a）。一顆壞掉的 symbol 不拖累整輪。

**Updating Badge（更新中徽章）** — 刷新進行中，卡片顯示**上一輪的
舊資料**並標記「更新中」，全程可瀏覽、可進詳細頁；結果回來逐批換新
（2026-08-24 裁示 P1-b，取代先前整段灰化鎖定）。

**Freshness（新鮮度）** — 每張卡片的資料時間戳。使用者辨識「我現在
看到的數字是哪一刻的」唯一依據，因此 Updating Badge 期間必須仍然
可見。

**Rate-Limited Stage（限流分層，SCALE-05／#260）** — 抓鏈失敗的既有
`{stage, message}` 分層家族新增一員。與 `fetch`／`analyze`／`params`／
`archived` 不同，它恆帶結構化的 additive metadata（`blocked_until`／
`retry_after_seconds`／`remaining_seconds`／`last_success_at`／
`incident`）——前端不得靠解析 `message` 字串推回這些事實，唯一
canonical 判斷點是 `chain_backoff.status()`（後端）。

**Sustained Incident（持續性事故）** — 連續失敗次數達
`chain_backoff.INCIDENT_THRESHOLD_FAILURES` 這個唯一門檻
（`is_sustained_incident()`）時的狀態，與單次偶發限流用不同文案
區分（指名 Cboe，非本站或劇本本身問題）。門檻只在後端定義一次，
前端只消費布林值 `incident`，不得自行重新設一個門檻猜測。

**Backoff Countdown（限流倒數）** — 前端 `useCountdownSeconds()` 對
`blocked_until`（絕對時間點）每秒重新計算一次剩餘秒數，來源永遠是
那個固定的絕對時間點，不是遞減的本地 state——rerender／props 沒變
不會意外重設倒數。倒數歸零前 backoff window 內重試鈕維持 disabled
（Regression Red Line：不允許 client retry storm）。

---

## Historical IV 子系統

**Exact-Contract Series（確切合約數列）** — 以 OCC 身份鎖定同一張
合約，回溯它自己的歷史報價再重解 IV。是 canonical 的那一條。

**Legacy Re-anchor Series（舊重錨定數列）** — 以 (tenor, delta) 座標
在歷史 surface 上重新錨定。與上者是兩條**平行獨立**的 pipeline，
最終在回應裡合併。

**Backfill（歷史補建）** — 把某 symbol 的歷史 IV 觀測值逐日補齊。
配額規則限制單次請求最多補 25 天，每個 symbol 每天只跑一批。

**Progressive Backfill（漸進補建）** — 補建不會一次到位，需跨數天
的使用者造訪才達到目標涵蓋率。這是刻意的取捨，不是缺陷。

**Two-Phase Backfill（兩段式補建）** — 冷 backfill 不再同步夾在
iv-history 請求裡：先立即回傳既有歷史把圖畫出來，補建由第二個請求
觸發，完成後圖表自動補全，卡片期間標「歷史資料補建中」
（2026-08-24 裁示 P3-a）。

**Normalized Skew（標準化偏斜）** — 買賣腿 IV 相對關係。⚠ **2026-09-09
起不再是使用者可見資訊**，見下方「Vertical 貴不貴退場」。

**Spread IV Gap（價差 IV 落差）** — 兩腿 IV 數列對齊後的差值數列。
對齊與裁切的順序（align-then-trim）是正確性關鍵。⚠ **2026-09-09 起
不再是使用者可見資訊**，見下方「Vertical 貴不貴退場」。

**Vertical 貴不貴退場（2026-09-09 Owner 裁示）** — Vertical Spread
候選**完全不顯示「IV 相對位置」卡片、也不發 iv-history 請求**。依據是
`docs/research/spread-package-valuation-verdict.md` 的裁決
`NO RELIABLE PACKAGE VALUATION YET`：上面兩個指標對純 vol-level 造成
的真實成本變動視而不見或方向相反，不是不夠精確，是讀反了。**這塊
功能現在只服務單腿候選（Long Call／Put）的逐腿 exact-contract IV。**
後端 `/iv-history` 端點與回應契約未動，兩個詞條描述的計算仍然存在，
只是前端沒有消費端——不得用「搬進 Advanced」「改個名字」的方式讓
任何一個半套指標回到畫面上。

**Point-in-Time（PIT，時點）** — 回算歷史某一天時，利率 r 與股利
率 q 必須取**那一天**的值，不能用今天的。違反此原則曾造成一次真實
的偏誤事故。

---

## Anonymous Public Beta（匿名身份與公開測試，2026-09-13 Owner 裁示，
spec OPTION-PUBLIC-BETA-SPEC-005）

**Anonymous Owner（匿名擁有者）** — 沒有登入任何帳號、單純由瀏覽器
一顆 cookie 識別出來的 owner。與既有 Ownership A-1 的 `owner_id`
概念是同一個型別、同一套 storage 層 fail-closed 過濾，差別只在
`identity_resolver()` 現在讀 cookie 而非永遠回傳固定 `"solo"`。

**Browser Identity（瀏覽器身份）** — 那顆識別匿名擁有者的 cookie
本身：**隨機無意義 id＋伺服器端查表**（不是帶簽章的 token——這樣
才能被伺服器單方立即作廢）。`HttpOnly`／`Secure`／`SameSite`（技術
條件允許時採 `__Host-` 前綴）；長效期（400 天，瀏覽器上限）；簽一次、固定到期（IDENTITY-FIX-002），已解析的請求在這顆 cookie 簽發滿 30 天（`OWNER_COOKIE_RENEW_AFTER_DAYS`，可設定）後以**同一顆** token 續簽（IRI-03／#363）——佔位請求永不簽、可解析的 cookie 永不被改成別顆。清掉 cookie、
換瀏覽器、或用無痕結束＝這個匿名擁有者的資料永久找不回來（Owner
Decision，Beta 階段接受，不做找回碼／email／帳號系統）——但 owner
identity 的 schema 設計本身不得阻礙未來加上這類機制。**建立時機是
惰性的（lazy creation）**——不是任何沒帶 cookie 的請求都會建立新
owner，只有真正進入需要 owner-scoped product state 的
user-facing flow 才建立；`/api/health`／cron／ops-admin 端點／
靜態資源／監控探測（uptime／Sentry 之類）等不得因缺 cookie 觸發
建立，避免 bot／排程流量洗出大量永遠不會再用到的 Abandoned Owner。

**Normal User（一般使用者）**（⚠ 2026-09-14
OPTION-PUBLIC-BETA-SUPERUSER-007 修正：本條與下面 Super User／
Service Credential 三條，取代本節原本的「Admin Capability」條目——
2026-09-13 SPEC-REVIEW-006 訂正的軸一／軸二正交概念保留並沿用，但
「Admin capability 只能做什麼」這個範圍本身被本輪裁示全面覆蓋、
正式改為 Normal User／Super User 兩層權限模型，詳見下）——只能
操作自己的資料與公開功能：使用公開提供的產品功能；查看與操作自己
owner-scoped 的資料；建立／編輯／刷新／刪除自己的 Scenario。不能
查看其他 owner 的資料、使用 system／admin operations、查看全站
營運數據、管理其他使用者、執行系統級管理操作。

**Super User（超級使用者）** — Normal User 的**完整權限超集合**：
可使用全部 Normal User 功能＋查看全站 operational metrics＋查看
所有使用者與 owner 資訊＋查看其他 owner 的資料＋執行系統管理功能＋
管理／刪除使用者資料＋執行 protected／exempt 等 lifecycle 管理＋
使用全部產品與 system／admin capabilities＋使用未對 Normal User
開放的測試／診斷能力。**刪除他人全部資料、批次刪除、修改系統級
設定、lifecycle protected／exempt 變更等高風險操作仍需二次確認＋
audit log／event**——這是操作安全護欄，不是權限限制。

**Service Credential（服務憑證）** — 例如 `CRON_SECRET`、legacy
`OPS_SECRET`——僅供服務與服務之間驗證（machine-to-machine，例如
供 Vercel Cron 自動呼叫），**不代表 human user level**，不是 Owner
要記住或分別輸入的第二套／第三套帳密；Owner 登入 Super User 一次後
即可使用全部 Super User 介面與操作，不得因為換頁面就要求重新輸入
不同 secret。

**Owner Identity（資料歸屬）** 與 **User Level（權限範圍）** 是
兩條正交的軸，不得耦合：
- **軸一（Owner Identity，資料是誰的）**：所有人（含 Owner 自己）
  一律透過 Browser Identity（cookie）解析出 owner_id，沒有第二種
  身份建立路徑，沒有由建立方式決定型態的 `owner_kind` 欄位。
- **軸二（User Level，這個人有多少權限）**：Authenticated User →
  User Level（`normal` | `superuser`）→ capability。單一驗證機制
  （名稱與 session／token 細節留 `/to-tickets` 決定），驗證成功後
  建立 server-side 可判斷的 Super User capability——**不得**寫進
  可由 client 任意修改的 cookie／localStorage、**不得**讓知道
  owner_id 本身等於取得 Super User、Normal User **永遠不得**自行
  升級成 Super User。
- Owner 使用產品本身時走的是自己**透過軸一取得的正常 owner_id**；
  這個 owner_id 之後可以被一個**受 Super User 權限保護的動作**
  標記為 protected／exempt，使其結構性豁免 Abandoned Owner
  生命週期政策——**這只是設定既有 owner_id 上的一個旗標，不是由
  Super User 權限建立新身份**。Owner 既有的 `solo` 資料一次性遷移
  到這個（軸一取得、軸二標記為 protected 的）owner_id 後，`solo`
  這個特殊值退出正常產品語意。
- **不存在第三種 human permission level**——`CRON_SECRET`／
  `OPS_SECRET`（若保留）等 service credential 不得升格為人類角色。

**Abandoned Owner（閒置擁有者）** — 匿名擁有者連續 **30 天**沒有
任何**真人明確操作**（建立／編輯／手動刷新／封存等主動動作；純粹
因為使用者剛好開著瀏覽器觸發的既有「開站自動刷新」**不算**）。
天數必須 config 化，不得寫死常數。

**Grace Period（緩衝期）** — 進入 Abandoned Owner 狀態後的 **7 天**
緩衝——這段期間內使用者只要回來做一次明確操作即完全解除倒數，
過了緩衝期才真正 Hard Delete。天數同樣必須 config 化。

**Hard Delete（永久清除）** — 對一個匿名擁有者執行的 **owner-wide
deletion primitive**：必須完整處理 `scenarios`／`results`／
`snapshots`／`events`／`current_results`（既有 5 張，但要接上真正
owner-wide 呼叫）＋`diagnostics`／`owner_settings`／
`owner_credentials`／`owner_verifications`。**Shared market facts 不跟著任何 owner 刪**
——`rate_cache`／`treasury_year_cache`／`dividend_cache`／
`chain_backoff`／`operational_metrics`／`contract_iv_history`／
`iv_observations`／`iv_backfill_runs` 這些 system-wide 表與單一
owner 無關，是既有 Ownership A-1（SCALE-06/11）分類的直接延伸，
不新增例外。使用者也能自助觸發（「立刻刪除我的資料」入口），
跳過緩衝期立即執行。

**Quota（額度）** — 每個匿名擁有者的用量上限：最多 10 個 active
scenario（垃圾桶內不計入）、同一 scenario 30 分鐘內不重新取得
fresh chain（既有 **Refresh Trigger** 三時機之一的**節流閘門，不是
第四種觸發時機**）。這是 Controlled Beta 的**起始值**，非永久規格，
必須 config 化、依實際數據調整。

**Global Fuse（全站保險絲）** — 全站每日 vendor 呼叫量的軟性上限，
沿用既有 `chain_backoff`（provider-global 429 backoff）與
`operational_metrics` 機制延伸；觸發時全站進入既有 Backoff
Countdown 那一套「只給舊資料＋倒數」降級模式，**優先 graceful
degradation，不回 500**。

**Controlled Beta（受控測試）** — Public Beta 前的階段：真人 UX
validation 之外，主要靠 synthetic load test（走既有 DI 注入點
`fetch=`／`rate_loader=`／`dividend_loader=`，mock 掉真實 vendor，
不得規避 vendor rate limit 或偵測）驗證 Scenario 建立／刷新／DB
成長／額度觸發等行為。**用 Exit Criteria 判斷是否可進 Public
Beta**（ownership isolation／quota 與 fuse 確實被測到／graceful
degradation／cleanup lifecycle 可驗證／CI 正常／storage 成長可
接受／無 sustained critical incident／真人可完成核心流程），
**不是固定觀察兩週這種時間門檻**。

**Public Beta（公開測試）** — 分兩階段：第一階段只把連結交給外部
使用者、不主動大規模社群曝光；第二階段是否進一步公開推廣，依第一
階段實際數據另行決定，本輪不預先設定觸發條件。

**Release Gate（發布關卡）** — 判準固定為四類硬 blocker：資料
外洩／成本失控／網站不可用／使用者基本無法理解產品。只有真的會
造成這四類之一的事才排進 Public Beta 前必做，其餘一律排入之後——
不得把 nice-to-have 偷偷升格成 blocker。

---

## 選擇權機會搜尋器（施工中：真實資料源 Yahoo 已接線，#397；規格 #389、`docs/spec/options-scanner/`）

**Opportunity Search（選擇權機會搜尋器）** — 在使用者選的搜尋母體內，用分析師共識篩出
標的並產生劇本，再由既有引擎窮舉、跨標的排序的功能。排名口徑與 Scenario Bet Ranking
相同。
_Avoid_: 掃描器推薦、選股器

**Opportunity Page／Scenario Library 定位（V3.3 固化，Epic #446；UX-01／#474 起使用者可見名稱是「分析師」頁，內部 `opportunity` 命名不變）** — **機會頁**＝分析師共識
篩選器與投資機會雷達：快速瀏覽分析師共識、60 個月歷史趨勢與代表策略。**劇本庫**＝完整選擇權
計算與策略分析工具：各腿報價、完整候選、驗算與歷史。機會頁不重複呈現完整計算機的內容，
上面的策略是「代表策略」，完整分析靠「存成劇本」。共用計算機仍是唯一一份金融規則；後端資料
契約（原始報價、驗算數值、版本依據）不因畫面精簡而刪除。規格：
`docs/spec/options-scanner/v3.3-refinement.md`。
_Avoid_: 把機會頁當成第二個計算機

**Analysts（分析師；Owner 2026-12-20 採認，#474／#475 待施工授權）** — 機會頁的**使用者可見名稱**，
取代「機會」「機會搜尋」「機會頁」，也取代 2026-12-19 一度採認、隨後取消的「策略雷達／Strategy Radar」。導覽列為
「劇本庫｜分析師｜設定」（垃圾桶入口移到劇本庫頁）；頁首、提示、劇本庫來源標籤與使用者可見的後端訊息都用「分析師」，
句子裡指這一頁時寫「分析師頁」；介面不顯示英文，英文 Analysts 只用在規格、名詞表與工單／PR 標題。已保存的劇本文字不改寫，
新存的寫「來自分析師…」。內部識別**不改**：API 路徑、`#/opportunity` 路由、資料表、`opportunity_search` 設定欄位、模組名稱。
分析師頁的六項設定（兩道共識門檻、掃描股票範圍、自訂 Ticker 清單、策略類型、排序）都只在頁首「掃描設定」面板裡
（單一入口、預設收合）；頁首主要操作只有「掃描設定」「刷新全部」；儲存機制與 API 不變，設定變更不啟動掃描。
規格：`docs/spec/options-scanner/analysts-ux.md`。
_Avoid_: 為了改名而重新命名內部 API、路由或資料表

**掃描設定 vs 排行榜顯示控制**（V3.5 #495，已開票、尚未施工）— **掃描設定**只指真正影響資料更新與分析範圍的項目
（掃描股票範圍與自訂清單、兩道共識門檻、分析師資料更新）；**排行榜顯示控制**指只改變「怎麼看已保存結果」的操作
（依哪一類策略、哪個指標、升冪或降冪排序）。顯示控制不得觸發掃描、行情抓取、分析師資料更新或策略重算，也不寫入掃描設定。
**排序狀態**＝（排序鍵所屬的策略類型，排序指標，方向）。規格：`docs/spec/options-scanner/v3.5-dual-strategy-revision.md`。
_Avoid_: 把排序或策略顯示選擇叫做「掃描設定」；把「切換排序」說成「重新掃描」

**Search Universe（掃描股票範圍）** — 使用者選定的標的集合：預設 **S&P 500 成分股**
（repo 內帶版本日期的清單 `api_app/sp500_constituents.py`，#404），或自訂清單。舊的
「大型股樣本」（`sample-large-cap`）已退役，舊設定一律讀成 S&P 500。
_Avoid_: 股票池、搜尋母體

**Canonical Symbol（標準代號）** — 系統內部存的股票代號寫法：股權類別用點（`BRK.B`、
`BF.B`）。只有呼叫上游時才換成來源的寫法（Yahoo `BRK-B`、Cboe `BRK.B`），規則只在
`option_chaser/symbols.py`。GOOGL 與 GOOG 是兩檔不同的股票。

**Consensus Target（共識目標價）** — 某檔股票目前有效的個別分析師目標價的**平均**。
_Avoid_: 目標價（單獨使用時會和劇本的 target_price 混淆）、中位目標價

**Target Dispersion（目標價分歧度）** — 個別目標價的標準差除以平均。畫面上叫
**分析師分歧率**（#405）。

**Dispersion Percentile（分歧度歷史百分位）** — 今天的分歧度在**該股票自身**歷史分歧度
序列中的位置；越低代表比它自己平常更有共識。
計算採 midrank：`(較低筆數 + 0.5 × 同值筆數) / 歷史筆數`，所以歷史全同值時是 50%。
畫面上叫**歷史共識排名（PR）**（舊稱「分歧度歷史排序」，#465 已改），以 PR 顯示：PR = 100 − 百分位，向下取整（#405）；
API 與 Settings 存的仍是百分位。
_Avoid_: 橫斷面排名（跟別的股票比不是這個詞）

**Consensus Gate（共識門檻）** — 兩道都要通過的篩選：Dispersion Percentile 不高於
使用者設定值，且 Target Dispersion 不高於使用者設定的絕對上限。兩個設定各自獨立。

**無分析師覆蓋（No Coverage，計畫中：#462）** — 上游成功回應、但這檔股票沒有任何分析師資料（Yahoo：沒有
`upgradeDowngradeHistory` 模組、共識欄位皆空）。是「成功取得、沒有資料」，不是失敗：不重試、不冷卻，掃描完成度分母不縮小。
和「資料不足」（有事件但有效券商 < `n_min`）、「上游失敗」、「回應格式異常」、「限流」是五種不同狀態。現況（#462 施工前）仍被當成格式失敗。
_Avoid_: 失敗、格式錯誤（指無覆蓋時）

**正規化券商識別（firm_key，計畫中：#460／#436）** — 由原始券商名稱經確定性規則（大小寫、空白、已確認的改名／別名表）
得出的衍生識別，附別名表版本；原始名稱永遠保留、不改寫。不確定的對應不合併；不使用模糊字串比對。

**雙股別（Dual-class，計畫中：#461）** — 同一家公司在搜尋母體內有兩個股別（GOOG／GOOGL、FOX／FOXA、NWS／NWSA）。
分析師事件可能分散在兩邊；處理規則待 Owner 採認，不同經濟權益或股價基準不同的股別不得直接合併。

**Consensus Scenario（共識劇本）** — 通過 Consensus Gate 的股票，由系統以 Consensus
Target 為目標價產生的 Scenario；形狀與使用者自建的 Scenario 相同，時間語意仍是月級。
_Avoid_: 推薦、預測

**Opportunity（機會）** — 一個 Consensus Scenario 底下的一個 Candidate，放在跨標的
比較表上的一列。它顯示的報酬是目標價成立時的條件情境報酬。
_Avoid_: 期望報酬、勝率、預期獲利

**Analyst Target Record（個別目標價紀錄）** — 一位分析師（或一家機構）對一檔股票、在某
一天發布的**一個**目標價，附來源與抓取時間。只有共識平均／高低／中位數／人數、或只有評級
沒有目標價的資料都**不是**這種紀錄，不得拿來算標準差。
_Avoid_: 共識資料（指的是彙總值，不是個別紀錄）

**Analyst Source（分析師資料來源）** — 回傳 Analyst Target Record（與分割事件、覆蓋程度）
的可注入介面。唯一的真實來源是 `YahooAnalystSource`（Yahoo `upgradeDowngradeHistory`，
US$0、不需金鑰；Owner 以個人自用為優先採用，#389 決策、#397 接線）：部署環境預設啟用，
`OC_ANALYST_SOURCE=off`（或任何非 `yahoo`／`on` 的值）關閉，關閉時照實顯示「尚未設定
分析師資料來源」。`create_app()` 本身預設仍是「未設定」（測試不連外）。
_Avoid_: 爬蟲（它走的是 Yahoo 網頁本身的公開 cookie＋crumb 流程，不繞過任何防護）、
API key（這個來源不需要）

**Split Basis（分割基準）** — 一筆目標價是用哪次分割之後的股數寫的。Yahoo 的事件史在
分割前後混著兩種基準（AAPL 2020：同一天 470 與 121.25），所以每筆紀錄依發布當週實際股價
判斷，寫進 `split_adjusted_through`，再由共識引擎換算；比例小於 2 倍的分割不判斷。
_Avoid_: 「Yahoo 目標價未做分割調整」（只對了一半）

**Fixture Source（固定測試資料來源）** — `FixtureAnalystSource`：讀
`tests/fixtures/analyst_targets_fixture.json`（虛構 ticker AAA…GGG）的 Analyst Source，
只在測試與本機驗證站注入。它的結果一路帶 `is_fixture`，畫面固定標示「測試資料，非真實
市場資料」。
_Avoid_: 範例資料、demo 資料（聽起來像可以上線）

**Consensus Snapshot（共識快照）** — 某檔股票在某個美東交易日由 Analyst Target Record
算出的一筆結果：有效分析師數、Consensus Target、標準差、Target Dispersion、Dispersion
Percentile、覆蓋程度、資料品質狀態（`status`）與原因。全站共用、不屬於任何使用者（不含
owner_id），存在共識快取；**成功**的股票同一交易日不再向來源抓，失敗時保留上一份成功
的快照並標它的日期。Consensus Gate 在**讀取時**才用每位使用者自己的門檻套上去，所以改
門檻不必重抓來源。
_Avoid_: 共識分數、評分

**Analyst Data Update（更新分析師資料）** — 把 Consensus Snapshot 更新到今天的動作：
SU／SA 在機會搜尋頁按鈕觸發（一次一小批、依 `remaining` 自動續跑），每日 cron 也走同一套
核心（LIVE-T3／#398）。失敗的股票同一交易日可以有限次**重試**（預設 3 次、每次先過 15
分鐘冷卻；429 有 `Retry-After` 取它和冷卻較長者，沒有則冷卻 30 分鐘），用完改到下一個
交易日（週末算前一個週五的交易日；不維護假日表）。遇到 429 時**整個來源暫停**同樣長的
時間：這次立刻停、剩下的不抓，暫停期間續跑、cron、重試都不呼叫來源（`rate_limited_until`）。
**每日更新範圍**＝S&P 500 成分股＋SU／SA 的自訂清單，總數有上限（預設 600），超出的部分
列為**超出每日更新範圍**（`out_of_scope`），不算「建立中」。每次續跑（cron 或 SU 手動）都依
**公平輪替**挑下一檔：從沒嘗試過的先、再來是最久沒嘗試的、同一天嘗試的以資料最舊的先，
同一交易日的失敗重試排在所有還沒輪到的後面（V2-02／#403）——只要每天處理量 T > 0，每一檔
都會在 ceil(範圍／T) 個交易日內輪到。每次向來源抓一檔都算一次**上游呼叫**，重試也算，全站
每日有上限（預設 900）；
同一檔同一時間只有一次上游呼叫（**處理中標記**，逾時 120 秒自動失效）。參數都可由
`create_app(consensus_refresh_policy=)` 或 `CONSENSUS_*` 環境變數設定。
_Avoid_: 刷新（那是劇本的 Refresh，跟這個無關）

**排程執行紀錄（cron run record）** — `GET /api/cron/consensus-refresh` 每次**授權成功**
的執行記一筆（今天幾次、處理幾檔、最近一次是哪天）。「排程有沒有在跑」只看這份紀錄，
不從 `vercel.json` 有設定去推論；沒有紀錄時畫面與每日摘要照實寫「排程尚未執行」，也不說
「明天自動更新」（V2-02／#403）。
_Avoid_: 排程正常（沒有紀錄就不能這樣說）

**疑似分割（split_unresolved）** — 同一券商有效期內前後兩筆目標價、套用已知分割後比值仍接近
常見分割比例（2、3、4、5、8、10、15、20 倍）→ 疑似缺分割資訊，整檔不入選、該月歷史點不計。
後一筆**自己寫了前值**（Yahoo `priorPriceTarget`）時，前值→後一筆是券商明確的調整，只看
「前一筆→前值」這段：前值等於前一筆原值，或這段不接近分割比例 → 不算疑似分割（LIVE-T2／
#399：NVDA Bernstein 400→200、prior=400、Lowers）。`Adjusts`（因分割改寫基準）不算交代。
**週線收盤也能排除**：兩筆之間的週線收盤（已調整全部已知分割、只用取樣日當天以前可得的；
最後一根最早算在抓取日）完整覆蓋、沒有任何一週跳動達分割比例的一半（對數），且這段期間
沒有已知分割 → 這次跳動是真的調整，不算疑似分割（AMD 300→600、INTC 45→131）。
_Avoid_: 「目標價砍半就是分割」

**Consensus Detail（個股共識明細）** — Consensus Snapshot 同一次計算的有效集合（每位券商的
原始目標價、發布日、分割換算後的值）與每月序列（每個月底取樣點的人數、平均、標準差、D、
是否合格與原因）。全站共用、不含 owner_id，每個 symbol 只留最新一筆；只給 SU／SA 看。
_Avoid_: 歷史共識表（每日的 point-in-time 紀錄仍是 Consensus Snapshot）

**Opportunity 的最大損失（每股）** — 結果表的「最大損失 / 股」＝候選的
`max_loss_per_contract ÷ 100`，與淨成本同一個每股口徑，也與既有詳細頁 Max Loss 的顯示
值相同；存成劇本後兩邊是同一個數字。（既有桌面詳細頁那一列的標籤寫「每口」但數字是
÷100 後的每股值——已知、未改，交由 Owner 決定。）

**Watchlist（我的關注）** — 機會頁上每位 SU／SA 自己挑的股票清單（每人上限 30 檔，
#411），存在 owner 設定的 `opportunity_watch`。不受共識門檻限制，背景分析每天都算。
**與舊的「選擇權自訂清單」（Search Universe 的自訂清單）是兩個不同功能**，不合併、不互通。
_Avoid_: 自選股、自訂清單（那是 Search Universe 的另一個東西）

**System Picks（系統推薦）** — 機會頁下半部：掃描股票範圍內通過 Consensus Gate 的股票
（#159 設計稿與 #414 定稿的畫面用語）。只用在這個區塊名稱；它是「通過門檻」的事實陳述，
不是投資建議。系統排程每天都算的是預設範圍（S&P 500）＋預設門檻那一組；使用者自己的
範圍或門檻多入選的股票走有每日額度的**待計算**流程。
_Avoid_: 推薦單獨使用、掃描器推薦、預測

**Background Option Analysis（選擇權背景分析）** — 共識排程同一個時段在分析師資料
更新完後，替系統推薦與所有人的我的關注抓報價、跑既有引擎、存下每個策略類型的候選列
（#412，全站共用、每檔一筆）。結果有效期 1 個交易日且平均目標價不變；狀態：已完成、
計算中、待計算、失敗、過期、無合格策略、無法計算。
_Avoid_: 掃描、預先搜尋

**Leaderboard（排行榜）** — 機會頁的呈現：我的關注與系統推薦兩區，每個勾選的策略類型
（Call / Put、Spread、Butterfly）各一張獨立排行榜，每檔只列該類型最佳策略，依「股價達到
平均目標價時的策略報酬」由高到低（#413）。只讀背景分析的結果，不打上游。
V3.5 #495（已開票、尚未施工）將改為每檔同列顯示兩類的最佳報酬，並可依任一類排序；名次仍是單一策略類型內的名次（不混排）。
_Avoid_: 期望值排名、勝率排名

---

## 資料源

**Cboe** — 延遲報價，chain 的主資料源。盤外報價凍結而非歸零。連續失敗 3 次（例如被
Cloudflare 擋、回 403）就冷卻 30 分鐘直接跳過（上游 0 次、不扣全站保護額度），冷卻結束後探測
一次：成功恢復原順序、失敗立刻再冷卻（V3.1-T6／#426）。

**yfinance** — 備援資料源，已移出核心依賴（避免 pandas/numpy 進
serverless bundle），故雲端環境實際上不可用。

**Market Data App** — 歷史合約報價與歷史 surface 的資料源，需要
使用者自備 token。

---

## 名詞紀律（不要用的說法）

- 不要說「成交摩擦」——用 **Bid-Ask Spread**。
- 不要對候選下人工評語（「收斂完全」「中庸帶」之類自創詞）。
- 不要用「目標日期」——時間語意是月級的，只有 **target_month**。
- **Friction 已自 canonical model 退場**（spec #217 決策 D）：收益與
  排名一律從 worst executable entry 起算，execution spread 已內生於
  進場價格，不該二次處理——不額外扣除、不做排名 penalty、不建 score、
  不作為估值輸入，也不為診斷保留一個可能被後續誤用的 canonical
  metric。**不得新增任何 friction 指標。** 既有的 `friction`／
  `friction_amount` 欄位屬 legacy 清理／隔離對象（T04／#220）；在它
  真正退場之前，T01 的數值基準仍然凍結它們的現況值。

**雙股別（Dual-class group，FINAL-B3／#461）** — 同一家公司兩個股別（GOOGL／GOOG、FOXA／FOX、NWSA／NWS）在白名單內**共用分析師事件與共識統計**：
各股別抓取時併入另一股別的事件，同一家券商只算一次；現價、分割、Yahoo 共識人數、選擇權鏈與策略仍是各股別自己的，排行榜仍是兩列。白名單逐組有官方文件依據
（經濟權益相同、只差投票權＋目標價適用性），`api_app/dual_class.py`。白名單以外的股票行為不變。
_Avoid_: 把不同經濟權益的股票合併；「GOOG 沿用 GOOGL 的共識」（是兩邊事件聯集，不是一邊抄另一邊）

**共識版本修剪（Consensus version pruning，FINAL-B5／#463）** — 取代 V3.1「共識版本永久不修剪」：只刪「沒有任何引用（已發布、每個 (symbol, 來源) 最新 3 個、劇本原始推薦、策略結果依據、未完成掃描凍結）、
且早於保留期（30 天）」的版本；預設每日 dry-run、`CONSENSUS_VERSION_PRUNE=delete` 才刪；每次執行記在 `maintenance_runs`。規格 `docs/spec/consensus-version-pruning.md`。

