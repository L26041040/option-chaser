/**
 * 排行榜列與展開明細（V3.1-T3／#424／#428／#432；V3.2 #444；V3.3 #449 依 Owner 裁決精簡）。釘住：
 * - 一列＝一檔股票：條件收益率為列首大數字；現價→目標、分歧／PR／家數、策略與履約價、實際到期日與錨點距離、
 *   每口成本；**沒有最大損失**；V3.3：列上直接有 60 個月 Trend Chart（精簡版）、加入關注、存成劇本——
 *   操作在列上但不在展開按鈕裡面，在圖上或操作按鈕上點擊都不會展開這一列；
 * - 單檔狀態（V3.2 #443）：只有「策略與已發布共識同版本」的列有名次，策略為上一版／尚未分析的列
 *   照常顯示、不給名次，狀態行寫明原因；
 * - 第一層展開（V3.3）：以個別券商資料為主；其他合格策略、資料品質與詳細時間預設收合、整條可點；
 *   **機會頁不再有各腿 Bid／Ask 驗算表、五步收益率算式、重複的最佳策略區塊**（後端契約保留）；
 * - 展開狀態不因排行榜重讀／重排而被收掉；版本識別變了才重讀明細。
 */
import { render, screen, waitFor, within } from "@testing-library/react";
import userEvent from "@testing-library/user-event";
import { afterEach, describe, expect, it, vi } from "vitest";

import boardSample from "../contracts/opportunity_leaderboard_sample.json";
import detailSample from "../contracts/opportunity_leaderboard_detail_sample.json";
import type {
  LeaderboardBoard, LeaderboardDetail, LeaderboardEntry, OpportunityRow, RowTrend,
} from "./api";
import {
  Board, directionLine, expiryGapText, FAMILY_STATUS_TEXT, rowNotes,
} from "./Leaderboard";

const SPREAD = (boardSample as unknown as {
  picks: { boards: Record<string, LeaderboardBoard> } }).picks.boards["vertical-spread"];
const FULL: LeaderboardEntry = SPREAD.entries[0];
const BASE: LeaderboardEntry = { ...FULL, best: null, kept: 0 };
const DETAIL = detailSample as unknown as LeaderboardDetail;

type Props = Partial<Parameters<typeof Board>[0]>;
function board(entries: LeaderboardEntry[], props: Props = {}) {
  return (
    <Board sectionLabel="系統推薦" family="vertical-spread" ranked
           board={{ entries, total: entries.length, offset: 0, limit: null }}
           actions={{ onSave: async () => "x" }} {...props} />
  );
}
function renderBoard(entries: LeaderboardEntry[], props: Props = {}) {
  const view = render(board(entries, props));
  return { ...view, region: screen.getByRole("region", { name: "系統推薦：Spread" }) };
}

const detailCalls: string[] = [];
function stub(d: LeaderboardDetail) {
  detailCalls.length = 0;
  vi.stubGlobal("fetch", vi.fn(async (url: string) => {
    if (String(url).includes("/api/opportunity/leaderboard/")) {
      detailCalls.push(String(url));
      return { ok: true, status: 200, headers: new Headers(), json: async () => d } as Response;
    }
    return { ok: false, status: 404, headers: new Headers(), json: async () => ({}) } as Response;
  }));
}
const withDetail = (over: Partial<LeaderboardDetail>): LeaderboardDetail => ({ ...DETAIL, ...over });

afterEach(() => { vi.unstubAllGlobals(); });

describe("一列：三個問題、條件收益率為列首大數字", () => {
  it("列上有 現價→目標價（漲跌幅）、分歧率／PR／家數、策略與履約價、到期日與錨點距離、每口成本", () => {
    const { region } = renderBoard([FULL]);
    const row = within(region).getByRole("listitem");
    expect(row.querySelector(".lb-c-return")).toHaveTextContent("%");
    expect(row.querySelector(".lb-c-spot")).toHaveTextContent("$100.00");
    expect(row.querySelector(".lb-c-price .lb-c-target")).toHaveTextContent("$120.00");
    expect(row.querySelector(".lb-c-upside")).toHaveTextContent("+20.0%");
    expect(row.querySelector(".lb-c-cons .lb-c-disp")).toHaveTextContent("分歧 9.0%");
    expect(row.querySelector(".lb-c-cons .lb-c-pr")).toHaveTextContent(/^PR /);
    expect(row.querySelector(".lb-c-cons .lb-c-n")).toHaveTextContent("7 家");
    expect(row.querySelector(".lb-c-strat")).toHaveTextContent("Bull Call Spread");
    expect(row.querySelector(".lb-c-expiry")).toHaveTextContent("2027-09-17");
    expect(row.querySelector(".lb-c-expiry")).toHaveTextContent("錨點 ±0 天");
    expect(row.querySelector(".lb-c-cost")).toHaveTextContent(/每口 \$/);
  });

  it("沒有最大損失；列上有加入關注與存成劇本，展開按鈕只有一顆、操作不在它裡面", () => {
    const { region } = renderBoard([FULL], { actions: { onSave: async () => "x", onToggleWatch: () => {},
                                                         watched: () => false } });
    const row = within(region).getByRole("listitem");
    expect(row).not.toHaveTextContent("最大損失");
    const toggle = within(row).getByRole("button", { name: /展開 AAA/ });
    expect(toggle).toHaveAttribute("aria-expanded", "false");
    expect(toggle.querySelector("button")).toBeNull();                       // 沒有「按鈕裡面再放按鈕」
    for (const name of [/存成劇本/, /加入我的關注/]) {
      const b = within(row).getByRole("button", { name });
      expect(toggle.contains(b)).toBe(false);                                // 操作不在展開按鈕裡面
      expect(b.closest(".lb-c-actions")).not.toBeNull();
    }
  });

  it("按「存成劇本」或「加入關注」不會展開這一列；只有展開按鈕會", async () => {
    const onSave = vi.fn(async (_row: OpportunityRow, _version?: unknown) => "sc-1");
    const onToggleWatch = vi.fn();
    const { region } = renderBoard([FULL], { actions: { onSave, onToggleWatch, watched: () => false } });
    const row = within(region).getByRole("listitem");
    await userEvent.click(within(row).getByRole("button", { name: /加入我的關注/ }));
    expect(onToggleWatch).toHaveBeenCalledWith("AAA");
    await userEvent.click(within(row).getByRole("button", { name: /存成劇本/ }));
    await waitFor(() => expect(onSave).toHaveBeenCalledTimes(1));
    expect(onSave.mock.calls[0][0]).toMatchObject({ symbol: "AAA", candidate_key: FULL.best!.candidate_key });
    // 送出使用者在列上看到的那一份結果的版本識別（#448）
    expect(onSave.mock.calls[0][1]).toEqual({ computed_at: FULL.computed_at,
                                              consensus_snapshot_id: FULL.strategy_snapshot_id });
    expect(row).not.toHaveClass("is-open");
    expect(within(row).getByRole("button", { name: /展開 AAA/ })).toHaveAttribute("aria-expanded", "false");
    await userEvent.click(within(row).getByRole("button", { name: /展開 AAA/ }));
    expect(row).toHaveClass("is-open");
  });

  it("沒有最佳策略的列沒有存成劇本（沒有東西可存）", () => {
    const { region } = renderBoard([BASE], { actions: { onSave: async () => "x" } });
    expect(within(within(region).getByRole("listitem")).queryByRole("button", { name: /存成劇本/ })).toBeNull();
  });

  it("名次只給「參與排名」的列，連續編號；其他列顯示 –", () => {
    const stale: LeaderboardEntry = { ...FULL, symbol: "OLD", state: "stale_strategy", rank_eligible: false };
    const { region } = renderBoard([FULL, stale, { ...FULL, symbol: "BBB" }]);
    const rows = within(region).getAllByRole("listitem");
    expect(rows.map((r) => r.querySelector(".lb-c-rank")?.textContent)).toEqual(["1", "–", "2"]);
    expect(rows[1].querySelector(".lb-c-return")).not.toHaveClass("is-ranked");
    expect(rows[0].querySelector(".lb-c-return")).toHaveClass("is-ranked");
  });

  it("分頁：offset 之後的名次接續編號，並顯示還有幾檔", () => {
    render(board([FULL], { board: { entries: [FULL], total: 5, offset: 3, limit: 1 }, onMore: () => {} }));
    const region = screen.getByRole("region", { name: "系統推薦：Spread" });
    expect(within(region).getByRole("listitem").querySelector(".lb-c-rank")).toHaveTextContent("4");
    expect(within(region).getByRole("button", { name: "顯示更多（還有 1 檔）" })).toBeInTheDocument();
  });
});

describe("單檔狀態（V3.2 #443）：照常顯示、狀態行寫明原因", () => {
  it("策略為上一版：顯示原計算目標價、待重新分析；不給名次、不進排名", () => {
    const entry: LeaderboardEntry = { ...FULL, state: "stale_strategy", rank_eligible: false,
      strategy_target_price: 118 };
    const { region } = renderBoard([entry]);
    const row = within(region).getByRole("listitem");
    expect(row).toHaveTextContent("策略依舊共識計算（原計算目標價 $118.00）· 待重新分析");
    expect(row.querySelector(".lb-c-rank")).toHaveTextContent("–");
    expect(row.querySelector(".lb-c-strat")).toHaveTextContent("Bull Call Spread");   // 仍照實顯示舊策略
    expect(row).toHaveAttribute("data-state", "stale_strategy");
  });

  it("原計算目標價沒保存：照實說未記錄，不拿目前共識補上", () => {
    const entry: LeaderboardEntry = { ...FULL, state: "stale_strategy", rank_eligible: false,
      strategy_target_price: null };
    expect(rowNotes(entry).map((n) => n.text))
      .toContain("策略依舊共識計算（原計算目標價未記錄）· 待重新分析");
  });

  it("共識已更新、還沒有策略：「共識已更新 · 待重新分析」", () => {
    const entry: LeaderboardEntry = { ...BASE, state: "stale_strategy", rank_eligible: false };
    expect(rowNotes(entry).map((n) => n.text)).toContain("共識已更新 · 待重新分析");
  });

  it("尚未分析：照常列出，說明選擇權分析完成後才有策略", () => {
    const entry: LeaderboardEntry = { ...BASE, status: "queued", state: "not_analyzed",
      rank_eligible: false };
    const { region } = renderBoard([entry]);
    const row = within(region).getByRole("listitem");
    expect(row).toHaveTextContent("尚未分析：選擇權分析完成後直接顯示在這裡");
    expect(row.querySelector(".lb-c-return")).toHaveTextContent("—");
  });

  it("更新失敗：保留上一份有效結果（仍可排名時照常排名）並寫明", () => {
    const entry: LeaderboardEntry = { ...FULL, state: "update_failed", rank_eligible: true,
      computed_at: "2026-09-28T01:05:00Z" };
    const { region } = renderBoard([entry]);
    const row = within(region).getByRole("listitem");
    expect(row).toHaveTextContent(/更新失敗 · 保留 .+ 的有效結果/);
    expect(row.querySelector(".lb-c-rank")).toHaveTextContent("1");
  });

  it("目標漲跌幅算不出來（股價過舊）：欄位只放「—」，原因寫在狀態行，不把一句話塞進窄欄位", () => {
    const consensus = { ...FULL.consensus!, target_upside_pct: null, target_upside_reason: "price_stale" };
    const { region } = renderBoard([{ ...FULL, consensus: consensus as unknown as LeaderboardEntry["consensus"] }]);
    const row = within(region).getByRole("listitem");
    expect(row.querySelector(".lb-c-upside")).toHaveTextContent(/^—$/);
    expect(row.querySelector(".lb-c-upside")).toHaveAttribute("title", expect.stringContaining("股價過舊"));
    expect(row.querySelector(".lb-note")).toHaveTextContent("目標漲跌幅：股價過舊（超過 3 個交易日）");
  });

  it("共識尚未發布：標「尚未發布」，不顯示共識數字也不冒充已發布", () => {
    const consensus = { ...BASE.consensus!, mean: null, dispersion: null, percentile: null,
      n_analysts: 0, snapshot_id: null, status: "no_data", unpublished_as_of: "2026-12-01" };
    const { region } = renderBoard([{ ...BASE, state: "no_consensus", rank_eligible: false,
      consensus: consensus as unknown as LeaderboardEntry["consensus"] }]);
    const row = within(region).getByRole("listitem");
    expect(row).toHaveTextContent("分析師資料（2026-12-01）尚未發布");
    expect(row).toHaveTextContent("完成下一次「刷新全部」後才會出現");
    expect(row.querySelector(".lb-c-cons .lb-c-disp")).toHaveTextContent("—");
    expect(row.querySelector(".lb-c-cons .lb-c-n")).toHaveTextContent("—");
    expect(row.querySelector(".lb-c-target")).toHaveTextContent("—");
  });

  it("方向近期切換：只多一個標示，這一列照常排名顯示", () => {
    const entry: LeaderboardEntry = { ...FULL,
      direction: { direction: "bullish", spot: 100, target_price: 130, target_move: 0.3,
                   flipped: true } };
    const { region } = renderBoard([entry]);
    const row = within(region).getByRole("listitem");
    expect(row).toHaveTextContent("方向近期切換");
    expect(row.querySelector(".lb-c-rank")).toHaveTextContent("1");
  });

  it("也在另一區：我的關注／系統推薦互相提示", () => {
    const watched: LeaderboardEntry = { ...FULL,
      other_section: { watched: true, picks_rank: {} } as LeaderboardEntry["other_section"] };
    expect(rowNotes(watched).map((n) => n.text)).toContain("也在我的關注");
    const pick: LeaderboardEntry = { ...FULL,
      other_section: { watched: false, picks_rank: { "vertical-spread": 3 } } as LeaderboardEntry["other_section"] };
    expect(rowNotes(pick).map((n) => n.text)).toContain("也在系統推薦 第 3 名");
  });
});

describe("沒有最佳策略的獨立原因（V3.1-T3／#424；#428 加上計算逾時）", () => {
  const cases: [string, keyof typeof FAMILY_STATUS_TEXT, string][] = [
    ["選擇權到期日不足", "expiry_insufficient", "可用的到期日都早於目標月份"],
    ["目標價成立仍無獲利策略", "no_profitable_strategy", "不大於 0"],
    ["方向不明確", "direction_unclear", "目標價等於現價"],
    ["沒有合格策略", "no_candidates", "沒有合格策略"],
    ["計算逾時", "timed_out", "不是沒有合格策略"],
  ];

  it.each(cases)("%s：狀態行有自己的一句話，彼此不重複", (label, code, phrase) => {
    const { region } = renderBoard([{ ...BASE, status: "done",
      family_status: { code, label, message: "m" } }]);
    const row = within(region).getByRole("listitem");
    expect(row.querySelector(".lb-note")).toHaveTextContent(phrase);
    expect(row.querySelector(".lb-c-return")).toHaveTextContent("—");
  });

  it("五種文案互不相同（含 #428 的計算逾時）", () => {
    const labels = Object.values(FAMILY_STATUS_TEXT).map((t) => t.label);
    expect(new Set(labels).size).toBe(5);
    const sentences = Object.values(FAMILY_STATUS_TEXT).map((t) => t.sentence);
    expect(new Set(sentences).size).toBe(5);
  });

  it("整檔股票都沒有合格策略（no_candidates）但有獨立原因時，用獨立原因，不說「沒有合格策略」", () => {
    const { region } = renderBoard([{ ...BASE, status: "no_candidates",
      family_status: { code: "expiry_insufficient", label: "選擇權到期日不足", message: "m" } }]);
    const row = within(region).getByRole("listitem");
    expect(row.querySelector(".lb-note")).toHaveTextContent("選擇權到期日不足");
    expect(row).not.toHaveTextContent("沒有合格策略");
  });

  it("計算逾時絕不顯示成沒有合格策略（V3.1-T9／#428），也不算有效完成", () => {
    const { region } = renderBoard([{ ...BASE, status: "no_candidates", result_state: "timed_out",
      valid_completion: false, rank_eligible: false,
      family_status: { code: "timed_out", label: "計算逾時", message: "m" } }]);
    const row = within(region).getByRole("listitem");
    expect(row.querySelector(".lb-note")).toHaveTextContent("計算逾時");
    expect(row.querySelector(".lb-note")).not.toHaveTextContent("沒有合格策略：");
    expect(row.querySelector(".lb-c-rank")).toHaveTextContent("–");
  });

  it("部分完成：已算完的部分只供查看，標明不排名", () => {
    const partial = FULL.best!;
    const { region } = renderBoard([{ ...BASE, status: "partial", error: "Spread 計算逾時",
      partial_best: partial, rank_eligible: false }]);
    const row = within(region).getByRole("listitem");
    expect(row.querySelector(".lb-note")).toHaveTextContent("部分完成：Spread 計算逾時");
    expect(row.querySelector(".lb-note")).toHaveTextContent("不排名");
  });
});

const TREND: RowTrend = {
  snapshot_id: FULL.published_snapshot_id!, as_of: "2026-09-28",
  current: { dispersion: 0.09, as_of: "2026-09-28" },
  series: [{ on: "2026-05-29", dispersion: 0.12, qualified: true },
           { on: "2026-06-30", dispersion: null, qualified: false },
           { on: "2026-07-31", dispersion: 0.1, qualified: true },
           { on: "2026-08-31", dispersion: 0.11, qualified: true }],
  pr_threshold: { dispersion: 0.1, inclusive: false, all_pass: false }, valid_months: 3,
};
const THRESHOLDS = { percentile_max: 20, dispersion_max: 10 };

describe("列上的 60 個月 Trend Chart（V3.3-C1／C2，精簡版）", () => {
  const withTrend = (trends: Record<string, RowTrend> = { AAA: TREND }) =>
    renderBoard([FULL], { trends, thresholds: THRESHOLDS });

  it("不展開就直接看到走勢圖：折線、目前點、絕對門檻線、PR 門檻線、小型圖例；沒有大段說明文字", () => {
    const { region } = withTrend();
    const cell = within(region).getByRole("listitem").querySelector(".lb-c-trend") as HTMLElement;
    const svg = cell.querySelector("svg.dispersion-trend-chart") as SVGElement;
    expect(svg).not.toBeNull();
    expect(svg.querySelector(".dt-line")).not.toBeNull();                    // 歷史分歧率曲線
    expect(svg.querySelector(".dt-current")).not.toBeNull();                 // 目前分歧率
    expect(svg.querySelector(".dt-threshold-abs")).not.toBeNull();           // 絕對分歧率門檻線
    expect(svg.querySelector(".dt-threshold-pr")).not.toBeNull();            // PR 對應門檻線
    const legend = cell.querySelector(".dt-mini") as HTMLElement;            // 小型圖例
    expect(legend).toHaveTextContent("分歧率");
    expect(legend).toHaveTextContent("目前 9.0%");
    expect(legend).toHaveTextContent("門檻 ≤ 10.0%");
    expect(legend).toHaveTextContent("PR ≥ 80");
    expect(cell.querySelector(".dt-legend")).toBeNull();                     // 沒有展開版的圖例清單
    expect(cell.querySelector("p.caption")).toBeNull();                      // 沒有圖表周圍的說明段落
    expect(cell.textContent!.length).toBeLessThan(120);
  });

  it("缺月斷線：不合格或缺資料的月份不連線、不插值（與展開版同一套數學）", () => {
    const { region } = withTrend();
    const svg = within(region).getByRole("listitem").querySelector("svg.dispersion-trend-chart")!;
    // 5/29、(6/30 缺)、7/31、8/31：5/29 是單點、7/31–8/31 連成一段 → 一條折線＋一個單點
    const lines = Array.from(svg.querySelectorAll("polyline.dt-line"))
      .map((l) => (l.getAttribute("points") ?? "").trim().split(/\s+/).length);
    expect(lines.sort()).toEqual([1, 2]);                                   // 一段連續（7/31–8/31）＋一個孤立月份（5/29）
    expect(svg.querySelectorAll("circle.dt-single")).toHaveLength(1);       // 孤立月份畫成一個點
  });

  it("互動讀數：在圖上點擊／滑動只顯示讀數，不展開這一列", async () => {
    const { region } = withTrend();
    const row = within(region).getByRole("listitem");
    const svg = row.querySelector("svg.dispersion-trend-chart") as SVGSVGElement;
    svg.getBoundingClientRect = () => ({ left: 0, top: 0, width: 320, height: 112, right: 320,
                                         bottom: 112, x: 0, y: 0, toJSON: () => ({}) }) as DOMRect;
    await userEvent.click(svg);
    expect(row).not.toHaveClass("is-open");
    expect(within(row).getByRole("button", { name: /展開 AAA/ })).toHaveAttribute("aria-expanded", "false");
  });

  it("版本不同（圖是舊版）：不拿舊圖配新數字，寫「走勢圖更新中」", () => {
    const { region } = withTrend({ AAA: { ...TREND, snapshot_id: "older-version" } });
    const cell = within(region).getByRole("listitem").querySelector(".lb-c-trend") as HTMLElement;
    expect(cell.querySelector("svg")).toBeNull();
    expect(cell).toHaveTextContent("走勢圖更新中");
  });

  it("這一列沒有走勢圖資料（明細尚未產生）：寫「走勢圖尚未產生」，欄位照留（不位移）", () => {
    const { region } = withTrend({});
    const cell = within(region).getByRole("listitem").querySelector(".lb-c-trend") as HTMLElement;
    expect(cell).toHaveTextContent("走勢圖尚未產生");
  });

  it("共識尚未發布：不畫圖、寫「尚未發布共識」", () => {
    const consensus = { ...BASE.consensus!, snapshot_id: null, status: "no_data", unpublished_as_of: "2026-12-01" };
    const { region } = renderBoard([{ ...BASE, published_snapshot_id: null,
      consensus: consensus as unknown as LeaderboardEntry["consensus"] }],
      { trends: { AAA: TREND }, thresholds: THRESHOLDS });
    expect(within(region).getByRole("listitem").querySelector(".lb-c-trend")).toHaveTextContent("尚未發布共識");
  });
});

describe("第一層展開（V3.3-C3／C4／C5）：以券商資料為主；其他策略、資料品質整條可點、預設收合", () => {
  async function openRow(entries: LeaderboardEntry[] = [FULL]) {
    const view = renderBoard(entries);
    await userEvent.click(within(view.region).getByRole("button", { name: /展開 AAA/ }));
    const body = await within(view.region).findByRole("region", { name: "AAA 展開明細" });
    return { ...view, body };
  }

  it("整列可點展開；順序：券商資料 → 其他合格策略 → 資料品質與詳細時間（沒有共識趨勢區、沒有最佳策略驗算區）", async () => {
    stub(DETAIL);
    const { body } = await openRow();
    const blocks = Array.from(body.querySelectorAll("section.lb-sec, button.lb-fold-head"))
      .map((e) => e.getAttribute("aria-label") ?? e.querySelector(".lb-fold-label")?.textContent);
    expect(blocks).toEqual(["個別券商目標價", "其他合格策略", "資料品質與詳細時間"]);
    expect(within(body).queryByRole("region", { name: "共識趨勢" })).toBeNull();
    expect(within(body).queryByRole("region", { name: "最佳策略與收益率驗算" })).toBeNull();
  });

  it("C4：機會頁沒有各腿 Bid／Ask 驗算表、五步收益率算式、重複的最佳策略資訊、大段計算原理", async () => {
    stub(DETAIL);
    const { body } = await openRow();
    expect(within(body).queryByRole("table", { name: "各腿報價" })).toBeNull();
    expect(within(body).queryByRole("list", { name: "收益率驗算步驟" })).toBeNull();
    expect(body).not.toHaveTextContent("買進採 Ask、賣出採 Bid");
    expect(body).not.toHaveTextContent("每口投入成本");
    expect(body).not.toHaveTextContent("損益兩平價");
    expect(body.querySelector(".lb-best-head, .lb-steps, .lb-legs")).toBeNull();
    // 後端資料契約保留：驗算物件仍在明細 API 的資料裡
    expect(DETAIL.rows[0].verify!.legs.length).toBeGreaterThanOrEqual(2);
    expect(DETAIL.rows[0].verify!.cost_per_contract).toBeGreaterThan(0);
  });

  it("券商資料：完整個別券商表（券商／前次／最新／發布日期）、最低／平均／最高、近 90 天更新、Yahoo 對照", async () => {
    stub(DETAIL);
    const { body } = await openRow();
    const firms = within(body).getByRole("table", { name: "個別券商目標價明細" });
    const rows = within(firms).getAllByRole("row");
    expect(rows).toHaveLength(1 + DETAIL.consensus_detail!.effective.length);          // 表頭 + 每家（全部列出）
    expect(within(rows[0]).getAllByRole("columnheader").map((h) => h.textContent))
      .toEqual(["券商", "前次", "最新", "發布日期"]);
    const range = within(body).getByLabelText("目標價範圍");
    expect(range).toHaveTextContent("最低");
    expect(range).toHaveTextContent("$105.00");
    expect(range).toHaveTextContent("$135.00");
    expect(within(body).getByLabelText("個別券商目標價")).toHaveTextContent("近 90 天更新 7 家（100%）");
  });

  it("發布超過 90 天的券商列：標示「N 天前」、弱化顯示；90 天以內不標；有效券商數與統計數字不變", async () => {
    const eff = DETAIL.consensus_detail!.effective;
    const asOf = DETAIL.consensus_detail!.item!.as_of;                   // 2026-09-28
    const stale = eff.map((e, i) => i === 0 ? { ...e, published_on: "2026-06-01" }          // 119 天前
                          : i === 1 ? { ...e, published_on: "2026-06-30" }                  // 90 天前（剛好，不算超過）
                          : e);
    stub(withDetail({ consensus_detail: { ...DETAIL.consensus_detail!, effective: stale } as LeaderboardDetail["consensus_detail"] }));
    const { body } = await openRow();
    const rows = within(within(body).getByRole("table", { name: "個別券商目標價明細" })).getAllByRole("row").slice(1);
    expect(rows[0]).toHaveAttribute("data-old", "true");
    expect(rows[0]).toHaveTextContent("119 天前");
    expect(rows[1]).not.toHaveAttribute("data-old");
    expect(rows[1]).not.toHaveTextContent("天前");
    expect(rows.filter((r) => r.getAttribute("data-old") === "true")).toHaveLength(1);
    expect(rows).toHaveLength(eff.length);                                // 仍然全部列出（不改有效資格）
    expect(asOf).toBe("2026-09-28");
  });

  it("券商資料：Yahoo 自家共識只多一行對照（平均、人數、差額）；沒有對照資料就不顯示這一行", async () => {
    const withCheck = withDetail({ consensus_detail: { ...DETAIL.consensus_detail!,
      cross_check: { yahoo_mean: 118, yahoo_n: 6, diff: 2 } } as LeaderboardDetail["consensus_detail"] });
    stub(withCheck);
    const first = await openRow();
    const line = first.body.querySelector(".lb-yahoo") as HTMLElement;
    expect(line).toHaveTextContent("Yahoo 自家共識");
    expect(line).toHaveTextContent("$118.00 · 6 位 · 差 +$2.00");
    first.unmount();
    stub(DETAIL);                                                       // 樣本沒有對照資料
    const second = await openRow();
    expect(second.body.querySelector(".lb-yahoo")).toBeNull();
  });

  it("C5：兩個收合區預設收合、整條是一顆按鈕（有圖示與展開箭頭）；點開才顯示，各自獨立", async () => {
    stub(DETAIL);
    const { body } = await openRow();
    const others = within(body).getByRole("button", { name: /其他合格策略/ });
    const quality = within(body).getByRole("button", { name: /資料品質與詳細時間/ });
    for (const bar of [others, quality]) {
      expect(bar).toHaveAttribute("aria-expanded", "false");
      expect(bar.querySelector("svg.lb-fold-icon")).not.toBeNull();                 // 圖示
      expect(bar.querySelector(".lb-fold-arrow svg.lb-chev")).not.toBeNull();       // 明顯的展開箭頭
      expect(bar.closest(".lb-fold")!.querySelector(".lb-fold-head")).toBe(bar);   // 整條就是那顆按鈕
    }
    expect(within(body).queryByRole("table", { name: "其他合格策略" })).toBeNull();
    expect(body.querySelector(".lb-quality")).toBeNull();
    await userEvent.click(others);
    expect(others).toHaveAttribute("aria-expanded", "true");
    expect(within(body).getByRole("table", { name: "其他合格策略" })).toBeInTheDocument();
    expect(body.querySelector(".lb-quality")).toBeNull();                      // 資料品質仍收合
    await userEvent.click(quality);
    expect(body.querySelector(".lb-quality")).not.toBeNull();
  });

  it("「其他合格策略」裡每一列仍可存成劇本；按了只帶那一列", async () => {
    stub(DETAIL);
    const onSave = vi.fn(async (_row: OpportunityRow) => "sc-1");
    const view = render(board([FULL], { actions: { onSave } }));
    const region = screen.getByRole("region", { name: "系統推薦：Spread" });
    await userEvent.click(within(region).getByRole("button", { name: /展開 AAA/ }));
    const body = await within(region).findByRole("region", { name: "AAA 展開明細" });
    await userEvent.click(within(body).getByRole("button", { name: /其他合格策略/ }));
    const table = within(body).getByRole("table", { name: "其他合格策略" });
    await userEvent.click(within(table).getAllByRole("button", { name: /存成劇本/ })[0]);
    await waitFor(() => expect(onSave).toHaveBeenCalledTimes(1));
    expect(onSave.mock.calls[0][0]).toMatchObject({ symbol: "AAA", candidate_key: DETAIL.rows[1].candidate_key });
    expect(await within(table).findByText(/已存成劇本/)).toBeInTheDocument();
    view.unmount();
  });

  it("E 打開：資料品質、版本、時間、方向依據（現價、平均目標價、方向、漲跌幅；切換時說明）", async () => {
    stub(withDetail({ direction: { direction: "bearish", spot: 130.04, target_price: 130,
                                    target_move: -0.0003, flipped: true } }));
    const { body } = await openRow();
    await userEvent.click(within(body).getByRole("button", { name: /資料品質與詳細時間/ }));
    const dl = body.querySelector(".lb-quality") as HTMLElement;
    expect(dl).toHaveTextContent("共識版本");
    expect(dl).toHaveTextContent("策略版本");
    expect(dl).toHaveTextContent("現價 $130.04 → 平均目標價 $130.00（-0.03%）· 看跌（Put 方向）");
  });

  it("沒有候選時：列的狀態行講獨立原因；資料品質區有後端說明，不用籠統的一句", async () => {
    stub(withDetail({ rows: [], shown: 0, kept: 0,
      family_status: { code: "no_profitable_strategy", label: "目標價成立仍無獲利策略",
                       message: "到期日 2027-09-17 的最佳策略報酬率 -98.5%" } }));
    const { body, region } = await openRow([{ ...BASE, status: "done",
      family_status: { code: "no_profitable_strategy", label: "目標價成立仍無獲利策略", message: "m" } }]);
    expect(within(region).getByRole("listitem").querySelector(".lb-note"))
      .toHaveTextContent("最佳策略在股價達到平均目標價時報酬不大於 0");
    await userEvent.click(within(body).getByRole("button", { name: /資料品質與詳細時間/ }));
    expect(body.querySelector(".lb-quality")).toHaveTextContent(/沒有最佳策略的原因.*到期日 2027-09-17 的最佳策略報酬率 -98.5%/);
  });

  it("策略為上一版：狀態行寫原計算目標價；資料品質區寫策略版本依舊共識（原始計算依據仍在後端）", async () => {
    stub(withDetail({ state: "stale_strategy" }));
    const stale: LeaderboardEntry = { ...FULL, state: "stale_strategy", rank_eligible: false,
      strategy_target_price: 118 };
    const { body, region } = await openRow([stale]);
    expect(within(region).getByRole("listitem").querySelector(".lb-note"))
      .toHaveTextContent("策略依舊共識計算（原計算目標價 $118.00）· 待重新分析");
    await userEvent.click(within(body).getByRole("button", { name: /資料品質與詳細時間/ }));
    expect(body.querySelector(".lb-quality")).toHaveTextContent("依舊共識，原計算目標價 $118.00");
  });

  it("資料品質區：共識趨勢口徑（有效月份、門檻、PR 句子）與報價提醒從圖旁邊移到這裡", async () => {
    stub(DETAIL);
    const { body } = await openRow();
    await userEvent.click(within(body).getByRole("button", { name: /資料品質與詳細時間/ }));
    const dl = body.querySelector(".lb-quality") as HTMLElement;
    expect(dl).toHaveTextContent("共識趨勢口徑");
    expect(dl).toHaveTextContent(/有效月份 \d+ \/ \d+ 個月/);
    expect(dl).toHaveTextContent("絕對門檻：分歧率 ≤ 10%");
    expect(dl).toHaveTextContent("目前共識比自身歷史約86%的有效月份更集中");
  });

  it("明細讀取失敗：顯示錯誤，不影響主列", async () => {
    vi.stubGlobal("fetch", vi.fn(async () => ({
      ok: false, status: 500, headers: new Headers(), json: async () => ({ detail: "boom" }) } as Response)));
    const { region } = renderBoard([FULL]);
    await userEvent.click(within(region).getByRole("button", { name: /展開 AAA/ }));
    expect(await within(region).findByRole("alert")).toBeInTheDocument();
    expect(within(region).getByRole("listitem").querySelector(".lb-c-return")).toHaveTextContent("%");
  });
});

describe("逐檔發布：重讀排行榜不收掉使用者正在看的明細", () => {
  it("同一檔換了位置、換了資料：展開狀態與內層展開都還在；版本識別沒變就不重讀明細", async () => {
    stub(DETAIL);
    const other: LeaderboardEntry = { ...FULL, symbol: "BBB" };
    const view = render(board([FULL, other]));
    let region = screen.getByRole("region", { name: "系統推薦：Spread" });
    await userEvent.click(within(region).getByRole("button", { name: /展開 AAA/ }));
    const body = await within(region).findByRole("region", { name: "AAA 展開明細" });
    await userEvent.click(within(body).getByRole("button", { name: /其他合格策略/ }));
    expect(detailCalls).toHaveLength(1);

    // 重讀後 AAA 排到 BBB 後面，資料相同：不應收合，也不該重讀明細。
    view.rerender(board([{ ...other }, { ...FULL }]));
    region = screen.getByRole("region", { name: "系統推薦：Spread" });
    const rows = Array.from(region.querySelectorAll<HTMLElement>("ol.lb-list > li.lb-row"));
    expect(rows.map((r) => r.getAttribute("data-symbol"))).toEqual(["BBB", "AAA"]);
    expect(rows[1]).toHaveClass("is-open");
    expect(within(rows[1]).getByRole("table", { name: "其他合格策略" })).toBeInTheDocument();
    expect(detailCalls).toHaveLength(1);
  });

  it("這一檔的已發布版本變了：重讀明細，讀到新的才換，畫面不閃回「載入中」", async () => {
    stub(DETAIL);
    const view = render(board([FULL]));
    let region = screen.getByRole("region", { name: "系統推薦：Spread" });
    await userEvent.click(within(region).getByRole("button", { name: /展開 AAA/ }));
    await within(region).findByRole("region", { name: "AAA 展開明細" });
    expect(detailCalls).toHaveLength(1);

    view.rerender(board([{ ...FULL, published_snapshot_id: "new-version",
      strategy_snapshot_id: "new-version", computed_at: "2026-09-29T01:00:00Z" }]));
    region = screen.getByRole("region", { name: "系統推薦：Spread" });
    expect(within(region).queryByText("載入中……")).toBeNull();
    await waitFor(() => expect(detailCalls).toHaveLength(2));
    expect(within(region).getByRole("region", { name: "AAA 展開明細" })).toBeInTheDocument();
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

describe("V3.1-T11（#432）：實際到期日與 12 個月錨點的距離", () => {
  it("顯示後端算好的天數，舊結果沒有就不顯示", () => {
    expect(expiryGapText({ gap_days: -28 })).toBe("（比 12 個月錨點早 28 天）");
    expect(expiryGapText({ gap_days: 35 })).toBe("（比 12 個月錨點晚 35 天）");
    expect(expiryGapText({ gap_days: 0 })).toBe("（正好在 12 個月錨點）");
    expect(expiryGapText({})).toBe("");
    expect(expiryGapText({ gap_days: null })).toBe("");
  });

  it("契約樣本：最佳策略帶著錨點與距離", () => {
    const first = Object.values((boardSample as unknown as {
      picks: { boards: Record<string, LeaderboardBoard> } }).picks.boards)
      .flatMap((b) => b.entries).find((e) => e.best);
    expect(first?.best?.gap_days).toBe(0);
    expect(first?.best?.anchor).toBe("2027-09-17");
  });
});
