/** FINAL-C3（#466）：桌面 Trend Chart 面板——預設五年、1／3／5 年切換、最高／最低／平均隨區間、PR 固定。 */
import { render, screen, within } from "@testing-library/react";
import userEvent from "@testing-library/user-event";
import { describe, expect, it } from "vitest";

import type { ConsensusSeriesPoint } from "./api";
import TrendPanel from "./TrendPanel";

// 60 個月（2021-12 … 2026-11）：分歧率 10%～20% 緩慢下降，其中 2024-02 缺月。
const MONTHS: string[] = [];
for (let i = 0; i < 60; i += 1) {
  const idx = 2021 * 12 + 11 + i;
  MONTHS.push(`${Math.floor(idx / 12)}-${String((idx % 12) + 1).padStart(2, "0")}`);
}
const SERIES: ConsensusSeriesPoint[] = MONTHS.map((m, i) => {
  const gap = m === "2024-02";
  const d = 0.2 - (0.1 * i) / 59;                          // 20% → 10%
  return { on: `${m}-28`, n_analysts: 20, mean: 100, stdev: gap ? null : d * 100,
           dispersion: gap ? null : d, qualified: !gap, reason: gap ? "insufficient_analysts" : null };
}).filter((p) => p.on.slice(0, 7) !== "2024-02");        // 該月整個沒有取樣點

const ITEM = { dispersion: 0.112, as_of: "2026-12-14", percentile: 0.16, status: "ok" as const, n_analysts: 28 };

describe("TrendPanel", () => {
  it("預設五年；區間按鈕有 aria-pressed、至少 44 px 高（以 CSS 類別保證，這裡驗互動）", async () => {
    render(<TrendPanel series={SERIES} item={ITEM} />);
    const group = screen.getByRole("group", { name: "圖表區間" });
    expect(within(group).getByRole("button", { name: "5 年" })).toHaveAttribute("aria-pressed", "true");
    expect(within(group).getByRole("button", { name: "1 年" })).toHaveAttribute("aria-pressed", "false");
    expect(screen.getByText(/近 5 年的歷史/)).toBeInTheDocument();
  });

  it("切到 1 年：最高／最低／平均只看最近 12 個月；有效月份數隨之改變", async () => {
    render(<TrendPanel series={SERIES} item={ITEM} />);
    const stats = () => screen.getByLabelText(/的歷史$/);
    expect(within(stats()).getByText("有效 59 / 60")).toBeInTheDocument();     // 5 年：缺 2024-02
    await userEvent.click(screen.getByRole("button", { name: "1 年" }));
    expect(screen.getByRole("button", { name: "1 年" })).toHaveAttribute("aria-pressed", "true");
    expect(screen.getByText(/近 1 年的歷史/)).toBeInTheDocument();
    expect(within(stats()).getByText("有效 12 / 12")).toBeInTheDocument();
    // 最近 12 個月的最高（約 10.9%）遠低於 5 年最高（20.0%）。
    expect(within(stats()).getByText("最高").nextElementSibling!.textContent).toMatch(/^1[01]\.\d%$/);
    await userEvent.click(screen.getByRole("button", { name: "5 年" }));
    expect(within(stats()).getByText("最高").nextElementSibling!.textContent).toBe("20.0%");
  });

  it("PR 固定：切換區間不改變 PR 與它的說明，也不在前端重算", async () => {
    render(<TrendPanel series={SERIES} item={ITEM} />);
    const pr = () => screen.getByText("歷史共識排名（PR）").parentElement!.textContent;
    const before = pr();
    expect(before).toContain("PR84");
    expect(before).toContain("目前共識比自身歷史約84%的有效月份更集中（約位於自身有效歷史月份的前 16%）");
    expect(before).toContain("不隨圖表區間改變");
    for (const name of ["1 年", "3 年", "5 年"]) {
      await userEvent.click(screen.getByRole("button", { name }));
      expect(pr()).toBe(before);
    }
  });

  it("缺月不插值（圖上折線在缺月處斷成兩段）；圖上沒有任何門檻線", () => {
    render(<TrendPanel series={SERIES} item={ITEM} />);
    const svg = screen.getByRole("img", { name: /60 個月分析師分歧率走勢/ });
    expect(svg.querySelectorAll("polyline.dt-line")).toHaveLength(2);
    expect(svg.querySelector(".dt-threshold")).toBeNull();
    expect(document.body.textContent).not.toContain("門檻");
  });

  it("資料不足（沒有百分位）：PR 照實說不足，不編數字", () => {
    render(<TrendPanel series={SERIES} item={{ ...ITEM, percentile: null, status: "insufficient_history" as const }} />);
    expect(screen.getByText("有效月份不足，無法和自身歷史比較。")).toBeInTheDocument();
  });
});
