/**
 * 展開明細（V3.3-C／#449）：機會頁是「分析師共識篩選器與投資機會雷達」，完整策略分析在劇本庫——所以展開後
 * **以個別券商資料為主**，順序固定：
 *   1. 券商資料（直接呈現）：最低／平均／最高目標價、有效券商數、近期更新比例、完整個別券商表
 *      （前次／最新／發布日期，發布超過 90 天的列標示較舊）、Yahoo 共識對照；
 *   2. 其他合格策略（預設收合，整條可點；裡面可另外切 Call / Put｜Spread，只換這張表，V3.5／#495）；
 *   3. 資料品質與詳細時間（預設收合，整條可點；含 Trend Chart 的口徑說明與策略版本）。
 * 60 個月 Trend Chart 與最佳策略、加入關注、存成劇本都在排行榜列上（`Leaderboard.tsx`）。各腿 Bid／Ask 驗算表與
 * 五步收益率算式不再顯示在機會頁——後端的原始報價、驗算數值與版本依據照常保存與回傳（資料契約不刪）。
 *
 * 版本一致（#448／#449）：明細只在與主列同一版本時當成最新；不同版本明講「資料更新中」並停用存成劇本；較舊的回應、
 * 不是這一檔這個策略類型的回應一律丟掉。前端只格式化，不寫任何成本、收益率、損益兩平公式。
 */
import { useEffect, useRef, useState, type ReactNode } from "react";

import {
  ApiError,
  formatLegs,
  getLeaderboardDetail,
  type ConsensusEffectiveTarget,
  type LeaderboardDetail,
  type LeaderboardEntry,
  type OpportunityRow,
} from "./api";
import { costAndMaxLoss } from "./contractUnits";
import { formatInstant, lastAttemptText, recencyLabel, timeRows } from "./dataTimes";
import { strategyLabel } from "./detail";
import { monthlyAxis } from "./DispersionTrend";
import TrendPanel from "./TrendPanel";
import { useWide } from "./RowTrend";
import { prInputFromPercentileMax, prSentence } from "./dispersionRank";
import {
  BOARD_LABELS,
  anchorGapShort, directionLine, originalTargetText, statusSentence,
  type RowActions, type SaveVersion,
} from "./opportunityText";
import { detailHash } from "./route";
import { formatReturn, money } from "./scenarios";

const SIDE = { buy: "買進", sell: "賣出" } as const;
const TYPE: Record<string, string> = { call: "Call", put: "Put" };
const FLAG_TEXT: Record<string, string> = {
  wide_spread: "買賣價差偏寬（只標示）",
  ask_monotonicity: "Ask 單調性異常（只標示）",
};
const m = (x: number | null | undefined) => (x === null || x === undefined ? "—" : money(x));
const sameValue = (a: number, b: number) => Math.abs(a - b) < 1e-9;

/** 券商目標價「較舊」的界線（天）：與「近 90 天更新比例」同一條；只改畫面標示（V3.3 裁決 3）。 */
const OLD_DAYS = 90;
/** 發布日（YYYY-MM-DD）離共識日期幾天；讀不懂回 `null`。以共識日期為準（不依賴現在的時鐘，同一版本永遠同一個結果）。 */
export function ageDays(publishedOn: string, asOf: string | null): number | null {
  if (!asOf) return null;
  const a = Date.parse(`${publishedOn}T00:00:00Z`);
  const b = Date.parse(`${asOf}T00:00:00Z`);
  return Number.isNaN(a) || Number.isNaN(b) ? null : Math.round((b - a) / 86_400_000);
}

type Load =
  | { s: "loading" }
  | { s: "error"; m: string }
  | { s: "ready"; d: LeaderboardDetail };

export function SaveButton({ row, actions, version, busy, onStale }: {
  row: OpportunityRow; actions: RowActions;
  /** 使用者看到的那一份結果的版本識別（V3.3-B／#448）：後端發現已經不是現在發布的那一份就回 409。 */
  version?: SaveVersion;
  /** 明細正在重讀（畫面上的內容不是最新一版）：先不讓存，避免存到使用者沒看到的版本。 */
  busy?: boolean;
  /** 被 409 擋下：呼叫端重讀這一檔的明細。 */
  onStale?: () => void;
}) {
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
      <button type="button" className="pbtn sm" disabled={state.s === "saving" || busy === true}
              aria-label={`把 ${row.symbol} ${strategyLabel(row.subtype)} 存成劇本`}
              onClick={async () => {
                setState({ s: "saving" });
                try {
                  setState({ s: "saved", id: await actions.onSave(row, version) });
                } catch (e) {
                  if (e instanceof ApiError && e.stage === "recommendation_changed") {
                    // 使用者看到的那一份已經被新結果取代：不替換成別的候選，請使用者重新查看。
                    onStale?.();
                    actions.onStale?.();
                  }
                  setState({ s: "error", m: e instanceof Error ? e.message : "存檔失敗" });
                }
              }}>
        {state.s === "saving" ? "儲存中……" : "存成劇本"}
      </button>
      {state.s === "error" && <span className="notice error" role="alert">{state.m}</span>}
    </div>
  );
}

export default function OpportunityDetail({ entry, family, actions }: {
  entry: LeaderboardEntry; family: string; actions: RowActions;
}) {
  const [detail, setDetail] = useState<Load>({ s: "loading" });
  const wide = useWide();                                 // 桌面（≥1240px）才有完整 Trend Chart 面板
  const [othersOpen, setOthersOpen] = useState(false);
  // 「其他合格策略」看哪一類：沒選過就跟著排行榜的排序，選過就固定；只換這張表，不動排序、不重讀。
  const [othersPicked, setOthersPicked] = useState<string | null>(null);
  const [qualityOpen, setQualityOpen] = useState(false);
  const [reloads, setReloads] = useState(0);                 // 存成劇本被 409 擋下時重讀
  // 明細一次帶回全部啟用類型，換排序類型不重讀（請求帶的類型只是後端契約要的一個值）。
  const familyRef = useRef(family);
  familyRef.current = family;
  // 這一檔的版本識別（已發布共識、策略依據、完成時間、狀態）變了＝要重讀明細。
  const versionKey = [entry.published_snapshot_id, entry.strategy_snapshot_id, entry.computed_at,
                      entry.state, entry.status].join("|");
  useEffect(() => {
    const controller = new AbortController();
    const asked = familyRef.current;
    getLeaderboardDetail(entry.symbol, asked, controller.signal)
      .then((d) => {
        // V3.3-B（#448）：較舊的回應晚到、或回來的不是這一檔這個策略類型，一律丟掉，不蓋掉畫面也不混用。
        if (controller.signal.aborted) return;
        if (d.symbol !== entry.symbol || d.family !== asked) {
          setDetail((prev) => (prev.s === "ready" ? prev
            : { s: "error", m: "展開明細與這一檔不一致，請重新整理頁面" }));
          return;
        }
        setDetail({ s: "ready", d });
      })
      .catch((e) => {
        if (controller.signal.aborted) return;
        // 重讀失敗時保留已顯示的內容（不把使用者正在看的明細換成錯誤）。
        setDetail((prev) => (prev.s === "ready" ? prev
          : { s: "error", m: e instanceof Error ? e.message : "載入失敗" }));
      });
    return () => controller.abort();
  }, [entry.symbol, versionKey, reloads]);

  if (detail.s === "loading") return <p className="caption lb-detail-loading">載入中……</p>;
  if (detail.s === "error") return <div className="notice error" role="alert">{detail.m}</div>;
  const d = detail.d;
  // 這次請求的類型用頂層欄位；換成另一類（沒有重讀）用同一次回應帶回的 `by_family`。
  const block = d.family === family ? d : d.by_family?.[family];
  const rows = block?.rows ?? [];
  const best = rows[0] ?? null;
  const families = Object.keys(d.by_family ?? {});
  const othersFamily = othersPicked ?? family;
  const othersBlock = d.family === othersFamily ? d : d.by_family?.[othersFamily];
  const others = othersBlock?.rows.slice(1) ?? [];
  const othersEmpty = !othersBlock || entry.by_family?.[othersFamily]?.not_computed ? "這一類尚未計算。"
    : othersBlock.rows.length === 0 && othersBlock.family_status ? `${othersBlock.family_status.label}。`
      : "沒有其他合格策略。";
  const hint = qualityHint(entry, d);
  // 主列（排行榜）與這份明細是不是同一個版本：不是就在重讀中——內容照舊顯示、但明講「更新中」，
  // 並且先不讓存成劇本（不存到使用者沒看到的版本）。版本識別三個都要比：策略結果（computed_at、
  // strategy_snapshot_id）與**已發布共識版本**（published_snapshot_id）——列上的 Trend Chart 與這份券商明細
  // 都綁已發布共識版本，兩邊不同版就不混用（V3.3-RELEASE-001）。
  const updating = d.symbol !== entry.symbol || block === undefined
    || (d.computed_at ?? null) !== (entry.computed_at ?? null)
    || (d.strategy_snapshot_id ?? null) !== (entry.strategy_snapshot_id ?? null)
    || (d.published_snapshot_id ?? null) !== (entry.published_snapshot_id ?? null);
  const version: SaveVersion = {
    computed_at: d.computed_at ?? null, consensus_snapshot_id: d.strategy_snapshot_id ?? null };
  const onStale = () => setReloads((n) => n + 1);
  return (
    <div className="lb-detail-body" role="region" aria-label={`${entry.symbol} 展開明細`}
         aria-busy={updating}>
      {updating && (
        <p className="caption lb-updating" role="status">資料更新中，重新讀取後這裡會換成最新一份。</p>
      )}
      <FirmsSection d={d} />
      {/* 桌面（≥1240px）：券商資料之後接完整 Trend Chart 面板（1／3／5 年）；手機不出現，維持原本的資訊量。 */}
      {wide && !updating && d.consensus_detail?.item && d.consensus_detail.detail_available && (
        <TrendPanel series={d.consensus_detail.series} item={d.consensus_detail.item} />
      )}
      <div className="lb-detail-foot">
        <Collapsible id={`o-${entry.symbol}`} label="其他合格策略"
                     meta={`${BOARD_LABELS[othersFamily] ?? othersFamily} · ${others.length} 組`} open={othersOpen}
                     onToggle={() => setOthersOpen((v) => !v)}>
          {families.length > 1 && (
            <div className="seg lb-others-fam" role="group" aria-label="其他合格策略的策略類型">
              {families.map((f) => (
                <button key={f} type="button" className={f === othersFamily ? "on" : ""}
                        aria-pressed={f === othersFamily} onClick={() => setOthersPicked(f)}>
                  {BOARD_LABELS[f] ?? f}
                </button>
              ))}
            </div>
          )}
          <OthersTable rows={others} empty={othersEmpty} actions={actions} version={version} busy={updating}
                       onStale={onStale} />
        </Collapsible>
        <Collapsible id={`q-${entry.symbol}`} label="資料品質與詳細時間" hint={hint}
                     open={qualityOpen} onToggle={() => setQualityOpen((v) => !v)}>
          <QualityList entry={entry} d={d} best={best} familyStatus={block?.family_status} />
        </Collapsible>
      </div>
    </div>
  );
}

function Collapsible({ id, label, meta, hint, open, onToggle, children }: {
  id: string; label: string; meta?: string; hint?: string | null; open: boolean;
  onToggle: () => void; children: ReactNode;
}) {
  // 整條都是按鈕：有背景、左側圖示、右側明顯的展開箭頭（V3.3-C5）；`aria-expanded` 由瀏覽器／輔助技術讀取。
  return (
    <div className={`lb-fold${open ? " is-open" : ""}`}>
      <button type="button" className="lb-fold-head" aria-expanded={open}
              aria-controls={`${id}-panel`} onClick={onToggle}>
        <svg className="lb-fold-icon" width="16" height="16" viewBox="0 0 16 16" aria-hidden="true">
          <path d="M3 4.5h10M3 8h10M3 11.5h6" />
        </svg>
        <span className="lb-fold-label">{label}</span>
        {meta && <span className="lb-fold-meta">{meta}</span>}
        {hint && <span className="lb-fold-hint">{hint}</span>}
        <span className="lb-fold-arrow" aria-hidden="true">
          <svg className="lb-chev" width="18" height="18" viewBox="0 0 16 16">
            <path d="M4 6l4 4 4-4" />
          </svg>
        </span>
      </button>
      {open && <div id={`${id}-panel`} className="lb-fold-body">{children}</div>}
    </div>
  );
}

// ---------- 券商資料 ----------

function FirmsSection({ d }: { d: LeaderboardDetail }) {
  const cd = d.consensus_detail;
  const rows: ConsensusEffectiveTarget[] = cd?.detail_available ? cd.effective : [];
  const r = cd?.range;
  const f = cd?.fresh;
  const spot = d.consensus?.price ?? null;
  const splitN = rows.filter((e) => !sameValue(e.target_price, e.adjusted_price)).length;
  const pos = (v: number | null) => {
    if (v === null || r?.low == null || r?.high == null) return null;
    const lo = Math.min(r.low, spot ?? r.low);
    const hi = Math.max(r.high, spot ?? r.high);
    return hi === lo ? 0 : ((v - lo) / (hi - lo)) * 100;
  };
  const lowPos = pos(r?.low ?? null);
  const highPos = pos(r?.high ?? null);
  return (
    <section className="lb-sec lb-sec-firms" aria-label="個別券商目標價">
      <div className="lb-sec-head">
        <h3 className="lb-sec-title">個別券商目標價</h3>
        {cd?.item && f && (
          <span className="lb-sec-meta">
            {rows.length || cd.item.n_analysts} 家有效
            {f.count !== null && f.share !== null
              ? ` · 近 ${f.days} 天更新 ${f.count} 家（${Math.round(f.share * 100)}%）` : ""}
          </span>
        )}
      </div>
      {cd === undefined || cd.item === null ? (
        <p className="caption">共識明細尚未產生。</p>
      ) : (
        <>
          {r && (
            <div className="lb-range" aria-label="目標價範圍">
              <div className="lb-range-nums">
                <div><span>最低</span><strong>{m(r.low)}</strong></div>
                <div className="is-mean"><span>平均目標價</span><strong>{m(r.mean)}</strong></div>
                <div><span>最高</span><strong>{m(r.high)}</strong></div>
              </div>
              {lowPos !== null && highPos !== null && (
                <div className="lb-range-bar" aria-hidden="true">
                  <i className="lb-range-fill" style={{ left: `${lowPos}%`, width: `${highPos - lowPos}%` }} />
                  {pos(r.mean) !== null && <i className="lb-range-mean" style={{ left: `${pos(r.mean)}%` }} />}
                  {spot !== null && pos(spot) !== null && <i className="lb-range-spot" style={{ left: `${pos(spot)}%` }} />}
                </div>
              )}
              {spot !== null && <p className="lb-range-legend caption">黑線＝現價 {m(spot)}</p>}
            </div>
          )}
          {pooledText(cd.item) && <p className="lb-pooled caption">{pooledText(cd.item)}</p>}
          {cd.detail_available ? (
            <div className="lb-firms" role="table" aria-label="個別券商目標價明細">
              <div className="lb-firm lb-firm-head" role="row">
                <span role="columnheader">券商</span>
                <span role="columnheader" className="num">前次</span>
                <span role="columnheader" className="num">最新</span>
                <span role="columnheader" className="num">發布日期</span>
              </div>
              {rows.map((e) => {
                const split = !sameValue(e.target_price, e.adjusted_price);
                // 發布超過 90 天（與「近 90 天更新比例」同一條界線）：只標示、不改有效資格或計算權重（V3.3 裁決 3）。
                const age = ageDays(e.published_on, cd.item?.as_of ?? null);
                const old = age !== null && age > OLD_DAYS;
                return (
                  <div key={e.analyst_key} className={`lb-firm${old ? " is-old" : ""}`} role="row"
                       data-old={old ? "true" : undefined}>
                    <span role="cell" className="lb-firm-name">
                      {e.firm}{split && <em title={`原目標價 ${money(e.target_price)}`}>已換算</em>}
                    </span>
                    <span role="cell" className="num is-prev">{m(e.prior_target)}</span>
                    <strong role="cell" className="num">{money(e.adjusted_price)}</strong>
                    <span role="cell" className="num is-date">
                      {e.published_on}
                      {old && <small className="lb-old-tag" title={`發布超過 ${OLD_DAYS} 天（只標示，不影響有效資格或計算）`}>
                        {age} 天前</small>}
                    </span>
                  </div>
                );
              })}
            </div>
          ) : (
            <p className="caption">明細尚未產生：下一次共識更新後才有個別券商。</p>
          )}
          {splitN > 0 && <p className="lb-split caption">{splitN} 家於股票分割前發布，目標價已換算。</p>}
          {cd.cross_check && (
            <div className="lb-yahoo">
              <span>Yahoo 自家共識</span>
              <span>
                {m(cd.cross_check.yahoo_mean)} · {cd.cross_check.yahoo_n ?? "—"} 位
                {cd.cross_check.diff === null ? "" :
                  ` · 差 ${cd.cross_check.diff >= 0 ? "+" : "−"}${money(Math.abs(cd.cross_check.diff))}`}
              </span>
            </div>
          )}
        </>
      )}
    </section>
  );
}

// ---------- 其他合格策略 ----------

function OthersTable({ rows, empty, actions, version, busy, onStale }: {
  rows: OpportunityRow[]; empty: string; actions: RowActions; version: SaveVersion; busy: boolean;
  onStale: () => void;
}) {
  if (rows.length === 0) return <p className="caption">{empty}</p>;
  return (
    <div className="lb-others" role="table" aria-label="其他合格策略">
      <div className="lb-other lb-other-head" role="row">
        <span role="columnheader">策略 · 履約價</span>
        <span role="columnheader" className="num">每口成本</span>
        <span role="columnheader" className="num">條件收益率</span>
        <span role="columnheader" />
      </div>
      {rows.map((r) => {
        const u = costAndMaxLoss(r);
        return (
          <div key={r.candidate_key} className="lb-other" role="row">
            <span role="cell" className="lb-other-name">
              {strategyLabel(r.subtype)} {formatLegs(r.legs)}
              <small>{r.expiry} {anchorGapShort(r)}</small>
            </span>
            <span role="cell" className="num lb-other-cost">{money(u.cost.perContract)}</span>
            <strong role="cell" className="num is-up lb-other-ret">{formatReturn(r.target_return)}</strong>
            <span role="cell" className="lb-other-save"><SaveButton row={r} actions={actions} version={version} busy={busy} onStale={onStale} /></span>
          </div>
        );
      })}
    </div>
  );
}

/** FINAL-B3（#461）：白名單內雙股別——共識的券商事件合併自同公司兩個股別；現價、選擇權鏈與策略仍是這一檔自己的。 */
export function pooledText(item: { dual_class?: { pooled_from: string[] } } | null | undefined): string | null {
  const from = item?.dual_class?.pooled_from;
  if (!from || from.length < 2) return null;
  return `共識依據 ${from.join("＋")} 的券商事件（同一家公司、相同經濟權益；同一家券商只算一次）。現價、選擇權鏈與策略是這一檔自己的。`;
}

// ---------- 資料品質與詳細時間 ----------

/** 收合列右側的一句重要異常提示（沒有就不顯示）。 */
export function qualityHint(entry: LeaderboardEntry, d: LeaderboardDetail): string | null {
  if (d.last_attempt) return "最近一次更新失敗";
  if (entry.state === "stale_strategy") return "策略為上一版";
  const recency = recencyLabel(d.recency, d.times);
  return recency;
}

function QualityList({ entry, d, best, familyStatus }: {
  entry: LeaderboardEntry; d: LeaderboardDetail; best: OpportunityRow | null;
  familyStatus: LeaderboardDetail["family_status"];
}) {
  const c = d.consensus;
  const rows: { k: string; v: string; warn?: boolean }[] = [
    { k: "分析師資料來源",
      v: `${d.analyst_source?.name ?? "—"}${d.analyst_source?.is_fixture ? "（測試資料）" : ""}` },
    ...(pooledText(d.consensus_detail?.item) ? [{ k: "共識依據", v: pooledText(d.consensus_detail?.item) as string }] : []),
    { k: "資料品質", v: c ? (c.status === "ok" ? "合格" : (c.reasons[0] ?? c.status)) : "—" },
    { k: "共識版本",
      v: `${c?.as_of ?? "—"}${entry.published_snapshot_id ? "（已發布）" : "（尚未發布）"}` },
    { k: "策略版本",
      v: d.computed_at
        ? `${formatInstant(d.computed_at)}${entry.state === "stale_strategy" ? `（依舊共識，${originalTargetText(entry)}）` : ""}`
        : "尚未產生",
      warn: entry.state === "stale_strategy" },
    ...timeRows(d.times).map((r) => ({ k: r.label, v: r.value })),
  ];
  // 沒有最佳策略時的獨立原因與後端說明（機會頁不再有最佳策略區塊，原因放在資料品質區；列的狀態行有一句話版）。
  if (familyStatus) {
    rows.push({ k: "沒有最佳策略的原因",
      v: `${statusSentence({ ...entry, family_status: familyStatus })}${familyStatus.message ? `：${familyStatus.message}` : ""}`,
      warn: true });
  } else if (d.no_candidates?.message) {
    rows.push({ k: "沒有最佳策略的原因", v: d.no_candidates.message, warn: true });
  }
  const cd = d.consensus_detail;
  if (cd?.item && cd.detail_available) {
    const axis = monthlyAxis(cd.series);
    rows.push({
      k: "共識趨勢口徑",
      v: `每月分歧率＝券商目標價標準差 ÷ 平均；有效月份 ${axis.qualified} / ${axis.months.length} 個月，缺資料或不合格的月份留白、不連線。`
        + `篩選條件（分歧率 ≤ ${cd.thresholds.dispersion_max}%、歷史共識排名 PR ≥ ${prInputFromPercentileMax(cd.thresholds.percentile_max)}）只用來篩選，不畫在圖上。`
        + `${prSentence(cd.item.percentile, cd.item.status)}`,
    });
  }
  const flags = best?.verify?.quality_flags ?? [];
  if (flags.length > 0) {
    rows.push({ k: "報價提醒", v: flags.map((f) => FLAG_TEXT[f] ?? f).join("、"), warn: true });
  }
  const trades = best?.verify?.legs.map((l) => ({
    k: `最後成交 · ${SIDE[l.side]} ${TYPE[l.option_type] ?? l.option_type} ${money(l.strike)}`,
    v: l.last_trade_time ? formatInstant(l.last_trade_time) : "—",
  })) ?? [];
  rows.push(...trades);
  if (d.chain_source) rows.push({ k: "選擇權資料來源", v: d.chain_source });
  const recency = recencyLabel(d.recency, d.times);
  if (recency) rows.push({ k: "新舊", v: recency });
  const attempt = lastAttemptText(d.last_attempt);
  if (attempt) rows.push({ k: "最近一次嘗試", v: attempt, warn: true });
  rows.push({ k: "分析範圍", v: d.scope_note });
  if (d.direction) rows.push({ k: "方向依據", v: directionLine(d.direction) });
  return (
    <>
      <p className="caption">時間皆為台灣時間；來源沒提供的時間照實標示未知。</p>
      <dl className="lb-quality">
        {rows.map((r, i) => (
          <div key={`${r.k}-${i}`} className={r.warn ? "is-warn" : undefined}>
            <dt>{r.k}</dt><dd>{r.v}</dd>
          </div>
        ))}
      </dl>
    </>
  );
}
