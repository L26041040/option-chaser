import { render, screen, within } from "@testing-library/react";
import userEvent from "@testing-library/user-event";
import { afterEach, describe, expect, it, vi } from "vitest";

import boardSample from "../contracts/opportunity_leaderboard_sample.json";
import detailSample from "../contracts/opportunity_leaderboard_detail_sample.json";
import type { LeaderboardBoard, LeaderboardDetail, LeaderboardEntry } from "./api";
import { Board, directionLine, expiryGapText, FAMILY_STATUS_TEXT } from "./Leaderboard";

const SPREAD = (boardSample as unknown as {
  picks: { boards: Record<string, LeaderboardBoard> } }).picks.boards["vertical-spread"];
const BASE: LeaderboardEntry = { ...SPREAD.entries[0], best: null, kept: 0 };

function renderBoard(entries: LeaderboardEntry[]) {
  render(<Board sectionLabel="系統推薦" family="vertical-spread" ranked
                board={{ entries, total: entries.length, offset: 0, limit: null }}
                actions={{ onSave: async () => "x" }} />);
  return screen.getByRole("region", { name: "系統推薦：Spread" });
}

afterEach(() => { vi.unstubAllGlobals(); });

describe("沒有最佳策略的獨立原因（V3.1-T3／#424；#428 加上計算逾時）", () => {
  const cases: [string, FamilyStatusCodeLike, string][] = [
    ["選擇權到期日不足", "expiry_insufficient", "可用的到期日都早於目標月份"],
    ["目標價成立仍無獲利策略", "no_profitable_strategy", "不大於 0"],
    ["方向不明確", "direction_unclear", "目標價等於現價"],
    ["沒有合格策略", "no_candidates", "沒有合格策略"],
    ["計算逾時", "timed_out", "不是沒有合格策略"],
  ];
  type FamilyStatusCodeLike = keyof typeof FAMILY_STATUS_TEXT;

  it.each(cases)("%s：列上有自己的標籤與一句話，彼此不重複", (label, code, phrase) => {
    const region = renderBoard([{ ...BASE, status: "done",
      family_status: { code, label, message: "m" } }]);
    const row = within(region).getByRole("listitem");
    expect(row.querySelector(".lb-chip")).toHaveTextContent(label);
    expect(row.querySelector(".lb-empty")).toHaveTextContent(phrase);
  });

  it("五種文案互不相同（含 #428 的計算逾時），也都不是舊的「無合格策略」混用", () => {
    const labels = Object.values(FAMILY_STATUS_TEXT).map((t) => t.label);
    expect(new Set(labels).size).toBe(5);
    const sentences = Object.values(FAMILY_STATUS_TEXT).map((t) => t.sentence);
    expect(new Set(sentences).size).toBe(5);
  });

  it("整檔股票都沒有合格策略（no_candidates）但有獨立原因時，用獨立原因，不說「無合格策略」", () => {
    const region = renderBoard([{ ...BASE, status: "no_candidates",
      family_status: { code: "expiry_insufficient", label: "選擇權到期日不足", message: "m" } }]);
    const row = within(region).getByRole("listitem");
    expect(row.querySelector(".lb-chip")).toHaveTextContent("選擇權到期日不足");
    expect(row).not.toHaveTextContent("無合格策略");
  });

  it("方向近期切換：只多一個標示，這一列照常顯示", () => {
    const entry: LeaderboardEntry = { ...SPREAD.entries[0],
      direction: { direction: "bullish", spot: 100, target_price: 130, target_move: 0.3,
                   flipped: true } };
    const region = renderBoard([entry]);
    const row = within(region).getByRole("listitem");
    expect(row).toHaveTextContent("方向近期切換");
    expect(row.querySelector(".lb-return")).toBeInTheDocument();          // 照常排名
  });
});

describe("展開：方向依據與沒有最佳策略的原因", () => {
  const detail = (over: Partial<LeaderboardDetail>) => ({
    ...(detailSample as unknown as LeaderboardDetail), ...over });

  function stub(d: LeaderboardDetail) {
    vi.stubGlobal("fetch", vi.fn(async (url: string) => {
      if (String(url).includes("/api/opportunity/leaderboard/")) {
        return { ok: true, status: 200, headers: new Headers(), json: async () => d } as Response;
      }
      return { ok: false, status: 404, headers: new Headers(), json: async () => ({}) } as Response;
    }));
  }

  it("顯示所用現價、平均目標價、方向、目標漲跌幅；方向切換時說明", async () => {
    stub(detail({ direction: { direction: "bearish", spot: 130.04, target_price: 130,
                                target_move: -0.0003, flipped: true } }));
    const region = renderBoard([SPREAD.entries[0]]);
    await userEvent.click(within(region).getByRole("button", { name: /展開 AAA/ }));
    const line = await within(region).findByLabelText("方向依據");
    expect(line).toHaveTextContent("現價 $130.04");
    expect(line).toHaveTextContent("平均目標價 $130.00（-0.03%）");
    expect(line).toHaveTextContent("看跌（Put 方向）");
    expect(line).toHaveTextContent("方向近期切換");
  });

  it("沒有候選時講獨立原因，不用籠統的一句", async () => {
    stub(detail({ rows: [], shown: 0, kept: 0,
      family_status: { code: "no_profitable_strategy", label: "目標價成立仍無獲利策略",
                       message: "到期日 2027-09-17 的最佳策略報酬率 -98.5%" } }));
    const region = renderBoard([BASE]);
    await userEvent.click(within(region).getByRole("button", { name: /展開 AAA/ }));
    expect(await within(region).findByText(/目標價成立仍無獲利策略：到期日 2027-09-17/))
      .toBeInTheDocument();
  });
});

describe("directionLine", () => {
  it("目標漲跌幅 0.03% 照常顯示方向，沒有任何門檻", () => {
    expect(directionLine({ direction: "bullish", spot: 119.964, target_price: 120,
                           target_move: 0.0003, flipped: false }))
      .toBe("現價 $119.96 → 平均目標價 $120.00（+0.03%）· 看漲（Call 方向）");
  });

  it("目標價＝現價：方向不明確", () => {
    expect(directionLine({ direction: "flat", spot: 100, target_price: 100, target_move: 0,
                           flipped: false })).toContain("不明確（目標價＝現價）");
  });
});

describe("計算逾時絕不顯示成沒有合格策略（V3.1-T9／#428）", () => {
  it("逾時的列：標籤是「計算逾時」，沒有「沒有合格策略」，也不算有效完成", () => {
    const region = renderBoard([{ ...BASE, status: "no_candidates", result_state: "timed_out",
      valid_completion: false,
      family_status: { code: "timed_out", label: "計算逾時", message: "m" } }]);
    const row = within(region).getByRole("listitem");
    expect(row.querySelector(".lb-chip")).toHaveTextContent("計算逾時");
    expect(row.querySelector(".lb-empty")).toHaveTextContent("計算逾時");
    expect(row).not.toHaveTextContent("沒有合格策略：");
    expect(row.querySelector(".lb-chip-timed_out")).not.toBeNull();
  });
});


describe("V3.1-T11（#432）：實際到期日與 12 個月錨點的距離", () => {
  it("顯示後端算好的天數，舊結果沒有就不顯示", () => {
    expect(expiryGapText({ gap_days: -28 })).toBe("（比 12 個月錨點早 28 天）");
    expect(expiryGapText({ gap_days: 35 })).toBe("（比 12 個月錨點晚 35 天）");
    expect(expiryGapText({ gap_days: 0 })).toBe("（正好在 12 個月錨點）");
    expect(expiryGapText({})).toBe("");
    expect(expiryGapText({ gap_days: null })).toBe("");
  });

  it("排行榜列上的到期日帶著距離（契約樣本）", () => {
    const board = boardSample as unknown as { picks: { boards: Record<string, LeaderboardBoard> } };
    const first = Object.values(board.picks.boards)
      .flatMap((b) => b.entries).find((e) => e.best);
    expect(first?.best?.gap_days).toBe(0);
    expect(first?.best?.anchor).toBe("2027-09-17");
  });
});

describe("共識尚未發布（V3.1 收尾）", () => {
  it("有分析師資料但沒有已發布版本：標「尚未發布」，不顯示共識數字也不冒充已發布", () => {
    const consensus = { ...BASE.consensus!, mean: null, dispersion: null, percentile: null,
      n_analysts: 0, snapshot_id: null, status: "no_data", unpublished_as_of: "2026-12-01" };
    const region = renderBoard([{ ...BASE, consensus: consensus as unknown as LeaderboardEntry["consensus"] }]);
    const line = within(region).getByLabelText("共識指標");
    expect(line).toHaveTextContent("分析師資料（2026-12-01）尚未發布");
    expect(line).toHaveTextContent("完成下一次「刷新全部」後才會出現");
    expect(line).not.toHaveTextContent("分歧率");
    expect(line).not.toHaveTextContent("家券商");
  });

  it("已發布的共識照舊顯示分歧率、集中度與券商數", () => {
    const region = renderBoard([BASE]);
    const line = within(region).getByLabelText("共識指標");
    expect(line).toHaveTextContent("分歧率");
    expect(line).not.toHaveTextContent("尚未發布");
  });
});
