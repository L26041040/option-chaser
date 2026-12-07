/** 全域策略政策的前端來源（V3.1-T1／#421）。 */
import { render, screen, waitFor } from "@testing-library/react";
import { afterEach, beforeEach, describe, expect, it, vi } from "vitest";

import { resetStrategyPolicyForTest, setStrategyPolicy, useEnabledFamilies } from "./strategyPolicy";

function Probe() {
  return <p data-testid="families">{useEnabledFamilies().join(",")}</p>;
}

describe("useEnabledFamilies", () => {
  beforeEach(() => resetStrategyPolicyForTest());
  afterEach(() => vi.unstubAllGlobals());

  it("starts from the safe default (never Butterfly) and adopts the server policy", async () => {
    vi.stubGlobal("fetch", vi.fn(async () => ({
      ok: true, status: 200,
      json: async () => ({ catalog: [], enabled: ["vertical-spread"], default: [], updated_at: null }),
    } as Response)));
    render(<Probe />);
    expect(screen.getByTestId("families").textContent).toBe("single-leg,vertical-spread");
    await waitFor(() => expect(screen.getByTestId("families").textContent).toBe("vertical-spread"));
  });

  it("keeps the safe default when the policy request fails", async () => {
    vi.stubGlobal("fetch", vi.fn(async () => { throw new Error("down"); }));
    render(<Probe />);
    await new Promise((r) => setTimeout(r, 10));
    expect(screen.getByTestId("families").textContent).toBe("single-leg,vertical-spread");
  });

  it("fetches once per session however many components mount", async () => {
    const spy = vi.fn(async () => ({
      ok: true, status: 200,
      json: async () => ({ catalog: [], enabled: ["single-leg"], default: [], updated_at: null }),
    } as Response));
    vi.stubGlobal("fetch", spy);
    render(<><Probe /><Probe /></>);
    await waitFor(() => expect(screen.getAllByTestId("families")[0].textContent).toBe("single-leg"));
    expect(spy).toHaveBeenCalledTimes(1);
  });

  it("updates every reader immediately when the policy is set", async () => {
    vi.stubGlobal("fetch", vi.fn(async () => { throw new Error("down"); }));
    render(<Probe />);
    setStrategyPolicy({ catalog: [], enabled: ["single-leg"], default: [], updated_at: null });
    await waitFor(() => expect(screen.getByTestId("families").textContent).toBe("single-leg"));
  });
});
