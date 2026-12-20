/**
 * PR 數字分級配色（UX-02／#475，Owner 裁決 2026-12-20）：六級＋無有效 PR 的顏色、每個區間邊界、
 * 「只改數字文字色」、文字對比。
 */
import { readFileSync } from "node:fs";
import { resolve } from "node:path";
import { render } from "@testing-library/react";
import { describe, expect, it } from "vitest";

import { prDisplay } from "./dispersionRank";
import { PrValue, prGrade, prGradeOf, type PrGrade } from "./prColor";

const CSS = readFileSync(resolve(process.cwd(), "src/styles.css"), "utf-8");
const OPP_CSS = readFileSync(resolve(process.cwd(), "src/opportunity.css"), "utf-8");

describe("級別與區間邊界（以畫面上實際顯示的 PR 整數為準）", () => {
  const CASES: [number, PrGrade][] = [
    [100, "g90"], [99, "g90"], [91, "g90"], [90, "g90"],
    [89, "g80"], [85, "g80"], [80, "g80"],
    [79, "g60"], [70, "g60"], [60, "g60"],
    [59, "g40"], [50, "g40"], [40, "g40"],
    [39, "g20"], [30, "g20"], [20, "g20"],
    [19, "g0"], [10, "g0"], [1, "g0"], [0, "g0"],
  ];
  it.each(CASES)("PR %i → %s", (pr, grade) => {
    expect(prGrade(pr)).toBe(grade);
  });

  it("沒有有效 PR（null、undefined、非數字、超出 0～100）＝灰色那一級", () => {
    for (const v of [null, undefined, Number.NaN, Number.POSITIVE_INFINITY, -1, 101]) {
      expect(prGrade(v as number | null | undefined)).toBe("none");
    }
  });

  it("由後端的原百分位換算：向下取整後的 PR 決定顏色（79.9 → PR79 → 藍，不是青綠）", () => {
    expect(prDisplay(0.2001)).toBe(79);
    expect(prGradeOf(0.2001)).toBe("g60");        // PR 79.99 → 79
    expect(prGradeOf(0.2)).toBe("g80");           // PR 80
    expect(prGradeOf(0.1)).toBe("g90");           // PR 90
    expect(prGradeOf(0.1001)).toBe("g80");        // PR 89.99 → 89
    expect(prGradeOf(0)).toBe("g90");             // PR 100
    expect(prGradeOf(0.6)).toBe("g40");           // PR 40
    expect(prGradeOf(0.6001)).toBe("g20");        // PR 39.99 → 39
    expect(prGradeOf(0.8001)).toBe("g0");         // PR 19.99 → 19
    expect(prGradeOf(1)).toBe("g0");              // PR 0
  });

  it("有效月份不足（insufficient_history）或沒有百分位＝無有效 PR", () => {
    expect(prGradeOf(null)).toBe("none");
    expect(prGradeOf(undefined)).toBe("none");
    expect(prGradeOf(0.05, "insufficient_history")).toBe("none");
    expect(prGradeOf(0.05, "ok")).toBe("g90");
  });
});

describe("PrValue：只有數字上色，文字內容與原本逐字相同", () => {
  const html = (node: React.ReactNode) => render(<span data-testid="x">{node}</span>).container;

  it("排行榜列寫法「PR 88」：前綴不變色，數字帶級別 class", () => {
    const el = html(<PrValue percentile={0.12} space />).querySelector("span")!;
    expect(el.textContent).toBe("PR 88");
    const num = el.querySelector(".pr-num")!;
    expect(num.textContent).toBe("88");
    expect(num.className).toBe("pr-num pr-g80");
    expect(num.getAttribute("data-pr-grade")).toBe("g80");
  });

  it("面板與資料品質寫法「PR88」", () => {
    const el = html(<PrValue percentile={0.08} />).querySelector("span")!;
    expect(el.textContent).toBe("PR92");
    expect(el.querySelector(".pr-num")!.className).toBe("pr-num pr-g90");
  });

  it("無有效 PR：顯示「—」、灰色，仍是同一個數字位置", () => {
    const el = html(<PrValue percentile={null} space />).querySelector("span")!;
    expect(el.textContent).toBe("PR —");
    expect(el.querySelector(".pr-num")!.className).toBe("pr-num pr-none");
    const insufficient = html(<PrValue percentile={0.3} status="insufficient_history" />).querySelector("span")!;
    expect(insufficient.textContent).toBe("PR—");
  });

  it("只有一個元素帶顏色：沒有背景色塊、外框、徽章、圖例或說明（結構與 CSS 都鎖住）", () => {
    const el = html(<PrValue percentile={0.4} space />).querySelector("span")!;
    expect(el.querySelectorAll("*")).toHaveLength(1);                          // 只有那個數字 span
    expect(el.querySelector("svg, img, [role]")).toBeNull();
    for (const grade of ["g90", "g80", "g60", "g40", "g20", "g0", "none"]) {
      const rule = new RegExp(`\\.pr-${grade}\\s*\\{([^}]*)\\}`).exec(OPP_CSS);
      expect(rule, grade).not.toBeNull();
      // 規則裡只有 color 一個屬性。
      expect(rule![1].split(";").map((d) => d.trim()).filter(Boolean)).toEqual([
        `color: var(--pr-${grade})`]);
    }
    expect(/\.pr-num\s*\{/.test(OPP_CSS)).toBe(false);                           // 數字本身沒有其他樣式
  });
});

describe("文字色與 Owner 指定色（六級語意不變）、對比（AA normal text 4.5:1）", () => {
  type RGB = [number, number, number];
  const hex = (name: string): RGB => {
    const hit = new RegExp(`${name}:\\s*#([0-9a-fA-F]{6})`).exec(CSS);
    if (!hit) throw new Error(`styles.css 找不到 ${name}`);
    return [0, 2, 4].map((i) => parseInt(hit[1].slice(i, i + 2), 16)) as RGB;
  };
  const lum = ([r, g, b]: RGB) => {
    const f = (c: number) => { const s = c / 255; return s <= 0.04045 ? s / 12.92 : ((s + 0.055) / 1.055) ** 2.4; };
    return 0.2126 * f(r) + 0.7152 * f(g) + 0.0722 * f(b);
  };
  const contrast = (a: RGB, b: RGB) => {
    const [hi, lo] = [lum(a), lum(b)].sort((x, y) => y - x);
    return (hi + 0.05) / (lo + 0.05);
  };
  const BACKGROUNDS = ["--card", "--card-hover", "--paper"];

  /** Owner 指定色 → 實際使用的文字色（同色相、往黑色方向調暗）。 */
  const OWNER: Record<string, string> = {
    "--pr-g90": "#16A34A", "--pr-g80": "#0D9488", "--pr-g60": "#3B82F6",
    "--pr-g40": "#94A3B8", "--pr-g20": "#D97706", "--pr-g0": "#DC2626", "--pr-none": "#94A3B8",
  };

  for (const token of Object.keys(OWNER)) {
    for (const bg of BACKGROUNDS) {
      it(`${token} 疊在 ${bg} 上 ≥ 4.5:1`, () => {
        expect(contrast(hex(token), hex(bg))).toBeGreaterThanOrEqual(4.5);
      });
    }
    it(`${token} 只是 Owner 指定色 ${OWNER[token]} 往黑色方向調暗（每個通道不高於指定色、色相比例不變）`, () => {
      const owner: RGB = [1, 3, 5].map((i) => parseInt(OWNER[token].slice(i, i + 2), 16)) as RGB;
      const mine = hex(token);
      mine.forEach((c, i) => expect(c).toBeLessThanOrEqual(owner[i]));
      // 調暗＝三個通道乘同一個係數（允許取整誤差 ±2）。
      const k = Math.max(...mine) / Math.max(...owner);
      mine.forEach((c, i) => expect(Math.abs(c - owner[i] * k)).toBeLessThanOrEqual(2));
    });
  }

  it("六級顏色彼此不同（灰色那級與無有效 PR 共用同一個灰）", () => {
    const colors = ["--pr-g90", "--pr-g80", "--pr-g60", "--pr-g40", "--pr-g20", "--pr-g0"].map((t) => hex(t).join());
    expect(new Set(colors).size).toBe(6);
    expect(hex("--pr-none").join()).toBe(hex("--pr-g40").join());
  });
});
