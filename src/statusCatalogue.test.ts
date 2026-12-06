/**
 * 統一狀態目錄的前後端對齊（V3.1-T9／#428）：
 * - 代碼集合與後端 `contracts/status_catalogue.json` 完全相同，文案逐字相同；
 * - 每個狀態文案互不重複、不為空；
 * - 「待計算、計算中、計算逾時、報價不足、計算失敗、無法計算、待重新分析」不算有效完成；
 * - 畫面各處（排行榜標籤、獨立原因、掃描完整度標示、補齊、選擇權報價時間）取的是同一份文案。
 */
import { describe, expect, it } from "vitest";

import catalogue from "../contracts/status_catalogue.json";
import { describeAutoFill } from "./autoFill";
import { OPTION_QUOTE_UNKNOWN } from "./dataTimes";
import { FAMILY_STATUS_TEXT, STATUS_LABELS } from "./Leaderboard";
import { BANNER_TITLES } from "./scanUi";
import { STATUS_LABEL, statusLabel, type StatusCode } from "./statusCatalogue";

const backend = catalogue.statuses as { code: string; group: string; label: string;
                                        valid: boolean | null }[];

describe("統一狀態目錄", () => {
  it("代碼集合與後端契約完全相同", () => {
    expect(Object.keys(STATUS_LABEL).sort()).toEqual(backend.map((s) => s.code).sort());
  });

  it("每個代碼的文案與後端逐字相同，且互不重複、不為空", () => {
    for (const s of backend) {
      expect(statusLabel(s.code as StatusCode), s.code).toBe(s.label);
      expect(s.label.trim()).not.toBe("");
    }
    expect(new Set(backend.map((s) => s.label)).size).toBe(backend.length);
  });

  it("六個分組都有狀態，分組名與後端一致", () => {
    expect(catalogue.groups).toEqual(["data", "compute", "result", "scan", "publish", "time"]);
    for (const g of catalogue.groups) {
      expect(backend.some((s) => s.group === g), g).toBe(true);
    }
  });

  it("不算有效完成的狀態（沿用 #423 的旗標）", () => {
    const invalid = backend.filter((s) => s.valid === false).map((s) => s.code).sort();
    // V3.1-T13（#434）：部分完成（可看、不排名）同樣不算有效完成。
    expect(invalid).toEqual(["failed", "needs_reanalysis", "partial", "pending", "queued",
                             "quote_insufficient", "timed_out", "unavailable"].sort());
    const valid = backend.filter((s) => s.valid === true).map((s) => s.code).sort();
    expect(valid).toEqual(["direction_unclear", "done", "expiry_insufficient", "no_candidates",
                           "no_profitable_strategy"].sort());
  });

  it("畫面各處取同一份文案：排行榜標籤、獨立原因、發布標示、選擇權報價時間", () => {
    for (const [code, text] of Object.entries(STATUS_LABELS)) {
      expect(text, code).toBe(STATUS_LABEL[code as StatusCode]);
    }
    for (const [code, v] of Object.entries(FAMILY_STATUS_TEXT)) {
      expect(v.label, code).toBe(STATUS_LABEL[code as StatusCode]);
    }
    expect(BANNER_TITLES).toEqual({ complete: "完整結果", partial: "部分結果", incomplete: "不完整" });
    expect(OPTION_QUOTE_UNKNOWN).toBe(STATUS_LABEL.option_quote_time_unknown);
  });

  it("「計算逾時」與「沒有合格策略」是兩句不同的話", () => {
    expect(FAMILY_STATUS_TEXT.timed_out.label).toBe("計算逾時");
    expect(FAMILY_STATUS_TEXT.timed_out.sentence).toContain("不是沒有合格策略");
    expect(FAMILY_STATUS_TEXT.timed_out.label).not.toBe(FAMILY_STATUS_TEXT.no_candidates.label);
  });

  it("補齊失敗的說明含「補齊失敗」（資料面可達）", () => {
    const text = describeAutoFill({ option: { status: "failed" } })!;
    expect(text).toContain(STATUS_LABEL.fill_failed);
    const cooling = describeAutoFill({ option: { status: "cooldown",
      next_retry_at: "2026-09-28T02:00:00Z" } })!;
    expect(cooling).toContain(STATUS_LABEL.fill_failed);
  });
});
