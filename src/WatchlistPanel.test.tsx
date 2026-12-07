import { render, screen, waitFor, within } from "@testing-library/react";
import userEvent from "@testing-library/user-event";
import { afterEach, describe, expect, it, vi } from "vitest";

import WatchlistPanel, { watchStatus } from "./WatchlistPanel";
import type { WatchlistItem, WatchlistResponse } from "./api";

const SOURCE = { configured: true, name: "yahoo-udh", is_fixture: false };

function item(symbol: string, extra: Partial<WatchlistItem> = {}): WatchlistItem {
  return { symbol, added_at: "2026-11-30T01:00:00Z", name: null, in_sp500: false,
           in_refresh_scope: true, consensus: null, ...extra };
}

function res(status: number, body: unknown) {
  return new Response(JSON.stringify(body), {
    status, headers: { "Content-Type": "application/json" } });
}

function mock(initial: WatchlistItem[]) {
  let items = [...initial];
  const view = (): WatchlistResponse => ({ items, limit: 30, source: SOURCE });
  const spy = vi.fn(async (url: string, init?: RequestInit) => {
    const u = String(url);
    if (u.startsWith("/api/opportunity/watchlist/suggest")) {
      return res(200, { items: [{ symbol: "NVDA", name: "Nvidia", in_sp500: true }] });
    }
    if (u === "/api/opportunity/watchlist" && init?.method === "POST") {
      const { symbol } = JSON.parse(String(init.body));
      if (symbol === "BAD") {
        return res(400, { detail: { code: "invalid_symbol", message: "「BAD」不是有效的美股代碼" } });
      }
      items = [...items, item(symbol.toUpperCase())];
      return res(201, view());
    }
    if (u.startsWith("/api/opportunity/watchlist/") && init?.method === "DELETE") {
      const symbol = decodeURIComponent(u.split("/").pop() ?? "");
      items = items.filter((i) => i.symbol !== symbol);
      return res(200, view());
    }
    if (u === "/api/opportunity/watchlist") return res(200, view());
    return res(404, { detail: "not mocked" });
  });
  vi.stubGlobal("fetch", spy);
  return spy;
}

afterEach(() => {
  vi.unstubAllGlobals();
});

describe("WatchlistPanel（V3-02／#411）", () => {
  it("沒有關注時說明怎麼用；加入後立刻出現，不需要重新整理", async () => {
    mock([]);
    render(<WatchlistPanel />);
    expect(await screen.findByText(/加入你想追的股票/)).toBeInTheDocument();
    await userEvent.type(screen.getByLabelText("股票代碼或公司名稱"), "nvo");
    await userEvent.click(screen.getByRole("button", { name: "加入" }));
    const list = await screen.findByRole("list");
    expect(within(list).getByText("NVO")).toBeInTheDocument();
    expect(screen.getByText(/1／30 檔/)).toBeInTheDocument();
  });

  it("點建議直接加入；格式錯誤顯示後端訊息", async () => {
    mock([]);
    render(<WatchlistPanel />);
    const input = await screen.findByLabelText("股票代碼或公司名稱");
    await userEvent.type(input, "nvd");
    await userEvent.click(await screen.findByRole("button", { name: /NVDA/ }));
    await waitFor(() => expect(screen.getByText("NVDA")).toBeInTheDocument());
    await userEvent.type(input, "BAD");
    await userEvent.click(screen.getByRole("button", { name: "加入" }));
    expect(await screen.findByRole("alert")).toHaveTextContent("不是有效的美股代碼");
  });

  it("移除後從清單消失", async () => {
    mock([item("AAPL", { name: "Apple Inc.", in_sp500: true })]);
    render(<WatchlistPanel />);
    await userEvent.click(await screen.findByRole("button", { name: "把 AAPL 移出我的關注" }));
    await waitFor(() => expect(screen.queryByText("AAPL")).not.toBeInTheDocument());
  });
});

describe("watchStatus", () => {
  it("把資料狀態說成白話", () => {
    expect(watchStatus(item("X"), true).text).toBe("尚無資料：請按「刷新我的關注」更新");
    expect(watchStatus(item("X", { in_refresh_scope: false }), true).tone).toBe("error");
    expect(watchStatus(item("X"), false).text).toBe("尚未設定分析師資料來源");
    const failed = item("X", { consensus: { status: "source_error",
      reasons: ["source_error: 回應缺少 upgradeDowngradeHistory"] } as never });
    expect(watchStatus(failed, true)).toEqual(
      { text: "無法處理：回應缺少 upgradeDowngradeHistory", tone: "error" });
    const ok = item("X", { consensus: { status: "ok", as_of: "2026-11-29", reasons: [] } as never });
    expect(watchStatus(ok, true)).toEqual({ text: "分析師資料 2026-11-29", tone: "ok" });
  });
});
