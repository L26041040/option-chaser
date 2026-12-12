// V3.4-A（#452）：「開始掃描 → 關閉所有瀏覽器 → 後端仍持續產生進度 → 重新開啟看到成果」的真瀏覽器＋本機真後端驗證。
//
//   npm run build
//   PLAYWRIGHT_CHROMIUM_PATH=/opt/pw-browsers/chromium node scripts/scan_background_verify.mjs
//
// 驗證站：`scripts/scan_background_verify_server.py`（只連本機 Postgres `ocscanbg`、行程內網路閘擋掉一切對外連線、
// 固定測試資料；用 `InMemoryWake` 當 Queue 的替身、一條背景執行緒扮演 Vercel 的推送消費端——到期就呼叫
// `GET /api/cron/scan-wake`，**不經過任何瀏覽器**）。
//
// 流程：SU 登入 → 加入 5 檔關注 → 「刷新我的關注」→ 畫面顯示「背景掃描中」→ 按「暫停」（之後沒有任何進度、任何上游請求）
// → 「繼續上次掃描」→ **關閉整個瀏覽器** → 只用資料庫（唯一真相）觀察：掃描自己走完，且分好幾次喚醒 → 開一個全新的
// 瀏覽器重新登入：看到「掃描完成」與成果。斷言：分析師資料與選擇權鏈每一檔只抓一次（暫停／繼續／換瀏覽器都 0 重抓）、
// 被擋的對外連線 0。
//
// ⚠ 安全（回報#141 的教訓）：Chromium 一律 `--no-proxy-server`；寫入前先做金絲雀；SU 密碼每次隨機產生、只給本機驗證站、
// 不印出。不截圖。
import { execFileSync, spawn } from "node:child_process";
import { randomBytes } from "node:crypto";
import { existsSync, mkdtempSync, rmSync } from "node:fs";
import { tmpdir } from "node:os";
import { dirname, join, resolve } from "node:path";
import { fileURLToPath } from "node:url";

import { chromium } from "@playwright/test";

const ROOT = resolve(dirname(fileURLToPath(import.meta.url)), "..");
const PG = { host: "127.0.0.1", port: "55432", user: "postgres" };
const DB = "ocscanbg";
const DSN = `postgresql://${PG.user}@${PG.host}:${PG.port}/${DB}`;
const PORT = Number(process.env.OC_VERIFY_PORT ?? 8471);
const BASE = `https://127.0.0.1:${PORT}`;
const PYTHON = process.env.OC_VERIFY_PYTHON
  ?? [join(ROOT, ".venv/bin/python"), "/home/user/option-chaser/.venv/bin/python"]
    .find((p) => existsSync(p)) ?? "python3";
const CHAIN_DELAY = 3.0;      // 秒：一批（2 檔）約 6 秒，才有「離開頁面時伺服器那一批還在跑」的空檔
const STALE_SECONDS = 1.0;    // 秒：進度停了這麼久就算離開頁面（產品是 120 秒；判斷邏輯不變）
const WATCH = ["AAPL", "MSFT", "NVDA", "AMZN", "GOOGL"];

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

async function dbScan() {
  const row = sql("SELECT status || '|' || coalesce(interrupt_reason,'') || '|' || coalesce((v32::jsonb)->'bg'->>'mode','') "
    + "|| '|' || coalesce((v32::jsonb)->'bg'->>'seq','0') || '|' || coalesce((v32::jsonb)->'bg'->>'paused','') "
    + "FROM scan_runs ORDER BY started_at DESC LIMIT 1");
  const [status, reason, mode, seq, paused] = row.split("|");
  const items = Number(sql("SELECT count(*) FROM scan_items"));
  const strategies = Number(sql("SELECT count(*) FROM scan_items WHERE status = 'done'"));
  return { status, reason, mode, seq: Number(seq), paused: paused === "true", items, strategies };
}

async function waitDb(pred, what, timeoutMs = 60000) {
  const t0 = Date.now();
  for (;;) {
    const st = await dbScan();
    if (pred(st)) return st;
    if (Date.now() - t0 > timeoutMs) abort(`等不到：${what}；最後狀態 ${JSON.stringify(st)}`);
    await sleep(400);
  }
}

async function main() {
  if (!existsSync(join(ROOT, "dist/index.html"))) abort("找不到 dist/：先跑 npm run build");
  resetDatabase();
  const tmp = mkdtempSync(join(tmpdir(), "oc-bg-verify-"));
  const cert = join(tmp, "cert.pem"), key = join(tmp, "key.pem");
  execFileSync("openssl", ["req", "-x509", "-newkey", "rsa:2048", "-nodes", "-keyout", key, "-out", cert,
                           "-days", "1", "-subj", "/CN=127.0.0.1"], { stdio: "ignore" });
  const server = startServer(["--dsn", DSN, "--port", String(PORT), "--cert", cert, "--key", key,
                              "--chain-delay", "1.5", "--stale-seconds", "120"]);
  let browser, browser2;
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
    await uiLogin(page, secrets.OC_VERIFY_SU_PASSWORD);
    check("SU 登入", (await api(page, "GET", "/api/auth/status")).body?.role === "superuser");
    for (const s of WATCH) {
      const r = await api(page, "POST", "/api/opportunity/watchlist", { body: { symbol: s } });
      if (![200, 201].includes(r.status)) abort(`加入關注 ${s} 失敗：${r.status} ${JSON.stringify(r.body)}`);
    }
    const base = await stats(page);

    // ---- 開始：背景任務接手 ----
    await openOpportunity(page);
    await page.getByRole("button", { name: "刷新我的關注" }).click();
    const started = await waitScan(page, (s) => s.scan?.driver === "background", "背景任務接手", 20000);
    check("開始後掃描由背景任務接手（driver=background、phase=背景掃描中）",
          started.scan.driver === "background" && started.scan.phase === "background_running", started.scan.phase);
    check("畫面顯示「背景掃描中」與說明", (await page.getByText("背景掃描中").count()) > 0
          && (await page.getByText(/離開頁面、關閉瀏覽器都會繼續/).count()) > 0);

    // ---- 手動暫停：之後沒有任何進度、任何上游請求 ----
    await page.getByRole("button", { name: "暫停" }).click();
    const paused = await waitDb((s) => s.paused && s.status === "interrupted_v2", "手動暫停", 20000);
    await sleep(2500);                                            // 讓進行中的那一批（最多一批）結束
    const frozen = { db: await dbScan(), st: await stats(page) };
    await sleep(6000);                                            // 工作者一直在，但暫停後不該有任何動作
    const later = { db: await dbScan(), st: await stats(page) };
    check("手動暫停：6 秒內沒有新進度、0 次新的上游請求",
          JSON.stringify(later.db) === JSON.stringify(frozen.db)
          && later.st.analyst_fetches === frozen.st.analyst_fetches
          && later.st.chain_fetches === frozen.st.chain_fetches, { paused: paused.reason });
    check("畫面顯示「已手動暫停」與「繼續上次掃描」", (await page.getByText("已手動暫停").count()) > 0
          && await page.getByRole("button", { name: /^繼續上次掃描/ }).isEnabled());

    // ---- 繼續 → 關閉整個瀏覽器 ----
    await page.getByRole("button", { name: /^繼續上次掃描/ }).click();
    await waitScan(page, (s) => s.scan === null || s.scan.driver === "background", "繼續後回到背景", 20000);
    const beforeClose = await dbScan();
    await ctx.close();
    await browser.close();                                         // ← 關閉所有瀏覽器
    browser = null;
    check("關閉瀏覽器時掃描還沒做完", ["running_v2", "interrupted_v2"].includes(beforeClose.status)
          && beforeClose.strategies < WATCH.length, beforeClose);

    // ---- 沒有任何瀏覽器：只看資料庫（唯一真相）----
    const t0 = Date.now();
    const done = await waitDb((s) => ["complete", "partial"].includes(s.status), "沒有瀏覽器的情況下掃描自己走完", 120000);
    check(`沒有任何瀏覽器，後端自己把掃描做完（${Math.round((Date.now() - t0) / 1000)} 秒）`, true, done);
    check("做完靠的是背景喚醒（Queue 替身送來、消費端呼叫內部端點），不是任何瀏覽器的請求",
          done.seq >= beforeClose.seq + 1 && /WAKE seq=\d+ -> .*"result": ?"done"/.test(server.log()),
          { before: beforeClose.seq, after: done.seq });
    check("全部 5 檔的選擇權分析都有成果", done.strategies >= WATCH.length, done);
    check("伺服器日誌沒有失敗的喚醒", !/WAKE seq=\d+ FAILED/.test(server.log()), null);

    // ---- 重新開啟：全新的瀏覽器看得到成果 ----
    browser2 = await chromium.launch({
      executablePath: process.env.PLAYWRIGHT_CHROMIUM_PATH || undefined,
      args: ["--no-sandbox", "--disable-dev-shm-usage", "--no-proxy-server"],
    });
    const ctx2 = await browser2.newContext({ viewport: { width: 1280, height: 900 }, ignoreHTTPSErrors: true });
    const page2 = await ctx2.newPage();
    await uiLogin(page2, secrets.OC_VERIFY_SU_PASSWORD);
    await openOpportunity(page2);
    await page2.getByText("掃描完成").first().waitFor({ timeout: 20000 });
    check("重新開啟頁面：顯示「掃描完成」", (await page2.getByText("掃描完成").count()) > 0);
    const state = (await api(page2, "GET", "/api/opportunity/scan")).body;
    check("重新開啟頁面：沒有未完成的掃描、有上次完成的成果",
          state.scan === null && state.last_published?.published?.strategies >= WATCH.length, state.last_published?.published);

    // ---- 零重抓、零對外連線 ----
    const final = await stats(page2);
    const analyst = final.analyst_fetches - base.analyst_fetches;
    const chains = final.chain_fetches - base.chain_fetches;
    check(`分析師資料每一檔只抓一次（${analyst} 次＝${WATCH.length} 檔；暫停、繼續、換瀏覽器都 0 重抓）`, analyst === WATCH.length, { analyst });
    check(`選擇權鏈每一檔只抓一次（${chains} 次＝${WATCH.length} 檔）`, chains === WATCH.length, { chains });
    check("被擋的對外連線 0 次", final.blocked_connections === 0, final.blocked_targets);
    await ctx2.close();
  } catch (e) {
    aborted = Boolean(e.abort);
    if (!e.abort) { console.error(e); console.error(server.log().slice(-1500)); }
    check("流程沒有中途出錯", false, String(e.message ?? e).split("\n")[0]);
  } finally {
    await browser?.close();
    await browser2?.close();
    server.child.kill("SIGTERM");
    rmSync(tmp, { recursive: true, force: true });
  }
  const failed = checks.filter((r) => !r.ok);
  console.log(JSON.stringify({ checks: checks.length, passed: checks.length - failed.length, failed: failed.length }, null, 2));
  process.exit(aborted ? 3 : failed.length ? 1 : 0);
}

await main();
