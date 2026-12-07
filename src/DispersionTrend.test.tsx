/**
 * V3.1-T16（#437，E4）：60 個月分歧率 Trend Chart。斷線不插值、有效月份數、兩條門檻線
 * （PR 線用後端換算好的值）、點擊／方向鍵看指定月份的值。
 */
import { fireEvent, render, screen, within } from "@testing-library/react";
import { describe, expect, it } from "vitest";

import type { ConsensusSeriesPoint } from "./api";
import DispersionTrend, { monthlyAxis, prLineText, TREND_HEIGHT } from "./DispersionTrend";
import { PAD_BOTTOM, PAD_TOP } from "./IvHistory";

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

describe("prLineText", () => {
  it("有線／全部通過／有效月份不足各有清楚說法", () => {
    expect(prLineText({ dispersion: 0.0815, inclusive: true, all_pass: false }, 80))
      .toBe("PR ≥ 80 門檻：分歧率 ≤ 8.2%");
    expect(prLineText({ dispersion: null, inclusive: true, all_pass: true }, 0))
      .toBe("PR ≥ 0：任何分歧率都通過，不畫線");
    expect(prLineText(null, 80)).toBe("有效月份不足，不畫 PR 門檻線");
  });
});

function renderChart(prThreshold: { dispersion: number | null; inclusive: boolean;
                                    all_pass: boolean } | null = {
  dispersion: 0.065, inclusive: false, all_pass: false }) {
  render(<DispersionTrend series={SERIES} current={{ dispersion: 0.04, as_of: "2026-07-15" }}
                          dispersionMaxPct={10} prThreshold={prThreshold} prMin={80} />);
  return screen.getByRole("img", { name: /60 個月分析師分歧率走勢/ });
}

describe("DispersionTrend 畫面", () => {
  it("斷點把折線切成兩段；有效月份數照實寫", () => {
    const svg = renderChart();
    expect(svg.querySelectorAll("polyline.dt-line")).toHaveLength(2);   // 1–2 月、5–6 月
    expect(screen.getByText("有效月份 4 / 6 個月；缺資料或不合格的月份留白、不連線。"))
      .toBeInTheDocument();
  });

  it("絕對門檻線與 PR 門檻線畫在各自的分歧率高度（PR 線是後端給的值）", () => {
    const svg = renderChart();
    const abs = svg.querySelector(".dt-threshold-abs line")!;
    const pr = svg.querySelector(".dt-threshold-pr line")!;
    const plotH = TREND_HEIGHT - PAD_TOP - PAD_BOTTOM;
    // y 軸：0%（下限夾在 0）～ 最大值 10% 加 10% 邊界 → 0…10.6%。
    const yOf = (v: number, lo: number, hi: number) => PAD_TOP + (1 - (v - lo) / (hi - lo)) * plotH;
    const lo = Math.max(0, 4 - 0.6);
    const hi = 10 + 0.6;
    expect(Number(abs.getAttribute("y1"))).toBeCloseTo(yOf(10, lo, hi), 6);
    expect(Number(pr.getAttribute("y1"))).toBeCloseTo(yOf(6.5, lo, hi), 6);
    const legend = screen.getByRole("list", { name: "走勢圖圖例" });
    expect(legend).toHaveTextContent("絕對門檻：分歧率 ≤ 10.0%");
    expect(legend).toHaveTextContent("PR ≥ 80 門檻：分歧率 < 6.5%");
    expect(legend).toHaveTextContent("目前 4.0%（2026-07-15）");
  });

  it("有效月份不足：不畫 PR 線並照實說明", () => {
    const svg = renderChart(null);
    expect(svg.querySelector(".dt-threshold-pr")).toBeNull();
    expect(screen.getByRole("list", { name: "走勢圖圖例" }))
      .toHaveTextContent("有效月份不足，不畫 PR 門檻線");
  });

  it("門檻設得很寬（遠超過資料）：不為了畫線壓扁走勢，門檻只寫在圖例", () => {
    render(<DispersionTrend series={SERIES} current={{ dispersion: 0.04, as_of: "2026-07-15" }}
                            dispersionMaxPct={100} prThreshold={null} prMin={80} />);
    const svg = screen.getByRole("img", { name: /60 個月分析師分歧率走勢/ });
    expect(svg.querySelector(".dt-threshold-abs")).toBeNull();
    expect(screen.getByRole("list", { name: "走勢圖圖例" }))
      .toHaveTextContent("絕對門檻：分歧率 ≤ 100.0%");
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
  });
});
