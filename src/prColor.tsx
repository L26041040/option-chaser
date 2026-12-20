/**
 * PR 數字分級配色（UX-02／#475，Owner 裁決 2026-12-20；規格 `docs/spec/options-scanner/analysts-ux.md` §3.7）。
 *
 * **只改 PR 數字本身的文字顏色**：不加背景色塊、外框、徽章或圖示，不加圖例、分級名稱或配色說明，不增加版面高度。
 * 依**實際顯示的 PR 整數**（`prDisplay()`，向下取整）決定級別；區間固定，不隨篩選門檻變化；全站每一處顯示 PR 數字的地方
 * （排行榜列、電腦表格列、展開區的資料品質、電腦走勢面板）共用這一份規則。不修改 PR 的計算、篩選與排序。
 *
 *   90～100 綠 ／ 80～89 青綠 ／ 60～79 藍 ／ 40～59 灰 ／ 20～39 橙 ／ 0～19 紅 ／ 無有效 PR 灰
 *
 * 實際文字色是 `styles.css` 的 `--pr-*` token（Owner 指定色往黑色方向最小幅度調暗到疊在白卡／頁面底上都
 * ≥ 4.5:1，六級語意不變；`contrast.test.ts` 鎖定）。
 */
import type { ReactNode } from "react";

import { prDisplay } from "./dispersionRank";

export type PrGrade = "g90" | "g80" | "g60" | "g40" | "g20" | "g0" | "none";

/** 整數 PR → 級別（0～100；不在範圍內或不是有限數字＝無有效 PR）。 */
export function prGrade(pr: number | null | undefined): PrGrade {
  if (pr === null || pr === undefined || !Number.isFinite(pr)) return "none";
  const n = Math.floor(pr);
  if (n >= 90) return n <= 100 ? "g90" : "none";
  if (n >= 80) return "g80";
  if (n >= 60) return "g60";
  if (n >= 40) return "g40";
  if (n >= 20) return "g20";
  return n >= 0 ? "g0" : "none";
}

/** 排行榜的 `percentile`（0～1 的原百分位比例）＋共識狀態 → 級別；有效月份不足、沒有百分位＝無有效 PR。 */
export function prGradeOf(percentile: number | null | undefined, status?: string | null): PrGrade {
  if (percentile === null || percentile === undefined || status === "insufficient_history") return "none";
  return prGrade(prDisplay(percentile));
}

/**
 * 「PR88」「PR 88」：前綴維持原本的文字色，只有數字上色。沒有有效 PR 時數字位置顯示「—」（灰色）。
 * `space`＝前綴與數字之間有沒有空格（排行榜列寫「PR 88」，其餘寫「PR88」）。
 */
export function PrValue({ percentile, status, space = false }: {
  percentile: number | null | undefined; status?: string | null; space?: boolean;
}): ReactNode {
  const grade = prGradeOf(percentile, status);
  const text = grade === "none" ? "—" : String(prDisplay(percentile as number));
  return (
    <>
      PR{space ? " " : ""}<span className={`pr-num pr-${grade}`} data-pr-grade={grade}>{text}</span>
    </>
  );
}
