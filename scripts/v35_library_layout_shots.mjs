// 把 library-dual-strategy-layout/boards.html 的每個版面渲染成截圖並量測（手機卡片高度、電腦列高、每屏卡數、
// 無橫向溢出、特殊狀態可辨識、排序順序）。用法：
//   PLAYWRIGHT_CHROMIUM_PATH=/opt/pw-browsers/chromium node scripts/v35_library_layout_shots.mjs docs/research/evidence/v35/ux-02
import { chromium, devices } from "playwright";
import fs from "node:fs";
import path from "node:path";

const out = process.argv[2];
const html = "file://" + path.resolve("docs/spec/options-scanner/library-dual-strategy-layout/boards.html");
const browser = await chromium.launch({ executablePath: process.env.PLAYWRIGHT_CHROMIUM_PATH });
const result = { widths: {} };
async function shot(page, sel, name) {
  const el = page.locator(sel);
  await el.screenshot({ path: `${out}/${name}.png` });
}
for (const w of [360, 375, 390]) {                       // 手機三個寬度：卡片高度、不橫向溢出、兩類報酬都可見
  // 配置稿是一張含多個版面的頁面：用一般（非行動模擬）視窗渲染，手機版面靠 `#phone-new` 的寬度縮到 w。
  const ctx = await browser.newContext({ viewport: { width: 1300, height: 900 }, deviceScaleFactor: 2 });
  const page = await ctx.newPage();
  await page.goto(html);
  await page.waitForFunction(() => window.__measure);
  await page.evaluate((w) => { document.getElementById("phone-new").style.width = w + "px"; }, w);   // 真的縮到 w 寬
  const m = await page.evaluate((w) => {
    const frame = document.getElementById("phone-new");
    const probe = document.querySelector("#m-list");
    const cardW = probe.getBoundingClientRect().width;
    const cards = [...probe.querySelectorAll(".m-card")];
    const overflow = cards.some((c) => c.scrollWidth > c.clientWidth + 1);
    const bothVisible = cards.every((c) => [...c.querySelectorAll(".metric")].every((x) => {
      const r = x.getBoundingClientRect(); return r.width > 40 && r.right <= window.innerWidth && r.left >= 0; }));
    const hit = [...document.querySelectorAll("#m-list .seg button, #m-list .ico")].map((b) => { const r = b.getBoundingClientRect(); return [Math.round(r.width), Math.round(r.height)]; });
    return { frameWidth: Math.round(frame.getBoundingClientRect().width), frameScrollW: frame.scrollWidth, listWidth: Math.round(cardW), cardHeights: cards.map((c) => Math.round(c.getBoundingClientRect().height)),
             overflow, bothVisible, minHit: hit.reduce((a, [x, y]) => [Math.min(a[0], x), Math.min(a[1], y)], [999, 999]),
             rightEdgeOk: cards.every((c) => [...c.querySelectorAll(".ico, .metric")].every((x) => x.getBoundingClientRect().right <= frame.getBoundingClientRect().right + 0.5)) };
  }, w);
  result.widths[w] = m;
  if (w === 390) {
    await shot(page, "#phone-new", "new-mobile390-fullpage");
    await shot(page, "#b-compare", "compare-old-vs-new");
    await shot(page, "#b-sortdemo", "sort-demo-mobile");
    result.measure = await page.evaluate(() => window.__measure);
    result.cardsPer600px = { old: Math.floor(600 / result.measure.old), new: Math.floor(600 / result.measure.new) };
  }
  await ctx.close();
}
{
  const ctx = await browser.newContext({ viewport: { width: 1280, height: 900 }, deviceScaleFactor: 1 });
  const page = await ctx.newPage();
  await page.goto(html);
  await page.waitForFunction(() => window.__measure);
  await shot(page, "#desk-new", "new-desktop1280-fullpage");
  const order = async () => page.$$eval("#d-body .sym", (e) => e.map((x) => x.textContent));
  result.sort = { default_call_desc: await order() };
  await page.click("#th-spread button"); result.sort.spread_desc = await order();
  await page.click("#th-spread button"); result.sort.spread_asc = await order();
  await page.click("#th-call button"); result.sort.call_desc_again = await order();
  const states = await page.$$eval("#d-body tr", (rows) => rows.map((r) => r.innerText.replace(/\s+/g, " ")));
  result.stateTexts = { has未選擇: states.some((s) => s.includes("未選擇")), has尚未計算: states.some((s) => s.includes("尚未計算")),
                        has無合格策略: states.some((s) => s.includes("無合格策略")), has待重算: states.some((s) => s.includes("待重算")),
                        has舊資料: states.some((s) => s.includes("舊資料")), has已過期: states.some((s) => s.includes("已過期")),
                        has刷新失敗: states.some((s) => s.includes("刷新失敗")), anyZero: states.some((s) => /(^|\s)0(\.0)?%/.test(s)) };
  result.maxFlagsPerRow = await page.$$eval("#d-body tr", (rows) => Math.max(...rows.map((r) => r.querySelectorAll(".flag").length)));
  await ctx.close();
}
await browser.close();
fs.writeFileSync(`${out}/layout-measure.json`, JSON.stringify(result, null, 1));
console.log(JSON.stringify(result));
