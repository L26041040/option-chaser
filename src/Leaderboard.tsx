/**
 * 機會頁排行榜（V3-05／#414）：一個區塊（我的關注或系統推薦）裡，每個勾選的
 * 策略類型一張獨立排行榜，不混排；每檔股票只列該類型的最佳策略，展開才看引擎
 * 已分析的其他合格策略與共識明細。
 *
 * 版面依 #159 設計與 Owner/GPT 七項修訂：
 * - 列上只放決策資訊：股票、股價→平均目標價（目標漲跌幅）、策略與到期日、
 *   策略報酬、成本與最大損失（**每口為主**，每股為輔）、狀態。
 * - PR、分析師分歧率、有效券商數只在展開明細裡。
 * - 狀態各自清楚：已完成、計算中、待計算（個人條件、有額度）、失敗、過期、
 *   無合格策略、無法計算。
 * - 手機：同一份標記，CSS 把一列收成三行，不用大卡片。
 *
 * 只讀排行榜 API（不打上游），不重新計算任何損益。
 */
import { useEffect, useId, useState } from "react";

import {
  formatLegs,
  getLeaderboardDetail,
  type AnalysisStatus,
  type DirectionInfo,
  type FamilyStatusCode,
  type LeaderboardBoard,
  type LeaderboardDetail,
  type LeaderboardEntry,
  type OpportunityRow,
} from "./api";
import ConsensusDetailToggle from "./ConsensusDetail";
import { costAndMaxLoss } from "./contractUnits";
import { strategyLabel } from "./detail";
import { prLabel } from "./dispersionRank";
import MetricInfo from "./MetricInfo";
import { formatReturn, money } from "./scenarios";
import { detailHash } from "./route";
import { upsideText } from "./targetUpside";

/** 策略類型的白話名稱（#413／#414：Call / Put、Spread、Butterfly）。 */
export const BOARD_LABELS: Record<string, string> = {
  "single-leg": "Call / Put",
  "vertical-spread": "Spread",
  "butterfly": "Butterfly",
};

export const STATUS_LABELS: Record<AnalysisStatus, string> = {
  done: "已完成",
  queued: "計算中",
  pending: "待計算",
  failed: "失敗",
  stale: "過期",
  no_candidates: "無合格策略",
  unavailable: "無法計算",
};

/**
 * 沒有最佳策略的四種獨立原因（V3.1-T3／#424）。文案前端自己一份（後端 `FAMILY_STATUS_
 * LABELS` 同一組字，有測試守著兩邊一致）：到期日不足、無正報酬、方向不明確、真正沒有
 * 合格策略各說各的，不混成同一句。
 */
export const FAMILY_STATUS_TEXT: Record<FamilyStatusCode, { label: string; sentence: string }> = {
  expiry_insufficient: {
    label: "選擇權到期日不足",
    sentence: "選擇權到期日不足：可用的到期日都早於目標月份，不能當 12 個月目標的策略",
  },
  no_profitable_strategy: {
    label: "目標價成立仍無獲利策略",
    sentence: "目標價成立仍無獲利策略：最佳策略在股價達到平均目標價時報酬不大於 0，不列入推薦",
  },
  direction_unclear: {
    label: "方向不明確",
    sentence: "方向不明確：目標價等於現價，看不出 Call 或 Put；不是沒有可用策略",
  },
  no_candidates: {
    label: "沒有合格策略",
    sentence: "這個策略類型沒有合格策略",
  },
};

const DIRECTION_TEXT: Record<string, string> = {
  bullish: "看漲（Call 方向）", bearish: "看跌（Put 方向）", flat: "不明確（目標價＝現價）",
};

/** 方向依據一句話：現價、平均目標價、方向、目標漲跌幅。 */
export function directionLine(d: DirectionInfo): string {
  const move = d.target_move === null || d.target_move === undefined
    ? "—" : `${d.target_move >= 0 ? "+" : ""}${(d.target_move * 100).toFixed(2)}%`;
  const price = (x: number | null) => (x === null || x === undefined ? "—" : money(x));
  return `現價 ${price(d.spot)} → 平均目標價 ${price(d.target_price)}（${move}）· `
    + `${(d.direction && DIRECTION_TEXT[d.direction]) ?? "—"}`;
}

/** 沒有最佳策略可顯示時，列上那一句話。 */
function statusSentence(e: LeaderboardEntry): string {
  if (e.family_status && (e.status === "done" || e.status === "no_candidates")) {
    return FAMILY_STATUS_TEXT[e.family_status.code]?.sentence ?? e.family_status.message;
  }
  switch (e.status) {
    case "queued":
      return "計算中，算好會自動出現";
    case "pending":
      return "待計算：只符合你的個人條件，排隊等每日額度，算好會自動出現";
    case "failed":
      return `失敗，會自動重試${e.error ? `：${e.error}` : ""}`;
    case "no_candidates":
      return "這個策略類型沒有合格策略";
    case "unavailable":
      return "沒有平均目標價，無法計算";
    case "stale":
      return "結果過期，等待重新計算";
    default:
      return "這個策略類型沒有合格策略";
  }
}

const perContract = (x: number) => `${money(x)}／口`;
const perShare = (x: number) => `${money(x)}／股`;

export function priceLine(e: { consensus: LeaderboardEntry["consensus"] }): string {
  const c = e.consensus;
  if (!c) return "—";
  const price = c.price === null || c.price === undefined ? "—" : money(c.price);
  const mean = c.mean === null || c.mean === undefined ? "—" : money(c.mean);
  return `${price} → ${mean}（${upsideText(c)}）`;
}

export interface RowActions {
  /** 這一列存成劇本；回傳劇本 id（存好後原地顯示「看劇本」）。 */
  onSave: (row: OpportunityRow) => Promise<string>;
  /** 系統推薦：加入／移出我的關注。我的關注：移除。 */
  watched?: (symbol: string) => boolean;
  onToggleWatch?: (symbol: string) => void;
}

export function Board({
  sectionLabel, family, board, actions, ranked, onMore,
}: {
  sectionLabel: string;
  family: string;
  board: LeaderboardBoard;
  actions: RowActions;
  /** 系統推薦顯示名次；我的關注不顯示。 */
  ranked: boolean;
  onMore?: () => void;
}) {
  const label = BOARD_LABELS[family] ?? family;
  let rank = 0;
  return (
    <section className="lb-board" aria-label={`${sectionLabel}：${label}`}>
      <h3 className="lb-board-title">{label}</h3>
      {board.entries.length === 0 ? (
        <p className="caption">目前沒有股票。</p>
      ) : (
        <ol className="lb-list">
          {board.entries.map((e) => {
            if (e.best) rank += 1;
            return (
              <EntryRow key={e.symbol} entry={e} family={family}
                        rank={ranked && e.best ? board.offset + rank : null}
                        actions={actions} />
            );
          })}
        </ol>
      )}
      {onMore && board.offset + board.entries.length < board.total && (
        <button type="button" className="pbtn line lb-more" onClick={onMore}>
          顯示更多（還有 {board.total - board.offset - board.entries.length} 檔）
        </button>
      )}
    </section>
  );
}

function EntryRow({
  entry, family, rank, actions,
}: {
  entry: LeaderboardEntry;
  family: string;
  rank: number | null;
  actions: RowActions;
}) {
  const [open, setOpen] = useState(false);
  const panelId = useId();
  const best = entry.best;
  const units = best ? costAndMaxLoss(best) : null;
  const watched = actions.watched?.(entry.symbol) ?? false;
  const crossNote = entry.other_section?.watched
    ? "也在我的關注"
    : entry.other_section?.picks_rank?.[family]
      ? `也在系統推薦 第 ${entry.other_section.picks_rank[family]} 名`
      : null;
  return (
    <li className={`lb-row lb-status-${entry.status}`} data-symbol={entry.symbol}>
      <div className="lb-main">
        <div className="lb-stock">
          {rank !== null && <span className="lb-rank">{rank}</span>}
          <strong className="lb-symbol">{entry.symbol}</strong>
          {entry.name && <span className="lb-name">{entry.name}</span>}
        </div>
        <div className="lb-price">{priceLine(entry)}</div>
        {best && units ? (
          <>
            <div className="lb-strategy">
              <span>{strategyLabel(best.subtype)} {formatLegs(best.legs)}</span>
              <span className="lb-expiry">到期 {best.expiry}</span>
            </div>
            <div className="lb-return" aria-label="策略報酬（目標價成立時）">
              {formatReturn(best.target_return)}
            </div>
            <div className="lb-money" aria-label="成本">
              <span className="lb-money-label">成本</span>
              <span>{perContract(units.cost.perContract)}</span>
              <span className="lb-sub">{perShare(units.cost.perShare)}</span>
            </div>
            <div className="lb-money" aria-label="最大損失">
              <span className="lb-money-label">最大損失</span>
              <span>{perContract(units.maxLoss.perContract)}</span>
              <span className="lb-sub">{perShare(units.maxLoss.perShare)}</span>
            </div>
          </>
        ) : (
          <div className="lb-empty">{statusSentence(entry)}</div>
        )}
        <div className="lb-meta">
          {!best && entry.family_status && (entry.status === "done" || entry.status === "no_candidates") ? (
            <span className={`lb-chip lb-chip-${entry.family_status.code}`}>
              {FAMILY_STATUS_TEXT[entry.family_status.code]?.label ?? entry.family_status.label}
            </span>
          ) : entry.status !== "done" && (
            <span className={`lb-chip lb-chip-${entry.status}`}>{STATUS_LABELS[entry.status]}</span>
          )}
          {entry.direction?.flipped && (
            <span className="lb-chip lb-chip-flip">方向近期切換</span>
          )}
          {crossNote && <span className="lb-cross">{crossNote}</span>}
        </div>
        <div className="lb-actions">
          {actions.onToggleWatch && (
            <button type="button" className="pbtn sm line lb-star"
                    aria-pressed={watched}
                    aria-label={watched ? `把 ${entry.symbol} 移出我的關注`
                                        : `把 ${entry.symbol} 加入我的關注`}
                    onClick={() => actions.onToggleWatch!(entry.symbol)}>
              {watched ? "★" : "☆"}
            </button>
          )}
          <button type="button" className="pbtn sm line"
                  aria-expanded={open} aria-controls={panelId}
                  aria-label={`${open ? "收合" : "展開"} ${entry.symbol} 的${BOARD_LABELS[family] ?? family}策略與分析師資料`}
                  onClick={() => setOpen((v) => !v)}>
            {open ? "收合" : "展開"}
          </button>
        </div>
      </div>
      {best && <SaveButton row={best} actions={actions} />}
      {open && (
        <div id={panelId} className="lb-detail">
          <EntryDetail symbol={entry.symbol} family={family} actions={actions} />
        </div>
      )}
    </li>
  );
}

function SaveButton({ row, actions }: { row: OpportunityRow; actions: RowActions }) {
  const [state, setState] = useState<
    { s: "idle" } | { s: "saving" } | { s: "saved"; id: string } | { s: "error"; m: string }
  >({ s: "idle" });
  if (state.s === "saved") {
    return (
      <div className="lb-saved" role="status">
        ✓ 已存成劇本 <a href={detailHash(state.id)}>看劇本</a>
      </div>
    );
  }
  return (
    <div className="lb-save">
      <button type="button" className="pbtn sm" disabled={state.s === "saving"}
              aria-label={`把 ${row.symbol} ${strategyLabel(row.subtype)} 存成劇本`}
              onClick={async () => {
                setState({ s: "saving" });
                try {
                  setState({ s: "saved", id: await actions.onSave(row) });
                } catch (e) {
                  setState({ s: "error", m: e instanceof Error ? e.message : "存檔失敗" });
                }
              }}>
        {state.s === "saving" ? "儲存中……" : "存成劇本"}
      </button>
      {state.s === "error" && <span className="notice error" role="alert">{state.m}</span>}
    </div>
  );
}

function EntryDetail({ symbol, family, actions }: {
  symbol: string; family: string; actions: RowActions;
}) {
  const [detail, setDetail] = useState<
    { s: "loading" } | { s: "error"; m: string } | { s: "ready"; d: LeaderboardDetail }
  >({ s: "loading" });
  useEffect(() => {
    const controller = new AbortController();
    getLeaderboardDetail(symbol, family, controller.signal)
      .then((d) => setDetail({ s: "ready", d }))
      .catch((e) => !controller.signal.aborted
        && setDetail({ s: "error", m: e instanceof Error ? e.message : "載入失敗" }));
    return () => controller.abort();
  }, [symbol, family]);
  if (detail.s === "loading") return <p className="caption">載入中……</p>;
  if (detail.s === "error") return <div className="notice error" role="alert">{detail.m}</div>;
  const d = detail.d;
  const c = d.consensus;
  return (
    <div className="lb-detail-grid">
      <div className="lb-detail-strategies">
        <h4 className="lb-detail-title">
          引擎已分析的合格策略（顯示 {d.shown}／保留 {d.kept}）
        </h4>
        {d.rows.length === 0 ? (
          <p className="caption">
            {d.family_status
              ? `${FAMILY_STATUS_TEXT[d.family_status.code]?.label ?? d.family_status.label}：${d.family_status.message}`
              : d.no_candidates?.message ?? "這個策略類型沒有合格策略。"}
          </p>
        ) : (
          <ul className="lb-detail-list">
            {d.rows.map((r, i) => {
              const u = costAndMaxLoss(r);
              return (
                <li key={r.candidate_key} className="lb-detail-row">
                  <div className="lb-detail-name">
                    {i === 0 && <span className="lb-chip lb-chip-best">報酬最高</span>}
                    <span>{strategyLabel(r.subtype)} {formatLegs(r.legs)}</span>
                    <span className="lb-expiry">到期 {r.expiry}</span>
                  </div>
                  <span className="lb-return-sm">{formatReturn(r.target_return)}</span>
                  <span>成本 {perContract(u.cost.perContract)}</span>
                  <span>最大損失 {perContract(u.maxLoss.perContract)}</span>
                  <SaveButton row={r} actions={actions} />
                </li>
              );
            })}
          </ul>
        )}
        <p className="caption">{d.scope_note}。</p>
        {d.direction && (
          <p className="caption lb-direction" aria-label="方向依據">
            {directionLine(d.direction)}
            {d.direction.flipped && "。方向近期切換：同一個平均目標價下，方向和上一次完成的分析不同（照常排名）"}
          </p>
        )}
      </div>
      {c && (
        <dl className="lb-consensus">
          <div><dt>分歧度歷史排序 <MetricInfo metric="dispersionRank" /></dt>
            <dd>{prLabel(c.percentile)}</dd></div>
          <div><dt>分析師分歧率 <MetricInfo metric="dispersionRate" /></dt>
            <dd>{c.dispersion === null ? "—" : `${(c.dispersion * 100).toFixed(1)}%`}</dd></div>
          <div><dt>有效券商數 <MetricInfo metric="validBrokerCount" /></dt>
            <dd>{c.n_analysts} 家</dd></div>
          <div><dt>分析師資料日期</dt><dd>{c.as_of ?? "—"}</dd></div>
          <div><dt>分析師資料來源</dt>
            <dd>{d.analyst_source?.name ?? "—"}{d.analyst_source?.is_fixture ? "（測試資料）" : ""}</dd></div>
          <div><dt>報價日期</dt><dd>{d.chain_as_of ?? "—"}{d.chain_source ? `（${d.chain_source}）` : ""}</dd></div>
          <div><dt>資料品質</dt><dd>{c.status === "ok" ? "合格" : c.reasons[0] ?? c.status}</dd></div>
        </dl>
      )}
      <div className="lb-full-consensus">
        <ConsensusDetailToggle symbol={symbol} label="完整共識資料（各家目標價、每月變化）" />
      </div>
    </div>
  );
}
