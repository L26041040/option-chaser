/**
 * V3.4-B（#453）劇本庫編輯／封存按鈕：手機（iPhone 13 模擬）與桌面（1280×800）實際渲染截圖，供 Owner 驗收。
 * 用法：先 `npm run dev -- --host 127.0.0.1 --port 5173`，再
 *   env -u HTTPS_PROXY -u HTTP_PROXY NO_PROXY=127.0.0.1 PLAYWRIGHT_CHROMIUM_PATH=/opt/pw-browsers/chromium \
 *     node scripts/library_hitarea_screens.mjs [輸出資料夾]
 * API 全部以 route 攔截回 `contracts/` 的樣本（不打任何真實後端）。第二張圖把兩顆按鈕**實際可點的方框**描出來
 * （量到的邊界框，不是視覺大小），並在圖上標出寬×高。
 */
import { chromium, devices } from "@playwright/test";
import { mkdirSync, readFileSync } from "node:fs";
import { fileURLToPath } from "node:url";
import { resolve } from "node:path";

const out = resolve(process.argv[2] ?? "docs/research/evidence/v3.4/screens");
mkdirSync(out, { recursive: true });
const sample = JSON.parse(readFileSync(fileURLToPath(new URL("../contracts/scenario_row_sample.json", import.meta.url)), "utf-8"));
const row = (id, symbol, over = {}) => ({ ...sample, id, symbol, ...over });
const ROWS = [row("s1", "AAPL"), row("s2", "TLT", { best_return: 3.2 }), row("s3", "MSFT", { best_return: 12.5 }), row("s4", "NVDA")];

async function setup(page) {
  await page.route("**/api/scenarios", (r) => r.fulfill({ json: ROWS }));
  await page.route("**/api/me/usage-summary", (r) => r.fulfill({ json: { active_scenarios: 4, max_active_scenarios: 10, quota_exempt: true,
    last_activity_at: null, best_return: null, best_return_symbol: null, best_return_strategy: null, best_return_target_month: null } }));
  await page.route("**/api/auth/status", (r) => r.fulfill({ json: { role: "normal" } }));
}

/** 把量到的按鈕邊界框畫在畫面上（半透明框＋「寬×高」標籤）。 */
async function outline(page) {
  return page.evaluate(() => {
    const report = [];
    for (const b of document.querySelectorAll(".compact-actions .icon-button")) {
      const r = b.getBoundingClientRect();
      if (r.top < 0 || r.bottom > window.innerHeight - 76) continue;      // 只描畫面內、沒被底部導覽列蓋住的
      const box = document.createElement("div");
      box.style.cssText = `position:fixed;left:${r.left}px;top:${r.top}px;width:${r.width}px;height:${r.height}px;`
        + "border:1.5px dashed #c2410c;background:rgba(194,65,12,.10);z-index:99999;pointer-events:none;"
        + "font:600 9px/1 system-ui;color:#c2410c;display:flex;align-items:flex-end;justify-content:center;";
      box.textContent = `${Math.round(r.width)}×${Math.round(r.height)}`;
      document.body.appendChild(box);
      report.push({ label: b.getAttribute("aria-label"), w: r.width, h: r.height });
    }
    return report;
  });
}

const browser = await chromium.launch({ executablePath: process.env.PLAYWRIGHT_CHROMIUM_PATH, args: ["--no-sandbox"] });
const shots = [
  ["mobile", { ...devices["iPhone 13"] }],
  ["desktop", { viewport: { width: 1280, height: 800 } }],
];
for (const [name, opts] of shots) {
  const ctx = await browser.newContext({ ...opts, deviceScaleFactor: 2 });
  const page = await ctx.newPage();
  await setup(page);
  await page.goto("http://127.0.0.1:5173/");
  await page.locator("li.compact-card").first().waitFor();
  await page.screenshot({ path: `${out}/${name}-1-library.png` });
  const report = await outline(page);
  console.log(name, JSON.stringify(report.slice(0, 2)));
  await page.screenshot({ path: `${out}/${name}-2-hit-areas.png` });
  await ctx.close();
}
await browser.close();
