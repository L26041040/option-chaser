import { describe, expect, it } from "vitest";

import { describeAutoFill } from "./autoFill";

describe("describeAutoFill（新增當下的補齊結果，V3.1-T0／#430）", () => {
  it("沒有結果、或全部順利／本來就有資料：不顯示任何提示", () => {
    expect(describeAutoFill(undefined)).toBeNull();
    expect(describeAutoFill({ analyst: { status: "done" }, option: { status: "done" } }))
      .toBeNull();
    expect(describeAutoFill({ analyst: { status: "had" }, option: { status: "had" } }))
      .toBeNull();
  });

  it("失敗：說沒有自動重試，要手動更新", () => {
    expect(describeAutoFill({ analyst: { status: "failed" } }))
      .toBe("分析師資料補齊失敗，沒有自動重試；請稍後手動更新");
  });

  it("冷卻中：說可再試的時間（台灣時間），沒有自動重試", () => {
    const text = describeAutoFill({
      analyst: { status: "cooldown", next_retry_at: "2026-09-28T13:08:20Z" } })!;
    expect(text).toContain("冷卻中");
    expect(text).toContain("21:08");                      // 台灣時間 UTC+8
    expect(text).toContain("沒有自動重試");
  });

  it("今日 CPU 預算用完：標「程式測得 CPU」，說恢復時間與要手動更新", () => {
    const text = describeAutoFill({
      analyst: { status: "daily_cpu_budget", resume_at: "2026-09-29T04:00:00Z" } })!;
    expect(text).toContain("今日程式測得 CPU 預算已用完");
    expect(text).toContain("12:00");
    expect(text).toContain("請手動更新");
    expect(text).not.toMatch(/Vercel/);
  });

  it("沒有平均目標價：照實說無法計算", () => {
    expect(describeAutoFill({ analyst: { status: "done" },
                              option: { status: "unavailable" } }))
      .toBe("選擇權分析無法計算（沒有平均目標價）");
  });

  it("自訂清單：只講新增代號的分析師資料", () => {
    expect(describeAutoFill({ custom_list: { status: "failed" } }))
      .toContain("自訂清單新增代號的分析師資料補齊失敗");
  });
});
