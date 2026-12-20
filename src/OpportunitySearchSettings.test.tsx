/**
 * 分析師頁「掃描設定」面板（OS-02／#391 起是設定頁「機會搜尋」區塊；UX-02／#475 搬進分析師頁）。
 *
 * 守五件事：面板照後端給的值與選項渲染；「恢復預設」真的把那一道門檻存回預設（只動那一道）；
 * 第一道門檻以 PR 輸入、存回原百分位（V2-03／#405，舊值 20 ↔ PR ≥ 80）；「儲存」把四項（兩道門檻、
 * 掃描範圍、自訂清單）送到既有 `PUT /api/settings`、不碰資料來源那兩列、**不帶策略類型與排序**
 * （那兩項點選即存，由分析師頁負責）；後端驗證失敗時照實顯示後端訊息，不顯示「已儲存」。
 */
import { render, screen, waitFor, within } from "@testing-library/react";
import userEvent from "@testing-library/user-event";
import type React from "react";
import { afterEach, describe, expect, it, vi } from "vitest";

import OpportunitySearchSettings from "./OpportunitySearchSettings";
import type { OpportunitySearchSettings as Opp, SettingsView } from "./api";

const DEFAULTS: Opp = {
  universe_id: "sp500",
  custom_symbols: [],
  percentile_max: 20,
  dispersion_max: 10,
  strategies: ["single-leg", "vertical-spread", "butterfly"],
  sort: "return",
};

const SP500_RADIO = "S&P 500 成分股（503 檔，版本 2026-11-08）";

function view(opp: Partial<Opp> = {}): SettingsView {
  return {
    supported_providers: [{ id: "marketdata-app", label: "Market Data App" }],
    market_data: { mode: "custom", provider: "marketdata-app", default_label: "Cboe" },
    historical_iv: { mode: "default", provider: null, default_label: "無" },
    credentials: {},
    market_data_effective: { source: "Cboe", fallback: false, reason: null },
    historical_iv_enabled: false,
    opportunity_search: { ...DEFAULTS, ...opp },
    opportunity_search_options: {
      universes: [
        { id: "sp500", label: "S&P 500 成分股", provisional: false, symbol_count: 503,
          version_date: "2026-11-08" },
        { id: "custom", label: "自訂清單", provisional: false, symbol_count: null,
          version_date: null },
      ],
      strategies: ["single-leg", "vertical-spread", "butterfly"],
      sorts: [{ id: "return", label: "排序甲（後端文字）" },
              { id: "cost", label: "排序乙（後端文字）" },
              { id: "max_loss", label: "排序丙（後端文字）" }],
      custom_symbols_max: 50,
      defaults: DEFAULTS,
    },
    updated_at: null,
  };
}

/** 每次 PUT 依序回 `responses` 的下一個（`Response` 形狀的最小假體）。 */
function mockPut(responses: Array<{ status: number; body: unknown }>) {
  let i = 0;
  const spy = vi.fn(async (_url: string, _init?: RequestInit) => {
    const r = responses[Math.min(i, responses.length - 1)];
    i += 1;
    return {
      ok: r.status < 400, status: r.status, headers: new Headers(),
      json: async () => r.body,
    } as Response;
  });
  vi.stubGlobal("fetch", spy);
  return spy;
}

function putBodies(spy: ReturnType<typeof mockPut>) {
  return spy.mock.calls
    .filter(([url, init]) => url === "/api/settings" && init?.method === "PUT")
    .map(([, init]) => JSON.parse(init!.body as string));
}

function block() {
  return within(screen.getByRole("region", { name: "掃描設定" }));
}

type PanelProps = Partial<React.ComponentProps<typeof OpportunitySearchSettings>>;

/** 面板一律帶齊分析師頁給的屬性（策略類型與排序點選即存，由頁面負責，這裡只驗回呼）。 */
function Panel(props: PanelProps & { view: SettingsView }) {
  return (
    <OpportunitySearchSettings
      open
      onSaved={() => {}}
      family="vertical-spread"
      families={["single-leg", "vertical-spread"]}
      onFamily={() => {}}
      sort="return"
      onSort={() => {}}
      {...props}
    />
  );
}

afterEach(() => {
  vi.unstubAllGlobals();
  vi.restoreAllMocks();
});

describe("渲染", () => {
  it("顯示兩道門檻、掃描股票範圍、策略類型與排序的目前值（第一道門檻以 PR 顯示）", () => {
    render(<Panel view={view({ percentile_max: 35, sort: "cost" })} sort="cost" />);
    const b = block();
    // 已存的原百分位 35 → PR ≥ 65。
    expect(b.getByLabelText("歷史共識排名門檻：PR ≥")).toHaveValue(65);
    expect(b.getByLabelText("分析師分歧率上限（%）")).toHaveValue(10);
    expect(b.getByRole("radio", { name: SP500_RADIO })).toBeChecked();
    // UX-02（#475）：策略類型是單選（不是複選）。
    expect(b.getByRole("radiogroup", { name: "策略類型（單選）" })).toBeInTheDocument();
    expect(b.getByRole("radio", { name: "Spread" })).toBeChecked();
    expect(b.getByRole("radio", { name: "Call / Put" })).not.toBeChecked();
    expect(b.queryByRole("checkbox")).not.toBeInTheDocument();
    expect(b.getByLabelText("排序方式")).toHaveValue("cost");
    expect(b.getAllByRole("button", { name: "恢復預設" })).toHaveLength(2);
  });

  it("排序選項的文字來自後端（與搜尋頁同一份），前端不另寫一份", () => {
    render(<Panel view={view()} onSaved={() => {}} />);
    const select = block().getByLabelText("排序方式");
    expect(within(select).getAllByRole("option").map((o) => o.textContent))
      .toEqual(["排序甲（後端文字）", "排序乙（後端文字）", "排序丙（後端文字）"]);
  });

  it("六項設定都在：策略類型、排序、兩道門檻、掃描範圍、自訂清單（UX-02／#475）", async () => {
    render(<Panel view={view()} />);
    const b = block();
    await userEvent.click(b.getByRole("radio", { name: "自訂清單" }));
    for (const name of ["策略類型（單選）"]) {
      expect(b.getByRole("radiogroup", { name })).toBeInTheDocument();
    }
    for (const label of ["排序方式", "歷史共識排名門檻：PR ≥", "分析師分歧率上限（%）", "Ticker 清單"]) {
      expect(b.getByLabelText(label)).toBeInTheDocument();
    }
    expect(b.getByRole("group", { name: "掃描股票範圍" })).toBeInTheDocument();
  });

  it("只有門檻、母體、策略、排序：沒有任何 Yahoo／API／金鑰設定（LIVE-T5／#401）", async () => {
    const { container } = render(
      <Panel view={view()} onSaved={() => {}} />);
    await userEvent.click(block().getByRole("radio", { name: "自訂清單" }));
    expect(container.textContent).not.toMatch(/Yahoo|API|金鑰|token|資料來源/i);
    // 輸入框只有兩道門檻與自訂 ticker 清單；沒有密碼／金鑰欄位。
    expect(container.querySelectorAll('input[type="password"]')).toHaveLength(0);
    expect(block().getAllByRole("spinbutton")).toHaveLength(2);
    expect(block().getAllByRole("textbox")).toHaveLength(1);
  });

  it("預設收合：`open=false` 時面板掛著但隱藏（草稿不會因收合被清掉）；`open` 才顯示", () => {
    const { rerender } = render(<Panel view={view()} open={false} />);
    expect(document.getElementById("scan-settings")).toHaveAttribute("hidden");
    expect(screen.queryByRole("region", { name: "掃描設定" })).not.toBeInTheDocument();
    rerender(<Panel view={view()} open />);
    expect(document.getElementById("scan-settings")).not.toHaveAttribute("hidden");
    expect(screen.getByRole("region", { name: "掃描設定" })).toBeInTheDocument();
  });

  it("策略類型單選與排序都是點選即套用：只呼叫回呼（由頁面存與重排），不在面板裡送 PUT、也不用按儲存", async () => {
    const spy = mockPut([{ status: 200, body: view() }]);
    const onFamily = vi.fn();
    const onSort = vi.fn();
    render(<Panel view={view()} onFamily={onFamily} onSort={onSort} />);
    const b = block();
    await userEvent.click(b.getByRole("radio", { name: "Call / Put" }));
    expect(onFamily).toHaveBeenCalledWith("single-leg");
    await userEvent.selectOptions(b.getByLabelText("排序方式"), "max_loss");
    expect(onSort).toHaveBeenCalledWith("max_loss");
    expect(putBodies(spy)).toHaveLength(0);
    expect(b.queryByText("有未儲存的修改")).not.toBeInTheDocument();
  });

  it("改了要按「儲存」的欄位就顯示「有未儲存的修改」，存好或改回去後消失；說明儲存不會開始掃描", async () => {
    mockPut([{ status: 200, body: view({ percentile_max: 25 }) }]);
    render(<Panel view={view()} />);
    const b = block();
    expect(b.queryByText("有未儲存的修改")).not.toBeInTheDocument();
    expect(b.getByText(/儲存後只重新讀取排行榜，不會開始掃描/)).toBeInTheDocument();
    const pr = b.getByLabelText("歷史共識排名門檻：PR ≥");
    await userEvent.clear(pr);
    await userEvent.type(pr, "75");
    expect(b.getByText("有未儲存的修改")).toBeInTheDocument();
    await userEvent.clear(pr);
    await userEvent.type(pr, "80");
    expect(b.queryByText("有未儲存的修改")).not.toBeInTheDocument();
  });

  it("選自訂才出現 ticker 清單輸入框", async () => {
    render(<Panel view={view()} onSaved={() => {}} />);
    const b = block();
    expect(b.queryByLabelText("Ticker 清單")).not.toBeInTheDocument();
    await userEvent.click(b.getByRole("radio", { name: "自訂清單" }));
    expect(b.getByLabelText("Ticker 清單")).toBeInTheDocument();
  });
});

describe("恢復預設", () => {
  it("只把那一道門檻存回預設，另一道門檻與資料來源不動", async () => {
    const saved = view({ percentile_max: 20, dispersion_max: 4 });
    const spy = mockPut([{ status: 200, body: saved }]);
    const onSaved = vi.fn();
    render(<Panel view={view({ percentile_max: 35, dispersion_max: 4 })}
                                      onSaved={onSaved} />);
    const b = block();
    const [restorePercentile] = b.getAllByRole("button", { name: "恢復預設" });
    await userEvent.click(restorePercentile);

    await waitFor(() => expect(onSaved).toHaveBeenCalledWith(saved));
    expect(putBodies(spy)).toEqual([{
      market_data: { mode: "custom", provider: "marketdata-app" },
      historical_iv: { mode: "default", provider: null },
      opportunity_search: { percentile_max: 20 },
    }]);
    expect(b.getByLabelText("歷史共識排名門檻：PR ≥")).toHaveValue(80);
    expect(b.getByLabelText("分析師分歧率上限（%）")).toHaveValue(4);
    expect(b.getByRole("status")).toHaveTextContent("已恢復預設（PR ≥ 80）");
  });

  it("恢復預設不會吃掉另一道門檻尚未儲存的修改", async () => {
    mockPut([{ status: 200, body: view({ dispersion_max: 10 }) }]);
    render(<Panel view={view({ dispersion_max: 4 })} onSaved={() => {}} />);
    const b = block();
    const percentile = b.getByLabelText("歷史共識排名門檻：PR ≥");
    await userEvent.clear(percentile);
    await userEvent.type(percentile, "85");
    await userEvent.click(b.getAllByRole("button", { name: "恢復預設" })[1]);

    await waitFor(() => expect(b.getByLabelText("分析師分歧率上限（%）")).toHaveValue(10));
    expect(percentile).toHaveValue(85);
  });
});

describe("儲存", () => {
  it("把四項（兩道門檻、範圍、自訂清單）送到既有 settings API——不帶策略類型與排序；資料來源照已存的值帶上", async () => {
    const spy = mockPut([{ status: 200, body: view() }]);
    const onSaved = vi.fn();
    render(<Panel view={view()} onSaved={onSaved} />);
    const b = block();

    const percentile = b.getByLabelText("歷史共識排名門檻：PR ≥");
    await userEvent.clear(percentile);
    await userEvent.type(percentile, "87");
    await userEvent.click(b.getByRole("radio", { name: "自訂清單" }));
    await userEvent.type(b.getByLabelText("Ticker 清單"), "tsla, aapl\nnvda");
    await userEvent.click(b.getByRole("button", { name: "儲存" }));

    await waitFor(() => expect(onSaved).toHaveBeenCalled());
    expect(putBodies(spy)).toEqual([{
      market_data: { mode: "custom", provider: "marketdata-app" },
      historical_iv: { mode: "default", provider: null },
      opportunity_search: {
        universe_id: "custom",
        custom_symbols: ["TSLA", "AAPL", "NVDA"],
        percentile_max: 13,
        dispersion_max: 10,
      },
    }]);
    expect(b.getByRole("status")).toHaveTextContent("已儲存");
  });

  it("後端驗證失敗時顯示後端訊息，不顯示已儲存", async () => {
    const spy = mockPut([{ status: 422, body: { detail: [{
      type: "value_error", loc: ["body", "opportunity_search", "percentile_max"],
      msg: "Value error, 歷史共識排名門檻必須介於 0 到 100", input: -1 }] } }]);
    const onSaved = vi.fn();
    render(<Panel view={view()} onSaved={onSaved} />);
    const b = block();
    const percentile = b.getByLabelText("歷史共識排名門檻：PR ≥");
    await userEvent.clear(percentile);
    await userEvent.type(percentile, "101");
    await userEvent.click(b.getByRole("button", { name: "儲存" }));
    // PR 101 → 原百分位 −1：超出範圍照樣送出，由後端擋。
    expect(putBodies(spy)[0].opportunity_search.percentile_max).toBe(-1);

    expect(await b.findByRole("alert")).toHaveTextContent("歷史共識排名門檻必須介於 0 到 100");
    expect(b.queryByRole("status")).not.toBeInTheDocument();
    expect(onSaved).not.toHaveBeenCalled();
  });

  it("輸入框清空時照樣送出，由後端判斷並回訊息（前端不自己吞掉）", async () => {
    const spy = mockPut([{ status: 422, body: { detail: [{
      type: "value_error", loc: ["body", "opportunity_search", "dispersion_max"],
      msg: "Value error, 分析師分歧率上限必須是數字", input: "" }] } }]);
    render(<Panel view={view()} onSaved={() => {}} />);
    const b = block();
    await userEvent.clear(b.getByLabelText("分析師分歧率上限（%）"));
    await userEvent.click(b.getByRole("button", { name: "儲存" }));

    expect(await b.findByRole("alert")).toHaveTextContent("分析師分歧率上限必須是數字");
    expect(putBodies(spy)[0].opportunity_search.dispersion_max).toBe("");
  });
});

describe("歷史共識排名門檻：PR 輸入 ↔ 已存的原百分位（V2-03／#405）", () => {
  it("舊值 20 顯示為 PR ≥ 80；沒改就存，送回的仍是 20", async () => {
    const spy = mockPut([{ status: 200, body: view() }]);
    render(<Panel view={view({ percentile_max: 20 })} onSaved={() => {}} />);
    const b = block();
    expect(b.getByLabelText("歷史共識排名門檻：PR ≥")).toHaveValue(80);
    expect(b.getByText(/預設 PR ≥ 80/)).toBeInTheDocument();
    await userEvent.click(b.getByRole("button", { name: "儲存" }));

    await waitFor(() => expect(putBodies(spy)).toHaveLength(1));
    expect(putBodies(spy)[0].opportunity_search.percentile_max).toBe(20);
  });

  it("PR 門檻只收整數：輸入框 step=1；輸入 79.9 時不送出、照實說明", async () => {
    // 畫面上的 PR 向下取整；門檻若可以是小數，「顯示 ≥ 門檻 ⇔ 通過」就不成立。
    const spy = mockPut([{ status: 200, body: view() }]);
    const onSaved = vi.fn();
    render(<Panel view={view()} onSaved={onSaved} />);
    const b = block();
    const pr = b.getByLabelText("歷史共識排名門檻：PR ≥");
    expect(pr).toHaveAttribute("step", "1");
    await userEvent.clear(pr);
    await userEvent.type(pr, "79.9");
    await userEvent.click(b.getByRole("button", { name: "儲存" }));

    expect(await b.findByRole("alert")).toHaveTextContent("PR 門檻必須是整數");
    expect(putBodies(spy)).toHaveLength(0);
    expect(onSaved).not.toHaveBeenCalled();
  });

  it("輸入整數 PR 75 → 存 25", async () => {
    const spy = mockPut([{ status: 200, body: view({ percentile_max: 25 }) }]);
    render(<Panel view={view()} onSaved={() => {}} />);
    const b = block();
    const pr = b.getByLabelText("歷史共識排名門檻：PR ≥");
    await userEvent.clear(pr);
    await userEvent.type(pr, "75");
    await userEvent.click(b.getByRole("button", { name: "儲存" }));

    await waitFor(() => expect(b.getByRole("status")).toHaveTextContent("已儲存"));
    expect(putBodies(spy)[0].opportunity_search.percentile_max).toBe(25);
    expect(pr).toHaveValue(75);
  });

  it("說明文字照既有口徑：60 個月、每月最後一個平日、至少 24 個有效月份", () => {
    render(<Panel view={view()} onSaved={() => {}} />);
    expect(block().getByText(/過去 60 個月.*每月最後一個平日.*24 個有效月份/))
      .toBeInTheDocument();
  });
});

describe("舊後端沒有機會搜尋欄位（回滾期間的過期分頁）", () => {
  it("不渲染、也不讓設定頁崩潰", () => {
    const legacy = { ...view() } as Partial<SettingsView>;
    delete legacy.opportunity_search_options;
    const { container } = render(
      <Panel view={legacy as SettingsView} onSaved={() => {}} />);
    expect(container).toBeEmptyDOMElement();
  });
});

describe("掃描股票範圍（V2-01／#404）", () => {
  it("S&P 500 成分股顯示名稱、檔數與版本日期；自訂清單不顯示檔數", () => {
    render(<Panel view={view()} onSaved={() => {}} />);
    const b = block();
    const group = b.getByRole("group", { name: "掃描股票範圍" });
    expect(within(group).getByRole("radio", { name: SP500_RADIO })).toBeChecked();
    expect(within(group).getByRole("radio", { name: "自訂清單" })).not.toBeChecked();
  });

  it("切到自訂清單、填入股權類別代號後儲存，送出 custom 與清單", async () => {
    const spy = mockPut([{ status: 200, body: view({ universe_id: "custom",
                                                     custom_symbols: ["BRK.B", "GOOG"] }) }]);
    render(<Panel view={view()} onSaved={() => {}} />);
    const b = block();
    await userEvent.click(b.getByRole("radio", { name: "自訂清單" }));
    await userEvent.type(b.getByLabelText("Ticker 清單"), "brk.b goog");
    await userEvent.click(b.getByRole("button", { name: "儲存" }));
    await waitFor(() => expect(putBodies(spy)).toHaveLength(1));
    const sent = putBodies(spy)[0].opportunity_search;
    expect(sent.universe_id).toBe("custom");
    expect(sent.custom_symbols).toEqual(["BRK.B", "GOOG"]);
  });
});
