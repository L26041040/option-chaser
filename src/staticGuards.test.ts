/**
 * 靜態斷言（V3.1-T9／#428）：守住「沒有輪詢排行榜」「程式 CPU 不被說成 Vercel 用量」
 * 「沒有固定分析檔數」三條，以及 vercel.json 沒有任何市場資料排程。
 */
import { readdirSync, readFileSync } from "node:fs";
import { join } from "node:path";
import { describe, expect, it } from "vitest";

const SRC = join(__dirname);
const read = (name: string) => readFileSync(join(SRC, name), "utf-8");
const sources = readdirSync(SRC)
  .filter((f) => /\.(ts|tsx)$/.test(f) && !/\.test\./.test(f) && f !== "scanTestKit.ts");

describe("沒有輪詢排行榜", () => {
  it("機會頁與排行榜元件沒有任何計時器；排行榜 API 只有機會頁一個呼叫點", () => {
    for (const f of ["OpportunityPage.tsx", "Leaderboard.tsx"]) {
      expect(read(f), f).not.toMatch(/setInterval\(|setTimeout\(/);
    }
    const callers = sources.filter((f) => /\bgetLeaderboard\(/.test(read(f))
      && f !== "api.ts");
    expect(callers).toEqual(["OpportunityPage.tsx"]);
  });

  it("掃描狀態只在「有掃描正在背景進行」時輪詢（V3.4／#452：useScan 只有一個 setInterval，受 watching 控制；沒有自動續跑計時器）", () => {
    const src = read("useScan.ts");
    expect(src.match(/setInterval\(/g)).toHaveLength(1);
    expect(src).toMatch(/if \(!enabled \|\| !watching\) return;/);
    expect(src).not.toMatch(/setTimeout\(/);                 // 沒有自動續跑／重試計時器（續跑由後端 Queue 負責）
  });

  it("排行榜重讀的節流（DB-02／#470）：計時器只存在於 useThrottledNotify.ts，而且它不呼叫任何 API、不碰掃描狀態", () => {
    const src = read("useThrottledNotify.ts");
    expect(src).not.toMatch(/from "\.\/api"|fetch\(|request\(/);
    expect(src).not.toMatch(/startScan|continueScan|pauseScan|abandonScan|getScanState/);
    expect(src).toMatch(/LEADERBOARD_REFRESH_WINDOW_MS = 60_000/);
    const withTimeout = sources.filter((f) => /setTimeout\(/.test(read(f)) && !/\.test\./.test(f));
    expect(withTimeout).toContain("useThrottledNotify.ts");
    // 掃描輪詢（進度）仍是 10 秒，不被節流改動
    expect(read("useScan.ts")).toMatch(/const POLL_MS = 10_000;/);
  });
});

describe("程式 CPU 不被說成 Vercel 用量", () => {
  it("畫面文字裡提到 Vercel 的地方，一律是在說「程式內量測，非 Vercel 計費用量」", () => {
    const text = read("scanUi.ts");
    expect(text).toContain("程式內量測，非 Vercel 計費用量");
    for (const f of sources) {
      for (const line of read(f).split("\n")) {
        // 只檢查字串字面量（不是註解）裡的 Vercel：必須帶「非」或「不是」。
        const literal = line.match(/["`][^"`]*Vercel[^"`]*["`]/);
        if (!literal || /^\s*(\*|\/\/|\/\*)/.test(line)) continue;
        expect(literal[0], `${f}: ${line.trim()}`).toMatch(/非 Vercel|不是 Vercel|對得回 Vercel/);
      }
    }
  });
});

describe("沒有固定分析檔數", () => {
  it("畫面沒有「每日／每次最多分析 N 檔」這類文字", () => {
    for (const f of sources) {
      expect(read(f), f).not.toMatch(/每日最多|每次最多|最多分析 ?\d+ ?檔|daily_cap:\s*25|personal_daily_cap/);
    }
  });
});

describe("vercel.json 沒有任何市場資料排程", () => {
  it("只有利率預熱、匿名清理、每日摘要三個非市場資料排程，加上 V3.4 的掃描看門狗（只補送遺失的喚醒，從不新建掃描）", () => {
    const cfg = JSON.parse(readFileSync(join(SRC, "..", "vercel.json"), "utf-8"));
    const paths = (cfg.crons as { path: string }[]).map((c) => c.path).sort();
    expect([...new Set(paths)]).toEqual([
      "/api/cron/cleanup-abandoned-owners", "/api/cron/daily-digest", "/api/cron/scan-watchdog", "/api/cron/warm-rate-cache",
    ]);
    expect(paths.filter((p) => p === "/api/cron/scan-watchdog")).toHaveLength(2);   // 每天兩次（Hobby：每項每日一次）
  });
});
