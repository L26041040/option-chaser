/**
 * 劇本詳細頁（MVP V3／#103，資訊階層依 spec #102 決策 A 重整；OG-10／
 * #327 起手機版整頁順序依 artifact「Mobile 劇本詳細」板重排，桌面版
 * 這份順序描述與 `DesktopDetailBody` 自己的檔頭各自獨立維護）：
 *
 * SW-10（#340，Owner 真機驗收）跟進：原本「共用、`isDesktop` 分流之前
 * 兩邊都渲染」的 `ScenarioContext`（劇本設定卡）與 `Summary`（摘要卡）
 * 已整段刪除——這兩張卡跟手機版 `MobileHero`／桌面版 `<header
 * className="toolbar">` 身分列（OG-06／#321、SW-05／#337）逐項比對後
 * 全部重複：標的／方向／目標價／目標年月／候選身分／劇本報酬／現價／
 * 資料時間／資料來源兩處都讀同一份既有欄位、同一套格式化函式，過去
 * 稱之為「刻意的重複呈現，不是資料來源分裂」——Owner 真機驗收後裁示
 * 這種重複本身就是問題，不要同一批資料在頁面上出現兩次。兩張卡僅有
 * 的獨有欄位（啟用的策略類型；最高／最低）已分別搬進 `MobileHero`
 * 與桌面身分列的 `detail-identity-meta`；候選池過少警語在查看 baseline
 * 到期日時本來就會被下面 `FamilyTabs`／`ExpiryStructure` 自己的同一句
 * 提示覆蓋，不需要另外保留一份。
 *
 * **手機分支**（OG-10／#327 引入，SW-10／#340 調整順序）：劇本主圖
 * （常駐 Heatmap＋三價位階梯，跨 family 冠軍）→ Family tabs／到期日
 * chip／排名表（`FamilyTabs`，含既有「就地展開候選看 Heatmap」native
 * `<details>` 機制不動）→ 進場面板（逐腿最差價＋Payoff／Greeks 摘要，
 * 同一組冠軍）→ Historical IV → Spread 淨成本走勢／原始資料（兩張
 * 收合卡）。SW-10 把劇本主圖移回排名表之前——OG-10 當時的順序依據
 * 是已退休的 Obsidian Gold artifact，不是 Seed Warm Direction A，
 * Owner 真機驗收後裁示手機第二眼就該看到 Heatmap，不是排名列表。
 *
 * **桌面分支**：`DesktopDetailBody`（OG-06／#321 起的三欄外殼），順序
 * 見該檔案自己的檔頭。
 *
 * 資料只從 `GET /api/scenarios/{id}` 來，畫面上每個數字都是引擎算好的：
 * 現價與所需漲幅在 `meta`、目標在 `params`、報酬矩陣在候選的 `matrix`。
 * 格式化在 `./detail` 與 `./heatmap` 的純函式裡，這一層只做編排。
 *
 * T11（#229，Initial V2）：摘要卡與主圖固定顯示**跨 family 冠軍**
 * （`family.ts::championCandidate`，CONTEXT.md「Per-family
 * Representative」／「Family Tab」兩節記錄的口徑升級），不隨
 * `FamilyTabs` 的分頁切換而改變——沿用既有「主圖就是主圖，不跟著別處
 * 的互動改變」原則（QA1-06 對到期日切換的裁示，這裡延伸到 family 這個
 * 新維度）。單一 family 的既有劇本（Initial V2 之前建立的全部劇本）
 * 冠軍恆等於該 family 唯一候選，畫面逐位元不變。
 *
 * 舊「Long Call 追平價格」獨立區塊已依 spec 決策 E 移除（Crossover
 * Boundary 後續票將取代它）：後端序列化欄位與計算函式維持不動，僅供
 * migration／regression 測試使用，不在本頁任何位置渲染。
 */
import { useEffect, useState } from "react";

import { PositionSensitivity, RiskPayoff, Row } from "./AnalysisReport";
import DesktopDetailBody from "./DesktopDetail";
import FamilyTabs from "./FamilyTabs";
import IvHistory from "./IvHistory";
import Heatmap from "./Heatmap";
import PriceLadder from "./PriceLadder";
import RawData from "./RawData";
import OriginRecommendation from "./ScenarioOrigin";
import StockLogo from "./StockLogo";
import {
  legQuantityPrefix, legSide,
  type AnalysisView,
  type Candidate,
  type RefreshFailure,
  type ScenarioDetail as Detail,
} from "./api";
import { directionLabel, formatMove } from "./detail";
import { championCandidate, FAMILY_LABELS, familyOf } from "./family";
import { heatmapProps } from "./heatmap";
import { getScenarioCached } from "./fetchCache";
import {
  directionTagClass, failureLabel, formatAnalyzedAt, formatDaysLeft, formatReturn,
  hasPriceRange, isRetryDisabledByRateLimit, money, moneyOrDash, rateLimitCountdownText,
  rateLimitHeadline, type DirectionTag,
} from "./scenarios";
import { perContract } from "./contractUnits";
import { OPTION_QUOTE_UNKNOWN } from "./dataTimes";
import { useCountdownSeconds } from "./useCountdown";
import { useIsDesktop } from "./useIsDesktop";

/**
 * OG-06（#321）身分列方向 tag：`view.direction` 是後端算好的既有欄位
 * （`option_chaser/store.py::serialize_result()`，字面值與
 * `scenarios.ts::DirectionTag` 三態相同），這裡窄化型別才能重用既有
 * `directionTagClass()`（`.tag.up`／`.down`／`.flat`），不新增第二份
 * 「看漲／看跌／持平對應什麼顏色」規則——跟 `ScenarioList.tsx` 的
 * `deriveDirectionTag()` 是不同的事：那裡是清單列沒有這個欄位、只能
 * 前端衍生；這裡是引擎已經給了值，只是型別是寬鬆的 `string`，需要
 * 窄化成 `DirectionTag` 才能餵給共用的顏色對照函式。未知代碼（理論上
 * 不會發生）與 `undefined`（尚未分析）一律當「持平」處理，不猜方向。
 */
function narrowDirectionTag(direction: string | undefined): DirectionTag {
  return direction === "bullish" || direction === "bearish" ? direction : "flat";
}

/**
 * `/code-review` Standards 軸跟進：桌面身分列（OG-06／#321）與 SW-06
 * 新增的手機 `MobileHero` 各自組出同一顆方向 pill，`className`／子節點
 * 完全同一句拼法——抽成這個小元件讓兩處只有一份渲染邏輯，不是兩份
 * 各自維護、以後改一邊漏了另一邊。 */
function DirectionTag({ direction }: { direction: string | undefined }) {
  return (
    <span className={`tag ${directionTagClass(narrowDirectionTag(direction))}`}>
      {directionLabel(direction)}
    </span>
  );
}

/**
 * 摘要格線裡的一格：標籤在上、數字在下。跟站上其他地方的 `.row`
 * （label／value 左右對開、佔滿整行）刻意不同——上下疊放才排得進
 * 兩欄／四欄格線，一行塞得下兩到四項，這正是把頂部高度壓下來的關鍵。
 */
function Stat({ label, children }: { label: string; children: React.ReactNode }) {
  return (
    <div className="stat">
      <span className="stat-label">{label}</span>
      <span className="stat-value">{children}</span>
    </div>
  );
}

/**
 * Historical IV Position 的結構化插槽（spec #102 決策 A／B，#111 待
 * 施工）：只占這個位置，內容由後續 IV History 票填入。功能上線前不得
 * 渲染任何可見 UI——不是空卡片、不是「Coming Soon」、不是灰階
 * placeholder，就是不輸出任何 DOM 節點。
 */

/**
 * Payoff Heatmap（spec #102 決策 A）：候選身分、名次、目標報酬與候選池
 * 過少警語已搬到上方的「基準候選」區塊——這裡只剩圖本身。
 */
function Chart({ view, candidate }: { view: AnalysisView; candidate: Candidate | null }) {
  if (!candidate) {
    return (
      <section className="card">
        <h2 className="section-title">劇本主圖</h2>
        {/* 不拿別期的第 1 名冒充——那會在標著 baseline 到期日的地方顯示
            另一個到期日的候選（附錄A10.2 的既有邊界）。 */}
        <p className="caption">無合格候選</p>
      </section>
    );
  }
  return (
    <section className="card">
      <h2 className="section-title">劇本主圖</h2>
      {/* Crossover Boundary（#116）：只有 Spread 候選（兩條腿）有這個
          概念——單腿候選（買腿本身就是持倉，沒有「跟自己比較」的
          Crossover 概念）刻意不傳這個 prop，讓 `Heatmap` 完全不渲染
          相關區塊，不是渲染成「缺席」。 */}
      <Heatmap {...heatmapProps(view, candidate)} />
      {/* OG-10（#327）：手機版之前一直沒有渲染三價位階梯（桌面
          OG-06／#321 起才第一次真的畫出這個既有欄位）——同一張卡、
          Heatmap 正下方，跟桌面中央欄 Heatmap＋PriceLadder 同一個
          相對位置，不是另外開一張卡。 */}
      <PriceLadder points={candidate.price_ladder ?? []} />
    </section>
  );
}

/**
 * 進場面板（OG-10／#327，artifact「進場 · 最差成交口徑」卡）：手機版
 * 沒有桌面 OG-07 那種右欄分頁介面（進場／Payoff／Greeks／報告四個
 * tab），把 Entry／Payoff／Greeks 三塊內容攤平成同一張連續捲動的卡片
 * ——逐腿最差成交價的格式化沿用桌面 `DesktopDetail.tsx::EntryTab` 同一句
 * `${legSide(leg)} ${legQuantityPrefix(leg)}${leg.strike}`（順序也對齊：
 * 逐腿列在前、淨成本在後），Payoff／Greeks 兩段直接重用
 * `AnalysisReport.tsx` 既有 export 的 `RiskPayoff`／`PositionSensitivity`
 * （跟桌面 `PayoffTab`／`GreeksTab` 同一份純函式），不重新發明第二套
 * 格式化規則或另外算一次 Max Profit／Breakeven／Greeks（那些既有的
 * 策略分支——例如 Butterfly 不對稱獲利區間、CLOSEOUT-004 的「$X 以上」
 * 寫法——只有一份實作，這裡繼續共用）。
 *
 * `/code-review` Standards 軸跟進：這裡只印「最差成交會用到的那一邊」
 * 一個數字，不像 `EntryTab` 逐腿雙邊 Bid／Ask／IV／過寬與陳舊報價警示
 * 都印——跟 artifact「進場 · 最差成交口徑」卡本身的版位一致（也只有
 * 單邊價格）。SW-10（#340，Owner 真機驗收）跟進：這兩項警示原本在
 * 收合就看得到的排名列上以 ⚠／🚩 徽章常駐顯示，Owner 點名「幾乎每筆
 * 都有，已失去資訊價值」後移除，改成展開 `ExpiryStructure.tsx::
 * CandidateRow` 的 `<details>` 才看得到完整文案——這裡仍然刻意不重複
 * 第二份，不是漏掉，只是「本來就會看到」的前提從「收合列常駐」變成
 * 「展開該候選才看得到」。「最差成交要用哪一邊」這句
 * `leg.side === "buy" ? leg.ask : leg.bid` 三元運算式跟 `expiry.ts::
 * legPrices()`／`legPriceEntries()`、`EntryTab` 的 CSS class 選邊，
 * 已是第三個各自獨立的既有寫法（跟 OG-08 檔頭記錄過的「單腿候選判準
 * 散落 4 處」同一種既知不一致，本票不在範圍內統一，避免動到桌面既有
 * 呈現）。
 *
 * 固定顯示**跨 family 冠軍**（跟 `Summary`／`Chart` 同一組候選，QA1-06
 * 既有原則：主圖／進場面板不隨下方 `FamilyTabs` 切換的分頁而改變）。
 */
function EntryPanel({ candidate }: { candidate: Candidate | null }) {
  if (!candidate) return null;
  return (
    <section className="card">
      {/* SW-06（#335）文案去術語：「口徑」是內部工程詞彙，一般使用者
          不需要懂——語意不變（仍是「以最差成交價假設」這件事），只是
          换成看得懂的講法。 */}
      <h2 className="section-title">進場 · 以最差成交價計算</h2>
      {candidate.legs.map((leg, i) => (
        <Row key={i} label={`${legSide(leg)} ${legQuantityPrefix(leg)}${leg.strike}`}>
          {money(leg.side === "buy" ? leg.ask : leg.bid)}
        </Row>
      ))}
      <Row label="淨成本 / 股">{money(candidate.natural_cost)}</Row>
      {/* V2-06（#408）：每口（1 口 = 100 股）也顯示，跟機會搜尋結果列同一組數字。 */}
      <Row label="淨成本 / 口">{money(perContract(candidate.natural_cost))}</Row>
      <RiskPayoff candidate={candidate} />
      <PositionSensitivity candidate={candidate} />
    </section>
  );
}

/**
 * SW-06（#335）手機詳細頁 Hero 白卡：artifact「手機劇本詳細」板頂部
 * ——logo＋代號＋方向 pill＋「目標 X · 目標月」，右側冠軍報酬大字＋
 * 「劇本報酬 · family」副標，下方關鍵指標（現價／還需／距目標／
 * 來源＋時間，條件式再加最高／最低）。
 *
 * SW-10（#340，Owner 真機驗收）跟進：原本刻意獨立於下面 `ScenarioContext`
 * （劇本設定卡）／`Summary`（摘要卡）——那兩張卡現在已經整段刪除
 * （見檔頭說明：逐項比對後全部重複，不是「刻意的重複呈現」可以一直
 * 維持下去的理由）。兩張卡僅有的獨有欄位搬進來這裡：`strategies`
 * （原 `ScenarioContext`「啟用的策略類型」）與條件式的最高／最低
 * （原 `Summary`，`hasPriceRange()` 判斷式沿用 `ScenarioList.tsx`／
 * `CompactScenarioList.tsx` 既有的「沒填就整個不畫，不是顯示假的
 * 破折號」慣例——這裡的「沒填」跟卡片清單上的「沒填」是同一件事，
 * 沒有理由這裡换一種呈現）。買腿 Ask／賣腿 Bid／淨成本不跟著搬——那是
 * 下面 `EntryPanel` 已經在顯示的既有內容，不是這張 Hero 卡遺漏的
 * 唯一之處。候選池過少警語也不跟著搬——查看 baseline 到期日（這張卡
 * 固定顯示的冠軍就來自 baseline）時，下面 `FamilyTabs`／
 * `ExpiryStructure` 自己那句「該期僅 N 組候選通過品質過濾」本來就會
 * 出現，是同一件事的同一句話，不是兩個獨立的警語來源。
 *
 * 「距目標」讀 `days_to_anchor`（既有欄位，`ScenarioSummary` 契約，
 * `ScenarioList`／`CompactScenarioList` 已經在用同一個
 * `formatDaysLeft()`），不是這裡重新算日期——後端已經用「目標月第三個
 * 星期五」這個既有錨點算好，前端不重算第二份。
 *
 * 揭露的落差：artifact 這裡還畫了「代號旁的公司名」，但站上目前唯一的
 * 標的識別資料源（Logo.dev ticker endpoint，`StockLogo.tsx`）只回傳
 * 圖片、沒有公司全名這個欄位，後端 `ScenarioSummary` 契約也沒有這個
 * 欄位——沒有這一格就等於編造文字，違反 Logo 政策「找不到就不顯示，
 * 絕不替代」延伸到文字的精神，這裡刻意只留代號本身。
 */
function MobileHero({ view, candidate, analyzedAt, daysToAnchor, strategies }: {
  view: AnalysisView;
  candidate: Candidate | null;
  analyzedAt: string | null;
  daysToAnchor: number;
  strategies: readonly string[];
}) {
  if (!candidate) return null;
  const family = familyOf(candidate.strategy);
  return (
    <section className="card mobile-hero" aria-label="劇本頭條">
      <div className="mobile-hero-top">
        <span className="mobile-hero-id">
          <StockLogo symbol={view.meta.symbol} size="l" />
          <span className="mobile-hero-symbol">{view.meta.symbol}</span>
          <DirectionTag direction={view.direction} />
        </span>
        <span className="mobile-hero-return-block">
          <span
            className={`mobile-hero-return ${
              candidate.baseline_return >= 0 ? "positive" : "negative"
            }`}
          >
            {formatReturn(candidate.baseline_return)}
          </span>
          <span className="caption">
            劇本報酬 · {FAMILY_LABELS[family] ?? family}
          </span>
        </span>
      </div>
      <p className="cell-sub mobile-hero-target">
        目標 {money(view.params.target_price)} · {view.params.target_month}
      </p>
      {/* 原 `ScenarioContext`（劇本設定卡）唯一的獨有欄位——標的／目標
          價／目標年月／方向都已經在上面畫過，只有這一項沒有。 */}
      <p className="cell-sub">
        啟用的策略類型：
        {strategies.length > 0
          ? strategies.map((code) => FAMILY_LABELS[code] ?? code).join("、")
          : "—"}
      </p>
      <div className="mobile-hero-stats">
        <Stat label="現價">{money(view.meta.spot)}</Stat>
        <Stat label="還需">{formatMove(view.meta.target_move)}</Stat>
        <Stat label="距目標">{formatDaysLeft(daysToAnchor)}</Stat>
        <Stat label="來源">
          <span className="mobile-hero-source">
            <span>{view.meta.source}</span>
            {/* 這個時間是向上游**抓取**的時間，不是行情時間（V3.1-T2／#423）；選擇權報價
                時間上游沒有可靠值時照實說未知，不拿抓取時間或股票現價時間頂替。 */}
            <span className="row-note" title="資料抓取時間">{formatAnalyzedAt(analyzedAt)}</span>
            {!view.meta.option_quote_time && (
              <span className="row-note">{OPTION_QUOTE_UNKNOWN}</span>
            )}
          </span>
        </Stat>
        {hasPriceRange(view.params) && (
          <>
            <Stat label="最高">{moneyOrDash(view.params.best_price)}</Stat>
            <Stat label="最低">{moneyOrDash(view.params.worst_price)}</Stat>
          </>
        )}
      </div>
    </section>
  );
}

/**
 * 有結果時的頁面主體。
 *
 * T11（#229，Initial V2）：`candidate`／`result` 只取一次、全域共用
 * ——但取的是**跨 family 冠軍**（`championCandidate`），不是舊版的
 * `baselineTopCandidate`／`primaryResult`。摘要（Summary）、Historical
 * IV、主圖（Chart）固定顯示冠軍，不隨下方 `FamilyTabs` 的分頁切換而
 * 改變——沿用 QA1-06「主圖就是主圖，不跟著別處的互動改變」的既有
 * 原則，延伸到 family 這個新維度。SW-12（#342）：原本第四塊 Spread
 * 淨成本走勢（SpreadHistory）隨該功能整個退休移除。
 * 「依到期日分組」的排名內容（`ExpiryStructure`／`CandidatePool`／
 * `AnalysisReport`）改由 `FamilyTabs` 依目前選中的分頁各自決定，不再
 * 全域固定於冠軍所屬的那個 family——這樣使用者切到別的分頁才看得到
 * *那個* family 自己的候選，不是冠軍的候選重複顯示三次。
 */
function DetailBody({ scenarioId, view, analyzedAt, strategies, daysToAnchor }: {
  scenarioId: string;
  view: AnalysisView;
  analyzedAt: string | null;
  strategies: readonly string[];
  daysToAnchor: number;
}) {
  const isDesktop = useIsDesktop();
  const candidate = championCandidate(view);
  return (
    <>
      {/* OG-06（#321）：桌面版把「劇本主圖＋Strategy Family 分頁」換成
          Binance trade page 式的三欄外殼（`DesktopDetail.tsx`）——左欄
          family tabs／到期日 chip／排名表，中央欄常駐 Heatmap 跟著
          排名表目前選取的那一列。手機版走的是完全不同的一條渲染路徑
          （`DesktopDetailBody` 只在 `isDesktop` 為真時掛載，兩條路徑
          完全不相交，跟 `ScenarioList.tsx`／`CompactScenarioList.tsx`
          刻意分開是同一種策略），本票（OG-10／#327）只重排手機分支
          內部的順序，桌面這個分支逐位元組不變。 */}
      {isDesktop ? (
        // OG-07（#325）：桌面版的原始資料搬進 `DesktopDetailBody` 底部
        // tab（`scenarioId`／`analyzedAt` 因此改由這裡往下傳），不再
        // 跟手機版共用這裡全域掛載的那份。SW-12（#342）：原本一併搬
        // 進去的 Spread 淨成本走勢已隨該功能整個退休移除。
        <DesktopDetailBody view={view} strategies={strategies} champion={candidate}
                            scenarioId={scenarioId} analyzedAt={analyzedAt} />
      ) : (
        <>
          {/* SW-06（#335）：Hero 白卡放在手機分支最前面。 */}
          <MobileHero view={view} candidate={candidate} analyzedAt={analyzedAt}
                      daysToAnchor={daysToAnchor} strategies={strategies} />
          {/* SW-10（#340，Owner 真機驗收）：OG-10（#327）當時把
              `FamilyTabs` 搬到 `Chart`（劇本主圖，跨 family 冠軍的常駐
              Heatmap）之前，理由是「依 artifact『Mobile 劇本詳細』板
              重排」——查證後那個 artifact 是 issue #327 的 parent
              #316（Obsidian Gold tracking），不是現在的 source of
              truth Seed Warm Direction A（Direction A 從未做過手機
              詳細頁的板，見 `ScenarioDetail.tsx` 檔頭）。Owner 真機
              驗收明文指出「第二區原本應該有最佳劇本熱力圖，目前不見
              ……這是內容缺失，不是單純 styling」——手機第二眼看到的
              是候選排名列表，Heatmap 本身要點開某個候選的 `<details>`
              才看得到，這正是「熱力圖不見了」的真正原因，不是排序無關
              痛癢的小事。這裡把 `Chart` 移回 `FamilyTabs` 之前，恢復
              成 OG-10 之前、Heatmap 是第二眼就看得到內容的順序——
              `FamilyTabs` 內部「就地展開候選看 Heatmap」的 native
              `<details>` 機制本身不動（AC 明文「候選展開零請求」既有
              斷言不得刪減弱化），這裡只調整 `FamilyTabs`／`Chart` 兩個
              區塊本身的先後順序，不動兩者各自內部的實作。 */}
          <Chart view={view} candidate={candidate} />
          <FamilyTabs view={view} strategies={strategies} />
          <EntryPanel candidate={candidate} />
          {/* OG-08（#326）：桌面版的 Historical IV 改掛進
              `DesktopDetailBody` 右欄（跟著排名表選取列，不是這裡的跨
              family 冠軍）——這份全域掛載點只留給手機版，排在進場面板
              之後；既有 17 條 Historical IV e2e 全部只用 `.iv-history`
              定位、不斷言跟其他區塊的相對順序，SW-10 這輪
              `FamilyTabs`／`Chart` 對調不影響這裡任何既有斷言。 */}
          <IvHistory scenarioId={scenarioId} candidate={candidate} analyzedAt={analyzedAt} />
          {/* #69：`key` 綁定這次分析的身分——新分析一到，React 直接卸載
              重掛這個元件，內部 state（已抓到的資料、`<details open>`）
              連同歸零，不會在畫面上混用新舊 cache。刷新後收合、下次
              展開重新取得（需求方裁示接受，資料正確性優先）。
              `analyzedAt` 為 null 的情況實務上不會發生於此（本區塊只在
              `latest_result` 非 null 時渲染，兩者恆同時有值），仍給個
              穩定佔位字串應付型別。SW-12（#342）：這裡原本還有一個
              相鄰手足 `SpreadHistory`（V9／#57 Spread 淨成本走勢），
              隨該功能整個退休移除，`key` 前綴的既有理由（避免跟手足
              共用同一組鍵）不再需要，但保留前綴本身不影響正確性，
              不特地拿掉。 */}
          <RawData key={`raw-data-${analyzedAt ?? "none"}`}
                   scenarioId={scenarioId} analyzedAt={analyzedAt} />
        </>
      )}
    </>
  );
}

/**
 * SCALE-05（#260）：抽成獨立元件才能在裡面呼叫 `useCountdownSeconds()`
 * ——這個 hook 只在限流失敗（有 `blocked_until` 可倒數）時才需要跑，
 * 但它掛在整份 `ScenarioDetail` 主體裡會變成「有時候呼叫、有時候不」
 * 的條件式 hook（違反 React hook 規則）；獨立成子元件後，呼叫與否
 * 變成「這個元件有沒有被掛載」，hook 本身在它自己的函式體內永遠是
 * 無條件呼叫一次，合法。
 */
function RefreshFailureNotice({ failure, onRefresh }: {
  failure: RefreshFailure;
  onRefresh?: () => void;
}) {
  const rateLimit = failure.stage === "rate_limited" ? failure.rateLimit : null;
  const remaining = useCountdownSeconds(rateLimit?.blocked_until ?? null);
  return (
    <div className="notice error" role="alert">
      <div className="row-value">
        {rateLimit ? rateLimitHeadline(rateLimit.incident) : failureLabel(failure.stage)}
      </div>
      <p className="caption">
        {/* SCALE-05（#260，AC-2）：限流失敗改講結構化倒數，不解析
            `message` 字串；其餘失敗沿用既有訊息原文。 */}
        {rateLimit ? rateLimitCountdownText(remaining ?? 0) : failure.message}
      </p>
      <button className="text-button" onClick={onRefresh}
             disabled={isRetryDisabledByRateLimit(failure, remaining)}>
        重試
      </button>
    </div>
  );
}

export default function ScenarioDetail({
  id,
  refreshedAt = null,
  busy = false,
  failure,
  onRefresh = () => {},
  updating = false,
  onEdit,
}: {
  id: string;
  /**
   * 這個劇本在劇本庫那份清單上的資料時間。「刷新全部」或建立後那一輪跑完之後它會變，
   * 詳細頁跟著重新取一次——否則直接開 `#/s/{id}` 的人會永遠停在刷新
   * 前的那份快照上：詳細頁沒有功能列、也沒有第四種刷新管道可按。
   */
  refreshedAt?: string | null;
  /**
   * 詳細頁刷新入口（#70）：三者皆由 `App` 傳入，直接就是它既有的全域
   * 刷新狀態與那條唯一佇列——不在這裡另開一條刷新管道。`busy` 沿用
   * `Toolbar` 同一個判準（`progress !== null`，任何刷新進行中都算），
   * 不是「只有這個劇本在跑」才算忙碌：一條佇列、一個跑者，重複觸發
   * 只會讓同一個劇本排兩次。
   */
  busy?: boolean;
  failure?: RefreshFailure;
  onRefresh?: () => void;
  /**
   * 這個劇本正在被刷新（T08／#196 P1「更新中徽章」，前身是 V4 跟進票
   * ／#136 的整段鎖定）：桌面 master/detail 常駐，右側開著的劇本若正在
   * 被 Refresh Run 或單一劇本刷新處理，畫面上的數字是上一輪的舊快照，
   * 不能讓它看起來像已經是這一輪的結果——比 `busy`（任何劇本在跑都算）
   * 更精確，`busy` 只影響按鈕文案／停用，這個才是「這一個劇本」的狀態。
   * 純資訊性提示，不影響頁面其餘內容是否可瀏覽。
   */
  updating?: boolean;
  /**
   * OG-06（#321）：桌面身分列的「編輯」入口——桌面走 OG-02 既有抽屜
   * （`App.tsx::startEdit`，跟劇本庫卡片編輯鈕開的是同一個表單、同一份
   * `editing` state）。手機版沒有這個按鈕（既有編輯入口在
   * `CompactScenarioList.tsx` 的卡片上，這裡不重複一份）——因此下面
   * render 時額外用 `isDesktop` 二次守門，不只靠「呼叫端傳不傳這個
   * prop」決定手機要不要出現：`App.tsx` 的 `detailProps` 手機／桌面
   * 共用同一份，兩邊都會拿到這個 callback，傳了也無害。
   */
  onEdit?: () => void;
}) {
  const isDesktop = useIsDesktop();
  const [detail, setDetail] = useState<Detail | null>(null);
  const [error, setError] = useState<string | null>(null);

  // T03（#187）：以 (id, refreshedAt) 為資料身分快取——`refreshedAt`
  // 還沒對上目前劇本庫清單的最新值（null）時容忍沿用已有快取，真的
  // 對上新版本才重抓；deep-link 開頁常見的三次重複下載因此收斂成
  // 有意義的一到兩次。`release()` 掛在清理函式：換頁或 id／refreshedAt
  // 再變都算「不再需要」，最後一個等待者離開時才真的 abort。
  useEffect(() => {
    let live = true;
    setError(null);
    const { promise, release } = getScenarioCached(id, refreshedAt);
    promise
      .then((d) => { if (live) setDetail(d); })
      .catch((e) => {
        // 換頁後才回來的舊請求不該蓋掉新畫面
        if (live) setError(e instanceof Error ? e.message : String(e));
      });
    return () => { live = false; release(); };
  }, [id, refreshedAt]);

  // 換劇本時先清空，免得新劇本的標題底下短暫掛著上一個劇本的數字。
  // 刷新造成的重取不清空——那只是同一個劇本換一份較新的數字。
  useEffect(() => { setDetail(null); }, [id]);

  // V3.1-T0（#430）：結果是舊參數算的——header 不放舊的 headline／現價摘要，
  // 整份結果只在明確標示「舊參數結果」的區塊裡顯示。
  const stale = detail?.analysis_state === "stale_params";
  return (
    <div className="screen">
      {isDesktop ? (
        <header className="toolbar">
          <div className="toolbar-row">
            <a className="nav-back" href="#/">
              ‹ 劇本庫
            </a>
          </div>
          <div className="toolbar-row">
            <span className="id">
              {/* UI-IMPL-002（#092，Identity 板）：真實品牌 Logo，找不到
                  就整個消失、只留標題文字——`StockLogo` 自己處理三種狀態。
                  桌面 40px（`size="l"`），身分列 Logo 尺寸 AC 明文要求
                  （OG-06／#321）與這裡既有的 `size="l"` 本來就是同一個
                  數字，不必另外調整。 */}
              {detail?.symbol && <StockLogo symbol={detail.symbol} size="l" />}
              <h1 className="toolbar-title">{detail?.symbol ?? "劇本"}</h1>
              {/* OG-06（#321）身分列方向 tag。`detail.latest_result` 尚未
                  載入（載入中／尚未分析）時沒有 `direction` 可讀，不畫。 */}
              {detail?.latest_result && (
                <DirectionTag direction={detail.latest_result.direction} />
              )}
            </span>
            <span className="toolbar-actions">
              {/* OG-06（#321）：身分列的「編輯」入口——桌面走 OG-02 既有
                  抽屜（`onEdit` 即 `App.tsx::startEdit`）。手機版編輯入口
                  在劇本庫卡片上，這裡（桌面分支）不重複一份。 */}
              {onEdit && (
                <button className="pill secondary" onClick={onEdit}>
                  編輯
                </button>
              )}
              {/* #70：與劇本庫功能列同一個視覺語言（標題列右側膠囊鈕），
                  走既有的單一劇本刷新端點——不是第四種獨立管道。已過期
                  （#68）沿用清單卡片同一句文案並停用——後端會把它當無害
                  no-op，按了等於沒按，不該讓它看起來還有用。 */}
              <button className="pill" onClick={onRefresh}
                     disabled={busy || detail?.expired}>
                {detail?.expired ? "已過期，不再刷新" : busy ? "刷新中……" : "重新整理"}
              </button>
            </span>
          </div>

          {/* SW-05（#337）：identity row 補上冠軍報酬大字＋family 副標
              （artifact「右側冠軍報酬 800 大字」），跟手機版 `MobileHero`
              同一組既有欄位、同一套格式化函式——這裡刻意重複渲染同一個
              `championCandidate(view)`，不是另外重新選一次冠軍。 */}
          {detail?.latest_result && !stale && (() => {
            const champion = championCandidate(detail.latest_result);
            if (!champion) return null;
            const family = familyOf(champion.strategy);
            return (
              <div className="toolbar-row detail-identity-return-row">
                <span className="cell-sub">
                  目標 {money(detail.latest_result.params.target_price)}
                  {" · "}{detail.latest_result.params.target_month}
                </span>
                <span className="detail-identity-return-block">
                  <span className={`detail-identity-return ${
                    champion.baseline_return >= 0 ? "positive" : "negative"
                  }`}>
                    {formatReturn(champion.baseline_return)}
                  </span>
                  <span className="caption">
                    劇本報酬 · {FAMILY_LABELS[family] ?? family}
                  </span>
                </span>
              </div>
            );
          })()}

          {/* OG-06（#321）`/code-review` Spec 軸跟進：身分列票面明文要求
              現價／目標價（含所需漲跌幅）／目標年月／資料時間／資料來源
              都在同一列——先前一版只加了 Logo／方向 tag／編輯鈕，把這五
              項留在下方摘要卡裡就當作滿足了，Spec 審查抓到這是未揭露的
              落地縮水，這裡補齊。SW-05（#337）起收成跟手機版 `MobileHero`
              同一組四格（現價／還需／距目標／來源＋時間）——「目標年月」
              搬進上面新增的那一行（跟目標價同一句），不再獨立佔一格。
              SW-10（#340，Owner 真機驗收）：原本這裡跟已刪除的
              `ScenarioContext`／`Summary` 兩張卡顯示同樣的數字是刻意的
              重複，不是資料來源分裂——那兩張卡整段刪除後，這裡改成
              兩張卡僅有的獨有欄位（啟用的策略類型；最高／最低，條件式，
              沿用 `hasPriceRange()` 既有「沒填就整個不畫」慣例）的唯一
              落點，不再是重複的第二份。 */}
          {detail?.latest_result && !stale && (
            <div className="toolbar-row detail-identity-meta">
              <span className="cell-sub">
                現價 {moneyOrDash(detail.latest_result.meta.spot)}
              </span>
              <span className="cell-sub">
                還需 {formatMove(detail.latest_result.meta.target_move)}
              </span>
              <span className="cell-sub">
                距目標 {formatDaysLeft(detail.days_to_anchor)}
              </span>
              <span className="cell-sub">
                {detail.latest_result.meta.source}
                {" · "}{formatAnalyzedAt(detail.latest_analyzed_at)}
              </span>
              {hasPriceRange(detail.latest_result.params) && (
                <span className="cell-sub">
                  最高 {moneyOrDash(detail.latest_result.params.best_price)}
                  {" · "}
                  最低 {moneyOrDash(detail.latest_result.params.worst_price)}
                </span>
              )}
              <span className="cell-sub">
                啟用的策略類型：
                {detail.strategies.length > 0
                  ? detail.strategies.map((code) => FAMILY_LABELS[code] ?? code).join("、")
                  : "—"}
              </span>
            </div>
          )}
        </header>
      ) : (
        /**
         * SW-06（#335）：60px 手機詳細頁 header——返回、代號、刷新，
         * 沿用 `.mnav`（`MobileTopBar.tsx`）同一套「60px、sticky、單列
         * flex」既有視覺語言，不是重新發明一個新高度。
         *
         * 揭露的落差：artifact 這一列還有「公司名」與「更多」——公司名
         * 沒有資料源（見 `MobileHero` 檔頭同一句說明）；「更多」在
         * artifact 上沒有指定要放哪些動作，站上目前也沒有任何一個
         * 「還沒地方放」的手機詳細頁級動作（編輯入口本來就在劇本庫卡片
         * 上、垃圾桶動作也不在這頁），無中生有一顆空選單只會是誤導使用
         * 者的裝飾按鈕，這裡刻意不畫。 */
        <header className="detail-bar">
          <a className="nav-back" href="#/">
            ‹ 劇本庫
          </a>
          <span className="detail-bar-title">{detail?.symbol ?? "劇本"}</span>
          <span className="detail-bar-spacer" />
          <button className="pbtn line sm" onClick={onRefresh}
                 disabled={busy || detail?.expired}>
            {detail?.expired ? "已過期，不再刷新" : busy ? "刷新中……" : "重新整理"}
          </button>
        </header>
      )}

      {/* V3.1-T1（#421）：這個劇本存著、但目前被全域策略政策停用的類型——
          結果仍在（只讀），不再重新計算。 */}
      {detail?.strategy_policy && detail.strategy_policy.disabled.length > 0 && (
        <p className="caption strategy-disabled-note" role="note">
          已停用：{detail.strategy_policy.disabled.map((f) => FAMILY_LABELS[f] ?? f).join("、")}
          （僅保留歷史結果，不再重新計算）
        </p>
      )}

      {/* T08／#196 P1：正在被刷新（Refresh Run 或單一劇本刷新）——桌面
          右側常駐面板最容易讓使用者誤以為畫面已經更新完，所以放在最
          上面、搶在其他任何內容之前。純資訊性提示，不影響下面內容是否
          可瀏覽（P1 明文：全程可瀏覽、可進詳細頁）。刻意跟下面的失敗
          提示互斥判斷分開：更新中時失敗提示還沒有意義（這次嘗試根本
          還沒有結論），等它解決後若真的失敗，下面那段才會出現。 */}
      {updating && (
        <div className="notice warn" role="status">
          本輪刷新排隊中或進行中，以下暫時是上一輪的舊資料。
        </div>
      )}

      {/* 上次刷新失敗時沿用劇本庫卡片同一套分層指引與就地重試
          （V4／#52 既有語彙），不是重新發明一套說法。已過期優先於刷新
          失敗（#68 既有判斷）：兩種狀態同時出現會讓使用者搞不清楚現在
          是哪一種。 */}
      {!updating && failure && !detail?.expired && (
        <RefreshFailureNotice failure={failure} onRefresh={onRefresh} />
      )}

      {error && (
        <div className="notice error" role="alert">
          {error}
        </div>
      )}

      {!detail && !error && <p className="caption">載入中……</p>}

      {/* V3.1-T12（#433）：從機會存成的劇本——原始推薦永久獨立顯示；還沒有完整分析時照實說
          「尚未產生」，不自動抓取。 */}
      {detail?.origin && (
        <OriginRecommendation origin={detail.origin} modified={!!detail.origin_modified}
                              hasFullAnalysis={detail.latest_result !== null} />
      )}

      {detail && detail.latest_result === null && !detail.origin && (
        <section className="card">
          <p className="row-value">尚未分析</p>
          <p className="caption">回劇本庫按「重新整理」取得報價。</p>
        </section>
      )}

      {/* V3.1-T0（#430）：編輯後尚未重新分析。 */}
      {stale && (
        <div className="notice warn stale-params-notice" role="status">
          參數已修改，待重新分析。下方是舊參數的結果，不是目前設定的結果。
          {!detail?.expired && (
            <button className="pill secondary" onClick={onRefresh} disabled={busy}>
              {busy ? "刷新中……" : "重新分析"}
            </button>
          )}
        </div>
      )}

      {detail && detail.latest_result && (
        stale ? (
          <section className="stale-result" aria-label="舊參數結果">
            <h2 className="caption stale-result-title">
              舊參數結果
              {detail.previous_result?.inputs
                && detail.previous_result.inputs.target_price !== null && (
                <>（目標 {money(detail.previous_result.inputs.target_price)}
                  {" · "}{detail.previous_result.inputs.target_month}）</>
              )}
            </h2>
            <DetailBody scenarioId={id} view={detail.latest_result}
                        analyzedAt={detail.latest_analyzed_at}
                        strategies={detail.strategies}
                        daysToAnchor={detail.days_to_anchor} />
          </section>
        ) : (
          <DetailBody scenarioId={id} view={detail.latest_result}
                      analyzedAt={detail.latest_analyzed_at}
                      strategies={detail.strategies}
                      daysToAnchor={detail.days_to_anchor} />
        )
      )}
    </div>
  );
}
