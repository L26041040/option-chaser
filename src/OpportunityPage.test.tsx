/**
 * 機會頁（V3-05／#414）：打開就是選擇權機會排行榜。
 *
 * 釘住（#414 票面、#159 設計與 Owner/GPT 七項修訂）：
 * - 沒有任何需要先按才會計算的按鈕；「我的關注」在上、「系統推薦」在下。
 * - 勾選的策略類型各自一張排行榜，不混排；勾選存回設定。
 * - 列上沒有 PR、分歧率、券商數（只在展開區）；成本與最大損失以每口為主。
 * - 六種狀態各有清楚的畫面；展開區不稱「全部策略」並顯示引擎保留數。
 * - 存成劇本原地顯示「已存成劇本」；星號加入／移出關注；顯示更多。
 * - Normal 導回首頁。
 */
import { resetStrategyPolicyForTest } from "./strategyPolicy";
import { render, screen, waitFor, within } from "@testing-library/react";
import userEvent from "@testing-library/user-event";
import { afterEach, beforeEach, describe, expect, it, vi } from "vitest";

import boardSample from "../contracts/opportunity_leaderboard_sample.json";
import detailSample from "../contracts/opportunity_leaderboard_detail_sample.json";
import consensusDetailSample from "../contracts/opportunity_detail_sample.json";
import OpportunityPage from "./OpportunityPage";
import type { LeaderboardResponse } from "./api";
import type { Role } from "./superuser";

const BOARD = boardSample as unknown as LeaderboardResponse;
const ALL = ["single-leg", "vertical-spread"];

function res(status: number, body: unknown): Response {
  return { ok: status < 400, status, headers: new Headers(),
           json: async () => body } as Response;
}

// V3.1-T1（#421）：類型選項來自 `/api/strategy-policy`；排行榜契約樣本只含兩個
// 啟用類型（Butterfly 全站停用）。預設 mock 政策＝產品預設的兩個；政策擴充／
// 縮減各有專屬案例（`policy` 參數）。
function mockApi({ role = "superuser" as Role, board = BOARD, policy = ALL } = {}) {
  const spy = vi.fn(async (url: string, init?: RequestInit) => {
    const u = String(url);
    if (u.startsWith("/api/auth/status")) return res(200, { role });
    if (u.startsWith("/api/strategy-policy")) {
      return res(200, { catalog: [], enabled: policy, default: policy, updated_at: null });
    }
    if (u.startsWith("/api/settings")) {
      const body = init?.method === "PUT" ? JSON.parse(String(init.body)) : null;
      return res(200, { market_data: { mode: "default", provider: null },
                        historical_iv: { mode: "default", provider: null },
                        opportunity_search: { strategies: body?.opportunity_search?.strategies ?? policy,
                                              sort: body?.opportunity_search?.sort ?? "return" } });
    }
    if (u.startsWith("/api/opportunity/leaderboard/")) return res(200, detailSample);
    if (u.startsWith("/api/opportunity/consensus-detail/")) {
      return res(200, { ...consensusDetailSample, symbol: "AAA",
                        item: { ...consensusDetailSample.item, symbol: "AAA" } });
    }
    if (u.startsWith("/api/opportunity/leaderboard")) {
      const fam = new URL(u, "http://x").searchParams.get("families")?.split(",") ?? policy;
      return res(200, { ...board, families: fam,
                        watch: { ...board.watch, boards: Object.fromEntries(
                          fam.map((f) => [f, board.watch.boards[f]])) },
                        picks: { ...board.picks, boards: Object.fromEntries(
                          fam.map((f) => [f, board.picks.boards[f]])) } });
    }
    if (u.startsWith("/api/opportunity/watchlist")) {
      return res(init?.method === "POST" ? 201 : 200, {
        items: board.watch.symbols.map((s) => ({ symbol: s, added_at: null, name: null,
                                                  in_sp500: false, in_refresh_scope: true,
                                                  consensus: null })),
        limit: 30, source: board.source });
    }
    return res(404, { detail: "not mocked" });
  });
  vi.stubGlobal("fetch", spy);
  return spy;
}

const calls = (spy: ReturnType<typeof mockApi>, prefix: string, method = "GET") =>
  spy.mock.calls.filter(([u, i]) => String(u).startsWith(prefix)
    && (i?.method ?? "GET") === method);

async function renderReady(opts: Parameters<typeof mockApi>[0] = {}, onSave = vi.fn()) {
  const spy = mockApi(opts);
  render(<OpportunityPage onSaveAsScenario={onSave} />);
  await screen.findByRole("region", { name: "系統推薦" });
  return { spy, onSave };
}

beforeEach(() => {
  resetStrategyPolicyForTest();
  window.location.hash = "#/opportunity";
});

afterEach(() => {
  vi.unstubAllGlobals();
  vi.restoreAllMocks();
  window.location.hash = "";
});

describe("機會頁：打開就是排行榜", () => {
  it("沒有搜尋按鈕；我的關注在上、系統推薦在下，兩區分開", async () => {
    const { spy } = await renderReady();
    expect(screen.queryByRole("button", { name: /搜尋選擇權/ })).not.toBeInTheDocument();
    const watch = screen.getByRole("region", { name: "我的關注" });
    const picks = screen.getByRole("region", { name: "系統推薦" });
    expect(watch.compareDocumentPosition(picks) & Node.DOCUMENT_POSITION_FOLLOWING).toBeTruthy();
    expect(within(watch).queryByRole("region", { name: /系統推薦：/ })).not.toBeInTheDocument();
    expect(calls(spy, "/api/opportunity/search", "POST")).toHaveLength(0);
  });

  it("每個勾選的策略類型一張排行榜；取消勾選就只剩其他類型，並存回設定", async () => {
    const { spy } = await renderReady();
    const picks = screen.getByRole("region", { name: "系統推薦" });
    for (const name of ["Call / Put", "Spread"]) {
      expect(within(picks).getByRole("region", { name: `系統推薦：${name}` })).toBeInTheDocument();
    }
    await userEvent.click(screen.getByRole("checkbox", { name: "Spread" }));
    await waitFor(() => expect(within(screen.getByRole("region", { name: "系統推薦" }))
      .queryByRole("region", { name: "系統推薦：Spread" })).not.toBeInTheDocument());
    const last = calls(spy, "/api/opportunity/leaderboard").at(-1)![0];
    expect(String(last)).toContain("families=single-leg");
    expect(String(last)).not.toContain("vertical-spread");
    const saved = calls(spy, "/api/settings", "PUT").at(-1)!;
    expect(JSON.parse(String(saved[1]!.body)).opportunity_search).toEqual(
      { strategies: ["single-leg"] });
  });

  it("只列全域政策啟用的類型：政策沒有 Butterfly 時，頁面沒有它的勾選也不請求它", async () => {
    const { spy } = await renderReady({ policy: ["single-leg", "vertical-spread"] });
    expect(screen.queryByRole("checkbox", { name: "Butterfly" })).not.toBeInTheDocument();
    expect(screen.getByRole("checkbox", { name: "Call / Put" })).toBeInTheDocument();
    expect(screen.queryByRole("region", { name: "系統推薦：Butterfly" })).not.toBeInTheDocument();
    for (const [u] of calls(spy, "/api/opportunity/leaderboard")) {
      expect(String(u)).not.toContain("butterfly");   // 政策沒有它，就不該被請求
    }
  });

  it("列上沒有 PR、分歧率、券商數；成本與最大損失以每口為主", async () => {
    await renderReady();
    const board = screen.getByRole("region", { name: "系統推薦：Spread" });
    const row = within(board).getAllByRole("listitem")[0];
    expect(row).toHaveTextContent("AAA");
    expect(row.textContent).not.toMatch(/PR\d|分歧|券商/);
    const cost = within(row).getByLabelText("成本");
    expect(cost.textContent).toMatch(/^成本\$81\.00／口\$0\.81／股$/);
    expect(within(row).getByLabelText("最大損失").textContent).toContain("／口");
    expect(within(row).getByLabelText("策略報酬（目標價成立時）")).toHaveTextContent("%");
    expect(row).toHaveTextContent("也在我的關注");
  });

  it("失敗的股票照實顯示狀態與原因，排在有結果的後面", async () => {
    await renderReady();
    const board = screen.getByRole("region", { name: "系統推薦：Spread" });
    const rows = within(board).getAllByRole("listitem");
    const eee = rows[rows.length - 1];
    expect(eee).toHaveTextContent("EEE");
    expect(eee).toHaveTextContent("失敗");
    expect(eee).toHaveTextContent("會自動重試");
  });

  it("其他狀態各有清楚的文字", async () => {
    const entry = BOARD.picks.boards["vertical-spread"].entries[1];
    const statuses = ["queued", "pending", "stale", "no_candidates", "unavailable"] as const;
    const board = { ...BOARD, picks: { ...BOARD.picks, boards: { ...BOARD.picks.boards,
      "vertical-spread": { ...BOARD.picks.boards["vertical-spread"], entries: statuses.map((status, i) => ({
        ...entry, symbol: `S${i}`, status, error: null, best: null })) } } } };
    await renderReady({ board });
    const rows = within(screen.getByRole("region", { name: "系統推薦：Spread" }))
      .getAllByRole("listitem");
    expect(rows.map((r) => r.querySelector(".lb-chip")?.textContent)).toEqual(
      ["計算中", "待計算", "過期", "無合格策略", "無法計算"]);
    expect(rows[0]).toHaveTextContent("算好會自動出現");
    expect(rows[1]).toHaveTextContent("只符合你的個人條件，排隊等每日額度");
    expect(rows[4]).toHaveTextContent("沒有平均目標價");
  });

  it("展開：引擎已分析的合格策略（顯示／保留數）與共識明細，不稱「全部策略」", async () => {
    await renderReady();
    const board = screen.getByRole("region", { name: "系統推薦：Spread" });
    await userEvent.click(within(board).getByRole("button", { name: /展開 AAA/ }));
    expect(await within(board).findByText(/引擎已分析的合格策略（顯示 10／保留 10）/))
      .toBeInTheDocument();
    expect(board.textContent).not.toContain("全部策略");
    expect(within(board).getByText("分析師分歧率")).toBeInTheDocument();
    expect(within(board).getByText(/PR\d+（前 \d+%）/)).toBeInTheDocument();
    expect(within(board).getByText(/家$/)).toBeInTheDocument();
    expect(within(board).getByText("分析師資料來源")).toBeInTheDocument();
    // 連到完整共識資料（各家目標價、每月變化）：打開才讀。
    await userEvent.click(within(board).getByRole("button",
      { name: "AAA 完整共識資料（各家目標價、每月變化）" }));
    expect(await within(board).findByRole("list", { name: /^有效目標價/ })).toBeInTheDocument();
  });

  it("沒有任何輪詢：即使還有計算中的列，頁面開著 30 分鐘排行榜 API 也不會再被打" +
     "（V3.1-T0／#430）", async () => {
    vi.useFakeTimers({ shouldAdvanceTime: true });
    try {
      const entry = BOARD.picks.boards["vertical-spread"].entries[0];
      const board = { ...BOARD, picks: { ...BOARD.picks, boards: { ...BOARD.picks.boards,
        "vertical-spread": { ...BOARD.picks.boards["vertical-spread"],
                     entries: [{ ...entry, status: "queued" as const, best: null }] } } } };
      const { spy } = await renderReady({ board });
      const before = calls(spy, "/api/opportunity/leaderboard?").length;
      expect(before).toBe(1);                              // 進入頁面：至多一次
      await vi.advanceTimersByTimeAsync(30 * 60_000);
      expect(calls(spy, "/api/opportunity/leaderboard?").length).toBe(before);
      expect(calls(spy, "/api/opportunity/search", "POST")).toHaveLength(0);
    } finally {
      vi.useRealTimers();
    }
  });

  it("存成劇本：送出該列的劇本參數（只含該類型），原地顯示已存成劇本與連結", async () => {
    const onSave = vi.fn(async () => ({ id: "new-1" }));
    await renderReady({}, onSave);
    const board = screen.getByRole("region", { name: "系統推薦：Spread" });
    await userEvent.click(within(board).getAllByRole("button", { name: /存成劇本$/ })[0]);
    expect(onSave).toHaveBeenCalledWith(BOARD.picks.boards["vertical-spread"].entries[0].best!.scenario);
    expect(BOARD.picks.boards["vertical-spread"].entries[0].best!.scenario.strategies).toEqual(["vertical-spread"]);
    expect(await within(board).findByText(/已存成劇本/)).toBeInTheDocument();
    expect(within(board).getByRole("link", { name: "看劇本" })).toHaveAttribute(
      "href", "#/s/new-1");
  });

  it("系統推薦的星號：加入我的關注後重讀排行榜", async () => {
    const { spy } = await renderReady();
    const board = screen.getByRole("region", { name: "系統推薦：Spread" });
    const before = calls(spy, "/api/opportunity/leaderboard").length;
    await userEvent.click(within(board).getByRole("button", { name: "把 EEE 加入我的關注" }));
    await waitFor(() => expect(calls(spy, "/api/opportunity/watchlist", "POST")).toHaveLength(1));
    await waitFor(() => expect(calls(spy, "/api/opportunity/leaderboard").length)
      .toBeGreaterThan(before));
    expect(within(board).getByRole("button", { name: "把 AAA 移出我的關注" }))
      .toHaveAttribute("aria-pressed", "true");
  });

  it("新增股票：按「＋ 新增股票」才出現表單", async () => {
    await renderReady();
    const watch = screen.getByRole("region", { name: "我的關注" });
    expect(within(watch).queryByLabelText("股票代碼或公司名稱")).not.toBeInTheDocument();
    await userEvent.click(within(watch).getByRole("button", { name: "＋ 新增股票" }));
    expect(within(watch).getByLabelText("股票代碼或公司名稱")).toBeInTheDocument();
  });

  it("顯示更多：要下一頁的系統推薦", async () => {
    const board = { ...BOARD, picks: { ...BOARD.picks, boards: Object.fromEntries(
      Object.entries(BOARD.picks.boards).map(([f, b]) => [f, { ...b, total: 15 }])) } };
    const { spy } = await renderReady({ board });
    await userEvent.click(within(screen.getByRole("region", { name: "系統推薦：Spread" }))
      .getByRole("button", { name: /顯示更多/ }));
    await waitFor(() => expect(String(calls(spy, "/api/opportunity/leaderboard").at(-1)![0]))
      .toContain("limit=20"));
  });

  it("分析師資料（進階）收在頁尾，預設不展開、不讀共識清單", async () => {
    const { spy } = await renderReady();
    expect(screen.getByText("分析師資料（進階）")).toBeInTheDocument();
    expect(calls(spy, "/api/opportunity/consensus")).toHaveLength(0);
  });

  it("Normal：導回首頁、不讀排行榜", async () => {
    const spy = mockApi({ role: "normal" });
    render(<OpportunityPage onSaveAsScenario={vi.fn()} />);
    await waitFor(() => expect(window.location.hash).toBe("#/"));
    expect(calls(spy, "/api/opportunity/leaderboard")).toHaveLength(0);
  });
});
