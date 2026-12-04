/** 執行紀錄面板（V3.1-T5／#422）：唯讀；CPU 標示程式測得、不是 Vercel 用量。 */
import { render, screen } from "@testing-library/react";
import { afterEach, describe, expect, it, vi } from "vitest";

import JobRunsPanel from "./JobRunsPanel";

const CPU = { budget_day: "2026-12-03", budget: 300, used: 41.5, over_budget: 0,
              resume_at: "2026-12-04T05:00:00Z", label: "x" };
const RUN = {
  run_id: "r1", job: "scenario_refresh", trigger: "manual_all", scan_run_id: null, scope: "scenario",
  budget_day: "2026-12-03", started_at: "2026-12-03T15:00:00+00:00",
  finished_at: "2026-12-03T15:00:04+00:00", complete: true, attempted: 3, succeeded: 2, failed: 1,
  skipped: 0, remaining: 2, outcome: "partial", stopped_reason: "group_limit",
  upstream_requests: 5, upstream_detail: { yahoo_options: 5 }, elapsed_seconds: 4, cpu_seconds: 1.25,
  cpu_over_budget: 0,
};

function mock(body: unknown) {
  vi.stubGlobal("fetch", vi.fn(async () => ({ ok: true, status: 200, json: async () => body }) as Response));
}

describe("JobRunsPanel", () => {
  afterEach(() => vi.unstubAllGlobals());

  it("shows the ledger as program-measured CPU, never as Vercel usage", async () => {
    mock({ runs: [RUN], cpu_today: CPU });
    render(<JobRunsPanel />);
    const line = await screen.findByTestId("cpu-ledger");
    expect(line).toHaveTextContent("程式測得 CPU 已用 41.5／300 秒");
    expect(line).toHaveTextContent("非 Vercel 計費用量");
  });

  it("lists a run with job, trigger, counts, result and upstream requests", async () => {
    mock({ runs: [RUN], cpu_today: CPU });
    render(<JobRunsPanel />);
    expect(await screen.findByText("劇本庫刷新")).toBeInTheDocument();
    expect(screen.getByText("手動全部")).toBeInTheDocument();
    expect(screen.getByText(/成功 2、失敗 1、待續 2/)).toBeInTheDocument();
    expect(screen.getByText("部分（group_limit）")).toBeInTheDocument();
    expect(screen.getByText("1.25")).toBeInTheDocument();
  });

  it("says plainly that nothing ran when there are no rows", async () => {
    mock({ runs: [], cpu_today: CPU });
    render(<JobRunsPanel />);
    expect(await screen.findByText(/沒有任何市場資料更新紀錄/)).toBeInTheDocument();
  });

  it("marks an unfinished run and survives a malformed response", async () => {
    mock({ runs: [{ ...RUN, complete: false, finished_at: null, outcome: null }], cpu_today: CPU });
    const { unmount } = render(<JobRunsPanel />);
    expect(await screen.findByText(/未完成/)).toBeInTheDocument();
    unmount();
    mock([]);
    render(<JobRunsPanel />);
    expect(await screen.findByRole("alert")).toHaveTextContent("執行紀錄讀取失敗");
  });
});
