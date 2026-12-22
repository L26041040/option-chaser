import { describe, expect, it } from "vitest";

import sampleRow from "../contracts/scenario_row_sample.json";
import type { RateLimitInfo, RefreshFailure, ScenarioSummary } from "./api";
import {
  STALE_AFTER_HOURS,
  cardFailureHeadline,
  cardFailureVariant,
  deriveDirectionTag,
  directionTagClass,
  directionTagLabel,
  failureLabel,
  filterScenarios,
  formatDaysLeft,
  formatReturn,
  formatRunSummary,
  hasPriceRange,
  hasResult,
  isRetryDisabledByRateLimit,
  isStale,
  moneyOrDash,
  rateLimitCountdownText,
  rateLimitDetailText,
  rateLimitHeadline,
  rateLimitRemainingSeconds,
  requiredMovePct,
  returnBarWidthPct,
  scenarioRowDomId,
  scenarioSignal,
  scenarioStatusCategory,
  signalLabel,
  sortScenarios,
} from "./scenarios";

// 形狀取自前後端共用的契約樣本；後端改欄位時後端的
// `test_scenario_row_sample_matches_the_live_list_response` 會先紅。
const base = sampleRow as unknown as ScenarioSummary;

function row(id: string, best_return: number | null): ScenarioSummary {
  return {
    ...base,
    id, symbol: "TLT",
    created_at: `2026-08-0${id}T00:00:00+00:00`,
    latest_analyzed_at: best_return === null ? null : "2026-08-04T00:00:00+00:00",
    best_return,
    // V3.5（#483）：清單排序取自每類最佳（預設 Call / Put 欄）。
    family_returns: {
      "single-leg": best_return === null
        ? { state: "not_calculated", return: null, strategy: null }
        : { state: "ok", return: best_return, strategy: "long-call" },
    },
  };
}

describe("劇本清單排序", () => {
  it("依最新收益率降序", () => {
    const sorted = sortScenarios([row("1", 0.5), row("2", 2.5), row("3", 1.0)]);
    expect(sorted.map((r) => r.id)).toEqual(["2", "3", "1"]);
  });

  it("還沒跑過的排最後，不是當成 0", () => {
    // 若把 null 當 0，未分析的劇本會插在虧損劇本前面，憑空得到名次。
    const sorted = sortScenarios([row("1", null), row("2", -0.3), row("3", 0.1)]);
    expect(sorted.map((r) => r.id)).toEqual(["3", "2", "1"]);
  });

  it("同樣沒跑過時維持傳入順序（後端的建立順序）", () => {
    const sorted = sortScenarios([row("1", null), row("2", null), row("3", 0.1)]);
    expect(sorted.map((r) => r.id)).toEqual(["3", "1", "2"]);
  });

  it("不就地改動傳入的陣列", () => {
    const input = [row("1", 0.1), row("2", 0.9)];
    sortScenarios(input);
    expect(input.map((r) => r.id)).toEqual(["1", "2"]);
  });
});

describe("紅燈沉底（MVP-v2／#77、#80）", () => {
  it("已過期的劇本一律排在未過期的之後，即使報酬率更高", () => {
    const sorted = sortScenarios([
      { ...row("1", 9.9), expired: true },
      { ...row("2", 0.1), expired: false },
    ]);
    expect(sorted.map((r) => r.id)).toEqual(["2", "1"]);
  });

  it("多個紅燈劇本之間仍依報酬率降序，不是隨意順序", () => {
    const sorted = sortScenarios([
      { ...row("1", 0.5), expired: true },
      { ...row("2", 2.0), expired: false },
      { ...row("3", 3.0), expired: true },
    ]);
    expect(sorted.map((r) => r.id)).toEqual(["2", "3", "1"]);
  });

  it("紅燈組內未跑過的一樣沉到紅燈組的最後", () => {
    const sorted = sortScenarios([
      { ...row("1", null), expired: true },
      { ...row("2", 1.0), expired: true },
      { ...row("3", 5.0), expired: false },
    ]);
    expect(sorted.map((r) => r.id)).toEqual(["3", "2", "1"]);
  });
});

describe("劇本級燈號（MVP-v2／#77、#80，附錄 A12）", () => {
  it("目標月已過完 → 紅燈，優先於是否有刷新失敗", () => {
    const expired = { ...row("1", 1.0), expired: true };
    expect(scenarioSignal(expired, undefined)).toBe("red");
    expect(scenarioSignal(
      expired, { stage: "fetch", message: "抓不到" })).toBe("red");
  });

  it("本次刷新失敗且未過期 → 黃燈", () => {
    const active = { ...row("1", 1.0), expired: false };
    expect(scenarioSignal(
      active, { stage: "fetch", message: "抓不到" })).toBe("yellow");
  });

  it("其餘（含尚未分析）→ 綠燈", () => {
    const active = { ...row("1", 1.0), expired: false };
    expect(scenarioSignal(active, undefined)).toBe("green");
    const neverRun = { ...row("1", null), expired: false };
    expect(scenarioSignal(neverRun, undefined)).toBe("green");
  });

  it("三種燈號各有一句不同的可及文字，不是空字串", () => {
    const labels = [signalLabel("red"), signalLabel("yellow"),
                    signalLabel("green")];
    expect(new Set(labels).size).toBe(3);
    labels.forEach((l) => expect(l).toBeTruthy());
  });
});

describe("卡片格式", () => {
  it("沒跑過顯示「—」而不是 0%", () => {
    expect(formatReturn(null)).toBe("—");
    expect(formatReturn(0)).toBe("0.0%");
  });

  it("負收益率如實顯示", () => {
    expect(formatReturn(-0.325)).toBe("-32.5%");
  });

  it("已過期說成過期幾天，不夾到 0", () => {
    expect(formatDaysLeft(12)).toBe("12 天");
    expect(formatDaysLeft(0)).toBe("0 天");
    expect(formatDaysLeft(-5)).toBe("已過期 5 天");
  });
});

describe("資料新鮮度（V4／#52）", () => {
  const at = "2026-08-04T12:00:00+00:00";
  const hoursLater = (h: number) =>
    new Date(Date.parse(at) + h * 3_600_000);

  it("剛刷新過的不算舊", () => {
    expect(isStale(at, hoursLater(1))).toBe(false);
  });

  it("超過門檻就算舊——卡片上的數字不該讓人以為是現在的", () => {
    expect(isStale(at, hoursLater(STALE_AFTER_HOURS + 1))).toBe(true);
  });

  it("剛好在門檻上還算新鮮，跨過去才算舊", () => {
    expect(isStale(at, hoursLater(STALE_AFTER_HOURS))).toBe(false);
  });

  it("尚未分析不算「舊」——卡片已經說了「尚未分析」，那是另一回事", () => {
    expect(isStale(null, hoursLater(999))).toBe(false);
  });

  it("讀不懂的時間戳當成可疑，不當成新鮮", () => {
    expect(isStale("not-a-timestamp", hoursLater(0))).toBe(true);
  });
});

describe("刷新失敗分層（V4／#52）", () => {
  it("抓不到報價與分析失敗說的不是同一句話", () => {
    expect(failureLabel("fetch")).not.toBe(failureLabel("analyze"));
    expect(failureLabel("fetch")).not.toBe(failureLabel("params"));
  });

  it("後端沒給分層時仍說得出一句話，不是空白", () => {
    expect(failureLabel(null)).toBeTruthy();
  });

  it("垃圾桶擋點（TR1／#88）有自己的說法，不是通用的刷新失敗", () => {
    expect(failureLabel("archived")).not.toBe(failureLabel(null));
    expect(failureLabel("archived")).toContain("垃圾桶");
  });

  it("限流有自己的說法（SCALE-05／#260），不是通用的刷新失敗", () => {
    expect(failureLabel("rate_limited")).not.toBe(failureLabel(null));
    expect(failureLabel("rate_limited")).toContain("限流");
  });

  it("全站預算用盡有自己的說法（PB-06／#299），且與限流不是同一句話", () => {
    expect(failureLabel("vendor_budget_exhausted")).not.toBe(failureLabel(null));
    expect(failureLabel("vendor_budget_exhausted")).not.toBe(
      failureLabel("rate_limited"));
  });
});

describe("限流可見度（SCALE-05／#260）", () => {
  const rl = (over: Partial<RateLimitInfo> = {}): RateLimitInfo => ({
    blocked_until: "2026-09-06T12:01:00+00:00",
    retry_after_seconds: 45, remaining_seconds: 60,
    last_success_at: null, incident: false, ...over,
  });

  describe("rateLimitRemainingSeconds：以絕對時間點為準，不是遞減的本地計數", () => {
    it("還沒到期時回傳正確的剩餘秒數（無條件進位）", () => {
      const now = Date.parse("2026-09-06T12:00:00+00:00");
      const deadline = "2026-09-06T12:00:30.400+00:00";
      expect(rateLimitRemainingSeconds(deadline, now)).toBe(31);
    });

    it("已經過期時回傳 0，不是負數", () => {
      const now = Date.parse("2026-09-06T12:05:00+00:00");
      const deadline = "2026-09-06T12:00:00+00:00";
      expect(rateLimitRemainingSeconds(deadline, now)).toBe(0);
    });

    it("同一個 nowMs 重複呼叫得到同一個答案——rerender 不會讓它自己跳動", () => {
      const now = Date.parse("2026-09-06T12:00:00+00:00");
      const deadline = "2026-09-06T12:00:10+00:00";
      const a = rateLimitRemainingSeconds(deadline, now);
      const b = rateLimitRemainingSeconds(deadline, now);
      expect(a).toBe(b);
      expect(a).toBe(10);
    });

    it("讀不懂的時間字串視同已到期，不讓重試鈕永久鎖住", () => {
      expect(rateLimitRemainingSeconds("not-a-date", Date.now())).toBe(0);
    });
  });

  describe("rateLimitCountdownText：倒數句", () => {
    it("還有秒數時講「還要等」", () => {
      expect(rateLimitCountdownText(30)).toContain("30");
      expect(rateLimitCountdownText(30)).not.toBe(rateLimitCountdownText(5));
    });

    it("歸零時講「可以重試了」，不是顯示「0 秒」", () => {
      expect(rateLimitCountdownText(0)).not.toContain("0");
      expect(rateLimitCountdownText(0)).toContain("重試");
    });
  });

  describe("rateLimitHeadline／rateLimitDetailText：持續性事故用不同文案", () => {
    it("偶發限流與持續性事故是兩句不同的話，都指名 Cboe", () => {
      expect(rateLimitHeadline(false)).not.toBe(rateLimitHeadline(true));
      expect(rateLimitHeadline(false)).toContain("Cboe");
      expect(rateLimitHeadline(true)).toContain("Cboe");
    });

    it("詳情句同時含 headline 與倒數，兩者可各自獨立變化", () => {
      const text = rateLimitDetailText(rl({ incident: true }), 12);
      expect(text).toContain(rateLimitHeadline(true));
      expect(text).toContain("12");
    });
  });

  describe("isRetryDisabledByRateLimit：Regression Red Line——不允許視窗內 retry storm", () => {
    it("限流失敗、倒數尚未歸零 → disabled", () => {
      const failure = { stage: "rate_limited" as const, message: "x", rateLimit: rl() };
      expect(isRetryDisabledByRateLimit(failure, 5)).toBe(true);
    });

    it("限流失敗、倒數已經歸零 → 不再 disabled（AC-3：到期後可重新嘗試）", () => {
      const failure = { stage: "rate_limited" as const, message: "x", rateLimit: rl() };
      expect(isRetryDisabledByRateLimit(failure, 0)).toBe(false);
    });

    it("非限流失敗一律不受影響，隨時可按", () => {
      const failure = { stage: "fetch" as const, message: "x" };
      expect(isRetryDisabledByRateLimit(failure, 999)).toBe(false);
    });

    it("沒有失敗（undefined）不受影響", () => {
      expect(isRetryDisabledByRateLimit(undefined, 999)).toBe(false);
    });
  });
});

describe("劇本庫卡片的價格欄位（QA 修正）", () => {
  it("沒有值時顯示破折號，不是 0", () => {
    expect(moneyOrDash(null)).toBe("—");
    expect(moneyOrDash(undefined)).toBe("—");
    expect(moneyOrDash(82.11)).toBe("$82.11");
  });

  it("兩端都沒填就不畫區間那一行——compact row 的密度不該被空資料吃掉", () => {
    expect(hasPriceRange({ best_price: null, worst_price: null })).toBe(false);
    expect(hasPriceRange({ best_price: 120, worst_price: null })).toBe(true);
    expect(hasPriceRange({ best_price: null, worst_price: 100 })).toBe(true);
    expect(hasPriceRange({ best_price: 120, worst_price: 100 })).toBe(true);
  });
});

describe("更新中的劇本照樣參與排序（T08／#196 P1，取代 #136 partitionByLock）", () => {
  it("正在更新的劇本用它上一輪的舊報酬正常排序，不獨立排到後面", () => {
    // B 正在更新、舊收益率 9.0 遠高於 A（0.5）——它照樣排在最前面，因為
    // `sortScenarios` 根本不知道、也不需要知道誰在更新中（P1：更新中
    // 只是徽章顯示，不是排序輸入）。
    const rows = [row("1", 0.5), row("2", 9.0)];
    expect(sortScenarios(rows).map((r) => r.id)).toEqual(["2", "1"]);
  });
});

describe("刷新失敗卡片兩態（OD-03／#242，REPAIR-05）", () => {
  const F = { stage: "fetch" as const, message: "抓不到報價" };

  it("曾經至少成功分析過（best_return 非 null）＋有失敗＋未更新中＋" +
     "未過期 → known", () => {
    const known = { ...row("1", 1.2), expired: false };
    expect(hasResult(known)).toBe(true);
    expect(cardFailureVariant(known, F, false)).toBe("known");
  });

  it("從未成功分析過（best_return 為 null）＋有失敗＋未更新中＋" +
     "未過期 → unknown", () => {
    const neverRun = { ...row("1", null), expired: false };
    expect(hasResult(neverRun)).toBe(false);
    expect(cardFailureVariant(neverRun, F, false)).toBe("unknown");
  });

  it("正在更新中——不論曾不曾成功過，一律不顯示失敗狀態（updating 與" +
     "failure 是兩個獨立 state，不得混用）", () => {
    const known = { ...row("1", 1.2), expired: false };
    const neverRun = { ...row("2", null), expired: false };
    expect(cardFailureVariant(known, F, true)).toBeNull();
    expect(cardFailureVariant(neverRun, F, true)).toBeNull();
  });

  it("已過期——優先於刷新失敗（#68 既有紅燈優先規則），不顯示失敗狀態", () => {
    const expired = { ...row("1", 1.2), expired: true };
    expect(cardFailureVariant(expired, F, false)).toBeNull();
  });

  it("沒有失敗紀錄——不論曾不曾成功過，都不顯示失敗狀態", () => {
    const known = { ...row("1", 1.2), expired: false };
    const neverRun = { ...row("2", null), expired: false };
    expect(cardFailureVariant(known, undefined, false)).toBeNull();
    expect(cardFailureVariant(neverRun, undefined, false)).toBeNull();
  });

  it("兩態各自的頭條文案不同，且都不是空字串", () => {
    const known = cardFailureHeadline("known");
    const unknown = cardFailureHeadline("unknown");
    expect(known).toBeTruthy();
    expect(unknown).toBeTruthy();
    expect(known).not.toBe(unknown);
    expect(unknown).toBe("尚無可用分析結果");
  });
});

describe("一輪刷新摘要（T08／#196 P2）", () => {
  it("全部成功時只講成功數，不硬湊一個「0 失敗」", () => {
    expect(formatRunSummary(3, 0)).toBe("3 成功");
  });

  it("有失敗時兩個數字並列", () => {
    expect(formatRunSummary(2, 1)).toBe("2 成功／1 失敗");
  });

  it("全部失敗時仍講「0 成功」，不是省略成功那一半", () => {
    expect(formatRunSummary(0, 3)).toBe("0 成功／3 失敗");
  });
});

describe("劇本卡片 DOM id（A2）", () => {
  it("與 id 一一對應，供 App.tsx 捲動聚焦時查找", () => {
    expect(scenarioRowDomId("s1")).toBe("scenario-row-s1");
    expect(scenarioRowDomId("s2")).toBe("scenario-row-s2");
  });
});

describe("方向衍生標籤（OG-09／#319，鏡射後端 derive_direction() 語意）", () => {
  it("目標價高於現價＝看漲", () => {
    expect(deriveDirectionTag(100, 120)).toBe("bullish");
  });

  it("目標價低於現價＝看跌", () => {
    expect(deriveDirectionTag(100, 80)).toBe("bearish");
  });

  it("目標價恰好等於現價＝持平，無容忍帶（T08／#225 既有語意）", () => {
    expect(deriveDirectionTag(100, 100)).toBe("flat");
  });

  it("極接近但不等於現價仍是方向性劇本，不是持平", () => {
    expect(deriveDirectionTag(100, 100.01)).toBe("bullish");
    expect(deriveDirectionTag(100, 99.99)).toBe("bearish");
  });

  it("spot 為 null（尚未分析過）回傳 null，不猜一個方向", () => {
    expect(deriveDirectionTag(null, 120)).toBeNull();
  });

  it("三態各自的中文字與 .tag 修飾類", () => {
    expect(directionTagLabel("bullish")).toBe("看漲");
    expect(directionTagLabel("bearish")).toBe("看跌");
    expect(directionTagLabel("flat")).toBe("持平");
    expect(directionTagClass("bullish")).toBe("up");
    expect(directionTagClass("bearish")).toBe("down");
    expect(directionTagClass("flat")).toBe("flat");
  });
});

describe("目標價所需漲跌幅（OG-ALL-001 跟進 OG-03／#320，純呈現用比例計算）", () => {
  it("目標價高於現價回傳正比例", () => {
    expect(requiredMovePct(100, 120)).toBeCloseTo(0.2);
  });

  it("目標價低於現價回傳負比例", () => {
    expect(requiredMovePct(100, 90)).toBeCloseTo(-0.1);
  });

  it("spot 為 null（尚未分析過）回傳 null，不猜一個比例", () => {
    expect(requiredMovePct(null, 120)).toBeNull();
  });

  it("spot 為 0（防呆，理論上不會發生）回傳 null，不除以零", () => {
    expect(requiredMovePct(0, 120)).toBeNull();
  });
});

describe("狀態四分類（OG-03／#320，桌面劇本庫表格「狀態」篩選 chip）", () => {
  const NOW = new Date("2026-08-04T10:00:00+00:00");
  const fetchFailure: RefreshFailure = { stage: "fetch", message: "抓不到" };

  it("已過期優先於一切——即使同時帶著失敗紀錄與舊資料", () => {
    const r = row("1", 9.9);
    expect(scenarioStatusCategory(
      { ...r, expired: true, latest_analyzed_at: "2020-01-01T00:00:00+00:00" },
      fetchFailure, NOW,
    )).toBe("expired");
  });

  it("失敗優先於單純舊資料——未過期時才看失敗", () => {
    const r = row("1", 9.9);
    expect(scenarioStatusCategory(
      { ...r, expired: false, latest_analyzed_at: "2020-01-01T00:00:00+00:00" },
      fetchFailure, NOW,
    )).toBe("failed");
  });

  it("沒失敗、沒過期、但久沒刷新——舊資料", () => {
    const r = row("1", 9.9);
    expect(scenarioStatusCategory(
      { ...r, expired: false, latest_analyzed_at: "2020-01-01T00:00:00+00:00" },
      undefined, NOW,
    )).toBe("stale");
  });

  it("其餘情況——正常", () => {
    const r = row("1", 9.9);
    expect(scenarioStatusCategory(
      { ...r, expired: false, latest_analyzed_at: "2026-08-04T09:30:00+00:00" },
      undefined, NOW,
    )).toBe("normal");
  });

  it("四類互斥、涵蓋全部劇本——任何一筆恰好落在一類", () => {
    const cases: [boolean, RefreshFailure | undefined, string][] = [
      [true, fetchFailure, "2026-08-04T09:30:00+00:00"],
      [false, fetchFailure, "2026-08-04T09:30:00+00:00"],
      [false, undefined, "2020-01-01T00:00:00+00:00"],
      [false, undefined, "2026-08-04T09:30:00+00:00"],
    ];
    const categories = cases.map(([expired, failure, latest_analyzed_at]) =>
      scenarioStatusCategory(
        { ...row("1", 1), expired, latest_analyzed_at }, failure, NOW));
    expect(new Set(categories)).toEqual(
      new Set(["expired", "failed", "stale", "normal"]));
  });
});

describe("純前端篩選（OG-03／#320，AC：不打任何新請求，只在已載入的" +
        "rows 上再篩一層）", () => {
  const NOW = new Date("2026-08-04T10:00:00+00:00");

  function withDirection(id: string, spot: number, target: number): ScenarioSummary {
    return { ...row(id, 1), spot, target_price: target };
  }

  it("方向篩選：只保留符合的劇本，不影響其他劇本的相對順序", () => {
    const rows = [
      withDirection("a", 100, 110), // bullish
      withDirection("b", 100, 90),  // bearish
      withDirection("c", 100, 100), // flat
    ];
    expect(filterScenarios(rows, {}, NOW, "bullish", "all").map((r) => r.id))
      .toEqual(["a"]);
    expect(filterScenarios(rows, {}, NOW, "bearish", "all").map((r) => r.id))
      .toEqual(["b"]);
    expect(filterScenarios(rows, {}, NOW, "flat", "all").map((r) => r.id))
      .toEqual(["c"]);
  });

  it("方向篩選「全部」不過濾任何劇本", () => {
    const rows = [
      withDirection("a", 100, 110), withDirection("b", 100, 90),
    ];
    expect(filterScenarios(rows, {}, NOW, "all", "all").map((r) => r.id))
      .toEqual(["a", "b"]);
  });

  it("狀態篩選：只保留符合的劇本", () => {
    const rows = [
      { ...row("a", 1), expired: true },
      { ...row("b", 1), expired: false,
        latest_analyzed_at: "2026-08-04T09:30:00+00:00" },
    ];
    expect(filterScenarios(rows, {}, NOW, "all", "expired").map((r) => r.id))
      .toEqual(["a"]);
    expect(filterScenarios(rows, {}, NOW, "all", "normal").map((r) => r.id))
      .toEqual(["b"]);
  });

  it("兩組篩選以 AND 合併", () => {
    const rows = [
      // 看漲＋已過期
      { ...withDirection("a", 100, 110), expired: true },
      // 看漲＋未過期（正常）
      { ...withDirection("b", 100, 110), expired: false,
        latest_analyzed_at: "2026-08-04T09:30:00+00:00" },
      // 看跌＋已過期
      { ...withDirection("c", 100, 90), expired: true },
    ];
    expect(filterScenarios(rows, {}, NOW, "bullish", "expired").map((r) => r.id))
      .toEqual(["a"]);
  });

  it("不就地改動傳入的陣列", () => {
    const rows = [withDirection("a", 100, 110)];
    filterScenarios(rows, {}, NOW, "bearish", "all");
    expect(rows.map((r) => r.id)).toEqual(["a"]);
  });
});

describe("劇本報酬 inline 比例條寬度（OG-03／#320）", () => {
  it("0% 到 100% 線性對應，帶正負號皆取絕對值", () => {
    expect(returnBarWidthPct(0)).toBe(0);
    expect(returnBarWidthPct(0.5)).toBe(50);
    expect(returnBarWidthPct(-0.5)).toBe(50);
    expect(returnBarWidthPct(1)).toBe(100);
  });

  it("超過 100% 的報酬率視覺裁切在 100，不是門檻或警示", () => {
    expect(returnBarWidthPct(5.67)).toBe(100);
    expect(returnBarWidthPct(-5.67)).toBe(100);
  });
});
