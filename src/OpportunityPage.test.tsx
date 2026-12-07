/**
 * 機會頁（V3-05／#414）：打開就是選擇權機會排行榜。
 *
 * 釘住（#414 票面、#159 設計與 Owner/GPT 七項修訂）：
 * - 沒有任何需要先按才會計算的按鈕；「我的關注」在上、「系統推薦」在下。
 * - 勾選的策略類型各自一張排行榜，不混排；勾選存回設定。
 * - 列上一眼看到 E1 八項（V3.1-T16／#437 取代 #414「列上沒有 PR」）：現價→平均目標價（漲跌幅）、
 *   分歧率、集中度 PR、有效券商數、最佳策略＋實際到期日、條件收益率；成本與最大損失以每口為主。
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

  it("列上一眼看到 E1 八項（#437）；成本與最大損失以每口為主", async () => {
    await renderReady();
    const board = screen.getByRole("region", { name: "系統推薦：Spread" });
    const row = within(board).getAllByRole("listitem")[0];
    const best = BOARD.picks.boards["vertical-spread"].entries[0].best!;
    expect(row).toHaveTextContent("AAA");
    // 現價 → 平均目標價（目標漲跌幅）
    expect(row).toHaveTextContent(/\$[\d,.]+ → \$[\d,.]+（[+−-]?[\d.]+%）/);
    const line = within(row).getByLabelText("共識指標");
    expect(line).toHaveTextContent(/分歧率 \d+\.\d%/);
    expect(line).toHaveTextContent(/集中度 PR\d+/);
    expect(line).toHaveTextContent(/約\d+%的有效月份更集中/);      // 比較對象一定寫出來（sr-only）
    expect(line).toHaveTextContent(`${best.consensus.n_analysts} 家券商`);
    expect(line.textContent).not.toMatch(/前 \d+%/);
    expect(row).toHaveTextContent(`到期 ${best.expiry}`);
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
    expect(eee).toHaveTextContent("沒有自動重試");
  });

  it("其他狀態各有清楚的文字", async () => {
    const entry = BOARD.picks.boards["vertical-spread"].entries[1];
    const statuses = ["queued", "pending", "needs_reanalysis", "quote_insufficient",
                      "no_candidates", "unavailable"] as const;
    const board = { ...BOARD, picks: { ...BOARD.picks, boards: { ...BOARD.picks.boards,
      "vertical-spread": { ...BOARD.picks.boards["vertical-spread"], entries: statuses.map((status, i) => ({
        ...entry, symbol: `S${i}`, status, error: null, best: null })) } } } };
    await renderReady({ board });
    const rows = within(screen.getByRole("region", { name: "系統推薦：Spread" }))
      .getAllByRole("listitem");
    expect(rows.map((r) => r.querySelector(".lb-chip")?.textContent)).toEqual(
      ["計算中", "待計算", "待重新分析", "報價不足", "沒有合格策略", "無法計算"]);
    expect(rows[0]).toHaveTextContent("尚未分析：還沒有結果，更新後才會出現");
    expect(rows[1]).toHaveTextContent("只符合你的個人條件，還沒有結果");
    expect(rows[2]).toHaveTextContent("目標價、目標月份或啟用的策略類型已變，需手動更新");
    expect(rows[3]).toHaveTextContent("選擇權報價不足，這次沒有分析（不是沒有策略）");
    expect(rows[5]).toHaveTextContent("沒有平均目標價");
    // 沒有「過期」這個狀態，也沒有任何「會自動出現／會自動重試」的說法
    for (const r of rows) expect(r.textContent).not.toMatch(/過期|會自動/);
  });

  describe("資料時間與新舊標示（V3.1-T2／#423）", () => {
    const FIRST = BOARD.picks.boards["vertical-spread"].entries[0];
    const withEntry = (patch: Record<string, unknown>, top: Record<string, unknown> = {}) => ({
      ...BOARD, ...top, picks: { ...BOARD.picks, boards: { ...BOARD.picks.boards,
        "vertical-spread": { ...BOARD.picks.boards["vertical-spread"],
          entries: [{ ...FIRST, ...patch }] } } } }) as unknown as LeaderboardResponse;
    const TIMES = { target_published_latest: "2026-09-20", target_published_median: "2026-09-01",
                    spot_time: "2026-09-28T14:58:30+00:00", option_quote_time: null as string | null,
                    fetched_at: "2026-09-28T14:59:00+00:00", computed_at: "2026-09-28T15:00:00Z" };
    const row = () => within(screen.getByRole("region", { name: "系統推薦：Spread" }))
      .getAllByRole("listitem")[0];

    it("選擇權報價時間未知：列上標「抓取 …／選擇權報價時間未知」，不宣稱最新，股票現價時間只標在股價旁",
       async () => {
      await renderReady({ board: withEntry({ times: TIMES, recency: "unknown" }) });
      expect(row()).toHaveTextContent(/抓取 .*／選擇權報價時間未知/);
      expect(row()).toHaveTextContent("上次抓取結果（選擇權報價時間未知）");
      // 股票現價時間只在股價旁（title），不出現在選擇權結果的標籤上
      expect(row().querySelector(".lb-price")?.getAttribute("title")).toMatch(/^股票現價時間 /);
      expect(row().querySelector(".lb-times")?.textContent).not.toMatch(/股票現價/);
    });

    it("報價時間已知：列上標選擇權報價時間；休市時是「上次有效結果」，較舊是「資料時間較舊」；"
       + "最新（市場開著、屬目前時段）不加註", async () => {
      const known = { ...TIMES, option_quote_time: "2026-09-28T14:45:00+00:00" };
      await renderReady({ board: withEntry({ times: known, recency: "last_valid" }) });
      expect(row()).toHaveTextContent(/選擇權報價 .*\/?/);
      expect(row()).toHaveTextContent("上次有效結果（選擇權報價時間");
      expect(row().textContent).not.toContain("選擇權報價時間未知");
    });

    it("資料時間較舊只是標籤（沒有任何刷新動作）", async () => {
      const known = { ...TIMES, option_quote_time: "2026-09-20T19:00:00+00:00" };
      const { spy } = await renderReady({ board: withEntry({ times: known, recency: "older" }) });
      expect(row()).toHaveTextContent("資料時間較舊（選擇權報價時間");
      expect(calls(spy, "/api/opportunity/search", "POST")).toHaveLength(0);
    });

    it("最新時段的結果不加新舊註記", async () => {
      const known = { ...TIMES, option_quote_time: "2026-09-28T14:45:00+00:00" };
      await renderReady({ board: withEntry({ times: known, recency: "latest_session" }) });
      expect(row().querySelector(".lb-recency")).toBeNull();
    });

    it("更新失敗／報價不足：舊結果照常顯示，另標「最近嘗試…」", async () => {
      await renderReady({ board: withEntry({
        times: TIMES, recency: "unknown",
        last_attempt: { at: "2026-09-28T16:00:00Z", status: "quote_insufficient",
                        error: "報價不足", next_retry_at: "2026-09-28T16:15:00Z" } }) });
      expect(row()).toHaveTextContent("最近嘗試於");
      expect(row()).toHaveTextContent("因選擇權報價不足沒有更新（沿用上次結果）");
      expect(row()).toHaveTextContent("之後可再試");
      expect(row().querySelector(".lb-return")).not.toBeNull();    // 舊結果還在
    });

    it("更新失敗：標「最近嘗試失敗於…：原因」，同樣沿用舊結果", async () => {
      await renderReady({ board: withEntry({
        times: TIMES, last_attempt: { at: "2026-09-28T16:00:00Z", status: "failed",
                                      error: "上游暫時失敗", next_retry_at: null } }) });
      expect(row()).toHaveTextContent("最近嘗試失敗於");
      expect(row()).toHaveTextContent("上游暫時失敗（沿用上次結果）");
      expect(row().querySelector(".lb-return")).not.toBeNull();
    });

    it("休市：頁首說明顯示的是上次抓取的結果、不會自動更新", async () => {
      await renderReady({ board: withEntry({}, { market_open: false }) });
      expect(screen.getByText(/美股目前休市：顯示的是上次抓取的結果，不會自動更新/))
        .toBeInTheDocument();
      expect(screen.getByText(/不會寫成「沒有策略」/)).toBeInTheDocument();
    });

    it("展開區：五種時間各自標示名稱，選擇權報價時間未知照實說", async () => {
      await renderReady();
      const board = screen.getByRole("region", { name: "系統推薦：Spread" });
      await userEvent.click(within(board).getByRole("button", { name: /展開 AAA/ }));
      const times = await within(board).findByLabelText("資料時間");
      for (const label of ["分析師目標價發布時間", "股票現價時間", "選擇權報價時間",
                           "資料抓取時間", "分析完成時間"]) {
        expect(within(times).getByText(label)).toBeInTheDocument();
      }
      expect(times).toHaveTextContent("選擇權報價時間未知");
      expect(board.textContent).not.toContain("報價日期");
    });
  });

  it("展開：引擎已分析的合格策略（顯示／保留數）與共識明細，不稱「全部策略」", async () => {
    await renderReady();
    const board = screen.getByRole("region", { name: "系統推薦：Spread" });
    await userEvent.click(within(board).getByRole("button", { name: /展開 AAA/ }));
    expect(await within(board).findByText(/引擎已分析的合格策略（顯示 10／保留 10）/))
      .toBeInTheDocument();
    expect(board.textContent).not.toContain("全部策略");
    expect(within(board).getByText("分析師資料來源")).toBeInTheDocument();
    // V3.1-T16（#437）：個別券商、Yahoo 對照與 60 個月 Trend Chart 直接在第一層——沒有
    // 「完整共識資料」按鈕，也不另打共識明細端點（同一個回應、同一個已發布版本）。
    expect(within(board).queryByRole("button", { name: /完整共識資料/ })).not.toBeInTheDocument();
    const panel = within(board).getByRole("region", { name: "AAA 共識明細" });
    expect(within(panel).getByRole("list", { name: /^有效目標價/ })).toBeInTheDocument();
    expect(within(panel).getByText("分析師分歧率（標準差 ÷ 平均）")).toBeInTheDocument();
    expect(panel.querySelector(".opp-pr-sentence")?.textContent)
      .toMatch(/^目前共識比自身歷史約\d+%的有效月份更集中。$|^有效月份不足/);
    expect(within(panel).getByRole("img", { name: /60 個月分析師分歧率走勢/ })).toBeInTheDocument();
    expect(panel.textContent).not.toMatch(/前 \d+%/);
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

  it("存成劇本：只指名被點的那一列（#433），原地顯示已存成劇本與連結", async () => {
    const onSave = vi.fn(async () => ({ id: "new-1" }));
    await renderReady({}, onSave);
    const board = screen.getByRole("region", { name: "系統推薦：Spread" });
    await userEvent.click(within(board).getAllByRole("button", { name: /存成劇本$/ })[0]);
    // V3.1-T12（#433）：只指名哪一列；原始推薦由後端從已發布結果原樣保存。
    const best = BOARD.picks.boards["vertical-spread"].entries[0].best!;
    expect(onSave).toHaveBeenCalledWith({
      symbol: best.symbol, family: best.family, candidate_key: best.candidate_key });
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

  it("加入關注的補齊期間顯示「補齊中」（統一狀態目錄的資料面），補齊完成後消失", async () => {
    const { spy } = await renderReady();
    const original = spy.getMockImplementation()!;
    let release: () => void = () => undefined;
    const gate = new Promise<void>((resolve) => { release = resolve; });
    spy.mockImplementation(async (url: string, init?: RequestInit) => {
      if (String(url).startsWith("/api/opportunity/watchlist") && init?.method === "POST") {
        await gate;
      }
      return original(url, init);
    });
    const board = screen.getByRole("region", { name: "系統推薦：Spread" });
    await userEvent.click(within(board).getByRole("button", { name: "把 EEE 加入我的關注" }));
    expect(await screen.findByText(/補齊中：正在補齊 EEE 的資料/)).toBeInTheDocument();
    release();
    await waitFor(() => expect(screen.queryByText(/補齊中/)).not.toBeInTheDocument());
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
