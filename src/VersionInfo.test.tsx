import { render, screen, waitFor } from "@testing-library/react";
import { afterEach, describe, expect, it, vi } from "vitest";

import VersionInfo from "./VersionInfo";
import { formatTaiwanDateTime, RELEASE_VERSION, versionRows } from "./version";

afterEach(() => { vi.unstubAllGlobals(); });

const BUILD = { commit: "801b3e3", timeIso: "2026-12-07T18:29:20.000Z" };   // = 台灣 2026/12/08 02:29:20

describe("發布時間格式（台灣時間 UTC+8）", () => {
  it("UTC 轉台灣時間、固定 YYYY/MM/DD HH:mm:ss", () => {
    expect(formatTaiwanDateTime("2026-12-07T18:29:20.000Z")).toBe("2026/12/08 02:29:20");
    expect(formatTaiwanDateTime("2026-09-28T16:00:00Z")).toBe("2026/09/29 00:00:00");   // 午夜是 00，不是 24
  });
  it("讀不懂的時間不顯示", () => {
    expect(formatTaiwanDateTime("")).toBeNull();
    expect(formatTaiwanDateTime("not a date")).toBeNull();
  });
});

describe("versionRows：commit 與發布時間的來源", () => {
  it("後端 commit 與前端建置 commit 相同：顯示後端 commit 與這次建置的時間", () => {
    expect(versionRows("801b3e3", BUILD)).toEqual({
      version: RELEASE_VERSION, commit: "801b3e3", releasedAt: "2026/12/08 02:29:20"});
  });
  it("後端已換版（commit 不同，例如開著舊分頁）：commit 用後端的，不顯示對不上的時間", () => {
    expect(versionRows("abc1234", BUILD)).toEqual({
      version: RELEASE_VERSION, commit: "abc1234", releasedAt: null});
  });
  it("打不到後端：只用前端自己帶的 commit 與建置時間", () => {
    expect(versionRows(null, BUILD)).toEqual({
      version: RELEASE_VERSION, commit: "801b3e3", releasedAt: "2026/12/08 02:29:20"});
  });
  it("沒有部署資訊（本機開發）：commit 與時間都不顯示、不編造", () => {
    expect(versionRows(null, { commit: "", timeIso: "2026-12-07T18:29:20.000Z" })).toEqual({
      version: RELEASE_VERSION, commit: null, releasedAt: null});
  });
});

describe("VersionInfo 元件", () => {
  it("注入的資料直接顯示三列，不打任何請求", () => {
    const fetchMock = vi.fn();
    vi.stubGlobal("fetch", fetchMock);
    render(<VersionInfo rows={versionRows("801b3e3", BUILD)} />);
    const region = screen.getByRole("region", { name: "版本資訊" });
    expect(region).toHaveTextContent("版本：V3.1");
    expect(region).toHaveTextContent("Commit：801b3e3");
    expect(region).toHaveTextContent("發布時間：2026/12/08 02:29:20（台灣時間 UTC+8）");
    expect(fetchMock).not.toHaveBeenCalled();
  });

  it("沒有注入：打一次 /api/health，commit 取後端回報的", async () => {
    const fetchMock = vi.fn().mockResolvedValue({
      ok: true, json: async () => ({ status: "ok", backend: { commit: "801b3e3", env: "production" } })});
    vi.stubGlobal("fetch", fetchMock);
    render(<VersionInfo />);
    await waitFor(() => expect(screen.getByRole("region", { name: "版本資訊" }))
      .toHaveTextContent("Commit：801b3e3"));
    expect(fetchMock).toHaveBeenCalledTimes(1);
    expect(fetchMock.mock.calls[0][0]).toBe("/api/health");
  });

  it("health 失敗：不丟錯、維持前端自己帶的值（沒有就顯示 —）", async () => {
    vi.stubGlobal("fetch", vi.fn().mockRejectedValue(new Error("offline")));
    render(<VersionInfo />);
    const region = screen.getByRole("region", { name: "版本資訊" });
    expect(region).toHaveTextContent("版本：V3.1");
    await waitFor(() => expect(region).toHaveTextContent("Commit："));
  });
});
