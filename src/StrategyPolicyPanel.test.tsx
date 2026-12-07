/**
 * 策略管理（V3.1-T1／#421）：Super Admin 的全域策略政策面板。
 * 儲存只是存設定；被鎖定的 Butterfly 不能打開。
 */
import { render, screen, waitFor } from "@testing-library/react";
import userEvent from "@testing-library/user-event";
import { afterEach, beforeEach, describe, expect, it, vi } from "vitest";

import StrategyPolicyPanel from "./StrategyPolicyPanel";
import { resetStrategyPolicyForTest } from "./strategyPolicy";

const POLICY = {
  catalog: [
    { id: "single-leg", label: "Single Leg", subtypes: ["long-call", "long-put"], locked: false, locked_reason: null },
    { id: "vertical-spread", label: "Vertical Spread", subtypes: ["bull-call-spread", "bear-put-spread"], locked: false, locked_reason: null },
    { id: "butterfly", label: "Butterfly", subtypes: ["call-fly", "put-fly"], locked: true, locked_reason: "需先完成正確性驗收" },
  ],
  enabled: ["single-leg", "vertical-spread"],
  default: ["single-leg", "vertical-spread"],
  updated_at: null,
};

describe("StrategyPolicyPanel", () => {
  let calls: { url: string; init?: RequestInit }[];
  beforeEach(() => {
    resetStrategyPolicyForTest();
    calls = [];
    vi.stubGlobal("fetch", vi.fn(async (url: string, init?: RequestInit) => {
      calls.push({ url: String(url), init });
      if (init?.method === "PUT") {
        const body = JSON.parse(String(init.body));
        return { ok: true, status: 200, json: async () => ({ ...POLICY, enabled: body.enabled }) } as Response;
      }
      return { ok: true, status: 200, json: async () => POLICY } as Response;
    }));
  });
  afterEach(() => vi.unstubAllGlobals());

  it("lists the catalog, shows Butterfly as locked and disabled", async () => {
    render(<StrategyPolicyPanel />);
    const fly = await screen.findByRole("checkbox", { name: /Butterfly/ });
    expect(fly).toBeDisabled();
    expect(fly).not.toBeChecked();
    expect(screen.getByText(/需先完成正確性驗收/)).toBeInTheDocument();
    expect(screen.getByRole("checkbox", { name: /Single Leg/ })).toBeChecked();
  });

  it("saves the narrowed set with one PUT and nothing else", async () => {
    const user = userEvent.setup();
    render(<StrategyPolicyPanel />);
    await user.click(await screen.findByRole("checkbox", { name: /Vertical Spread/ }));
    await user.click(screen.getByRole("button", { name: "儲存" }));
    await waitFor(() => expect(calls.filter((c) => c.init?.method === "PUT")).toHaveLength(1));
    const put = calls.find((c) => c.init?.method === "PUT")!;
    expect(put.url).toBe("/api/superuser/strategy-policy");
    expect(JSON.parse(String(put.init!.body))).toEqual({ enabled: ["single-leg"] });
    // no market-data or analysis endpoint is touched by saving a policy
    expect(calls.every((c) => c.url.includes("strategy-policy"))).toBe(true);
  });

  it("cannot save an empty selection", async () => {
    const user = userEvent.setup();
    render(<StrategyPolicyPanel />);
    await user.click(await screen.findByRole("checkbox", { name: /Single Leg/ }));
    await user.click(screen.getByRole("checkbox", { name: /Vertical Spread/ }));
    expect(screen.getByRole("button", { name: "儲存" })).toBeDisabled();
  });
});
