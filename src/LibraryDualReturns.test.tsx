/**
 * V3.5（#483）劇本庫雙策略並列——兩個元件（手機 `CompactScenarioList`、桌面 `ScenarioList`）的行為：
 * 兩類達標報酬同時顯示、點擊切換排序與升降冪、缺失值永遠最後、偏好存在本機且依帳號隔離、排序零請求。
 */
import { render, screen, within } from "@testing-library/react";
import userEvent from "@testing-library/user-event";
import { afterEach, beforeEach, describe, expect, it, vi } from "vitest";

import CompactScenarioList from "./CompactScenarioList";
import ScenarioList from "./ScenarioList";
import sampleRow from "../contracts/scenario_row_sample.json";
import type { FamilyReturn, RefreshFailure, ScenarioSummary } from "./api";
import { _resetCacheForTests } from "./fetchCache";

const NOW = new Date("2026-08-04T10:00:00+00:00");

const ok = (value: number): FamilyReturn => ({ state: "ok", return: value, strategy: "long-call" });
const state = (s: "not_selected" | "not_calculated" | "no_qualifying"): FamilyReturn =>
  ({ state: s, return: null, strategy: null });

function row(symbol: string, call: FamilyReturn, spread: FamilyReturn,
             overrides: Partial<ScenarioSummary> = {}): ScenarioSummary {
  return {
    ...(sampleRow as unknown as ScenarioSummary),
    id: symbol.toLowerCase(), symbol, spot: 100, target_price: 120, target_month: "2028-05",
    latest_analyzed_at: "2026-08-04T09:30:00+00:00", best_return: 1,
    target_anchor: "2028-05-19", days_to_anchor: 653, expired: false,
    analysis_state: "current", strategy_policy: undefined, origin: null, origin_modified: false,
    family_returns: { "single-leg": call, "vertical-spread": spread },
    ...overrides,
  };
}

/** Call/Put 與 Spread 兩類的高低刻意相反，排序鍵換了順序一定跟著變。 */
const ROWS = () => [
  row("AAA", ok(1), ok(9)),
  row("BBB", ok(5), ok(2)),
  row("CCC", state("no_qualifying"), ok(4)),
  row("DDD", ok(3), state("not_selected")),
  row("EEE", state("not_calculated"), state("not_calculated")),
];

let fetchSpy: ReturnType<typeof vi.fn>;
let role: string;

beforeEach(() => {
  role = "normal";
  fetchSpy = vi.fn(async (url: string) => ({
    ok: true, status: 200, headers: new Headers(),
    json: async () => (String(url).includes("/api/auth/status") ? { role } : {}),
  }));
  vi.stubGlobal("fetch", fetchSpy);
});

afterEach(() => {
  vi.unstubAllGlobals();
  localStorage.clear();
});

const noop = () => {};

function listProps(rows: ScenarioSummary[],
                   failures: Record<string, RefreshFailure> = {}) {
  return {
    rows, failures, updatingIds: new Set<string>(), now: NOW,
    onArchive: noop, onEdit: noop, onRetry: noop,
    selectMode: false, selectedIds: new Set<string>(), onToggleSelect: noop,
    onEnterSelectMode: noop, onCancelSelectMode: noop, onConfirmBatchArchive: noop,
  };
}

const symbols = () => screen.getAllByRole("listitem")
  .map((li) => li.querySelector(".compact-symbol")!.textContent);

const cellText = (symbol: string, family: string) => screen.getAllByRole("listitem")
  .find((li) => li.querySelector(".compact-symbol")!.textContent === symbol)!
  .querySelector(`[data-family="${family}"] .ret-value`)!.textContent;

const VARIANTS = [
  {
    name: "手機",
    mount: (rows: ScenarioSummary[], f?: Record<string, RefreshFailure>) =>
      render(<CompactScenarioList {...listProps(rows, f)} />),
    control: (name: RegExp) => screen.getByRole("button", { name }),
    /** 目前排序鍵與方向：分段控制的 aria-pressed＋給螢幕閱讀器的方向字。 */
    active: (name: RegExp) => {
      const b = screen.getByRole("button", { name });
      return b.getAttribute("aria-pressed") === "true" ? b.getAttribute("data-direction") : null;
    },
  },
  {
    name: "電腦",
    mount: (rows: ScenarioSummary[], f?: Record<string, RefreshFailure>) =>
      render(<ScenarioList {...listProps(rows, f)} busy={false} runSummary={null} onRefresh={noop} />),
    control: (name: RegExp) => within(screen.getByRole("columnheader", { name })).getByRole("button"),
    active: (name: RegExp) => {
      const sort = screen.getByRole("columnheader", { name }).getAttribute("aria-sort");
      return sort === "none" ? null : sort === "descending" ? "desc" : "asc";
    },
  },
];

const CALL = /Call \/ Put 報酬/;
const SPREAD = /Spread 報酬/;

describe.each(VARIANTS)("劇本庫雙策略並列（$name）", ({ mount, control, active }) => {
  it("每個劇本同時顯示兩類報酬；沒有數字的狀態照實寫出來，不填 0、不借另一類", () => {
    mount(ROWS());

    expect(cellText("AAA", "single-leg")).toBe("100.0%");
    expect(cellText("AAA", "vertical-spread")).toBe("900.0%");
    expect(cellText("CCC", "single-leg")).toBe("無合格策略");
    expect(cellText("DDD", "vertical-spread")).toBe("未選擇");
    expect(cellText("EEE", "single-leg")).toBe("尚未計算");
  });

  it("預設依 Call / Put 由高到低，缺失值排最後（同為缺失依代號）", () => {
    mount(ROWS());

    expect(active(CALL)).toBe("desc");
    expect(active(SPREAD)).toBeNull();
    expect(symbols()).toEqual(["BBB", "DDD", "AAA", "CCC", "EEE"]);
  });

  it("點另一類改依它由高到低；再點一次改由低到高；缺失值兩個方向都在最後；全程零請求", async () => {
    mount(ROWS());
    await vi.waitFor(() => expect(fetchSpy).toHaveBeenCalled());
    const before = fetchSpy.mock.calls.length;

    await userEvent.click(control(SPREAD));
    expect(active(SPREAD)).toBe("desc");
    expect(symbols()).toEqual(["AAA", "CCC", "BBB", "DDD", "EEE"]);

    await userEvent.click(control(SPREAD));
    expect(active(SPREAD)).toBe("asc");
    expect(symbols()).toEqual(["BBB", "CCC", "AAA", "DDD", "EEE"]);

    expect(fetchSpy.mock.calls.length).toBe(before);
  });

  it("報酬相同時以代號字母序排；已過期沿用既有規則沉底", () => {
    mount([row("ZZZ", ok(2), ok(1)), row("MMM", ok(2), ok(1)),
           row("AAA", ok(9), ok(9), { expired: true })]);

    expect(symbols()).toEqual(["MMM", "ZZZ", "AAA"]);
  });

  it("排序偏好記在本機：重新掛載仍是上次的排序，且不寫任何伺服器設定", async () => {
    const first = mount(ROWS());
    await userEvent.click(control(SPREAD));
    await userEvent.click(control(SPREAD));
    first.unmount();

    mount(ROWS());

    expect(active(SPREAD)).toBe("asc");
    expect(symbols()).toEqual(["BBB", "CCC", "AAA", "DDD", "EEE"]);
    const writes = fetchSpy.mock.calls.filter(([, init]) => init?.method && init.method !== "GET");
    expect(writes).toEqual([]);
  });

  it("偏好依帳號隔離：主帳號（SU／SA）看不到這台裝置匿名使用者的排序", async () => {
    const first = mount(ROWS());
    await userEvent.click(control(SPREAD));
    first.unmount();
    _resetCacheForTests();
    role = "superadmin";

    mount(ROWS());

    await vi.waitFor(() => expect(active(CALL)).toBe("desc"));
    expect(active(SPREAD)).toBeNull();
  });
});

describe("劇本庫雙策略並列：本機儲存裡沒有任何憑證", () => {
  it("排序偏好只含類型、指標、方向", async () => {
    render(<CompactScenarioList {...listProps(ROWS())} />);
    await userEvent.click(screen.getByRole("button", { name: SPREAD }));

    const saved = Object.keys(localStorage).filter((k) => k.startsWith("oc_sort"))
      .filter((k) => k !== "oc_sort_account")
      .map((k) => JSON.parse(localStorage.getItem(k)!));
    expect(saved).toEqual([{ family: "vertical-spread", metric: "return", direction: "desc" }]);
  });
});
