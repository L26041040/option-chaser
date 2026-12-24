/**
 * 桌面劇本庫（V3／#51 起；OG-03／#320 改為全寬資料表；V3.5／#483 改為雙策略並列）。
 *
 * 欄位：標的（含方向與至多一個狀態標籤）｜現價 → 目標價（漲跌幅）｜Call / Put 報酬｜
 * Spread 報酬｜操作。兩個報酬欄的標題是排序按鈕（`aria-sort`），只重排已載入的資料。
 * 冠軍策略、履約價、到期日、資料時間、價格區間與「來自機會」註記在詳細頁（配置稿：
 * `docs/spec/options-scanner/library-dual-strategy-layout.md`）。
 *
 * 頁首（標題／劇本數／垃圾桶／批次選取／重新整理／用量摘要／方向與狀態篩選）由本元件
 * 單一持有（OG-03／#320）。
 *
 * 版面是 CSS Grid（`.lib-row-tap`，複合選擇器 `.compact-card-tap.lib-row-tap`），手機版
 * `CompactScenarioList.tsx` 沿用同一批基底 class 名，欄位化排版只在多了 `lib-row-tap`
 * 時生效（見 `styles.css` 對應區塊）。
 */
import { useState } from "react";
import { type RefreshFailure, type ScenarioSummary } from "./api";
import { CheckIcon, EditIcon, TrashIcon } from "./icons";
import TrashLink from "./TrashLink";
import { formatMove, strategyLabel } from "./detail";
import { detailHash } from "./route";
import StockLogo from "./StockLogo";
import {
  cardFailureHeadline,
  cardFailureVariant,
  directionTagClass,
  directionTagLabel,
  deriveDirectionTag,
  failureLabel,
  filterScenarios,
  formatAnalyzedAt,
  formatReturn,
  isRetryDisabledByRateLimit,
  money,
  moneyOrDash,
  rateLimitDetailText,
  requiredMovePct,
  scenarioRowDomId,
  scenarioSignal,
  scenarioStatusTag,
  signalLabel,
  sortScenarios,
  type DirectionFilter,
  type StatusFilter,
} from "./scenarios";
import { RETURN_COLUMNS, ReturnValue, SortArrow } from "./LibraryReturns";
import { nextSort, type ReturnFamily, type SortPreference } from "./sortPreference";
import { useSortPreference } from "./useSortPreference";
import { useCountdownSeconds } from "./useCountdown";
import { useUsageSummary } from "./usageSummaryStore";

const DIRECTION_FILTER_OPTIONS: { value: DirectionFilter; label: string }[] = [
  { value: "all", label: "全部" },
  { value: "bullish", label: "看漲" },
  { value: "bearish", label: "看跌" },
  { value: "flat", label: "持平" },
];

const STATUS_FILTER_OPTIONS: { value: StatusFilter; label: string }[] = [
  { value: "all", label: "全部" },
  { value: "normal", label: "正常" },
  { value: "stale", label: "舊資料" },
  { value: "expired", label: "已過期" },
  { value: "failed", label: "失敗" },
];

function ScenarioCard({
  row,
  failure,
  now,
  updating,
  onArchive,
  onEdit,
  onRetry,
  selectMode,
  isChecked,
  onToggleSelect,
  showMonth,
}: {
  row: ScenarioSummary;
  failure: RefreshFailure | undefined;
  now: Date;
  /** 這個劇本正在被刷新（PC-05／#202，spec #198：恢復 T08／#196 P1
   *  當時拿掉的鎖定——反灰＋不可點入，避免使用者在更新過程中點進去
   *  看到一份即將被取代的舊資料卻不知道畫面正在改變）：標「更新中」
   *  徽章、卡片反灰、點擊不導向詳細頁。這個劇本自己的結果一落地
   *  （成功或失敗）就立刻從 `updatingIds` 移除、解鎖，不等同批其他
   *  劇本跑完。 */
  updating: boolean;
  onArchive: (id: string) => void;
  onEdit: (id: string) => void;
  onRetry: (id: string) => void;
  /** TR6（#91）：批次選取模式——checkbox 取代單筆刪除鈕，整張卡改成
   *  點下去是選取而不是進詳細頁。 */
  selectMode: boolean;
  isChecked: boolean;
  onToggleSelect: (id: string) => void;
  /** 清單裡有同一個代號的其他劇本——只在這時才在代號旁標目標年月。 */
  showMonth: boolean;
}) {
  const who = `${row.symbol} ${row.target_month}`;
  // MVP-v2（#77、#80）：劇本級燈號，紅＞黃＞綠、一張卡只有一個燈。
  const signal = scenarioSignal(row, failure);
  // OG-09（#319）：純顯示衍生方向，spot 為 null（尚未分析）時不畫。
  const direction = deriveDirectionTag(row.spot, row.target_price);
  // OG-ALL-001 跟進 OG-03：所需漲跌幅小字，spot 為 null 時同樣不畫
  // （見 `requiredMovePct()` docstring）。
  const requiredMove = requiredMovePct(row.spot, row.target_price);
  // REPAIR-05（#242，OD-03）：刷新失敗的兩態——`updating` 與 `failure`
  // 是兩個獨立 state，`cardFailureVariant` 已經把兩者互斥的判準收進
  // 純函式，這裡只讀結果決定要不要反灰、顯示哪一句頭條。
  const failureVariant = cardFailureVariant(row, failure, updating);
  // SCALE-05（#260，AC-3）：只在限流失敗時才有倒數可言；`blocked_until`
  // 不變就不會啟動計時器（見 `useCountdownSeconds`）。
  const rateLimitRemaining = useCountdownSeconds(
    failure?.rateLimit?.blocked_until ?? null);
  const statusTag = scenarioStatusTag(row, updating, now);

  const cardClass = [
    "compact-card", "lib-row",
    updating && "locked", failureVariant && "failed",
    // SW-03（#334）：已過期整列淡化——沿用 #68「已過期優先於刷新
    // 失敗」的既有判斷，`row.expired` 為真時 `failureVariant` 結構上
    // 不會同時成立（見 `cardFailureVariant` docstring），三個修飾
    // class 因此互斥，不會疊加成更暗的 opacity。
    row.expired && "expired",
  ].filter(Boolean).join(" ");

  return (
    // A2：`id` 供 `App.tsx` 建立成功後查找、捲動並聚焦這張卡片——
    // 只是一個 DOM 錨點，不影響任何既有渲染或排序邏輯。
    <li className={cardClass} id={scenarioRowDomId(row.id)}>
      <div className="compact-card-tap-area">
        {/* 整列就是進詳細頁的入口。用真的 `<a>` 而不是掛 onClick 的
            div：長按可以複製連結、返回手勢可用、鍵盤與螢幕閱讀器也
            認得。封存／編輯鈕留在連結外面——按鈕不能包在連結裡，這也
            是 `.compact-actions` 維持是 `.compact-card-tap-area` 的
            手足而非子元素的理由，OG-03 的欄位化排版沒有改變這個結構。
            不掛 `aria-label`：那會**取代**連結內容當成可及名稱，改在
            結尾補一段只有輔助技術讀得到的字。 */}
        <a className="compact-card-tap lib-row-tap" href={detailHash(row.id)}
           onClick={(e) => {
             if (selectMode) {
               e.preventDefault();
               onToggleSelect(row.id);
             } else if (updating) {
               e.preventDefault();
             }
           }}>
          <span className="lib-cell lib-cell-check">
            {selectMode && (
              <span
                className={isChecked ? "row-checkbox checked" : "row-checkbox"}
                aria-hidden="true"
              >
                {isChecked && <CheckIcon />}
              </span>
            )}
          </span>

          {/* 標的：真實品牌 Logo，找不到就整個消失、只留代號文字（UI-IMPL-002／#092）；
              方向與至多一個狀態標籤跟在代號後面（配置稿 §4）。刷新失敗另在這裡點名，
              完整說明與重試在下方提示列。 */}
          <span className="lib-cell lib-cell-symbol">
            <StockLogo symbol={row.symbol} size="s" />
            <span className="compact-symbol">{row.symbol}</span>
            {showMonth && <span className="compact-month">{row.target_month}</span>}
            {direction && (
              <span className={`tag ${directionTagClass(direction)}`}>
                {directionTagLabel(direction)}
              </span>
            )}
            {statusTag && (
              <span className={statusTag.className} title={statusTag.title}>
                {statusTag.label}
              </span>
            )}
            {failureVariant && <span className="lib-failed">刷新失敗</span>}
          </span>

          <span className="lib-cell lib-cell-price">
            <span className="compact-spot">{moneyOrDash(row.spot)}</span>
            <span aria-hidden="true"> → </span>
            <b>{money(row.target_price)}</b>
            {requiredMove !== null && (
              <span className={`compact-required-move ${requiredMove >= 0 ? "positive" : "negative"}`}>
                {" "}{formatMove(requiredMove)}
              </span>
            )}
          </span>

          {RETURN_COLUMNS.map((c) => (
            <span className="lib-cell lib-cell-ret r" data-family={c.family} key={c.family}>
              <ReturnValue returns={row.family_returns} family={c.family} />
            </span>
          ))}

          <span className="sr-only">
            {updating ? `更新中；查看 ${who} 詳細（顯示上一輪的舊資料）`
                      : `${signalLabel(signal)}；查看 ${who} 詳細`}
          </span>
        </a>

        {/* TR6（#91）：單筆刪除改圖示，批次選取模式下 checkbox 已經在上面
            出現，不同時顯示兩種「選它」的方式。 */}
        {/* #132：編輯入口排在垃圾桶旁。桌面帶 `title` 當 tooltip，
            視覺層級與封存同級——都不該高於劇本本身。 */}
        {!selectMode && (
          <div className="compact-actions lib-row-actions">
            <button
              className="icon-button"
              onClick={() => onEdit(row.id)}
              aria-label={`編輯 ${who}`}
              title="編輯劇本"
            >
              <EditIcon />
            </button>
            <button
              className="icon-button"
              onClick={() => onArchive(row.id)}
              aria-label={`封存 ${who}`}
              title="移入垃圾桶"
            >
              <TrashIcon />
            </button>
          </div>
        )}
      </div>

      {/* #68：已過期優先於刷新失敗——月份過完的劇本不會因為留著一筆
          舊的失敗紀錄，就在「已過期，不再刷新」旁邊又冒出一個「重試」
          （重試也只會被後端當成無害的 no-op，按了等於沒按，不該讓它
          看起來像有用）。與舊 Streamlit workspace 的紅燈優先於黃燈是
          同一個判斷。REPAIR-05（#242）：`updating` 期間同樣不顯示
          （這次嘗試還沒有結論，沿用詳細頁 `ScenarioDetail.tsx` 既有的
          `!updating && failure` 互斥判斷，`cardFailureVariant` 已經
          把三個條件收進同一個純函式）。頭條文案依兩態不同（曾成功過
          ／從未成功過），技術性的分層說明仍照舊附在下面。 */}
      {/* `failureVariant && failure` 而非只判斷前者：`cardFailureVariant`
          回傳非 null 時 `failure` 邏輯上必為真，但 TS 看不出兩者的
          關聯——這裡讓型別系統自己窄化，下面才不必逐處補 `failure!`
          非空斷言。 */}
      {failureVariant && failure && (
        <div className="notice error compact-notice" role="alert">
          <span className="compact-notice-text">
            <span className="compact-notice-headline">
              {cardFailureHeadline(failureVariant)}
            </span>
            <span className="compact-notice-detail">
              {/* SCALE-05（#260，AC-2）：限流失敗改講「誰的問題、還要等
                  多久」（結構化倒數，不是解析 message 字串），其餘失敗
                  沿用既有分層說明。 */}
              {failure.stage === "rate_limited" && failure.rateLimit
                ? rateLimitDetailText(failure.rateLimit, rateLimitRemaining ?? 0)
                : `${failureLabel(failure.stage)}：${failure.message}`}
            </span>
          </span>
          <button
            className="text-button"
            onClick={() => onRetry(row.id)}
            aria-label={`重試 ${who}`}
            disabled={isRetryDisabledByRateLimit(failure, rateLimitRemaining)}
          >
            重試
          </button>
        </div>
      )}
    </li>
  );
}

/**
 * OG-05（#324）：劇本庫頁首 stats strip——「我自己」的使用量，數字
 * 全部由 `GET /api/me/usage-summary` 一次給、前端零推算（票面明文）。
 * SW-13（PR #344 P2）：原本「掛載即抓、不快取」——但 `App` 的開站
 * 刷新／建立／編輯／封存／還原都不會讓這裡重新 mount，數字因此停在
 * 舊值。改讀 `useUsageSummary()`（`./usageSummaryStore`），跟手機
 * `MobileStatsStrip` 共用同一份、由 `App` 在操作成功後失效重抓。
 *
 * SW-03（#334，Seed Warm）：原本 Super Admin 額外看到的「Vendor 每日
 * 預算」／「429 事故」兩格（`OpsSuperAdminStats`）整個搬到 Super
 * Admin 後台（`SuperUserAdmin.tsx::OpsStats()`，SW-07／#336 落地）
 * ——SEED-WARM-SPEC-001（#330）「劇本庫只留真正跟這個使用者有關的
 * 數字」的裁示。三格改用 SW-01（#331）`.pstat` primitive，不再借用
 * `SuperUserAdmin.tsx` 的 `Stat`（那是 Super Admin 後台自己的視覺
 * 語彙，兩邊各自換皮、互不牽動）。
 */
function UsageStatsStrip() {
  const { usage, error } = useUsageSummary();

  if (error) {
    // 刻意不用 `role="alert"`——這是一個背景 stats 方塊讀取失敗，不是
    // 需要立刻打斷螢幕閱讀器的緊急狀態，也不該跟頁面上真正的表單驗證
    // 警示（例如建立劇本沒勾任何 family）搶同一個 ARIA 語意角色，讓
    // `getByRole("alert")` 之類的查詢誤判成兩個警示同時存在。
    return <p className="notice error">{error}</p>;
  }
  if (!usage) {
    return <p className="caption">用量摘要載入中……</p>;
  }

  return (
    <div className="lib-stats-strip">
      <div className="pstat">
        <span className="pstat-k">進行中劇本</span>
        <span className="pstat-v">
          {usage.quota_exempt
            ? "豁免"
            : usage.max_active_scenarios === null
            ? `${usage.active_scenarios}`
            : `${usage.active_scenarios} / ${usage.max_active_scenarios}`}
        </span>
      </div>
      <div className="pstat">
        <span className="pstat-k">最佳劇本報酬</span>
        {usage.best_return === null ? (
          <span className="pstat-v muted">—</span>
        ) : (
          <>
            <span className={`pstat-v ${usage.best_return >= 0 ? "up" : "down"}`}>
              {formatReturn(usage.best_return)}
            </span>
            <span className="pstat-d">
              {usage.best_return_symbol}
              {usage.best_return_strategy &&
                ` · ${strategyLabel(usage.best_return_strategy)}`}
              {usage.best_return_target_month &&
                ` · ${usage.best_return_target_month}`}
            </span>
          </>
        )}
      </div>
    </div>
  );
}

/**
 * 表格頭列——欄位順序與資料列的 `.lib-cell-*` 一一對應（`styles.css` 的共用
 * `grid-template-columns`）。兩個報酬欄是排序按鈕（`aria-sort`），其餘只是欄名。
 * 資料列本身是連結清單、不是 ARIA table，所以只有頭列宣告成一列的 table。
 */
function LibTableHead({ sort, onSort }: {
  sort: SortPreference;
  onSort: (family: ReturnFamily) => void;
}) {
  return (
    <div className="lib-thead-wrap" role="table" aria-label="排序">
      <div className="lib-thead lib-row-tap" role="row">
        <span className="lib-cell lib-cell-check" role="presentation" />
        <span className="lib-cell" role="columnheader">標的</span>
        <span className="lib-cell" role="columnheader">現價 → 目標價</span>
        {RETURN_COLUMNS.map((c) => {
          const on = sort.family === c.family;
          return (
            <span
              key={c.family}
              className={on ? "lib-cell r sorted" : "lib-cell r"}
              role="columnheader"
              aria-sort={!on ? "none" : sort.direction === "desc" ? "descending" : "ascending"}
            >
              <button type="button" className="lib-sort" onClick={() => onSort(c.family)}>
                {c.label}
                {on && <> <SortArrow direction={sort.direction} /></>}
              </button>
            </span>
          );
        })}
        <span className="lib-cell lib-cell-actions-head" role="columnheader">操作</span>
      </div>
    </div>
  );
}

export default function ScenarioList({
  rows,
  failures,
  updatingIds,
  now,
  busy,
  runSummary,
  onRefresh,
  onArchive,
  onEdit,
  onRetry,
  selectMode,
  selectedIds,
  onToggleSelect,
  onEnterSelectMode,
  onCancelSelectMode,
  onConfirmBatchArchive,
}: {
  rows: ScenarioSummary[];
  failures: Record<string, RefreshFailure>;
  /** 正在被刷新的劇本（T08／#196 P1）——標「更新中」徽章，一完成
   *  （成功或失敗）立刻從這裡移除。 */
  updatingIds: ReadonlySet<string>;
  now: Date;
  /** OG-03（#320）：原本 `Toolbar.tsx` 的三個 prop 併入這裡——桌面
   *  劇本庫頁首（標題／劇本數／篩選／刷新）現在是單一元件，不再是
   *  兩個各自獨立渲染、各自維護一部分狀態的 chrome。 */
  busy: boolean;
  runSummary: string | null;
  onRefresh: () => void;
  onArchive: (id: string) => void;
  onEdit: (id: string) => void;
  onRetry: (id: string) => void;
  /** TR6（#91）：批次選取移入垃圾桶。`selectMode` 開著時清單項目變成
   *  可勾選，`onConfirmBatchArchive` 依序（沿用既有序列佇列模式）把
   *  `selectedIds` 全部移入垃圾桶。 */
  selectMode: boolean;
  selectedIds: ReadonlySet<string>;
  onToggleSelect: (id: string) => void;
  onEnterSelectMode: () => void;
  onCancelSelectMode: () => void;
  onConfirmBatchArchive: () => void;
}) {
  // OG-03（#320）：純前端篩選狀態，不打任何請求——`filterScenarios()`
  // 只是在已載入的 `rows` 上再篩一層，`sortScenarios()` 既有排序邏輯
  // 完全不受影響（篩選在排序之後套用，順序仍由收益率＋紅燈沉底決定）。
  const [directionFilter, setDirectionFilter] = useState<DirectionFilter>("all");
  const [statusFilter, setStatusFilter] = useState<StatusFilter>("all");

  // V3.5（#483）：排序偏好記在本機；只重排已載入的清單，見 `./scenarios` 的 `sortScenarios`。
  const [sort, setSort] = useSortPreference("library");
  const sorted = sortScenarios(rows, sort);
  const sharedSymbols = new Set(
    rows.map((r) => r.symbol).filter((s, i, all) => all.indexOf(s) !== i));
  const filtered = filterScenarios(
    sorted, failures, now, directionFilter, statusFilter);

  // SW-03（#334）：標題列副標「上次整批更新 HH:MM」——純前端從已經
  // 拿到手的 `rows` 算 max，跟 SW-04（#333）手機首頁同一個判斷，零
  // 新增請求。
  const lastAnalyzedAt = rows.reduce<string | null>((latest, row) => {
    if (row.latest_analyzed_at === null) return latest;
    if (latest === null || row.latest_analyzed_at > latest) {
      return row.latest_analyzed_at;
    }
    return latest;
  }, null);

  return (
    <div className="lib-page">
      <div className="lib-header">
        <div className="lib-header-row">
          <div>
            <h1 className="lib-title">劇本庫</h1>
            <span className="caption">
              {rows.length} 個劇本
              {lastAnalyzedAt !== null &&
                ` · 上次整批更新 ${formatAnalyzedAt(lastAnalyzedAt)}`}
              {runSummary && ` · ${runSummary}`}
            </span>
          </div>
          <div className="lib-header-actions">
            {/* UX-01（#474）：垃圾桶入口在劇本庫標題列（不在導覽列）；寫出文字，與右邊
                「選取要移入垃圾桶的劇本」圖示鈕（進入多選）功能不同。 */}
            <TrashLink />
            {!selectMode && (
              <button
                className="icon-button"
                onClick={onEnterSelectMode}
                title="選取要移入垃圾桶的劇本"
                aria-label="選取要移入垃圾桶的劇本"
              >
                <TrashIcon />
              </button>
            )}
            <button className="pbtn line sm" onClick={onRefresh} disabled={busy}>
              {busy ? "刷新中……" : "重新整理"}
            </button>
          </div>
        </div>

        {/* OG-05（#324）：stats strip——放在標題列之後、篩選 chip 之前，
            讀的是「這個頁面的身分／用量」，不是列表篩選的一部分。 */}
        <UsageStatsStrip />

        {rows.length > 0 && (
          <div className="lib-filters">
            <div className="seg" role="group" aria-label="依方向篩選">
              {DIRECTION_FILTER_OPTIONS.map((opt) => (
                <button
                  key={opt.value}
                  className={directionFilter === opt.value ? "on" : ""}
                  onClick={() => setDirectionFilter(opt.value)}
                >
                  {opt.label}
                </button>
              ))}
            </div>
            <div className="seg" role="group" aria-label="依狀態篩選">
              {STATUS_FILTER_OPTIONS.map((opt) => (
                <button
                  key={opt.value}
                  className={statusFilter === opt.value ? "on" : ""}
                  onClick={() => setStatusFilter(opt.value)}
                >
                  {opt.label}
                </button>
              ))}
            </div>
          </div>
        )}

        {/* SW-10（#340，Owner 真機驗收）：這句計算口徑說明（V4／#52
            既有裁示）移除——主流程不塞解釋式文案，完整說法收進設定→
            免責聲明（`DisclaimerSection.tsx`）。 */}

        {/* role="status"：螢幕閱讀器會唸出變化，而不是讓使用者自己不斷
            回頭看畫面。進行中優先顯示「更新中」（不論是 Refresh Run 或
            單一劇本刷新），跑完才換成上一輪的「N 成功／M 失敗」摘要——
            兩者互斥，不會同時出現造成「這句話是現在還是剛才」的混淆。 */}
        {busy ? (
          <span className="caption progress" role="status">更新中……</span>
        ) : runSummary && (
          <span className="caption progress" role="status">{runSummary}</span>
        )}
      </div>

      {selectMode && (
        <div className="select-mode-bar">
          <span className="caption">選取要移入垃圾桶的劇本</span>
          <button className="text-button" onClick={onCancelSelectMode}>
            取消
          </button>
        </div>
      )}

      {rows.length === 0 ? (
        <p className="caption">還沒有劇本，按右上角「＋ 建立劇本」開始。</p>
      ) : (
        <div className="lib-table library-table pcard">
          <LibTableHead sort={sort} onSort={(family) => setSort(nextSort(sort, family))} />
          <ul className="compact-list lib-tbody">
            {filtered.map((row) => (
              <ScenarioCard
                key={row.id}
                row={row}
                failure={failures[row.id]}
                now={now}
                updating={updatingIds.has(row.id)}
                onArchive={onArchive}
                onEdit={onEdit}
                onRetry={onRetry}
                selectMode={selectMode}
                isChecked={selectedIds.has(row.id)}
                onToggleSelect={onToggleSelect}
                showMonth={sharedSymbols.has(row.symbol)}
              />
            ))}
          </ul>
        </div>
      )}

      {selectMode && (
        <div className="batch-action-bar">
          <span className="caption">已選 {selectedIds.size} 個</span>
          <button
            className="batch-pill danger"
            disabled={selectedIds.size === 0}
            onClick={onConfirmBatchArchive}
          >
            移入垃圾桶
          </button>
        </div>
      )}
    </div>
  );
}
