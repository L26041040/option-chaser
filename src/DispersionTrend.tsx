/**
 * 60 個月分析師分歧率 Trend Chart（V3.1-T16／#437；FINAL-C3／#466 改版）。
 *
 * **只改視覺與讀數，不改任何數字**：序列、有效月份、缺月斷線、目前分歧率都來自後端，前端只畫。
 * - **沒有任何入選門檻線**（絕對分歧率門檻與 PR 門檻只用在篩選，不畫在圖上；API 的門檻欄位照舊保留）。
 * - X 軸月份（每月一格，連續月份軸）、Y 軸分歧率（%）；不合格或整個月沒有取樣點 → 斷點，折線斷開，**不插值**。
 *   橫軸刻度文字一律 `YYYY/MM`（UX-02／#475），畫在該月實際位置；刻度數量依寬度自適應（`xTickIndices`：
 *   間隔取 1、2、3、6、12、24 個月裡文字不重疊的最小值，對齊曆月）；讀數也是 `YYYY/MM`。
 * - 目前分歧率另畫一個點（最右一格「目前」，帶光暈），不和月底序列連線；數字寫在圖例（精簡版）或圖右側（完整版）。
 * - 點擊／滑動／方向鍵看任一月份的實際數值（手機：手指按住或拖曳；桌面：滑過）。
 * - 四種外觀（同一套數學）：`mini`（手機收合卡片，整列寬 × 64 px：沒有外框、圖例與說明列，讀數由卡片第二列右側顯示）、
 *   `compact` 窄版（較窄的桌面寬度，320×112）、`compact` 寬版（桌面表格列的小走勢，200×56，只畫線與目前點）、
 *   完整版（桌面展開區的 `TrendPanel`：區間最高／最低／平均直接標在圖上）。
 * - `rangeMonths`：只顯示最近 N 個月（1／3／5 年切換用）；最高／最低／平均只看顯示區間，**PR 不在這裡算**（PR 由後端用完整有效歷史算好，
 *   畫面直接顯示後端給的值，不隨區間改變）。
 */
import { useEffect, useRef, useState } from "react";

import type { ConsensusSeriesPoint } from "./api";
import { ivYAxisDomain } from "./ivHistoryChart";

export const TREND_WIDTH = 760;
export const TREND_HEIGHT = 320;
const CURRENT_LABEL = "目前";

const pct = (v: number) => `${v.toFixed(1)}%`;
/** 座標軸刻度標籤：整數不帶小數（「12%」比「12.0%」短，窄圖左邊不被裁掉）。 */
const tickLabel = (v: number) => (Number.isInteger(v) ? `${v}%` : `${v.toFixed(1)}%`);

function monthKey(iso: string): string {
  return iso.slice(0, 7);
}

function nextMonth(key: string): string {
  const [y, m] = key.split("-").map(Number);
  return m === 12 ? `${y + 1}-01` : `${y}-${String(m + 1).padStart(2, "0")}`;
}

/**
 * 連續月份軸：從序列第一個月到最後一個月，每月一格；沒有取樣點或不合格的月份值為 `null`（斷點）。
 * 值是百分比（分歧率 × 100）。純函式，測試直接驗。
 */
export function monthlyAxis(
  series: Pick<ConsensusSeriesPoint, "on" | "dispersion" | "qualified">[],
): {
  months: string[]; values: (number | null)[]; qualified: number;
} {
  if (series.length === 0) return { months: [], values: [], qualified: 0 };
  const byMonth = new Map(series.map((p) => [monthKey(p.on), p]));
  const first = monthKey(series[0].on);
  const last = monthKey(series[series.length - 1].on);
  const months: string[] = [];
  for (let m = first; m <= last; m = nextMonth(m)) months.push(m);
  const values = months.map((m) => {
    const p = byMonth.get(m);
    return p && p.qualified && p.dispersion !== null ? p.dispersion * 100 : null;
  });
  return { months, values, qualified: values.filter((v) => v !== null).length };
}

/** 只留最近 `months` 個月（沒給或比序列長＝全部）。純函式；缺月仍是 `null`，不補值。 */
export function lastMonths(axis: { months: string[]; values: (number | null)[] }, months?: number) {
  if (!months || months >= axis.months.length) return { months: axis.months, values: axis.values };
  return { months: axis.months.slice(-months), values: axis.values.slice(-months) };
}

export interface TrendStats {
  max: number | null; min: number | null; avg: number | null;
  maxAt: string | null; minAt: string | null; valid: number; total: number;
}

/** 顯示區間內的最高／最低／平均（只算有效月份；全部缺資料時都是 `null`）。 */
export function trendStats(months: string[], values: (number | null)[]): TrendStats {
  let max: number | null = null; let min: number | null = null; let maxAt: string | null = null;
  let minAt: string | null = null; let sum = 0; let valid = 0;
  values.forEach((v, i) => {
    if (v === null) return;
    valid += 1; sum += v;
    if (max === null || v > max) { max = v; maxAt = months[i]; }
    if (min === null || v < min) { min = v; minAt = months[i]; }
  });
  return { max, min, avg: valid ? sum / valid : null, maxAt, minAt, valid, total: values.length };
}

/** 座標軸刻度：落在 [lo, hi] 內、至多 `maxTicks` 個、取整齊的間距（1／2／2.5／5／10…）。 */
export function niceTicks(lo: number, hi: number, maxTicks = 3): number[] {
  const span = hi - lo;
  if (!(span > 0)) return [lo];
  const steps = [0.5, 1, 2, 2.5, 5, 10, 20, 25, 50, 100];
  const step = steps.find((s) => Math.floor(hi / s) - Math.ceil(lo / s) + 1 <= maxTicks) ?? steps[steps.length - 1];
  const ticks: number[] = [];
  for (let t = Math.ceil(lo / step) * step; t <= hi + 1e-9; t += step) ticks.push(Math.round(t * 1000) / 1000);
  return ticks.length > 0 ? ticks : [Math.round(((lo + hi) / 2) * 10) / 10];
}

export const TREND_COMPACT_SIZE = { width: 320, height: 112 };
export const TREND_PANEL_SIZE = { width: TREND_WIDTH, height: TREND_HEIGHT };

interface Geom {
  W: number; H: number; L: number; R: number; T: number; B: number; tiny: boolean; panel: boolean; mini: boolean;
}

/** 手機收合卡片的迷你走勢：整列寬（卡片 358 px 寬時約 328）× 64 px。 */
export const TREND_MINI_SIZE = { width: 328, height: 64 };

function geometry(compact: boolean, size?: { width: number; height: number }, mini = false): Geom {
  if (mini) {
    // 沒有外框；左邊留給 Y 軸刻度標籤（「12.5%」要放得下、不被切掉）、右邊給「目前」點，上下各留一點讓線與點不貼邊、底下留一行 YYYY/MM。
    const W = size?.width ?? TREND_MINI_SIZE.width;
    const H = size?.height ?? TREND_MINI_SIZE.height;
    return { W, H, L: 38, R: 8, T: 5, B: 15, tiny: false, panel: false, mini: true };
  }
  if (!compact) return { ...{ W: TREND_WIDTH, H: TREND_HEIGHT }, L: 48, R: 92, T: 30, B: 34, tiny: false, panel: true, mini: false };
  const W = size?.width ?? TREND_COMPACT_SIZE.width;
  const H = size?.height ?? TREND_COMPACT_SIZE.height;
  if (W < 240) return { W, H, L: 5, R: 8, T: 7, B: 7, tiny: true, panel: false, mini: false };   // 桌面表格列的小走勢：只畫線與目前點
  return { W, H, L: 38, R: 12, T: 14, B: 22, tiny: false, panel: false, mini: false };
}

/** 刻度間隔候選（月）：1、2、3、6、12、24。 */
export const TICK_STEPS = [1, 2, 3, 6, 12, 24] as const;

/** `YYYY-MM` → `YYYY/MM`（橫軸刻度與讀數的統一寫法，UX-02／#475）。 */
export function ymLabel(month: string): string {
  return month.replace("-", "/");
}

/**
 * 橫軸刻度（UX-02／#475）：文字一律 `YYYY/MM`、畫在該月實際位置；刻度對齊曆月（間隔 12＝每年 1 月、6＝1／7 月、
 * 3＝1／4／7／10 月、2＝奇數月、1＝每月、24＝每兩年的 1 月）。**間隔取 1、2、3、6、12、24 個月裡「相鄰刻度文字不重疊」的
 * 最小值**——`minGapSlots` 是相鄰刻度中心至少要隔幾格（由繪圖寬度與文字寬度算出）。純函式，測試直接驗。
 * 選不到整齊的對齊點（例如資料不足一年）就退回等距取樣的第一格起，仍然保證不重疊。
 */
export function xTickIndices(months: string[], minGapSlots: number): { index: number; label: string }[] {
  if (months.length === 0) return [];
  const monthNo = (m: string) => Number(m.slice(5, 7));
  const yearNo = (m: string) => Number(m.slice(0, 4));
  const aligned = (m: string, step: number) => {
    if (step === 24) return monthNo(m) === 1 && yearNo(m) % 2 === 0;
    return (monthNo(m) - 1) % step === 0;
  };
  for (const step of TICK_STEPS) {
    if (step < minGapSlots) continue;                  // 間隔小於文字要的格數＝一定重疊
    const ticks = months.map((m, i) => ({ index: i, label: ymLabel(m), ok: aligned(m, step) }))
      .filter((t) => t.ok).map(({ index, label }) => ({ index, label }));
    if (ticks.length >= 2 || (ticks.length === 1 && months.length <= step)) return ticks;
  }
  // 太窄或資料太短：只標最右邊（最近的）一個月，保證不重疊。
  const last = months.length - 1;
  return [{ index: last, label: ymLabel(months[last]) }];
}

function useScrub(slots: number, vbWidth: number, left: number, right: number) {
  const svgRef = useRef<SVGSVGElement>(null);
  const [active, setActive] = useState<number | null>(null);
  const fromClientX = (clientX: number) => {
    const svg = svgRef.current;
    if (!svg || slots === 0) return;
    const rect = svg.getBoundingClientRect();
    if (rect.width === 0) return;
    const vx = ((clientX - rect.left) / rect.width) * vbWidth;
    const plot = vbWidth - left - right;
    const idx = slots === 1 ? 0 : Math.round(((vx - left) / plot) * (slots - 1));
    setActive(Math.max(0, Math.min(slots - 1, idx)));
  };
  const capture = (e: React.PointerEvent<SVGSVGElement>, on: boolean) => {
    const t = e.currentTarget;
    try {
      if (on && typeof t.setPointerCapture === "function") t.setPointerCapture(e.pointerId);
      if (!on && typeof t.releasePointerCapture === "function") t.releasePointerCapture(e.pointerId);
    } catch { /* 環境不支援就算了 */ }
  };
  return {
    svgRef, active,
    props: {
      tabIndex: 0,
      onPointerDown: (e: React.PointerEvent<SVGSVGElement>) => { fromClientX(e.clientX); capture(e, true); },
      onPointerMove: (e: React.PointerEvent<SVGSVGElement>) => fromClientX(e.clientX),
      onPointerUp: (e: React.PointerEvent<SVGSVGElement>) => capture(e, false),
      onPointerCancel: (e: React.PointerEvent<SVGSVGElement>) => { capture(e, false); setActive(null); },
      onPointerLeave: () => setActive(null),
      onBlur: () => setActive(null),
      onKeyDown: (e: React.KeyboardEvent<SVGSVGElement>) => {
        if (slots === 0) return;
        if (e.key === "ArrowRight") { e.preventDefault(); setActive((i) => Math.min(slots - 1, (i ?? -1) + 1)); }
        else if (e.key === "ArrowLeft") { e.preventDefault(); setActive((i) => Math.max(0, (i ?? slots) - 1)); }
        else if (e.key === "Escape") setActive(null);
      },
    },
  };
}

/** 手機迷你走勢圖的觸控讀數（顯示在卡片第二列右側）：`label`＝`YYYY/MM`（目前那一格寫「目前」）、`value`＝數值或「無有效資料」。 */
export interface TrendReadout { label: string; value: string }

export default function DispersionTrend({
  series, current, compact = false, size, rangeMonths, mini = false, onReadout,
}: {
  series: Pick<ConsensusSeriesPoint, "on" | "dispersion" | "qualified">[];
  /** 目前分歧率（0–1 比例）與資料日期。 */
  current: { dispersion: number | null; as_of: string | null };
  /** 排行榜列上的精簡版（手機卡片／桌面表格列）。 */
  compact?: boolean;
  size?: { width: number; height: number };
  /** 只顯示最近 N 個月（桌面展開區 1／3／5 年切換）；沒給＝全部（60 個月）。 */
  rangeMonths?: number;
  /** 手機收合卡片的迷你走勢（UX-02／#475）：沒有外框、圖例與說明列，也沒有圖內浮框；觸控讀數交給 `onReadout`。 */
  mini?: boolean;
  /** 迷你走勢的觸控／滑鼠／鍵盤讀數：有讀數時給 `{label, value}`，放開或離開時給 `null`。 */
  onReadout?: (r: TrendReadout | null) => void;
}) {
  const g = geometry(compact || mini, size, mini);
  const full = monthlyAxis(series);
  const { months, values } = lastMonths(full, rangeMonths);
  const currentPct = current.dispersion === null ? null : current.dispersion * 100;
  const n = months.length;
  const slots = n + 1;                                         // 每個月一格＋最右一格「目前」
  const allValues = [...values, currentPct];
  const raw = ivYAxisDomain(allValues);
  const scrub = useScrub(slots, g.W, g.L, g.R);
  const readoutRef = useRef(onReadout);
  readoutRef.current = onReadout;
  const caption = `有效月份 ${full.qualified} / ${full.months.length} 個月；缺資料或不合格的月份留白、不連線。`;
  if (raw === null || n === 0) {
    return (
      <div className="dispersion-trend">
        <p className="caption">沒有每月分歧率資料。</p>
      </div>
    );
  }
  const [lo, hi] = [Math.max(0, raw[0]), raw[1]];
  const plotW = g.W - g.L - g.R;
  const plotH = g.H - g.T - g.B;
  const xAt = (i: number) => g.L + (slots === 1 ? 0 : (plotW * i) / (slots - 1));
  const yAt = (v: number) => g.T + (1 - (v - lo) / (hi - lo)) * plotH;
  const baseY = g.T + plotH;
  const runs: [number, number][][] = [];
  let run: [number, number][] = [];
  values.forEach((v, i) => {
    if (v === null) { if (run.length) runs.push(run); run = []; } else run.push([xAt(i), yAt(v)]);
  });
  if (run.length) runs.push(run);
  const pts = (r: [number, number][]) => r.map(([x, y]) => `${x.toFixed(1)},${y.toFixed(1)}`).join(" ");
  const stats = trendStats(months, values);
  const yTicks = g.tiny ? [] : niceTicks(lo, hi, g.panel ? 4 : 3);
  // 刻度文字 `YYYY/MM` 約 40～46 px 寬：相鄰刻度中心至少隔 56 px（完整版）／52 px（窄版、迷你）才不重疊——
  // 實際間隔取 1、2、3、6、12、24 個月裡夠寬的最小值（完整版 5 年＝每 6 個月、3 年＝每 6 個月、1 年＝每 2 個月；
  // 手機迷你近 5 年＝每 12 個月 5 個）。
  const perSlot = plotW / Math.max(1, slots - 1);
  const cx = xAt(n);
  // 完整版（面板）軸上最右邊另有一個「目前」標籤：離它不到 50 px 的月份刻度拿掉，兩個字不疊在一起。
  const xTicks = g.tiny ? [] : xTickIndices(months, Math.max(1, Math.ceil((g.panel ? 56 : 52) / perSlot)))
    .filter((t) => !g.panel || cx - xAt(t.index) >= 50);
  const cy = currentPct === null ? null : yAt(currentPct);
  // 切換區間後，舊的讀數位置可能超出新區間：視為沒有讀數（不顯示過期或不存在的月份）。
  const activeIdx = scrub.active !== null && scrub.active <= n ? scrub.active : null;
  const activeValue = activeIdx === null ? null : (activeIdx === n ? currentPct : values[activeIdx]);
  // 讀數的月份寫法一律 `YYYY/MM`（UX-02／#475）；最右一格是「目前」，帶資料日。
  const activeLabel = activeIdx === null ? "" : activeIdx === n
    ? `${CURRENT_LABEL} ${current.as_of ?? ""}`.trim() : ymLabel(months[activeIdx]);
  const rangeLabel = rangeMonths && rangeMonths < full.months.length ? `（目前顯示近 ${Math.round(rangeMonths / 12)} 年）` : "";
  // 區間最高／最低標籤（完整版）：沿用資料點位置，往圖內側收。
  const iMax = stats.maxAt === null ? -1 : months.indexOf(stats.maxAt);
  const iMin = stats.minAt === null ? -1 : months.indexOf(stats.minAt);
  const annotate = g.panel && stats.valid >= 2;
  const tipW = g.panel ? 176 : 112;
  const tipX = activeIdx === null ? 0 : Math.max(g.L, Math.min(g.W - g.R - tipW + (g.panel ? 40 : 0), xAt(activeIdx) + 10));
  // 區間最高／最低的標籤：靠近左右邊緣時往內靠，不與右側「目前」標籤或座標軸重疊。
  const anchorFor = (x: number) => (x > g.W - g.R - 80 ? "end" : x < g.L + 80 ? "start" : "middle");
  const dxFor = (a: string) => (a === "end" ? -10 : a === "start" ? 10 : 0);

  return (
    <div className={`dispersion-trend${compact ? " is-compact" : ""}${g.tiny ? " is-tiny" : ""}${g.panel ? " is-panel" : ""}${g.mini ? " is-mini" : ""}`}>
      <svg
        ref={scrub.svgRef}
        className="iv-trend-chart dispersion-trend-chart"
        viewBox={`0 0 ${g.W} ${g.H}`}
        role="img"
        aria-label={`60 個月分析師分歧率走勢${rangeLabel}：${caption}可用滑鼠移動、觸控拖曳或方向鍵瀏覽每月數值`}
        {...scrub.props}
      >
        {yTicks.map((v) => (
          <g key={v} className="dt-grid">
            <line x1={g.L} x2={g.W - g.R} y1={yAt(v)} y2={yAt(v)} />
            {/* 迷你圖：貼著底邊（不到 6 px）的刻度只畫格線、不寫字——字會壓到下面一列 YYYY/MM。 */}
            {!(g.mini && baseY - yAt(v) < 6) && (
              <text x={g.L - 6} y={yAt(v) + 4} textAnchor="end" className="dt-axis-label">{tickLabel(v)}</text>
            )}
          </g>
        ))}
        {xTicks.map(({ index, label }) => {
          // 貼近左右邊緣的刻度文字往內靠，不被 SVG 邊界切掉。
          const x = xAt(index);
          const anchor = x + 24 > g.W ? "end" : x - 24 < 0 ? "start" : "middle";
          return (
            <text key={index} x={x} y={g.H - (g.panel ? 10 : g.mini ? 3 : 6)} textAnchor={anchor}
                  className="dt-axis-label">{label}</text>
          );
        })}
        {g.panel && (
          <text x={cx} y={g.H - 10} textAnchor="middle" className="dt-axis-label">{CURRENT_LABEL}</text>
        )}
        {runs.filter((r) => r.length > 1).map((r, i) => (
          <path key={`a${i}`} className="dt-area"
                d={`M${r[0][0].toFixed(1)},${baseY} L${pts(r).replace(/ /g, " L")} L${r[r.length - 1][0].toFixed(1)},${baseY} Z`} />
        ))}
        {annotate && stats.avg !== null && (
          <g className="dt-avg">
            <line x1={g.L} x2={g.W - g.R} y1={yAt(stats.avg)} y2={yAt(stats.avg)} strokeDasharray="6 4" />
            <text x={g.W - g.R + 8} y={yAt(stats.avg) + 4} className="dt-axis-label">平均 {pct(stats.avg)}</text>
          </g>
        )}
        {runs.map((r, i) => (
          <polyline key={i} fill="none" className="dt-line" points={pts(r)} />
        ))}
        {/* 單點片段（前後都是斷點）畫成一個點，不被當成無法連線而丟棄。 */}
        {runs.filter((r) => r.length === 1).map((r, i) => (
          <circle key={`s${i}`} cx={r[0][0]} cy={r[0][1]} r={g.tiny ? 1.8 : 2.4} className="dt-single" />
        ))}
        {annotate && iMax >= 0 && stats.max !== null && (
          <g className="dt-extreme">
            <circle cx={xAt(iMax)} cy={yAt(stats.max)} r={4} />
            <text x={xAt(iMax) + dxFor(anchorFor(xAt(iMax)))} y={yAt(stats.max) - 9}
                  textAnchor={anchorFor(xAt(iMax))}>最高 {pct(stats.max)}</text>
          </g>
        )}
        {annotate && iMin >= 0 && stats.min !== null && iMin !== iMax && (
          <g className="dt-extreme">
            <circle cx={xAt(iMin)} cy={yAt(stats.min)} r={4} />
            <text x={xAt(iMin) + dxFor(anchorFor(xAt(iMin)))} y={yAt(stats.min) + 19}
                  textAnchor={anchorFor(xAt(iMin))}>最低 {pct(stats.min)}</text>
          </g>
        )}
        {currentPct !== null && cy !== null && (
          <g>
            <circle cx={cx} cy={cy} r={g.tiny ? 5.5 : g.panel ? 9 : 8} className="dt-current-halo" />
            <circle cx={cx} cy={cy} r={g.tiny ? 3.4 : g.panel ? 5.5 : 4.5} className="dt-current" />
            {g.panel && (
              <text x={g.W - g.R + 8} y={cy + (stats.avg !== null && Math.abs(yAt(stats.avg) - cy) < 18 ? (yAt(stats.avg) <= cy ? 22 : -14) : 5)}
                    className="dt-current-label">{CURRENT_LABEL} {pct(currentPct)}</text>
            )}
          </g>
        )}
        {activeIdx !== null && (
          <g className="chart-tooltip">
            <line x1={xAt(activeIdx)} x2={xAt(activeIdx)} y1={g.T} y2={baseY} className="chart-scrub-line" />
            {activeValue !== null && <circle cx={xAt(activeIdx)} cy={yAt(activeValue)} r={g.mini ? 3.5 : 4} className="dt-active-dot" />}
            {/* 迷你走勢沒有圖內浮框（不遮折線）：讀數顯示在卡片第二列右側（`onReadout`）。 */}
            {!g.mini && (
              <>
                <rect x={tipX} y={g.panel ? 4 : 1} width={tipW} height={g.panel ? 40 : 34} rx={8} className="dt-bubble" />
                <text x={tipX + 10} y={g.panel ? 19 : 14} className="dt-bubble-label">{activeLabel}</text>
                <text x={tipX + 10} y={g.panel ? 36 : 29} className="dt-bubble-value">
                  {activeValue === null ? "無有效資料" : pct(activeValue)}
                </text>
              </>
            )}
          </g>
        )}
      </svg>
      {g.mini ? (
        <Readout label={activeLabel} value={activeIdx === null ? null : (activeValue === null ? "無有效資料" : pct(activeValue))}
                 notify={readoutRef} />
      ) : compact ? (
        // 用 div／span、不用 ul／li：圖放在排行榜的 <li> 列裡，圖例不能再多出一堆 listitem。
        <div className="dt-mini" role="group" aria-label="走勢圖圖例">
          <span><i className="dt-key dt-key-line" />每月分歧率</span>
          <span><i className="dt-key dt-key-current" />目前 {currentPct === null ? "—" : pct(currentPct)}</span>
          {!g.tiny && <span className="dt-mini-note">近 5 年 · 缺月不連線 · 按住圖面看每月數值</span>}
        </div>
      ) : (
        <>
          <ul className="dt-legend" aria-label="走勢圖圖例">
            <li><span className="dt-key dt-key-line" />每月月底分歧率（合格月份）</li>
            {annotate && <li><span className="dt-key dt-key-avg" />區間平均</li>}
            {annotate && <li><span className="dt-key dt-key-extreme" />區間最高／最低</li>}
            <li><span className="dt-key dt-key-current" />
              目前 {currentPct === null ? "—" : pct(currentPct)}{current.as_of ? `（${current.as_of}）` : ""}</li>
          </ul>
          <p className="caption">{caption}</p>
        </>
      )}
    </div>
  );
}


/**
 * 迷你走勢的讀數橋：不畫任何東西，只在讀數變化（開始／移動／放開）時通知卡片（`onReadout`）。
 * 放在 JSX 裡（不是 hook）——原因：`DispersionTrend` 在沒有資料時提早回傳，hook 不能放在提早回傳之後。
 */
function Readout({ label, value, notify }: {
  label: string; value: string | null; notify: React.MutableRefObject<((r: TrendReadout | null) => void) | undefined>;
}) {
  useEffect(() => {
    notify.current?.(value === null ? null : { label, value });
  }, [label, value, notify]);
  useEffect(() => () => notify.current?.(null), [notify]);   // 卸載（收合、換資料）就清掉讀數
  return null;
}
