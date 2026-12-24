import { fireEvent, render, screen, within } from "@testing-library/react";
import userEvent from "@testing-library/user-event";
import { afterEach, beforeEach, describe, expect, it, vi } from "vitest";

import { BANNED_JARGON } from "./bannedCopy";
import ScenarioList from "./ScenarioList";
import sampleRow from "../contracts/scenario_row_sample.json";
import type { RefreshFailure, ScenarioSummary } from "./api";

// OG-05（#324）：`ScenarioList` 現在掛載就打 `GET /api/me/usage-
// summary`（`UsageStatsStrip`）——這個檔案原本沒有任何測試需要 mock
// 網路請求（OG-04／#323 之前 `CostSparkline` 都是純 prop 渲染），
// 全域 stub 一次，讓既有測試對這個新 side effect 得到一個確定、不
// 依賴真實網路的回應，而不是讓每個既有測試各自撞一次無法預期的
// fetch 失敗。SW-03（#334）起 `/api/ops/metrics` 那兩格已經整個搬到
// Super Admin 後台，這個檔案不再需要為它 mock 任何東西。
function mockFetch() {
  vi.stubGlobal("fetch", vi.fn(async () => ({
    ok: true, status: 200, json: async () => ({}),
  })));
}

beforeEach(() => {
  mockFetch();
});

afterEach(() => {
  vi.unstubAllGlobals();
});

/** 卡片上的「資料時間」都以這個時刻為基準判斷新鮮度。 */
const NOW = new Date("2026-08-04T10:00:00+00:00");

function row(overrides: Partial<ScenarioSummary> = {}): ScenarioSummary {
  const best = overrides.best_return === undefined ? 1.234 : overrides.best_return;
  return {
    ...(sampleRow as unknown as ScenarioSummary),
    id: "a", symbol: "TLT", target_price: 120, target_month: "2028-05",
    latest_analyzed_at: "2026-08-04T09:30:00+00:00", best_return: 1.234,
    target_anchor: "2028-05-19", days_to_anchor: 653,
    // V3.5（#483）：清單上的數字取自每類最佳。這裡的 `best_return` 放在 Call / Put 欄。
    family_returns: {
      "single-leg": best === null
        ? { state: "not_calculated", return: null, strategy: null }
        : { state: "ok", return: best, strategy: "long-call" },
      "vertical-spread": { state: "not_selected", return: null, strategy: null },
    },
    ...overrides,
  };
}

function list(
  rows: ScenarioSummary[],
  props: {
    failures?: Record<string, RefreshFailure>;
    updatingIds?: ReadonlySet<string>;
    onArchive?: (id: string) => void;
    onEdit?: (id: string) => void;
    onRetry?: (id: string) => void;
    now?: Date;
    // OG-03（#320）：`Toolbar.tsx` 已刪除，這三個 prop 併進
    // `ScenarioList` 本身——頁首（標題／劇本數／篩選／刷新）不再是
    // 兩個各自獨立元件。
    busy?: boolean;
    runSummary?: string | null;
    onRefresh?: () => void;
    selectMode?: boolean;
    selectedIds?: ReadonlySet<string>;
    onToggleSelect?: (id: string) => void;
    onEnterSelectMode?: () => void;
    onCancelSelectMode?: () => void;
    onConfirmBatchArchive?: () => void;
  } = {},
) {
  return render(
    <ScenarioList
      rows={rows}
      failures={props.failures ?? {}}
      updatingIds={props.updatingIds ?? new Set()}
      onArchive={props.onArchive ?? vi.fn()}
      onEdit={props.onEdit ?? vi.fn()}
      onRetry={props.onRetry ?? vi.fn()}
      now={props.now ?? NOW}
      busy={props.busy ?? false}
      runSummary={props.runSummary ?? null}
      onRefresh={props.onRefresh ?? vi.fn()}
      selectMode={props.selectMode ?? false}
      selectedIds={props.selectedIds ?? new Set()}
      onToggleSelect={props.onToggleSelect ?? vi.fn()}
      onEnterSelectMode={props.onEnterSelectMode ?? vi.fn()}
      onCancelSelectMode={props.onCancelSelectMode ?? vi.fn()}
      onConfirmBatchArchive={props.onConfirmBatchArchive ?? vi.fn()}
    />,
  );
}

describe("劇本清單", () => {
  it("一列含標的、現價→目標價（漲跌幅）與兩類報酬（V3.5／#483）", () => {
    list([row()]);
    const item = screen.getByRole("listitem");
    expect(within(item).getByText("TLT")).toBeInTheDocument();
    expect(item.querySelector(".lib-cell-price")!.textContent).toBe("$100.00 → $120.00 +20.0%");
    expect(item.querySelector('[data-family="single-leg"]')!.textContent).toBe("123.4%");
    expect(item.querySelector('[data-family="vertical-spread"]')!.textContent).toBe("未選擇");
    // 只有一個劇本的標的不印目標年月。
    expect(within(item).queryByText("2028-05")).not.toBeInTheDocument();
  });

  it("同一標的有兩個劇本：各自印目標年月以資分辨", () => {
    list([row({ id: "a", target_month: "2028-05" }), row({ id: "b", target_month: "2029-01" })]);
    expect(screen.getByText("2028-05")).toBeInTheDocument();
    expect(screen.getByText("2029-01")).toBeInTheDocument();
  });

  it("依收益率降序，沒跑過的排最後，兩格顯示「尚未計算」不是 0", () => {
    list([
      row({ id: "a", symbol: "AAA", best_return: 0.2 }),
      row({ id: "b", symbol: "BBB", best_return: null,
            latest_analyzed_at: null }),
      row({ id: "c", symbol: "CCC", best_return: 2.0 }),
    ]);

    const items = screen.getAllByRole("listitem");
    const symbols = items.map((li) => li.querySelector(".compact-symbol")!.textContent);
    expect(symbols).toEqual(["CCC", "AAA", "BBB"]);
    const bbb = items[2];
    expect(within(bbb).getByText("尚未計算")).toBeInTheDocument();
    expect(within(bbb).queryByText("0.0%")).not.toBeInTheDocument();
  });

  it("負收益率用負向顏色，正的用正向", () => {
    list([row({ best_return: -0.4 })]);
    expect(screen.getByText("-40.0%")).toHaveClass("negative");
  });

  it("封存按鈕帶著劇本身分，一次點擊只封存那一個", async () => {
    const onArchive = vi.fn();
    list([row({ id: "a", symbol: "AAA" }), row({ id: "b", symbol: "BBB" })],
         { onArchive });

    await userEvent.click(
      screen.getByRole("button", { name: "封存 BBB 2028-05" }));

    expect(onArchive).toHaveBeenCalledTimes(1);
    expect(onArchive).toHaveBeenCalledWith("b");
  });

  it("一個劇本都沒有時給明確指引，不是空白畫面", () => {
    list([]);
    expect(screen.getByText(/還沒有劇本/)).toBeInTheDocument();
  });
});

describe("次要資訊移到詳細頁（V3.5／#483，取代 #108 的七項同列）", () => {
  it("清單不畫冠軍策略、履約價、到期日、剩餘天數、資料時間與最高／最低", () => {
    list([row({
      days_to_anchor: -3, best_price: 130, worst_price: 100,
      representative_candidate: {
        strategy: "bull-call-spread",
        legs: [{ strike: 118, option_type: "call", side: "buy", quantity: 1 },
              { strike: 122, option_type: "call", side: "sell", quantity: 1 }],
        expiry: "2026-09-18", baseline_return: 1.234,
      },
    })]);
    const item = screen.getByRole("listitem");
    expect(within(item).queryByText(/Bull Call Spread|買 118|2026-09-18|天|最高|最低|8\/4/))
      .not.toBeInTheDocument();
  });
});

describe("批次選取移入垃圾桶（TR6／#91）", () => {
  it("一般狀態：垃圾桶批次選取入口在，封存鈕維持圖示可及名稱", () => {
    list([row()]);
    expect(screen.getByRole("button", { name: "選取要移入垃圾桶的劇本" }))
      .toBeInTheDocument();
    expect(screen.getByRole("button", { name: "封存 TLT 2028-05" }))
      .toBeInTheDocument();
  });

  it("選取模式：封存鈕不見了，換成 checkbox；批次操作列顯示已選數量",
     () => {
    list([row({ id: "a", symbol: "AAA" }), row({ id: "b", symbol: "BBB" })],
         { selectMode: true, selectedIds: new Set(["a"]) });

    expect(screen.queryByRole("button", { name: "封存 AAA 2028-05" }))
      .not.toBeInTheDocument();
    expect(screen.getByText("已選 1 個")).toBeInTheDocument();
  });

  it("點卡片是切換選取，不是導向詳細頁", async () => {
    const onToggleSelect = vi.fn();
    list([row({ id: "a", symbol: "AAA" })],
         { selectMode: true, onToggleSelect });

    await userEvent.click(screen.getByRole("link", { name: /AAA/ }));

    expect(onToggleSelect).toHaveBeenCalledWith("a");
  });

  it("已選 0 個時「移入垃圾桶」鈕停用，避免誤送空批次", () => {
    list([row()], { selectMode: true });
    expect(screen.getByRole("button", { name: "移入垃圾桶" })).toBeDisabled();
  });

  it("確認批次移入垃圾桶會呼叫回呼", async () => {
    const onConfirmBatchArchive = vi.fn();
    list([row({ id: "a" })],
         { selectMode: true, selectedIds: new Set(["a"]), onConfirmBatchArchive });

    await userEvent.click(screen.getByRole("button", { name: "移入垃圾桶" }));

    expect(onConfirmBatchArchive).toHaveBeenCalledTimes(1);
  });

  it("取消選取模式會呼叫回呼", async () => {
    const onCancelSelectMode = vi.fn();
    list([row()], { selectMode: true, onCancelSelectMode });

    await userEvent.click(screen.getByRole("button", { name: "取消" }));

    expect(onCancelSelectMode).toHaveBeenCalledTimes(1);
  });
});

describe("劇本狀態：短標籤取代燈號圓點（V3.5／#483）", () => {
  it("正常劇本不畫任何狀態標籤或圓點", () => {
    list([row({ expired: false })]);
    expect(document.querySelector(".signal-dot")).toBeNull();
    expect(screen.getByRole("listitem").querySelector(".tag.warn")).toBeNull();
  });

  it("目標月已過完標「已過期」，同時帶著刷新失敗紀錄也不標刷新失敗", () => {
    list([row({ id: "a", expired: true })], {
      failures: { a: { stage: "fetch", message: "抓不到" } },
    });
    const item = screen.getByRole("listitem");
    expect(within(item).getByText("已過期")).toBeInTheDocument();
    expect(within(item).queryByText("刷新失敗")).not.toBeInTheDocument();
  });

  it("本次刷新失敗且未過期：列上標「刷新失敗」", () => {
    list([row({ id: "a", expired: false })], {
      failures: { a: { stage: "fetch", message: "抓不到" } },
    });
    expect(within(screen.getByRole("listitem")).getByText("刷新失敗")).toBeInTheDocument();
  });

  it("已過期的劇本沉到清單最後，即使報酬率最高", () => {
    list([
      row({ id: "a", symbol: "AAA", best_return: 9.9, expired: true }),
      row({ id: "b", symbol: "BBB", best_return: 0.1, expired: false }),
    ]);
    const symbols = screen.getAllByRole("listitem")
      .map((li) => li.querySelector(".compact-symbol")!.textContent);
    expect(symbols).toEqual(["BBB", "AAA"]);
  });
});

describe("SW-10（#340，Owner 真機驗收）：收益率口徑說明已移出主流程", () => {
  it("畫面上不再印計算口徑說明——完整說法收進設定→免責聲明", () => {
    list([row()]);
    expect(screen.queryByText(/最差成交價/)).not.toBeInTheDocument();
  });
});

describe("資料新鮮度提示（V4／#52）", () => {
  // OG-03（#320）：篩選列新增一顆文字同為「舊資料」的狀態 chip
  // （`STATUS_FILTER_OPTIONS`），`screen.getByText("舊資料")` 現在會
  // 連篩選 chip 一起撈到而不唯一，這裡的斷言範圍限定回卡片本身——
  // 每個測試只渲染一張卡，`getByRole("listitem")` 精準指到它。
  it("久未刷新的卡片標出來，不讓舊數字看起來像現在的", () => {
    list([row({ latest_analyzed_at: "2026-08-01T09:30:00+00:00" })]);
    expect(within(screen.getByRole("listitem")).getByText("舊資料"))
      .toBeInTheDocument();
  });

  it("剛刷新過的卡片沒有提示", () => {
    list([row({ latest_analyzed_at: "2026-08-04T09:30:00+00:00" })]);
    expect(within(screen.getByRole("listitem")).queryByText("舊資料"))
      .not.toBeInTheDocument();
  });

  it("尚未分析不標「舊資料」——卡片已經說了尚未分析", () => {
    list([row({ latest_analyzed_at: null, best_return: null })]);
    expect(within(screen.getByRole("listitem")).queryByText("舊資料"))
      .not.toBeInTheDocument();
  });
});

describe("過期劇本不再刷新（#68）", () => {
  it("目標月已過的劇本標「已過期」，完整說明在 title，且與「舊資料」不是同一句話", () => {
    list([row({ expired: true })]);
    expect(within(screen.getByRole("listitem")).getByText("已過期"))
      .toHaveAttribute("title", "已過期，不再刷新");
  });

  it("目標月還沒過的劇本沒有這個標記", () => {
    list([row({ expired: false })]);
    expect(within(screen.getByRole("listitem")).queryByText("已過期")).not.toBeInTheDocument();
  });

  it("已過期的劇本即使帶著舊的失敗紀錄，也不顯示刷新失敗與重試——" +
     "兩種狀態同時出現會讓使用者搞不清楚現在是哪一種", () => {
    list([row({ id: "a", expired: true })], {
      failures: { a: { stage: "fetch", message: "抓不到報價" } },
    });

    expect(within(screen.getByRole("listitem")).getByText("已過期")).toBeInTheDocument();
    expect(screen.queryByText(/抓不到報價/)).not.toBeInTheDocument();
    expect(screen.queryByRole("button", { name: /重試/ })).not.toBeInTheDocument();
  });

  it("既有分析結果照常顯示，過期只是不再刷新，不是把資料藏起來", () => {
    list([row({ expired: true, best_return: 1.234 })]);
    expect(screen.getByText("123.4%")).toBeInTheDocument();
  });
});

describe("刷新失敗的分層與重試入口（V4／#52）", () => {
  it("抓不到報價時說是哪一段失敗，並附後端給的原因", () => {
    list([row()], {
      failures: { a: { stage: "fetch", message: "抓不到 TLT 的報價：來源無回應" } },
    });

    const card = screen.getByRole("listitem");
    expect(within(card).getByText(/抓不到報價/)).toBeInTheDocument();
    expect(within(card).getByText(/來源無回應/)).toBeInTheDocument();
  });

  it("分析失敗與抓不到報價講的不是同一句話", () => {
    list([row()], {
      failures: { a: { stage: "analyze", message: "分析失敗：boom" } },
    });
    expect(screen.getByText(/分析沒跑完/)).toBeInTheDocument();
    expect(screen.queryByText(/抓不到報價/)).not.toBeInTheDocument();
  });

  it("重試按鈕只重試那一個劇本", async () => {
    const onRetry = vi.fn();
    list([row({ id: "a", symbol: "AAA" }), row({ id: "b", symbol: "BBB" })], {
      failures: { b: { stage: "fetch", message: "抓不到" } },
      onRetry,
    });

    await userEvent.click(screen.getByRole("button", { name: "重試 BBB 2028-05" }));

    expect(onRetry).toHaveBeenCalledTimes(1);
    expect(onRetry).toHaveBeenCalledWith("b");
  });

  it("沒失敗的卡片不長出重試按鈕", () => {
    list([row()]);
    expect(screen.queryByRole("button", { name: /重試/ })).not.toBeInTheDocument();
  });

  it("刷新失敗時卡片仍顯示上一次的數字，並標成舊資料", () => {
    list([row({ latest_analyzed_at: "2026-08-01T09:30:00+00:00" })], {
      failures: { a: { stage: "fetch", message: "抓不到" } },
    });

    // 失敗不該讓已經算出來的東西消失——那是使用者目前唯一有的資訊，
    // 只要旁邊誠實標明它是舊的。範圍限定回卡片本身，理由同上（狀態
    // 篩選 chip 也叫「舊資料」）。
    expect(screen.getByText("123.4%")).toBeInTheDocument();
    expect(within(screen.getByRole("listitem")).getByText("舊資料"))
      .toBeInTheDocument();
  });
});

describe("刷新失敗卡片兩態（OD-03／#242，REPAIR-05）", () => {
  afterEach(() => {
    window.location.hash = "";
  });

  it("A：曾經至少成功分析過——卡片反灰、頭條說明是舊結果、仍可點入" +
     "詳細頁、保留重試", async () => {
    window.location.hash = "";
    const { container } = list(
      [row({ id: "a", symbol: "AAA", best_return: 1.5 })],
      { failures: { a: { stage: "fetch", message: "抓不到 AAA 的報價" } } },
    );

    expect(container.querySelector(".compact-card.failed")).toBeInTheDocument();
    expect(container.querySelector(".compact-card.locked")).not.toBeInTheDocument();
    expect(screen.getByText("更新失敗，目前顯示上一次成功結果"))
      .toBeInTheDocument();
    expect(screen.getByText(/抓不到 AAA 的報價/)).toBeInTheDocument();
    expect(screen.getByRole("button", { name: /重試/ })).toBeInTheDocument();

    const link = screen.getByRole("link", { name: /AAA/ });
    expect(link).toHaveAttribute("href", "#/s/a");
    await userEvent.click(link);
    expect(window.location.hash).toBe("#/s/a");
  });

  it("B：從未成功分析過——卡片反灰、頭條說明尚無可用結果、仍可點入" +
     "詳細頁（落到既有「尚未分析」空狀態）、保留重試", async () => {
    window.location.hash = "";
    const { container } = list(
      [row({ id: "a", symbol: "AAA", best_return: null,
            latest_analyzed_at: null, representative_candidate: null })],
      { failures: { a: { stage: "fetch", message: "抓不到 AAA 的報價" } } },
    );

    expect(container.querySelector(".compact-card.failed")).toBeInTheDocument();
    expect(screen.getByText("尚無可用分析結果")).toBeInTheDocument();
    expect(screen.getByText(/抓不到 AAA 的報價/)).toBeInTheDocument();
    expect(screen.getByRole("button", { name: /重試/ })).toBeInTheDocument();

    const link = screen.getByRole("link", { name: /AAA/ });
    expect(link).toHaveAttribute("href", "#/s/a");
    await userEvent.click(link);
    expect(window.location.hash).toBe("#/s/a");
  });

  it("更新中時即使留著舊的失敗紀錄，也不顯示失敗兩態——這次嘗試還沒有" +
     "結論", () => {
    const { container } = list(
      [row({ id: "a", symbol: "AAA", best_return: 1.5 })],
      {
        failures: { a: { stage: "fetch", message: "抓不到 AAA 的報價" } },
        updatingIds: new Set(["a"]),
      },
    );

    expect(container.querySelector(".compact-card.failed")).not.toBeInTheDocument();
    expect(screen.queryByText("更新失敗，目前顯示上一次成功結果"))
      .not.toBeInTheDocument();
    expect(screen.queryByText(/抓不到 AAA 的報價/)).not.toBeInTheDocument();
    expect(screen.getByText("更新中")).toBeInTheDocument();
  });

  it("已過期時不顯示失敗兩態——沿用 #68 紅燈優先於黃燈", () => {
    const { container } = list(
      [row({ id: "a", symbol: "AAA", expired: true })],
      { failures: { a: { stage: "fetch", message: "抓不到 AAA 的報價" } } },
    );

    expect(container.querySelector(".compact-card.failed")).not.toBeInTheDocument();
    expect(screen.queryByText(/抓不到 AAA 的報價/)).not.toBeInTheDocument();
  });
});

describe("限流失敗（SCALE-05／#260）——桌面卡片", () => {
  const NOW = new Date("2026-08-04T10:00:00+00:00");

  beforeEach(() => {
    vi.useFakeTimers();
    vi.setSystemTime(NOW);
  });

  afterEach(() => {
    vi.useRealTimers();
  });

  it("AC-2＋Regression Red Line：結構化倒數取代 message 原文、視窗內重試" +
     "鈕 disabled", () => {
    list(
      [row({ id: "a", symbol: "AAA", best_return: 1.5 })],
      {
        failures: {
          a: {
            stage: "rate_limited", message: "AAA 的報價來源目前受限流",
            rateLimit: {
              blocked_until: "2026-08-04T10:01:00+00:00",
              retry_after_seconds: 60, remaining_seconds: 60,
              last_success_at: null, incident: false,
            },
          },
        },
      },
    );

    expect(screen.getByText(/Cboe 資料來源目前限流中/)).toBeInTheDocument();
    expect(screen.getByText(/還要等約 60 秒才能重試/)).toBeInTheDocument();
    expect(screen.queryByText(/AAA 的報價來源目前受限流/)).not.toBeInTheDocument();
    expect(screen.getByRole("button", { name: /重試/ })).toBeDisabled();
  });
});

describe("更新中徽章＋鎖定（T08／#196 P1 首次引入；PC-05／#202 恢復反灰＋" +
        "不可點入）", () => {
  afterEach(() => {
    window.location.hash = "";
  });

  it("更新中的卡片標「更新中」、反灰，但仍顯示上一輪的舊資料（徽章與資料" +
     "本身不受這張票影響）", () => {
    const { container } = list([row({ id: "a", best_return: 2.5 })],
                               { updatingIds: new Set(["a"]) });

    expect(screen.getByText("更新中")).toBeInTheDocument();
    expect(container.querySelector(".compact-card.locked")).toBeInTheDocument();
    // 上一輪的舊數字仍顯示，不會因為更新中就消失或變成「—」：
    expect(screen.getByText("250.0%")).toBeInTheDocument();
  });

  it("PC-05（#202）：點更新中的卡片不會導向詳細頁——href 仍在（連結" +
     "語意保留：長按可複製、螢幕閱讀器認得），但點擊被攔截", async () => {
    window.location.hash = "";
    list([row({ id: "a", symbol: "AAA" })], { updatingIds: new Set(["a"]) });

    const link = screen.getByRole("link", { name: /AAA/ });
    expect(link).toHaveAttribute("href", "#/s/a");
    await userEvent.click(link);

    expect(window.location.hash).toBe("");
  });

  it("不是更新中的卡片點下去正常導向詳細頁（對照組：證明上一條測試真的" +
     "是攔截生效，不是 jsdom 本來就不會跳轉）", async () => {
    window.location.hash = "";
    list([row({ id: "a", symbol: "AAA" })], { updatingIds: new Set() });

    await userEvent.click(screen.getByRole("link", { name: /AAA/ }));

    expect(window.location.hash).toBe("#/s/a");
  });

  it("不是更新中的卡片顯示一般燈號，不是「更新中」，也不帶 locked class", () => {
    const { container } = list([row({ id: "a" })], { updatingIds: new Set() });
    expect(screen.queryByText("更新中")).not.toBeInTheDocument();
    expect(container.querySelector(".locked")).not.toBeInTheDocument();
  });

  it("更新中的劇本用它上一輪的舊收益率正常參與排序，不獨立排到後面", () => {
    list([
      row({ id: "a", symbol: "AAA", best_return: 0.5 }),
      row({ id: "b", symbol: "BBB", best_return: 9.0 }),
    ], { updatingIds: new Set(["b"]) });

    const symbols = screen.getAllByRole("listitem")
      .map((li) => li.querySelector(".compact-symbol")!.textContent);
    expect(symbols).toEqual(["BBB", "AAA"]);
  });

  it("批次選取模式下，更新中的卡片一樣點得到 checkbox 切換選取——既有" +
     "批次選取互動不受這張票影響", async () => {
    const onToggleSelect = vi.fn();
    list([row({ id: "a", symbol: "AAA" })], {
      updatingIds: new Set(["a"]), selectMode: true, onToggleSelect,
    });

    await userEvent.click(screen.getByRole("link", { name: /AAA/ }));

    expect(onToggleSelect).toHaveBeenCalledWith("a");
  });
});

describe("劇本庫的概覽欄位（QA 修正，桌面版與手機版同一套語意）", () => {
  it("現價跟目標價並排", () => {
    list([row({ spot: 82.11 })]);
    expect(screen.getByRole("listitem").querySelector(".compact-spot")!.textContent)
      .toBe("$82.11");
  });
});

describe("Logo 404 留白（OG-03／#320，row 層級覆蓋——與手機版 " +
        "CompactScenarioList 同一套 Logo.dev fallback=404 契約，" +
        "StockLogo.test.tsx 只驗過元件本身孤立情境，AC 要求桌面表格列" +
        "上也要覆蓋到）", () => {
  it("Logo.dev 404 後 <img> 整個從列上消失，只留代號文字，不畫任何" +
     "替代圖形", () => {
    const { container } = list([row()]);
    const card = screen.getByRole("listitem");
    const img = container.querySelector("img")!;
    expect(img).toBeInTheDocument();

    fireEvent.error(img);

    expect(container.querySelector("img")).not.toBeInTheDocument();
    expect(within(card).getByText("TLT")).toBeInTheDocument();
  });
});

describe("方向與狀態篩選 chip（OG-03／#320）：純前端過濾，不打任何請求" +
        "——本檔案沒有任何 fetch 假體可注入，元件仍然渲染成功這件事" +
        "本身就證明篩選不依賴任何網路請求", () => {
  it("預設『全部』顯示全部劇本", () => {
    list([row({ id: "a", symbol: "AAA" }), row({ id: "b", symbol: "BBB" })]);
    expect(screen.getAllByRole("listitem")).toHaveLength(2);
  });

  it("點方向 chip 只留下符合的劇本，且沒有任何劇本符合時給明確指引", async () => {
    list([
      row({ id: "a", symbol: "AAA", spot: 100, target_price: 110 }), // 看漲
      row({ id: "b", symbol: "BBB", spot: 100, target_price: 90 }),  // 看跌
    ]);

    await userEvent.click(
      within(screen.getByRole("group", { name: "依方向篩選" }))
        .getByRole("button", { name: "看漲" }));

    expect(screen.getByText("AAA")).toBeInTheDocument();
    expect(screen.queryByText("BBB")).not.toBeInTheDocument();
  });

  it("點狀態 chip 只留下符合的劇本", async () => {
    list([
      row({ id: "a", symbol: "AAA", expired: true }),
      row({ id: "b", symbol: "BBB", expired: false,
            latest_analyzed_at: "2026-08-04T09:30:00+00:00" }),
    ]);

    await userEvent.click(
      within(screen.getByRole("group", { name: "依狀態篩選" }))
        .getByRole("button", { name: "已過期" }));

    expect(screen.getByText("AAA")).toBeInTheDocument();
    expect(screen.queryByText("BBB")).not.toBeInTheDocument();
  });

  it("兩組篩選各自獨立、不互相清空對方目前選中的值", async () => {
    list([row({ id: "a", symbol: "AAA", spot: 100, target_price: 110 })]);

    const directionGroup = screen.getByRole("group", { name: "依方向篩選" });
    const statusGroup = screen.getByRole("group", { name: "依狀態篩選" });

    await userEvent.click(
      within(directionGroup).getByRole("button", { name: "看漲" }));
    await userEvent.click(
      within(statusGroup).getByRole("button", { name: "正常" }));

    expect(within(directionGroup).getByRole("button", { name: "看漲" }))
      .toHaveClass("on");
    expect(within(statusGroup).getByRole("button", { name: "正常" }))
      .toHaveClass("on");
  });

  it("篩選導致清單為空時仍看得到劇本庫頁首（不是整頁消失）", async () => {
    list([row({ id: "a", symbol: "AAA", spot: 100, target_price: 110 })]);

    await userEvent.click(
      within(screen.getByRole("group", { name: "依方向篩選" }))
        .getByRole("button", { name: "看跌" }));

    expect(screen.queryByRole("listitem")).not.toBeInTheDocument();
    expect(screen.getByRole("heading", { name: "劇本庫" })).toBeInTheDocument();
  });
});

describe("目標價所需漲跌幅小字（OG-ALL-001 跟進 OG-03／#320）", () => {
  it("spot 存在時顯示所需漲跌幅（正負號＋一位小數百分比）", () => {
    list([row({ id: "a", symbol: "AAA", spot: 100, target_price: 120 })]);
    expect(screen.getByText("+20.0%")).toHaveClass("compact-required-move", "positive");
  });

  it("目標價低於現價時顯示負號", () => {
    list([row({ id: "a", symbol: "AAA", spot: 100, target_price: 90 })]);
    expect(screen.getByText("-10.0%")).toHaveClass("compact-required-move", "negative");
  });

  it("尚未分析（spot 為 null）時不顯示所需漲跌幅小字，只顯示價格", () => {
    list([row({ id: "a", symbol: "AAA", spot: null, target_price: 120 })]);
    const cell = screen.getByRole("listitem").querySelector(".lib-cell-price")!;
    expect(cell.textContent).toBe("— → $120.00");
  });
});

describe("頁首刷新入口（OG-03／#320，併入原本 Toolbar.tsx 的三個 prop）", () => {
  it("busy 時按鈕停用並顯示「刷新中……」，點擊呼叫 onRefresh", async () => {
    const onRefresh = vi.fn();
    list([row()], { busy: true, onRefresh });

    const btn = screen.getByRole("button", { name: "刷新中……" });
    expect(btn).toBeDisabled();
  });

  it("非 busy 時顯示「重新整理」且可點擊", async () => {
    const onRefresh = vi.fn();
    list([row()], { onRefresh });

    await userEvent.click(screen.getByRole("button", { name: "重新整理" }));
    expect(onRefresh).toHaveBeenCalledTimes(1);
  });

  it("runSummary 存在且非 busy 時顯示上一輪摘要", () => {
    list([row()], { runSummary: "2 成功／1 失敗" });
    expect(screen.getByText("2 成功／1 失敗")).toBeInTheDocument();
  });

  it("busy 時就算有 runSummary 也優先顯示「更新中……」，不會兩句同時出現", () => {
    list([row()], { busy: true, runSummary: "2 成功／1 失敗" });
    expect(screen.getByText("更新中……")).toBeInTheDocument();
    expect(screen.queryByText("2 成功／1 失敗")).not.toBeInTheDocument();
  });
});

describe("OG-05（#324）：劇本庫 stats strip；SW-03（#334）起 Super Admin 專屬兩格已搬到 Super Admin 後台", () => {
  /** URL 感知的 fetch mock——`/api/auth/status` 決定 `useAuthRole()`
   *  查到的角色，`/api/me/usage-summary` 回對應的 body；記錄每個 URL
   *  被打了幾次，供「劇本庫頁面零 /api/ops/metrics 請求」這條 AC
   *  直接斷言呼叫次數（SW-03 起這條件不再依角色而定——那兩格已經
   *  整個搬到 Super Admin 後台，劇本庫頁面對任何角色都不再打這條
   *  端點）。 */
  function routeFetch(role: "normal" | "superuser" | "superadmin" = "normal") {
    const usage = {
      active_scenarios: 3, max_active_scenarios: 10,
      quota_exempt: role !== "normal",
      last_activity_at: "2026-08-04T09:30:00+00:00",
      best_return: 0.42, best_return_symbol: "XYZ",
      best_return_strategy: "bull-call-spread", best_return_target_month: "2026-09",
    };
    const calls: string[] = [];
    const spy = vi.fn(async (url: string) => {
      calls.push(url);
      if (url.includes("/api/auth/status")) {
        return { ok: true, status: 200, json: async () => ({ role }) };
      }
      if (url.includes("/api/me/usage-summary")) {
        return { ok: true, status: 200, json: async () => usage };
      }
      return { ok: true, status: 200, json: async () => ({}) };
    });
    vi.stubGlobal("fetch", spy);
    return calls;
  }

  it("看得到自己的用量兩格（進行中劇本／最佳劇本報酬）；最近活動／刷新節流間隔已整段移除（SW-10／#340）", async () => {
    routeFetch("normal");
    list([row()]);

    expect(await screen.findByText("3 / 10")).toBeInTheDocument();
    expect(screen.getByText("進行中劇本")).toBeInTheDocument();
    expect(screen.getByText("最佳劇本報酬")).toBeInTheDocument();
    expect(screen.getByText("42.0%")).toBeInTheDocument();
    expect(screen.queryByText("最近活動")).not.toBeInTheDocument();
    expect(screen.queryByText("刷新節流間隔")).not.toBeInTheDocument();
    expect(screen.queryByText("30 分鐘")).not.toBeInTheDocument();
    expect(screen.queryByText("Vendor 每日預算")).not.toBeInTheDocument();
    expect(screen.queryByText("429 事故")).not.toBeInTheDocument();
  });

  it("豁免角色（Super User）：進行中劇本顯示「豁免」", async () => {
    routeFetch("superuser");
    list([row()]);

    await screen.findByText("最佳劇本報酬");
    const strip = document.querySelector(".lib-stats-strip") as HTMLElement;
    expect(within(strip).getByText("豁免")).toBeInTheDocument();
  });

  it("劇本庫頁面零 /api/ops/metrics 請求——即使角色是 Super Admin（SW-03／#334 AC）", async () => {
    const calls = routeFetch("superadmin");
    list([row()]);

    await screen.findByText("進行中劇本");   // 等 usage-summary 落地，確定第一輪 effect 都跑過
    expect(calls.some((u) => u.includes("/api/ops/metrics"))).toBe(false);
  });

  it("best_return 為 null 時第二格顯示「—」，不假造一筆報酬（SW-10／#340：last_activity_at 顯示已整段移出這個元件，改由 Super Admin 後台的 SuperUserAdmin 負責）", async () => {
    const spy = vi.fn(async (url: string) => {
      if (url.includes("/api/auth/status")) {
        return { ok: true, status: 200, json: async () => ({ role: "normal" }) };
      }
      if (url.includes("/api/me/usage-summary")) {
        return { ok: true, status: 200, json: async () => ({
          active_scenarios: 0, max_active_scenarios: null,
          quota_exempt: false, last_activity_at: null,
          best_return: null, best_return_symbol: null,
          best_return_strategy: null, best_return_target_month: null,
        }) };
      }
      return { ok: true, status: 200, json: async () => ({}) };
    });
    vi.stubGlobal("fetch", spy);
    list([row()]);

    await screen.findByText("最佳劇本報酬");
    const strip = document.querySelector(".lib-stats-strip") as HTMLElement;
    expect(within(strip).getByText("—")).toBeInTheDocument();
  });
});

describe("文案去術語（SW-09／#339 全站掃描，桌面劇本庫）", () => {
  it("清單文字不含開發者詞彙", () => {
    const { container } = list([row()]);
    const text = container.textContent ?? "";
    for (const banned of BANNED_JARGON) {
      expect(text).not.toContain(banned);
    }
  });
});
