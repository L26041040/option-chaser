/**
 * V3.1-T16（#437，E4）＋FINAL-C3（#466）：60 個月分歧率 Trend Chart。斷線不插值、有效月份數、**沒有任何入選門檻線**、
 * 最近 N 個月（1／3／5 年）、區間最高／最低／平均、點擊／方向鍵看指定月份的值。
 */
import { fireEvent, render, screen, within } from "@testing-library/react";
import { describe, expect, it } from "vitest";

import type { ConsensusSeriesPoint } from "./api";
import DispersionTrend, {
  lastMonths, monthlyAxis, niceTicks, trendStats, xTickIndices, ymLabel,
} from "./DispersionTrend";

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
    expect(tip.textContent).toContain("2026/06");                // 讀數的月份一律 YYYY/MM（UX-02／#475）
    expect(tip.textContent).toContain("9.0%");
    fireEvent.keyDown(svg, { key: "ArrowLeft" });
    fireEvent.keyDown(svg, { key: "ArrowLeft" });              // 2026-04：整個月沒有資料
    tip = svg.querySelector(".chart-tooltip")!;
    expect(tip.textContent).toContain("2026/04");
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

// ---------- UX-02（#475）：橫軸 YYYY/MM、依寬度自適應 ----------

/** 從 `start`（YYYY-MM）起連續 `n` 個月。 */
function monthsFrom(start: string, n: number): string[] {
  const out: string[] = [];
  let [y, m] = start.split("-").map(Number);
  for (let i = 0; i < n; i += 1) {
    out.push(`${y}-${String(m).padStart(2, "0")}`);
    m += 1;
    if (m === 13) { m = 1; y += 1; }
  }
  return out;
}

describe("橫軸刻度：文字一律 YYYY/MM、畫在該月實際位置、間隔取 1／2／3／6／12／24 個月裡不重疊的最小值", () => {
  const M60 = monthsFrom("2021-12", 60);                        // 2021-12 … 2026-11

  it("ymLabel：YYYY-MM → YYYY/MM", () => {
    expect(ymLabel("2026-03")).toBe("2026/03");
  });

  it("手機近 5 年（每月約 4.8 px、文字至少隔 52 px → 11 格）＝每 12 個月一個、5 個、對齊 1 月", () => {
    const ticks = xTickIndices(M60, 11);
    expect(ticks.map((t) => t.label)).toEqual(["2022/01", "2023/01", "2024/01", "2025/01", "2026/01"]);
    // 位置：刻度的 index 就是該月在月份軸上的位置（不是等分取樣）。
    for (const t of ticks) expect(M60[t.index]).toBe(t.label.replace("/", "-"));
    expect(ticks.length).toBeGreaterThanOrEqual(3);
    expect(ticks.length).toBeLessThanOrEqual(5);
  });

  it("電腦面板：5 年＝每 6 個月（1、7 月）、3 年＝每 6 個月、1 年＝每 2 個月（奇數月）", () => {
    expect(xTickIndices(M60, 6).map((t) => t.label.slice(5)).every((m) => m === "01" || m === "07")).toBe(true);
    expect(xTickIndices(M60, 6).length).toBe(10);
    const m36 = M60.slice(-36);
    expect(xTickIndices(m36, 4).map((t) => t.label.slice(5)).every((m) => m === "01" || m === "07")).toBe(true);
    const m12 = M60.slice(-12);
    const ticks = xTickIndices(m12, 2);
    expect(ticks.every((t) => Number(t.label.slice(5)) % 2 === 1)).toBe(true);        // 1、3、5、7、9、11 月
    expect(ticks.length).toBeGreaterThanOrEqual(5);
  });

  it("不重疊：相鄰刻度至少隔 minGap 格；越窄間隔越大（12 → 24 個月）", () => {
    for (const minGap of [1, 2, 3, 6, 11, 12, 13, 24]) {
      const t = xTickIndices(M60, minGap);
      for (let i = 1; i < t.length; i += 1) expect(t[i].index - t[i - 1].index).toBeGreaterThanOrEqual(minGap);
    }
    expect(xTickIndices(M60, 13).map((t) => t.label)).toEqual(["2022/01", "2024/01", "2026/01"]);   // 24 個月間隔（偶數年 1 月）
  });

  it("間隔 1／2／3 的對齊：每月、奇數月、1／4／7／10 月", () => {
    expect(xTickIndices(M60.slice(0, 6), 1)).toHaveLength(6);
    expect(xTickIndices(M60.slice(0, 12), 2).map((t) => t.label.slice(5))).toEqual(["01", "03", "05", "07", "09", "11"]);
    expect(xTickIndices(monthsFrom("2026-01", 12), 3).map((t) => t.label.slice(5))).toEqual(["01", "04", "07", "10"]);
  });

  it("資料太短或太窄：至少標出最近的一個月（不空白、不重疊）；沒有資料就沒有刻度", () => {
    expect(xTickIndices(monthsFrom("2026-03", 4), 11)).toEqual([{ index: 3, label: "2026/06" }]);
    expect(xTickIndices([], 11)).toEqual([]);
    expect(xTickIndices(M60, 999)).toEqual([{ index: 59, label: "2026/11" }]);
  });

  it("渲染：窄版圖的刻度文字都是 YYYY/MM；完整版（面板）也是", () => {
    const long = Array.from({ length: 60 }, (_, i) => pt(`${monthsFrom("2021-12", 60)[i]}-28`, 0.05 + (i % 7) / 100));
    const { container, rerender } = render(<DispersionTrend series={long} compact mini size={{ width: 328, height: 64 }}
                                                           current={{ dispersion: 0.05, as_of: "2026-11-30" }} />);
    const mini = Array.from(container.querySelectorAll("text.dt-axis-label")).map((t) => t.textContent!)
      .filter((x) => /\d{4}/.test(x));
    expect(mini).toEqual(["2022/01", "2023/01", "2024/01", "2025/01", "2026/01"]);
    rerender(<DispersionTrend series={long} current={{ dispersion: 0.05, as_of: "2026-11-30" }} />);
    const panel = Array.from(container.querySelectorAll("text.dt-axis-label")).map((t) => t.textContent!)
      .filter((x) => /\d{4}/.test(x));
    expect(panel.length).toBeGreaterThanOrEqual(8);
    for (const l of panel) expect(l).toMatch(/^\d{4}\/\d{2}$/);
  });

  it("迷你圖：貼著底邊的 Y 刻度只畫格線、不寫標籤（不壓到下一列 YYYY/MM）；完整版照常寫", () => {
    // 數值很低（0.1%～2.5%）：下緣留白會跑到 0 以下、被截在 0，「0%」刻度剛好在繪圖區最底邊。
    const flat = Array.from({ length: 24 }, (_, i) => pt(`${monthsFrom("2024-12", 24)[i]}-28`, i === 3 ? 0.001 : 0.005 + (i % 5) / 200));
    const labels = (el: HTMLElement) => Array.from(el.querySelectorAll("text.dt-axis-label")).map((t) => t.textContent!)
      .filter((x) => x.endsWith("%"));
    const { container, rerender } = render(<DispersionTrend series={flat} compact mini size={{ width: 328, height: 64 }}
                                                           current={{ dispersion: 0.01, as_of: "2026-11-30" }} />);
    expect(labels(container)).not.toContain("0%");
    expect(labels(container).length).toBeGreaterThanOrEqual(1);
    expect(container.querySelectorAll(".dt-grid line").length).toBeGreaterThan(labels(container).length);   // 格線還在
    rerender(<DispersionTrend series={flat} current={{ dispersion: 0.01, as_of: "2026-11-30" }} />);
    expect(labels(container)).toContain("0%");
  });

  it("迷你走勢：沒有外框、圖例、說明、圖內浮框；高度 64（viewBox）；讀數交給 onReadout", () => {
    const seen: (unknown)[] = [];
    const { container } = render(<DispersionTrend series={SERIES} compact mini size={{ width: 328, height: 64 }}
                                                  current={{ dispersion: 0.04, as_of: "2026-07-15" }}
                                                  onReadout={(r) => seen.push(r)} />);
    expect(container.querySelector(".dispersion-trend")).toHaveClass("is-mini");
    expect(container.querySelector(".dt-mini, .dt-legend, p.caption")).toBeNull();
    const svg = container.querySelector("svg") as SVGSVGElement;
    expect(svg.getAttribute("viewBox")).toBe("0 0 328 64");
    svg.focus();
    fireEvent.keyDown(svg, { key: "ArrowLeft" });                           // 目前
    fireEvent.keyDown(svg, { key: "ArrowLeft" });                           // 2026/06
    expect(svg.querySelector(".dt-bubble")).toBeNull();
    expect(seen.at(-1)).toEqual({ label: "2026/06", value: "9.0%" });
    fireEvent.keyDown(svg, { key: "Escape" });
    expect(seen.at(-1)).toBeNull();
  });
});
