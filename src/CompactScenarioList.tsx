/**
 * 手機首頁的劇本庫（MVP-v2／#77、#82 起；V3.5／#483 改為雙策略並列）。
 *
 * 一張卡兩列：第一列＝標的、方向、至多一個狀態標籤、現價→目標價（漲跌幅）；第二列＝
 * 「Call / Put 報酬」「Spread 報酬」兩格與編輯／封存。冠軍策略、履約價、到期日、資料
 * 時間、價格區間與「來自機會」註記在詳細頁（配置稿：
 * `docs/spec/options-scanner/library-dual-strategy-layout.md`）。排序控制在清單上方，
 * 只重排已載入的資料。
 *
 * 整列仍是真正的連結（不是掛 `onClick` 的 div）：長按可複製、返回手勢可用、鍵盤與
 * 螢幕閱讀器也認得。編輯／封存鈕不能巢狀在 `<a>` 裡（互動元素不可巢狀互動元素），
 * 因此是 `<a>` 的手足、用 CSS 疊在第二列右側。
 */
import type { RefreshFailure, ScenarioSummary } from "./api";
import { CheckIcon, EditIcon, TrashIcon } from "./icons";
import { formatMove } from "./detail";
import { detailHash } from "./route";
import StockLogo from "./StockLogo";
import {
  cardFailureHeadline,
  cardFailureVariant,
  deriveDirectionTag,
  directionTagClass,
  directionTagLabel,
  failureLabel,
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
} from "./scenarios";
import { RETURN_COLUMNS, ReturnValue, SortArrow } from "./LibraryReturns";
import { nextSort } from "./sortPreference";
import { useSortPreference } from "./useSortPreference";
import { useCountdownSeconds } from "./useCountdown";

function CompactScenarioCard({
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
   *  徽章、列項反灰、點擊不導向詳細頁。這個劇本自己的結果一落地
   *  （成功或失敗）就立刻從 `updatingIds` 移除、解鎖，不等同批其他
   *  劇本跑完。 */
  updating: boolean;
  onArchive: (id: string) => void;
  onEdit: (id: string) => void;
  onRetry: (id: string) => void;
  /** TR6（#91）：批次選取模式——checkbox 取代單筆刪除鈕，整列改成點下
   *  去是選取而不是進詳細頁。 */
  selectMode: boolean;
  isChecked: boolean;
  onToggleSelect: (id: string) => void;
  /** 清單裡有同一個代號的其他劇本——只在這時才在代號旁標目標年月，讓兩張卡分得出來。 */
  showMonth: boolean;
}) {
  const who = `${row.symbol} ${row.target_month}`;
  const signal = scenarioSignal(row, failure);
  // OG-09（#319）：方向標籤——只是把既有 T08／#225 衍生方向語意畫出來，
  // 尚未分析過（`spot === null`）時回傳 `null`、不畫任何標籤。
  const direction = deriveDirectionTag(row.spot, row.target_price);
  // 目標價所需漲跌幅（SW-10／#340）；`spot` 為 `null`（尚未分析）時不畫。
  const requiredMove = requiredMovePct(row.spot, row.target_price);
  const statusTag = scenarioStatusTag(row, updating, now);
  // REPAIR-05（#242，OD-03）：刷新失敗的兩態——`updating` 與 `failure`
  // 是兩個獨立 state，`cardFailureVariant` 已經把兩者互斥的判準收進
  // 純函式，這裡只讀結果決定要不要反灰、顯示哪一句頭條。
  const failureVariant = cardFailureVariant(row, failure, updating);
  // SCALE-05（#260，AC-3）：只在限流失敗時才有倒數可言。
  const rateLimitRemaining = useCountdownSeconds(
    failure?.rateLimit?.blocked_until ?? null);
  const cardClass = [
    "compact-card", updating && "locked", failureVariant && "failed",
  ].filter(Boolean).join(" ");

  return (
    // 這裡的 `isChecked` 是批次選取狀態，跟桌面版 `.card.selected`
    // （master/detail 目前選中的劇本）是不同概念——compact row 沒有
    // 對應的常駐詳細頁高亮，選取狀態完全交給下面的 checkbox 外觀表達，
    // 不重用會撞名的 class。
    // A2：`id` 供 `App.tsx` 建立成功後查找、捲動並聚焦這張卡片——
    // 只是一個 DOM 錨點，不影響任何既有渲染或排序邏輯。
    <li className={cardClass} id={scenarioRowDomId(row.id)}>
      {/* 編輯／封存疊在「這一塊」（tap 區）的右下角，而不是整張 `<li>` 的
          右下角——code review 抓到的真實回歸：`.compact-notice`（刷新
          失敗時才出現）是接在 tap 區後面的正常流內容，會把卡片整體
          撐高；封存鈕若相對整張卡片定位，失敗時就會飄到 notice 的
          右下角，正好疊在「重試」鈕上，使用者想點重試卻誤觸封存。
          `position: relative` 收在這層 wrapper，封存鈕的錨點永遠是
          tap 區本身的高度，跟 notice 在不在完全無關。 */}
      <div className="compact-card-tap-area">
        {/* 不掛 `aria-label`：那會取代連結內容當成可及名稱，螢幕閱讀器
            就只聽得到症狀簡述，三層資訊全部被吃掉。改在結尾補一段只有
            輔助技術讀得到的字（沿用 `ScenarioList.tsx` 既有寫法）。 */}
        {/* TR6（#91）：批次選取模式時整列攔截點擊改成切換選取，不導向
            詳細頁——`preventDefault` 而不是換成 `<button>`，內容結構
            完全不用重寫一份（沿用 `ScenarioList.tsx` 同一種做法）。
            PC-05（#202）：`updating` 時同樣攔截點擊、不導向詳細頁——但
            `selectMode` 優先判斷（AC：既有批次選取互動不受這張票影響，
            更新中的列項一樣勾得起來）。`href` 仍然保留，CSS 用
            `opacity` 反灰而不是 `pointer-events: none`——Playwright
            一般點擊才驗證得出「按下去沒有導航」。 */}
        <a className="compact-card-tap" href={detailHash(row.id)}
           onClick={(e) => {
             if (selectMode) {
               e.preventDefault();
               onToggleSelect(row.id);
             } else if (updating) {
               e.preventDefault();
             }
           }}>
          {/* 第一列：身分＋價格劇本；第二列：兩類報酬（V3.5／#483）。 */}
          <div className="compact-main-row">
            {selectMode && (
              <span
                className={isChecked ? "row-checkbox checked" : "row-checkbox"}
                aria-hidden="true"
              >
                {isChecked && <CheckIcon />}
              </span>
            )}
            {/* 真實品牌 Logo，找不到就整個消失、只留代號文字（`StockLogo`）。 */}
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
            {/* 現價放在目標價前面——沒有現價當基準，一個目標價只是孤立數字。
                窄螢幕帶狀態標籤時整段換到下一行（配置稿 §7 定案）。 */}
            <span className="compact-price-row">
              <span className="compact-spot">{moneyOrDash(row.spot)}</span>
              {" → "}
              <b>{money(row.target_price)}</b>
              {requiredMove !== null && (
                <span className={`compact-required-move ${requiredMove >= 0 ? "positive" : "negative"}`}>
                  {" "}{formatMove(requiredMove)}
                </span>
              )}
            </span>
          </div>

          <div className="compact-returns">
            {RETURN_COLUMNS.map((c) => (
              <span className="ret-cell" data-family={c.family} key={c.family}>
                <span className="ret-label">{c.label}</span>
                <ReturnValue returns={row.family_returns} family={c.family} />
              </span>
            ))}
          </div>

          <span className="sr-only">
            {updating ? `更新中；查看 ${who} 詳細（顯示上一輪的舊資料）`
                      : `${signalLabel(signal)}；查看 ${who} 詳細`}
          </span>
        </a>

        {/* 入口不搶戲——圖示鈕疊在第二列右側（兩格報酬讓出這塊寬度）。TR6（#91）：
            批次選取模式下已經有 checkbox，不同時顯示兩種「選它」的方式。 */}
        {/* #132：編輯入口排在垃圾桶旁，同樣是不搶戲的圖示鈕——視覺層級
            不該高於劇本本身。手機只給圖示，可及名稱交給 aria-label。 */}
        {!selectMode && (
          <div className="compact-actions">
            <button
              className="icon-button"
              onClick={() => onEdit(row.id)}
              aria-label={`編輯 ${who}`}
            >
              <EditIcon />
            </button>
            <button
              className="icon-button"
              onClick={() => onArchive(row.id)}
              aria-label={`封存 ${who}`}
            >
              <TrashIcon />
            </button>
          </div>
        )}
      </div>

      {/* #68：已過期優先於刷新失敗；REPAIR-05（#242）：`updating` 期間
          同樣不顯示（沿用詳細頁 `ScenarioDetail.tsx` 既有的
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
              {/* SCALE-05（#260，AC-2）：限流失敗改講「誰的問題、還要
                  等多久」（結構化倒數，不是解析 message 字串）。 */}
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

export default function CompactScenarioList({
  rows,
  failures,
  updatingIds,
  now,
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
  onArchive: (id: string) => void;
  onEdit: (id: string) => void;
  onRetry: (id: string) => void;
  /** TR6（#91）：批次選取移入垃圾桶，語意同 `ScenarioList.tsx`。 */
  selectMode: boolean;
  selectedIds: ReadonlySet<string>;
  onToggleSelect: (id: string) => void;
  onEnterSelectMode: () => void;
  onCancelSelectMode: () => void;
  onConfirmBatchArchive: () => void;
}) {
  const [sort, setSort] = useSortPreference("library");
  if (rows.length === 0) {
    return <p className="caption">還沒有劇本，按上面的「＋ 建立劇本」開始。</p>;
  }
  const sorted = sortScenarios(rows, sort);
  const sharedSymbols = new Set(
    rows.map((r) => r.symbol).filter((s, i, all) => all.indexOf(s) !== i));
  return (
    <>
      {/* SW-10（#340，Owner 真機驗收）：原本這裡跟大卡片版式一樣印一句
          計算口徑說明（V4／#52 既有裁示），現在移除——完整說法收進
          設定→免責聲明（`DisclaimerSection.tsx`）。批次選取入口本身
          單獨保留在這一列右側，不需要靠這句說明文字撐起這一整行。
          TR6（#91）：批次選取入口貼在同一列右側。 */}
      <div className="yield-note-row">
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
      </div>

      {selectMode && (
        <div className="select-mode-bar">
          <span className="caption">選取要移入垃圾桶的劇本</span>
          <button className="text-button" onClick={onCancelSelectMode}>
            取消
          </button>
        </div>
      )}

      {/* 排序控制在清單上方、不在每張卡上（配置稿 §3）。只重排已載入的資料。 */}
      <div className="library-sort">
        <span className="library-sort-label" aria-hidden="true">排序</span>
        <div className="seg" role="group" aria-label="排序">
          {RETURN_COLUMNS.map((c) => {
            const on = sort.family === c.family;
            return (
              <button
                key={c.family}
                type="button"
                className={on ? "on" : ""}
                aria-pressed={on}
                data-direction={on ? sort.direction : undefined}
                onClick={() => setSort(nextSort(sort, c.family))}
              >
                {c.label}
                {on && <> <SortArrow direction={sort.direction} /></>}
              </button>
            );
          })}
        </div>
      </div>

      <ul className="compact-list library-list pcard">
        {sorted.map((row) => (
          <CompactScenarioCard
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
    </>
  );
}
