/**
 * 手動全量掃描的文案（V3.1-T8／#425）。釘住：
 * - CPU 用量永遠標明「程式內量測，非 Vercel 計費用量」；
 * - 中斷文案有步驟、原因、可恢復時間，且明說「不會自動繼續」；
 * - 沒有任何「自動」承諾；完成率分開列出，分析師資料沒更新完整時標「暫以現有資料計算」。
 */
import { describe, expect, it } from "vitest";

import type { ScanBudget } from "./api";
import { scanV2, scanView } from "./scanTestKit";
import {
  budgetExhaustedText, budgetText, continueLabel, coolingText, formatElapsed, formatPct,
  interruptText, NO_PROGRESS_LIMIT, progressSignature, progressText, ratesText, shownSignature,
} from "./scanUi";

const budget = (over: Partial<ScanBudget> = {}): ScanBudget => ({
  used: 12.4, budget: 300, over_budget: false, budget_day: "2026-09-28",
  resume_at: null, label: "", ...over,
});

describe("scanUi 文案", () => {
  it("經過時間與百分比", () => {
    expect(formatElapsed(5.9)).toBe("5 秒");
    expect(formatElapsed(125)).toBe("2 分 5 秒");
    expect(formatPct(0.9524)).toBe("95.2%");
    expect(formatPct(null)).toBe("—");
  });

  it("CPU 用量標明是程式內量測、不是 Vercel 計費用量", () => {
    expect(budgetText(budget())).toBe(
      "今日程式測得 CPU 已用 12／300 秒（程式內量測，非 Vercel 計費用量）");
    expect(budgetText(budget())).not.toMatch(/Active CPU/);
  });

  it("預算用盡：保留結果與待辦、顯示可恢復時間、要手動繼續", () => {
    expect(budgetExhaustedText(budget())).toBeNull();
    const text = budgetExhaustedText(budget({ over_budget: true, resume_at: "2026-09-28T16:00:00Z" }))!;
    expect(text).toContain("今日預算已用完");
    expect(text).toContain("已完成的結果與未完成的工作都會保留");
    expect(text).toContain("台灣時間 9/29 00:00 後可恢復");
    expect(text).toContain("請手動繼續");
    // V3.4-A：背景任務在推進時，恢復後自動續跑，不再要使用者手動繼續
    const auto = budgetExhaustedText(budget({ over_budget: true, resume_at: "2026-09-28T16:00:00Z" }), true)!;
    expect(auto).toContain("恢復後會自動續跑");
    expect(auto).not.toContain("手動繼續");
  });

  it("進度句：分析師步驟與選擇權步驟各自的分子分母", () => {
    expect(progressText(scanView())).toBe("步驟 1/5　更新分析師資料：已完成 2／5 檔、失敗 1 檔");
    const options = scanView({ step: "options", step_number: 3, step_label: "取得選擇權資料並計算策略" });
    expect(progressText(options)).toBe(
      "步驟 3/5　取得選擇權資料並計算策略：已處理 2／4 檔（有效分析 1／3）");
  });

  it("「繼續上次掃描（已完成 N／M）」與「刷新全部」是不同的動作", () => {
    expect(continueLabel(scanView())).toBe("繼續上次掃描（已完成 2／5）");
    expect(continueLabel(scanView({ step: "options" }))).toBe("繼續上次掃描（已完成 2／4）");
  });

  it("中斷文案：步驟、原因、可恢復時間、不自動繼續", () => {
    const view = scanView({
      status: "interrupted",
      interrupt: { reason: "daily_cpu", label: "今日程式測得 CPU 預算已用完",
                   resume_at: "2026-09-28T16:00:00Z" },
    });
    const text = interruptText(view)!;
    expect(text).toContain("步驟 1/5「更新分析師資料」");
    expect(text).toContain("今日程式測得 CPU 預算已用完");
    expect(text).toContain("台灣時間 9/29 00:00 後可繼續");
    expect(text).toContain("請手動按「繼續上次掃描」（按下後改由背景接續）");
    expect(interruptText(scanView())).toBeNull();
  });

  it("沒有可恢復時間時照實說「可以繼續」", () => {
    const view = scanView({ status: "interrupted",
      interrupt: { reason: "page_closed", label: "頁面關閉或離開，掃描中斷", resume_at: null } });
    expect(interruptText(view)).toContain("可以繼續");
  });

  it("冷卻中的股票：這次不會重抓、顯示最早可再試時間", () => {
    expect(coolingText(scanView())).toBeNull();
    const text = coolingText(scanView({ cooling: { count: 2, earliest: "2026-09-28T01:15:00Z" } }))!;
    expect(text).toContain("2 檔因近期報價不足正在冷卻中");
    expect(text).toContain("最早台灣時間 9/28 09:15 可再試");
  });

  it("完成率分開列出；分析師資料沒更新完整時選擇權完成率標「暫以現有資料計算」", () => {
    const text = ratesText(scanView().metrics);
    expect(text).toContain("分析師資料更新 40%（2／5）");
    expect(text).toContain("選擇權有效分析 33.3%（1／3），暫以現有資料計算");
    const full = scanView().metrics;
    full.options.provisional = false;
    expect(ratesText(full)).not.toContain("暫以現有資料計算");
  });

  it("沒有任何「自動」措辭（文案不承諾自動重跑）", () => {
    const all = [
      budgetText(budget()), progressText(scanView()), continueLabel(scanView()),
      interruptText(scanView({ status: "interrupted",
        interrupt: { reason: "error", label: "發生錯誤，掃描中斷", resume_at: null } }))!,
    ].join("\n");
    expect(all.replace("不會自動繼續", "")).not.toMatch(/自動/);
  });

  it("進度簽章：這一批有進展就變、沒進展就不變", () => {
    const a = scanView();
    const b = scanView({ metrics: { ...a.metrics, analyst: { ...a.metrics.analyst, done: 3 } } });
    expect(progressSignature(a)).toBe(progressSignature(scanView()));
    expect(progressSignature(a)).not.toBe(progressSignature(b));
    expect(NO_PROGRESS_LIMIT).toBeGreaterThanOrEqual(2);
  });
});

describe("shownSignature（V3.2：排行榜只在「已發布成果」有變時才重讀）", () => {
  const withPub = (c: number, st: number, over = {}) =>
    scanV2({ published: { consensus: c, strategies: st }, ...over });

  it("還沒有任何成果的掃描、開始、中斷，都不改變簽章（跟沒有掃描一樣）", () => {
    expect(shownSignature(null, null)).toBe("");
    expect(shownSignature(withPub(0, 0), null)).toBe("");
    expect(shownSignature(withPub(0, 0, { status: "interrupted" }), null)).toBe("");
    const last = withPub(5, 2, { status: "complete", published_at: "2026-09-28T01:05:00Z" });
    expect(shownSignature(withPub(0, 0), last)).toBe(shownSignature(null, last));      // 新掃描剛開始：看上次完成的
  });

  it("每多發布一檔共識或策略，簽章就變；只是狀態變化（執行中→中斷）不變", () => {
    const a = shownSignature(withPub(1, 0), null);
    expect(shownSignature(withPub(2, 0), null)).not.toBe(a);
    expect(shownSignature(withPub(1, 1), null)).not.toBe(a);
    expect(shownSignature(withPub(1, 0, { status: "interrupted" }), null)).toBe(a);
  });

  it("完成後從「未完成」清單消失（scan=null）、改看上次完成那份：簽章與完成當下相同，不會被誤判成新成果", () => {
    const done = withPub(5, 2, { status: "complete", published_at: "2026-09-28T01:05:00Z",
                                  can_continue: false });
    expect(shownSignature(null, done)).toBe(shownSignature(done, done));
  });
});
