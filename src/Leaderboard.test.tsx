/**
 * 排行榜列與展開明細（V3.1-T3／#424／#428／#432；V3.2 #444 依已採認設計稿重構）。釘住：
 * - 一列＝一檔股票：條件收益率為列首大數字；現價→目標、分歧／PR／家數、策略與履約價、實際到期日與
 *   錨點距離、每口成本；**沒有最大損失、收合時沒有存成劇本**；
 * - 單檔狀態（V3.2 #443）：只有「策略與已發布共識同版本」的列有名次，策略為上一版／尚未分析的列
 *   照常顯示、不給名次，狀態行寫明原因；
 * - 第一層展開順序 A 共識趨勢 → B 個別券商（完整）→ C 最佳策略與驗算；D 其他策略、E 資料品質預設收合；
 * - 展開狀態不因排行榜重讀／重排而被收掉；版本識別變了才重讀明細。
 */
import { render, screen, waitFor, within } from "@testing-library/react";
import userEvent from "@testing-library/user-event";
import { afterEach, describe, expect, it, vi } from "vitest";

import boardSample from "../contracts/opportunity_leaderboard_sample.json";
import detailSample from "../contracts/opportunity_leaderboard_detail_sample.json";
import type {
  LeaderboardBoard, LeaderboardDetail, LeaderboardEntry, OpportunityRow,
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

  it("沒有最大損失；收合時沒有「存成劇本」，也沒有獨立的展開按鈕（整列可點）", () => {
    const { region } = renderBoard([FULL]);
    const row = within(region).getByRole("listitem");
    expect(row).not.toHaveTextContent("最大損失");
    expect(within(row).queryByRole("button", { name: /存成劇本/ })).toBeNull();
    expect(within(row).getAllByRole("button")).toHaveLength(1);          // 整列就是那一顆展開鈕
    expect(within(row).getByRole("button")).toHaveAttribute("aria-expanded", "false");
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

describe("第一層展開：A 共識趨勢 → B 個別券商 → C 最佳策略；D、E 預設收合", () => {
  async function openRow(entries: LeaderboardEntry[] = [FULL]) {
    const view = renderBoard(entries);
    await userEvent.click(within(view.region).getByRole("button", { name: /展開 AAA/ }));
    const body = await within(view.region).findByRole("region", { name: "AAA 展開明細" });
    return { ...view, body };
  }

  it("整列可點展開；A、B、C 依序直接呈現，不藏在第二層", async () => {
    stub(DETAIL);
    const { body } = await openRow();
    const labels = Array.from(body.querySelectorAll("section.lb-sec"))
      .map((s) => s.getAttribute("aria-label"));
    expect(labels).toEqual(["共識趨勢", "個別券商目標價", "最佳策略與收益率驗算"]);
    expect(within(body).getByText(/60 個月分析師分歧率/)).toBeInTheDocument();
  });

  it("B：完整個別券商表（券商／前次／最新／發布日期）、最低／平均／最高、近 90 天更新、Yahoo 對照", async () => {
    stub(DETAIL);
    const { body } = await openRow();
    const firms = within(body).getByRole("table", { name: "個別券商目標價明細" });
    const rows = within(firms).getAllByRole("row");
    expect(rows).toHaveLength(1 + DETAIL.consensus_detail!.effective.length);          // 表頭 + 每家
    expect(within(rows[0]).getAllByRole("columnheader").map((h) => h.textContent))
      .toEqual(["券商", "前次", "最新", "發布日期"]);
    const range = within(body).getByLabelText("目標價範圍");
    expect(range).toHaveTextContent("最低");
    expect(range).toHaveTextContent("$105.00");
    expect(range).toHaveTextContent("$135.00");
    expect(within(body).getByLabelText("個別券商目標價")).toHaveTextContent("近 90 天更新 7 家（100%）");
  });

  it("B：Yahoo 自家共識只多一行對照（平均、人數、差額）；沒有對照資料就不顯示這一行", async () => {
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

  it("C：各腿 Bid／Ask／採用與五步驗算（數字原樣取自後端，前端不算）", async () => {
    stub(DETAIL);
    const { body } = await openRow();
    const legs = within(body).getByRole("table", { name: "各腿報價" });
    expect(within(legs).getAllByRole("row").length).toBeGreaterThanOrEqual(3);          // 表頭 + 至少兩腿
    const steps = within(body).getByRole("list", { name: "收益率驗算步驟" });
    const items = within(steps).getAllByRole("listitem");
    expect(items).toHaveLength(5);
    expect(items[0]).toHaveTextContent("每口投入成本");
    expect(items[1]).toHaveTextContent("損益兩平價");
    expect(items[2]).toHaveTextContent("到期價值");
    expect(items[3]).toHaveTextContent("淨獲利");
    expect(items[4]).toHaveTextContent("條件收益率");
    const verify = DETAIL.rows[0].verify!;
    expect(items[4]).toHaveTextContent(`${(verify.return! * 100).toFixed(1)}%`);
  });

  it("D、E 預設收合（內容不存在）；點開才顯示，各自獨立", async () => {
    stub(DETAIL);
    const { body } = await openRow();
    const others = within(body).getByRole("button", { name: /其他合格策略/ });
    const quality = within(body).getByRole("button", { name: /資料品質與詳細時間/ });
    expect(others).toHaveAttribute("aria-expanded", "false");
    expect(quality).toHaveAttribute("aria-expanded", "false");
    expect(within(body).queryByRole("table", { name: "其他合格策略" })).toBeNull();
    expect(body.querySelector(".lb-quality")).toBeNull();
    await userEvent.click(others);
    expect(within(body).getByRole("table", { name: "其他合格策略" })).toBeInTheDocument();
    expect(body.querySelector(".lb-quality")).toBeNull();                      // E 仍收合
    await userEvent.click(quality);
    expect(body.querySelector(".lb-quality")).not.toBeNull();
  });

  it("存成劇本只在展開後的最佳策略（與其他策略列）上；按了只帶那一列", async () => {
    stub(DETAIL);
    const onSave = vi.fn(async (_row: OpportunityRow) => "sc-1");
    const view = render(board([FULL], { actions: { onSave } }));
    const region = screen.getByRole("region", { name: "系統推薦：Spread" });
    await userEvent.click(within(region).getByRole("button", { name: /展開 AAA/ }));
    const body = await within(region).findByRole("region", { name: "AAA 展開明細" });
    await userEvent.click(within(body).getAllByRole("button", { name: /存成劇本/ })[0]);
    await waitFor(() => expect(onSave).toHaveBeenCalledTimes(1));
    expect(onSave.mock.calls[0][0]).toMatchObject({ symbol: "AAA", candidate_key: DETAIL.rows[0].candidate_key });
    expect(await within(body).findByText(/已存成劇本/)).toBeInTheDocument();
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

  it("沒有候選時講獨立原因與後端說明，不用籠統的一句", async () => {
    stub(withDetail({ rows: [], shown: 0, kept: 0,
      family_status: { code: "no_profitable_strategy", label: "目標價成立仍無獲利策略",
                       message: "到期日 2027-09-17 的最佳策略報酬率 -98.5%" } }));
    const { body } = await openRow([BASE]);
    expect(within(body).getByText(/目標價成立仍無獲利策略：最佳策略在股價達到平均目標價時報酬不大於 0.*到期日 2027-09-17/))
      .toBeInTheDocument();
  });

  it("策略為上一版：C 區說明這是舊共識算的、以下是原始計算依據", async () => {
    stub(withDetail({ state: "stale_strategy" }));
    const stale: LeaderboardEntry = { ...FULL, state: "stale_strategy", rank_eligible: false,
      strategy_target_price: 118 };
    const { body } = await openRow([stale]);
    expect(within(body).getByRole("status")).toHaveTextContent("此策略依舊共識計算（原計算目標價 $118.00）");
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
