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
import { useId, useState, type ReactNode } from "react";

import { formatLegs, type LeaderboardBoard, type LeaderboardEntry, type RowTrend } from "./api";
import { costAndMaxLoss } from "./contractUnits";
import { formatInstant } from "./dataTimes";
import { strategyLabel } from "./detail";
import { prLabel, prSentence } from "./dispersionRank";
import OpportunityDetail, { SaveButton } from "./OpportunityDetail";
import {
  anchorGapShort, BOARD_LABELS, originalTargetText, statusSentence, unpublishedText,
  type RowActions,
} from "./opportunityText";
import { RowTrendChart, WatchStar } from "./RowTrend";
import { formatReturn, money } from "./scenarios";
import { UPSIDE_REASON_LABELS, upsideText } from "./targetUpside";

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

/** 桌面表頭（手機隱藏）：欄位順序與列一致（V3.3：多了「共識趨勢」與「操作」）。 */
export function ColumnHeads() {
  return (
    <div className="lb-colhead" aria-hidden="true">
      <span className="lb-c-rank">#</span>
      <span className="lb-c-stock">股票</span>
      <span className="lb-c-price">現價 → 平均目標價 · 漲跌</span>
      <span className="lb-c-cons">分歧率 · PR · 券商</span>
      <span className="lb-c-strat">最佳策略 · 到期日</span>
      <span className="lb-c-return">條件收益率 · 每口成本</span>
      <span className="lb-c-trend">共識趨勢（60 個月）</span>
      <span className="lb-c-actions">操作</span>
    </div>
  );
}

/** 一個群組（我的關注／系統推薦）：標題列＋清單。`headRight`：標題右側的操作；`children`：標題下的附加內容。 */
export function Board({
  sectionLabel, family, board, actions, ranked, onMore, note, headRight, children, trends, thresholds,
}: {
  sectionLabel: string;
  family: string;
  board: LeaderboardBoard | undefined;
  actions: RowActions;
  /** 目前分頁每一列的 Trend Chart 資料（隨排行榜同一次回應批次帶回）。 */
  trends?: Record<string, RowTrend>;
  thresholds?: { percentile_max: number; dispersion_max: number };
  /** 系統推薦與我的關注都顯示名次（只給參與排名的列）。 */
  ranked: boolean;
  onMore?: () => void;
  note?: string;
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
        <p className="caption lb-empty-group">目前沒有股票。</p>
      ) : (
        <ol className="lb-list">
          {entries.map((e) => {
            if (e.rank_eligible) rank += 1;
            return (
              <EntryRow key={`${sectionLabel}:${e.symbol}`} rowKey={`${sectionLabel}:${e.symbol}`}
                        entry={e} family={family}
                        rank={ranked && e.rank_eligible ? (board?.offset ?? 0) + rank : null}
                        actions={actions} trend={trends?.[e.symbol]} thresholds={thresholds} />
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
  entry, family, rank, actions, rowKey, trend, thresholds,
}: {
  rowKey: string;
  entry: LeaderboardEntry;
  family: string;
  rank: number | null;
  actions: RowActions;
  trend?: RowTrend;
  thresholds?: { percentile_max: number; dispersion_max: number };
}) {
  // 展開狀態留在這一列自己身上：排行榜重讀（逐檔發布）、排序改變時，key 不變、元件不重建，所以展開的
  // 股票、它裡面的「其他策略」「資料品質」展開狀態都不會被收掉。
  const [open, setOpen] = useState(false);
  const panelId = useId();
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
  return (
    <li className={`lb-row lb-state-${entry.state ?? "consistent"}${open ? " is-open" : ""}`}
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
            {published ? `PR ${prOk && c ? prLabel(c.percentile).replace("PR", "") : "—"}` : "—"}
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
          <RowTrendChart entry={entry} trend={trend} thresholds={thresholds} />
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
        </div>
      )}
    </li>
  );
}
