/**
 * API 客戶端與型別（V1／#48）。
 *
 * 契約＝後端 `store.serialize_result` 的 view dict，樣本存在
 * `contracts/analysis_sample.json`（前後端共用同一份，見
 * `scripts/gen_contract_sample.py`）。型別刻意只宣告目前畫面用得到的
 * 欄位——view dict 很大，逐步加型別比一次抄完整份更不容易腐化。
 *
 * 本層與整個前端都不做金融計算：每個顯示數字都已由引擎算好。
 */
import {
  credential, CREDENTIAL_HEADER, loadedCredential, noteOwnerBound,
  OWNER_BOUND_HEADER, storeCredential, withOwnerBindingLock,
} from "./credentialStore";
import type { Role } from "./superuser";

export interface AnalysisMeta {
  symbol: string;
  spot: number;
  /** 抓取時間（不是行情時間）。 */
  fetched_at: string;
  source: string;
  target_move: number;
  /** V3.1-T2（#423）：上游行情時間，各自獨立、可能是 `null`（舊結果沒有這兩欄）。
   *  `option_quote_time` 為空＝「選擇權報價時間未知」，不得用其他時間頂替。 */
  spot_as_of?: string | null;
  option_quote_time?: string | null;
}

export interface Leg {
  strike: number;
  option_type: string;
  expiry: string;
  /** 買這隻腿要付的價（最差成交假設用 Ask）。 */
  ask: number;
  /** 賣這隻腿收得到的價（最差成交假設用 Bid）。 */
  bid: number;
  iv: number | null;
  /** MVP V3（#105，spec #102 決策 G）：Analysis Report → Execution 區
   *  中性 metadata（低權重、無警示樣式），與 #104 的顯示旗標無關。 */
  volume: number;
  open_interest: number;
  /**
   * T12（#228，Initial V2）：這隻腿的買賣方向——取代「陣列位置＝方向」
   * 的隱性慣例（過去 `legs[0]` 恆是買腿、`legs[1]` 恆是賣腿，前端到處
   * 靠 `const [buy, sell] = candidate.legs` 這樣猜）。三腿以上的候選
   * （Butterfly，T15／#230）陣列位置不再天然對應方向，前端一律讀這個
   * 欄位判斷，不再靠位置。
   */
  side: "buy" | "sell";
  /** 這隻腿的口數。既有兩腿策略恆為 1；Butterfly 中腿為 2（#217 決策 H）。 */
  quantity: number;
}

/**
 * T12（#228，Initial V2）：candidate 的腿位陣列，canonical boundary
 * `1 <= len(legs) <= 4`——型別本身就是這個容量邊界，不是註解裡的一句
 * 提醒。今天實際只會出現 1 或 2 腿（Initial V2 啟用到 3 腿，見 #228）；
 * 4 腿僅為 data-shape 容量，本輪不啟用任何四腿 strategy。
 */
export type CandidateLegs =
  | readonly [Leg]
  | readonly [Leg, Leg]
  | readonly [Leg, Leg, Leg]
  | readonly [Leg, Leg, Leg, Leg];

/**
 * T12（#228，Initial V2）：找出這組腿位陣列裡第一隻符合方向的腿——
 * 取代散在 `expiry.ts`／`scenarios.ts`／`detail.ts`／`AnalysisReport.tsx`
 * 四處各自重複一次的 `.find(leg => leg.side === ...)`（`/code-review`
 * Standards 軸抓到，Rule of Three 已超過）。找不到回 `null`（單腳候選
 * 找賣腿、或未來多買腿候選找「第一個買腿」以外的其他買腿都可能落空），
 * 不是拋錯——沒有這個方向的腿是正常狀態，不是資料錯誤。泛型是因為
 * `Candidate.legs`（`CandidateLegs`，完整 `Leg`）與
 * `RepresentativeCandidate.legs`（`RepresentativeCandidateLeg[]`，
 * 精簡子集）都需要同一個查找邏輯，兩者共通的只有 `side` 這個欄位。
 */
export function findLeg<T extends { side: "buy" | "sell" }>(
  legs: readonly T[], side: "buy" | "sell",
): T | null {
  return legs.find((leg) => leg.side === side) ?? null;
}

/**
 * T16（#232，Initial V2，`/code-review` Standards 軸抓到）：這隻腿的
 * 買賣方向中文字——`detail.ts::candidateTitle()` 與
 * `expiry.ts::legPriceEntries()` 原本各自獨立重複同一句
 * `leg.side === "buy" ? "買" : "賣"`，抽到這裡讓兩處共用同一個字彙來源。
 */
export function legSide(leg: { side: "buy" | "sell" }): string {
  return leg.side === "buy" ? "買" : "賣";
}

/**
 * T16（#232，Initial V2）：口數 > 1 的腿的倍數標示（例如 Butterfly 中腿
 * 賣 2 口 →「2×」），口數 1 時是空字串——與上面 `legSide()` 同一次
 * 重構抽出，供 `candidateTitle()`／`legPriceEntries()` 共用同一套
 * 「怎麼標示口數」規則。
 */
export function legQuantityPrefix(leg: { quantity: number }): string {
  return leg.quantity > 1 ? `${leg.quantity}×` : "";
}

/**
 * 逐腿列出的候選身分字串——「買 118 / 賣 122」／Butterfly 的
 * 「買 106 / 賣 2×109 / 買 112」。詳細頁 `detail.ts::candidateTitle()` 用；
 * 劇本庫清單 V3.5（#483）起不再畫策略與履約價。
 */
export function formatLegs(
  legs: readonly { side: "buy" | "sell"; quantity: number; strike: number }[],
): string {
  return legs
    .map((leg) => `${legSide(leg)} ${legQuantityPrefix(leg)}${leg.strike}`)
    .join(" / ");
}

/** 代表候選（MVP-v2／#77、#78）：劇本清單卡片要的候選完整身分——只到
 *  「顯示要用」這一層，不是完整的 `Candidate`／`Leg`（報價、IV、量能等
 *  欄位留在詳細頁）。T12（#228，Initial V2）起每一腿帶顯式 `side`，
 *  前端讀這個欄位判斷買賣方向，不再靠陣列位置猜（`[0]`/`[1]` 只是
 *  今天兩腿策略剛好等於 buy/sell 的順序，Butterfly 之後不成立）。
 *
 *  `baseline_return` 與卡片列的 `best_return` 必為同一個數字（後端
 *  `store.best_return` 由這個結構導出，口徑恆等）——前端不重算、只顯示。
 */
export interface RepresentativeCandidateLeg {
  strike: number;
  option_type: string;
  side: "buy" | "sell";
  quantity: number;
}

export interface RepresentativeCandidate {
  strategy: string;
  legs: RepresentativeCandidateLeg[];
  expiry: string;
  baseline_return: number;
}

/**
 * 價格×日期報酬矩陣（引擎的 `MatrixView`）。`prices`／`dates` 的第二欄是
 * **引擎給的**錨點標籤，GUI 只讀不算（v4 spec §4.3 的既有原則）。
 *
 * 決策 M（#109）：`prices` 第三欄是 `move_pct`——該價位相對現價（spot）
 * 的變動分數，跟 cell 值同源同時點算出來，GUI 只格式化顯示，不重算。
 */
export interface Matrix {
  prices: [number, string, number][];
  dates: [string, string][];
  cells: number[][];
}

/**
 * T14（#233，Initial V2，研究 #216 定案的「組合一」）：座標軸集合——
 * 同一個 scenario 內，不同候選之間的 (prices, dates) 座標高度重複
 * （150 候選實測僅 10 組相異軸），因此抽到 `AnalysisView.axis_sets`
 * 集中存放一次，候選只留索引引用（`CompactMatrix.axis_index`）。
 */
export type AxisSet = Pick<Matrix, "prices" | "dates">;

/**
 * 候選矩陣在**新** schema（`schema_version >= 7`）下的傳輸形狀——
 * `cells` 攤平成一維陣列並捨入（`option_chaser/store.py::
 * MATRIX_CELL_DECIMALS`），恢復成二維要靠 `axis_sets[axis_index].
 * dates` 的長度切分（`resolveMatrix()`，`./heatmap`）。
 */
export interface CompactMatrix {
  axis_index: number;
  cells: number[];
}

/**
 * 候選矩陣的兩種可能形狀：新分析一律產出 `CompactMatrix`；
 * `schema_version < 7` 時已存的舊 View（T09／#191 既有裁示：舊存的
 * View 不做資料遷移）仍是完整內嵌的 `Matrix`。`resolveMatrix()` 對
 * 兩種形狀都能正確解出同一份完整 `Matrix`——用 `"axis_index" in`
 * 判斷是哪一種，不靠 `schema_version` 分支（呼叫端不必知道版本號）。
 */
export type WireMatrix = CompactMatrix | Matrix;

/** 一個劇本價位與該候選在那個價位上的報酬（口徑同 `baseline_return`）。 */
export interface PricePoint {
  label: "worst" | "target" | "best";
  price: number;
  return: number;
}

/**
 * #115（spec #117 §4）：Crossover 對照——就是這組 Spread 買腿本身。
 * `option_type` 讓前端直接顯示「Long Call」／「Long Put」，不必自己從
 * strategy 反推（後端 `ComparatorView` docstring：三欄直接複製自買腿，
 * 沒有分支邏輯可以讓它們偏離買腿本身）。`matrix` 與該候選自己的
 * `matrix` 同一組 price×date grid、同形狀，#116 的 Crossover Boundary
 * overlay 靠這個保證才能直接逐格比較兩個矩陣。
 */
export interface Comparator {
  option_type: "call" | "put";
  strike: number;
  expiry: string;
  cost: number;
  /** T14（#233，Initial V2）：與該候選自己的 `matrix` 共用同一個
   *  `axis_index`（#116 既有的「同一組 price×date grid」保證，去重
   *  自然成立，不需要另外處理）。 */
  matrix: WireMatrix;
}

/** 引擎的 `ScenarioVector`（7 個固定壓力情境，Mid 口徑）。 */
export interface ScenarioVectorView {
  entries: [string, number][];
  worst_code: string;
  worst_return: number;
}

export interface Candidate {
  candidate_key: string;
  /**
   * T11（#229，Initial V2）：這組候選實際跑的 subtype 代碼（例如
   * "bull-call-spread"）——後端 `store._candidate()` 早就序列化這個
   * 欄位（T12／#228 施工時已確認「不新增一個名字不同、值卻恆等的
   * `subtype` 欄位」），前端直到本票才開始讀它：多 family 並存後，
   * 同一個排名池裡的候選可能來自不同 subtype，每一列需要標示出它
   * 實際是哪一種結構（`detail.strategyLabel()` 格式化成人看得懂的名字）。
   */
  strategy: string;
  baseline_return: number;
  natural_cost: number;
  /** MVP V3（#105）：Mid 口徑進場成本——Analysis Report → Execution
   *  的「Net Mid」，與 `natural_cost`（Net Worst，最差成交口徑）並列
   *  對照。序列化早就存在（`store._candidate` 的 `mid_cost`），本票起
   *  前端才開始讀它。 */
  mid_cost: number;
  /**
   * T15（#230，Initial V2）：Butterfly 到期時連峰值都賺不到（`profit_
   * region` 為 `None`）時後端如實回傳 `null`——不假造一個數字。既有
   * 四策略恆有值。畫面呈現改讀下面的 `breakeven_points`（T16／#232），
   * 這個欄位保留給尚未升級的既有讀取端與型別相容。
   */
  breakeven: number | null;
  /**
   * T12（#228，Initial V2）：損益兩平的**傳輸格式**——0～2 點的陣列，
   * 容量預留給 Butterfly（T15／#230）用。既有四策略恆是單點、值等於
   * 上面的 `breakeven`；Butterfly 到期時完全無法獲利時是空陣列（見
   * `profit_region`）。T16（#232）起前端據此呈現多點 Breakeven 與
   * 獲利區間。
   *
   * CLOSEOUT-004（PR #250 review Finding 1）：Butterfly 有獲利空間時
   * 是**一或兩點**，不再恆為兩點——broken-wing 組合的翼外平台可能本身
   * 就高於進場成本，那一側沒有由虧轉盈的價位，就不該憑空填一個數字
   * 進來（修正前填該側履約價，是一個不存在的損益兩平點）。
   */
  breakeven_points: number[];
  /**
   * T15（#230，Initial V2）：獲利區間——標的落在這個範圍內、到期時為
   * 正報酬。只有 Butterfly 會非 null；既有四策略恆為 `null`（它們的
   * payoff 對照組是單調的，「獲利區間」這個概念本身不成立，不是
   * 缺了一個數字）。
   *
   * CLOSEOUT-004（Finding 1）：兩個邊界**各自可為 `null`**＝那一側
   * 沒有界，往那個方向走多遠到期時都還是獲利（broken-wing 翼外平台
   * 高於進場成本）。呈現層必須據此改口，不得說「區間外無法獲利」。
   */
  profit_region: [number | null, number | null] | null;
  /** 距這組候選自己的到期日還有幾天（V8／#56，spec R1 §4.2 B「剩餘
   *  天數」——早就序列化了，純文字報告沒印）。 */
  days_to_expiry: number;
  /** Long Call 無上限＝null；其餘策略是每股金額。 */
  max_profit: number | null;
  max_loss_per_contract: number;
  net_delta: number;
  effective_leverage: number;
  /** 佔成本比率（Mid 口徑）——不是原始美元 Greeks，見 R1 §4.2 注意事項。 */
  theta_day_rate: number;
  /**
   * MVP V3（#112，spec #102 決策 H）：這組候選估值實際用到的利率與
   * 年期——後端 `leg_rate(p, expiry)` 查表結果，與 `rate_by_expiry`
   * 建表同一條年期公式，前端只格式化、不查表、不換算。
   */
  rate_used: number;
  rate_tenor_years: number;
  vega_per_pt: number;
  scenario_vector: ScenarioVectorView;
  completion_curve: [number, number][];
  completion_threshold: number | null;
  retention: number;
  /**
   * V8（#56，spec R1 §4.2 A2）：買價指引天花板——純文字報告早就在印，
   * 這裡補上序列化。單腿的 L1（＝保守底線）依票上 A2 表範圍不補。
   */
  l2: number;
  l3: number;
  /** 評語「代價」——「優點」pros 依 R1 §4.2 C 裁示不補序列化。 */
  cons: string[];
  /** 買 Ask 超過哪些天花板的警示句（`valuation.guidance_judgments`）。 */
  guidance_warnings: string[];
  /** Long Call 追平價格 S*。同履約價 Call 報價缺失時為 null＝無法計算。 */
  catchup_price: number | null;
  /**
   * V7（#55）劇本區間三價位對照，由最差到最好排序。目標價恆在其中；
   * 兩端只在使用者設定時才出現，所以長度是 1～3。
   * 選填是因為 V7 之前落盤的結果沒有這個欄位。
   */
  price_ladder?: PricePoint[];
  /**
   * MVP V3（#104，spec #102 決策 F）：⚠ 徽章與候選池文案唯一該接的
   * 顯示旗標——僅 Bid/Ask 過寬（`is_spread_wide`）。零成交量都不再
   * 觸發顯示。舊的複合旗標 `quote_warning`（選取閘門用，含 zero_vol／
   * wide_spread 兩項，T04／#220 起 friction 已自 canonical model 退場）
   * 不對外序列化，此契約裡不會出現這個鍵。
   */
  wide_spread_warning: boolean;
  /**
   * FB5-03（#64）：無套利一致性違反——同到期日、同類型的相鄰履約價
   * 報價不單調，疑似陳舊報價。獨立於 `wide_spread_warning`：成因與
   * 嚴重性都不同（配對關係違反，不是單一數值超標），不合併成同一個
   * 布林值。
   */
  monotonicity_warning: boolean;
  legs: CandidateLegs;
  /** T14（#233，Initial V2）：座標軸去重＋格值攤平捨入後的傳輸形狀
   *  ——用 `resolveMatrix(view, candidate.matrix)`（`./heatmap`）解回
   *  完整 `Matrix` 才能餵給 `<Heatmap>`，不要直接把這個欄位當
   *  `Matrix` 用。 */
  matrix: WireMatrix;
  /**
   * #115（spec #117 §4）：Crossover 對照——只有 Spread 候選有值；單腿
   * 恆為 `null`（沒有「跟自己比較」的概念）。Spread 候選理論上也可能
   * 是 `null`（買腿報價缺失，結構上不該發生的防禦性 case）——#116 的
   * overlay 必須誠實處理這個缺席狀態，不能假造一條線。
   */
  comparator: Comparator | null;
}

/**
 * T09（#191）：同一個 `Candidate` 過去在 `candidates`／`expiry_best`／
 * `expiry_top10`／`expiry_groups[].rows[]` 四個容器裡各自完整重複一份，
 * 現在集中存在這裡（頂層，鍵＝`candidate_key`，跨策略共用一份——
 * `candidate_key` 本身已含策略前綴，天生不衝突），四個容器改存 key
 * 字串。`CandidateMap`（不叫 `CandidatePool`——那個名字已經是
 * `./CandidatePool` 這個既有元件在用，避免同名混淆）。
 */
export type CandidateMap = Record<string, Candidate>;

export interface ExpiryTop10 {
  expiry: string;
  candidate_keys: string[];
}

/** 一道品質過濾關卡砍掉的筆數（引擎的 `FilterReport.stages`）。 */
export interface FilterStage {
  label: string;
  removed: number;
  /**
   * FB5-04（#65，spec #61）：這一關屬於三分類的哪一類——"A"＝資料健全性、
   * "B"＝數學前提，兩者都是硬門檻（會排除候選）。C 類（品質標示）從不
   * 出現在這裡，見 `QualityFlag`。
   */
  filter_class: string;
  /**
   * T05（#226，Initial V2，`/code-review` Spec 軸回饋）：這一關剔除掉的
   * 候選身份範例（合約代碼，或配對的兩腿合約代碼組合）——只是前幾筆
   * 範例，不是完整清單，供診斷指認「是哪一組」。
   */
  removed_examples: string[];
}

/**
 * FB5-04（#65，spec #61）：C 類品質標示在整個合格池裡的計數（引擎的
 * `filters.quality_flag_counts()`）——跟 `FilterStage` 的差別是「排除」
 * 跟「標示」：這裡的候選一個都沒被刪掉，只是被記下「這筆不夠好看」。
 */
export interface QualityFlag {
  label: string;
  count: number;
}

/**
 * 合約層級的抓到／通過筆數（引擎的 `FilterReport`）。
 *
 * 這是唯一能拿來當「合約數」的來源。`n_qualified` 在 spread 路徑是
 * **配對數**（引擎 `_spread_result` 取 `pair_report.passed`），兩者
 * 意義不同，不可互推。
 */
export interface FilterReportCounts {
  total: number;
  passed: number;
}

export interface PairReport {
  total_pairs: number;
  removed_sanity: number;
  /**
   * T05（#226，Initial V2）：B 層（導出層數學安全網）在配對這個單位上
   * 的淘汰數，獨立於 `removed_sanity`（A 層／per-subtype 結構合法性）。
   * `CandidatePool` 與 `removed_sanity` 並排呈現；正常報價下恆為 0。
   */
  b_layer_removed: number;
  /**
   * T05（`/code-review` Spec 軸回饋）：B 層剔除掉的配對身份範例（買腿／
   * 賣腿合約代碼組成），只是前幾筆範例，供診斷指認「是哪兩腿」。
   */
  b_layer_removed_examples: string[];
  passed: number;
}

export interface StrategyResult {
  strategy: string;
  status: string;
  message: string;
  /** spread 路徑是**配對數**、單腳路徑才是合約數——顯示合約數請用
   *  `filter_report`。 */
  n_qualified: number;
  filter_report: FilterReportCounts | null;
  filter_stages: FilterStage[];
  quality_flags: QualityFlag[];
  pair_report: PairReport | null;
  /** [到期日, 該期通過配對的有效候選組數]，引擎的 `expiry_counts`。 */
  expiry_counts: [string, number][];
  expiry_top10?: ExpiryTop10[];
  /** 新版型「⑦ 免責聲明」——獨立、不折疊的擴充版本（R1 §4.4.4）。
   *  T04（#188）：`methodology_text`／`report_text` 前端零引用，已從
   *  View payload 移除，型別同步拿掉。 */
  disclaimer_text: string;
}

/** 這次分析用的劇本參數（引擎回填的那一份，非前端送出的原樣）。 */
export interface AnalysisParams {
  target_price: number;
  target_month: string;
  strategy: string;
  /**
   * 劇本區間兩端，建立劇本時選填（顯示文字為「最高／最低」，欄位名沿用
   * 既有契約）。`null` ＝ 使用者沒填。它們決定 Heatmap 的價格軸上下限，
   * 詳細頁摘要卡也直接顯示——沒有它們，圖上的 `<最高>`／`<最低>` 錨點
   * 使用者對不上是哪來的數字。
   */
  best_price: number | null;
  worst_price: number | null;
  /**
   * V8（#56，spec R1 §4.2 A）：新版型「⑥ 方法與假設」要的模型參數——
   * 利率、IV 情境、Delta 分級門檻、要求報酬上限。原本只活在
   * `report_text` 的 `[模型假設]` 區塊，早就在契約裡（`AnalysisParams`
   * 全欄位序列化），只是舊 TS 型別沒宣告。
   */
  rate: number;
  rate_note: string;
  /**
   * RC1（#87）：結構化三態訊號，獨立於 `rate_by_expiry` 是否非空——
   * 後者在曲線成功但鏈上零合約時仍會是空陣列，不能拿來判斷是否為
   * fallback。`rate_curve_used` 為 `false` 時 `rate` 才是真正被用在
   * 估值上的常數；為 `true` 時 `rate_curve_date` 是曲線資料日，
   * `rate_curve_stale` 標示是否為陳舊備援窗沿用的舊曲線。
   */
  rate_curve_used: boolean;
  rate_curve_date: string | null;
  rate_curve_stale: boolean;
  /** 使用者透過 CLI `--rate` 明示指定的利率——目前 MVP 網頁路徑不可達
   *  （只有 CLI 會設起），但欄位本來就在契約裡，型別跟著宣告，
   *  `RateRow` 才能跟後端 `report.py::_rate_line` 同一套三態判斷，不
   *  會在明示利率也顯示成 FALLBACK。 */
  rate_explicit: boolean;
  /**
   * #123（spec #117 §2）：股利殖利率 q 的三態揭露——形狀逐一對應
   * `rate_curve_used`／`rate_curve_date`／`rate_curve_stale`／
   * `rate_note`，`QRow` 與 `RateRow` 同一套判斷方式。`q_by_symbol`
   * 為 `null` 時（q 管線未接、或 fetch 失敗且無可用快取）走今天的
   * 完整行為，`q_source`／`q_as_of` 同為 `null`；有值時 `q_source`
   * 是實際取得資料的 vendor（"yahoo"／"fmp"／"nasdaq"），`q_stale`
   * 獨立於 `q_by_symbol is null`——陳舊備援窗內仍可能算出一個值。
   */
  q_by_symbol: number | null;
  q_source: string | null;
  q_as_of: string | null;
  q_stale: boolean;
  q_note: string;
  iv_shifts: number[];
  delta_bands: [number, number];
  min_return: number;
}

export interface AnalysisView {
  meta: AnalysisMeta;
  params: AnalysisParams;
  baseline_expiry: string | null;
  results: StrategyResult[];
  /** T09（#191）：完整候選內容的單一來源，見 `CandidateMap` 說明。
   *  可選——舊存的 View（schema_version < 3）沒有這個欄位，`resolveCandidate()`
   *  對此誠實回傳 `null`，不假造內容。 */
  candidate_pool?: CandidateMap;
  /**
   * T08（#225，Initial V2）：每個 Strategy Family 的可選／不可選
   * verdict（鍵是 family 代碼），涵蓋全部三個 family，不只這個劇本
   * 目前選中的那些。方向是分析當下由 target_price 相對 spot 推導的
   * 衍生值，不落盤。前端**只渲染**這個 verdict，永不自行計算
   * eligibility（CONTEXT.md「Eligibility」一節）。可選——舊存的 View
   * （schema_version < 6）沒有這個欄位。
   */
  family_eligibility?: Record<string, FamilyEligibility>;
  /**
   * OPTION-CHASER-CLOSEOUT-001（Scenario Detail 補劇本摘要）：這次
   * 分析當下由 `target_price` 相對 `spot` 推導的衍生方向
   * （`"bullish"`／`"bearish"`／`"flat"`），與 `family_eligibility`
   * 用同一個判準算出來的同一個值——前端不重算，只顯示
   * （`./detail::directionLabel()`）。可選——舊存的 View
   * （schema_version < 9）沒有這個欄位。
   */
  direction?: string;
  /**
   * T14（#233，Initial V2）：座標軸去重後的集中儲存區——候選的
   * `matrix.axis_index`／`comparator.matrix.axis_index` 都是這個陣列
   * 的索引。可選——舊存的 View（schema_version < 7）沒有這個欄位，
   * 此時候選的 `matrix` 本身就是完整 `Matrix`（`WireMatrix` 的另一種
   * 形狀），`resolveMatrix()` 用 `"axis_index" in` 判斷、不依賴這個
   * 欄位是否存在。
   */
  axis_sets?: AxisSet[];
}

/**
 * T08（#225，Initial V2）：Family 的可選／不可選 verdict——`reason`
 * 只在 `eligible === false` 時有值，直接顯示給使用者看，不必前端
 * 自己編字。
 */
export interface FamilyEligibility {
  family: string;
  eligible: boolean;
  reason: string | null;
}

/** V3.5（#483）：劇本列上某一類策略的最佳達標報酬與狀態。 */
export interface FamilyReturn {
  state: "ok" | "not_selected" | "not_calculated" | "no_qualifying";
  return: number | null;
  strategy: string | null;
}

/**
 * 依 key 查出候選的完整內容（T09／#191，取代過去容器裡的內嵌字典）。
 * 舊 schema（沒有 `candidate_pool`，或 key 不在裡面）一律回傳 `null`——
 * 舊存的 View 這幾個位置本就已經不會再產生（下一次刷新就是新 schema），
 * 不值得為了過渡期另外撐一套內嵌解析邏輯。
 */
export function resolveCandidate(
  view: AnalysisView, key: string | undefined,
): Candidate | null {
  if (key === undefined) return null;
  return view.candidate_pool?.[key] ?? null;
}

/**
 * 失敗發生在哪一個環節（後端 `_fail` 的 `stage`，V4／#52）。
 * `null` ＝ 後端沒說（例如 422 之類的驗證錯誤），畫面退回通用說法。
 * `"rate_limited"`（SCALE-05／#260）：Cboe 目前處於 provider-global
 * 限流封鎖窗，見下方 `RateLimitInfo`——這個 stage 恆帶著 additive
 * metadata，重試有沒有意義完全取決於倒數是否歸零，不是「稍後可以
 * 重試」這種模糊說法。
 * `"vendor_budget_exhausted"`（PB-06／#299）：與 `rate_limited` 刻意
 * 不同——那是 vendor 真的回我們限流，這是我們自己決定今天打夠了。
 * 不帶 `RateLimitInfo`（那個結構化事實是 Cboe backoff 專屬的，這裡
 * 沒有對應的倒數時間點可揭露）。
 * `"usage_limited"`（SECURITY-FIX-02）：這個瀏覽器／網路來源短時間內
 * 查詢次數超過上限（per-owner quota／source burst），稍後自然恢復。
 *
 * LIVE-T3（#398）「更新分析師資料」的重試：`"consensus_daily_cap"`＝今日
 * 分析師資料的上游呼叫已達每日上限；`"consensus_not_retryable"`＝這一檔
 * 現在不能重試（今天已成功、冷卻中、重試用完或別人正在處理）。
 */
export type FailureStage =
  | "fetch" | "analyze" | "params" | "archived" | "rate_limited"
  | "vendor_budget_exhausted" | "usage_limited"
  | "consensus_daily_cap" | "consensus_not_retryable"
  | "strategies_disabled" | "daily_cpu_budget" | "autofill_cooldown"
  | "quote_insufficient" | "timed_out" | "recommendation_changed" | "superseded" | null;

const STAGES = ["fetch", "analyze", "params", "archived", "rate_limited",
                "vendor_budget_exhausted", "usage_limited",
                "consensus_daily_cap", "consensus_not_retryable",
                "strategies_disabled", "daily_cpu_budget",
                "autofill_cooldown", "quote_insufficient", "timed_out",
                "recommendation_changed", "superseded"] as const;

/**
 * SCALE-05（#260）：`stage === "rate_limited"` 時，後端額外揭露的
 * 結構化事實——AC-2 明文要求 UI 不得解析 `message` 字串才知道
 * `blocked_until`／剩餘時間，因此這裡的每個欄位都是獨立、可直接讀取
 * 的資料，不是塞進一句話裡的文字。欄位名沿用後端 `chain_backoff.
 * status()` 的 wire 形狀（snake_case），與本檔案其餘契約型別一致。
 */
export interface RateLimitInfo {
  /** 封鎖窗結束的絕對時間（ISO 8601）——前端倒數的唯一依據，見
   *  `useCountdownSeconds()`；不是拿伺服器當下算出的秒數往下數。 */
  blocked_until: string;
  /** 上游最近一次給的原始 `Retry-After`，`null` ＝ 沒給或解析不出來
   *  （這次改用保守預設退避時間）。 */
  retry_after_seconds: number | null;
  /** 伺服器在**這次回應當下**算出的剩餘秒數——只用來當第一次畫面
   *  渲染前的參考值，不是持續倒數的來源（那是 `blocked_until`）。 */
  remaining_seconds: number;
  /** 最近一次成功抓取的時間，`null` ＝ 目前這輪還沒有過。 */
  last_success_at: string | null;
  /** 連續失敗次數是否已達「持續性事故」門檻（後端 `chain_backoff.
   *  is_sustained_incident()` 唯一判準）——UI 據此換一套文案，
   *  不得自己重新設一個門檻猜測。 */
  incident: boolean;
}

function parseRateLimitInfo(body: {
  blocked_until?: unknown;
  retry_after_seconds?: unknown;
  remaining_seconds?: unknown;
  last_success_at?: unknown;
  incident?: unknown;
}): RateLimitInfo | null {
  if (typeof body.blocked_until !== "string") return null;
  return {
    blocked_until: body.blocked_until,
    retry_after_seconds:
      typeof body.retry_after_seconds === "number"
        ? body.retry_after_seconds
        : null,
    remaining_seconds:
      typeof body.remaining_seconds === "number" ? body.remaining_seconds : 0,
    last_success_at:
      typeof body.last_success_at === "string" ? body.last_success_at : null,
    incident: body.incident === true,
  };
}

export class ApiError extends Error {
  readonly stage: FailureStage;
  /** 這次失敗的 request 對得回 Vercel runtime logs 的哪一次
   *  （DG-02／#145）。請求整個失敗、連回應都沒有時仍是 `null`——那種
   *  情況下伺服器端從未產生過 correlation id 可言。 */
  readonly correlationId: string | null;
  /** SCALE-05（#260）：只在 `stage === "rate_limited"` 有值。 */
  readonly rateLimit: RateLimitInfo | null;

  constructor(message: string, stage: FailureStage = null,
             correlationId: string | null = null,
             rateLimit: RateLimitInfo | null = null) {
    super(message);
    this.stage = stage;
    this.correlationId = correlationId;
    this.rateLimit = rateLimit;
  }
}

/** 一個劇本這次刷新失敗的原因（分層＋給人看的訊息）。 */
export interface RefreshFailure {
  stage: FailureStage;
  message: string;
  /** SCALE-05（#260）：只在 `stage === "rate_limited"` 有值。選填
   *  （而非必填的 `RateLimitInfo | null`）是刻意的——既有大量測試
   *  fixture 直接手寫 `{stage, message}` 物件字面量，要求它們逐一補
   *  一個與該測試場景無關的 `rateLimit: null` 只會製造無意義的 diff
   *  噪音；`undefined` 與 `null` 在所有讀取端（`?.`／`??`）視為同義。 */
  rateLimit?: RateLimitInfo | null;
}

/**
 * 任何丟出來的東西都收斂成可顯示的失敗。網路本身斷掉時 `fetch` 丟的是
 * TypeError，不帶分層——那也要有話講，不能讓卡片空著。
 */
export function toFailure(e: unknown): RefreshFailure {
  if (e instanceof ApiError) {
    return { stage: e.stage, message: e.message, rateLimit: e.rateLimit };
  }
  return {
    stage: null, message: e instanceof Error ? e.message : String(e),
    rateLimit: null,
  };
}

/**
 * 把一筆批次刷新結果（`refresh-run` 回應裡 `results[]` 的失敗項）轉成
 * `RefreshFailure`——與 `toFailure()`（單一劇本刷新的 `ApiError` 路徑）
 * 共用同一種 `rateLimit` 附加資訊形狀與解析邏輯，兩條路徑不各自維護
 * 一份（SCALE-05／#260，AC-6 延伸到前端：後端已經統一過一次分類判準，
 * 前端這裡是同一份判準的唯一消費／再現形狀，不是第二次判斷）。
 */
export function refreshFailureFromBatchResult(r: {
  stage: unknown;
  message: string;
  blocked_until?: unknown;
  retry_after_seconds?: unknown;
  remaining_seconds?: unknown;
  last_success_at?: unknown;
  incident?: unknown;
}): RefreshFailure {
  const stage = stageOf(r.stage);
  return {
    stage, message: r.message,
    rateLimit: stage === "rate_limited" ? parseRateLimitInfo(r) : null,
  };
}

/**
 * 一個劇本在清單上的樣子。`latest_analyzed_at` 與 `best_return` 由清單
 * 端點一起帶回（後端 V3／#51），前端不必為每張卡再打一次 detail。
 * 兩者為 null ＝ 這個劇本還沒跑過分析，卡片顯示「—」。
 */
export type AnalysisState = "current" | "stale_params" | "missing";

/** 舊參數結果（只在明確標示「舊參數結果」的區塊才顯示）。 */
export interface PreviousResult {
  best_return: number | null;
  representative_candidate: unknown;
  inputs: {
    target_price: number | null;
    target_month: string | null;
    best_price: number | null;
    worst_price: number | null;
    families: string[] | null;
  } | null;
}

export interface ScenarioSummary {
  id: string;
  symbol: string;
  /**
   * V3.1-T1（#421）：這個劇本的策略在目前全域政策下的狀態。`all_disabled`
   * ＝存的策略全被停用：只保留歷史結果、不再重新計算。後端沒帶時視為沒有
   * 被停用（舊版回應）。
   */
  strategy_policy?: {
    active: string[];
    disabled: string[];
    all_disabled: boolean;
  };
  /**
   * V3.1-T0（#430）：這份列的結果相對目前設定的狀態。`stale_params`＝結果是用
   * 舊參數算的（例如編輯了目標價）：headline 欄位（`best_return`／
   * `representative_candidate`）已被後端清成 `null`，舊結果只放在
   * `previous_result`；畫面要標「參數已修改，待重新分析」，使用者按單筆
   * 「刷新」才重算。`missing`＝沒有任何結果。後端沒帶時視為 `current`。
   */
  analysis_state?: AnalysisState;
  previous_result?: PreviousResult | null;
  target_price: number;
  target_month: string;
  /**
   * 劇本區間兩端，建立劇本時選填（QA 修正後顯示文字為「最高／最低」，
   * 欄位名沿用既有契約）。`null` ＝ 使用者沒填。
   */
  best_price: number | null;
  worst_price: number | null;
  /**
   * 最近一次分析當下的標的現價（QA 修正）。劇本庫卡片要有它，目標價與
   * 最高／最低才有比較基準。`null` ＝ 這個劇本還沒成功分析過。
   */
  spot: number | null;
  created_at: string;
  archived_at: string | null;
  latest_analyzed_at: string | null;
  best_return: number | null;
  /** 目標月的到期錨點（該月第三個星期五）與距今天數，皆由後端算好。
   *  負數＝已過期，不夾成 0。 */
  target_anchor: string;
  days_to_anchor: number;
  /**
   * 目標年月最後一天是否已過完（#68，後端 `timeframe.month_is_over`）。
   * 與 `days_to_anchor < 0` 是不同的判準——後者以日曆錨點（第三個星期五）
   * 為準，會提早轉負。這個欄位才是後端用來擋批次刷新的那個判準，前端
   * 據此在排入刷新佇列前先篩掉，畫面上也用它顯示「已過期，不再刷新」。
   */
  expired: boolean;
  /**
   * 產生 `best_return` 的那組候選完整身分（MVP-v2／#77、#78）：策略、
   * 各腿履約價、實際到期日——沒有它，卡片上的報酬率無法被判讀出自
   * 哪一個 option combination。`null` ＝ 尚未分析、或該期零合格候選，
   * 與 `best_return === null` 同步（後端同一次走訪算出來，不會只有
   * 一邊是 null）。
   */
  representative_candidate: RepresentativeCandidate | null;
  /**
   * T10（#227，Initial V2）：使用者勾選的 Strategy Family 代碼（不是
   * 具體 subtype 字串）。編輯表單用它預填目前的勾選狀態——之前這個
   * 欄位雖然一直存在於後端回應裡，但前端從未宣告過型別（`_MVP_
   * STRATEGIES` 過去恆為同一個值，沒有畫面需要知道它）。
   */
  strategies: string[];
  /**
   * T10（#227，Initial V2）：最近一次分析當下算出的 family 可選／
   * 不可選 verdict（鍵是 family 代碼），涵蓋全部三個 family。編輯
   * 表單讀這裡顯示「這個 family 現在為什麼不可選」，不必打 detail
   * 端點。`null` ＝ 這個劇本還沒成功分析過，沒有可顯示的 verdict
   * （不是假造一份「全部可選」）。
   */
  family_eligibility: Record<string, FamilyEligibility> | null;
  /** V3.5（#483）：每個啟用的策略類型各自的最佳達標報酬與狀態（加性；沒有這個欄位＝舊後端）。取自已存的每類最佳
   *  策略，不重算；`not_selected`／`not_calculated`／`no_qualifying` 時 `return` 是 `null`，不填 0。 */
  family_returns?: Record<string, FamilyReturn>;
  /**
   * V3.1-T12（#433）：從機會存成時保存的原始推薦（唯讀、永久保存；重新分析或修改劇本都不覆蓋）。
   * `null`＝一般建立的劇本。後端沒帶時視為 `null`（舊版回應）。
   */
  origin?: ScenarioOrigin | null;
  /** 劇本條件（目標價／目標月份／策略）已不同於原始推薦當時的條件。 */
  origin_modified?: boolean;
}

/** V3.1-T12（#433）：機會原始推薦。所有數字都是保存當時機會結果的原值（後端複製，前端只顯示）。 */
export interface ScenarioOrigin {
  source: "opportunity";
  scope: "baseline";
  /** 「來自機會的基準到期日分析」。 */
  scope_label: string;
  saved_at: string;
  recommendation: Omit<OpportunityRow, "scenario">;
  scenario: { target_price: number; target_month: string; strategies: string[] };
  consensus_snapshot_id: string | null;
  selection_rule: string | null;
  expiry_selection: {
    target_month: string; anchor: string; expiry: string | null; gap_days: number | null;
  } | null;
  chain_source: string | null;
  times: Partial<DataTimes>;
  /** 機會只存精簡結果；缺少的完整分析照實標「尚未產生」。 */
  missing: { full_analysis: string };
}

/** V3.1-T12（#433）：排行榜「存成劇本」只指名哪一列。 */
export interface SaveOpportunityRequest {
  symbol: string;
  family: string;
  candidate_key: string;
  /** V3.3-B（#448）：使用者看到的那一份結果的版本識別；後端發現已不是現在發布的那一份就回 409。 */
  computed_at?: string | null;
  consensus_snapshot_id?: string | null;
}

/**
 * 詳細頁要的東西：清單列的所有欄位，外加最新一次的完整分析結果。
 * `latest_result` 為 null ＝ 還沒跑過分析，詳細頁據此說「尚未分析」，
 * 而不是畫一張空圖。
 */
export interface ScenarioDetail extends ScenarioSummary {
  latest_result: AnalysisView | null;
}

export interface CreateScenarioRequest {
  symbol: string;
  target_price: number;
  target_month: string;
  /**
   * T10（#227，Initial V2）：使用者勾選的 Strategy Family 代碼——
   * 必填、無預設值（AC「必填留白」），至少要有一個才能送出。
   * `editScenario()` 沿用同一個型別，編輯表單永遠送出目前完整的
   * 勾選集合，不是差異。
   */
  strategies: string[];
  /** V7（#55）劇本區間兩端，選填——沒設定就不送這兩個鍵。 */
  best_price?: number;
  worst_price?: number;
}

function stageOf(value: unknown): FailureStage {
  return STAGES.includes(value as (typeof STAGES)[number])
    ? (value as FailureStage)
    : null;
}

/**
 * 一趟請求最多等多久。刷新是逐一排隊跑的：沒有上限的話，一個永遠不回來
 * 的請求（行動網路切換、連線被中途丟掉）會讓整條佇列卡死——按鈕一直
 * disabled、後面的劇本永遠輪不到，而且畫面上什麼都不會說。
 *
 * 90 秒的理由：使用者等待回應的路徑（刷新、搜尋、SU 更新）在 server 端
 * 自己限時 45 秒（`REFRESH_RUN_BUDGET`），留一點餘裕給網路來回；比它短的
 * 話會把還在正常跑的分析誤判成逾時。函式上限雖然在 V3-01（#410）提高到
 * 300 秒，那是給排程用的，使用者路徑沒有變長。
 */
const REQUEST_TIMEOUT_MS = 90_000;

/**
 * T03（#187）：合併兩個 `AbortSignal`——任一個先觸發都算數。手寫而非
 * 用 `AbortSignal.any`（2023 年才進主流瀏覽器，jsdom 測試環境與部分
 * 舊版行動瀏覽器都還沒有），這個小函式在所有支援 `AbortController`
 * 的環境都能跑。已經 aborted 的來源直接同步觸發，不必等事件。
 */
function combineSignals(a: AbortSignal, b: AbortSignal): AbortSignal {
  const controller = new AbortController();
  const abort = (signal: AbortSignal) => controller.abort(signal.reason);
  if (a.aborted) return a;
  if (b.aborted) return b;
  a.addEventListener("abort", () => abort(a), { once: true });
  b.addEventListener("abort", () => abort(b), { once: true });
  return controller.signal;
}

/**
 * `mayCreateUser`：這個請求可能在伺服器端建立 user——第一次持久化資料
 * （建立劇本、存設定、存 credential）或輸入 SU／SA 密碼，對應後端
 * `_persistent_owner()`。還沒綁定前這些請求跨分頁排隊（見
 * `credentialStore.ts` 的 `withOwnerBindingLock`）；其他請求不必等。
 */
interface ApiInit extends RequestInit {
  mayCreateUser?: boolean;
}

/** 補上本機憑證 header。呼叫端一律傳物件字面量的 headers；萬一是
 * `Headers` 物件也照樣補上。 */
function withCredential(init: RequestInit, token: string): RequestInit {
  const headers = init.headers;
  if (headers instanceof Headers) {
    const copy = new Headers(headers);
    copy.set(CREDENTIAL_HEADER, token);
    return { ...init, headers: copy };
  }
  return {
    ...init,
    headers: { ...(headers as Record<string, string> | undefined),
               [CREDENTIAL_HEADER]: token },
  };
}

/** 全站唯一的 fetch 出口。OPTION-CHASER-UNIFIED-IDENTITY-001：每個請求都
 * 帶上本機那份憑證，回應若交回正確的憑證就先存好再往下走——HttpOnly
 * cookie 與本機副本因此每次往返都收斂成同一顆（見 `credentialStore.ts`）。 */
async function send(url: string, init: RequestInit): Promise<Response> {
  // 只有這個分頁的第一個請求要等本機儲存讀完；之後同步取用。
  const known = loadedCredential();
  const token = known !== undefined ? known : await credential();
  let resp: Response;
  try {
    // `init.signal`（呼叫端要求可被中途取消）與既有的逾時 signal
    // 合併——任一個先觸發都算數，兩者不互相取代。
    const timeoutSignal = AbortSignal.timeout(REQUEST_TIMEOUT_MS);
    resp = await fetch(url, {
      ...(token ? withCredential(init, token) : init),
      signal: init.signal
        ? combineSignals(init.signal, timeoutSignal)
        : timeoutSignal,
    });
  } catch (e) {
    // 逾時／連線斷掉：說「等不到回應」，而不是把 DOMException 的英文
    // 原文丟到手機畫面上。分層是 null——我們並不知道伺服器跑到哪一段。
    if (e instanceof DOMException && e.name === "TimeoutError") {
      throw new ApiError("伺服器逾時沒有回應，請重試");
    }
    throw new ApiError(
      `連不到伺服器：${e instanceof Error ? e.message : String(e)}`);
  }
  // `?.`：既有測試常用省略 headers 的假 Response——那種回應不帶任何身分
  // 訊號，綁定狀態維持原樣；真的 Response 一定有 headers。
  const echoed = resp.headers?.get(CREDENTIAL_HEADER);
  // TOKEN-REPLAY-FIX-001：`unknown` 回應交回的是一顆**未綁定**的換發憑證。這個
  // 請求在路上的時候，另一個分頁可能已經換發並綁定了別顆（分頁快取被 storage
  // 事件重置、或本機副本已不是送出時那顆）——遲到的未綁定憑證不得把它蓋掉，
  // 否則剛綁好的 owner 兩腿都被換走、變成孤兒。已綁定（bound）的 echo 是伺服器
  // 解析到的身分，永遠可信。
  const stillMine = loadedCredential() === token;
  if (echoed && (resp.headers?.get("X-OC-Owner-Identity") !== "unknown" || stillMine)) {
    await storeCredential(echoed);
  }
  if (resp.headers) noteOwnerBound(resp.headers.get(OWNER_BOUND_HEADER) === "1");
  return resp;
}

/** 伺服器說「這個瀏覽器先前的身分已失效」（TOKEN-REPLAY-FIX-001）：帶著已作廢的
 *  憑證建立 user 會被 409 拒絕，回應同時交回一顆全新、還沒綁定的憑證
 *  （`send()` 已存好、分頁快取已重置）。只重送一次，而且重新進 Web Locks
 *  排隊——多個分頁同時拿著同一顆作廢憑證時，後到的重送會看見先到那顆已
 *  綁定的 cookie，不會各建一個 owner。 */
const IDENTITY_STATE_HEADER = "X-OC-Owner-Identity";
function isRevokedCredentialRefusal(resp: Response): boolean {
  return resp.status === 409 && resp.headers?.get(IDENTITY_STATE_HEADER) === "unknown";
}

/**
 * OS-02（#391）：FastAPI 422 的物件陣列裡，後端自己寫的 `ValueError`
 * 訊息（pydantic 會加上 `"Value error, "` 前綴）是給人看的中文句子——
 * 取第一則顯示。pydantic 內建的英文型別錯誤不在此列，仍退回通用訊息，
 * 不把英文技術字串直接丟到畫面上。
 */
function validationMessage(detail: unknown): string | null {
  if (!Array.isArray(detail)) return null;
  const msg = (detail[0] as { msg?: unknown } | undefined)?.msg;
  const prefix = "Value error, ";
  return typeof msg === "string" && msg.startsWith(prefix)
    ? msg.slice(prefix.length) : null;
}

async function request<T>(url: string, apiInit?: ApiInit): Promise<T> {
  const { mayCreateUser = false, ...init } = apiInit ?? {};
  let resp = mayCreateUser
    ? await withOwnerBindingLock(() => send(url, init))
    : await send(url, init);
  if (mayCreateUser && isRevokedCredentialRefusal(resp)) {
    resp = await withOwnerBindingLock(() => send(url, init));
  }
  if (!resp.ok) {
    // 每個回應都帶（DG-02／#145，含錯誤回應）——連結不到某次特定失敗
    // 的細節時，這仍是使用者手上唯一能拿去對 Vercel runtime logs 的
    // 東西。`?.`：既有測試大量用簡化的物件字面量假冒 `Response`（省略
    // `headers`），這裡不因此連帶炸掉那些跟 correlation id 無關的測試。
    const correlationId = resp.headers?.get("X-Correlation-Id") ?? null;
    const detail = await resp
      .json()
      .then((b) => b?.detail)
      .catch(() => null);
    // 三種 detail 形狀都可能出現，各自處理：
    // 1. `{stage, message}`——分析路徑的分層錯誤（V4／#52）
    // 2. 純字串——其他端點（404／建立時的月份驗證）
    // 3. FastAPI 驗證錯誤（422）的物件陣列，直接丟進畫面會變成
    //    [object Object]，所以退回帶狀態碼的通用訊息
    if (detail && typeof detail === "object" && !Array.isArray(detail)) {
      const body = detail as {
        stage?: unknown; message?: unknown;
        blocked_until?: unknown; retry_after_seconds?: unknown;
        remaining_seconds?: unknown; last_success_at?: unknown;
        incident?: unknown;
      };
      if (typeof body.message === "string") {
        const stage = stageOf(body.stage);
        // SCALE-05（#260，AC-2）：additive metadata 是獨立欄位，不必
        // 解析 `body.message` 這句話——只有 `stage === "rate_limited"`
        // 時才嘗試解析，其餘 stage 的 `rateLimit` 恆為 `null`。
        const rateLimit =
          stage === "rate_limited" ? parseRateLimitInfo(body) : null;
        throw new ApiError(body.message, stage, correlationId, rateLimit);
      }
    }
    const message =
      typeof detail === "string" ? detail
        : validationMessage(detail) ?? `請求失敗（HTTP ${resp.status}）`;
    throw new ApiError(message, null, correlationId);
  }
  // TR3（#90）：永久刪除回 204 No Content——沒有主體可解析，`.json()`
  // 對空字串會直接炸掉。204 一律沒有主體（HTTP 語意），呼叫端此時
  // 期待的型別是 `void`，回 `undefined` 即可。
  if (resp.status === 204) return undefined as T;
  return resp.json();
}

const POST_JSON = (body: unknown): RequestInit => ({
  method: "POST",
  headers: { "Content-Type": "application/json" },
  body: JSON.stringify(body),
});

/** 編輯劇本（#132）。**不送 symbol**——標的不可改，後端也沒有那個欄位。 */
/**
 * V3.4-C（#454）：編輯回應多一個 `reanalysis`——後端判斷這次儲存有沒有**實際改變影響計算的參數**
 * （目標價、目標月份、最高／最低價位、啟用的策略集合；備註不算）。`needed` 為真，前端儲存後立刻
 * 自動單筆重新分析一次（走既有的單筆刷新端點）；判斷只在後端，前端不自己比較。舊後端沒有這個欄位＝不觸發。
 */
export interface EditResult extends ScenarioSummary {
  reanalysis?: { needed: boolean; reason: string | null };
}

export function editScenario(
  id: string,
  draft: CreateScenarioRequest,
): Promise<EditResult> {
  const { symbol: _ignored, ...thesis } = draft;
  return request<EditResult>(`/api/scenarios/${encodeURIComponent(id)}`, {
    method: "PATCH",
    headers: { "Content-Type": "application/json" },
    body: JSON.stringify(thesis),
  });
}

export function listScenarios(): Promise<ScenarioSummary[]> {
  return request<ScenarioSummary[]>("/api/scenarios");
}

/** TR6／TR4（#91／#92）：垃圾桶畫面用——後端 `include_archived=true`
 *  回傳全部劇本，這裡篩出已封存者。不新增一個「只回封存者」的後端
 *  端點：清單本身不大，篩選留在前端比多一個查詢參數組合更簡單。 */
export async function listArchivedScenarios(): Promise<ScenarioSummary[]> {
  const all = await request<ScenarioSummary[]>(
    "/api/scenarios?include_archived=true");
  return all.filter((s) => s.archived_at !== null);
}

export function createScenario(
  req: CreateScenarioRequest,
): Promise<ScenarioSummary> {
  return request<ScenarioSummary>("/api/scenarios",
                                  { ...POST_JSON(req), mayCreateUser: true });
}

/**
 * V3.1-T12（#433）：把機會排行榜上的一列存成劇本。後端直接複製已發布結果的那一列當原始推薦，
 * 0 次上游請求、0 次重新計算；建立後不自動補齊（完整分析等使用者主動「重新整理」）。
 */
export function saveOpportunityAsScenario(
  req: SaveOpportunityRequest,
): Promise<ScenarioSummary> {
  return request<ScenarioSummary>("/api/opportunity/save-as-scenario",
                                  { ...POST_JSON(req), mayCreateUser: true });
}

/**
 * 刷新單一劇本（V4／#52）：後端抓鏈→分析→入庫，回傳的是**卡片列**，
 * 與清單同一形狀，所以拿到就能直接換掉清單裡那一列。
 *
 * `manual`（PB-08／#300）：這個端點同時服務真人主動點擊（單卡重試／
 * 詳細頁刷新鈕）與系統自動觸發的後續刷新（建立劇本／編輯劇本後的
 * 立即重跑、`runBatch()` 內部的失敗隔離 fallback）——後端據此決定
 * 這次呼叫算不算一次「真人明確操作」（`last_activity_at`）。預設
 * `false`：呼叫端必須明確在真正的使用者點擊入口傳 `true`，其餘維持
 * 系統觸發的既有語意不變。
 */
export function refreshScenario(
  id: string, manual = false, autoFill = false,
): Promise<ScenarioSummary> {
  // V3.1-T0（#430）：`autoFill` ＝「新增當下的補齊」——後端對已有結果的劇本一律
  // no-op（0 上游），不信任前端；預設（沒帶）就是使用者明確要求的手動單筆刷新。
  const params = [manual ? "manual=true" : "", autoFill ? "auto_fill=true" : ""]
    .filter(Boolean).join("&");
  const q = params ? `?${params}` : "";
  return request<ScenarioSummary>(
    `/api/scenarios/${encodeURIComponent(id)}/refresh${q}`,
    { method: "POST" },
  );
}

/**
 * 一輪刷新（T08／#196，接上後端 T06／#190＋T07／#193）：批次版的
 * `refreshScenario`，接受一組 id（`null` ＝全部未過期劇本，後端
 * 決定範圍）。成功項帶完整卡片列（與 `refreshScenario` 同形狀），
 * 失敗項沿用既有 `{stage, message}` 失敗分層——跟單一劇本刷新完全
 * 同一套語彙，不是另一套錯誤格式。
 *
 * `remaining` 非空代表 server 端時間預算耗盡、還有劇本沒處理到
 * （T07 的 Continuation）；呼叫端（`App.tsx`）拿它原樣再打一次這個
 * 端點即可接續，直到 `remaining` 為空。
 */
export type RefreshRunResult =
  | { scenario_id: string; ok: true; row: ScenarioSummary }
  | ({ scenario_id: string; ok: false; stage: FailureStage; message: string }
    // SCALE-05（#260）：`stage === "rate_limited"` 時額外帶著的
    // additive metadata，見 `RateLimitInfo`／`refreshFailureFromBatchResult`。
    & Partial<RateLimitInfo>);

/** 每日 CPU 預算守門的拒絕資訊（V3.1-T5／#422；`stage`／`stopped_reason` 都是
 *  `"daily_cpu_budget"`）。數字都是「程式測得 CPU」，不是 Vercel 計費用量。 */
export interface BudgetInfo {
  reason: string;
  used: number;
  budget: number;
  over_budget: number;
  budget_day: string;
  /** 額度恢復的時間（ISO UTC）。 */
  resume_at: string;
}

export interface RefreshRunResponse {
  results: RefreshRunResult[];
  remaining: string[];
  /** V3.1-T0（#430）：`"daily_cpu_budget"` ＝今日預算用完，這一輪沒有（或只做了一部分）
   *  上游請求；`remaining` 原樣保留。前端必須停止續跑，等額度恢復後由使用者手動繼續。 */
  stopped_reason?: string | null;
  budget?: BudgetInfo;
  message?: string;
}

export function refreshRun(
  scenarioIds: string[] | null, manual = false, autoFill = false,
): Promise<RefreshRunResponse> {
  return request<RefreshRunResponse>(
    "/api/scenarios/refresh-run",
    POST_JSON({ scenario_ids: scenarioIds, manual, auto_fill: autoFill }),
  );
}

/** 詳細頁用（V5／#53）：整份 view 只有這裡會拖，清單列不帶。 */
export function getScenario(
  id: string,
  signal?: AbortSignal,
): Promise<ScenarioDetail> {
  return request<ScenarioDetail>(
    `/api/scenarios/${encodeURIComponent(id)}`, { signal });
}

export function archiveScenario(id: string): Promise<{ archived: boolean }> {
  return request<{ archived: boolean }>(
    `/api/scenarios/${encodeURIComponent(id)}/archive`,
    { method: "POST" },
  );
}

/** TR2（#89）：垃圾桶單筆還原。批量走既有序列佇列模式（比照批次
 *  刷新／TR6 批次移入垃圾桶），對選中的每個劇本各呼叫一次這個函式，
 *  不是另一個批次端點。 */
export function restoreScenario(id: string): Promise<{ restored: boolean }> {
  return request<{ restored: boolean }>(
    `/api/scenarios/${encodeURIComponent(id)}/restore`,
    { method: "POST" },
  );
}

/**
 * TR3（#90）：垃圾桶單筆永久刪除——連同 results／snapshots／events 一併
 * cascade 清除，不是軟刪除。後端安全閘門只允許刪除已封存的劇本（未封存
 * 回 409），呼叫端（TR4／#92）在此之前一定要先經過二次確認畫面，不能
 * 讓使用者一鍵誤刪。批量同 `restoreScenario`，前端序列佇列逐一呼叫。
 */
export function deleteScenario(id: string): Promise<void> {
  return request<void>(`/api/scenarios/${encodeURIComponent(id)}`,
    { method: "DELETE" });
}

/**
 * PB-04（#296，Anonymous Public Beta）：自助刪除——立即、不可逆地
 * 清除呼叫者自己（cookie 解析出的身份）名下的全部資料。後端不接受
 * 也不需要任何識別參數，安全邊界完全在伺服器端；呼叫端在此之前一定
 * 要先經過明確的二次確認畫面（見 `src/DeleteMyData.tsx`）。
 */
export function deleteMyData(): Promise<void> {
  return request<void>("/api/me", { method: "DELETE" });
}

/** CLAUDE-BETA-LAUNCH-FINAL-001：意見回饋——只有「稱呼」「反饋內容」兩個
 *  純文字欄位，長度上限與後端 `FeedbackRequest` 一致。送回饋不會替還沒
 *  建立 owner 的新訪客建 owner（後端刻意不 materialize）。 */
export const FEEDBACK_NAME_MAX = 40;
export const FEEDBACK_CONTENT_MAX = 2000;

export function submitFeedback(displayName: string, content: string): Promise<{ ok: boolean }> {
  return request("/api/feedback", POST_JSON({ display_name: displayName, content }));
}

/** Super Admin inbox 的一則回饋。`owner_hint` 是 owner_id 前 6 碼（沒綁
 *  owner 的匿名回饋為 `null`），不是完整 owner_id。 */
export interface FeedbackEntry {
  feedback_id: string;
  display_name: string;
  content: string;
  created_at: string;
  owner_hint: string | null;
}

export function superuserListFeedback(limit = 100): Promise<FeedbackEntry[]> {
  return request(`/api/superuser/feedback?limit=${limit}`);
}

/** V8（#56）：原始資料表（當次快照）的合約列——逐筆合約完整原樣，
 *  不是候選腿的精簡子集，欄位跟 CSV 下載一致。 */
export interface RawContract {
  contract_symbol: string;
  option_type: string;
  strike: number;
  expiry: string;
  bid: number | null;
  ask: number | null;
  last: number | null;
  volume: number;
  open_interest: number;
  implied_volatility: number | null;
}

export interface RawSnapshotMeta {
  symbol: string;
  spot: number;
  fetched_at: string;
  source: string;
  contract_count: number;
}

export interface RawSnapshot {
  meta: RawSnapshotMeta;
  contracts: RawContract[];
}

/** 原始資料表用（V8／#56）：跟著劇本最新一次分析走，沒分析過時 404。 */
export function getRawData(id: string): Promise<RawSnapshot> {
  return request<RawSnapshot>(
    `/api/scenarios/${encodeURIComponent(id)}/raw-data`);
}

/**
 * CSV 下載連結——純 GET＋`Content-Disposition: attachment`，直接當
 * `<a href>` 用，不需要額外的 JS 下載邏輯。
 *
 * `analyzedAt` 帶了就附成快取破壞參數（#69）：這是一個靜態連結，不像
 * `getRawData()` 走 React state 控制的 fetch——換一輪新分析之後，同一個
 * URL 若被瀏覽器的 HTTP 快取命中，點下去會原樣吐回上一輪的舊 CSV，
 * React 這邊完全不知情、也管不到。網址本身跟著分析換掉，快取自然
 * 命中不了。後端不認得這個參數、也不必認得——純粹只是換一個 URL。
 */
export function rawDataCsvUrl(id: string, analyzedAt?: string | null): string {
  const base = `/api/scenarios/${encodeURIComponent(id)}/raw-data.csv`;
  return analyzedAt ? `${base}?t=${encodeURIComponent(analyzedAt)}` : base;
}

/**
 * baseline 到期日那一組的第 1 名候選。引擎已把各期候選依收益率排好序，
 * 這裡只是取出，不做任何排序或計算。
 *
 * baseline 期沒有任何合格候選時回傳 null（附錄A10.2 的既有邊界，引擎的
 * `baseline_selection` 同樣是 None）——刻意**不**退而取別期的第 1 名：
 * 那會在標著 baseline 到期日的欄位旁顯示另一個到期日的候選，是誤導。
 */
export function baselineTopCandidate(view: AnalysisView): Candidate | null {
  const ok = primaryResult(view);
  if (!ok?.expiry_top10) return null;
  const group = ok.expiry_top10.find((g) => g.expiry === view.baseline_expiry);
  return resolveCandidate(view, group?.candidate_keys[0]);
}

/**
 * 該次分析要顯示的那個策略（MVP 只請求一個）。摘要卡與候選池診斷都走
 * 這個函式——兩處各自挑一個 result 的話，畫面會出現「第 1 名講 A 策略、
 * 池子講 B 策略」的自相矛盾。
 */
export function primaryResult(view: AnalysisView): StrategyResult | null {
  return view.results[0] ?? null;
}

// ---------- 設定：資料源與 Provider credential（Settings／#124） ----------

/** 使用者可選的自訂資料源。清單由後端白名單給（`api_app/providers.py`），
 *  前端不自己維護一份——兩邊各記一份遲早會對不上。 */
export interface ProviderOption {
  id: string;
  label: string;
}

/** `Data / API` 其中一列的現況。`default_label` 是「預設」那顆選項要顯示
 *  什麼（Market Data 是 Cboe、Historical IV 是「無」），由後端給。 */
export interface UsageView {
  mode: "default" | "custom";
  provider: string | null;
  default_label: string;
}

/** 某個 Provider 的 credential 狀態。**沒有完整 token 這個欄位**——後端
 *  只給遮罩形式，這是 #124 的硬性紅線。 */
/** 測試連線的三態（#125）——外加「有 token 但還沒測過」。
 *  刻意不把沒測過當成已連線：那是在替使用者宣稱一件沒驗證過的事。 */
export type CredentialState = "unset" | "unverified" | "ok" | "failed";

export interface CredentialStatus {
  configured: boolean;
  masked: string | null;
  updated_at: string | null;
  status: CredentialState;
  /** 失敗原因，給人看的整句話。成功或未測時為 null。 */
  reason: string | null;
  checked_at: string | null;
}

/** Market Data 這一列實際生效的來源（#125）。`fallback` 為真時
 *  `reason` 說明為什麼用的不是使用者選的那家——不靜默退回。 */
export interface EffectiveSource {
  source: string;
  fallback: boolean;
  reason: string | null;
}

export interface SettingsView {
  supported_providers: ProviderOption[];
  market_data: UsageView;
  historical_iv: UsageView;
  /** key ＝ provider id，不是資料用途——兩列選同一個 Provider 時看到的
   *  是同一筆，使用者因此不必輸入同一把 token 兩次。 */
  credentials: Record<string, CredentialStatus>;
  market_data_effective: EffectiveSource;
  /** Historical IV 模組解不解鎖（#126）。**由後端算好**——前端不自己
   *  重推這條規則，推兩份遲早漂移，而漂移的後果正好是 AC 禁止的
   *  「畫面以為鎖著、其實已經發了請求」。 */
  historical_iv_enabled: boolean;
  /** OS-02（#391）：機會搜尋設定——沒存過時後端回預設值，不會缺。 */
  opportunity_search: OpportunitySearchSettings;
  /** 設定頁要用的選項與預設值，由後端給（母體文案、家族、排序不在前端
   *  另寫一份）。 */
  opportunity_search_options: OpportunitySearchOptions;
  updated_at: string | null;
}

/** OS-02（#391）：Settings 選填鍵 `opportunity_search`。兩道門檻是百分比
 *  數字 0–100（20 ＝ 20%）。 */
export interface OpportunitySearchSettings {
  universe_id: string;
  custom_symbols: string[];
  percentile_max: number;
  dispersion_max: number;
  strategies: string[];
  sort: "return" | "cost" | "max_loss";
}

export interface UniverseOption {
  id: string;
  label: string;
  /** 清單來源尚未定案——畫面照實標示，不包裝成正式清單。 */
  provisional: boolean;
  symbol_count: number | null;
  /** 清單版本日期（S&P 500 成分股，V2-01／#404）；自訂清單為 null。舊後端沒有這欄。 */
  version_date?: string | null;
}

/** 排序方式＋顯示文字。唯一來源是後端（`opportunity_settings`）：設定頁讀
 *  `opportunity_search_options.sorts`，搜尋頁讀搜尋回應的 `sort_options`。 */
export interface SortOption {
  id: OpportunitySearchSettings["sort"];
  label: string;
}

export interface OpportunitySearchOptions {
  universes: UniverseOption[];
  strategies: string[];
  sorts: SortOption[];
  custom_symbols_max: number;
  defaults: OpportunitySearchSettings;
}

/** PUT 時的 `opportunity_search`：欄位層級的部分更新，沒送的欄位後端沿用
 *  已存的值；值的驗證一律交給後端（前端不先吞掉不合法的輸入）。 */
export type OpportunitySearchPatch = {
  [K in keyof OpportunitySearchSettings]?: OpportunitySearchSettings[K] | string;
};

/** OS-03（#392）：`GET /api/opportunity/consensus` 的回應（只限 SU／SA）。
 *  形狀以 `contracts/opportunity_consensus_sample.json` 為準。比例欄位
 *  （dispersion／percentile／freshness_share）是 0–1；`thresholds` 是使用者
 *  設定的百分比 0–100。`source.is_fixture` 為真時畫面必須標示
 *  「測試資料，非真實市場資料」；`source.configured` 為假時 `items` 為空、
 *  帶 `message`。 */
export interface OpportunityConsensusResponse {
  source: { configured: boolean; name: string | null; is_fixture: boolean };
  universe: {
    id: string;
    label: string;
    provisional: boolean;
    /** 清單版本日期（S&P 500 成分股，#404）；自訂清單為 null。舊後端沒有這欄。 */
    version_date?: string | null;
    symbols: number;
    with_data: number;
    insufficient: number;
    /** 還沒建立共識資料（沒有快取、也還沒失敗過）的檔數（LIVE-T4／#400），
     *  不含超出每日更新範圍的（`out_of_scope`）。 */
    not_built: number;
    /** 這個母體裡超出每日更新範圍（更新母體有上限）、不會被更新的檔數與代號。 */
    out_of_scope?: number;
    out_of_scope_symbols?: string[];
    coverage: Record<string, number>;
    as_of: string | null;
  };
  thresholds: { percentile_max: number; dispersion_max: number };
  rules: { rules_version: string; provisional: boolean } & Record<string, unknown>;
  items: ConsensusItem[];
  message?: string;
  /** 分析師資料自動更新的排程（#481）；舊後端沒有。 */
  auto_update?: AnalystAutoUpdate;
}

export interface AnalystAutoUpdate {
  /** 此環境有沒有啟用排程（正式環境要另行授權）。 */
  enabled: boolean;
  frequency: "weekly" | "monthly" | "off";
  options: { id: string; label: string }[];
  last_success_at: string | null;
  next_due_at: string | null;
  /** 只有 Super Admin 能改頻率。 */
  can_edit: boolean;
}

export type ConsensusStatus =
  | "ok" | "insufficient_analysts" | "insufficient_history" | "stale"
  | "no_data" | "source_error" | "split_unresolved";

/** V2-05（#407）：目標漲跌幅不能算時的原因代碼（`api_app/price_quote.py`）。 */
export type UpsideReason = "no_price" | "no_mean" | "split_mismatch" | "price_stale";

/** V2-05（#407）：股票掃描階段（分析師共識更新）存下的目前股價與目標漲跌幅
 *  ——**不是**選擇權搜尋的 spot。後端只新增欄位，全部可省略：舊後端沒有
 *  這些欄位時，畫面當成「尚未取得股價」。`target_upside_pct` 是
 *  (平均目標價 ÷ 目前股價 − 1) × 100，已四捨五入到小數一位；不能算時為
 *  `null`，`target_upside_reason` 寫原因。 */
export interface QuoteFields {
  price?: number | null;
  price_date?: string | null;
  price_at?: string | null;
  price_kind?: "close" | "intraday" | null;
  target_upside_pct?: number | null;
  target_upside_reason?: UpsideReason | null;
}

export interface ConsensusItem extends QuoteFields {
  symbol: string;
  status: ConsensusStatus;
  /** V3.1-FINAL-B4（#462）：上游成功回應、這檔沒有任何分析師覆蓋（≠ 失敗、≠ 資料不足）。舊後端沒有這個欄位。 */
  no_coverage?: boolean;
  /** FINAL-B3（#461）：白名單內雙股別——共識合併了同公司另一股別的分析師事件（`pooled_from` 含自己）。 */
  dual_class?: { pooled_from: string[] };
  /** V3.1-T15（#436）：原始事件保存開啟時才有（歷史涵蓋月數、最早事件日）；預設關閉＝沒有這個欄位。 */
  archive?: { events: number; current: number; superseded: number; earliest: string | null; history_months: number | null };
  as_of: string | null;
  n_analysts: number;
  mean: number | null;
  stdev: number | null;
  dispersion: number | null;
  percentile: number | null;
  history_points: number;
  coverage: string | null;
  freshness_share: number | null;
  high: number | null;
  low: number | null;
  median_published_on: string | null;
  reasons: string[];
  gate: { first: boolean; second: boolean; selected: boolean; reasons: string[] };
  target_month: string | null;
  rules_version: string | null;
  /** 最新一次更新失敗、沿用上一份資料時才有（`as_of` 照實是上一份的日期）。 */
  refresh_error: { day: string; message: string } | null;
}

export function getOpportunityConsensus(
  signal?: AbortSignal,
): Promise<OpportunityConsensusResponse> {
  return request<OpportunityConsensusResponse>("/api/opportunity/consensus", { signal });
}

/** LIVE-T3（#398）：一檔分析師資料的更新狀態。`state`：`pending` 今天還沒
 *  試過、`done` 今天已成功（同一交易日不再抓）、`cooling` 失敗冷卻中、
 *  `retry_ready` 失敗但冷卻已過、`exhausted` 今天重試用完（下一個交易日）、
 *  `in_progress` 別人正在抓。時間都是 ISO UTC。 */
export type ConsensusRefreshState =
  | "pending" | "done" | "cooling" | "retry_ready" | "exhausted" | "in_progress";

export interface ConsensusRefreshSymbol {
  symbol: string;
  state: ConsensusRefreshState;
  last_success_at: string | null;
  last_attempt_at: string | null;
  error: string | null;
  retries_today: number;
  /** 冷卻中＝最早可重試時間；用完＝下一個交易日（週末、週五後是下週一）
   *  的美東零時；其餘 `null`。 */
  next_retry_at: string | null;
  retryable_now: boolean;
  /** 這檔最新一份成功資料的日期。 */
  as_of: string | null;
}

export interface ConsensusRefreshProgress {
  total: number;
  done: number;
  failed: number;
  pending: number;
  in_progress: number;
}

export interface ConsensusRefreshPolicy {
  max_retries: number;
  retry_cooldown_seconds: number;
  rate_limit_cooldown_seconds: number;
  daily_upstream_cap: number;
  lease_seconds: number;
  call_spacing_seconds: number;
  batch_size: number;
}

/** `GET /api/opportunity/consensus/status`（只限 SU／SA）。形狀以
 *  `contracts/opportunity_consensus_status_sample.json` 為準。 */
export interface ConsensusRefreshStatusResponse {
  source: { configured: boolean; name: string | null; is_fixture: boolean };
  today: string;
  now: string;
  policy: ConsensusRefreshPolicy;
  daily_cap: number;
  upstream_calls_today: number;
  data_as_of: string | null;
  progress: ConsensusRefreshProgress;
  symbols: ConsensusRefreshSymbol[];
  /** 來源回 429 後的全站暫停結束時間（ISO UTC）；沒有暫停為 `null`。 */
  rate_limited_until?: string | null;
  /** 使用者母體裡超出每日更新範圍的檔數與代號（進度不含它們）。 */
  out_of_scope?: number;
  out_of_scope_symbols?: string[];
}


/** `POST /api/opportunity/consensus/update`。形狀以
 *  `contracts/opportunity_consensus_update_sample.json` 為準。`remaining`
 *  非空就再呼叫一次（不帶 `symbols`）；`stopped_reason: "daily_cap"` 時
 *  停下並顯示 `message`。 */
export interface ConsensusUpdateResponse {
  source: string;
  as_of: string;
  processed: number;
  processed_symbols: string[];
  succeeded: number;
  failed: number;
  already_attempted_today: number;
  remaining: string[];
  skipped: { symbol: string; state: ConsensusRefreshState;
             next_retry_at: string | null; message: string }[];
  /** `"another_run_active"`：另一個更新（排程或其他 SU）正在跑，這次什麼都
   *  沒做（`message` 說明），稍後再按「繼續更新」。 */
  stopped_reason: "daily_cap" | "rate_limited" | "another_run_active"
    | "daily_cpu_budget" | null;
  message: string | null;
  /** `stopped_reason: "rate_limited"` 時的全站暫停結束時間（ISO UTC）。 */
  rate_limited_until?: string | null;
  /** V3.1-T0（#430）：手動「全部」這一輪的起點。續跑時原樣帶回
   *  （`updateConsensus(undefined, run_since)`）——同一個交易日已成功的也會再抓，
   *  但這一輪已處理過的不重抓。 */
  run_since?: string;
  /** `stopped_reason: "daily_cpu_budget"` 時的預算資訊（含可恢復時間）。 */
  budget?: BudgetInfo;
  upstream_calls_today: number;
  daily_cap: number;
  progress: ConsensusRefreshProgress;
}

export function getConsensusRefreshStatus(
  signal?: AbortSignal,
): Promise<ConsensusRefreshStatusResponse> {
  return request<ConsensusRefreshStatusResponse>("/api/opportunity/consensus/status",
                                                 { signal });
}

/** 省略 `symbols`＝更新整個母體的下一批；給了＝只重試這幾檔（不能重試時
 *  丟 `ApiError`，stage 為 `consensus_not_retryable`／`consensus_daily_cap`）。 */
export function updateConsensus(symbols?: string[], since?: string):
    Promise<ConsensusUpdateResponse> {
  const body: Record<string, unknown> = symbols ? { symbols } : {};
  if (!symbols && since) body.since = since;      // 續跑同一輪手動「全部」（#430）
  return request<ConsensusUpdateResponse>("/api/opportunity/consensus/update",
                                          POST_JSON(body));
}

/** LIVE-T2（#399）：有效集合的一筆——原始目標價與以資料日為基準的分割
 *  換算值（`adjusted_price` 才是進平均／標準差的值）。 */
export interface ConsensusEffectiveTarget {
  analyst_key: string;
  firm: string;
  target_price: number;
  adjusted_price: number;
  published_on: string;
  action: string | null;
  prior_target: number | null;
}

/** 每月歷史序列的一點（月底取樣）。`qualified` 為假時 `reason` 說明為何
 *  不進百分位（`insufficient_analysts`／`split_unresolved`）。 */
export interface ConsensusSeriesPoint {
  on: string;
  n_analysts: number;
  mean: number | null;
  stdev: number | null;
  dispersion: number | null;
  qualified: boolean;
  reason: string | null;
}

/** LIVE-T2（#399）：`GET /api/opportunity/consensus-detail/{symbol}`（只限 SU／SA，
 *  只讀快取）。形狀以 `contracts/opportunity_detail_sample.json` 為準。V3.1-T16（#437）起
 *  畫面改讀排行榜展開明細裡同一個形狀的 `consensus_detail`（同一個已發布版本、同一次讀取）。
 *  `item` 與共識清單的項目同一份；`detail_available` 為假時明細（`effective`／
 *  `series`）尚未就緒、兩者為空。來源未設定時 `item` 為 null、帶 `message`。 */
export interface OpportunityConsensusDetail {
  symbol: string;
  source: OpportunityConsensusResponse["source"];
  thresholds: OpportunityConsensusResponse["thresholds"];
  rules: OpportunityConsensusResponse["rules"];
  item: ConsensusItem | null;
  effective: ConsensusEffectiveTarget[];
  series: ConsensusSeriesPoint[];
  qualified_points: number;
  detail_available: boolean;
  message?: string;
  /** V3.1-T16（#437）：第一層衍生值（後端算好；同一個已發布版本）。沒有快照時不帶。 */
  range?: { low: number | null; mean: number | null; high: number | null };
  fresh?: { days: number; count: number | null; total: number; share: number | null };
  /** Yahoo 自家公布的共識（只供對照，不是計算依據）；`null`＝這一版沒有。 */
  cross_check?: {
    ours_mean: number | null; ours_n: number; yahoo_mean: number | null;
    yahoo_n: number | null; diff: number | null; diff_pct: number | null; note: string;
  } | null;
  /** PR 門檻換算成的分歧率界線（後端同一個 midrank 函式）；有效月份不足時 `null`。 */
  pr_threshold?: { dispersion: number | null; inclusive: boolean; all_pass: boolean } | null;
}

/** OS-04（#393）：`POST /api/opportunity/search` 的請求（每個欄位都可省略：
 *  `symbols` 省略＝目前入選清單，續跑時傳回上次的 `remaining`；
 *  `strategies`／`sort` 省略＝使用者設定）。 */
export interface OpportunitySearchRequest {
  symbols?: string[];
  strategies?: OpportunitySearchSettings["strategies"];
  sort?: OpportunitySearchSettings["sort"];
}

/** 一個家族的代表候選摘要列。每個數字都是既有引擎的原值：
 *  `target_return`＝代表候選 `baseline_return`（劇本頭條同口徑）、
 *  `entry_cost`＝`natural_cost`（每股，最差成交）、
 *  `max_loss_per_contract`（每口、100 股；結果表與詳細頁都同時顯示每股與每口，
 *  換算只在 `contractUnits.ts`，V2-06／#408）／`breakeven`／`buffer_days` 取同一個候選。
 *  `scenario` 原封不動送進 `createScenario()` 即為「存成劇本」。 */
/** V3.1-T17（#438）：可人工驗算的收益率明細——全部是共用計算機的值，前端只顯示（不重算）。 */
export interface YieldVerify {
  multiplier: number | null;
  legs: {
    contract_symbol: string; side: "buy" | "sell"; option_type: string; strike: number;
    expiry: string; bid: number; ask: number; premium: number | null; quantity: number;
    /** 最後成交時間（不是 Bid／Ask 報價時間）。 */
    last_trade_time: string | null;
  }[];
  quote_check: "passed";
  quality_flags: string[];
  cost_per_share: number;
  cost_per_contract: number;
  breakeven: number | null;
  target_price: number;
  value_per_share: number | null;
  value_per_contract: number | null;
  pnl_per_share: number;
  pnl_per_contract: number | null;
  return: number;
  note: string;
}

export interface OpportunityRow {
  symbol: string;
  family: string;
  subtype: string;
  candidate_key: string;
  legs: RepresentativeCandidateLeg[];
  expiry: string;
  target_month: string;
  /** V3.1-T11（#432）：12 個月錨點（目標月份第三個星期五）與實際到期日相差的天數（負＝早於錨點）；
   *  #432 之前的舊結果沒有這兩欄。日期差由後端算好，畫面只顯示。 */
  anchor?: string;
  gap_days?: number | null;
  buffer_days: number;
  entry_cost: number;
  max_loss_per_contract: number;
  target_return: number;
  breakeven: number | null;
  consensus: QuoteFields & {
    mean: number;
    n_analysts: number;
    dispersion: number;
    percentile: number;
    as_of: string;
    coverage: string;
    /** V3.1-T14（#435）：這份摘要出自哪一個共識版本。 */
    snapshot_id?: string | null;
    /** V3.1-T16（#437）：共識狀態與有效月份數（`insufficient_history` 時 PR 不排序）；舊結果沒有。 */
    status?: string | null;
    history_points?: number | null;
    /** V3.1 收尾：有分析師資料（這個日期）、但還沒有已發布版本——標「尚未發布」，不顯示它的共識數字。 */
    unpublished_as_of?: string | null;
  };
  /** V3.1-T17（#438）：驗算明細；#438 之前的舊結果沒有。 */
  verify?: YieldVerify;
  scenario: CreateScenarioRequest;
}

export interface OpportunitySearchFailure {
  symbol: string;
  reason: "fetch_failed" | "no_candidates" | "invalid_month" | "analysis_failed"
    | "quote_insufficient";
  message: string;
  stage?: string | null;
  /** `quote_insufficient`（V3.1-T2／#423）：選擇權報價不足（休市、盤前、上游暫時沒有報價），
   *  這一檔沒有寫結果；這個時間之後才可再試（冷卻內再搜 0 次上游）。 */
  next_retry_at?: string | null;
  /** `no_candidates` 時：引擎自己對每個策略的狀態與訊息（方向不適用的
   *  策略不列；LIVE-T4／#400）。`message` 已把它們寫成一句話。 */
  strategies?: { strategy: string; status: string; message: string;
                 n_qualified: number }[];
}

/** 形狀以 `contracts/opportunity_search_sample.json` 為準。`remaining` 非空
 *  時以它當 `symbols` 再呼叫一次；`stopped_reason: "fused"` 時 `message` 是
 *  既有降級文案。 */
/** 有結果的股票，某個選了的家族沒有列（LIVE-T4／#400）——不是失敗；
 *  `message` 已把引擎對每個策略的原因寫成一句話。 */
export interface OpportunitySearchIncomplete {
  symbol: string;
  families: string[];
  strategies: { strategy: string; status: string; message: string;
                n_qualified: number }[];
  message: string;
}

export interface OpportunitySearchResponse {
  rows: OpportunityRow[];
  failures: OpportunitySearchFailure[];
  incomplete: OpportunitySearchIncomplete[];
  remaining: string[];
  processed: string[];
  fetches_used: number;
  fetch_cap: number;
  truncated: boolean;
  /** 超過 `fetch_cap` 而這次沒搜的檔（`truncated` ＝ 非空）。後端不自動
   *  續跑；使用者明確以它當 `symbols` 再搜尋一次（同樣受上限約束）。 */
  deferred: string[];
  stopped_reason: "fused" | "rate_limited" | null;
  message: string | null;
  sort: OpportunitySearchSettings["sort"];
  strategies: OpportunitySearchSettings["strategies"];
  sort_options: SortOption[];
}

export function searchOpportunities(
  body: OpportunitySearchRequest = {},
): Promise<OpportunitySearchResponse> {
  return request<OpportunitySearchResponse>("/api/opportunity/search", POST_JSON(body));
}

/** 送出時只需要模式與 provider，`default_label` 是後端給的顯示用資訊。 */
export interface UsageChoice {
  mode: "default" | "custom";
  provider: string | null;
}

/** V3.1-T5（#422）：一次動作的執行紀錄（沒有任何使用者資料）。 */
export interface JobRunRow {
  run_id: string;
  job: "consensus_refresh" | "option_analysis" | "scenario_refresh";
  trigger: "auto_fill" | "manual_single" | "manual_all";
  scan_run_id: string | null;
  scope: string | null;
  budget_day: string;
  started_at: string;
  finished_at: string | null;
  complete: boolean;
  attempted: number;
  succeeded: number;
  failed: number;
  skipped: number;
  remaining: number;
  outcome: string | null;
  stopped_reason: string | null;
  upstream_requests: number;
  upstream_detail: Record<string, number> | null;
  elapsed_seconds: number | null;
  /** 程式測得 CPU（process_time），**不是** Vercel 計費用量。 */
  cpu_seconds: number | null;
  cpu_over_budget: number;
}

export interface CpuLedger {
  budget_day: string;
  budget: number | null;
  used: number;
  over_budget: number;
  resume_at: string;
  label: string;
}

export interface JobRunsResponse {
  runs: JobRunRow[];
  cpu_today: CpuLedger;
}

/** SU／SA 的執行紀錄與今日 CPU 帳（唯讀）。 */
export function getJobRuns(limit = 20, signal?: AbortSignal): Promise<JobRunsResponse> {
  return request<JobRunsResponse>(`/api/superuser/job-runs?limit=${limit}`, { signal });
}

/** V3.1-T1（#421）：全域策略政策的目錄項。 */
export interface StrategyCatalogEntry {
  id: string;
  label: string;
  subtypes: string[];
  locked: boolean;
  locked_reason: string | null;
}

export interface StrategyPolicy {
  catalog: StrategyCatalogEntry[];
  /** 目前全站啟用的 family（正規順序）。 */
  enabled: string[];
  default: string[];
  updated_at: string | null;
}

/** 全域策略政策（所有角色可讀）：可選清單都從這裡取，前端不自己寫一份。 */
export function getStrategyPolicy(signal?: AbortSignal): Promise<StrategyPolicy> {
  return request<StrategyPolicy>("/api/strategy-policy", { signal });
}

/** Super Admin 設定全域策略政策；只是儲存設定，不打上游、不重新分析。 */
export function putStrategyPolicy(enabled: string[]): Promise<StrategyPolicy> {
  return request<StrategyPolicy>("/api/superuser/strategy-policy", {
    method: "PUT",
    headers: { "Content-Type": "application/json" },
    body: JSON.stringify({ enabled }),
  });
}

export function putAnalystAutoUpdate(frequency: string): Promise<AnalystAutoUpdate> {
  return request<AnalystAutoUpdate>("/api/opportunity/analyst-auto-update", {
    method: "PUT",
    headers: { "Content-Type": "application/json" },
    body: JSON.stringify({ frequency }),
  });
}

export function getSettings(signal?: AbortSignal): Promise<SettingsView> {
  return request<SettingsView>("/api/settings", { signal });
}

export function saveSettings(body: {
  market_data: UsageChoice;
  historical_iv: UsageChoice;
  /** 省略＝後端保留已存的機會搜尋設定（OS-02／#391）。 */
  opportunity_search?: OpportunitySearchPatch;
}): Promise<SettingsView> {
  return request<SettingsView>("/api/settings", {
    method: "PUT",
    headers: { "Content-Type": "application/json" },
    body: JSON.stringify(body),
    mayCreateUser: true,
  });
}

// AUTH-03（#310）：三個 credential 寫入端點在後端改用
// `require_role(minimum=SUPERADMIN)`——授權完全靠 `__Host-oc_role`
// cookie（`HttpOnly`，同源請求自動帶上），前端不必也不能再自己組
// `Authorization` 標頭；沒有有效角色 cookie 時伺服器一樣 401，不是
// 前端自己先擋。
export function saveCredential(
  provider: string,
  token: string,
): Promise<SettingsView> {
  return request<SettingsView>(
    `/api/settings/credentials/${encodeURIComponent(provider)}`,
    {
      method: "PUT",
      headers: { "Content-Type": "application/json" },
      body: JSON.stringify({ token }),
      mayCreateUser: true,
    },
  );
}

/** 測試連線（#125）：驗證失敗仍是 200——「這把 token 不能用」是預期內的
 *  答案，狀態在回傳的 view 裡，不必為了讀它去 catch。 */
export function testCredential(provider: string): Promise<SettingsView> {
  return request<SettingsView>(
    `/api/settings/credentials/${encodeURIComponent(provider)}/test`,
    { method: "POST" },
  );
}

export function clearCredential(provider: string): Promise<SettingsView> {
  return request<SettingsView>(
    `/api/settings/credentials/${encodeURIComponent(provider)}`,
    { method: "DELETE" },
  );
}

// ---------- 三層角色模型：登入／登出／狀態查詢（AUTH-02／#309，
// AUTH-06／#313） ----------

export interface AuthStatus {
  role: Role;
}

/** 角色狀態查詢——這個端點本身永遠 200，回應只有角色名稱，是前端判斷
 *  要不要顯示 Super User／Super Admin 專屬介面的唯一真相來源。 */
export function getAuthStatus(signal?: AbortSignal): Promise<AuthStatus> {
  return request<AuthStatus>("/api/auth/status", { signal });
}

/** 單一密碼登入——沒有 username、沒有角色選單，由伺服器依密碼命中
 *  哪一把（`SUPERADMIN_PASSWORD` 或 `SUPERUSER_PASSWORD`）決定角色。
 *  OPTION-CHASER-CROSS-DEVICE-ACCOUNT-001：這台裝置登入唯一的主帳號——伺服器
 *  換發一顆新的裝置憑證（HttpOnly cookie＋`X-OC-Credential`，`send()` 會存
 *  進本機），這台裝置原本的匿名劇本併進主帳號。回應只有角色名稱，絕不回傳
 *  密碼；呼叫端成功後整頁重新載入（`accountSwitch.ts`）。 */
export function login(password: string): Promise<AuthStatus> {
  return request<AuthStatus>("/api/auth/login", {
    method: "POST",
    headers: { "Content-Type": "application/json" },
    body: JSON.stringify({ password }),
    // 還沒有主帳號的全新部署：第一台登入的裝置就是主帳號，可能在這裡建立
    // user——跟第一次建立劇本走同一套排隊。
    mayCreateUser: true,
  });
}

/** 明確的權限重設：這台裝置若登入的是主帳號，就是**登出**——換成一顆還沒
 *  綁定的新憑證，回到匿名 Normal User（主帳號與其他裝置不受影響）。本來就是
 *  Normal 時也是 `{role: "normal"}`，不是錯誤。 */
export function resetRole(): Promise<AuthStatus> {
  return request<AuthStatus>("/api/auth/reset-role", { method: "POST" });
}

// ---------- Super Admin system/admin operations（PB-10／#301） ----------

/** 跨 owner 檢視第一步：全站 owner 清單。`owner_id` 在這裡刻意出現
 *  ——這是全站唯一讓它進入 HTTP 回應 body 的地方，見後端 `main.py`
 *  對應端點的 docstring。 */
export interface SuperUserOwnerInfo {
  owner_id: string;
  created_at: string;
  last_activity_at: string | null;
  protected: boolean;
  /** OG-11（#322）跟進：後端 `Owner` dataclass（PB-07／#304）早就有
   *  這個欄位、`superuser_list_owners()` 用 `dataclasses.asdict()`
   *  逐字回傳，前端只是直到本票才第一次宣告型別、開始讀它——不是
   *  新增後端欄位。Controlled Beta 合成壓測 harness 產生的 owner
   *  標記，唯一生產面用途是清理排程分開處理，這裡純顯示（synthetic
   *  tag），不參與任何篩選以外的邏輯。 */
  is_synthetic: boolean;
}

export interface SuperUserAuditEntry {
  event_id: string;
  ts: string;
  actor: string;
  action: string;
  target_owner_id: string | null;
  detail: Record<string, unknown>;
}

// AUTH-03（#310）：這一整組端點在後端 gate 在
// `require_role(minimum=SUPERADMIN)`——同上，授權靠 cookie 自動帶上，
// 不需要（也不能）自己組 `Authorization` 標頭。

export function superuserListOwners(): Promise<SuperUserOwnerInfo[]> {
  return request<SuperUserOwnerInfo[]>("/api/superuser/owners");
}

export function superuserListOwnerScenarios(
  ownerId: string,
): Promise<ScenarioSummary[]> {
  return request<ScenarioSummary[]>(
    `/api/superuser/owners/${encodeURIComponent(ownerId)}/scenarios`,
  );
}

/** 單一劇本完整內容——與該 owner 自己看到的 `GET /api/scenarios/{id}`
 *  同一份投影，故沿用同一個型別（見 `getScenario()`）。 */
export function superuserGetOwnerScenario(
  ownerId: string,
  scenarioId: string,
): Promise<ScenarioDetail> {
  return request<ScenarioDetail>(
    `/api/superuser/owners/${encodeURIComponent(ownerId)}/scenarios/` +
      `${encodeURIComponent(scenarioId)}`,
  );
}

/** 高風險：刪除一個 owner 的全部資料。`confirmOwnerId` 是伺服器端
 *  真正驗證的二次確認（不是前端 modal 裝飾）——呼叫端必須明確重複
 *  一次目標 owner_id，跟路徑不符時後端回 400。 */
export function superuserDeleteOwner(
  ownerId: string,
  confirmOwnerId: string,
): Promise<{ deleted: boolean; counts: Record<string, number> }> {
  return request(
    `/api/superuser/owners/${encodeURIComponent(ownerId)}/delete`,
    {
      method: "POST",
      headers: { "Content-Type": "application/json" },
      body: JSON.stringify({ confirm_owner_id: confirmOwnerId }),
    },
  );
}

export function superuserBatchDeleteOwners(
  ownerIds: string[],
): Promise<{ deleted: string[]; counts: Record<string, Record<string, number>> }> {
  return request("/api/superuser/owners/batch-delete", {
    method: "POST",
    headers: { "Content-Type": "application/json" },
    body: JSON.stringify({
      owner_ids: ownerIds,
      confirm_owner_ids: ownerIds,
    }),
  });
}

/** CLAUDE-BETA-LAUNCH-FINAL-001：封測一鍵清場。`confirm` 必須逐字等於
 *  `"Reset"`（伺服器端比對，這裡原樣送出使用者打的字）。回應只有各表
 *  被清掉的列數。 */
export interface BetaResetResult {
  reset: boolean;
  counts: Record<string, number>;
}

export function superuserResetBetaData(confirm: string): Promise<BetaResetResult> {
  return request("/api/superuser/reset-beta-data", {
    method: "POST",
    headers: { "Content-Type": "application/json" },
    body: JSON.stringify({ confirm }),
  });
}

/** 高風險：runtime 設定／取消 `protected` lifecycle 旗標，同一套
 *  二次確認紀律。 */
export function superuserSetOwnerProtected(
  ownerId: string,
  protectedValue: boolean,
): Promise<{ owner_id: string; protected: boolean }> {
  return request(
    `/api/superuser/owners/${encodeURIComponent(ownerId)}/protected`,
    {
      method: "PUT",
      headers: { "Content-Type": "application/json" },
      body: JSON.stringify({
        protected: protectedValue,
        confirm_owner_id: ownerId,
      }),
    },
  );
}

export function superuserGetAuditLog(): Promise<SuperUserAuditEntry[]> {
  return request<SuperUserAuditEntry[]>("/api/superuser/audit-log");
}

/**
 * OG-11（#322）：`GET /api/ops/metrics`（既有端點，S0／SCALE-08／#258
 * 起就在，Super Admin-only，PB-11／#303 純加法擴充過一次）——前端
 * 直到本票才第一次包一份 client，不是新增後端端點。回應**只含聚合
 * 數字**，個別 owner 的可識別內容不在這裡（後端 docstring 明文的
 * 安全考量）。
 *
 * 型別只宣告桌面 Super Admin 後台 stats 方塊要用到的欄位——回應本身
 * 還有每個 `PERSISTED_METRICS` 桶各自完整的逐 bucket／source／symbol
 * 明細陣列（`chain_fetch_count`／`chain_429_count`／`stale_serve_
 * count`／`cold_miss_count`／`refresh_duration_ms`／`history_read_
 * volume`／`abandoned_owner_cleanup_count`），這裡先只取「近 7 天
 * 加總」這一層彙整值，逐 bucket 的時序細節本票不呈現（票面「刻意不做
 * 豪華 Dashboard，沒有圖表」的既有裁示延伸）。
 */
export interface OpsMetricBucket {
  bucket: string;
  source: string | null;
  symbol: string | null;
  count: number;
  total: number;
  max_value: number | null;
}

export interface OpsMetrics {
  chain_fetch_count: OpsMetricBucket[];
  chain_429_count: OpsMetricBucket[];
  stale_serve_count: OpsMetricBucket[];
  cold_miss_count: OpsMetricBucket[];
  refresh_duration_ms: OpsMetricBucket[];
  abandoned_owner_cleanup_count: OpsMetricBucket[];
  table_size: Record<string, {
    row_count: number;
    total_bytes: number | null;
    avg_row_bytes: number | null;
    max_row_bytes: number | null;
  }>;
  anonymous_owners: {
    active: number;
    abandoned: number;
    eligible_for_hard_delete: number;
    protected: number;
    total: number;
  };
  scenarios: { total: number; average_per_owner: number };
  /**
   * OG-05（#324）純加法：今天全站 chain fetch 用量對照
   * `GLOBAL_VENDOR_DAILY_BUDGET`——`budget` 為 `null` 時代表這道煞車
   * 停用（後端 `<=0` 即停用的既有慣例）。
   */
  vendor_fuse: { used: number; budget: number | null };
  alerts: { key: string; triggered: boolean; message: string }[];
}

export function getOpsMetrics(): Promise<OpsMetrics> {
  return request<OpsMetrics>("/api/ops/metrics");
}

// ---------- OG-05（#324）：劇本庫 stats strip 唯讀使用量摘要 ----------

export interface UsageSummary {
  active_scenarios: number;
  /** `null`＝quota 停用（後端 `<=0` 即停用），不是「上限是 0」。 */
  max_active_scenarios: number | null;
  quota_exempt: boolean;
  last_activity_at: string | null;
  // SW-10（#340，Owner 真機驗收）：`refresh_min_interval_minutes`／
  // `throttle_exempt` 兩個欄位已隨後端節流機制整段移除——不再有
  // 「按了要等」這件事，這兩個欄位不再有意義。以下四個 `best_return*`
  // 欄位取而代之（Artifact A 首頁 stats 板第二格「最佳劇本報酬」），
  // 全部由後端一次算好；從未成功分析過任何劇本時皆為 `null`。
  best_return: number | null;
  best_return_symbol: string | null;
  best_return_strategy: string | null;
  best_return_target_month: string | null;
}

export function getUsageSummary(): Promise<UsageSummary> {
  return request<UsageSummary>("/api/me/usage-summary");
}

// ---------- Historical IV 歷史序列（#126／#114，HIVT-02–04／#153–155） ----------

/** Normalized Skew 自己一年走勢圖的一天（HIVT-04／#155：舊 `points` 的
 *  `buy_iv`／`sell_iv`／`atm_iv` 子欄位已隨那三個次要顯示欄位一起移除，
 *  這裡只留 Normalized Skew 自己需要的那一項）。`null`＝那天在可比網格
 *  之外——是斷點，不是零。 */
export interface NormalizedSkewPoint {
  date: string;
  normalized_skew: number | null;
}

/** 只描述**這次 backfill 嘗試**的結果，不代表資料能不能看——那是兩件
 *  事（需求方 2026-08-12 二次修正裁示）。`unset`（provider 未設定）與
 *  `invalid`（credential 驗證失敗）不會走到這裡——那兩種在閘門就 403，
 *  畫面連模組都不渲染（#126 既有行為）。 */
export type IvHistoryStatus = "ok" | "quota" | "vendor";

/** Normalized Skew 這一項的現值／百分位／筆數／Δ4w。
 *
 *  百分位**不設任何 coverage 或樣本數門檻**——只要 `count >= 1` 就給。
 *  `count` 是這個百分位背後有幾筆有效觀測撐著，讓使用者自己判斷這個
 *  數字站不站得住腳，產品不替他下「樣本不足所以不值得看」的判斷。
 *
 *  `percentile` 為 `null` 的**唯一**情況是 `count === 0`——這個欄位完全
 *  沒有可比較的歷史觀測，`value` 此時也是 `null`。
 *
 *  `trend_4w`／`trend_base_count`（#140／spec #137）：Δ4w＝最新觀測減去
 *  約四週前水準（[今天-42天, 今天-21天] 窗內觀測的中位數），純加法欄位。
 *  基準窗內一筆觀測都沒有時 `trend_4w` 為 `null`（`trend_base_count` 隨
 *  之為 0）——跟 `percentile`／`value` 一樣，湊不出來就誠實說沒有，不
 *  外推、不拿別的數字頂替。`trend_base_count` 揭露這個趨勢數字背後有
 *  幾筆觀測撐著，跟 `count` 同精神。 */
export interface IvFieldMetric {
  value: number | null;
  percentile: number | null;
  count: number;
  trend_4w: number | null;
  trend_base_count: number;
}

/**
 * 一筆診斷事件（DG-02／#145）。`context` 是後端已經套過 whitelist
 * redaction 與「丟掉 `None`」的 sanitized dict——前端逐 key 渲染即可，
 * 不必也不該自己再判斷哪些欄位該顯示。
 */
export interface DiagnosticEvent {
  event_id: string;
  correlation_id: string;
  ts: string;
  subsystem: string;
  stage: string;
  severity: "info" | "warning" | "error";
  /** PC-03（#201，spec #198）：獨立於 `severity` 的軸——這件事該不該讓
   *  一般使用者看到。卡片就地展開的 inline diagnostics 依這個欄位決定
   *  要不要顯示；Settings／Diagnostics 頁（工程用介面）繼續完整依
   *  `severity` 列出全部事件，不讀這個欄位。 */
  user_facing: boolean;
  message: string;
  context: Record<string, string | number | boolean>;
}

/** 這次 request 產生的診斷事件（DG-03／#146）——跟資料一起回，前端
 *  不必為了查詳情另猜一次 correlation id。 */
export interface IvHistoryDiagnostics {
  correlation_id: string;
  events: DiagnosticEvent[];
}

/** Exact contract 的身份（HIVT-02／#153，spec #151 §1）——underlying／
 *  expiration／strike／option_type 四項，不同其中任何一項就是不同的
 *  合約，不同的歷史序列。 */
export interface ContractIdentity {
  underlying: string;
  expiration: string;
  strike: number;
  option_type: string;
  contract_symbol: string;
}

/** 這張合約單日的市場 IV。`iv` 為 `null`＝vendor 對這天沒有值（缺席
 *  觀測，不是 0）。`low_confidence`＝這天距到期日少於後端具名門檻
 *  （近到期反解病態，HIVR-08／#167）——純資訊品質標記，這個點依然
 *  在序列裡、依然餵進統計量，不影響 ranking／filtering／candidate
 *  selection。 */
export interface IvTrendPoint {
  date: string;
  iv: number | null;
  low_confidence: boolean;
}

/** 統計量序列上的一天（moving average／Bollinger 上下界，HIVT-03／
 *  #154）。`value` 為 `null`＝那天視窗內觀測數不足
 *  `IV_TREND_MIN_OBSERVATIONS_FOR_BANDS`，回報 unavailable——不是沒有
 *  資料，是這個統計量在那天不成立。 */
export interface IvTrendStatPoint {
  date: string;
  value: number | null;
}

/**
 * 一隻腳（買腿或賣腿）的完整 exact-contract 歷史 IV（HIVT-02／03／
 * #153／#154，spec #151 §4）——原始序列＋統計量套組。
 *
 * `current_percentile`／`current_zscore`／`delta_4w` 個別可能是
 * `null`：percentile 只在完全沒有歷史觀測時才會是 `null`（無最低門檻）；
 * `current_zscore` 在視窗觀測數不足 `IV_TREND_MIN_OBSERVATIONS_FOR_
 * BANDS` 時是 `null`；`delta_4w` 在 `[today-42d, today-21d]` 基準窗內
 * 沒有觀測時是 `null`。三者互不影響彼此，也不影響 `points` 本身。
 */
export interface LegHistoricalIv {
  contract: ContractIdentity;
  points: IvTrendPoint[];
  moving_average: IvTrendStatPoint[];
  bollinger_upper: IvTrendStatPoint[];
  bollinger_lower: IvTrendStatPoint[];
  current_percentile: number | null;
  current_zscore: number | null;
  delta_4w: number | null;
  observation_count: number;
  history_span_days: number;
  lookback_days_config: number;
  status: IvHistoryStatus;
  note: string | null;
}

/** 單腳候選（Long Call／Put）只有 `buy`；Vertical Spread 兩腿都有
 *  （HIVT-02／#153，spec #151 §4：單腳的 `sell` 整個省略這個 key，
 *  不是設成 `null`）。 */
export interface IvHistoryLegs {
  buy: LegHistoricalIv;
  sell?: LegHistoricalIv;
}

/** Spread IV Gap 序列上的一天（SIG-01／#172，spec #171）。命名鎖死
 *  ——`{date, gap}`，不是 `{date, iv}` 也不是 `{date, value}`。`gap`
 *  永遠是 `number`，絕不是 `null`：只有兩腿同一天都有值才會產生這一筆
 *  observation，任一腿缺席那天整筆不存在，不是留一筆 `gap: null`。 */
export interface SpreadGapPoint {
  date: string;
  gap: number;
}

/** `spread_gap.delta_4w_ratio` 的四態 guardrail 狀態（SIG-01／#172）：
 *  `"ok"` 才有非 null 的 `delta_4w_ratio`；其餘三態 `delta_4w_ratio`
 *  恆為 `null`，`delta_4w`（絕對值 vol-point）不受影響、四態都正常
 *  顯示。 */
export type SpreadGapDeltaStatus =
  "ok" | "no_baseline" | "near_zero_base" | "sign_flip";

/**
 * Vertical Spread 候選的 Spread IV Gap 完整資料（SIG-01／#172，spec
 * #171）——Sell 腿 reconstructed IV − Buy 腿 reconstructed IV，只保留
 * 兩腿同一天都有值的觀測。只要候選有賣腿這個 key 就一定存在，即使
 * `observation_count` 是 0（兩腿目前沒有任何重疊有效觀測）——那種情況
 * 下 `points`／`moving_average`／`bollinger_upper`／`bollinger_lower`
 * 是空陣列，`current_percentile`／`delta_4w`／`delta_4w_ratio` 是
 * `null`，`delta_4w_status` 是 `"no_baseline"`，`shared_history_span_
 * days` 是 0——形狀永遠完整，前端據此渲染 unavailable 狀態而不是整段
 * 隱藏（SIG-03／#174）。
 *
 * `points[-1]`（依 date 嚴格遞增排序後的最後一筆）是「目前 IV Gap
 * 現值」的正式資料來源，不是碰巧依賴目前的排序。
 *
 * 跟既有 `LegHistoricalIv` 的刻意契約差異：不含 `current_zscore`；不含
 * `status`／`note`；不含 `rolling_window_days`（施工前最終裁示：前端
 * 不需要讀這個值）；涵蓋時間欄位叫 `shared_history_span_days`，不是
 * `history_span_days`——那個名稱專屬既有 leg 欄位，語意不同，不得混用。
 */
export interface SpreadGap {
  points: SpreadGapPoint[];
  moving_average: IvTrendStatPoint[];
  bollinger_upper: IvTrendStatPoint[];
  bollinger_lower: IvTrendStatPoint[];
  current_percentile: number | null;
  delta_4w: number | null;
  delta_4w_ratio: number | null;
  delta_4w_status: SpreadGapDeltaStatus;
  observation_count: number;
  shared_history_span_days: number;
}

export interface IvHistoryView {
  candidate_key: string;
  status: IvHistoryStatus;
  /** Normalized Skew 自己的一年走勢圖資料（HIVT-04／#155：欄位改名，
   *  子欄位窄化，計算本身完全未變）。 */
  normalized_skew_points: NormalizedSkewPoint[];
  /** HIVT-04（#155）後只剩 `normalized_skew` 一項——買／賣腿的 reanchored
   *  次要顯示已被 `legs` 取代。 */
  metrics: { normalized_skew: IvFieldMetric };
  /** 這個 symbol 已經累積了幾天觀測（progressive backfill 的進度，
   *  Normalized Skew 這條 (tenor,delta) 家族路徑專用）。 */
  observations: number;
  /** 只在 `status` 不是 `ok` 時有值，說明今天的 backfill 遇到什麼——
   *  與要不要顯示 percentile 無關，那從來就只看各欄位自己的 `count`。 */
  note: string | null;
  diagnostics: IvHistoryDiagnostics;
  /** exact-contract 家族（HIVT-02／03／#153／#154）——跟上面的
   *  Normalized Skew 家族資料語意完全獨立。 */
  legs: IvHistoryLegs;
  /** Spread IV Gap（SIG-01／#172）：只要候選有賣腿就一定存在這個 key，
   *  單腳候選整個省略（不是設成 `undefined` 以外的假值）——跟 `legs.
   *  sell` 同一種「key 存在與否即結構性事實」的慣例。 */
  spread_gap?: SpreadGap;
  /** T11（#194，兩段式補建 P3-a）：Legacy (tenor,delta) 家族今天還沒
   *  補建過一批——`true` 時畫面該顯示「歷史資料補建中」並呼叫
   *  `ivHistoryBackfill()`，完成後重打一次這個端點取得補全後的資料。
   *  Exact-Contract 家族（`legs`／`spread_gap`）不受這個欄位影響，
   *  已經是這個回應裡最新的資料。 */
  backfill_pending: boolean;
}

export function ivHistory(
  scenarioId: string,
  candidateKey: string,
  signal?: AbortSignal,
): Promise<IvHistoryView> {
  return request<IvHistoryView>(
    `/api/scenarios/${encodeURIComponent(scenarioId)}/iv-history`
    + `?candidate_key=${encodeURIComponent(candidateKey)}`,
    { signal },
  );
}

export interface IvHistoryBackfillResult {
  outcome: string;
  note: string | null;
  diagnostics: IvHistoryDiagnostics;
}

/** T11（#194，兩段式補建 P3-a）：Legacy 家族冷 backfill 的獨立觸發
 *  端點——`ivHistory()` 不再同步跑這件事，只回報 `backfill_pending`。
 *  呼叫這裡完成後，重打一次 `ivHistory()` 就能看到補全後的資料。 */
export function ivHistoryBackfill(
  scenarioId: string,
  candidateKey: string,
  signal?: AbortSignal,
): Promise<IvHistoryBackfillResult> {
  return request<IvHistoryBackfillResult>(
    `/api/scenarios/${encodeURIComponent(scenarioId)}/iv-history/backfill`
    + `?candidate_key=${encodeURIComponent(candidateKey)}`,
    { method: "POST", signal },
  );
}

// ---------- Application diagnostics（DG-02／#145，畫面見 DG-06／#149） ----------

/** 近期診斷事件，最新在最上——沒有 pagination，`limit` 就是能看到的上限。 */
export function getDiagnostics(limit = 50): Promise<DiagnosticEvent[]> {
  return request<DiagnosticEvent[]>(
    `/api/diagnostics?limit=${encodeURIComponent(String(limit))}`);
}

/** 清空，回傳清掉的筆數——呼叫端據此更新畫面，不必再打一次 GET。 */
export function clearDiagnostics(): Promise<{ cleared: number }> {
  return request<{ cleared: number }>("/api/diagnostics", { method: "DELETE" });
}

// ---------- 機會頁「我的關注」（V3-02／#411） ----------

/** 關注清單的一檔。`consensus` 是共識快取裡的資料（形狀同共識清單項目）；
 *  分析師資料來源沒設定時是 `null`。關注不受共識門檻限制：`gate` 只是參考。 */
export interface WatchlistItem {
  symbol: string;
  added_at: string | null;
  /** S&P 500 成分股才有公司名稱。 */
  name: string | null;
  in_sp500: boolean;
  /** 在每日更新範圍裡（加入後一定是；範圍已滿時加不進來）。 */
  in_refresh_scope: boolean;
  consensus: ConsensusItem | null;
}

export interface WatchlistResponse {
  items: WatchlistItem[];
  limit: number;
  source: { configured: boolean; name: string | null; is_fixture: boolean };
  /** 只有「新增」的回應才有（V3.1-T0／#430）：缺的資料補得怎麼樣。 */
  auto_fill?: import("./autoFill").AutoFillResult;
}

export interface WatchSuggestion {
  symbol: string;
  name: string;
  in_sp500: boolean;
}

export function getWatchlist(signal?: AbortSignal): Promise<WatchlistResponse> {
  return request<WatchlistResponse>("/api/opportunity/watchlist", { signal });
}

/** 格式不對、超過每人上限或全站更新範圍已滿時丟 `ApiError`（訊息可直接顯示）。 */
export function addToWatchlist(symbol: string): Promise<WatchlistResponse> {
  return request<WatchlistResponse>("/api/opportunity/watchlist", POST_JSON({ symbol }));
}

export function removeFromWatchlist(symbol: string): Promise<WatchlistResponse> {
  return request<WatchlistResponse>(
    `/api/opportunity/watchlist/${encodeURIComponent(symbol)}`, { method: "DELETE" });
}

export function suggestWatchSymbols(
  q: string, signal?: AbortSignal,
): Promise<{ items: WatchSuggestion[] }> {
  return request<{ items: WatchSuggestion[] }>(
    `/api/opportunity/watchlist/suggest?q=${encodeURIComponent(q)}`, { signal });
}

// ---------- 機會頁排行榜（V3-04／#413） ----------
// 形狀以 `contracts/opportunity_leaderboard_sample.json` 為準。

/** 結果的狀態（V3.1-T2／#423：沒有依日期判定的「過期」）：已完成、計算中、待計算、失敗、
 *  待重新分析（算結果時的輸入與現在不同）、報價不足、無合格策略、無法計算。 */
export type AnalysisStatus =
  | "done" | "queued" | "pending" | "failed" | "needs_reanalysis" | "quote_insufficient"
  | "no_candidates" | "unavailable"
  /** V3.1-T13（#434）：沒有完整舊結果時，這次只算完一部分——可看、不排名、不算有效完成。 */
  | "partial";

/** 五種時間，各自獨立、不互相冒充（V3.1-T2／#423）。ISO 字串（日期型的是 YYYY-MM-DD），
 *  沒有值就是 `null`。`option_quote_time` 多半是 `null`＝「選擇權報價時間未知」：不得用股票現價
 *  時間、最後成交時間或抓取時間填入。 */
export interface DataTimes {
  /** 分析師目標價發布日：最新一筆與中位數（來自共識，不是抓取日）。 */
  target_published_latest: string | null;
  target_published_median: string | null;
  /** 股票（標的）現價的時間戳。 */
  spot_time: string | null;
  /** 選擇權合約 bid／ask 報價的實際時間。 */
  option_quote_time: string | null;
  /** 向上游抓取的時間（不是任何一種行情時間）。 */
  fetched_at: string | null;
  /** 引擎算完、結果寫入的時間。 */
  computed_at: string | null;
}

/** 結果相對最近一個常規時段的標示，只依選擇權報價時間（`market_session.recency`）。 */
export type Recency = "latest_session" | "last_valid" | "older" | "unknown";

/** 最近一次沒有成功的更新嘗試；舊結果與它的五種時間不受影響。 */
export interface LastAttempt {
  at: string | null;
  /** `timed_out`（V3.1-T13／#434）：有策略沒算完，沿用了上一份完整結果。 */
  status: "failed" | "quote_insufficient" | "timed_out";
  error: string | null;
  next_retry_at: string | null;
}

/** 沒有最佳策略的原因（V3.1-T3／#424；#428 加上計算逾時）：五種各自獨立，不混成「無合格策略」。 */
export type FamilyStatusCode =
  | "expiry_insufficient" | "no_profitable_strategy" | "direction_unclear"
  | "no_candidates" | "timed_out";

export interface FamilyStatus {
  code: FamilyStatusCode;
  label: string;
  message: string;
}

/** 每筆結果存的方向依據：所用現價、平均目標價、方向、目標漲跌幅（小數，0.2＝20%）。
 *  `flipped`＝同一個平均目標價下，方向和上一次完成的分析不同（只標示，照常排名）。 */
export interface DirectionInfo {
  direction: "bullish" | "bearish" | "flat" | null;
  spot: number | null;
  target_price: number | null;
  target_move: number | null;
  flipped: boolean;
}

/** 一檔股票在一個策略類型下的結果。 */
export interface FamilyView {
  best: OpportunityRow | null;
  partial_best?: OpportunityRow | null;
  kept: number;
  result_state?: string;
  valid_completion: boolean;
  family_status?: FamilyStatus | null;
  /** 有結果、但當時根本沒算這一類（舊結果）：只在這種情形出現。 */
  not_computed?: boolean;
}

export type LeaderboardEntry = {
  symbol: string;
  name: string | null;
  status: AnalysisStatus;
  /** 該策略類型的最佳策略；沒有結果時 `null`。 */
  best: OpportunityRow | null;
  /** V3.5（#495）：全部啟用類型各自的結果（同一筆分析記錄）。 */
  by_family?: Record<string, FamilyView>;
  /** V3.1-T13（#434）：部分完成時已算完的最佳策略（只供查看，**不排名**）。 */
  partial_best?: OpportunityRow | null;
  /** 引擎在基準到期日保留的合格候選數。 */
  kept: number;
  computed_at: string | null;
  /** 抓取時間（舊欄位名，值是**抓取時間**，不是行情時間）。 */
  chain_as_of: string | null;
  chain_source: string | null;
  times: DataTimes;
  last_attempt: LastAttempt | null;
  recency: Recency;
  /** 這一列在統一狀態目錄裡的代碼（V3.1-T9／#428）：有最佳策略＝已完成；沒有時是該策略類型自己
   *  的獨立原因（到期日不足／無正報酬／方向不明確／沒有合格策略／計算逾時）；其餘是記錄狀態。 */
  result_state?: string;
  /** 這個狀態是否算「有效完成」（狀態目錄，#425 的完成率用）。 */
  valid_completion: boolean;
  error: string | null;
  consensus: (OpportunityRow["consensus"]) | null;
  /** 我的關注：`{picks_rank: {family: 名次}}`；系統推薦：`{watched: true}`。 */
  other_section: { picks_rank?: Record<string, number>; watched?: boolean } | null;
  /** 這個策略類型沒有最佳策略的獨立原因（有最佳策略時 `null`）。 */
  family_status?: FamilyStatus | null;
  /** 同 `FamilyView.not_computed`（這張排行榜所屬那一類）。 */
  not_computed?: boolean;
  direction?: DirectionInfo | null;
} & SingleState;

/**
 * V3.2（#443）：這一檔共識與策略的版本關係與排名資格（後端判定，前端只顯示、不重判）。
 * - `consistent`：策略依據的共識版本＝已發布版本，正常排名；
 * - `stale_strategy`：策略為上一版（版本不同或未知），舊收益率照原始依據顯示、不排名；
 * - `not_analyzed`：已發布共識但還沒有策略結果；`update_failed`：最近一次更新失敗、保留上一份有效結果；
 * - `no_consensus`：連已發布的共識都還沒有。
 */
export type SingleStateCode =
  "consistent" | "stale_strategy" | "not_analyzed" | "update_failed" | "no_consensus";

export interface SingleState {
  state?: SingleStateCode;
  version_match?: boolean | null;
  rank_eligible?: boolean;
  published_snapshot_id?: string | null;
  strategy_snapshot_id?: string | null;
  /** 策略實際計算用的目標價與月份（結果本身保存的值；沒保存＝`null`，畫面寫「原計算目標價未記錄」）。 */
  strategy_target_price?: number | null;
  strategy_target_month?: string | null;
}

export interface LeaderboardBoard {
  entries: LeaderboardEntry[];
  total: number;
  offset: number;
  limit: number | null;
}

export interface LeaderboardSection {
  boards: Record<string, LeaderboardBoard>;
  symbols: string[];
}

/** V3.3-C（#449）：排行榜每一列的精簡 Trend Chart 資料——隨排行榜同一次回應批次帶回（目前分頁的列），
 *  與列同一個已發布共識版本（`snapshot_id`）。序列只帶畫圖要的欄位，數值與展開明細逐點相同。 */
export interface RowTrend {
  snapshot_id: string;
  as_of: string | null;
  current: { dispersion: number | null; as_of: string | null };
  series: { on: string; dispersion: number | null; qualified: boolean }[];
  pr_threshold: { dispersion: number | null; inclusive: boolean; all_pass: boolean } | null;
  valid_months: number;
}

export interface LeaderboardResponse {
  families: string[];
  sort: string;
  direction?: "asc" | "desc";
  sort_options: { id: string; label: string }[];
  scope_note: string;
  source: { configured: boolean; name: string | null; is_fixture: boolean };
  message?: string;
  trading_day?: string;
  /** 美東現在是不是常規交易時段（只看時鐘，不是資料時間；假日以平日近似）。 */
  market_open?: boolean;
  thresholds?: { percentile_max: number; dispersion_max: number };
  /** V3.1-T8（#425）：最近一次**已發布**的掃描（排行榜頂端標示用）；從沒掃描過是 `null`。 */
  scan?: ScanView | null;
  watch: LeaderboardSection;
  picks: LeaderboardSection;
  /** V3.3-C（#449）：目前分頁每一列的 Trend Chart 資料（代號 → 資料）；沒有資料的列不在裡面。 */
  trends?: Record<string, RowTrend>;
}

export type LeaderboardDetail = {
  symbol: string;
  name: string | null;
  family: string;
  status: AnalysisStatus;
  rows: OpportunityRow[];
  /** V3.5（#495）：全部啟用類型的合格候選（同一次讀取）。 */
  by_family?: Record<string, { rows: OpportunityRow[]; kept: number; family_status?: FamilyStatus | null }>;
  shown: number;
  kept: number;
  scope_note: string;
  computed_at: string | null;
  chain_as_of: string | null;
  chain_source: string | null;
  times: DataTimes;
  last_attempt: LastAttempt | null;
  recency: Recency;
  market_open?: boolean;
  error: string | null;
  no_candidates: { message?: string } | null;
  family_status?: FamilyStatus | null;
  direction?: DirectionInfo | null;
  /** 分析師資料來源（與排行榜頁首同一份）。 */
  analyst_source: { configured: boolean; name: string | null; is_fixture: boolean };
  /** V3.1-T16（#437）：第一層共識明細（同一個已發布版本、同一次讀取）。舊版回應沒有。 */
  consensus_detail?: OpportunityConsensusDetail;
  consensus: {
    status: string; as_of: string | null; n_analysts: number; mean: number | null;
    dispersion: number | null; percentile: number | null; coverage: string | null;
    reasons: string[]; gate: ConsensusItem["gate"];
    price?: number | null; price_date?: string | null;
    target_upside_pct?: number | null; target_upside_reason?: string | null;
  } | null;
} & SingleState;

export function getLeaderboard(
  params: { families?: string[]; sort?: string; direction?: string; offset?: number; limit?: number },
  signal?: AbortSignal,
): Promise<LeaderboardResponse> {
  const q = new URLSearchParams();
  if (params.families) q.set("families", params.families.join(","));
  if (params.sort) q.set("sort", params.sort);
  if (params.direction) q.set("direction", params.direction);
  if (params.offset !== undefined) q.set("offset", String(params.offset));
  if (params.limit !== undefined) q.set("limit", String(params.limit));
  const qs = q.toString();
  return request<LeaderboardResponse>(`/api/opportunity/leaderboard${qs ? `?${qs}` : ""}`,
                                      { signal });
}

// ---- 手動全量掃描（V3.1-T8／#425）----

export type ScanStatus = "running" | "interrupted" | "complete" | "partial" | "abandoned";
export type ScanStep = "analyst" | "options" | "done";

export interface ScanMetrics {
  analyst: { total: number; done: number; failed: number; rate: number | null };
  options: {
    population: number; valid: number; rate: number | null;
    /** 分析師資料尚未全部更新：推薦母體還沒確定，選擇權有效分析完成率暫以現有資料計算。 */
    provisional: boolean;
    items_total: number; items_done: number; pending: number;
    by_state: Record<string, number>;
  };
  analyst_incomplete: boolean;
  updated?: number;
  reused?: number;
}

export interface ScanView {
  /** V3.5（#481）：這個掃描的模式——`quotes`＝刷新行情、`analyst`＝分析師資料更新、`full`＝舊的一律重抓。 */
  mode?: "quotes" | "analyst" | "full";
  /** 誰發起的：`auto`＝系統依排程的分析師資料更新（手動「刷新行情」會讓它讓路）。舊後端沒有這欄。 */
  trigger?: "auto" | "manual";
  scan_id: string;
  scope: "all" | "watch";
  status: ScanStatus;
  step: ScanStep;
  step_number: number | null;
  steps_total: number;
  step_label: string | null;
  started_at: string;
  updated_at: string;
  published_at: string | null;
  finished_at: string | null;
  elapsed_seconds: number;
  interrupt: {
    reason: string | null; label: string | null; resume_at: string | null;
    /** V3.3-A（#447）：補充說明（例如「另一個更新正在執行」時，執行鎖最晚何時自動釋放）；沒有就是 null。 */
    message?: string | null;
    /** V3.4-A（#452）：背景模式下，額度／限流類中斷會在恢復時間之後自動續跑。 */
    auto_resume?: boolean;
  } | null;
  /** V3.4-A（#452）：誰在推進這個掃描——`background`＝後端的背景任務（離開頁面、關閉瀏覽器都繼續）；
   *  `client`＝沒有可用的 Queue 時退回的前端驅動（V3.3 行為，離頁就停）。 */
  driver?: "background" | "client";
  /** 掃描進度區的相位（六種狀態＋前端驅動／舊版中斷）。 */
  phase?: ScanPhase;
  /** 背景任務的喚醒資訊（只有 `driver === "background"` 才有）。 */
  wake?: {
    next_at: string | null; last_at: string | null; overdue: boolean;
    retry: { n: number; max: number; at: string | null };
  } | null;
  metrics: ScanMetrics;
  cooling: { count: number; earliest: string | null };
  can_continue: boolean;
  banner: { kind: "complete" | "partial" | "incomplete"; label: string } | null;
  /** V3.2（#443）：V3.2 形狀的掃描；`legacy`＝V3.1 形狀的未完成掃描（繼續時一次性轉換、已完成的不重抓）。 */
  v2?: boolean;
  legacy?: boolean;
  converted_from?: string | null;
  /** 每種工作的進度與被擋住的原因（只在還沒恢復時才有 `block`）。 */
  work?: {
    analyst: { total: number; done: number; failed: number; remaining: number;
               finished: boolean; block: ScanBlock | null };
    options: { selected: number; filtered: number; done: number; valid: number;
               pending: number; cooling: number; block: ScanBlock | null };
  };
  /** 已發布的成果：共識已發布的檔數、已有有效策略的檔數（逐檔發布，隨進度增加）。 */
  published?: { consensus: number; strategies: number };
  /** 尚待處理的檔數（分析師資料還沒更新的＋選擇權待辦）。 */
  pending?: number;
}

/** V3.4-A（#452）：背景掃描中／等待每日額度恢復／等待上游限流解除／手動暫停／異常中斷（含自動重試中）／掃描完成，
 *  另有前端驅動（沒有 Queue）與舊版中斷（等人按繼續）。 */
export type ScanPhase =
  | "background_running" | "waiting_budget" | "waiting_rate_limit" | "paused" | "retrying"
  | "interrupted_error" | "complete" | "abandoned" | "client_running" | "interrupted";

export interface ScanBlock {
  reason: string;
  label: string | null;
  resume_at: string | null;
  message: string | null;
}

export interface ScanBudget {
  /** 程式內以 `time.process_time()` 量測的 CPU 秒數——**不是** Vercel 計費的 Active CPU。 */
  used: number;
  budget: number;
  over_budget: boolean;
  budget_day: string;
  resume_at: string | null;
  label: string;
}

export interface ScanStateResponse {
  scan: ScanView | null;
  last_published: ScanView | null;
  budget: ScanBudget;
  market_open: boolean;
  can_start: boolean;
  source: { configured: boolean; name: string | null; is_fixture: boolean };
}

export interface ScanBatchResponse {
  scan: ScanView | null;
  budget: ScanBudget;
  market_open: boolean;
  stopped_reason: string | null;
  message: string | null;
  done: boolean;
}

/** 掃描進度（0 上游請求，只讀資料庫）。 */
export function getScanState(signal?: AbortSignal): Promise<ScanStateResponse> {
  return request<ScanStateResponse>("/api/opportunity/scan", { signal });
}

/** V3.5（#481）掃描模式：`quotes`＝「刷新行情」（用已保存的共識，只更新股價與選擇權行情、重算策略）；
 *  `analyst`＝「分析師資料更新」（更新共識與入選，不抓選擇權行情）；`full`＝V3.4 以前的「一律重抓」。 */
export type ScanMode = "quotes" | "analyst" | "full";

/** 「刷新行情」（預設）或「分析師資料更新」：開一個新掃描（新 id）並處理第一批。`abandonScanId`：先放棄
 *  那個未完成的掃描（使用者已確認）。已有未完成掃描時後端回 409（`stage: scan_open`）。 */
export function startScan(
  scope: "all" | "watch", abandonScanId?: string, signal?: AbortSignal, mode: ScanMode = "quotes",
): Promise<ScanBatchResponse> {
  return request<ScanBatchResponse>("/api/opportunity/scan", {
    ...POST_JSON({ scope, mode, ...(abandonScanId ? { abandon_scan_id: abandonScanId } : {}) }),
    signal,
  });
}

/** 「繼續上次掃描」：接續同一個掃描，只處理剩餘待辦（已完成的股票 0 次重抓、0 次重算）。 */
export function continueScan(scanId: string, signal?: AbortSignal): Promise<ScanBatchResponse> {
  return request<ScanBatchResponse>("/api/opportunity/scan", {
    ...POST_JSON({ scan_id: scanId }), signal,
  });
}

/** V3.4-A（#452）：手動暫停背景掃描——不再喚醒，進度與已發布成果都保留；之後由「繼續上次掃描」接續。 */
export function pauseScan(scanId: string, signal?: AbortSignal): Promise<ScanBatchResponse> {
  return request<ScanBatchResponse>("/api/opportunity/scan/pause", {
    ...POST_JSON({ scan_id: scanId }), signal,
  });
}

/** 放棄未完成的掃描：暫存結果不發布，已發布的排行榜不變。 */
export function abandonScan(scanId: string, signal?: AbortSignal): Promise<{
  scan: ScanView | null; last_published: ScanView | null;
}> {
  return request("/api/opportunity/scan/abandon", { ...POST_JSON({ scan_id: scanId }), signal });
}

export function getLeaderboardDetail(
  symbol: string, family: string, signal?: AbortSignal,
): Promise<LeaderboardDetail> {
  return request<LeaderboardDetail>(
    `/api/opportunity/leaderboard/${encodeURIComponent(symbol)}?family=${encodeURIComponent(family)}`,
    { signal });
}
