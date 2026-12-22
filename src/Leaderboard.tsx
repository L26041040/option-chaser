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

import { formatLegs, type LeaderboardBoard, type LeaderboardEntry, type RowTrend } from "./api";
import { costAndMaxLoss } from "./contractUnits";
import { formatInstant } from "./dataTimes";
import { strategyLabel } from "./detail";
import { prSentence } from "./dispersionRank";
import { PrValue } from "./prColor";
import OpportunityDetail, { SaveButton } from "./OpportunityDetail";
import {
  anchorGapShort, BOARD_LABELS, noStrategyShort, originalTargetText, sortMetric, statusSentence,
  unpublishedText, type RowActions,
} from "./opportunityText";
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

/** 桌面表頭（手機隱藏）：欄位順序與列一致（V3.3：多了「共識趨勢」與「操作」）；不用列的 class，樣式不互相牽動。 */
export function ColumnHeads() {
  return (
    <div className="lb-colhead" aria-hidden="true">
      <span>#</span>
      <span>股票</span>
      <span>現價 → 平均目標價 · 漲跌</span>
      <span>分歧率 · PR · 券商</span>
      <span>最佳策略 · 到期日</span>
      <span className="is-right">收益率 · 每口成本</span>
      <span>共識趨勢（60 個月）</span>
      <span>操作</span>
    </div>
  );
}

/** 一個群組（我的關注／系統推薦）：標題列＋清單。`headRight`：標題右側的操作；`children`：標題下的附加內容。 */
export function Board({
  sectionLabel, family, board, actions, ranked, onMore, note, headRight, children, trends, sort = "return",
  emptyText = "目前沒有股票。",
}: {
  sectionLabel: string;
  family: string;
  /** 目前的排序方式（後端 sort id）：手機收合卡片第一列的策略數值跟著它走（`sortMetric`）。 */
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
                        actions={actions} trend={trends?.[e.symbol]} sort={sort} />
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
  entry, family, rank, actions, rowKey, trend, sort,
}: {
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
  if (!wide) {
    return (
      <li ref={rowRef} className={`lb-row lb-state-${entry.state ?? "consistent"}${open ? " is-open" : ""}`}
          data-symbol={entry.symbol} data-row-key={rowKey} data-state={entry.state ?? "consistent"}>
        {/* 收合只有三塊：第一列（名次、代號、排序用的策略數值、PR、展開箭頭）、第二列（現價 → 平均目標價、漲跌幅、
            分歧率）、64 px 迷你走勢圖。關注、存成劇本、到期日、策略描述、成本、備註與詳細狀態都在展開區。 */}
        <div className={`lb-head lb-head-c${best ? "" : " no-best"}`}>
          <button type="button" className="lb-toggle" aria-expanded={open}
                  aria-controls={panelId}
                  aria-label={`${open ? "收合" : "展開"} ${entry.symbol} 的${BOARD_LABELS[family] ?? family}策略與分析師資料`}
                  onClick={() => setOpen((v) => !v)}>
            <svg className="lb-chev" width="16" height="16" viewBox="0 0 16 16" aria-hidden="true">
              <path d="M4 6l4 4 4-4" />
            </svg>
          </button>
          <div className="lbc-row1">
            <span className="lbc-rank">{rank ?? "–"}</span>
            <strong className="lbc-symbol">{entry.symbol}</strong>
            <span className={`lbc-metric${eligible && best ? " is-ranked" : ""}`}>
              {best
                ? (() => {
                  const mt = sortMetric(sort, best);
                  return (
                    <>
                      <span className="lbc-lab" data-short={mt.short !== mt.label ? mt.short : undefined}>{mt.label}</span>
                      <strong className="lbc-metric-v">{mt.text}</strong>
                    </>
                  );
                })()
                : <strong className="lbc-metric-v is-short">{noStrategyShort(entry)}</strong>}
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
            <BestStrategySection entry={entry} actions={actions} notes={notes} />
            <OpportunityDetail entry={entry} family={family} actions={actions} />
            <CollapseBottom symbol={entry.symbol} family={family} controls={panelId}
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
                aria-label={`${open ? "收合" : "展開"} ${entry.symbol} 的${BOARD_LABELS[family] ?? family}策略與分析師資料`}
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
        <span className={`lb-c lb-c-return${eligible ? " is-ranked" : ""}`}
              aria-label="條件收益率（目標價成立時）">
          {best ? formatReturn(best.target_return) : "—"}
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
        <span className="lb-c lb-c-cost">{units ? `每口 ${money(units.cost.perContract)}` : "—"}</span>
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
        <span className="lb-lab lb-lab-strat" aria-hidden="true">策略</span>
        <span className="lb-c lb-c-strat">
          {best ? `${strategyLabel(best.subtype)} ${formatLegs(best.legs)}` : "—"}
        </span>
        <span className="lb-c lb-c-expiry">
          {best ? <>{best.expiry} <span className="lb-gap">{anchorGapShort(best)}</span></> : "—"}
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
          <OpportunityDetail entry={entry} family={family} actions={actions} />
          <CollapseBottom symbol={entry.symbol} family={family} controls={panelId}
                          onCollapse={collapseFromBottom} />
        </div>
      )}
    </li>
  );
}

/**
 * 展開區最上面的「最佳策略」（手機漸進式揭露，UX-02／#475）：收合卡片拿掉的資訊與操作都在這裡——策略描述、到期日與
 * 錨點距離、條件收益率、每口成本、〔加入關注／已關注〕〔存成劇本〕（高 ≥ 44 px）、備註與狀態說明、公司名稱。
 * 沒有最佳策略時寫完整的原因（`statusSentence`）；沒有東西可存，所以沒有存成劇本。
 */
function BestStrategySection({ entry, actions, notes }: {
  entry: LeaderboardEntry; actions: RowActions; notes: ReturnType<typeof rowNotes>;
}) {
  const best = entry.best;
  const units = best ? costAndMaxLoss(best) : null;
  return (
    <section className="lb-best" aria-label={`${entry.symbol} 最佳策略`}>
      <h3 className="lb-sec-title">
        最佳策略{entry.name && <span> · {entry.symbol} {entry.name}</span>}
      </h3>
      {best && units ? (
        <dl className="lb-best-grid">
          <dt>策略</dt>
          <dd>{strategyLabel(best.subtype)} {formatLegs(best.legs)}</dd>
          <dt>到期日</dt>
          <dd>{best.expiry} <span className="lb-gap">{anchorGapShort(best)}</span></dd>
          <dt>條件收益率</dt>
          <dd className="lb-best-ret">{formatReturn(best.target_return)}</dd>
          <dt>每口成本</dt>
          <dd>{money(units.cost.perContract)}</dd>
        </dl>
      ) : (
        <p className="caption lb-best-none">{noStrategyShort(entry)}：{statusSentence(entry)}</p>
      )}
      <div className="lb-best-actions">
        <WatchStar symbol={entry.symbol} actions={actions} />
        {best && (
          <SaveButton row={best} actions={actions}
                      version={{ computed_at: entry.computed_at ?? null,
                                 consensus_snapshot_id: entry.strategy_snapshot_id ?? null }}
                      onStale={actions.onStale} />
        )}
      </div>
      {notes.length > 0 && (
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
function CollapseBottom({ symbol, family, controls, onCollapse }: {
  symbol: string; family: string; controls: string; onCollapse: () => void;
}) {
  return (
    <div className="lb-collapse-bottom">
      <button type="button" className="lb-collapse-btn" aria-controls={controls} aria-expanded="true"
              aria-label={`收合 ${symbol} 的${BOARD_LABELS[family] ?? family}策略與分析師資料（回到這一檔）`}
              onClick={onCollapse}>
        <svg width="16" height="16" viewBox="0 0 16 16" aria-hidden="true">
          <path d="M4 10l4-4 4 4" />
        </svg>
      </button>
    </div>
  );
}
