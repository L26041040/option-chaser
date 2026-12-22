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
 *
 * UX-02（#475）：桌面表格版面（≥ 1240px，`matchMedia` 回真）維持上面全部的列上資訊與操作；更窄（手機、平板）改成方案 C
 * 漸進式揭露——收合只留快速比較的資訊，其餘在展開區（見檔尾 `手機收合卡片` 那一組）。這個檔案原本的測試都釘桌面表格版面。
 */
import { cleanup, render, screen, waitFor, within } from "@testing-library/react";
import userEvent from "@testing-library/user-event";
import { afterEach, beforeEach, describe, expect, it, vi } from "vitest";

import boardSample from "../contracts/opportunity_leaderboard_sample.json";
import detailSample from "../contracts/opportunity_leaderboard_detail_sample.json";
import type {
  LeaderboardBoard, LeaderboardDetail, LeaderboardEntry, OpportunityRow, RowTrend,
} from "./api";
import {
  Board, ColumnHeads, directionLine, expiryGapText, FAMILY_STATUS_TEXT, rowNotes,
} from "./Leaderboard";
import { fakeMediaQueryList } from "./test-setup";

const SPREAD = (boardSample as unknown as {
  picks: { boards: Record<string, LeaderboardBoard> } }).picks.boards["vertical-spread"];
const FULL: LeaderboardEntry = SPREAD.entries[0];
// 「沒有最佳策略」的列：兩類都沒有結果（同一筆分析記錄）。
const NONE = { best: null, kept: 0, valid_completion: false, family_status: null };
const BASE: LeaderboardEntry = { ...FULL, best: null, kept: 0,
                                 by_family: { "single-leg": NONE, "vertical-spread": NONE } };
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

/** 桌面表格版面（≥ 1240px）：`useWide()` 讀 `matchMedia`；預設測試環境是窄版（手機）。 */
const stubWide = (wide: boolean) => vi.stubGlobal("matchMedia", (q: string) => fakeMediaQueryList(wide, q));
// 既有的測試釘桌面表格版面（列上有全部資訊與操作）；手機收合卡片（方案 C）在檔尾另有一組。
beforeEach(() => stubWide(true));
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
    expect(row.querySelector(".lb-c-return")).toHaveTextContent("待分析");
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
    expect(row).toHaveTextContent("完成下一次「刷新行情」後才會出現");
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
    expect(row.querySelector(".lb-c-return")).toHaveTextContent(
      code === "direction_unclear" ? "方向不明" : code === "timed_out" ? "計算逾時" : "無合格策略");
    expect(row.querySelector(".lb-c-return")).not.toHaveTextContent("%");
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

  it("不展開就直接看到走勢圖：折線、目前點、小型圖例；沒有任何門檻線；沒有大段說明文字（#466）", () => {
    const { region } = withTrend();
    const cell = within(region).getByRole("listitem").querySelector(".lb-c-trend") as HTMLElement;
    const svg = cell.querySelector("svg.dispersion-trend-chart") as SVGElement;
    expect(svg).not.toBeNull();
    expect(svg.querySelector(".dt-line")).not.toBeNull();                    // 歷史分歧率曲線
    expect(svg.querySelector(".dt-current")).not.toBeNull();                 // 目前分歧率
    expect(svg.querySelector(".dt-threshold, .dt-threshold-abs, .dt-threshold-pr")).toBeNull();   // 沒有任何入選門檻線
    const legend = cell.querySelector(".dt-mini") as HTMLElement;            // 小型圖例
    expect(legend).toHaveTextContent("每月分歧率");
    expect(legend).toHaveTextContent("目前 9.0%");
    expect(cell.textContent).not.toContain("門檻");
    expect(cell.querySelector(".dt-legend")).toBeNull();                     // 沒有展開版的圖例清單
    expect(cell.querySelector("p.caption")).toBeNull();                      // 沒有圖表周圍的說明段落
    expect(cell.textContent!.length).toBeLessThan(180);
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
  // 展開明細的主體（券商資料、兩個收合區）手機與桌面共用；桌面多一個完整 Trend Chart 面板，所以這一組釘窄版（手機）。
  beforeEach(() => stubWide(false));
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
    expect(dl).toHaveTextContent("篩選條件（分歧率 ≤ 10%");
    expect(dl).toHaveTextContent("只用來篩選，不畫在圖上");
    expect(dl).toHaveTextContent("目前共識比自身歷史約86%的有效月份更集中");
  });

  it("明細讀取失敗：顯示錯誤，不影響主列", async () => {
    vi.stubGlobal("fetch", vi.fn(async () => ({
      ok: false, status: 500, headers: new Headers(), json: async () => ({ detail: "boom" }) } as Response)));
    const { region } = renderBoard([FULL]);
    await userEvent.click(within(region).getByRole("button", { name: /展開 AAA/ }));
    expect(await within(region).findByRole("alert")).toBeInTheDocument();
    // 主列不受影響（窄版收合卡片第一列的策略數值仍在）。
    expect(within(region).getByRole("listitem").querySelector(".lbc-metric")).toHaveTextContent("%");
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

// ---------- UX-02（#475）：手機收合卡片（方案 C 漸進式揭露） ----------

describe("手機收合卡片（方案 C，UX-02／#475）：收合只留快速比較資訊，其餘移到展開區", () => {
  beforeEach(() => stubWide(false));

  const NAMED: LeaderboardEntry = { ...FULL, name: "Alpha Corp" };
  const card = (entries: LeaderboardEntry[] = [NAMED], props: Props = {}) => {
    cleanup();                                     // 同一個測試裡可以連續畫好幾張不同的卡
    const { region } = renderBoard(entries, props);
    return within(region).getAllByRole("listitem");
  };
  const collapsed = (row: HTMLElement) => row.querySelector(".lb-head") as HTMLElement;

  it("收合卡片只有三塊：第一列（名次、代號、策略數值、PR、箭頭）、第二列（現價→目標價、漲跌幅、分歧率）、迷你走勢圖", () => {
    const [row] = card([NAMED], { trends: { AAA: TREND }, thresholds: { percentile_max: 20, dispersion_max: 10 } });
    const head = collapsed(row);
    expect(Array.from(head.children).map((c) => c.className.split(" ")[0]))
      .toEqual(["lb-toggle", "lbc-row1", "lbc-row2", "lbc-chart"]);
    const r1 = head.querySelector(".lbc-row1")!;
    expect(r1.querySelector(".lbc-rank")).toHaveTextContent("1");
    expect(r1.querySelector(".lbc-symbol")).toHaveTextContent("AAA");
    expect(r1.querySelector(".lbc-metric")).toHaveTextContent(/^Call \/ Put150\.0%Spread270\.4%$/);
    expect(r1.querySelector(".lbc-pr")).toHaveTextContent(/^PR\d+$/);
    const r2 = head.querySelector(".lbc-row2")!;
    expect(r2.querySelector(".lbc-price")).toHaveTextContent("$100.00→$120.00+20.0%");
    expect(r2.querySelector(".lbc-disp")).toHaveTextContent("分歧率9.0%");
    expect(head.querySelector(".lbc-chart svg.dispersion-trend-chart")).not.toBeNull();
  });

  it("以下資訊不出現在收合卡片：關注／存成劇本按鈕、到期日與錨點、完整策略描述、成本、券商數、備註與狀態、公司名稱", () => {
    const entry: LeaderboardEntry = { ...NAMED, direction: { flipped: true } as LeaderboardEntry["direction"],
      other_section: { watched: true, picks_rank: null } as unknown as LeaderboardEntry["other_section"] };
    const [row] = card([entry], { actions: { onSave: async () => "x", onToggleWatch: () => {}, watched: () => false },
                                  trends: { AAA: TREND }, thresholds: { percentile_max: 20, dispersion_max: 10 } });
    const head = collapsed(row);
    expect(within(head).getAllByRole("button")).toHaveLength(1);              // 只有展開按鈕
    expect(within(head).queryByRole("button", { name: /存成劇本/ })).toBeNull();
    expect(within(head).queryByRole("button", { name: /關注/ })).toBeNull();
    const text = head.textContent!;
    for (const gone of ["2027-09-17", "錨點", "Bull Call Spread", "每口", "7 家", "方向近期切換", "也在我的關注",
                        "Alpha Corp", "已關注", "加入關注", "存成劇本", "待重新分析"]) {
      expect(text, gone).not.toContain(gone);
    }
    expect(head.querySelector(".lb-c-note, .lb-c-actions, .lb-c-expiry, .lb-c-strat, .lb-c-cost, .lb-c-n")).toBeNull();
  });

  it("第一列永遠是兩類達標報酬；排序指標是金額時，兩類的金額寫在各自下面", () => {
    const rows = ["return", "cost", "max_loss"].map((s) => {
      const { unmount, region } = renderBoard([NAMED], { sort: s });
      const text = region.querySelector(".lbc-metric")!.textContent!;
      unmount();
      return text;
    });
    expect(rows[0]).toBe("Call / Put150.0%Spread270.4%");
    expect(rows[1]).toBe("Call / Put150.0%每口成本 $560.00Spread270.4%每口成本 $81.00");
    expect(rows[2]).toBe("Call / Put150.0%最大損失 $560.00Spread270.4%最大損失 $81.00");
  });

  it("排序用的策略數值只有「收益率」那個是綠色（已排名時）；未排名的列維持灰色", () => {
    const stale: LeaderboardEntry = { ...FULL, symbol: "OLD", state: "stale_strategy", rank_eligible: false };
    const [a, b] = card([FULL, stale]);
    expect(a.querySelector(".lbc-metric")).toHaveClass("is-ranked");
    expect(b.querySelector(".lbc-metric")).not.toHaveClass("is-ranked");
  });

  describe("資料不足、計算失敗、無合格策略：簡短文字取代「—」，不另外增加資訊列", () => {
    const CASES: [string, Partial<LeaderboardEntry>, string][] = [
      ["尚未分析", { status: "queued" }, "待分析"],
      ["待計算", { status: "pending" }, "待分析"],
      ["計算失敗", { status: "failed", error: "x" }, "計算失敗"],
      ["報價不足", { status: "quote_insufficient" }, "報價不足"],
      ["沒有合格策略", { status: "no_candidates" }, "無合格策略"],
      ["沒有平均目標價", { status: "unavailable" }, "無目標價"],
      ["待重新分析", { status: "needs_reanalysis" }, "待重新分析"],
      ["部分完成", { status: "partial" }, "部分完成"],
      ["共識已更新、還沒有策略", { state: "stale_strategy", status: "done" }, "待重新分析"],
      ["到期日不足", { status: "done", family_status: { code: "expiry_insufficient", label: "l", message: "m" } }, "無合格策略"],
      ["沒有正報酬策略", { status: "done", family_status: { code: "no_profitable_strategy", label: "l", message: "m" } }, "無合格策略"],
      ["方向不明確", { status: "done", family_status: { code: "direction_unclear", label: "l", message: "m" } }, "方向不明"],
      ["計算逾時", { status: "done", family_status: { code: "timed_out", label: "l", message: "m" } }, "計算逾時"],
    ];
    it.each(CASES)("%s → %s", (_name, over, text) => {
      // 方向不明、計算逾時這類原因兩類都一樣時，各類的 `family_status` 也一樣。
      const same = { ...NONE, family_status: over.family_status ?? null };
      const [row] = card([{ ...BASE, ...over,
                            by_family: { "single-leg": same, "vertical-spread": same } } as LeaderboardEntry]);
      const metric = row.querySelector(".lbc-metric")!;
      expect(metric.textContent).toBe(text);      // 兩類同一個原因只寫一次
      expect(collapsed(row).querySelectorAll(".lbc-row1, .lbc-row2, .lbc-chart")).toHaveLength(3);   // 沒有多出資訊列
    });

    it("共識尚未發布：策略數值與價格都寫「尚未發布」，分歧率位置留空，PR 沒有數字", () => {
      const consensus = { ...BASE.consensus!, snapshot_id: null, status: "no_data", unpublished_as_of: "2026-12-01" };
      const [row] = card([{ ...BASE, published_snapshot_id: null,
        consensus: consensus as unknown as LeaderboardEntry["consensus"] }]);
      expect(row.querySelector(".lbc-metric")).toHaveTextContent("尚未發布");
      expect(row.querySelector(".lbc-price")).toHaveTextContent("尚未發布");
      expect(row.querySelector(".lbc-disp")).toBeEmptyDOMElement();
      expect(row.querySelector(".lbc-pr")).toHaveTextContent("PR—");
      expect(row.querySelector(".lbc-pr .pr-num")).toHaveClass("pr-none");          // 無有效 PR＝灰色（規格 §3.7）
    });

    it("沒有現價、沒有平均目標價、目標漲跌幅算不出、分歧率算不出：各用簡短文字", () => {
      const c = FULL.consensus!;
      const mk = (over: Record<string, unknown>) => ({ ...FULL, consensus: { ...c, ...over } } as unknown as LeaderboardEntry);
      expect(card([mk({ price: null, target_upside_pct: null, target_upside_reason: "no_price" })])[0]
        .querySelector(".lbc-price")).toHaveTextContent("無現價→$120.00");
      expect(card([mk({ mean: null, target_upside_pct: null, target_upside_reason: "no_mean" })])[0]
        .querySelector(".lbc-price")).toHaveTextContent("$100.00→無目標價");
      const stale = card([mk({ target_upside_pct: null, target_upside_reason: "price_stale" })])[0]
        .querySelector(".lbc-price")!;
      expect(stale).toHaveTextContent("股價過舊");
      expect(stale.textContent).not.toContain("—");
      expect(card([mk({ dispersion: null })])[0].querySelector(".lbc-disp")).toHaveTextContent("資料不足");
    });

    it("沒有有效 PR（有效月份不足）：PR 位置是「—」、灰色", () => {
      const c = FULL.consensus!;
      const [row] = card([{ ...FULL, consensus: { ...c, status: "insufficient_history", percentile: null } } as unknown as LeaderboardEntry]);
      expect(row.querySelector(".lbc-pr")).toHaveTextContent("PR—");
      expect(row.querySelector(".lbc-pr .pr-num")).toHaveClass("pr-none");
    });
  });

  it("PR 數字依顯示的整數上色（只有數字有顏色 class）", () => {
    const c = FULL.consensus!;
    const grades = [0.05, 0.15, 0.3, 0.5, 0.7, 0.9].map((p) => {
      const [row] = card([{ ...FULL, consensus: { ...c, percentile: p } } as unknown as LeaderboardEntry]);
      return row.querySelector(".lbc-pr .pr-num")!.getAttribute("data-pr-grade");
    });
    expect(grades).toEqual(["g90", "g80", "g60", "g40", "g20", "g0"]);
  });

  it("按展開按鈕才展開；展開區最上面是「最佳策略」：策略、到期日與錨點、收益率、每口成本、關注／存成劇本、備註", async () => {
    stub(DETAIL);
    const onSave = vi.fn(async (_row: OpportunityRow, _version?: unknown) => "sc-1");
    const onToggleWatch = vi.fn();
    const entry: LeaderboardEntry = { ...NAMED, other_section: { watched: false, picks_rank: { "vertical-spread": 3 } } as unknown as LeaderboardEntry["other_section"] };
    const [row] = card([entry], { actions: { onSave, onToggleWatch, watched: () => false } });
    expect(row.querySelector(".lb-detail")).toBeNull();
    await userEvent.click(within(row).getByRole("button", { name: /展開 AAA/ }));
    const best = within(row).getByRole("region", { name: "AAA 最佳策略" });
    expect(best).toHaveTextContent("Alpha Corp");
    expect(best).toHaveTextContent("Bull Call Spread");
    expect(best).toHaveTextContent("2027-09-17");
    expect(best).toHaveTextContent("錨點 ±0 天");
    expect(best).toHaveTextContent(/條件收益率\s*[\d.]+%/);
    expect(best).toHaveTextContent(/每口成本\s*\$/);
    expect(best).toHaveTextContent("也在系統推薦 第 3 名");
    await userEvent.click(within(best).getByRole("button", { name: /加入我的關注/ }));
    expect(onToggleWatch).toHaveBeenCalledWith("AAA");
    const spread = within(best).getByRole("region", { name: "AAA 最佳 Spread 策略" });
    await userEvent.click(within(spread).getByRole("button", { name: /存成劇本/ }));
    await waitFor(() => expect(onSave).toHaveBeenCalledTimes(1));
    expect(onSave.mock.calls[0][0]).toMatchObject({ symbol: "AAA", candidate_key: FULL.best!.candidate_key });
    expect(onSave.mock.calls[0][1]).toEqual({ computed_at: FULL.computed_at,
                                              consensus_snapshot_id: FULL.strategy_snapshot_id });
    // 展開區順序：最佳策略 → 個別券商目標價 → 兩個收合區。
    expect(await within(row).findByRole("region", { name: "AAA 展開明細" })).toBeInTheDocument();
    const blocks = Array.from(row.querySelectorAll(".lb-detail > section.lb-best, .lb-detail-body section.lb-sec, .lb-detail-body button.lb-fold-head"))
      .map((e) => e.getAttribute("aria-label") ?? e.querySelector(".lb-fold-label")?.textContent);
    expect(blocks).toEqual(["AAA 最佳策略", "個別券商目標價", "其他合格策略", "資料品質與詳細時間"]);
  });

  it("沒有最佳策略：展開區寫完整原因，沒有存成劇本；關注仍在", async () => {
    stub(DETAIL);
    const [row] = card([{ ...BASE, status: "failed", error: "boom" } as LeaderboardEntry],
                       { actions: { onSave: async () => "x", onToggleWatch: () => {}, watched: () => true } });
    await userEvent.click(within(row).getByRole("button", { name: /展開 AAA/ }));
    const best = within(row).getByRole("region", { name: "AAA 最佳策略" });
    expect(best).toHaveTextContent("計算失敗：");
    expect(best).toHaveTextContent("沒有自動重試");
    expect(within(best).queryByRole("button", { name: /存成劇本/ })).toBeNull();
    expect(within(best).getByRole("button", { name: /移出我的關注/ })).toBeInTheDocument();
  });

  it("狀態備註（待重新分析、更新失敗、目標漲跌幅原因、方向切換）都在展開區，不在收合卡片", async () => {
    stub(DETAIL);
    const stale: LeaderboardEntry = { ...FULL, state: "stale_strategy", rank_eligible: false,
      direction: { flipped: true } as LeaderboardEntry["direction"] };
    const [row] = card([stale]);
    expect(collapsed(row).textContent).not.toContain("待重新分析");
    expect(collapsed(row).textContent).not.toContain("方向近期切換");
    await userEvent.click(within(row).getByRole("button", { name: /展開 AAA/ }));
    const best = within(row).getByRole("region", { name: "AAA 最佳策略" });
    expect(best).toHaveTextContent("待重新分析");
    expect(best).toHaveTextContent("方向近期切換");
  });

  it("展開按鈕蓋住整個標頭；走勢圖與展開鈕是分開的（在圖上操作不會展開）", async () => {
    const [row] = card([NAMED], { trends: { AAA: TREND }, thresholds: { percentile_max: 20, dispersion_max: 10 } });
    const svg = row.querySelector("svg.dispersion-trend-chart") as SVGSVGElement;
    svg.getBoundingClientRect = () => ({ left: 0, top: 0, width: 328, height: 64, right: 328, bottom: 64,
                                         x: 0, y: 0, toJSON: () => ({}) }) as DOMRect;
    await userEvent.click(svg);
    expect(row).not.toHaveClass("is-open");
  });

  it("觸控讀數顯示在第二列右側（取代「分歧率」），放開後恢復；圖內沒有浮框；讀數是 YYYY/MM", async () => {
    const [row] = card([NAMED], { trends: { AAA: TREND }, thresholds: { percentile_max: 20, dispersion_max: 10 } });
    const svg = row.querySelector("svg.dispersion-trend-chart") as SVGSVGElement;
    svg.getBoundingClientRect = () => ({ left: 0, top: 0, width: 328, height: 64, right: 328, bottom: 64,
                                         x: 0, y: 0, toJSON: () => ({}) }) as DOMRect;
    const disp = row.querySelector(".lbc-disp")!;
    expect(disp).toHaveTextContent("分歧率9.0%");
    // 手指按住／拖曳與方向鍵走同一個讀數狀態；jsdom 沒有座標，這裡用方向鍵驅動（真機拖曳見 e2e）。
    svg.focus();
    await userEvent.keyboard("{ArrowLeft}");                              // 先到最右一格（目前）
    expect(disp).toHaveTextContent(/^目前/);
    await userEvent.keyboard("{ArrowLeft}");                              // 再往左：最近一個月
    await waitFor(() => expect(disp.textContent).toMatch(/^\d{4}\/\d{2}(\d|無有效資料)/));
    expect(disp.querySelector(".lbc-lab")!.textContent).toMatch(/^\d{4}\/\d{2}$/);                // 月份寫法 YYYY/MM
    expect(svg.querySelector(".dt-bubble, .dt-bubble-label, .dt-bubble-value")).toBeNull();      // 不遮折線
    expect(svg.querySelector(".chart-scrub-line")).not.toBeNull();
    await userEvent.keyboard("{Escape}");                                 // 放開／離開：恢復分歧率
    await waitFor(() => expect(disp).toHaveTextContent("分歧率9.0%"));
  });

  it("迷你走勢：沒有外框、圖例列、說明列；橫軸刻度是 YYYY/MM", () => {
    const [row] = card([NAMED], { trends: { AAA: TREND }, thresholds: { percentile_max: 20, dispersion_max: 10 } });
    const cell = row.querySelector(".lbc-chart") as HTMLElement;
    expect(cell.querySelector(".dt-mini, .dt-legend, p.caption")).toBeNull();
    expect(cell.querySelector(".dispersion-trend")).toHaveClass("is-mini");
    const labels = Array.from(cell.querySelectorAll("text.dt-axis-label")).map((t) => t.textContent!);
    for (const l of labels.filter((x) => /\d{4}/.test(x))) expect(l).toMatch(/^\d{4}\/\d{2}$/);
  });

  it("走勢圖狀態：版本不同、沒有資料、尚未發布，高度不變（仍佔走勢那一塊）", () => {
    const [stale] = card([NAMED], { trends: { AAA: { ...TREND, snapshot_id: "older" } } });
    expect(stale.querySelector(".lbc-chart")).toHaveTextContent("走勢圖更新中");
    const [none] = card([NAMED], { trends: {} });
    expect(none.querySelector(".lbc-chart")).toHaveTextContent("走勢圖尚未產生");
  });

  it("不出現桌面的完整 Trend Chart 面板（那是電腦版展開區的）", async () => {
    stub(withDetail({ consensus_detail: DETAIL.consensus_detail }));
    const [row] = card([NAMED]);
    await userEvent.click(within(row).getByRole("button", { name: /展開 AAA/ }));
    await within(row).findByRole("region", { name: "AAA 展開明細" });
    expect(row.querySelector(".lb-trend-panel, .is-panel")).toBeNull();
  });
});

// ---------- V3.5-UX-01（#482）：展開內容底部的收合箭頭（桌面表格與手機收合卡片兩種版面都有） ----------

describe.each([["桌面表格", true], ["手機收合卡片", false]] as const)("展開區底部收合箭頭：%s", (_name, wide) => {
  beforeEach(() => stubWide(wide));

  it("只在展開時出現；只有箭頭、沒有說明文字；讀屏器名稱含標的代號", async () => {
    stub(withDetail({}));
    const { region } = renderBoard([FULL]);
    const row = within(region).getByRole("listitem");
    expect(within(row).queryByRole("button", { name: /回到這一檔/ })).toBeNull();      // 收合時沒有
    await userEvent.click(within(row).getByRole("button", { name: /展開 AAA/ }));
    await within(row).findByRole("region", { name: "AAA 展開明細" });
    const bottom = row.querySelector<HTMLButtonElement>(".lb-collapse-btn")!;
    expect(bottom).not.toBeNull();
    expect(bottom).toHaveAccessibleName(/^收合 AAA 的.*策略與分析師資料（回到這一檔）$/);
    expect(bottom.textContent).toBe("");                                              // 沒有可見說明文字
    expect(bottom.closest(".lb-detail")!.lastElementChild).toBe(bottom.parentElement); // 在展開內容的最底部
  });

  it("按下去：收合這一檔、視窗定位回這一檔的列首、焦點回到這一檔的展開鈕，不影響別檔", async () => {
    stub(withDetail({}));
    const scrollIntoView = vi.fn();
    Element.prototype.scrollIntoView = scrollIntoView;
    const { region } = renderBoard([FULL, { ...FULL, symbol: "BBB", name: "Bee" }]);
    const rows = within(region).getAllByRole("listitem");
    await userEvent.click(within(rows[0]).getByRole("button", { name: /展開 AAA/ }));
    await userEvent.click(within(rows[1]).getByRole("button", { name: /展開 BBB/ }));
    await within(rows[0]).findByRole("region", { name: "AAA 展開明細" });
    await userEvent.click(rows[0].querySelector<HTMLButtonElement>(".lb-collapse-btn")!);
    const toggle = within(rows[0]).getByRole("button", { name: /展開 AAA/ });
    expect(toggle).toHaveAttribute("aria-expanded", "false");
    expect(rows[0].querySelector(".lb-collapse-btn")).toBeNull();                     // 收合後箭頭消失
    expect(scrollIntoView).toHaveBeenCalledTimes(1);
    expect(scrollIntoView.mock.contexts[0]).toBe(rows[0]);                             // 定位到「這一檔」那一列
    expect(scrollIntoView).toHaveBeenCalledWith({ block: "start" });
    expect(toggle).toHaveFocus();
    expect(rows[1].querySelector(".lb-toggle")).toHaveAttribute("aria-expanded", "true");
  });
});

describe("雙策略（V3.5／#495 配置稿）：兩類並陳", () => {
  // 樣本的 AAA：Call / Put 150.0%、每口 $560.00；Spread 270.4%、每口 $81.00。
  const families = ["single-leg", "vertical-spread"];
  const cell = (row: HTMLElement, f: string) => row.querySelector(`[data-family="${f}"]`) as HTMLElement;
  const row = (props: Props = {}, entry: LeaderboardEntry = FULL) => {
    const { region } = renderBoard([entry], { families, ...props });
    return within(region).getByRole("listitem");
  };

  describe("手機收合卡片", () => {
    beforeEach(() => stubWide(false));

    it("兩類達標報酬各自標類型；排序那一類標出來；依報酬排序時不放金額", () => {
      const r = row();
      expect(cell(r, "single-leg")).toHaveTextContent(/^Call \/ Put150\.0%$/);
      expect(cell(r, "vertical-spread")).toHaveTextContent(/^Spread270\.4%$/);
      expect(cell(r, "vertical-spread")).toHaveClass("is-sort");
      expect(cell(r, "single-leg")).not.toHaveClass("is-sort");
    });

    it("依成本排序：兩類各自的每口金額寫在自己的報酬下面", () => {
      const r = row({ sort: "cost" });
      expect(cell(r, "single-leg")).toHaveTextContent("150.0%");
      expect(cell(r, "single-leg")).toHaveTextContent("每口成本 $560.00");
      expect(cell(r, "vertical-spread")).toHaveTextContent("每口成本 $81.00");
    });

    it("某一類沒有結果：那一格照實寫原因，另一類照常", () => {
      const lacking: LeaderboardEntry = {
        ...FULL, by_family: { ...FULL.by_family!, "single-leg": {
          best: null, kept: 0, valid_completion: false, not_computed: true } } };
      const r = row({}, lacking);
      expect(cell(r, "single-leg")).toHaveTextContent("尚未計算");
      expect(cell(r, "vertical-spread")).toHaveTextContent("270.4%");
    });
  });

  it("展開：兩類最佳策略各一段，各自存成劇本、只帶自己那一列", async () => {
    stubWide(false);
    stub(DETAIL);
    const onSave = vi.fn(async (_row: OpportunityRow, _version?: unknown) => "sc-1");
    const r = row({ actions: { onSave } });
    await userEvent.click(within(r).getByRole("button", { name: /展開 AAA/ }));
    const call = within(r).getByRole("region", { name: "AAA 最佳 Call / Put 策略" });
    const spread = within(r).getByRole("region", { name: "AAA 最佳 Spread 策略" });
    expect(call).toHaveTextContent("150.0%");
    expect(spread).toHaveTextContent("270.4%");
    await userEvent.click(within(call).getByRole("button", { name: /存成劇本/ }));
    await waitFor(() => expect(onSave).toHaveBeenCalledTimes(1));
    expect(onSave.mock.calls[0][0]).toMatchObject({
      candidate_key: FULL.by_family!["single-leg"].best!.candidate_key });
    expect(onSave.mock.calls[0][1]).toEqual({ computed_at: FULL.computed_at,
                                              consensus_snapshot_id: FULL.strategy_snapshot_id });
  });

  describe("桌面表格", () => {
    it("Call / Put 與 Spread 各一欄；策略欄標明是排序那一類的，成本跟著它", () => {
      const r = row();
      expect(cell(r, "single-leg")).toHaveTextContent("150.0%");
      expect(cell(r, "vertical-spread")).toHaveTextContent("270.4%");
      expect(cell(r, "vertical-spread")).toHaveClass("lb-c-return");
      expect(r.querySelector(".lb-c-strat")).toHaveTextContent("Spread");
      expect(r.querySelector(".lb-c-cost")).toHaveTextContent("每口 $81.00");
    });

    it("欄位標題就是排序鈕：標出目前那一類，點另一類改排序，再點同一類切換升降冪", async () => {
      const onChange = vi.fn();
      render(<ColumnHeads families={families} family="vertical-spread"
                          pref={{ family: "vertical-spread", metric: "return", direction: "desc" }}
                          onChange={onChange} />);
      const group = screen.getByRole("group", { name: "排序依據的策略類型" });
      expect(within(group).getByRole("button", { name: /Spread/ })).toHaveAttribute("aria-pressed", "true");
      expect(screen.getByText("最佳策略（Spread）· 到期日")).toBeInTheDocument();
      await userEvent.click(within(group).getByRole("button", { name: /Call \/ Put/ }));
      expect(onChange).toHaveBeenLastCalledWith({ family: "single-leg", metric: "return", direction: "desc" });
      await userEvent.click(within(group).getByRole("button", { name: /Spread/ }));
      expect(onChange).toHaveBeenLastCalledWith({ family: "vertical-spread", metric: "return", direction: "asc" });
    });
  });
});
