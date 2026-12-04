/**
 * 五種時間的顯示文案（V3.1-T2／#423）：各自標示名稱、不互相冒充；選擇權報價時間未知照實說。
 */
import { describe, expect, it } from "vitest";

import type { DataTimes } from "./api";
import {
  OPTION_QUOTE_UNKNOWN, formatInstant, lastAttemptText, recencyLabel, rowTimeLabel,
  spotTitle, timeRows,
} from "./dataTimes";

const T: DataTimes = {
  target_published_latest: "2026-12-01", target_published_median: "2026-11-10",
  spot_time: "2026-12-04T20:55:00+00:00", option_quote_time: null,
  fetched_at: "2026-12-04T21:00:00+00:00", computed_at: "2026-12-04T21:00:09Z",
};

describe("五種時間", () => {
  it("列上標籤：抓取時間＋選擇權報價時間未知；不含股票現價時間", () => {
    const label = rowTimeLabel(T)!;
    expect(label).toMatch(/^抓取 .+／選擇權報價時間未知$/);
    expect(label).not.toContain("股票現價");
    expect(rowTimeLabel({ ...T, fetched_at: null })).toBeNull();
  });

  it("選擇權報價時間已知才顯示它，且標示的是選擇權報價", () => {
    const label = rowTimeLabel({ ...T, option_quote_time: "2026-12-04T20:50:00+00:00" })!;
    expect(label).toMatch(/^抓取 .+／選擇權報價 .+$/);
    expect(label).not.toContain(OPTION_QUOTE_UNKNOWN);
  });

  it("股票現價時間只標在股價旁，沒有就不標、也不拿別的時間頂替", () => {
    expect(spotTitle(T)).toMatch(/^股票現價時間 /);
    expect(spotTitle({ ...T, spot_time: null })).toBeUndefined();
  });

  it("展開區五種時間各自一列、各自名稱；沒有值的照實說", () => {
    const rows = timeRows(T);
    expect(rows.map((r) => r.label)).toEqual([
      "分析師目標價發布時間", "股票現價時間", "選擇權報價時間", "資料抓取時間", "分析完成時間"]);
    expect(rows[0].value).toBe("最新 2026-12-01／中位數 2026-11-10");
    expect(rows[2].value).toBe(OPTION_QUOTE_UNKNOWN);
    const empty = timeRows({ target_published_latest: null, target_published_median: null,
                             spot_time: null, option_quote_time: null, fetched_at: null,
                             computed_at: null });
    expect(empty.map((r) => r.value)).toEqual(["—", "—", OPTION_QUOTE_UNKNOWN, "—", "—"]);
  });

  it("日期型字串原樣、時間戳換成台灣時間、看不懂的原樣", () => {
    expect(formatInstant("2026-12-01")).toBe("2026-12-01");
    expect(formatInstant("2026-12-04T21:00:00+00:00")).toBe("12/5 05:00");   // 台灣 UTC+8
    expect(formatInstant("not a time")).toBe("not a time");
    expect(formatInstant(null)).toBe("—");
  });
});

describe("新舊標示（只依選擇權報價時間）", () => {
  const known: DataTimes = { ...T, option_quote_time: "2026-12-04T20:50:00+00:00" };

  it("報價時間未知：不宣稱最新、也不宣稱屬於最近時段，附抓取時間", () => {
    const label = recencyLabel("unknown", T)!;
    expect(label).toContain(`上次抓取結果（${OPTION_QUOTE_UNKNOWN}）`);
    expect(label).toContain("抓取 ");
    expect(label).not.toMatch(/最新|上次有效/);
  });

  it("休市看最近時段的結果是「上次有效結果」，更舊的是「資料時間較舊」，最新不加註", () => {
    expect(recencyLabel("last_valid", known)).toMatch(/^上次有效結果（選擇權報價時間 .+）$/);
    expect(recencyLabel("older", known)).toMatch(/^資料時間較舊（選擇權報價時間 .+）$/);
    expect(recencyLabel("latest_session", known)).toBeNull();
  });
});

describe("最近一次沒有成功的嘗試", () => {
  it("失敗：最近嘗試失敗於…，沿用上次結果", () => {
    const text = lastAttemptText({ at: "2026-12-04T21:30:00Z", status: "failed",
                                   error: "上游暫時失敗", next_retry_at: null })!;
    expect(text).toMatch(/^最近嘗試失敗於 .+：上游暫時失敗（沿用上次結果）$/);
  });

  it("報價不足：不是失敗也不是沒有策略，說明可再試的時間", () => {
    const text = lastAttemptText({ at: "2026-12-04T21:30:00Z", status: "quote_insufficient",
                                   error: "報價不足", next_retry_at: "2026-12-04T21:45:00Z" })!;
    expect(text).toContain("因選擇權報價不足沒有更新（沿用上次結果）");
    expect(text).toContain("之後可再試");
    expect(text).not.toContain("失敗");
  });

  it("沒有嘗試失敗就沒有這一行", () => {
    expect(lastAttemptText(null)).toBeNull();
  });
});
