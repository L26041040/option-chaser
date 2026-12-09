/**
 * 機會頁排行榜展開明細（V3.2 #444，依已採認設計稿）：第一層固定順序
 *
 *   A. 共識趨勢（60 個月分析師分歧率 Trend Chart）
 *   B. 個別券商目標價（最低／平均／最高、近 90 天更新、**完整**四欄表格、Yahoo 一行對照）
 *   C. 最佳策略與收益率驗算（各腿 Bid／Ask／採用、五步算式；存成劇本、加入／移出關注）
 *   D. 其他合格策略（預設收合）
 *   E. 資料品質與詳細時間（預設收合；有異常時收合列右側帶一句提示）
 *
 * A、B、C 直接呈現、不藏在第二層。資料全是後端同一個已發布版本的原值（`GET /api/opportunity/
 * leaderboard/{symbol}`，只讀資料庫、0 上游）；**前端只格式化，不寫任何成本、收益率、損益兩平公式**——
 * 五步算式的每個數字都是共用計算機的值，使用者拿各腿報價自己按計算機就能對出條件收益率。
 *
 * 排行榜重讀（掃描逐檔發布）時，這一檔的版本識別變了就重新讀取明細（保留已顯示的內容與展開狀態，
 * 讀到新的才換），主列與明細不會停在不同版本。
 */
import { useEffect, useState, type ReactNode } from "react";

import {
  ApiError,
  formatLegs,
  getLeaderboardDetail,
  type ConsensusEffectiveTarget,
  type LeaderboardDetail,
  type LeaderboardEntry,
  type OpportunityRow,
  type YieldVerify,
} from "./api";
import { costAndMaxLoss } from "./contractUnits";
import { formatInstant, lastAttemptText, recencyLabel, timeRows } from "./dataTimes";
import { strategyLabel } from "./detail";
import DispersionTrend from "./DispersionTrend";
import { prInputFromPercentileMax, prSentence } from "./dispersionRank";
import {
  anchorGapShort, directionLine, expiryGapText, originalTargetText, statusSentence,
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
  const [othersOpen, setOthersOpen] = useState(false);
  const [qualityOpen, setQualityOpen] = useState(false);
  const [reloads, setReloads] = useState(0);                 // 存成劇本被 409 擋下時重讀
  // 這一檔的版本識別（已發布共識、策略依據、完成時間、狀態）變了＝要重讀明細。
  const versionKey = [entry.published_snapshot_id, entry.strategy_snapshot_id, entry.computed_at,
                      entry.state, entry.status].join("|");
  useEffect(() => {
    const controller = new AbortController();
    getLeaderboardDetail(entry.symbol, family, controller.signal)
      .then((d) => {
        // V3.3-B（#448）：較舊的回應晚到、或回來的不是這一檔這個策略類型，一律丟掉，不蓋掉畫面也不混用。
        if (controller.signal.aborted) return;
        if (d.symbol !== entry.symbol || d.family !== family) {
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
  }, [entry.symbol, family, versionKey, reloads]);

  if (detail.s === "loading") return <p className="caption lb-detail-loading">載入中……</p>;
  if (detail.s === "error") return <div className="notice error" role="alert">{detail.m}</div>;
  const d = detail.d;
  const best = d.rows[0] ?? null;
  const others = d.rows.slice(1);
  const hint = qualityHint(entry, d);
  // 主列（排行榜）與這份明細是不是同一個版本：不是就在重讀中——內容照舊顯示、但明講「更新中」，
  // 並且先不讓存成劇本（不存到使用者沒看到的版本）。
  const updating = d.symbol !== entry.symbol || d.family !== family
    || (d.computed_at ?? null) !== (entry.computed_at ?? null)
    || (d.strategy_snapshot_id ?? null) !== (entry.strategy_snapshot_id ?? null);
  const version: SaveVersion = {
    computed_at: d.computed_at ?? null, consensus_snapshot_id: d.strategy_snapshot_id ?? null };
  const onStale = () => setReloads((n) => n + 1);
  return (
    <div className="lb-detail-body" role="region" aria-label={`${entry.symbol} 展開明細`}
         aria-busy={updating}>
      {updating && (
        <p className="caption lb-updating" role="status">資料更新中，重新讀取後這裡會換成最新一份。</p>
      )}
      <div className="lb-detail-cols">
        <TrendSection d={d} />
        <FirmsSection d={d} />
        <BestSection entry={entry} d={d} best={best} actions={actions}
                     version={version} busy={updating} onStale={onStale} />
      </div>
      <div className="lb-detail-foot">
        <Collapsible id={`o-${entry.symbol}`} label="其他合格策略"
                     meta={`${others.length} 組`} open={othersOpen}
                     onToggle={() => setOthersOpen((v) => !v)}>
          <OthersTable rows={others} actions={actions} version={version} busy={updating}
                       onStale={onStale} />
        </Collapsible>
        <Collapsible id={`q-${entry.symbol}`} label="資料品質與詳細時間" hint={hint}
                     open={qualityOpen} onToggle={() => setQualityOpen((v) => !v)}>
          <QualityList entry={entry} d={d} best={best} />
        </Collapsible>
      </div>
    </div>
  );
}

function Collapsible({ id, label, meta, hint, open, onToggle, children }: {
  id: string; label: string; meta?: string; hint?: string | null; open: boolean;
  onToggle: () => void; children: ReactNode;
}) {
  return (
    <div className="lb-fold">
      <button type="button" className="lb-fold-head" aria-expanded={open}
              aria-controls={`${id}-panel`} onClick={onToggle}>
        <span className="lb-fold-label">{label}</span>
        {meta && <span className="lb-fold-meta">{meta}</span>}
        {hint && <span className="lb-fold-hint">{hint}</span>}
        <svg className="lb-chev" width="16" height="16" viewBox="0 0 16 16" aria-hidden="true">
          <path d="M4 6l4 4 4-4" />
        </svg>
      </button>
      {open && <div id={`${id}-panel`} className="lb-fold-body">{children}</div>}
    </div>
  );
}

// ---------- A 共識趨勢 ----------

function Chip({ ok, children }: { ok: boolean; children: ReactNode }) {
  return (
    <span className={`lb-chip2 ${ok ? "is-ok" : "is-warn"}`}>
      <svg width="12" height="12" viewBox="0 0 12 12" aria-hidden="true">
        <path d={ok ? "M2.5 6.3l2.3 2.3 4.7-5.1" : "M3 3l6 6M9 3l-6 6"} />
      </svg>
      {children}
    </span>
  );
}

function TrendSection({ d }: { d: LeaderboardDetail }) {
  const cd = d.consensus_detail;
  const item = cd?.item ?? null;
  return (
    <section className="lb-sec lb-sec-trend" aria-label="共識趨勢">
      <h3 className="lb-sec-title">共識趨勢 <span>· 60 個月分析師分歧率</span></h3>
      {cd === undefined || item === null ? (
        <p className="caption">{cd?.message ?? "共識明細尚未產生。"}</p>
      ) : (
        <>
          <div className="lb-chips">
            <Chip ok={item.gate.second}>
              分歧率 {item.dispersion === null ? "—" : `${(item.dispersion * 100).toFixed(1)}%`}
              {item.gate.second ? " ≤ " : " > "}門檻 {cd.thresholds.dispersion_max}%
            </Chip>
            <Chip ok={item.gate.first}>
              PR {item.percentile === null ? "—" : Math.floor(100 - item.percentile * 100 + 1e-9)}
              {item.gate.first ? " ≥ " : " < "}門檻 {prInputFromPercentileMax(cd.thresholds.percentile_max)}
            </Chip>
          </div>
          <p className="lb-sentence">{prSentence(item.percentile, item.status)}</p>
          {cd.detail_available ? (
            <DispersionTrend
              series={cd.series}
              current={{ dispersion: item.dispersion, as_of: item.as_of }}
              dispersionMaxPct={cd.thresholds.dispersion_max}
              prThreshold={cd.pr_threshold ?? null}
              prMin={prInputFromPercentileMax(cd.thresholds.percentile_max)} />
          ) : (
            <p className="caption">明細尚未產生：下一次共識更新後才有每月序列。</p>
          )}
        </>
      )}
    </section>
  );
}

// ---------- B 個別券商目標價 ----------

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
                return (
                  <div key={e.analyst_key} className="lb-firm" role="row">
                    <span role="cell" className="lb-firm-name">
                      {e.firm}{split && <em title={`原目標價 ${money(e.target_price)}`}>已換算</em>}
                    </span>
                    <span role="cell" className="num is-prev">{m(e.prior_target)}</span>
                    <strong role="cell" className="num">{money(e.adjusted_price)}</strong>
                    <span role="cell" className="num is-date">{e.published_on}</span>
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

// ---------- C 最佳策略與收益率驗算 ----------

function Steps({ v }: { v: YieldVerify }) {
  const mult = v.multiplier === null ? "" : ` × ${v.multiplier} 股`;
  const steps: { k: string; f: string; val: string; hl?: boolean }[] = [
    { k: "每口投入成本", f: `每股 ${m(v.cost_per_share)}${mult}`, val: m(v.cost_per_contract) },
    { k: "損益兩平價", f: "到期價格達到這個價位才不虧", val: m(v.breakeven) },
    { k: `目標價 ${m(v.target_price)} 時到期價值`, f: `每股 ${m(v.value_per_share)}${mult}`,
      val: m(v.value_per_contract) },
    { k: "淨獲利", f: `${m(v.value_per_contract)} − ${m(v.cost_per_contract)}`, val: m(v.pnl_per_contract) },
    { k: "條件收益率", f: `${m(v.pnl_per_contract)} ÷ ${m(v.cost_per_contract)}`,
      val: formatReturn(v.return), hl: true },
  ];
  return (
    <ol className="lb-steps" aria-label="收益率驗算步驟">
      {steps.map((s) => (
        <li key={s.k} className={s.hl ? "is-hl" : undefined}>
          <span><span className="lb-step-k">{s.k}</span><span className="lb-step-f">{s.f}</span></span>
          <strong>{s.val}</strong>
        </li>
      ))}
    </ol>
  );
}

function BestSection({ entry, d, best, actions, version, busy, onStale }: {
  entry: LeaderboardEntry; d: LeaderboardDetail; best: OpportunityRow | null;
  actions: RowActions; version: SaveVersion; busy: boolean; onStale: () => void;
}) {
  const watched = actions.watched?.(entry.symbol) ?? false;
  const v = best?.verify;
  return (
    <section className="lb-sec lb-sec-best" aria-label="最佳策略與收益率驗算">
      <h3 className="lb-sec-title">最佳策略 <span>· 收益率驗算</span></h3>
      {entry.state === "stale_strategy" && best && (
        <div className="lb-stale" role="status">
          此策略依舊共識計算（{originalTargetText(entry)}）；共識已更新，待重新分析。以下是原始計算依據。
        </div>
      )}
      {best === null ? (
        <p className="lb-nobest">{d.family_status
          ? `${statusSentence({ ...entry, family_status: d.family_status })}${d.family_status.message ? `：${d.family_status.message}` : ""}`
          : (d.no_candidates?.message ?? statusSentence(entry))}</p>
      ) : (
        <>
          <div className="lb-best-head">
            <strong>{strategyLabel(best.subtype)} {formatLegs(best.legs)}</strong>
            <span>到期 {best.expiry}{expiryGapText(best) || ""}{v?.multiplier ? ` · 每口 ${v.multiplier} 股` : ""}</span>
          </div>
          {v ? (
            <>
              <div className="lb-legs" role="table" aria-label="各腿報價">
                <div className="lb-leg lb-leg-head" role="row">
                  <span role="columnheader">方向 · 合約</span>
                  <span role="columnheader" className="num">Bid</span>
                  <span role="columnheader" className="num">Ask</span>
                  <span role="columnheader" className="num">採用</span>
                </div>
                {v.legs.map((l) => (
                  <div key={l.contract_symbol} className="lb-leg" role="row">
                    <span role="cell"><b>{SIDE[l.side]}{l.quantity > 1 ? ` ×${l.quantity}` : ""}</b>{" "}
                      {TYPE[l.option_type] ?? l.option_type} {money(l.strike)}</span>
                    <span role="cell" className="num is-mute">{money(l.bid)}</span>
                    <span role="cell" className="num is-mute">{money(l.ask)}</span>
                    <strong role="cell" className="num">{m(l.premium)}</strong>
                  </div>
                ))}
              </div>
              <p className="caption">買進採 Ask、賣出採 Bid；以下每步都可用上表手算。
                {v.quality_flags.length > 0 && `（${v.quality_flags.map((f) => FLAG_TEXT[f] ?? f).join("、")}）`}</p>
              <Steps v={v} />
            </>
          ) : (
            <p className="caption">舊結果沒有驗算明細；重新分析後才會有。</p>
          )}
          <div className="lb-actions">
            <SaveButton row={best} actions={actions} version={version} busy={busy} onStale={onStale} />
            {actions.onToggleWatch && (
              <button type="button" className="pbtn sm line lb-star" aria-pressed={watched}
                      aria-label={watched ? `把 ${entry.symbol} 移出我的關注`
                                          : `把 ${entry.symbol} 加入我的關注`}
                      onClick={() => actions.onToggleWatch!(entry.symbol)}>
                {watched ? "★ 已關注" : "☆ 加入關注"}
              </button>
            )}
          </div>
        </>
      )}
      {best === null && actions.onToggleWatch && (
        <div className="lb-actions">
          <button type="button" className="pbtn sm line lb-star" aria-pressed={watched}
                  aria-label={watched ? `把 ${entry.symbol} 移出我的關注`
                                      : `把 ${entry.symbol} 加入我的關注`}
                  onClick={() => actions.onToggleWatch!(entry.symbol)}>
            {watched ? "★ 已關注" : "☆ 加入關注"}
          </button>
        </div>
      )}
    </section>
  );
}

// ---------- D 其他合格策略 ----------

function OthersTable({ rows, actions, version, busy, onStale }: {
  rows: OpportunityRow[]; actions: RowActions; version: SaveVersion; busy: boolean;
  onStale: () => void;
}) {
  if (rows.length === 0) return <p className="caption">沒有其他合格策略。</p>;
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

// ---------- E 資料品質與詳細時間 ----------

/** 收合列右側的一句重要異常提示（沒有就不顯示）。 */
export function qualityHint(entry: LeaderboardEntry, d: LeaderboardDetail): string | null {
  if (d.last_attempt) return "最近一次更新失敗";
  if (entry.state === "stale_strategy") return "策略為上一版";
  const recency = recencyLabel(d.recency, d.times);
  return recency;
}

function QualityList({ entry, d, best }: {
  entry: LeaderboardEntry; d: LeaderboardDetail; best: OpportunityRow | null;
}) {
  const c = d.consensus;
  const rows: { k: string; v: string; warn?: boolean }[] = [
    { k: "分析師資料來源",
      v: `${d.analyst_source?.name ?? "—"}${d.analyst_source?.is_fixture ? "（測試資料）" : ""}` },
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
