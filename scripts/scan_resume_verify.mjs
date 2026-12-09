// V3.3-A（#447）：「掃描 → 離開頁面 → 重新進入 → 繼續掃描」連續兩輪的真瀏覽器＋本機真後端驗證。
//
//   npm run build
//   PLAYWRIGHT_CHROMIUM_PATH=/opt/pw-browsers/chromium node scripts/scan_resume_verify.mjs
//
// 驗證站：`scripts/scan_resume_verify_server.py`（包住 opportunity_verify_server.py：只連本機 Postgres
// `ocscanresume`、行程內網路閘擋掉一切對外連線、固定測試資料、每次抓鏈等 CHAIN_DELAY 秒、
// 「進度停了多久算離開頁面」縮短到 STALE_SECONDS 秒）。
//
// 流程（桌面 viewport）：SU 登入 → 加入 5 檔關注 → 「刷新我的關注」→ 做到一半**關掉頁面**（伺服器那一批還在跑）
// → 重新開頁面：看到「已中斷」→ 在對方那一批還沒做完時按「繼續上次掃描」（拿不到執行鎖：必須維持「已中斷」並寫明
// 原因、不能停在沒人驅動的「進行中」）→ 對方做完後再按「繼續」→ 再離開一次、再繼續 → 走完。
// 全程的斷言：已完成的分析師資料與選擇權鏈**每一檔只抓一次**（0 重抓）、被擋的對外連線 0。
//
// ⚠ 安全（回報#141 的教訓）：Chromium 一律 `--no-proxy-server`；寫入前先做金絲雀（nonce、health 是 postgres 且沒有
// 部署 commit、試寫落在本機資料庫）；SU 密碼每次隨機產生、只給本機驗證站、不印出。不截圖。
import { execFileSync, spawn } from "node:child_process";
import { randomBytes } from "node:crypto";
import { existsSync, mkdtempSync, rmSync } from "node:fs";
import { tmpdir } from "node:os";
import { dirname, join, resolve } from "node:path";
import { fileURLToPath } from "node:url";

import { chromium } from "@playwright/test";

const ROOT = resolve(dirname(fileURLToPath(import.meta.url)), "..");
const PG = { host: "127.0.0.1", port: "55432", user: "postgres" };
const DB = "ocscanresume";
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
  const child = spawn(PYTHON, [join(ROOT, "scripts/scan_resume_verify_server.py"), ...args],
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

async function main() {
  if (!existsSync(join(ROOT, "dist/index.html"))) abort("找不到 dist/：先跑 npm run build");
  resetDatabase();
  const tmp = mkdtempSync(join(tmpdir(), "oc-resume-verify-"));
  const cert = join(tmp, "cert.pem"), key = join(tmp, "key.pem");
  execFileSync("openssl", ["req", "-x509", "-newkey", "rsa:2048", "-nodes", "-keyout", key, "-out", cert,
                           "-days", "1", "-subj", "/CN=127.0.0.1"], { stdio: "ignore" });
  const server = startServer(["--dsn", DSN, "--port", String(PORT), "--cert", cert, "--key", key,
                              "--chain-delay", String(CHAIN_DELAY), "--stale-seconds", String(STALE_SECONDS)]);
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
    let page = await ctx.newPage();
    await uiLogin(page, secrets.OC_VERIFY_SU_PASSWORD);
    check("SU 登入", (await api(page, "GET", "/api/auth/status")).body?.role === "superuser");
    for (const s of WATCH) {
      const r = await api(page, "POST", "/api/opportunity/watchlist", { body: { symbol: s } });
      if (![200, 201].includes(r.status)) abort(`加入關注 ${s} 失敗：${r.status} ${JSON.stringify(r.body)}`);
    }
    const base = await stats(page);

    // ---- 第 1 輪：開始 → 離開頁面 ----
    await openOpportunity(page);
    await page.getByRole("button", { name: "刷新我的關注" }).click();
    // 等第一批分析師資料發布、第一個選擇權批次開始（那一批要 ~6 秒），就關掉頁面
    await waitScan(page, (s) => s.scan?.published?.consensus >= 2, "第一批共識已發布");
    await page.waitForTimeout(700);
    const midScan = (await scanState(page)).scan;
    await page.close();                                   // ← 離開頁面（伺服器那一批還在跑）
    check("離開頁面時掃描還沒做完（還有待辦）", midScan.pending > 0, { status: midScan.status, ...midScan.published });

    // ---- 重新進入：看到已中斷（頁面關閉）；在對方那一批還沒做完時按「繼續」──
    page = await ctx.newPage();
    await openOpportunity(page);
    const interrupted1 = await waitScan(page, (s) => s.scan?.status === "interrupted", "掃描被判為已中斷（離開頁面）", 15000);
    check("重新進入：伺服器判定為中斷（page_closed 或執行鎖被占著），不是沒人驅動的「進行中」",
          ["page_closed", "another_run_active"].includes(interrupted1.scan.interrupt.reason), interrupted1.scan.interrupt.reason);
    const continueBtn = () => page.getByRole("button", { name: /^繼續上次掃描/ });
    await continueBtn().waitFor();
    check("重新進入：「繼續上次掃描」按鈕存在且可按", await continueBtn().isEnabled());
    const lockWindow = (await stats(page)).chain_fetches;       // 對方那一批的進度（只供比較）
    await continueBtn().click();
    // 對方那一批（~6 秒）多半還在跑：拿不到執行鎖 → 必須維持「已中斷」並寫明原因，按鈕回來
    await page.waitForTimeout(800);
    const afterBusy = (await scanState(page)).scan;
    const sawBusy = afterBusy.status === "interrupted" && afterBusy.interrupt.reason === "another_run_active";
    const sawDriving = await page.getByRole("button", { name: "掃描進行中……" }).count() > 0
      || (afterBusy.status === "running" && afterBusy.interrupt === null);
    check("按繼續後：拿不到鎖就維持「已中斷」並寫明原因；拿到鎖就開始往下做（兩者都不是沒人驅動的進行中）",
          sawBusy || sawDriving, { reason: afterBusy.interrupt?.reason, status: afterBusy.status, lockWindow });
    if (sawBusy) {
      check("拿不到鎖時畫面寫出原因與「最晚」釋放時間，沒有捏造恢復時間",
            (await page.getByText(/另一個更新正在執行/).count()) > 0
            && (await page.getByText(/最晚台灣時間/).count()) > 0
            && afterBusy.interrupt.resume_at === null);
      check("拿不到鎖後按鈕回來，可以再按", await continueBtn().isEnabled());
    }

    // ---- 第 2 輪：繼續做；做到一半再離開一次；再繼續 ----
    if (sawBusy) { await sleep(Math.round(CHAIN_DELAY * 2 * 1000)); await continueBtn().click(); }
    await waitScan(page, (s) => s.scan?.status === "running" && s.scan.published?.strategies >= 1, "繼續後有選擇權成果", 40000);
    await page.waitForTimeout(500);
    const mid2 = (await scanState(page)).scan;
    await page.close();                                   // ← 第二次離開
    page = await ctx.newPage();
    await openOpportunity(page);
    await waitScan(page, (s) => s.scan === null || s.scan.status === "interrupted", "第二次離開後的狀態", 20000);
    for (let i = 0; i < 20; i++) {
      const s = await scanState(page);
      if (s.scan === null) break;
      if (s.scan.status === "interrupted" && await continueBtn().count() > 0 && await continueBtn().isEnabled()) {
        await continueBtn().click();
      }
      await sleep(1500);
    }
    const done = await waitScan(page, (s) => s.scan === null, "掃描走完", 90000);
    const last = done.last_published;
    check("兩輪離開頁面、重新進入、繼續之後，同一個掃描走完（不是重開新的）",
          last?.scan_id === midScan.scan_id && ["complete", "partial"].includes(last.status), { status: last?.status });
    check("已發布成果：5 檔關注的共識都已發布、策略都有結果", last.published.consensus === WATCH.length
          && last.published.strategies >= 1, last.published);

    // ---- 零重抓：分析師資料與選擇權鏈每一檔只抓一次 ----
    const final = await stats(page);
    const analyst = final.analyst_fetches - base.analyst_fetches;
    const chains = final.chain_fetches - base.chain_fetches;
    check(`分析師資料每一檔只抓一次（掃描期間 ${analyst} 次＝${WATCH.length} 檔）`, analyst === WATCH.length, { analyst });
    check(`選擇權鏈每一檔只抓一次（掃描期間 ${chains} 次＝${WATCH.length} 檔）`, chains === WATCH.length, { chains });
    check("被擋的對外連線 0 次", final.blocked_connections === 0, final.blocked_targets);
    check("離開頁面時的進度沒有倒退（第二次離開時成果數不少於第一次）",
          mid2.published.consensus >= midScan.published.consensus);
    await ctx.close();
  } catch (e) {
    aborted = Boolean(e.abort);
    if (!e.abort) { console.error(e); console.error(server.log().slice(-1500)); }
    check("流程沒有中途出錯", false, String(e.message ?? e).split("\n")[0]);
  } finally {
    await browser?.close();
    server.child.kill("SIGTERM");
    rmSync(tmp, { recursive: true, force: true });
  }
  const failed = checks.filter((r) => !r.ok);
  console.log(JSON.stringify({ checks: checks.length, passed: checks.length - failed.length, failed: failed.length }, null, 2));
  process.exit(aborted ? 3 : failed.length ? 1 : 0);
}

await main();
