/**
 * 機會頁排行榜（V3-05／#414；V3.2 #444 依已採認設計稿重構）：一個群組（我的關注或系統推薦）一個清單，
 * 每列一檔股票，只列目前選的那一種策略類型（Call / Put 或 Spread，單選切換）的最佳策略。
 *
 * 一列回答三個問題，條件收益率是列首唯一的大數字：
 * - 股價：現價 → 平均目標價、目標漲跌幅、每口成本——這檔值得關注嗎；
 * - 共識：分歧率、集中度 PR、有效券商數——共識可信嗎；
 * - 策略：最佳策略與履約價、實際到期日、與 12 個月錨點的差距——哪個策略最有價值。
 * 沒有最大損失（買方策略與每口成本相同）。V3.3（#449）：列上直接有 60 個月 Trend Chart（精簡版）、加入關注與
 * 存成劇本——這些操作不在展開按鈕裡面，在圖上點擊或操作都不會展開這一列。展開後以券商資料為主。
 * 手機一列上下排列，桌面是有表頭的高密度表格、圖在右側（同一份標記，CSS 決定排法，見 `opportunity.css`）。
 *
 * 單檔狀態（V3.2 #443，後端判定）：只有「策略與已發布共識同版本」的列有名次；策略為上一版、尚未分析的照常
 * 顯示、不給名次，狀態行寫明原因。只讀排行榜 API（不打上游），不重新計算任何損益。
 */
import { useEffect, useId, useRef, useState, type ReactNode } from "react";

import {
  formatLegs, type LeaderboardBoard, type LeaderboardEntry, type OpportunityRow, type RowTrend,
} from "./api";
import { costAndMaxLoss } from "./contractUnits";
import { formatInstant } from "./dataTimes";
import { strategyLabel } from "./detail";
import { prSentence } from "./dispersionRank";
import { PrValue } from "./prColor";
import OpportunityDetail, { SaveButton } from "./OpportunityDetail";
import {
  anchorGapShort, BOARD_LABELS, noStrategyShort, originalTargetText, statusSentence,
  unpublishedText, type RowActions,
} from "./opportunityText";
import { SortArrow } from "./LibraryReturns";
import { nextSort, type ReturnFamily, type SortPreference } from "./sortPreference";
import { MiniTrendChart, RowTrendChart, useWide, WatchStar } from "./RowTrend";
import { formatReturn, money } from "./scenarios";
import { UPSIDE_REASON_LABELS, UPSIDE_REASON_SHORT, upsideText } from "./targetUpside";
import type { TrendReadout } from "./DispersionTrend";

// 既有測試與其他模組從這裡取用的名稱照舊匯出。
export {
  anchorGapShort, BOARD_LABELS, directionLine, expiryGapText, FAMILY_STATUS_TEXT, originalTargetText,
  priceLine, statusSentence, STATUS_LABELS, unpublishedText, type RowActions,
} from "./opportunityText";

/** 列的狀態行（單檔狀態、方向近期切換、也在另一區）。沒有任何異常回空陣列。 */
export function rowNotes(e: LeaderboardEntry): { text: string; tone: "warn" | "down" | "info" }[] {
  const notes: { text: string; tone: "warn" | "down" | "info" }[] = [];
  const c = e.consensus;
  if (c?.unpublished_as_of) {
    notes.push({ text: unpublishedText(c.unpublished_as_of), tone: "warn" });
  } else if (e.state === "stale_strategy") {
    notes.push({
      text: e.best
        ? `策略依舊共識計算（${originalTargetText(e)}）· 待重新分析`
        : "共識已更新 · 待重新分析",
      tone: "warn",
    });
  } else if (e.state === "update_failed") {
    notes.push({
      text: `更新失敗 · 保留 ${formatInstant(e.computed_at)} 的有效結果`, tone: "down",
    });
  } else if (!e.best) {
    notes.push({ text: statusSentence(e), tone: e.status === "failed" ? "down" : "warn" });
  } else if (e.status !== "done") {
    notes.push({ text: statusSentence(e), tone: "warn" });
  }
  // 目標漲跌幅算不出來（股價過舊、沒有股價…）：欄位只放「—」，原因寫在狀態行（欄位太窄放不下一句話）。
  if (c && !c.unpublished_as_of && c.target_upside_pct == null && c.target_upside_reason) {
    notes.push({ text: `目標漲跌幅：${UPSIDE_REASON_LABELS[c.target_upside_reason] ?? c.target_upside_reason}`,
                 tone: "warn" });
  }
  if (e.direction?.flipped) notes.push({ text: "方向近期切換", tone: "info" });
  if (e.other_section?.watched) notes.push({ text: "也在我的關注", tone: "info" });
  else if (e.other_section?.picks_rank) {
    const ranks = Object.values(e.other_section.picks_rank);
    if (ranks.length > 0) notes.push({ text: `也在系統推薦 第 ${ranks[0]} 名`, tone: "info" });
  }
  return notes;
}

const familyLabel = (f: string) => BOARD_LABELS[f] ?? f;

/** 排序指標是金額時，各策略欄位下面要寫的金額（每股值換成每口，同一套換算）。依報酬排序時沒有。 */
function sortAmount(sort: string, row: OpportunityRow | null): { label: string; text: string } | null {
  if (sort !== "cost" && sort !== "max_loss") return null;
  const label = sort === "cost" ? "每口成本" : "最大損失";
  if (!row) return { label, text: "—" };
  const u = costAndMaxLoss(row);
  return { label, text: money(sort === "cost" ? u.cost.perContract : u.maxLoss.perContract) };
}

/** 這一列在某一策略類型下的樣子：排行榜所屬那一類就是列本身，其他類型用同一筆分析記錄的 `by_family`。 */
function familyEntry(entry: LeaderboardEntry, family: string, f: string): LeaderboardEntry {
  if (f === family) return entry;
  const v = entry.by_family?.[f];
  return v
    ? { ...entry, family_status: null, partial_best: null, ...v, not_computed: v.not_computed }
    : { ...entry, best: null, partial_best: null, family_status: null, not_computed: true };
}

/** 結果是不是「現行版本」：版本不一致或部分完成的舊數字不標成漲色。排序那一類另看後端的排名資格。 */
function isCurrent(e: LeaderboardEntry): boolean {
  return e.status === "done" && (!e.state || e.state === "consistent" || e.state === "update_failed");
}

/**
 * 桌面表頭（手機隱藏）：欄位順序與列一致。兩類達標報酬各一欄，標題就是排序鈕（點目前這一類切換升降冪）；
 * 策略欄標明它寫的是排序那一類（D4）。
 */
export function ColumnHeads({ families, family, pref, onChange }: {
  families: readonly string[];
  /** 列上實際呈現的排序類型（新資料到之前可能還是前一個）。 */
  family: string;
  pref: SortPreference;
  onChange: (next: SortPreference) => void;
}) {
  // 只在桌面表格版面渲染：窄版面的排序鈕在排行榜上方（`LeaderboardSort`），不能同時有兩組。
  if (!useWide()) return null;
  return (
    <div className="lb-colhead">
      <span aria-hidden="true">#</span>
      <span aria-hidden="true">股票</span>
      <span aria-hidden="true">現價 → 平均目標價 · 漲跌</span>
      <span aria-hidden="true">分歧率 · PR · 券商</span>
      <span aria-hidden="true">最佳策略（{familyLabel(family)}）· 到期日</span>
      <div className="lb-colhead-returns" role="group" aria-label="排序依據的策略類型">
        {(families as ReturnFamily[]).map((f) => {
          const on = pref.family === f;
          return (
            <button key={f} type="button" className={on ? "on" : ""} aria-pressed={on}
                    onClick={() => onChange(nextSort(pref, f))}>
              {familyLabel(f)}{on && <> <SortArrow direction={pref.direction} /></>}
            </button>
          );
        })}
      </div>
      <span aria-hidden="true">共識趨勢（60 個月）</span>
      <span aria-hidden="true">操作</span>
    </div>
  );
}

/** 一個群組（我的關注／系統推薦）：標題列＋清單。`headRight`：標題右側的操作；`children`：標題下的附加內容。 */
export function Board({
  sectionLabel, family, board, actions, ranked, onMore, note, headRight, children, trends, sort = "return",
  emptyText = "目前沒有股票。", families,
}: {
  /** 全域政策啟用的策略類型：每一列並陳這幾類。 */
  families?: readonly string[];
  sectionLabel: string;
  family: string;
  /** 目前的排序指標（後端 sort id）：成本／最大損失時，各策略的金額寫在自己的報酬下面。 */
  sort?: string;
  board: LeaderboardBoard | undefined;
  actions: RowActions;
  /** 目前分頁每一列的 Trend Chart 資料（隨排行榜同一次回應批次帶回）。 */
  trends?: Record<string, RowTrend>;
  thresholds?: { percentile_max: number; dispersion_max: number };
  /** 系統推薦與我的關注都顯示名次（只給參與排名的列）。 */
  ranked: boolean;
  onMore?: () => void;
  note?: string;
  /** 這個群組一列都沒有時寫什麼。 */
  emptyText?: string;
  headRight?: ReactNode;
  children?: ReactNode;
}) {
  const label = BOARD_LABELS[family] ?? family;
  let rank = 0;
  const entries = board?.entries ?? [];
  return (
    <section className="lb-group" aria-label={`${sectionLabel}：${label}`}>
      <div className="lb-group-head">
        <h2 className="lb-group-title">{sectionLabel}</h2>
        {note && <span className="caption lb-group-note">{note}</span>}
        {headRight && <div className="lb-group-right">{headRight}</div>}
      </div>
      {children}
      {entries.length === 0 ? (
        <p className="caption lb-empty-group">{emptyText}</p>
      ) : (
        <ol className="lb-list">
          {entries.map((e) => {
            if (e.rank_eligible) rank += 1;
            return (
              <EntryRow key={`${sectionLabel}:${e.symbol}`} rowKey={`${sectionLabel}:${e.symbol}`}
                        entry={e} family={family}
                        rank={ranked && e.rank_eligible ? (board?.offset ?? 0) + rank : null}
                        actions={actions} trend={trends?.[e.symbol]} sort={sort}
                        shown={families ?? Object.keys(e.by_family ?? { [family]: true })} />
            );
          })}
        </ol>
      )}
      {onMore && board && board.offset + entries.length < board.total && (
        <button type="button" className="pbtn line lb-more" onClick={onMore}>
          顯示更多（還有 {board.total - board.offset - entries.length} 檔）
        </button>
      )}
    </section>
  );
}

function EntryRow({
  entry, family, rank, actions, rowKey, trend, sort, shown,
}: {
  shown: readonly string[];
  sort: string;
  rowKey: string;
  entry: LeaderboardEntry;
  family: string;
  rank: number | null;
  actions: RowActions;
  trend?: RowTrend;
}) {
  // 展開狀態留在這一列自己身上：排行榜重讀（逐檔發布）、排序改變時，key 不變、元件不重建，所以展開的
  // 股票、它裡面的「其他策略」「資料品質」展開狀態都不會被收掉。
  const [open, setOpen] = useState(false);
  const panelId = useId();
  // V3.5-UX-01（#482）：展開內容底部的收合箭頭。收合後把視窗定位回這一檔（頂欄不遮住：`.lb-row` 的
  // `scroll-margin-top`），鍵盤焦點回到這一檔的展開鈕（底部箭頭收合後就消失了）。
  const rowRef = useRef<HTMLLIElement>(null);
  const [returnToRow, setReturnToRow] = useState(false);
  useEffect(() => {
    if (!returnToRow || open) return;
    const row = rowRef.current;
    row?.scrollIntoView?.({ block: "start" });
    row?.querySelector<HTMLElement>(".lb-toggle")?.focus({ preventScroll: true });
    setReturnToRow(false);
  }, [returnToRow, open]);
  const collapseFromBottom = () => { setOpen(false); setReturnToRow(true); };
  // 桌面表格版面（≥ 1240px）：資訊與操作都在列上；更窄（手機、平板）：漸進式揭露（UX-02／#475 方案 C）——收合只留
  // 快速比較要用的資訊，其餘移到展開區。同一份資料、同一組元件，只是排法不同。
  const wide = useWide();
  const [readout, setReadout] = useState<TrendReadout | null>(null);
  const best = entry.best;
  const units = best ? costAndMaxLoss(best) : null;
  const c = entry.consensus;
  const published = c !== null && !c.unpublished_as_of;
  const eligible = entry.rank_eligible === true;
  const notes = rowNotes(entry);
  const upsidePct = c?.target_upside_pct ?? null;
  const dispersionPct = c?.dispersion === null || c?.dispersion === undefined
    ? null : c.dispersion * 100;
  const prOk = c !== null && c.status !== "insufficient_history" && c.percentile !== null;
  const prTitle = c ? prSentence(c.percentile, c.status) : undefined;
  const cells = shown.map((f) => {
    const e = familyEntry(entry, family, f);
    const row = e.best;
    const up = row !== null && (f === family ? eligible : isCurrent(e));
    return { f, e, row, up, amount: sortAmount(sort, row) };
  });
  const hasAmount = sort === "cost" || sort === "max_loss";
  // 兩類都沒有結果、而且是同一個原因（整檔計算失敗、尚未分析…）：手機第一列只寫一次。
  const reasons = cells.map((x) => (x.row ? null : noStrategyShort(x.e)));
  const oneReason = reasons[0] !== null && reasons.every((r) => r === reasons[0]) ? reasons[0] : null;
  if (!wide) {
    return (
      <li ref={rowRef} className={`lb-row lb-state-${entry.state ?? "consistent"}${open ? " is-open" : ""}`}
          data-symbol={entry.symbol} data-row-key={rowKey} data-state={entry.state ?? "consistent"}>
        {/* 收合只有三塊：第一列（名次、代號、排序用的策略數值、PR、展開箭頭）、第二列（現價 → 平均目標價、漲跌幅、
            分歧率）、64 px 迷你走勢圖。關注、存成劇本、到期日、策略描述、成本、備註與詳細狀態都在展開區。 */}
        <div className={`lb-head lb-head-c${best ? "" : " no-best"}`}>
          <button type="button" className="lb-toggle" aria-expanded={open}
                  aria-controls={panelId}
                  aria-label={`${open ? "收合" : "展開"} ${entry.symbol} 的策略與分析師資料`}
                  onClick={() => setOpen((v) => !v)}>
            <svg className="lb-chev" width="16" height="16" viewBox="0 0 16 16" aria-hidden="true">
              <path d="M4 6l4 4 4-4" />
            </svg>
          </button>
          <div className={`lbc-row1${hasAmount ? " has-amt" : ""}`}>
            <span className="lbc-rank">{rank ?? "–"}</span>
            <strong className="lbc-symbol">{entry.symbol}</strong>
            <span className={`lbc-metric${eligible && best ? " is-ranked" : ""}`}>
              {oneReason !== null ? (
                <strong className="lbc-metric-v is-short lbc-all">{oneReason}</strong>
              ) : cells.map(({ f, e, row, up, amount }) => (
                <span key={f} data-family={f}
                      className={`lbc-cell${f === family ? " is-sort" : ""}${up ? " is-up" : ""}`}>
                  <span className="lbc-lab">{familyLabel(f)}</span>
                  <strong className={`lbc-metric-v${row ? "" : " is-short"}`}>
                    {row ? formatReturn(row.target_return) : noStrategyShort(e)}
                  </strong>
                  {amount && (
                    <span className="lbc-amt"><span className="sr-only">{amount.label} </span>{amount.text}</span>
                  )}
                </span>
              ))}
            </span>
            <span className="lbc-pr" title={prTitle}>
              {/* 未發布／沒有有效 PR：數字位置的「—」是灰色（規格 §3.7「無有效 PR＝灰色」）。 */}
              <PrValue percentile={published && c && prOk ? c.percentile : null} status={c?.status} />
            </span>
          </div>
          <div className="lbc-row2">
            <span className="lbc-price">
              {!published || !c ? <span className="lbc-short">尚未發布</span> : (
                <>
                  <span className="lb-c-spot">{c.price != null ? money(c.price) : <span className="lbc-short">無現價</span>}</span>
                  <span className="lb-arrow" aria-hidden="true">→</span>
                  <strong className="lb-c-target">{c.mean != null ? money(c.mean) : <span className="lbc-short">無目標價</span>}</strong>
                  {c.price != null && c.mean != null && (
                    <span className={`lb-c-upside${upsidePct !== null && upsidePct < 0 ? " is-down" : " is-up"}`}
                          title={upsidePct === null ? upsideText(c) : undefined}>
                      {upsidePct === null
                        ? <span className="lbc-short">{UPSIDE_REASON_SHORT[c.target_upside_reason ?? "no_price"]}</span>
                        : upsideText(c)}
                    </span>
                  )}
                </>
              )}
            </span>
            <span className="lbc-disp" aria-live="off">
              {readout !== null ? (
                <>
                  <span className="lbc-lab">{readout.label}</span>
                  <strong className="lbc-disp-v">{readout.value}</strong>
                </>
              ) : published && dispersionPct !== null ? (
                <>
                  <span className="lbc-lab">分歧率</span>
                  <strong className="lbc-disp-v">{dispersionPct.toFixed(1)}%</strong>
                </>
              ) : published ? <span className="lbc-short">資料不足</span> : null}
            </span>
          </div>
          <div className="lbc-chart" aria-label={`${entry.symbol} 共識趨勢`}>
            <MiniTrendChart entry={entry} trend={trend} onReadout={setReadout} />
          </div>
        </div>
        {open && (
          <div id={panelId} className="lb-detail">
            <BestStrategySection entry={entry} actions={actions} notes={notes} cells={cells} />
            <OpportunityDetail entry={entry} family={family} actions={actions} />
            <CollapseBottom symbol={entry.symbol} controls={panelId}
                            onCollapse={collapseFromBottom} />
          </div>
        )}
      </li>
    );
  }
  return (
    <li ref={rowRef} className={`lb-row lb-state-${entry.state ?? "consistent"}${open ? " is-open" : ""}`}
        data-symbol={entry.symbol} data-row-key={rowKey} data-state={entry.state ?? "consistent"}>
      {/* 整列可點展開：展開按鈕是蓋在整列底下的透明按鈕（`.lb-toggle`），文字格不接收點擊（穿透到按鈕）；
          圖與操作按鈕在它上面、自己接收操作——所以在圖上滑動、按「加入關注」「存成劇本」都不會展開這一列，
          也沒有「按鈕裡面再放按鈕」。 */}
      <div className={`lb-head${best ? "" : " no-best"}`}>
        <button type="button" className="lb-toggle" aria-expanded={open}
                aria-controls={panelId}
                aria-label={`${open ? "收合" : "展開"} ${entry.symbol} 的策略與分析師資料`}
                onClick={() => setOpen((v) => !v)}>
          <svg className="lb-chev" width="16" height="16" viewBox="0 0 16 16" aria-hidden="true">
            <path d="M4 6l4 4 4-4" />
          </svg>
        </button>
        <span className="lb-c lb-c-rank">{rank ?? "–"}</span>
        <span className="lb-c lb-c-stock">
          <strong className="lb-symbol">{entry.symbol}</strong>
          {entry.name && <span className="lb-name">{entry.name}</span>}
        </span>
        <span className="lb-lab lb-lab-price" aria-hidden="true">股價</span>
        <span className="lb-c lb-c-price">
          <span className="lb-c-spot">{published && c.price != null ? money(c.price) : "—"}</span>
          <span className="lb-arrow" aria-hidden="true">→</span>
          <strong className="lb-c-target">{published && c.mean != null ? money(c.mean) : "—"}</strong>
          <span className={`lb-c-upside${upsidePct !== null && upsidePct < 0 ? " is-down" : " is-up"}`}
                title={published && c && upsidePct === null ? upsideText(c) : undefined}>
            {published && c ? (upsidePct === null ? "—" : upsideText(c)) : ""}
          </span>
        </span>
        <span className="lb-lab lb-lab-cons" aria-hidden="true">共識</span>
        <span className="lb-c lb-c-cons">
          <span className="lb-c-disp">
            {published && dispersionPct !== null ? `分歧 ${dispersionPct.toFixed(1)}%` : "—"}
          </span>
          <span className="lb-c-pr" title={prTitle}>
            {published && c ? <PrValue percentile={prOk ? c.percentile : null} status={c.status} space /> : "—"}
          </span>
          <span className="lb-c-n">{published && c ? `${c.n_analysts} 家` : "—"}</span>
        </span>
        <span className="lb-c lb-c-strat">
          {best ? (
            <><span className="lb-fam-chip">{familyLabel(family)}</span> {strategyLabel(best.subtype)} <span className="lb-c-legs">{formatLegs(best.legs)}</span></>
          ) : "—"}
        </span>
        <span className="lb-c lb-c-meta">
          <span className="lb-c-expiry">
            {best ? <>{best.expiry} <span className="lb-gap">{anchorGapShort(best)}</span></> : "—"}
          </span>
          {/* D4：成本跟著排序那一類；排序指標本身是金額時，金額改寫在兩類各自的欄位裡，這裡不重複。 */}
          {!hasAmount && units && <span className="lb-c-cost">每口 {money(units.cost.perContract)}</span>}
        </span>
        <span className="lb-c lb-c-returns">
          {cells.map(({ f, e, row, up, amount }) => (
            <span key={f} data-family={f} aria-label={`${familyLabel(f)} 條件收益率`}
                  className={`lb-c-ret${f === family ? " lb-c-return" : ""}${up ? " is-ranked" : ""}${row ? "" : " is-short"}`}>
              <strong>{row ? formatReturn(row.target_return) : noStrategyShort(e)}</strong>
              {amount && <span className="lb-c-amt">{amount.label === "每口成本" ? "每口" : "損失"} {amount.text}</span>}
            </span>
          ))}
        </span>
        <div className="lb-c lb-c-trend" aria-label={`${entry.symbol} 共識趨勢`}>
          <RowTrendChart entry={entry} trend={trend} />
        </div>
        <div className="lb-c lb-c-actions">
          <WatchStar symbol={entry.symbol} actions={actions} />
          {best && (
            <SaveButton row={best} actions={actions}
                        version={{ computed_at: entry.computed_at ?? null,
                                   consensus_snapshot_id: entry.strategy_snapshot_id ?? null }}
                        onStale={actions.onStale} />
          )}
        </div>
        {notes.length > 0 && (
          <span className="lb-c lb-c-note">
            {notes.map((n) => (
              <span key={n.text} className={`lb-note lb-note-${n.tone}`}>{n.text}</span>
            ))}
          </span>
        )}
      </div>
      {open && (
        <div id={panelId} className="lb-detail">
          <BestStrategySection entry={entry} actions={actions} cells={cells} />
          <OpportunityDetail entry={entry} family={family} actions={actions} />
          <CollapseBottom symbol={entry.symbol} controls={panelId}
                          onCollapse={collapseFromBottom} />
        </div>
      )}
    </li>
  );
}

/**
 * 展開區最上面的「最佳策略」（V3.5／#495）：啟用的策略類型各一段——策略描述、到期日與錨點距離、條件收益率、
 * 每口成本與自己的〔存成劇本〕。沒有最佳策略的那一段寫完整原因（`statusSentence`），沒有東西可存。
 * 手機（方案 C）另在這裡放〔加入關注／已關注〕、備註與公司名稱（收合卡片上沒有）；桌面這些已經在列上。
 */
function BestStrategySection({ entry, actions, notes, cells }: {
  entry: LeaderboardEntry; actions: RowActions; notes?: ReturnType<typeof rowNotes>;
  cells: { f: string; e: LeaderboardEntry; row: OpportunityRow | null }[];
}) {
  return (
    <section className="lb-best" aria-label={`${entry.symbol} 最佳策略`}>
      {notes && entry.name && <p className="caption lb-best-name">{entry.symbol} {entry.name}</p>}
      <div className="lb-best-pair">
        {cells.map(({ f, e, row }) => {
          const units = row ? costAndMaxLoss(row) : null;
          return (
            <section key={f} className="lb-best-fam" aria-label={`${entry.symbol} 最佳 ${familyLabel(f)} 策略`}>
              <h3 className="lb-sec-title">最佳 {familyLabel(f)} 策略</h3>
              {row && units ? (
                <>
                  <dl className="lb-best-grid">
                    <dt>策略</dt>
                    <dd>{strategyLabel(row.subtype)} {formatLegs(row.legs)}</dd>
                    <dt>到期日</dt>
                    <dd>{row.expiry} <span className="lb-gap">{anchorGapShort(row)}</span></dd>
                    <dt>條件收益率</dt>
                    <dd className="lb-best-ret">{formatReturn(row.target_return)}</dd>
                    <dt>每口成本</dt>
                    <dd>{money(units.cost.perContract)}</dd>
                  </dl>
                  <div className="lb-best-actions">
                    <SaveButton row={row} actions={actions}
                                version={{ computed_at: entry.computed_at ?? null,
                                           consensus_snapshot_id: entry.strategy_snapshot_id ?? null }}
                                onStale={actions.onStale} />
                  </div>
                </>
              ) : (
                <p className="caption lb-best-none">{noStrategyShort(e)}：{statusSentence(e)}</p>
              )}
            </section>
          );
        })}
      </div>
      {notes && (
        <div className="lb-best-actions">
          <WatchStar symbol={entry.symbol} actions={actions} />
        </div>
      )}
      {notes && notes.length > 0 && (
        <div className="lb-best-notes">
          {notes.map((n) => (
            <span key={n.text} className={`lb-note lb-note-${n.tone}`}>{n.text}</span>
          ))}
        </div>
      )}
    </section>
  );
}

/** V3.5-UX-01（#482）：展開內容最底部的向上收合箭頭——只有圖示、沒有說明文字（讀屏器名稱含標的代號與策略類型）。
 *  熱區 44×44（不小於既有展開箭頭）。只在展開時出現（呼叫端放在 `open &&` 裡）。 */
function CollapseBottom({ symbol, controls, onCollapse }: {
  symbol: string; controls: string; onCollapse: () => void;
}) {
  return (
    <div className="lb-collapse-bottom">
      <button type="button" className="lb-collapse-btn" aria-controls={controls} aria-expanded="true"
              aria-label={`收合 ${symbol} 的策略與分析師資料（回到這一檔）`}
              onClick={onCollapse}>
        <svg width="16" height="16" viewBox="0 0 16 16" aria-hidden="true">
          <path d="M4 10l4-4 4 4" />
        </svg>
      </button>
    </div>
  );
}
