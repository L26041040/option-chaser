# Vercel 部署（新前端輪，V1／#48；V10／#58 Cutover 後為唯一前端）

新前端是 **Vercel 整包**：靜態前端（Vite＋React＋TypeScript）＋Python
serverless API（FastAPI，直接 import 既有 `option_chaser/` 引擎）。舊
Streamlit 前端（`webapp/`）已於 V10（#58）移除，本文件描述的架構是
唯一的正式前端。

## 一次性設定（需求方操作）

1. 到 <https://vercel.com/new> 匯入 GitHub repo `L26041040/option-chaser`
2. Framework Preset 應自動偵測為 **Vite**；Root Directory 保持 repo 根目錄
3. 按 Deploy

Vercel 會自動：

- `npm install` → `npm run build` → 靜態檔輸出到 `dist/`
- 依 `pyproject.toml` 安裝 Python 依賴，把 `api/index.py` 部署成
  serverless function（`vercel.json` 設 Fluid Compute 與 `maxDuration: 300`，V3-01／#410；一次分析的
  抓鏈＋計算要在這個時限內完成）

之後每次 push 到 master 就自動重新部署。

### ⚠ 專案模式必須是 Vite，不能是「Python 後端框架」

`vercel.json` 的 `"framework": "vite"` 是必要的，且 `pyproject.toml`
**不可以**有 `[tool.vercel]` 區段。實測過的坑（2026-08-02）：加上
`[tool.vercel] entrypoint` 之後，Vercel 把整個專案判定成 Python 後端
框架——build log 只剩 `Installing required dependencies from
pyproject.toml`，完全不跑 npm/vite build（前端根本沒被建置），而且
依賴改從 `pyproject.toml` 裝（那裡沒有 fastapi），函式啟動即
`FUNCTION_INVOCATION_FAILED`。

### 路由：單一函式＋catch-all rewrite

`vercel.json` 把 `/api/(.*)` 全部 rewrite 到唯一的函式 `api/index.py`，
由 FastAPI 依**原始路徑**自己路由。這點是實測確認的（2026-08-03）：
對 `/api/probe/scenarios/abc/archive` 打進來時，app 回的是 FastAPI 自己
的 404 而不是 rewrite 目的地的 200，證明 ASGI 收到的是原始路徑。因此
動態路徑（`/api/scenarios/{id}/archive`）可以正常運作，不需要為每條
路由各開一個檔案。

## 接上 Neon Postgres（V2／#50，需求方操作一次）

劇本資料要跨裝置、跨重新部署存活，需要一個雲端資料庫。用 Vercel
Marketplace 的 Neon 免費層，全程在 Vercel 後台點：

1. 打開專案 → 上方 **Storage** 分頁
2. **Create Database** → 選 **Neon**（Serverless Postgres）
3. 方案選 **Free**，Region 選離 Function 近的（本專案函式在 `iad1`
   ＝ US East，資料庫也挑 US East 可省往返時間）
4. 建立時會要你授權 Neon 存取這個 Vercel 專案——按同意
5. 建好後在 **Connect Project** 把它連到 `option-chaser` 專案，
   Environment 三個（Production／Preview／Development）都勾

> **警告：Preview 與 Production 會連到同一個資料庫。** 上面「三個環境都勾」的結果是：資料庫連線變數是同一筆、同時套用
> production／preview／development，Neon 又只有一條 `main` 分支（2026-12-07 唯讀查證，
> `docs/research/evidence/v3.1-closeout/production-readonly-audit.json`）。Preview 部署第一個碰資料庫的請求會對**正式庫**
> 執行 schema 初始化（`PostgresStorage._ensure_schema()`），而且在 Preview 登入 SU／SA 後的操作改的是正式資料。
> 要安全地用 Preview，先在 Neon 建一條專給 Preview 的分支，再在 Vercel 以**只給 preview**的資料庫變數覆寫
> （或用 Neon 整合的「每個 Preview 一條分支」選項）；做完之前不要打開 Preview 網址。

連好之後 Vercel 會自動把連線字串注入成環境變數（`DATABASE_URL`、
`POSTGRES_URL`、`POSTGRES_PRISMA_URL` 等數個別名），**不需要手動貼**。
程式會依序找這些變數（見 `api_app/storage/factory.py`），優先用連線池
端點——serverless 每次請求開新連線，走 pooler 才不會把連線數用光。

### 確認接上了沒

打 `/api/health`，看 `storage` 欄位：

- **`postgres`** ＝ 接上了，資料會存活
- **`memory`** ＝ 環境變數沒讀到，資料**存在函式記憶體裡、隨時消失**。
  這是刻意讓它「看得見」而不是靜默丟資料——看到這個就回去檢查
  Connect Project 有沒有把三個 Environment 都勾到。

⚠ 注入環境變數後要**重新部署一次**才會生效（環境變數是建置時綁定的）。

### 跨重啟存活驗證

1. `POST /api/scenarios`（body：`{"symbol":"TLT","target_price":120,
   "target_month":"2028-05"}`）建立一筆
2. 在 Vercel 後台 **Redeploy**
3. `GET /api/scenarios` ——那筆還在＝驗證通過

## 啟用排程：設定 `CRON_SECRET`（V2-02／#403，V3-01／#410，**必要**）

**現況（2026-11-30 台灣）**：Agent 經 Owner 授權，用 Vercel 工具在 Production 建立了
`CRON_SECRET`（sensitive 類型，只給 Production；值沒有寫進任何檔案、Issue 或回報）。
環境變數在部署時綁定，所以**下一次 Production 部署之後**才生效；在那之前，`vercel.json`
裡所有 cron（利率預熱、匿名清理、每日摘要；V3.1 起已沒有任何分析師資料或選擇權的自動更新排程）仍被
`_cron_authorized()` 回 **401**，什麼都沒做。

下面是手動設定或輪替的步驟（Agent 權限不足或要換值時用）。程式刻意 fail-closed：沒有 secret 就一律拒絕，也**不**接受
`x-vercel-cron`、User-Agent 之類可以偽造的 header。每日
摘要會照實顯示「排程尚未執行」，直到下面的步驟做完、cron 真的授權成功跑過一次。

步驟（不要把值貼到任何對話、issue 或 commit 裡）：

1. 在自己的電腦產生一個隨機值（至少 32 個字元），例如：
   `python3 -c "import secrets; print(secrets.token_urlsafe(48))"`
   或 `openssl rand -base64 48`
2. Vercel → 專案 → **Settings** → **Environment Variables** → **Add**：
   - Key：`CRON_SECRET`
   - Value：第 1 步的值
   - Environments：勾 **Production**（cron 只在 Production 觸發；不需要 Preview）
   - 跟 `SUPERUSER_PASSWORD`／`SUPERADMIN_PASSWORD`／`ABUSE_HASH_KEY` 都用不同的值
3. **Redeploy** Production（環境變數在部署時綁定，不重新部署不會生效）。
4. 驗證（皆不需要知道 secret）：Vercel → 專案 → **Logs**，篩 `/api/cron/warm-rate-cache`
   （每個交易日 UTC 11:00）或 `/api/cron/daily-digest`（每天 UTC 13:00），狀態碼應是 **200**
   （設好之前都是 401）。
5. 輪替：照第 1–3 步換一個新值即可，舊值立即失效。

Vercel 排程觸發 Cron 時會自動帶上 `Authorization: Bearer <CRON_SECRET>`，不需要另外設定
header。分析師資料與選擇權機會的更新只由使用者手動「刷新全部」觸發（沒有排程），預算與中斷規則見
[`docs/spec/options-scanner/manual-scan.md`](spec/options-scanner/manual-scan.md)。

## 背景掃描（V3.4-A／#452）：Vercel Queues ＋ `scan-wake` 消費端

使用者按下「刷新全部」之後，掃描由 **Vercel Queues**（topic `scan-wake`）一則一則叫醒後端接續，關閉所有瀏覽器也會做完。
Neon 的 `scan_runs.v32.bg` 是任務狀態唯一真相；Queue 只負責叫醒。

- **不需要額外設定的部分**：`vercel.json` 已宣告消費端 `api/queues/scan-wake.ts`（`experimentalTriggers: queue/v2beta`、`maxDeliveries: 6`）；
  Python 端以 `vercel-queue` SDK 送訊息，OIDC 權杖取自進來的請求標頭（部署環境預設啟用）。Queues 為 Beta、所有方案含 Hobby 可用，Hobby 內含前 100 萬次 Queue API operations。
- **必要的環境變數**：沿用 `CRON_SECRET`（消費端用它呼叫 `GET /api/cron/scan-wake`；沒設定時消費端拒絕呼叫、掃描退回備援排程）。可選 `SCAN_WAKE_BASE_URL` 覆寫消費端呼叫的後端網址（預設為正式網域）。
- **關閉開關**：環境變數 `OC_SCAN_BACKGROUND=off`（`0／false／no` 亦可）→ 完全不送 Queue 訊息，掃描退回 V3.3 的前端驅動。
- **備援排程**：`/api/cron/scan-watchdog` 每天 06:30、18:30 UTC（兩個獨立排程項目，每項每日一次，符合 Hobby 限制）；只補送遺失的喚醒並就地推進**已存在**的背景掃描，**絕不建立新掃描**。
- **回滾須知**：Queue 訊息綁定部署 ID。回滾前先暫停掃描（`POST /api/opportunity/scan/pause`）；不要在 Preview 啟動掃描（Preview 與 Production 共用同一個 Neon）。
- **尚未在 Vercel 驗證**：推送實際送達、TypeScript 消費端在「Vite ＋ Python」混合建置中的打包、Python `send` 的 OIDC 權杖、排程觸發時間。部署後第一次手動掃描請看 `/api/health` 與 `cron-summary` 日誌（Hobby 只保留 1 小時）。

## Treasury Cron 預熱（SCALE-07／#257，需求方操作一次，選用）

`vercel.json` 已設一個每個交易日 UTC 11:00（約美東早上 6-7 點，視
夏令時）的 Cron，打 `GET /api/cron/warm-rate-cache`，把當天的利率
曲線快取先填新——目的是讓當天第一個真正的使用者不必自己承擔一次
Treasury 冷抓取；**這只是預熱，不是必要條件**——不設定
`CRON_SECRET`、或整個停用 Cron，既有的同步 refresh-on-miss（第一次
真正分析時自己觸發抓取）完全不受影響。

這個端點跟其他 cron 共用同一個 `CRON_SECRET`，設定步驟見上一節「啟用排程」。

Vercel 排程觸發 Cron 時會自動帶上
`Authorization: Bearer <CRON_SECRET>`——不需要另外設定 header。
`CRON_SECRET` 沒設時這個端點對任何請求一律回 401（fail-closed），
不會變成一個誰都打得通的公開端點。

停用／回退：把 `vercel.json` 的 `crons` 區塊整段刪掉即可，行為退回
純 cache-aside（既有同步路徑），零風險。

## S0 最小可觀測性 ＋ 三層角色模型（SCALE-08／#258、spec #307，
需求方操作一次，選用但強烈建議）

`GET /api/ops/metrics` 回答最小運維指標（chain 抓取次數／429
次數／利率股利陳舊備援次數／Treasury 與股利冷抓取次數／刷新耗時／
`results`／`snapshots` 兩表大小與列數／`/history` 讀取量／PB-08
匿名擁有者清理量體＋PB-11 匿名擁有者分佈與 alert 判準），供
rollout 前後比較與未來 chain 共用決策（EG-1）取證用，**不對一般
使用者開放**。這個端點與 Settings 頁的自訂 provider token 設定
（PUT／測試連線／清除，見下方）由同一組**軸二（User Level）**
機制把關——三層角色模型（Normal ＜ Super User ＜ Super Admin，
spec #307），本站唯一的登入入口是 `POST /api/auth/login`。要讓這一層
真的生效：

1. 專案 → **Settings** → **Environment Variables**
2. 新增 `SUPERADMIN_PASSWORD`，值設一個 Owner 自己記得住的字串
   （跟 `CRON_SECRET` 用不同的值——兩者是不同的信任邊界，一個是
   Vercel 排程系統，一個是人類 Owner，輪替其中一把不該連帶影響
   另一把），三個 Environment 都勾
3. 選用：新增 `SUPERUSER_PASSWORD`（較窄的日常角色，能用 Historical
   IV、不受 Scenario 額度／刷新節流限制，但看不到 `/api/ops/metrics`
   與跨 owner 管理面板）——不設定就沒有人能以這一層登入，不影響
   Super Admin
4. 重新部署一次

登入方式：`curl -c cookies.txt -X POST -H 'Content-Type:
application/json' -d '{"password":"<SUPERADMIN_PASSWORD>"}'
https://<部署網址>/api/auth/login`，回應 `{"role":"superadmin"}`
並在 `cookies.txt` 存下持久的角色 session cookie；接著
`curl -b cookies.txt https://<部署網址>/api/ops/metrics` 即可查詢。
兩把密碼皆未設定，或帶錯密碼，`/api/auth/login` 一律回 401，
`/api/ops/metrics` 對任何沒有有效角色 session 的請求也一律回 401
（fail-closed）。

⚠ **`OPS_SECRET`（PB-09／#298）與後來取代它的 `ADMIN_SECRET`（同票）
皆已於 AUTH-03（#310，Anonymous Public Beta 三層角色模型）正式
退役**，由上面的 `SUPERADMIN_PASSWORD` 取代——若專案上還留著這兩個
舊環境變數，可以直接刪除，它們已經沒有任何程式碼在讀取，留著不會
造成安全問題，純粹是死配置。`SUPERUSER_PASSWORD`／
`SUPERADMIN_PASSWORD` 兩把密碼皆無輪替偵測機制：換掉環境變數重新
部署後，既有、尚未登出的角色 session 依然有效（Owner 明確裁示）。

停用／回退：把 `enable_metrics=False` 傳進 `create_app()`（`api/
index.py`）即可，整組觀測記錄變成 no-op；已經寫進 `operational_
metrics` 表的資料不影響任何產品資料，可保留或清空。這個開關與
`SUPERADMIN_PASSWORD` 是否設定無關——即使停用觀測記錄，Super Admin
角色仍然守著自訂 provider token 的讀寫路徑。

## Public Beta 濫用防護與匿名資料保留（SECURITY-FIX-01／02，需求方操作一次）

**必做**：新增 `SOURCE_HMAC_SECRET`，值設一個長隨機字串（例如
`openssl rand -hex 32` 的輸出），**Production 與 Preview 都勾**，跟
`CRON_SECRET`／兩把角色密碼都用不同的值。它只用來把來源 IP 轉成不可
逆的 HMAC key（每天輪替），IP 本身從不寫進資料庫。沒設的話，來源層
爆量限流與登入暴力猜測防護會**明確停用**（`/api/ops/metrics` 的
`abuse_control.source_limiter` 會顯示 `disabled_missing_secret`），
不會悄悄改用寫死的 key；值跟 `CRON_SECRET` 或任一把角色密碼相同時
同樣明確停用（顯示 `disabled_reused_secret`）。

來源 IP：只在 Vercel 上（`VERCEL` 環境變數存在）才信任
`x-forwarded-for`——Vercel 會覆寫這個 header、不轉送外部送進來的值
（[官方文件](https://vercel.com/docs/headers/request-headers)）。其他
環境一律用 TCP 對端位址。`TRUSTED_CLIENT_IP_HEADER` 可覆寫（`none`＝
一律用對端位址）。**不要**在非 Vercel 環境設成 `x-forwarded-for`：
那種環境的這個 header 可由用戶端任意偽造。

額度與 global fuse 都是**每個真正送出的上游請求**各算一次（自訂 provider →
Cboe → yfinance 的每一次 fallback 都算，失敗也算）。各層一次原子檢查：
被任何一層擋下的那次不打上游，也不扣任何一層的
額度。以下全部**選用**，不設就用程式內建的 Launch Safety Defaults。
額度、fuse、登入上限與 new-owner tier 設 `<=0` 會停用該項；**三個
`ANONYMOUS_*_DAYS` 清理天數例外**——0 或負數不是「關掉清理」，照字面會變成
「立刻可以刪」，所以程式一律忽略非正數、改用預設值（要暫停清理請改設
`ANONYMOUS_CLEANUP_BATCH_SIZE=0`，那一次 cron 就不刪任何 owner）：

| 環境變數 | 預設 | 意義 |
|---|---|---|
| `OWNER_VENDOR_QUOTA_PER_MINUTE`／`_PER_HOUR`／`_PER_DAY` | 60／300／800 | Normal User 每個瀏覽器準備打上游的次數；Super User／Super Admin 豁免（source 爆量上限與 global fuse 照樣適用） |
| `SOURCE_VENDOR_BURST_PER_MINUTE`／`_PER_HOUR` | 120／600 | 同一來源（IPv6 聚合到 /64）的爆量上限；刻意沒有每日上限（避免大型 NAT 誤傷） |
| `NEW_OWNER_TIER_SHARE` | 0.4 | 建立未滿 24 小時的匿名 owner 全體最多用 global fuse 的比例 |
| `NEW_OWNER_TIER_AGE_HOURS` | 24 | 多新算「新 owner」 |
| `LOGIN_ATTEMPTS_PER_MINUTE`／`_PER_HOUR` | 10／60 | 每個來源的登入嘗試上限（沒有全站鎖定） |
| `GLOBAL_VENDOR_DAILY_BUDGET` | 2000 | 既有；所有角色都受限 |
| `ANONYMOUS_RETENTION_DAYS` | 180 | 有資料的匿名 owner 多久沒用這個瀏覽器回訪算 abandoned（必須是正數，非正數會被忽略） |
| `ANONYMOUS_GRACE_PERIOD_DAYS` | 7 | abandoned 之後再多久才刪（必須是正數，非正數會被忽略） |
| `ANONYMOUS_EMPTY_OWNER_RETENTION_DAYS` | 1 | 沒有任何資料的 owner 多久清掉（必須是正數，非正數會被忽略） |
| `ANONYMOUS_CLEANUP_BATCH_SIZE` | 200 | 每次 cron 最多刪幾個 owner；`<=0`＝這次不刪（暫停清理） |

⚠ 舊的 `ANONYMOUS_ABANDONED_AFTER_DAYS`（30 天、錨點是手動操作）已經
不再被讀取——如果 Vercel 上還留著，可以直接刪掉。

### 安全 headers 與依賴版本（#345 B-5／B-6）

- `vercel.json` 的 `headers` 對所有路徑加上 `X-Content-Type-Options:
  nosniff`、`X-Frame-Options: DENY`、`Referrer-Policy`、`Permissions-Policy`
  與只含 `frame-ancestors 'none'; base-uri 'self'; object-src 'none'` 的
  CSP。完整的 `script-src`／`connect-src` CSP 刻意還沒加——要先盤點
  Sentry、Logo.dev、字型等外部來源，否則會直接把頁面弄壞。
- `pyproject.toml` 的 runtime 依賴一律用 `==` 釘在測過的版本（Vercel 依它
  安裝），`requirements.txt` 保持同一份。升級依賴＝改版本號、跑完整測試、
  兩個檔案一起改。

## 資料生命週期：AUTH-07 修復與 retention（CLAUDE-DB-HYGIENE-002）

### 一次性修復（Owner 操作一次，merge＋部署之後）

把 Owner 的舊資料全部收回自己的 owner、清掉退役資料，**只有一個指令**：

1. 用自己的瀏覽器打開正式站，**建立一個劇本**。SECURITY-FIX-01 起只有
   「寫入」才會建立 owner——單純打開首頁不會建立。**不要用「存設定」來
   建立**：target 一旦有了自己的設定，跟 `solo` 的設定不同時，修復會
   依規定 fail closed（不替你挑一份）。
2. 用 Super Admin 登入，從 owner 清單找到剛剛那個 owner 的 `owner_id`。
3. Dry-run（零寫入，只印列數、大小、衝突預檢、預計動作）：

   ```bash
   DATABASE_URL=postgresql://... python scripts/repair_production_data_lifecycle.py \
       --target-owner-id <REAL_OWNER_ID>
   ```

   核對：`conflicts` 必須是空的；`expected_active_scenarios_after` 是搬遷後
   的進行中劇本數（可以超過 10，見下）。
4. 確認無誤後加 `--confirm` 再跑一次。重跑是安全的 no-op。

這個指令依序做：legacy singleton 設定收進 `solo` → `solo` 搬到 target
（先預檢 `owner_settings`／`owner_credentials`／`owner_verifications`：
target 沒有就照搬、內容相同就視為已搬、內容不同就整個停下、零寫入）→
`owner_id IS NULL` 的舊劇本血緣（劇本＋它自己的 results／snapshots／
events）救給 target → 重建舊劇本的 `current_results`（用最新一筆歷史
結果，不打任何 vendor）→ 標記 protected → 補 SCALE-01 fact context →
清掉已補齊列的 legacy `results.view` → retention → DROP 已退役的表
（`narrow_history`、`chain_cache`、`data_source_settings`、
`provider_credentials`、`provider_verifications`；legacy 內容沒有 canonical
副本時拒絕 DROP）→ 驗證所有 invariant。搬遷段是單一交易，任何一步失敗
整段 rollback。輸出只有列數與描述，不含任何 token／cookie／IP。

`scripts/migrate_solo_to_owner.py` 保留為同一支程式的薄殼（參數相同），
舊的 `backfill_owner_ids.py`／`backfill_settings_to_owner.py`／
`backfill_result_fact_context.py` 已移除——不再有第二份搬遷實作。

**額度**：搬遷不走「建立劇本」的額度檢查，target 搬完後可以合法地有超過
10 個進行中劇本。清單、詳細頁、刷新、封存、刪除都照常；Normal User 只是
不能再**新建**，直到進行中的少於 10 個；Super User／Super Admin 照舊豁免。
Refresh 沒有產品層節流（SW-10 已移除），global vendor fuse 對三種角色一視
同仁。

### Retention 政策（每日 cleanup cron 自動執行）

| 資料 | 保留 |
|---|---|
| `snapshots` | 每個劇本最新一份（以及 current result 指到的那份）永遠保留；其餘歷史份最多 30 天、且最多 10 份，取較緊者 |
| `results`（fact ledger） | 保留（輕量）；`GET /api/scenarios/{id}/results` 每一筆帶 `raw_snapshot_available`，明講那個時間點的原始快照還在不在 |
| `events` | 180 天 |
| `superuser_audit_log` | 180 天 |
| `role_sessions` | **UNIFIED-IDENTITY-001 起已退役**（權限改記在 `owners.role`），runtime 不再讀寫；只剩舊列的清理：撤銷超過 30 天的刪除、`issued_at` 超過舊 role cookie 400 天 Max-Age 的刪除。表本身保留不刪 |
| `diagnostics`／`operational_metrics`／`rate_limits` | 維持既有規則（200 筆／30 天／視窗結束後 1 小時） |

## 部署後的第一件事：確認 Cboe 可達性

開部署網址 → 按「跑一次分析」→ 看卡片最下面那行「資料來源」：

- **`cboe`** ＝ Vercel 出口打得到 `cdn.cboe.com`，主資料源生效
  （盤外報價凍結不歸零，FB3-01／#44 的修正在雲端也成立）
- **`yfinance`** ＝ 打不到 Cboe，走了備援
- **502「Cboe 抓取失敗且備援不可用」** ＝ 打不到 Cboe，而 serverless
  上刻意沒裝 yfinance（見下），此時需要改走別的資料源方案

這一行就是 V1 驗收清單裡「Cboe 可達性已實測」的驗證方式。

## 為什麼 serverless 上沒有 yfinance

`requirements.txt` 刻意只裝 `fastapi`：yfinance 帶 pandas/numpy，塞進
函式體積不划算，而主資料源 Cboe adapter 是 stdlib-only。Cboe 不可用時
`service.fetch_chain` 會如實回報「兩層都不可用」（HTTP 502），不會崩成
500。本機開發（CLI／pytest）仍由 `pyproject.toml` 的 `yf` extra 安裝
完整降級鏈。

## 本機開發

```bash
npm install
npm run dev          # 前端 http://localhost:5173
```

前端測試與型別：

```bash
npm run typecheck    # tsc --noEmit
npm test             # Vitest 元件測試
npm run e2e          # Playwright E2E（手機 viewport）
```

後端（API 契約測試走 pytest，與引擎測試同一套）：

```bash
PYTHONPATH=. .venv/bin/python -m pytest
```

儲存層的 Postgres adapter 要對**真的資料庫**驗證才算數（記憶體假體
綠燈不能代表正式環境成立）。本機起一個 PG 再跑：

```bash
PGBIN=/usr/lib/postgresql/16/bin        # 依實際版本調整
PGDATA=/var/lib/postgresql/ocdata
mkdir -p $PGDATA && chown postgres:postgres $PGDATA && chmod 700 $PGDATA
su -s /bin/sh postgres -c "$PGBIN/initdb -U postgres -A trust -D $PGDATA"
su -s /bin/sh postgres -c "$PGBIN/pg_ctl -D $PGDATA -o '-p 55432 -k /tmp' -l /tmp/pg.log start"

OC_TEST_DATABASE_URL=postgresql://postgres@127.0.0.1:55432/postgres \
  PYTHONPATH=. .venv/bin/python -m pytest tests/test_storage_contract.py
```

沒設 `OC_TEST_DATABASE_URL` 時 Postgres 那組會跳過（測試輸出會寫明
跳過原因）——記憶體那組仍會跑，但**Postgres adapter 等於沒被驗證**。

> 沙箱／CI 若已預先安裝 Chromium，用
> `PLAYWRIGHT_CHROMIUM_PATH=/opt/pw-browsers/chromium npm run e2e`
> 指定執行檔，避免 Playwright 另外下載。

## 契約樣本

`contracts/analysis_sample.json` 是**前端 mock 與後端 fixture 共用的
同一份** API 樣本。契約變動時：

```bash
PYTHONPATH=. .venv/bin/python scripts/gen_contract_sample.py
```

後端 `tests/test_api_analyze.py` 會斷言 API 實際回應等於這份樣本——
忘記重產就會紅燈，前後端因此不會各說各話。

## 分析師原始事件保存（V3.1-T15／#436，FINAL-B1；**預設關閉**）

- 環境變數 `ANALYST_EVENT_ARCHIVE`：`1／true／yes／on` 才啟用；**沒設定＝關閉**，結果與沒有這個功能時逐位元相同。
- 啟用後每次分析師更新會把這一檔的事件窗口併進資料表 `analyst_events`（自動建立、純新增；不新增任何上游請求），計算改用「已保存 ∪ 目前窗口」，
  讓掉出 Yahoo 約 1,000 列窗口的事件仍留在 60 個月序列裡。窗口沒有額外事件時，結果與關閉時相同。
- **不要在 Production 開啟，直到 Owner 確認資料供應商授權**（Yahoo 條款是否允許保存原始事件）。容量：首次補存 S&P 500 約 53 MB、之後約 7 MB／年
  （`docs/research/final-roadmap-data-quality.md` §5）。
- 回滾：關掉旗標即可；`analyst_events` 留著不影響任何讀取路徑，需要時可整張表刪除。

## 共識版本修剪（FINAL-B5 #463＋DB-03 #471，隨 V3.4 發布；**預設 dry-run，不刪任何東西**）

- 沿用既有每日維護排程 `/api/cron/cleanup-abandoned-owners`（沒有新增排程或服務；回應頂層 `consensus_versions` 欄位回報修剪結果）。環境變數 `CONSENSUS_VERSION_PRUNE`：`off`／`dry_run`（**預設**）／`delete`；
  `CONSENSUS_VERSION_RETENTION_DAYS`（預設 30、下限 7）、`CONSENSUS_VERSION_KEEP_LATEST`（預設 3、下限 2）。
- 部署後每天會在 `maintenance_runs` 留一列 dry-run 報告（預計刪幾筆、省多少；DB-03 起報告多了 `mirror_*` 欄位＝V3 相容鏡像 `consensus_snapshots` 的總筆數／預計刪除筆數）。
  **Owner 看過第一份 dry-run 報告、確認預計回收量合理之後**，就可以把 `CONSENSUS_VERSION_PRUNE` 設成 `delete`（Production 環境變數，重新部署生效）——不必等三天（Owner 2026-12-17 裁決）。
- DB-03（#471）已修好兩個切 `delete` 的前置缺口：①冷啟動回填不再讓已刪版本復活（只補比該檔最新版本更新的鏡像列；11→3→3 有測試）；
  ②V3 相容鏡像納入同一次修剪，每檔每個來源只留最新一列（V3 回滾讀的就是這一列；尚未被回填的 V3 時代列、有掃描進行中時都不刪）。
- 離線檢視／手動執行：`DATABASE_URL=… python scripts/prune_consensus_versions.py`（零刪除）；`--confirm` 才刪。有掃描進行中時整次不刪。
- 回滾：改回 `dry_run` 或 `off` 即可停止；已刪除的版本與鏡像列不可還原（只刪無引用且過保留期的；V3 回滾所需的最新鏡像列永遠保留）。規格：`docs/spec/consensus-version-pruning.md`。

## 掃描紀錄清理（DB-04 #472；**預設 dry-run，不刪任何東西**）

- 同一支每日 cron（`/api/cron/cleanup-abandoned-owners`），回應頂層 `scan_records` 欄位；沒有新增排程、服務或費用。
- 環境變數：`SCAN_RECORD_PRUNE`＝`off`／`dry_run`（**預設**）／`delete`；`SCAN_RECORD_RETENTION_DAYS`（預設 **180**、下限 30，低於下限＝用預設）。
- 規則：從掃描**結束**起算滿保留天數才可清；**未完成**的掃描（`running`／`interrupted`／`running_v2`／`interrupted_v2`，含背景續跑中）與**最近一次已發布**的掃描（排行榜頂端橫幅讀它）永遠保留。
  清掉的是整個掃描（`scan_runs`）與它的項目（`scan_items`）；已發布的共識版本、劇本、背景分析結果都不受影響。
- 每次執行（含 dry-run）在 `maintenance_runs` 留一列（job `scan_record_purge`：預計／實際刪幾個掃描、幾筆項目、約多少位元組、被保護的筆數）。
- 切 `delete`：Owner 看過第一份 dry-run 報告之後，把 `SCAN_RECORD_PRUNE` 設成 `delete`（重新部署生效）。回滾：改回 `dry_run`／`off`；已刪的掃描紀錄不可還原（它們不是任何讀取路徑的來源）。

