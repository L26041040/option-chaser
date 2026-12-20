/**
 * 桌面版展開區的 Trend Chart 面板（FINAL-C3／#466，Owner 採認的設計）。
 *
 * - 預設近五年，可切 1／3／5 年；最高／最低／平均**只看顯示區間**；
 * - **PR 固定以完整有效歷史（後端用近 60 個月算好的值）顯示，不隨區間改變**——前端不重算任何統計；
 * - 滑過圖面（或方向鍵）看任一月份的實際數值；缺月不插值；沒有任何入選門檻線。
 * 手機版不出現這個面板（手機維持原本的資訊量與卡片高度，只改列上圖的視覺與觸控）。
 */
import { useState } from "react";

import type { ConsensusItem, ConsensusSeriesPoint } from "./api";
import DispersionTrend, { lastMonths, monthlyAxis, trendStats, ymLabel } from "./DispersionTrend";
import { prSentence } from "./dispersionRank";
import { PrValue } from "./prColor";

export const TREND_RANGES = [
  { months: 12, label: "1 年" }, { months: 36, label: "3 年" }, { months: 60, label: "5 年" },
] as const;
export const DEFAULT_RANGE_MONTHS = 60;

const pct = (v: number | null) => (v === null ? "—" : `${v.toFixed(1)}%`);

export default function TrendPanel({ series, item }: {
  series: Pick<ConsensusSeriesPoint, "on" | "dispersion" | "qualified">[];
  item: Pick<ConsensusItem, "dispersion" | "as_of" | "percentile" | "status" | "n_analysts">;
}) {
  const [range, setRange] = useState<number>(DEFAULT_RANGE_MONTHS);
  const view = lastMonths(monthlyAxis(series), range);
  const stats = trendStats(view.months, view.values);
  const years = range / 12;
  const current = item.dispersion === null ? null : item.dispersion * 100;
  return (
    <section className="lb-trend-panel" role="region" aria-label="共識趨勢">
      <div className="lb-trend-main">
        <div className="lb-trend-head">
          <div>
            <h3 className="lb-trend-title">分析師分歧率走勢</h3>
            <p className="caption">每月月底一點 · 缺月不連線 · 分歧率越低＝共識越集中</p>
          </div>
          <div className="lb-range-group" role="group" aria-label="圖表區間">
            {TREND_RANGES.map((r) => (
              <button key={r.months} type="button" className="lb-range-btn"
                      aria-pressed={range === r.months} onClick={() => setRange(r.months)}>
                {r.label}
              </button>
            ))}
          </div>
        </div>
        <DispersionTrend series={series} rangeMonths={range}
                         current={{ dispersion: item.dispersion, as_of: item.as_of }} />
      </div>
      <div className="lb-trend-side">
        <div className="lb-trend-card">
          <span className="lb-trend-k">目前分歧率（標準差 ÷ 平均）</span>
          <strong className="lb-trend-v">{pct(current)}</strong>
          <span className="lb-trend-s">有效券商 {item.n_analysts} 家{item.as_of ? ` · 資料日 ${item.as_of}` : ""}</span>
        </div>
        <div className="lb-trend-card">
          <span className="lb-trend-k">歷史共識排名（PR）</span>
          <strong className="lb-trend-v"><PrValue percentile={item.percentile} status={item.status} /></strong>
          <span className="lb-trend-s">{prSentence(item.percentile, item.status)}</span>
          <span className="lb-trend-fine">PR 固定以完整有效歷史（近 60 個月）計算，不隨圖表區間改變；只和這檔股票自己的過去比，不是各股票之間的排名，也不代表目標價會不會達成。</span>
        </div>
        <div className="lb-trend-card" aria-label={`近 ${years} 年的歷史`}>
          <span className="lb-trend-k">近 {years} 年的歷史（跟著上方區間）</span>
          <div className="lb-trend-stats">
            <div><span>最高</span><strong>{pct(stats.max)}</strong><em>{stats.maxAt ? ymLabel(stats.maxAt) : "—"}</em></div>
            <div><span>平均</span><strong>{pct(stats.avg)}</strong><em>有效 {stats.valid} / {stats.total}</em></div>
            <div><span>最低</span><strong>{pct(stats.min)}</strong><em>{stats.minAt ? ymLabel(stats.minAt) : "—"}</em></div>
          </div>
        </div>
      </div>
    </section>
  );
}
