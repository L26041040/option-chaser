/**
 * V3.1-T16（#437，E4）：60 個月分析師分歧率 Trend Chart——機會頁展開第一層直接顯示，取代逐月文字清單。
 *
 * 沿用既有 IV 走勢圖的建置塊（`./IvHistory` 的 `useChartScrubber`／`toPixel`／`ChartTooltip`、
 * `./ivHistoryChart` 的 `contiguousRuns`／`ivChartPoints`／`ivYAxisDomain`／`xAxisTicks`），不另寫圖表框架：
 *
 * - X 軸月份（每月一格，連續月份軸）、Y 軸分歧率（%）。
 * - 只畫**合格**的月份；不合格或整個月沒有取樣點 → 那一格是斷點，折線斷開，不插值。
 * - 目前分歧率另畫一個點（最右一格「目前」），不和月底序列連線。
 * - 絕對分歧率門檻線（使用者設定）與 PR 門檻線（後端用同一個 midrank 函式換算好的分歧率值，
 *   前端只畫線、不重算）；有效月份不足時不畫 PR 線並照實說明。
 * - 點擊／滑動／方向鍵看指定月份的值（同一個 scrubber）。
 */
import type { ConsensusSeriesPoint } from "./api";
import {
  ChartTooltip, PAD_BOTTOM, PAD_LEFT, PAD_RIGHT, PAD_TOP, toPixel, useChartScrubber,
} from "./IvHistory";
import {
  contiguousRuns, ivChartPoints, ivYAxisDomain, xAxisTicks,
} from "./ivHistoryChart";

export const TREND_WIDTH = 320;
export const TREND_HEIGHT = 170;
const CURRENT_LABEL = "目前";

export interface PrThreshold {
  dispersion: number | null;
  inclusive: boolean;
  all_pass: boolean;
}

const pct = (v: number) => `${v.toFixed(1)}%`;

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

export function prLineText(t: PrThreshold | null, prMin: number): string {
  if (t === null) return "有效月份不足，不畫 PR 門檻線";
  if (t.all_pass || t.dispersion === null) return `PR ≥ ${prMin}：任何分歧率都通過，不畫線`;
  return `PR ≥ ${prMin} 門檻：分歧率 ${t.inclusive ? "≤" : "<"} ${pct(t.dispersion * 100)}`;
}

/** 排行榜列上的精簡版（V3.3-C／#449）：同一個元件、同一套數學（序列、y 軸範圍、門檻線、斷線、讀數都不變），
 *  只是不顯示圖例清單與說明段落，改為單行小圖例；圖的大小依版面（手機寬、桌面窄）由呼叫端指定。 */
export const TREND_COMPACT_SIZE = { width: 320, height: 112 };

export default function DispersionTrend({
  series, current, dispersionMaxPct, prThreshold, prMin, compact = false, size,
}: {
  series: Pick<ConsensusSeriesPoint, "on" | "dispersion" | "qualified">[];
  /** 目前分歧率（0–1 比例）與資料日期。 */
  current: { dispersion: number | null; as_of: string | null };
  /** 使用者設定的絕對分歧率門檻（%）。 */
  dispersionMaxPct: number;
  prThreshold: PrThreshold | null;
  /** 使用者設定的 PR 門檻（例如 80）。 */
  prMin: number;
  compact?: boolean;
  size?: { width: number; height: number };
}) {
  const width = compact ? (size?.width ?? TREND_COMPACT_SIZE.width) : TREND_WIDTH;
  const height = compact ? (size?.height ?? TREND_COMPACT_SIZE.height) : TREND_HEIGHT;
  const axis = monthlyAxis(series);
  const currentPct = current.dispersion === null ? null : current.dispersion * 100;
  const labels = [...axis.months, CURRENT_LABEL];
  const lineValues = [...axis.values, null];                  // 目前那一格不連線
  const allValues = [...axis.values, currentPct];               // 與 labels 一一對應
  const prPct = prThreshold && !prThreshold.all_pass && prThreshold.dispersion !== null
    ? prThreshold.dispersion * 100 : null;
  // 門檻線只在離資料不遠（≤ 資料最大值 2 倍）時納入 y 軸——使用者把門檻設得很寬時，不為了畫線
  // 把整條走勢壓扁；畫不進圖的門檻線只寫在圖例。
  const dataMax = Math.max(0, ...allValues.filter((v): v is number => v !== null));
  const near = (v: number | null) => (v !== null && v <= dataMax * 2 ? v : null);
  const raw = ivYAxisDomain([...allValues, near(dispersionMaxPct), near(prPct)]);
  const domain: [number, number] | null = raw === null ? null : [Math.max(0, raw[0]), raw[1]];
  const linePts = domain === null ? [] : ivChartPoints(labels, lineValues, domain);
  const allPts = domain === null ? [] : ivChartPoints(labels, allValues, domain);
  const { svgRef, activeIndex, interactionProps } = useChartScrubber(allPts.length, width);

  const caption = `有效月份 ${axis.qualified} / ${axis.months.length} 個月；缺資料或不合格的月份留白、不連線。`;
  if (domain === null || axis.months.length === 0) {
    return (
      <div className="dispersion-trend">
        <p className="caption">沒有每月分歧率資料。</p>
      </div>
    );
  }

  const [lo, hi] = domain;
  const plotHeight = height - PAD_TOP - PAD_BOTTOM;
  const yOf = (v: number) => PAD_TOP + (1 - (v - lo) / (hi - lo)) * plotHeight;
  const inDomain = (v: number) => v >= lo && v <= hi;
  const yTicks: number[] = [hi, (lo + hi) / 2, lo];
  const xTicks = xAxisTicks(linePts.slice(0, -1));
  const runs = contiguousRuns(linePts);
  const currentPt = allPts[allPts.length - 1];
  const active = activeIndex === null ? null : allPts[activeIndex];
  const activeValue = activeIndex === null ? null : allValues[activeIndex];
  const hLine = (v: number, cls: string, label: string) => {
    const py = yOf(v);
    return (
      <g className={cls}>
        <line x1={PAD_LEFT} y1={py} x2={width - PAD_RIGHT} y2={py} strokeDasharray="4 3" />
        <text x={width - PAD_RIGHT - 2} y={py - 3} textAnchor="end" className="chart-tick-label">
          {label}
        </text>
      </g>
    );
  };

  return (
    <div className={`dispersion-trend${compact ? " is-compact" : ""}`}>
      <svg
        ref={svgRef}
        className="iv-trend-chart dispersion-trend-chart"
        viewBox={`0 0 ${width} ${height}`}
        role="img"
        aria-label={`60 個月分析師分歧率走勢：${caption}可用滑鼠移動、觸控拖曳或方向鍵瀏覽每月數值`}
        {...interactionProps}
      >
        {yTicks.map((value, i) => {
          const py = yOf(value);
          return (
            <g key={i}>
              <line x1={PAD_LEFT - 3} y1={py} x2={PAD_LEFT} y2={py} className="chart-tick-mark" />
              <text x={PAD_LEFT - 5} y={py + 3} textAnchor="end" className="chart-tick-label">
                {pct(value)}
              </text>
            </g>
          );
        })}
        {xTicks.map(({ index, label }, i) => {
          const { px } = toPixel(linePts[index], width, height);
          const bottom = height - PAD_BOTTOM;
          // 頭尾刻度往內對齊，月份文字不被圖框裁掉。
          const anchor = i === 0 ? "start" : i === xTicks.length - 1 ? "end" : "middle";
          return (
            <g key={index}>
              <line x1={px} y1={bottom} x2={px} y2={bottom + 3} className="chart-tick-mark" />
              <text x={px} y={height - 3} textAnchor={anchor} className="chart-tick-label">
                {label}
              </text>
            </g>
          );
        })}
        {inDomain(dispersionMaxPct)
          && hLine(dispersionMaxPct, "dt-threshold dt-threshold-abs", `門檻 ${pct(dispersionMaxPct)}`)}
        {prPct !== null && inDomain(prPct)
          && hLine(prPct, "dt-threshold dt-threshold-pr", `PR ≥ ${prMin}`)}
        {runs.map((run, i) => (
          <polyline
            key={i}
            fill="none"
            stroke="var(--acc-text)"
            strokeWidth={1.5}
            className="dt-line"
            points={run.map((p) => {
              const { px, py } = toPixel(p, width, height);
              return `${px},${py}`;
            }).join(" ")}
          />
        ))}
        {/* 單點片段（前後都是斷點）畫成一個點，不被當成無法連線而丟棄。 */}
        {runs.filter((r) => r.length === 1).map((run, i) => {
          const { px, py } = toPixel(run[0], width, height);
          return <circle key={`s${i}`} cx={px} cy={py} r={1.8} className="dt-single" />;
        })}
        {currentPct !== null && currentPt.y !== null && (() => {
          const { px, py } = toPixel(currentPt, width, height);
          return <circle cx={px} cy={py} r={3.5} className="dt-current" />;
        })()}
        {active && (() => {
          const { px } = toPixel(active, width, height);
          return (
            <line x1={px} y1={PAD_TOP} x2={px} y2={height - PAD_BOTTOM}
                  className="chart-scrub-line" />
          );
        })()}
        {active && (
          <ChartTooltip
            point={{ ...active, y: active.y ?? 0.5,
                     label: activeIndex === allPts.length - 1
                       ? `${CURRENT_LABEL} ${current.as_of ?? ""}`.trim() : active.label }}
            value={activeValue} width={width} height={height} format={pct} />
        )}
      </svg>
      {compact ? (
        // 用 div／span、不用 ul／li：圖放在排行榜的 <li> 列裡，圖例不能再多出一堆 listitem。
        <div className="dt-mini" role="group" aria-label="走勢圖圖例">
          <span><i className="dt-key dt-key-line" />分歧率</span>
          <span><i className="dt-key dt-key-current" />目前 {currentPct === null ? "—" : pct(currentPct)}</span>
          <span><i className="dt-key dt-key-abs" />門檻 ≤ {pct(dispersionMaxPct)}</span>
          {prPct !== null && <span><i className="dt-key dt-key-pr" />PR ≥ {prMin}</span>}
        </div>
      ) : (
        <>
          <ul className="dt-legend" aria-label="走勢圖圖例">
            <li><span className="dt-key dt-key-line" />每月分歧率（合格月份）</li>
            <li><span className="dt-key dt-key-current" />
              目前 {currentPct === null ? "—" : pct(currentPct)}{current.as_of ? `（${current.as_of}）` : ""}</li>
            <li><span className="dt-key dt-key-abs" />絕對門檻：分歧率 ≤ {pct(dispersionMaxPct)}</li>
            <li><span className="dt-key dt-key-pr" />{prLineText(prThreshold, prMin)}</li>
          </ul>
          <p className="caption">{caption}</p>
        </>
      )}
    </div>
  );
}
