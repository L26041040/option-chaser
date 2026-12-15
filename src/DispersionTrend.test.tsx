/**
 * V3.1-T16（#437，E4）＋FINAL-C3（#466）：60 個月分歧率 Trend Chart。斷線不插值、有效月份數、**沒有任何入選門檻線**、
 * 最近 N 個月（1／3／5 年）、區間最高／最低／平均、點擊／方向鍵看指定月份的值。
 */
import { fireEvent, render, screen, within } from "@testing-library/react";
import { describe, expect, it } from "vitest";

import type { ConsensusSeriesPoint } from "./api";
import DispersionTrend, { lastMonths, monthlyAxis, niceTicks, trendStats } from "./DispersionTrend";

const pt = (on: string, d: number | null, qualified = true): ConsensusSeriesPoint => ({
  on, n_analysts: 8, mean: 100, stdev: d === null ? null : d * 100, dispersion: d,
  qualified, reason: qualified ? null : "insufficient_analysts",
});

// 2026-01～2026-06：三月不合格、四月整個月沒有取樣點。
const SERIES = [pt("2026-01-30", 0.05), pt("2026-02-27", 0.06),
                pt("2026-03-31", 0.07, false), pt("2026-05-29", 0.08), pt("2026-06-30", 0.09)];

describe("monthlyAxis：連續月份軸、缺資料是斷點", () => {
  it("不合格與沒有取樣點的月份都是 null，不插值", () => {
    const axis = monthlyAxis(SERIES);
    expect(axis.months).toEqual(["2026-01", "2026-02", "2026-03", "2026-04", "2026-05", "2026-06"]);
    expect(axis.values.map((v) => (v === null ? null : Number(v.toFixed(6)))))
      .toEqual([5, 6, null, null, 8, 9]);
    expect(axis.qualified).toBe(4);
  });
});

describe("區間與統計（純函式）", () => {
  const axis = monthlyAxis(SERIES);
  it("lastMonths 只留最近 N 個月；缺月仍是 null；N 比序列長＝全部", () => {
    expect(lastMonths(axis, 3).months).toEqual(["2026-04", "2026-05", "2026-06"]);
    expect(lastMonths(axis, 3).values.map((v) => (v === null ? null : Math.round(v)))).toEqual([null, 8, 9]);
    expect(lastMonths(axis, 60)).toEqual({ months: axis.months, values: axis.values });
    expect(lastMonths(axis, undefined).months).toHaveLength(6);
  });
  it("trendStats 只算有效月份：最高／最低／平均／有效月數；全缺時都是 null", () => {
    const s = trendStats(axis.months, axis.values);
    expect(s.max).toBeCloseTo(9); expect(s.min).toBeCloseTo(5); expect(s.avg).toBeCloseTo(7);
    expect([s.maxAt, s.minAt, s.valid, s.total]).toEqual(["2026-06", "2026-01", 4, 6]);
    const none = trendStats(["2026-01", "2026-02"], [null, null]);
    expect([none.max, none.min, none.avg, none.valid]).toEqual([null, null, null, 0]);
  });
  it("最高／最低／平均隨區間變：近 3 個月只看 5、6 月", () => {
    const v = lastMonths(axis, 3);
    const s = trendStats(v.months, v.values);
    expect(s.min).toBeCloseTo(8); expect(s.max).toBeCloseTo(9); expect(s.avg).toBeCloseTo(8.5);
    expect(s.valid).toBe(2);
  });
  it("niceTicks：整齊的刻度、數量受限、永遠落在範圍內", () => {
    expect(niceTicks(4.2, 13.8, 3)).toEqual([5, 10]);
    expect(niceTicks(0, 30, 3)).toEqual([0, 20]);
    for (const [lo, hi] of [[0.3, 0.9], [6, 6.4], [5, 25], [11.2, 11.3]]) {
      const t = niceTicks(lo, hi, 3);
      expect(t.length).toBeGreaterThan(0); expect(t.length).toBeLessThanOrEqual(3);
      expect(t.every((x) => x >= lo - 1e-9 && x <= hi + 1e-9)).toBe(true);
    }
  });
});

function renderChart(props: Partial<React.ComponentProps<typeof DispersionTrend>> = {}) {
  render(<DispersionTrend series={SERIES} current={{ dispersion: 0.04, as_of: "2026-07-15" }} {...props} />);
  return screen.getByRole("img", { name: /60 個月分析師分歧率走勢/ });
}

describe("DispersionTrend 畫面", () => {
  it("斷點把折線切成兩段；有效月份數照實寫", () => {
    const svg = renderChart();
    expect(svg.querySelectorAll("polyline.dt-line")).toHaveLength(2);   // 1–2 月、5–6 月
    expect(screen.getByText("有效月份 4 / 6 個月；缺資料或不合格的月份留白、不連線。"))
      .toBeInTheDocument();
  });

  it("沒有任何入選門檻線：圖上、圖例、說明文字都沒有「門檻」", () => {
    for (const compact of [false, true]) {
      const { container, unmount } = render(
        <DispersionTrend series={SERIES} current={{ dispersion: 0.04, as_of: "2026-07-15" }} compact={compact} />);
      expect(container.querySelector(".dt-threshold, .dt-threshold-abs, .dt-threshold-pr, .dt-key-abs, .dt-key-pr")).toBeNull();
      expect(container.textContent).not.toContain("門檻");
      expect(container.textContent).not.toMatch(/PR\s*≥/);
      unmount();
    }
  });

  it("完整版：目前值、區間平均、區間最高／最低直接標在圖上；圖例只剩資料本身", () => {
    const svg = renderChart();
    expect(svg.querySelector(".dt-current")).not.toBeNull();
    expect(svg.querySelector(".dt-avg")).not.toBeNull();
    expect(svg.textContent).toContain("最高 9.0%");
    expect(svg.textContent).toContain("最低 5.0%");
    expect(svg.textContent).toContain("目前 4.0%");
    const legend = screen.getByRole("list", { name: "走勢圖圖例" });
    expect(legend).toHaveTextContent("目前 4.0%（2026-07-15）");
    expect(legend).toHaveTextContent("區間平均");
  });

  it("rangeMonths：只畫最近 N 個月，缺月照舊斷開；最高／最低標在顯示區間內", () => {
    const svg = renderChart({ rangeMonths: 3 });                       // 4、5、6 月：只剩 5–6 月一段
    expect(svg.querySelectorAll("polyline.dt-line")).toHaveLength(1);
    expect(svg.textContent).toContain("最高 9.0%");
    expect(svg.textContent).toContain("最低 8.0%");
    expect(svg.getAttribute("aria-label")).toContain("60 個月分析師分歧率走勢");
  });

  it("精簡版（手機卡片）：同一套走勢、目前點（帶光暈）、圖例只有兩項＋一行說明、仍可看每月數值", () => {
    const svg = renderChart({ compact: true, size: { width: 320, height: 112 } });
    expect(svg.querySelectorAll("polyline.dt-line")).toHaveLength(2);
    expect(svg.querySelector(".dt-current")).not.toBeNull();
    expect(svg.querySelector(".dt-current-halo")).not.toBeNull();
    const mini = screen.getByRole("group", { name: "走勢圖圖例" });
    expect(mini).toHaveTextContent("每月分歧率");
    expect(mini).toHaveTextContent("目前 4.0%");
    expect(mini).toHaveTextContent("缺月不連線");
    expect(svg.querySelector(".dt-extreme")).toBeNull();             // 精簡版不加最高／最低標註（資訊量維持原樣）
  });

  it("桌面表格列的小走勢（寬 200）：只有線與目前點，沒有座標標籤", () => {
    const svg = renderChart({ compact: true, size: { width: 200, height: 56 } });
    expect(svg.querySelectorAll("text")).toHaveLength(0);
    expect(svg.querySelector(".dt-current")).not.toBeNull();
  });

  it("方向鍵（同一個 scrubber）看指定月份的值；斷點月份寫「無有效資料」", () => {
    const svg = renderChart();
    svg.focus();
    fireEvent.keyDown(svg, { key: "ArrowLeft" });              // 最右一格：目前
    let tip = svg.querySelector(".chart-tooltip")!;
    expect(within(tip as unknown as HTMLElement).getByText("目前 2026-07-15")).toBeTruthy();
    expect(tip.textContent).toContain("4.0%");
    fireEvent.keyDown(svg, { key: "ArrowLeft" });              // 2026-06
    tip = svg.querySelector(".chart-tooltip")!;
    expect(tip.textContent).toContain("2026-06");
    expect(tip.textContent).toContain("9.0%");
    fireEvent.keyDown(svg, { key: "ArrowLeft" });
    fireEvent.keyDown(svg, { key: "ArrowLeft" });              // 2026-04：整個月沒有資料
    tip = svg.querySelector(".chart-tooltip")!;
    expect(tip.textContent).toContain("2026-04");
    expect(tip.textContent).toContain("無有效資料");
    fireEvent.keyDown(svg, { key: "Escape" });
    expect(svg.querySelector(".chart-tooltip")).toBeNull();
  });

  it("切換區間後，超出新區間的讀數位置不顯示（不出現不存在的月份）", () => {
    const { rerender } = render(<DispersionTrend series={SERIES} rangeMonths={6}
                                                  current={{ dispersion: 0.04, as_of: "2026-07-15" }} />);
    const svg = screen.getByRole("img", { name: /60 個月分析師分歧率走勢/ });
    svg.focus();
    for (let i = 0; i < 4; i += 1) fireEvent.keyDown(svg, { key: "ArrowLeft" });   // 目前 → 06 → 05 → 04 → 03（讀數落在第 3 個月）
    expect(svg.querySelector(".chart-tooltip")).not.toBeNull();
    rerender(<DispersionTrend series={SERIES} rangeMonths={1}
                              current={{ dispersion: 0.04, as_of: "2026-07-15" }} />);   // 新區間只剩 1 個月＋目前
    expect(screen.getByRole("img", { name: /60 個月分析師分歧率走勢/ }).querySelector(".chart-tooltip")).toBeNull();
  });
});
