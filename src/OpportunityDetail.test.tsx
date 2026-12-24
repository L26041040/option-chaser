/**
 * V3.3-B（#448）：展開明細、排行榜列與「存成劇本」永遠屬於同一檔、同一個版本、同一個候選。
 *
 * Owner 在正式站看到的驗算內容是兩檔股票的資料拼在一起（各腿來自 COF、成本與損益兩平來自 GOOG；正式庫唯讀反查，
 * 每一筆結果本身都自洽）。展開區的各腿與算式取自同一個驗算物件，所以混用只可能發生在「畫面把不同來源的東西
 * 同時放出來」；這裡釘住所有能造成它的路徑：
 * - 較舊的回應晚到不得蓋掉較新的、也不得出現在別檔下面；
 * - 回來的不是這一檔這個策略類型的明細就丟掉；
 * - 明細版本與主列不同版本時明講「更新中」、不讓存成劇本；
 * - 存成劇本帶著使用者看到的那一份的版本識別；被後端 409 擋下時寫「資料已更新，請重新查看」、重讀、不替換候選。
 */
import { act, render, screen, waitFor, within } from "@testing-library/react";
import userEvent from "@testing-library/user-event";
import { afterEach, describe, expect, it, vi } from "vitest";

import boardSample from "../contracts/opportunity_leaderboard_sample.json";
import detailSample from "../contracts/opportunity_leaderboard_detail_sample.json";
import { ApiError, formatLegs, type LeaderboardBoard, type LeaderboardDetail, type LeaderboardEntry } from "./api";
import OpportunityDetail from "./OpportunityDetail";
import type { RowActions } from "./opportunityText";

const FAMILY = "vertical-spread";
const ENTRY_A = (boardSample as unknown as {
  picks: { boards: Record<string, LeaderboardBoard> } }).picks.boards[FAMILY].entries[0];
const DETAIL_A = detailSample as unknown as LeaderboardDetail;
const ENTRY_B: LeaderboardEntry = { ...ENTRY_A, symbol: "ZZB", computed_at: "2026-09-28T17:00:00Z",
  strategy_snapshot_id: "b".repeat(32), published_snapshot_id: "b".repeat(32) };
const DETAIL_B: LeaderboardDetail = {
  ...DETAIL_A, symbol: "ZZB", computed_at: ENTRY_B.computed_at!, strategy_snapshot_id: "b".repeat(32),
  consensus_detail: { ...DETAIL_A.consensus_detail!, effective: DETAIL_A.consensus_detail!.effective
    .map((e, i) => ({ ...e, firm: `B 券商 ${i + 1}`, analyst_key: `b-${i}` })) } as LeaderboardDetail["consensus_detail"],
  // B 的履約價整體加 500（畫面上「買 612」只可能來自 B；A 是「買 112」）。
  rows: DETAIL_A.rows.map((r) => ({ ...r, symbol: "ZZB", candidate_key: `zzb|${r.candidate_key}`,
    legs: r.legs.map((l) => ({ ...l, strike: l.strike + 500 })),
    verify: r.verify && { ...r.verify, legs: r.verify.legs.map((l) => ({
      ...l, strike: l.strike + 500, contract_symbol: `ZZB${l.contract_symbol.slice(3)}` })) } })),
};

const ok = (body: unknown) =>
  ({ ok: true, status: 200, headers: new Headers(), json: async () => body }) as Response;

interface Pending { symbol: string; resolve: (d: LeaderboardDetail) => void }
/** 每一次明細請求都先攔住，由測試決定哪一個、什麼時候回（忽略中止＝模擬已經在途的回應）。 */
function controlledFetch() {
  const pending: Pending[] = [];
  vi.stubGlobal("fetch", vi.fn((url: string) => {
    const m = String(url).match(/leaderboard\/([^?]+)/);
    if (!m) return Promise.resolve(({ ok: false, status: 404, headers: new Headers(),
                                      json: async () => ({}) }) as Response);
    return new Promise<Response>((resolve) => {
      pending.push({ symbol: decodeURIComponent(m[1]), resolve: (d) => resolve(ok(d)) });
    });
  }));
  return pending;
}

async function othersSaveButtons() {
  await userEvent.click(screen.getByRole("button", { name: /其他合格策略/ }));
  return within(screen.getByRole("table", { name: "其他合格策略" })).getAllByRole("button", { name: /存成劇本/ });
}

const actions = (over: Partial<RowActions> = {}): RowActions => ({ onSave: async () => "sc1", ...over });

afterEach(() => { vi.unstubAllGlobals(); });

describe("較舊的回應不蓋掉較新的、不出現在別檔下面", () => {
  it("同一個元件從 A 換成 B：A 的回應晚到時被丟掉，畫面只有 B 的資料", async () => {
    const pending = controlledFetch();
    const view = render(<OpportunityDetail entry={ENTRY_A} family={FAMILY} actions={actions()} />);
    await waitFor(() => expect(pending).toHaveLength(1));
    view.rerender(<OpportunityDetail entry={ENTRY_B} family={FAMILY} actions={actions()} />);
    await waitFor(() => expect(pending).toHaveLength(2));
    await act(async () => { pending[1].resolve(DETAIL_B); });                // B 先回
    await screen.findByRole("region", { name: "ZZB 展開明細" });
    await act(async () => { pending[0].resolve(DETAIL_A); });                // A 的舊回應晚到
    const region = screen.getByRole("region", { name: "ZZB 展開明細" });
    const text = region.textContent ?? "";
    expect(text).toContain("B 券商 1");                                      // B 的券商資料
    expect(text).not.toContain("Fixture Alpha");                             // A 的舊回應沒有蓋上來
    await userEvent.click(within(region).getByRole("button", { name: /其他合格策略/ }));
    expect(region.textContent).toContain(formatLegs(DETAIL_B.rows[1].legs));  // B 的履約價（A 的整體少 500）
    expect(region.textContent).not.toContain(formatLegs(DETAIL_A.rows[1].legs));
    expect(screen.queryByRole("region", { name: "AAA 展開明細" })).not.toBeInTheDocument();
  });

  it("回來的明細不是這一檔：丟掉、不顯示別檔的各腿與算式", async () => {
    const pending = controlledFetch();
    render(<OpportunityDetail entry={ENTRY_A} family={FAMILY} actions={actions()} />);
    await waitFor(() => expect(pending).toHaveLength(1));
    await act(async () => { pending[0].resolve(DETAIL_B); });                // 後端／快取回了別檔
    expect(await screen.findByRole("alert")).toHaveTextContent("展開明細與這一檔不一致");
    expect(screen.queryByRole("region", { name: /展開明細/ })).not.toBeInTheDocument();
  });

  it("回來的是別的策略類型：同樣丟掉", async () => {
    const pending = controlledFetch();
    render(<OpportunityDetail entry={ENTRY_A} family={FAMILY} actions={actions()} />);
    await waitFor(() => expect(pending).toHaveLength(1));
    await act(async () => { pending[0].resolve({ ...DETAIL_A, family: "single-leg" }); });
    expect(await screen.findByRole("alert")).toHaveTextContent("不一致");
  });
});

describe("明細與主列同版本才當成最新；不同版本明講更新中、先不讓存", () => {
  it("同版本：沒有更新中提示，存成劇本可按", async () => {
    const pending = controlledFetch();
    render(<OpportunityDetail entry={ENTRY_A} family={FAMILY} actions={actions()} />);
    await waitFor(() => expect(pending).toHaveLength(1));
    await act(async () => { pending[0].resolve(DETAIL_A); });
    await screen.findByRole("region", { name: "AAA 展開明細" });
    expect(screen.queryByText(/資料更新中/)).not.toBeInTheDocument();
    expect((await othersSaveButtons())[0]).toBeEnabled();
  });

  it("主列已是新版本、明細還是舊的：顯示更新中、存成劇本停用；新明細回來後恢復", async () => {
    const pending = controlledFetch();
    const view = render(<OpportunityDetail entry={ENTRY_A} family={FAMILY} actions={actions()} />);
    await waitFor(() => expect(pending).toHaveLength(1));
    await act(async () => { pending[0].resolve(DETAIL_A); });
    await screen.findByRole("region", { name: "AAA 展開明細" });
    const newer: LeaderboardEntry = { ...ENTRY_A, computed_at: "2026-09-28T18:00:00Z",
      strategy_snapshot_id: "c".repeat(32) };
    view.rerender(<OpportunityDetail entry={newer} family={FAMILY} actions={actions()} />);
    expect(await screen.findByText(/資料更新中/)).toBeInTheDocument();
    for (const b of await othersSaveButtons()) expect(b).toBeDisabled();
    await waitFor(() => expect(pending).toHaveLength(2));
    await act(async () => {
      pending[1].resolve({ ...DETAIL_A, computed_at: newer.computed_at!,
                           strategy_snapshot_id: newer.strategy_snapshot_id });
    });
    await waitFor(() => expect(screen.queryByText(/資料更新中/)).not.toBeInTheDocument());
    expect(within(screen.getByRole("table", { name: "其他合格策略" }))
      .getAllByRole("button", { name: /存成劇本/ })[0]).toBeEnabled();
  });
});

describe("存成劇本：存的是使用者看到的那一列，版本變了回 409 並請使用者重新查看", () => {
  it("展開後「其他合格策略」裡送出使用者看到的那一列與它的版本識別（computed_at／strategy_snapshot_id）", async () => {
    const pending = controlledFetch();
    const onSave = vi.fn(async () => "sc1");
    render(<OpportunityDetail entry={ENTRY_A} family={FAMILY} actions={actions({ onSave })} />);
    await waitFor(() => expect(pending).toHaveLength(1));
    await act(async () => { pending[0].resolve(DETAIL_A); });
    await screen.findByRole("region", { name: "AAA 展開明細" });
    await userEvent.click((await othersSaveButtons())[0]);
    await waitFor(() => expect(onSave).toHaveBeenCalledTimes(1));
    const [row, version] = onSave.mock.calls[0] as unknown as [{ candidate_key: string }, unknown];
    expect(row.candidate_key).toBe(DETAIL_A.rows[1].candidate_key);          // 被點的那一列（展開後的第一個其他策略）
    expect(version).toEqual({ computed_at: DETAIL_A.computed_at,
                              consensus_snapshot_id: DETAIL_A.strategy_snapshot_id });
  });

  it("「其他合格策略」裡的某一列：送出的就是那一列，不是現在的最佳策略", async () => {
    const pending = controlledFetch();
    const onSave = vi.fn(async () => "sc1");
    render(<OpportunityDetail entry={ENTRY_A} family={FAMILY} actions={actions({ onSave })} />);
    await waitFor(() => expect(pending).toHaveLength(1));
    await act(async () => { pending[0].resolve(DETAIL_A); });
    await screen.findByRole("region", { name: "AAA 展開明細" });
    await userEvent.click(screen.getByRole("button", { name: /其他合格策略/ }));
    const others = within(screen.getByRole("table", { name: "其他合格策略" }));
    const lastRow = DETAIL_A.rows[DETAIL_A.rows.length - 1];
    await userEvent.click(others.getAllByRole("button", { name: /存成劇本/ }).slice(-1)[0]);
    await waitFor(() => expect(onSave).toHaveBeenCalledTimes(1));
    expect((onSave.mock.calls[0] as unknown as [{ candidate_key: string }])[0].candidate_key)
      .toBe(lastRow.candidate_key);
  });

  it("後端回 409（資料已更新）：顯示「資料已更新，請重新查看」、重讀這一檔、頁面也重讀排行榜", async () => {
    const pending = controlledFetch();
    const onStale = vi.fn();
    const onSave = vi.fn(async () => {
      throw new ApiError("資料已更新，請重新查看", "recommendation_changed");
    });
    render(<OpportunityDetail entry={ENTRY_A} family={FAMILY} actions={actions({ onSave, onStale })} />);
    await waitFor(() => expect(pending).toHaveLength(1));
    await act(async () => { pending[0].resolve(DETAIL_A); });
    await screen.findByRole("region", { name: "AAA 展開明細" });
    await userEvent.click((await othersSaveButtons())[0]);
    expect(await screen.findByText("資料已更新，請重新查看")).toBeInTheDocument();
    expect(onStale).toHaveBeenCalledTimes(1);
    await waitFor(() => expect(pending).toHaveLength(2));                    // 重讀了這一檔的明細
    expect(screen.queryByText(/已存成劇本/)).not.toBeInTheDocument();       // 沒有存成別的候選
  });
});

describe("其他合格策略的策略類型切換（#495／D4）", () => {
  const CALLS = DETAIL_A.by_family!["single-leg"].rows;
  const SPREADS = DETAIL_A.by_family!["vertical-spread"].rows;
  const serve = (d: LeaderboardDetail) => {
    const mock = vi.fn(async (_url: string) => ok(d));
    vi.stubGlobal("fetch", mock);
    return mock;
  };
  const openOthers = async () => {
    const bar = await screen.findByRole("button", { name: /其他合格策略/ });
    await userEvent.click(bar);
    const group = screen.getByRole("group", { name: "其他合格策略的策略類型" });
    return { bar, group, pick: (name: string) => within(group).getByRole("button", { name }) };
  };
  const table = () => screen.getByRole("table", { name: "其他合格策略" });

  it("預設是排行榜排序那一類；切到另一類列出它的候選、不發任何請求；存成劇本帶那一列與同一個版本", async () => {
    const fetchMock = serve(DETAIL_A);
    const onSave = vi.fn(async () => "sc1");
    render(<OpportunityDetail entry={ENTRY_A} family={FAMILY} actions={actions({ onSave })} />);
    const { bar, pick } = await openOthers();
    expect(pick("Spread")).toHaveAttribute("aria-pressed", "true");
    expect(table()).toHaveTextContent(formatLegs(SPREADS[1].legs));
    const requests = fetchMock.mock.calls.length;

    await userEvent.click(pick("Call / Put"));
    expect(pick("Call / Put")).toHaveAttribute("aria-pressed", "true");
    expect(table()).toHaveTextContent(formatLegs(CALLS[1].legs));
    expect(table().textContent).not.toContain(formatLegs(SPREADS[1].legs));
    expect(bar).toHaveTextContent(`Call / Put · ${CALLS.length - 1} 組`);
    expect(fetchMock.mock.calls).toHaveLength(requests);

    await userEvent.click(within(table()).getAllByRole("button", { name: /存成劇本/ })[0]);
    expect(onSave).toHaveBeenCalledWith(CALLS[1], {
      computed_at: DETAIL_A.computed_at, consensus_snapshot_id: DETAIL_A.strategy_snapshot_id });
  });

  it("沒選過就跟著排行榜排序；選過之後換排序不會把它切走", async () => {
    serve(DETAIL_A);
    const view = render(<OpportunityDetail entry={ENTRY_A} family={FAMILY} actions={actions()} />);
    const { pick } = await openOthers();
    view.rerender(<OpportunityDetail entry={ENTRY_A} family="single-leg" actions={actions()} />);
    expect(pick("Call / Put")).toHaveAttribute("aria-pressed", "true");
    await userEvent.click(pick("Spread"));
    view.rerender(<OpportunityDetail entry={ENTRY_A} family={FAMILY} actions={actions()} />);
    view.rerender(<OpportunityDetail entry={ENTRY_A} family="single-leg" actions={actions()} />);
    expect(pick("Spread")).toHaveAttribute("aria-pressed", "true");
    expect(table()).toHaveTextContent(formatLegs(SPREADS[1].legs));
  });

  it("另一類沒有合格策略：寫那一類的原因，不是一片空白、也不拿別類的列充數", async () => {
    serve({ ...DETAIL_A, by_family: { ...DETAIL_A.by_family!, "single-leg": {
      rows: [], kept: 0,
      family_status: { code: "no_candidates", label: "沒有合格策略", message: "" } } } });
    render(<OpportunityDetail entry={ENTRY_A} family={FAMILY} actions={actions()} />);
    const { bar, pick } = await openOthers();
    await userEvent.click(pick("Call / Put"));
    expect(bar).toHaveTextContent("Call / Put · 0 組");
    expect(screen.queryByRole("table", { name: "其他合格策略" })).toBeNull();
    expect(bar.closest(".lb-fold")!).toHaveTextContent("沒有合格策略");
  });
});
