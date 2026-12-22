// V3.5：雙策略排行榜的真瀏覽器＋本機真後端整合驗證（假行情來源）。
//
//   npm run build
//   PLAYWRIGHT_CHROMIUM_PATH=/opt/pw-browsers/chromium node scripts/v35_integration_verify.mjs
//
// 驗證站沿用 `scripts/scan_background_verify_server.py`（只連本機 Postgres `ocv35int`、行程內網路閘擋掉一切對外連線、
// 固定分析師與選擇權鏈、Queue 替身自己跑背景掃描）。流程只做核心路徑：新增／移除關注 → 刷新關注行情 → 雙策略排行榜 →
// 切換排序（0 上游、0 掃描、0 設定寫入）→ 存成劇本 → 劇本庫雙策略顯示與排序。
//
// ⚠ 安全（回報#141 的教訓）：Chromium 一律 `--no-proxy-server`；寫入前先做金絲雀；密碼每次隨機產生、不印出。不截圖。
import { execFileSync, spawn } from "node:child_process";
import { randomBytes } from "node:crypto";
import { existsSync, mkdtempSync, rmSync } from "node:fs";
import { tmpdir } from "node:os";
import { dirname, join, resolve } from "node:path";
import { fileURLToPath } from "node:url";

import { chromium } from "@playwright/test";

const ROOT = resolve(dirname(fileURLToPath(import.meta.url)), "..");
const PG = { host: "127.0.0.1", port: "55432", user: "postgres" };
const DB = "ocv35int";
const DSN = `postgresql://${PG.user}@${PG.host}:${PG.port}/${DB}`;
const PORT = Number(process.env.OC_VERIFY_PORT ?? 8473);
const BASE = `https://127.0.0.1:${PORT}`;
const PYTHON = process.env.OC_VERIFY_PYTHON
  ?? [join(ROOT, ".venv/bin/python"), "/home/user/option-chaser/.venv/bin/python"]
    .find((p) => existsSync(p)) ?? "python3";
// 固定 chain 的現價是 100：AAPL／GOOGL 的平均目標價高於現價（兩類都有結果）、MSFT 的等於現價（方向不明）。
const WATCH = ["AAPL", "GOOGL", "MSFT"];
const PRICED = ["AAPL", "GOOGL"];

const checks = [];
function check(name, ok, detail) {
  checks.push({ name, ok: Boolean(ok) });
  console.log(`${ok ? "PASS" : "FAIL"}  ${name}${detail === undefined ? "" : "  " + JSON.stringify(detail)}`);
  return Boolean(ok);
}
function abort(message) {
  console.error(`ABORT  ${message}`);
  throw Object.assign(new Error(message), { abort: true });
}

const pgArgs = ["-h", PG.host, "-p", PG.port, "-U", PG.user];
const sql = (q) => execFileSync("psql", ["-X", "-qtA", ...pgArgs, "-d", DB, "-c", q], { encoding: "utf8" }).trim();
function resetDatabase() {
  execFileSync("dropdb", [...pgArgs, "--if-exists", DB]);
  execFileSync("createdb", [...pgArgs, DB]);
}

const secrets = {
  OC_VERIFY_SU_PASSWORD: randomBytes(18).toString("base64url"),
  OC_VERIFY_SA_PASSWORD: randomBytes(18).toString("base64url"),
  OC_VERIFY_CRON_SECRET: randomBytes(18).toString("base64url"),
  OC_VERIFY_NONCE: randomBytes(12).toString("hex"),
};

function startServer(args) {
  const env = { ...process.env, ...secrets, PYTHONPATH: ROOT };
  for (const k of ["HTTPS_PROXY", "HTTP_PROXY", "https_proxy", "http_proxy", "ALL_PROXY", "all_proxy",
                   "DATABASE_URL", "POSTGRES_URL", "POSTGRES_PRISMA_URL", "DATABASE_URL_POOLED",
                   "POSTGRES_URL_NON_POOLING"]) delete env[k];
  const child = spawn(PYTHON, [join(ROOT, "scripts/scan_background_verify_server.py"), ...args],
                      { cwd: ROOT, env, stdio: ["ignore", "pipe", "pipe"] });
  let log = "";
  const ready = new Promise((ok, fail) => {
    const onData = (c) => { log += c.toString(); if (log.includes("Uvicorn running on")) ok(); };
    child.stdout.on("data", onData);
    child.stderr.on("data", onData);
    child.on("exit", (code) => fail(new Error(`驗證站提早結束（${code}）：\n${log.slice(-2000)}`)));
    setTimeout(() => fail(new Error(`驗證站 60 秒內沒有起來：\n${log.slice(-2000)}`)), 60000);
  });
  return { child, ready, log: () => log };
}

async function api(page, method, path, { body, headers } = {}) {
  return page.evaluate(async ([m, p, b, h]) => {
    const r = await fetch(p, { method: m,
      headers: { ...(b ? { "Content-Type": "application/json" } : {}), ...(h ?? {}) },
      body: b ? JSON.stringify(b) : undefined });
    let json = null;
    try { json = await r.json(); } catch { /* 204 */ }
    return { status: r.status, body: json };
  }, [method, path, body, headers]);
}
const stats = async (page) => (await api(page, "GET", "/__verify/stats")).body;
const scanState = async (page) => (await api(page, "GET", "/api/opportunity/scan")).body;
const sleep = (ms) => new Promise((r) => setTimeout(r, ms));

async function uiLogin(page, password) {
  await page.goto(`${BASE}/#/settings`);
  const input = page.locator("input[type=password]:visible").first();
  await input.waitFor();
  await input.fill(password);
  const reloaded = page.waitForEvent("load");
  await page.locator("button:visible", { hasText: /^登入$/ }).first().click();
  await reloaded;
  await page.waitForLoadState("networkidle");
}

async function openOpportunity(page) {
  await page.goto(`${BASE}/#/opportunity`);
  await page.getByRole("region", { name: /掃描進度|系統推薦|我的關注/ }).first().waitFor({ timeout: 20000 });
}

async function canary(browser) {
  const ctx = await browser.newContext({ ignoreHTTPSErrors: true });
  const page = await ctx.newPage();
  const resp = await page.goto(`${BASE}/__verify/stats`, { timeout: 15000 }).catch(() => null);
  let s = null;
  try { s = await resp?.json(); } catch { /* 不是 JSON */ }
  if (s?.nonce !== secrets.OC_VERIFY_NONCE || s?.label !== `postgres:${DB}`) {
    abort("金絲雀失敗：瀏覽器連到的不是本次啟動的本機驗證站。沒有送出任何寫入。");
  }
  const health = (await api(page, "GET", "/api/health")).body;
  if (health?.storage !== "postgres" || health?.backend?.commit !== null) {
    abort(`金絲雀失敗：/api/health 不像本機站（${JSON.stringify(health?.backend)}）。`);
  }
  const before = Number(sql("SELECT count(*) FROM scenarios"));
  const created = await api(page, "POST", "/api/scenarios", { body: {
    symbol: "ZZCANARY", target_price: 120, target_month: "2027-01", strategies: ["vertical-spread"] } });
  if (created.status !== 201 || Number(sql("SELECT count(*) FROM scenarios")) !== before + 1) {
    abort(`金絲雀失敗：試寫入沒有出現在本機資料庫（status ${created.status}）。`);
  }
  console.log("OK    金絲雀：瀏覽器連到本次的本機驗證站，寫入落在本機資料庫 " + DB);
  await ctx.close();
}

/** 等到伺服器上的掃描符合條件；回傳該狀態。 */
async function waitScan(page, pred, what, timeoutMs = 40000) {
  const t0 = Date.now();
  for (;;) {
    const st = await scanState(page);
    if (pred(st)) return st;
    if (Date.now() - t0 > timeoutMs) abort(`等不到：${what}；最後狀態 ${JSON.stringify(st.scan?.status)} ${JSON.stringify(st.scan?.interrupt)}`);
    await sleep(300);
  }
}

const FAMILIES = ["single-leg", "vertical-spread"];
const board = async (page) => (await api(page, "GET", "/api/opportunity/leaderboard")).body;
const watchRegion = (page) => page.getByRole("region", { name: /^我的關注：/ });
const rowSymbols = (page) => watchRegion(page).locator("li[data-symbol]").evaluateAll(
  (els) => els.map((e) => e.getAttribute("data-symbol")));
/** 列上兩類報酬的文字（桌面 `.lb-c-returns`、手機 `.lbc-metric`）。 */
const rowReturns = (page, symbol, box) => watchRegion(page).locator(`li[data-symbol="${symbol}"] ${box} [data-family]`)
  .evaluateAll((els) => Object.fromEntries(els.map((e) => [e.getAttribute("data-family"), e.textContent.trim()])));
const pct = (text) => { const m = /(-?[\d,]+(?:\.\d+)?)%/.exec(text ?? ""); return m ? Number(m[1].replace(/,/g, "")) : null; };
const descending = (values) => values.every((v, i) => i === 0 || values[i - 1] >= v);

async function manageWatch(page) {
  const entry = page.getByRole("button", { name: "＋ 新增" });
  await entry.waitFor({ timeout: 20000 });
  if ((await entry.getAttribute("aria-expanded")) !== "true") await entry.click();
}
async function addWatch(page, symbol) {
  await manageWatch(page);
  await page.getByLabel("股票代碼或公司名稱").fill(symbol);
  await page.getByRole("button", { name: "加入", exact: true }).click();
  await page.getByRole("button", { name: `把 ${symbol} 移出我的關注` }).first().waitFor({ timeout: 30000 });
}

async function main() {
  if (!existsSync(join(ROOT, "dist/index.html"))) abort("找不到 dist/：先跑 npm run build");
  resetDatabase();
  const tmp = mkdtempSync(join(tmpdir(), "oc-v35-verify-"));
  const cert = join(tmp, "cert.pem"), key = join(tmp, "key.pem");
  execFileSync("openssl", ["req", "-x509", "-newkey", "rsa:2048", "-nodes", "-keyout", key, "-out", cert,
                           "-days", "1", "-subj", "/CN=127.0.0.1"], { stdio: "ignore" });
  const server = startServer(["--dsn", DSN, "--port", String(PORT), "--cert", cert, "--key", key,
                              "--chain-delay", "0.3", "--stale-seconds", "120"]);
  let browser;
  let aborted = false;
  try {
    await server.ready;
    browser = await chromium.launch({
      executablePath: process.env.PLAYWRIGHT_CHROMIUM_PATH || undefined,
      args: ["--no-sandbox", "--disable-dev-shm-usage", "--no-proxy-server"],
    });
    await canary(browser);

    const ctx = await browser.newContext({ viewport: { width: 1280, height: 900 }, ignoreHTTPSErrors: true });
    const page = await ctx.newPage();
    const writes = [];
    page.on("request", (r) => {
      const path = new URL(r.url()).pathname;
      if (r.method() !== "GET" && path.startsWith("/api/")) writes.push(`${r.method()} ${path}`);
    });
    await uiLogin(page, secrets.OC_VERIFY_SU_PASSWORD);
    check("SU 登入", (await api(page, "GET", "/api/auth/status")).body?.role === "superuser");

    // ---- 新增與移除關注（走「＋ 新增」入口）----
    await openOpportunity(page);
    for (const s of WATCH) await addWatch(page, s);
    check("「＋ 新增」加入三檔關注", (await board(page)).watch.symbols.length === 3, (await board(page)).watch.symbols);
    await page.getByRole("button", { name: "把 MSFT 移出我的關注" }).first().click();
    await waitScan(page, () => true, "狀態讀取");
    await page.getByRole("button", { name: "把 MSFT 移出我的關注" }).first().waitFor({ state: "detached", timeout: 15000 });
    const removed = (await board(page)).watch.symbols;
    check("移除關注：伺服器清單少了那一檔", removed.length === 2 && !removed.includes("MSFT"), removed);
    await addWatch(page, "MSFT");
    check("移除後可以再加回", (await board(page)).watch.symbols.includes("MSFT"));

    // ---- 掃描（背景任務＋Queue 替身）----
    await page.getByRole("button", { name: "刷新關注行情" }).click();
    let st;
    const t0 = Date.now();
    for (;;) {
      st = await scanState(page);
      if (st.scan === null && st.last_published) break;
      if (Date.now() - t0 > 90000) abort(`掃描沒有走完：${JSON.stringify(st.scan?.status)}`);
      await sleep(500);
    }
    check("刷新關注行情：背景掃描走完", ["complete", "partial"].includes(st.last_published.status), st.last_published.status);
    await page.reload();
    await openOpportunity(page);
    await watchRegion(page).locator('li[data-symbol="AAPL"] .lb-c-returns [data-family]').first().waitFor({ timeout: 20000 });

    // ---- 雙策略排行榜 ----
    const shown = {};
    for (const s of WATCH) shown[s] = await rowReturns(page, s, ".lb-c-returns");
    check("每一列同時顯示 Call / Put 與 Spread 的最佳收益率",
          PRICED.every((s) => FAMILIES.every((f) => pct(shown[s][f]) !== null)), shown);
    check("分析過但沒有方向的股票寫「方向不明」，不是「尚未計算」",
          FAMILIES.every((f) => shown.MSFT[f] === "方向不明"), shown.MSFT);

    // ---- 切換排序 ----
    const sortGroup = page.getByRole("group", { name: "排序依據的策略類型" });
    const before = await stats(page);
    const writesBefore = writes.length;
    const scansBefore = Number(sql("SELECT count(*) FROM scan_runs"));
    for (const [label, family] of [["Spread", "vertical-spread"], ["Call / Put", "single-leg"]]) {
      await sortGroup.getByRole("button", { name: new RegExp(label) }).click();
      await page.getByRole("region", { name: `我的關注：${label}` }).waitFor({ timeout: 15000 });
      await page.waitForLoadState("networkidle");
      const order = await rowSymbols(page);
      const values = [];
      for (const s of order) values.push(pct((await rowReturns(page, s, ".lb-c-returns"))[family]));
      check(`依 ${label} 排序：由高到低、沒有數字的排最後（名次跟著所屬類型）`,
            order.length === 3 && order[2] === "MSFT" && values[2] === null && descending(values.slice(0, 2)),
            { order, values });
      check(`依 ${label} 排序：按鈕顯示為目前排序`,
            (await sortGroup.getByRole("button", { name: new RegExp(label) }).getAttribute("aria-pressed")) === "true");
    }
    const after = await stats(page);
    check("切換排序：0 次分析師請求、0 次行情請求、0 次新掃描、0 次寫入",
          after.analyst_fetches === before.analyst_fetches && after.chain_fetches === before.chain_fetches
          && Number(sql("SELECT count(*) FROM scan_runs")) === scansBefore && writes.length === writesBefore,
          { writes: writes.slice(writesBefore) });

    // ---- 手機寬度（同一份資料）----
    await page.setViewportSize({ width: 390, height: 844 });
    await page.reload();
    await openOpportunity(page);
    await watchRegion(page).locator('li[data-symbol="AAPL"] .lbc-metric [data-family]').first().waitFor({ timeout: 20000 });
    const mobile = await rowReturns(page, "AAPL", ".lbc-metric");
    check("390px 收合卡片同時顯示兩類、數值與桌面一致、無橫向溢出",
          FAMILIES.every((f) => pct(mobile[f]) === pct(shown.AAPL[f]))
          && await page.evaluate(() => document.documentElement.scrollWidth <= window.innerWidth), mobile);
    await page.setViewportSize({ width: 1280, height: 900 });
    await page.reload();
    await openOpportunity(page);

    // ---- 存成劇本 ----
    const view = await board(page);
    await watchRegion(page).getByRole("button", { name: /^把 AAPL .* 存成劇本$/ }).click();
    const t1 = Date.now();
    let saved;
    for (;;) {
      saved = (await api(page, "GET", "/api/scenarios")).body;
      const list = Array.isArray(saved) ? saved : saved?.scenarios ?? [];
      saved = list.find((s) => s.symbol === "AAPL");
      if (saved) break;
      if (Date.now() - t1 > 15000) abort("存成劇本後劇本庫沒有出現 AAPL");
      await sleep(300);
    }
    const origin = JSON.parse(sql(`SELECT origin::text FROM scenarios WHERE symbol = 'AAPL' LIMIT 1`) || "null");
    check("存成劇本：帶兩類已啟用策略", FAMILIES.every((f) => saved.strategies.includes(f)), saved.strategies);
    const picked = view.watch.boards["single-leg"].entries.find((e) => e.symbol === "AAPL");
    check("存成劇本：保留原點選策略與來源版本",
          origin?.recommendation?.family === "single-leg"
          && origin.recommendation.candidate_key === picked.best.candidate_key
          && origin.consensus_snapshot_id === picked.consensus_snapshot_id,
          { key: origin?.recommendation?.candidate_key, version: origin?.consensus_snapshot_id });

    // ---- 劇本庫雙策略顯示與排序 ----
    await page.goto(`${BASE}/#/`);
    const libRow = page.locator("li.lib-row", { hasText: "AAPL" }).first();
    await libRow.waitFor({ timeout: 20000 });
    const libCells = () => libRow.locator(".lib-cell-ret").evaluateAll(
      (els) => Object.fromEntries(els.map((e) => [e.getAttribute("data-family"), e.textContent.trim()])));
    // 存成劇本不重算（#433）：兩欄先寫「尚未計算」，按劇本庫的「重新整理」才有數字。
    const fresh = await libCells();
    check("剛存成的劇本兩欄都在、寫「尚未計算」（存成劇本不重算）",
          FAMILIES.every((f) => fresh[f] === "尚未計算"), fresh);
    await page.getByRole("button", { name: "重新整理" }).first().click();
    let lib;
    const t2 = Date.now();
    for (;;) {
      lib = await libCells();
      if (FAMILIES.every((f) => pct(lib[f]) !== null)) break;
      if (Date.now() - t2 > 30000) break;
      await sleep(500);
    }
    check("劇本庫同一列顯示 Call / Put 與 Spread 兩欄收益率",
          FAMILIES.every((f) => pct(lib[f]) !== null), lib);
    await page.getByRole("columnheader", { name: /Spread/ }).getByRole("button").click();
    check("劇本庫可依 Spread 排序",
          (await page.getByRole("columnheader", { name: /Spread/ }).getAttribute("aria-sort")) === "descending");

    const final = await stats(page);
    check("被擋的對外連線 0 次", final.blocked_connections === 0, final.blocked_targets);
    check("伺服器日誌沒有失敗的喚醒", !/WAKE seq=\d+ FAILED/.test(server.log()));
    await ctx.close();
  } catch (err) {
    aborted = true;
    if (!err.abort) console.error(err);
    console.error(server.log().slice(-1500));
  } finally {
    await browser?.close();
    server.child.kill("SIGTERM");
    rmSync(tmp, { recursive: true, force: true });
  }
  const failed = checks.filter((c) => !c.ok).length;
  console.log(`\n${checks.length - failed}/${checks.length} 通過${aborted ? "（流程中斷）" : ""}`);
  process.exit(failed || aborted ? 1 : 0);
}

await main();
