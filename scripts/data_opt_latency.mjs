// DATA-OPTIMIZATION-001：分析師頁「點進去 → 排行榜看得到／可操作」的延遲分解（真瀏覽器＋本機真後端）。
//
//   npm run build
//   PLAYWRIGHT_CHROMIUM_PATH=/opt/pw-browsers/chromium node scripts/data_opt_latency.mjs [out.json]
//
// 量測站：`scripts/data_opt_latency_server.py`（只連本機 Postgres `ocdataopt`、行程內網路閘只准 loopback、
// Production 規模種子、每個 /api 回 Server-Timing）。只量測、不改產品程式；不截圖。
//
// 情境（Owner 指定）：B 首次進入（服務已暖機）、C 已瀏覽過再切回、D 重新整理、E 展開一檔；
// A（冷啟動）在本機只能量「應用程式那一段」（import＋create_app＋_ensure_schema，由量測站啟動時回報），
// Vercel 平台與 Neon 喚醒那段由 Production /api/health 探針另外量（見報告）。
//
// 量測站設定 × 網路設定：
//   db-local／local        ＝本機 Postgres 0 RTT、瀏覽器不加延遲（純程式成本）
//   neon-emulated／local   ＝每個 SQL +1.5 ms、每次開連線 +30 ms（iad1↔Neon，由 Production 健康檢查配對探針校準，見報告）
//   tw-emulated／tw        ＝上面＋每個 /api +200 ms（CDN 節點↔iad1，【推估】），瀏覽器端最少 30 ms、30 Mbps
//   tw-emulated／tw-mobile ＝同上＋CPU 4× 降速、10 Mbps、390×844 視窗
//
// ⚠ 安全：Chromium 一律 `--no-proxy-server`；金絲雀（nonce＋health 是 postgres 且沒有部署 commit）通過才繼續；
// SU 密碼每次隨機、只給本機量測站、不印出。
import { execFileSync, spawn } from "node:child_process";
import { randomBytes } from "node:crypto";
import { existsSync, mkdtempSync, writeFileSync } from "node:fs";
import { tmpdir } from "node:os";
import { dirname, join, resolve } from "node:path";
import { fileURLToPath } from "node:url";

import { chromium, request as pwRequest } from "@playwright/test";

const ROOT = resolve(dirname(fileURLToPath(import.meta.url)), "..");
const PG = { host: "127.0.0.1", port: "55432", user: "postgres" };
const DB = "ocdataopt";
const DSN = `postgresql://${PG.user}@${PG.host}:${PG.port}/${DB}`;
const PORT = Number(process.env.OC_VERIFY_PORT ?? 8492);
const BASE = `https://127.0.0.1:${PORT}`;
const PYTHON = [join(ROOT, ".venv/bin/python")].find((p) => existsSync(p)) ?? "python3";
const REPS = Number(process.env.OC_REPS ?? 5);
const VARIANT = (process.env.OC_VARIANT ?? "baseline").split(",");
const ONLY = process.env.OC_CONFIGS ? process.env.OC_CONFIGS.split(",") : null;
const OUT = process.argv[2] ?? null;

// 瀏覽器端（CDP）只模擬「使用者 ↔ 附近 CDN 節點」：每請求最少 30 ms＋頻寬＋CPU；
// 「CDN 節點 ↔ iad1 函式」的 200 ms 由量測站 `--api-delay-ms` 加在每個 /api 上（與伺服器時間相加）。
const PROFILES = {
  local: { latency: 0, down: 0, cpu: 1, viewport: { width: 1280, height: 900 } },
  tw: { latency: 30, down: 30e6 / 8, cpu: 1, viewport: { width: 1280, height: 900 } },
  "tw-mobile": { latency: 30, down: 10e6 / 8, cpu: 4, viewport: { width: 390, height: 844 } },
};

const secrets = {
  OC_VERIFY_SU_PASSWORD: randomBytes(18).toString("base64url"),
  OC_VERIFY_SA_PASSWORD: randomBytes(18).toString("base64url"),
  OC_VERIFY_CRON_SECRET: randomBytes(18).toString("base64url"),
  OC_VERIFY_NONCE: randomBytes(12).toString("hex"),
};
const pgArgs = ["-h", PG.host, "-p", PG.port, "-U", PG.user];
const sleep = (ms) => new Promise((r) => setTimeout(r, ms));
const median = (xs) => { const s = [...xs].sort((a, b) => a - b); return s.length ? s[Math.floor(s.length / 2)] : null; };

function startServer(extra) {
  const env = { ...process.env, ...secrets, PYTHONPATH: ROOT };
  for (const k of ["HTTPS_PROXY", "HTTP_PROXY", "https_proxy", "http_proxy", "ALL_PROXY", "all_proxy",
                   "DATABASE_URL", "POSTGRES_URL", "POSTGRES_PRISMA_URL", "DATABASE_URL_POOLED",
                   "POSTGRES_URL_NON_POOLING"]) delete env[k];
  const child = spawn(PYTHON, [join(ROOT, "scripts/data_opt_latency_server.py"), ...extra],
                      { cwd: ROOT, env, stdio: ["ignore", "pipe", "pipe"] });
  let log = "";
  child.stdout.on("data", (c) => { log += c.toString(); });
  child.stderr.on("data", (c) => { log += c.toString(); });
  return { child, log: () => log };
}

async function waitReady(api, server) {
  for (let i = 0; i < 600; i++) {
    const r = await api.get(`${BASE}/__verify/stats`).catch(() => null);
    if (r?.ok()) return r.json();
    if (server.child.exitCode !== null) throw new Error(`量測站提早結束：\n${server.log().slice(-3000)}`);
    await sleep(500);
  }
  throw new Error(`量測站沒有起來：\n${server.log().slice(-3000)}`);
}

function startupInfo(log) {
  const line = log.split("\n").find((l) => l.startsWith("{\"seed\""));
  return line ? JSON.parse(line) : null;
}

async function uiLogin(page, password) {
  await page.goto(`${BASE}/#/settings`);
  const input = page.locator("input[type=password]:visible").first();
  await input.waitFor({ timeout: 30000 });
  await input.fill(password);
  const reloaded = page.waitForEvent("load");
  await page.locator("button:visible", { hasText: /^登入$/ }).first().click();
  await reloaded;
  await page.waitForLoadState("networkidle");
}

const inPage = (page, method, path, body) => page.evaluate(async ([m, p, b]) => {
  const r = await fetch(p, { method: m, headers: b ? { "Content-Type": "application/json" } : {},
                             body: b ? JSON.stringify(b) : undefined });
  let json = null;
  try { json = await r.json(); } catch { /* */ }
  return { status: r.status, body: json };
}, [method, path, body]);

/** 目前頁面上「排行榜列」與「列上的走勢圖」數量。 */
const ROWS = "[data-row-key]";
async function waitRows(page) {
  return page.waitForFunction((sel) => {
    const rows = document.querySelectorAll(sel);
    return rows.length > 0 ? performance.now() : false;
  }, ROWS, { polling: "raf", timeout: 60000 }).then((h) => h.jsonValue());
}
async function waitTrends(page) {
  return page.waitForFunction((sel) => {
    // 列上走勢圖畫出來（svg 內有線段）；沒有走勢資料的列不會有 svg，所以只要求前 5 列（或全部列）有畫。
    const rows = [...document.querySelectorAll(sel)];
    if (rows.length === 0) return false;
    const drawn = rows.filter((r) => r.querySelector("svg:not(.lb-chev) path, svg:not(.lb-chev) polyline"));
    return drawn.length >= Math.min(rows.length, 5) ? { t: performance.now(), rows: rows.length, drawn: drawn.length } : false;
  }, ROWS, { polling: "raf", timeout: 20000 }).then((h) => h.jsonValue())
    .catch(() => page.evaluate((sel) => ({ t: NaN, rows: document.querySelectorAll(sel).length, drawn: 0 }), ROWS));
}

async function resources(page, since) {
  return page.evaluate((t) => performance.getEntriesByType("resource")
    .filter((e) => e.startTime >= t - 1)
    .map((e) => ({
      name: e.name.replace(location.origin, ""), start: e.startTime, reqStart: e.requestStart,
      respStart: e.responseStart, end: e.responseEnd, transfer: e.transferSize, body: e.encodedBodySize,
      server: Object.fromEntries((e.serverTiming ?? []).map((s) => [s.name, s.duration || Number(s.description) || 0])),
    })), since);
}

async function applyProfile(page, prof) {
  const cdp = await page.context().newCDPSession(page);
  await cdp.send("Network.enable");
  await cdp.send("Network.emulateNetworkConditions", {
    offline: false, latency: prof.latency, downloadThroughput: prof.down || -1, uploadThroughput: prof.down || -1 });
  await cdp.send("Emulation.setCPUThrottlingRate", { rate: prof.cpu });
  return cdp;
}

async function measureEntry(page, label) {
  // 從劇本庫切到分析師頁（hash 路由＝點導覽列連結的同一件事）。
  const t0 = await page.evaluate(() => { const t = performance.now(); location.hash = "#/opportunity"; return t; });
  const tRows = await waitRows(page);
  const tr = await waitTrends(page);
  await page.waitForLoadState("networkidle");
  const res = (await resources(page, t0)).filter((r) => r.name.startsWith("/api/"));
  return { label, rows_ms: tRows - t0, trends_ms: tr.t - t0, rows: tr.rows, drawn: tr.drawn,
           api: res.map((r) => ({ ...r, start: r.start - t0, respStart: r.respStart - t0, end: r.end - t0 })) };
}

async function measureReload(page) {
  await page.reload();
  const tRows = await waitRows(page);
  const tr = await waitTrends(page);
  await page.waitForLoadState("networkidle");
  const res = await resources(page, 0);
  const nav = await page.evaluate(() => {
    const n = performance.getEntriesByType("navigation")[0];
    return { respStart: n.responseStart, end: n.responseEnd, domInteractive: n.domInteractive, dcl: n.domContentLoadedEventEnd };
  });
  return { label: "D", rows_ms: tRows, trends_ms: tr.t, nav,
           assets: res.filter((r) => !r.name.startsWith("/api/")).map((r) => ({ name: r.name.slice(0, 60), start: r.start, end: r.end, transfer: r.transfer })),
           api: res.filter((r) => r.name.startsWith("/api/")) };
}

async function measureExpand(page) {
  const toggle = page.locator(`${ROWS} .lb-toggle`).first();
  const t0 = await page.evaluate(() => performance.now());
  await toggle.click();
  const tDetail = await page.waitForFunction(() => {
    const d = document.querySelector(".lb-detail");
    return d && !d.querySelector(".lb-detail-loading") && (d.textContent ?? "").length > 200 ? performance.now() : false;
  }, null, { polling: "raf", timeout: 60000 }).then((h) => h.jsonValue());
  await page.waitForLoadState("networkidle");
  const res = (await resources(page, t0)).filter((r) => r.name.startsWith("/api/"));
  await toggle.click();               // 收回去，讓下一輪從同一狀態開始
  return { label: "E", detail_ms: tDetail - t0, api: res.map((r) => ({ ...r, start: r.start - t0, end: r.end - t0 })) };
}

/** 排行榜回應本身在瀏覽器裡的 JSON.parse 成本（同一份回應重抓一次，只計 parse）。 */
async function parseCost(page) {
  return page.evaluate(async () => {
    const e = performance.getEntriesByType("resource").filter((r) => r.name.includes("/api/opportunity/leaderboard?")).pop();
    if (!e) return null;
    const txt = await (await fetch(e.name)).text();
    const times = [];
    for (let i = 0; i < 5; i++) { const t = performance.now(); JSON.parse(txt); times.push(performance.now() - t); }
    times.sort((a, b) => a - b);
    return { bytes: txt.length, parse_ms_median: times[2] };
  });
}

async function runProfile(browser, name, prof, watch) {
  const ctx = await browser.newContext({ viewport: prof.viewport, ignoreHTTPSErrors: true });
  const page = await ctx.newPage();
  await uiLogin(page, secrets.OC_VERIFY_SU_PASSWORD);
  const role = (await inPage(page, "GET", "/api/auth/status")).body?.role;
  if (role !== "superuser") throw new Error(`SU 登入失敗（role=${role}）`);
  for (const s of watch) await inPage(page, "POST", "/api/opportunity/watchlist", { symbol: s });
  await applyProfile(page, prof);
  // 原型（不改產品程式，用 Playwright 攔截模擬「前端已有這份資料」）：
  //   prefetch ＝身分與設定在 App 啟動時就有（或與排行榜並行），進分析師頁不再排隊等它們；
  //   swr      ＝再次進入（C）時先畫上一份排行榜（記憶體快取），背景再驗證（這裡只量「先畫出來」的時間）。
  if (VARIANT.includes("prefetch")) {
    const cached = {};
    for (const p of ["/api/auth/status", "/api/settings"]) cached[p] = (await inPage(page, "GET", p)).body;
    for (const p of Object.keys(cached)) {
      await page.route((u) => new URL(u).pathname === p, (route) => route.request().method() === "GET"
        ? route.fulfill({ status: 200, contentType: "application/json", body: JSON.stringify(cached[p]) })
        : route.continue());
    }
  }
  if (VARIANT.includes("swr")) {
    const boards = new Map();
    page.on("response", async (r) => {
      if (r.url().includes("/api/opportunity/leaderboard?") && r.status() === 200 && !boards.has(r.url())) {
        try { boards.set(r.url(), await r.text()); } catch { /* */ }
      }
    });
    await page.route((u) => u.href.includes("/api/opportunity/leaderboard?"), (route) => boards.has(route.request().url())
      ? route.fulfill({ status: 200, contentType: "application/json", body: boards.get(route.request().url()) })
      : route.continue());
  }
  const out = { profile: name, B: [], C: [], D: [], E: [] };
  for (let i = 0; i < REPS; i++) {
    // B／C：先停在劇本庫，再切到分析師頁；第一次＝B（這個分頁第一次進分析師頁），之後＝C（已瀏覽過再切回）。
    await page.goto(`${BASE}/#/`);
    await page.waitForLoadState("networkidle");
    await page.evaluate(() => performance.clearResourceTimings());
    const first = await measureEntry(page, "B");
    out.B.push(first);
    for (let k = 0; k < 2; k++) {
      await page.evaluate(() => { location.hash = "#/"; });
      await page.waitForLoadState("networkidle");
      await page.evaluate(() => performance.clearResourceTimings());
      out.C.push(await measureEntry(page, "C"));
    }
    out.E.push(await measureExpand(page));
    out.D.push(await measureReload(page));
  }
  out.parse = await parseCost(page);
  await ctx.close();
  return out;
}

function summarize(run) {
  const s = {};
  for (const k of ["B", "C", "D"]) {
    const xs = run[k];
    const lb = xs.map((m) => m.api.find((a) => a.name.startsWith("/api/opportunity/leaderboard?"))).filter(Boolean);
    s[k] = {
      n: xs.length, rows_ms: median(xs.map((m) => m.rows_ms)), trends_ms: median(xs.map((m) => m.trends_ms)),
      api_calls: median(xs.map((m) => m.api.length)),
      leaderboard: lb.length ? {
        start_ms: median(lb.map((a) => a.start)), ttfb_ms: median(lb.map((a) => a.respStart - a.start)),
        download_ms: median(lb.map((a) => a.end - a.respStart)), end_ms: median(lb.map((a) => a.end)),
        body_bytes: median(lb.map((a) => a.body)), transfer_bytes: median(lb.map((a) => a.transfer)),
        server: Object.fromEntries(Object.keys(lb[0].server).map((k2) => [k2, median(lb.map((a) => a.server[k2]))])),
      } : null,
      waterfall: xs[xs.length - 1].api.map((a) => ({ name: a.name.split("?")[0], start: Math.round(a.start), end: Math.round(a.end), body: a.body, app: a.server.app })),
    };
  }
  const e = run.E;
  s.E = { n: e.length, detail_ms: median(e.map((m) => m.detail_ms)),
          api: e[e.length - 1].api.map((a) => ({ name: a.name.split("?")[0], start: Math.round(a.start), end: Math.round(a.end), body: a.body, server: a.server })) };
  s.parse = run.parse;
  return s;
}

async function main() {
  if (!existsSync(join(ROOT, "dist/index.html"))) throw new Error("找不到 dist/：先跑 npm run build");
  if (!ONLY || ONLY.includes("db-local")) {
    execFileSync("dropdb", [...pgArgs, "--if-exists", DB]);
    execFileSync("createdb", [...pgArgs, DB]);
  }
  const tmp = mkdtempSync(join(tmpdir(), "oc-dataopt-"));
  const cert = join(tmp, "cert.pem"), key = join(tmp, "key.pem");
  execFileSync("openssl", ["req", "-x509", "-newkey", "rsa:2048", "-nodes", "-keyout", key, "-out", cert,
                           "-days", "1", "-subj", "/CN=127.0.0.1"], { stdio: "ignore" });
  const api = await pwRequest.newContext({ ignoreHTTPSErrors: true });
  const results = { generated_at: new Date().toISOString(), reps: REPS, servers: {} };
  const configs = [
    { name: "db-local", args: ["--seed"], profiles: ["local"] },
    { name: "neon-emulated", args: ["--db-stmt-delay-ms", "1.5", "--db-connect-delay-ms", "30"], profiles: ["local"] },
    { name: "tw-emulated", args: ["--db-stmt-delay-ms", "1.5", "--db-connect-delay-ms", "30", "--api-delay-ms", "200"],
      profiles: ["tw", "tw-mobile"] },
    { name: "tw-emulated-layer1", args: ["--db-stmt-delay-ms", "1.5", "--db-connect-delay-ms", "30", "--api-delay-ms", "200",
                                         "--layer1"], profiles: ["tw", "tw-mobile"] },
  ].filter((c) => (ONLY ? ONLY.includes(c.name) : c.name !== "tw-emulated-layer1"));
  results.variant = VARIANT;
  // 只跑實驗設定時（沒有 db-local），資料庫沿用上一次基準量測灌好的種子，不重建。
  if (!configs.some((c) => c.args.includes("--seed"))) {
    const n = Number(execFileSync("psql", ["-X", "-qtA", ...pgArgs, "-d", DB, "-c", "SELECT count(*) FROM consensus_published"],
                                  { encoding: "utf8" }).trim());
    if (!(n > 400)) throw new Error("資料庫沒有種子：先跑一次基準（含 db-local）");
  }
  const browser = await chromium.launch({ executablePath: process.env.PLAYWRIGHT_CHROMIUM_PATH || undefined,
                                          args: ["--no-sandbox", "--disable-dev-shm-usage", "--no-proxy-server"] });
  try {
    for (const cfg of configs) {
      const server = startServer(["--dsn", DSN, "--port", String(PORT), "--cert", cert, "--key", key, ...cfg.args]);
      try {
        const st = await waitReady(api, server);
        if (st.nonce !== secrets.OC_VERIFY_NONCE || st.label !== `postgres:${DB}`) throw new Error("金絲雀失敗：不是本次的本機量測站");
        const health = await (await api.get(`${BASE}/api/health`)).json();
        if (health?.storage !== "postgres" || health?.backend?.commit !== null) throw new Error("金絲雀失敗：health 不像本機站");
        const info = startupInfo(server.log());
        console.log(`OK    ${cfg.name}：金絲雀通過；啟動 ${JSON.stringify(info)}`);
        // 取推薦清單前 7 檔當關注（都有策略結果 → 加入關注不會觸發自動補齊）。
        const picks = JSON.parse(execFileSync("psql", ["-X", "-qtA", ...pgArgs, "-d", DB, "-c",
          "SELECT coalesce(json_agg(symbol ORDER BY symbol), '[]') FROM (SELECT symbol FROM opportunity_analysis ORDER BY symbol LIMIT 7) s"],
          { encoding: "utf8" }).trim());
        const out = { startup: info, profiles: {} };
        for (const [name, prof] of Object.entries(PROFILES)) {
          if (!cfg.profiles.includes(name)) continue;
          await api.get(`${BASE}/__verify/timings`);
          const run = await runProfile(browser, name, prof, picks);
          const timings = await (await api.get(`${BASE}/__verify/timings`)).json();
          const lbt = timings.filter((t) => t.path === "/api/opportunity/leaderboard");
          out.profiles[name] = { summary: summarize(run), raw: run,
            server_leaderboard: { n: lbt.length, app_ms: median(lbt.map((t) => t.app_ms)), db_ms: median(lbt.map((t) => t.db_ms)),
                                  conn_ms: median(lbt.map((t) => t.conn_ms)), ser_ms: median(lbt.map((t) => t.ser_ms)),
                                  py_ms: median(lbt.map((t) => t.py_ms)), n_sql: median(lbt.map((t) => t.n)),
                                  conns: median(lbt.map((t) => t.conns)), db_bytes: median(lbt.map((t) => t.dbb)),
                                  resp_bytes: median(lbt.map((t) => t.resp_bytes)) },
            server_by_path: Object.fromEntries([...new Set(timings.map((t) => t.path))].map((p) => {
              const xs = timings.filter((t) => t.path === p);
              return [p, { n: xs.length, app_ms: median(xs.map((t) => t.app_ms)), db_ms: median(xs.map((t) => t.db_ms ?? 0)),
                           conns: median(xs.map((t) => t.conns ?? 0)), n_sql: median(xs.map((t) => t.n ?? 0)),
                           resp_bytes: median(xs.map((t) => t.resp_bytes)) }];
            })) };
          const s = out.profiles[name].summary;
          console.log(`      ${cfg.name}/${name}: B ${Math.round(s.B.rows_ms)}ms（走勢 ${Math.round(s.B.trends_ms)}）`
                      + ` C ${Math.round(s.C.rows_ms)}ms D ${Math.round(s.D.rows_ms)}ms E ${Math.round(s.E.detail_ms)}ms`);
        }
        results.servers[cfg.name] = out;
      } finally {
        server.child.kill("SIGTERM");
        await sleep(1000);
      }
    }
  } finally {
    await browser.close();
    await api.dispose();
  }
  const text = JSON.stringify(results, null, 1);
  if (OUT) writeFileSync(OUT, text);
  else console.log(text.slice(0, 4000));
}

main().catch((e) => { console.error(e); process.exit(1); });
