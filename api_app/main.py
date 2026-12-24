"""HTTP API —— 後端與前端之間的唯一接縫（spec #47）。

薄殼原則：本層不做任何金融計算，也不碰 SQL——只負責 HTTP 邊界（請求
驗證、呼叫引擎、呼叫儲存介面、錯誤映射）。回應主體直接是引擎既有的
view dict（`store.serialize_result`），前端因此也零金融計算。

serverless 前提：全程不碰檔案系統（Vercel 唯讀），走
`service.fetch_chain`＋`service.run_with_snapshot` 這組記憶體路徑；
資料落在可替換的儲存 adapter（`api_app/storage/`）。
"""
from __future__ import annotations

import copy
import dataclasses
import hashlib
import json
import os
import re
import secrets
import logging
import time
from contextvars import ContextVar
import uuid
from datetime import date, datetime, timedelta, timezone
from collections.abc import Collection, Mapping
from typing import Callable, Literal, Sequence
from urllib.parse import urlsplit

from fastapi import FastAPI, HTTPException, Request, Response
from fastapi.exceptions import RequestValidationError
from fastapi.responses import Response
from pydantic import BaseModel, ConfigDict, Field, field_validator, model_validator

from option_chaser import __version__, ivpipeline, service, store
from option_chaser.consensus import TARGET_MONTH_RULES, ConsensusRules
from option_chaser.data import treasury as treasury_data
from option_chaser.data.snapshot import snapshot_from_dict, snapshot_to_csv
from option_chaser.models import (AnalysisParams, ChainSnapshot, FAMILIES,
                                  FetchError, ParamError, RateLimitedError,
                                  STRATEGIES, STRATEGY_FAMILY, normalize_families,
                                  subtypes_of)
from option_chaser.report import STRATEGY_LABELS
from option_chaser.service import DividendLoader, RateCurveLoader
from option_chaser.symbols import canonical_symbol
from option_chaser.timeframe import (TargetMonth, calendar_anchor,
                                     ensure_month_open, month_is_over)

from . import (abuse_control, analyst_auto_update, consensus_cache, data_lifecycle,
               main_account, opportunity_settings)
from . import market_session, quote_quality, scan, scan_wake, status_catalogue
from . import (job_runs, leaderboard, opportunity_analysis, refresh_rules,
               strategy_policy, watchlist)
from . import opportunity_search, price_quote, search_universe
from .analyst_source import AnalystSource
from . import (anonymous_lifecycle, chain_backoff, diagnostics, metrics,
              ops_alerts, providers, superuser, vendor_fuse)
from .clock import now_utc_iso, ny_today
try:                                     # V3.4-A：Queue SDK 的 OIDC token 來自進來的請求標頭；沒裝就沒有這件事
    from vercel.headers import set_headers as _vercel_set_headers
except Exception:                        # noqa: BLE001 — 本機／測試沒有安裝 SDK
    _vercel_set_headers = None
from .digest import DigestSnapshot, build_digest_text, send_digest_email
from .dividend_cache import cached_loader as cached_dividend_loader
from .identity import (IdentityResolver, cookie_identity_resolver,
                       default_identity_resolver, is_pending_owner,
                       materialize_owner, pending_owner_placeholder,
                       resolved_owner_scope, set_resolved_owner,
                       set_resolved_role)
from .rate_cache import cached_loader
from .storage import (ConsensusRefreshState, ConsensusSnapshotRecord, ScanItem, ScanRun, RevokedCredential, BrowserIdentity, ContractHistory, DataSourceSettings,
                      Feedback, IvBackfillRun, IvObservation, OWNER_RATE_LIMIT_SCOPE,
                      Owner, ProviderCredential, ProviderVerification,
                      RateCacheEntry, RateLimitBucket, ResultRecord,
                      OpportunityAnalysisRecord, ResultSummary, Scenario, ScenarioExists, Storage,
                      SuperUserAuditEvent, UsageSetting)
from .storage.factory import database_url, database_url_candidates, storage_from_env
from .treasury_cache import cached_rate_curve_rows

FetchChain = Callable[[str], ChainSnapshot]
# 自訂 Provider 的兩條路徑（Settings／#125），皆可注入 → 測試離線。
VerifyProvider = Callable[[str, str], "providers.VerifyOutcome"]
CustomFetch = Callable[[str, str, str], ChainSnapshot]
# (provider, symbol, date, token, expiration=None) ->
#   {"call": [SurfacePoint], "put": [...]}
HistoricalSurface = Callable[..., dict]
# (provider, occ_symbol, from_date, to_date, token) -> [(date, iv|None), ...]
# HIVT-02（#153）：exact-contract 家族，跟上面的 HistoricalSurface（整鏈、
# (tenor, delta) 重錨定家族）是不同的資料語意，不共用型別也不共用注入點。
ContractHistoryFetch = Callable[..., list]
# (from_date, to_date) -> ((curve_date, ((tenor, rate), ...)), ...)
# HIVR-06（#165）：point-in-time 利率查詢用的全部曲線列（HIVR-01／#160
# 的 `ratecurve.curve_asof` 吃這個形狀），跟上面 `RateCurveLoader`（只回
# 「今天」單一曲線，live 分析路徑專用）是不同的資料語意，不共用注入點。
RateCurveRowsFetch = Callable[[date, date], tuple]

# ---------- PB-02（#294，Anonymous Public Beta）：cookie-based owner
# 解析的常數與路由分類 ----------
#
# `__Host-` 前綴要求 Secure＋Path=/＋不得設 Domain——三者在
# `_call_within_owner_scope()` 的 `set_cookie()` 呼叫裡逐一滿足
# （不設 `domain` 參數＝預設不帶）。
_OWNER_COOKIE_NAME = "__Host-oc_owner"
# OPTION-CHASER-IDENTITY-FIX-002：owner cookie 改成跟 role cookie 一樣
# 「簽一次、固定到期」——只在瀏覽器手上還沒有這顆 cookie 時簽發（第一次
# 綁定、bootstrap 重試、舊版滑動窗 cookie 的一次性升級，見
# `_resolve_owner_for_request()`），已經帶著有效 cookie 的請求不再回
# `Set-Cookie`。取代 SECURITY-FIX-01 的「每次請求都續命 180＋7 天滑動窗」。
# 400 天是瀏覽器接受的 Max-Age 上限（RFC 6265bis），遠長於資料保留期＋
# 緩衝期——Codex P2（PR #346）「cookie 必須活過緩衝期」的承諾不受影響；
# 清理錨點仍是每次請求都會更新的 `last_seen_at`，資料清除政策不變。
_OWNER_COOKIE_MAX_AGE_SECONDS = 400 * 24 * 60 * 60
# IRI-03（#363，研究 #365）：補掉 IDENTITY-FIX-002「簽一次」留下的第 400 天斷崖
# ——每天都在用的人 cookie 也會在首次簽發後第 400 天過期，而本機那一腿在
# Safari 上 7 個使用日沒互動就被清，兩腿一斷一弱就是唯一「不需要使用者動作
# 的全損窗口」。做法：**已解析到 owner** 的請求，若這顆 cookie 距上次簽發已滿
# N 天，就用**同一顆** token 重新 `Set-Cookie`（新的 400 天）並更新
# `cookie_issued_at`。FIX-002 真正要的性質都保留：佔位（pending）請求永不簽；
# 可解析的 cookie 永不被改成別顆；404／409 一樣。Chrome 104／Firefox 140 都確認
# 重設同名 cookie 會重新計算到期。N 可由 `create_app(owner_cookie_renew_after_
# days=…)` 或環境變數 `OWNER_COOKIE_RENEW_AFTER_DAYS` 調整。
OWNER_COOKIE_RENEW_AFTER_DAYS = 30
# 合法 cookie token 的形狀：base64url、至少 22 字元（≥128 bit 隨機，
# 涵蓋正式簽發的 `token_urlsafe(32)`＝43 字元，以及 PB-07 合成壓測
# harness 的 `token_urlsafe(16)`＝22 字元）。形狀不對的一律當作沒帶
# cookie，重新簽發——不接受任意短字串當身份。
_OWNER_TOKEN_RE = re.compile(r"^[A-Za-z0-9_-]{22,128}$")

# OPTION-CHASER-UNIFIED-IDENTITY-001：同一顆憑證存兩份——HttpOnly cookie
# （上面的 `_OWNER_COOKIE_NAME`），以及前端放在 IndexedDB／localStorage 的
# 那份（`src/credentialStore.ts`），每個請求都放在這個 header 帶上來。比照
# Supabase／Firebase 的匿名身分：一個 user、一份持久憑證存在瀏覽器裡，只有
# 明確的清除才會遺失。兩份互相補回——cookie 不在就用本機那份（並把 cookie
# 補發回去），本機那份不在或不一樣就在回應的 `X-OC-Credential` 把正確的值
# 交給前端存起來（見 `_resolve_owner_for_request()`）。custom header：跨站
# 請求（沒有 CORS）帶不了，也讀不到回應裡的這個 header。
_CREDENTIAL_HEADER = "x-oc-credential"
_CREDENTIAL_RESPONSE_HEADER = "X-OC-Credential"
# IRI-04：每個解析身分的回應都說這次請求的身分狀態——`bound`（解析到 user）、
# `none`（沒帶任何合法憑證，或帶的是前端自己產生、還沒綁定的 token＝首訪）、
# `unknown`（帶了形狀合法的 token，但它是我們自己作廢過的——這個瀏覽器以前
# 有過身分）。owner_id 一樣不出現在任何回應。
_IDENTITY_STATE_HEADER = "X-OC-Owner-Identity"
# `unknown` 時附帶墓碑原因（`IDENTITY_TOMBSTONE_REASONS` 之一）；其他狀態不帶。
_IDENTITY_REASON_HEADER = "X-OC-Owner-Identity-Reason"



# spec §4 的路由白名單——完全不碰身分解析的端點。白名單而非黑名單：未來
# 新增的端點預設會解析身分。UNIFIED-IDENTITY-001 起 `/api/auth/*`、
# `/api/ops/*`、`/api/superuser/*` 也要解析身分（權限就在 user 記錄上），
# 但它們都只讀、不會建立 user——只有 `_persistent_owner()` 會。
_OWNER_EXEMPT_EXACT = ("/api/health",)
_OWNER_EXEMPT_PREFIXES = ("/api/cron/",)

# SECURITY-FIX-02：這次 request 本身——`_fetch_chain()` 要知道角色（SU／SA
# 豁免 per-owner quota）與來源（source burst），但它的簽章不帶 request；
# 與 `identity.py` 的 owner ContextVar 同一種寫法，middleware 設定、
# 下游讀取。request 之外（測試直接呼叫內部 seam）為 `None`＝當作
# Normal、沒有來源資訊。
_current_request: ContextVar[Request | None] = ContextVar("current_request", default=None)
# V3-03（#412）：背景系統工作（選擇權背景分析）正在打上游。沒有使用者身分，
# 所以不扣「每位使用者」與「新使用者」額度、也不看請求來源（那是 Vercel
# 排程的機器）；全站供應商保護（global vendor fuse）照樣先檢查，另受每日
# 程式測得 CPU 預算（`job_runs`）約束——沒有任何固定的分析檔數上限（#425）。
_system_job: ContextVar[bool] = ContextVar("system_job", default=False)

# OPTION-CHASER-CROSS-DEVICE-ACCOUNT-001：這次請求的憑證狀態——middleware 建立
# 的那個 dict 本身（`_resolve_owner_for_request()` 的 `credential`）。登入／
# 登出要換掉回應簽給瀏覽器的憑證時直接改它：它是共享的可變物件，同步端點在
# threadpool 裡（複製出來的 context）改的內容，middleware 回寫 cookie 時看得到。
_current_credential: ContextVar[dict | None] = ContextVar(
    "current_credential", default=None)

# `create_app(trusted_ip_header=...)` 的「沒指定」：讀環境（見
# `abuse_control.default_trusted_ip_header()`）。`None` 本身是合法值
# （＝一律用 TCP 對端位址），所以需要一個另外的哨兵。
_AUTO = object()

_logger = logging.getLogger(__name__)

# `GET /api/superuser/audit-log?limit=` 一次最多回幾筆（#345 B-4）。
_AUDIT_LOG_MAX_LIMIT = 1000

# CLAUDE-BETA-LAUNCH-FINAL-001：意見回饋的長度上限與 inbox 一次最多幾則。
FEEDBACK_NAME_MAX = 40
FEEDBACK_CONTENT_MAX = 2000
_FEEDBACK_LIST_MAX_LIMIT = 500


# 這些例外是**我們自己**在送出上游請求之前擋下來的（global fuse、
# new-owner tier、per-owner／source 額度），不是 provider 回的失敗。
# 降級鏈看到它們必須原樣往外拋（`except _ATTEMPT_REFUSALS: raise` 放在
# `except FetchError` 前面）：退回下一個來源只會是另一個同樣會被擋的
# attempt，而且不該被記成 provider 驗證失敗。
_ATTEMPT_REFUSALS = (vendor_fuse.GlobalVendorFuseTripped, abuse_control.UsageLimited)


def _is_owner_exempt_route(path: str) -> bool:
    """PB-02 spec §4 的**唯一路由判斷點**——集中在這一處，不得散落
    各端點各自判斷。

    - `/api/health`：PB-13 的部署後 smoke／uptime 監控持續探測的目標。
    - `/api/cron/*`：Vercel Cron 每個交易日觸發一次，若建立 owner 會
      洗出大量永遠不會再被使用的 Abandoned Owner，浪費 owner 表與
      PB-08 的清理排程。
    - 其餘端點（含 `/api/auth/*`、`/api/ops/*`、`/api/superuser/*`）都會
      解析身分：權限是 user 記錄的一個欄位（UNIFIED-IDENTITY-001），要判斷
      權限就得先知道是誰。解析本身不建立 user。
    """
    if path in _OWNER_EXEMPT_EXACT:
        return True
    return any(path.startswith(prefix) for prefix in _OWNER_EXEMPT_PREFIXES)


def _the_protected_owner_id(candidates: list[Owner]) -> str | None:
    """AUTH-04（#311）「找 protected owner」的**唯一**判斷點——票面
    Implementation constraints 明文要求不得在多處各自重寫一份判準。

    Fail-closed on ambiguity：0 個或多於 1 個標記 `protected=True` 的
    owner 一律回 `None`（Historical IV 視為不可用），絕不猜測、絕不
    挑第一個。PB-03（#295）遷移完成後，正常情況下恰好只有 Owner 自己
    這一個 protected owner；遷移尚未執行、或未來因某種原因同時存在
    多個 protected owner（例如手動用 PB-10 的 runtime 旗標又標記了
    另一個），本函式都誠實回報「不存在單一可信來源」而非挑一個將就。
    純函式、零 I/O——呼叫端負責提供候選 owner 清單（Historical IV 用
    `Storage.list_protected_owners()` 的窄查詢，#345 A-4），方便獨立
    單元測試不必真的起一個 app。"""
    protected = [o.owner_id for o in candidates if o.protected]
    return protected[0] if len(protected) == 1 else None


# 一輪刷新（T07／#193）的 server 端時間預算——明顯小於 serverless 函式
# 的硬性時間上限（CONTEXT.md：60 秒），留出寫回與回應序列化的餘裕。
# 可注入（`create_app()` 既有 DI 慣例）：測試要逼真模擬「預算耗盡→
# 續跑」，靠調小這個值或注入一個處理較久的 `fetch`／分析路徑，不是
# 假裝時間流逝。
REFRESH_RUN_BUDGET = timedelta(seconds=45)

# V3-01（#410）：Vercel 函式上限（`vercel.json` 的 `maxDuration`，Fluid
# Compute 下 Hobby 最多 300 秒）。全站單一執行鎖的期限以它為準（加
# `consensus_cache.RUN_LOCK_MARGIN_SECONDS`），不論哪條路徑持鎖：函式被砍
# 之前鎖不會先過期，被砍之後最晚過了期限自動失效。`vercel.json` 改了這裡要
# 跟著改（測試比對兩者）。
FUNCTION_MAX_DURATION_SECONDS = 300

# V3-01（#410）：分析師資料**排程**每次的時間預算。只給 cron 用——使用者
# 等待回應的路徑（劇本 Refresh Run、SU「繼續更新」、機會搜尋）維持
# `REFRESH_RUN_BUDGET`，不會因此讓人多等。240 秒＋最後一檔的抓取與寫回，
# 仍在 `FUNCTION_MAX_DURATION_SECONDS` 之內。
CRON_RUN_BUDGET = timedelta(seconds=240)

# 2026-08-26 真機驗收反饋：恢復「逐張 Scenario 完成、逐張立即可用」的
# 產品語意（P1-b／PC-05 之前的舊行為），但不退回 N 個獨立 serverless
# invocation——做法是把「一次 HTTP 回應最多處理幾個 symbol 分組」單獨
# 限流，跟既有 `REFRESH_RUN_BUDGET`（安全網，防止單一分組本身耗時過久
# 撞到 60 秒硬上限）分開、互不取代。預設 1：完成一個分組（同一 symbol
# 的全部劇本）就回傳，其餘分組原樣進 `remaining`，交給前端既有的
# Continuation 迴圈立刻打下一次請求。分組本身不會被這個限流切開
# （ADR-0001 的去重範圍只在單一 invocation 內，切開分組等於讓同一組
# 劇本重複抓兩次 Chain）——各自獨立 symbol 的劇本因此天生逐一送達，
# 同一 symbol 的劇本仍共用一次抓取、一起送達（這是分享同一份抓取結果
# 的誠實後果，不是退步）。可注入，測試用小數值＋多 distinct symbol
# 逼出分段，不假裝時間流逝。
REFRESH_RUN_GROUP_LIMIT = 1

# REPAIR-08（#245，FIX-04，#052 audit）：單次分析的 per-subtype／
# per-family soft deadline——safety net 專用，處理異常輸入（例如某個
# symbol 的鏈異常龐大）下的優雅降級，**不是**效能修復的替代方案（正常
# production-scale 規模的效能已由 #240 的 `calibrate_leg` memoization
# 解決）。沿用 `service.ANALYSIS_SOFT_DEADLINE` 同一個數值與推導理由。
# 可注入（既有 DI 慣例），測試用小數值逼出 soft deadline 真的生效。
ANALYSIS_DEADLINE_SECONDS = service.ANALYSIS_SOFT_DEADLINE.total_seconds()

# PB-05（#297，Anonymous Public Beta）：per-owner 成本煞車，可經
# `create_app()` DI 或同名環境變數覆寫（見 `_env_int()`），`<=0` 為
# 停用語意（spec §17：可調整與停用）。
#
# SW-10（#340，Owner 真機驗收）：原本這裡還有一個
# `ANONYMOUS_REFRESH_MIN_INTERVAL_MINUTES`（30 分鐘刷新節流）——這是
# 一個「使用者按了重新整理也要等」的產品層限制，Owner 直接裁示整段
# 移除：「所有人都可以隨時按重新整理」。成本控制不再靠這個 per-owner
# 節流，改成完全依賴下面既有的 `GLOBAL_VENDOR_DAILY_BUDGET`（global
# vendor fuse，PB-06，對三層角色一視同仁，不因為這輪改動而放寬）。
# `_refresh_throttled()`／`_sc_throttled()` 兩個既有函式與
# `/api/me/usage-summary` 的 `refresh_min_interval_minutes`／
# `throttle_exempt` 兩個回應欄位一併整段刪除，不是改成一個「不再生效
# 的旗標」——沒有任何呼叫端還需要讀取這個已經不存在的產品規則。
ANONYMOUS_MAX_ACTIVE_SCENARIOS = 10

# PB-06（#299，Anonymous Public Beta）：system-wide 成本煞車，per-owner
# 額度（上方）之上再加一道——擋的是「很多使用者各自都在額度內、加總
# 卻燒光 vendor 額度」這個 per-owner 機制結構上擋不到的情況。spec §17
# 明文標注這個起始值「待 Controlled Beta 實測校準」，不是最終數字；
# 同樣可經 `create_app()` DI 或同名環境變數覆寫，`<=0` 為停用語意。
GLOBAL_VENDOR_DAILY_BUDGET = 2000

# PB-08（#300，Anonymous Public Beta）：匿名擁有者三段式生命週期
# （spec §7）。三個數值皆可經 `create_app()` DI 或同名環境變數覆寫。
#
# SECURITY-FIX-01（Owner 裁示）：錨點改成 browser identity 的
# `last_seen_at`（任何帶有效 cookie 的回訪都算），有資料的 owner 180 天
# 沒回訪才進入 abandoned、再 7 天才可刪；空 owner 1 天。環境變數名稱
# 刻意跟舊的 `ANONYMOUS_ABANDONED_AFTER_DAYS`（30 天、錨點是手動操作）
# 不同——部署環境若還留著舊值，不會被悄悄沿用成新的保留期。
ANONYMOUS_RETENTION_DAYS = 180
ANONYMOUS_GRACE_PERIOD_DAYS = 7
ANONYMOUS_EMPTY_OWNER_RETENTION_DAYS = 1
# 每次 cron 執行最多處理幾個 owner——Vercel Cron 在 Hobby 方案每天
# 只能觸發一次（研究 #276），這裡的上限因此不是「今天處理不完明天
# 續跑」的 Continuation（那需要同一天能再被觸發一次，Hobby 做不到），
# 是單純的時間預算保護：處理不完的部分留給**明天**那次 cron 觸發，
# 不強行在一次執行內塞爆、撞上 `vercel.json` 的 `maxDuration: 60`。
ANONYMOUS_CLEANUP_BATCH_SIZE = 200


def _env_int(name: str, default: int) -> int:
    """比照 `cron_secret`／`ops_secret` 既有「呼叫時才讀環境變數」的
    惰性讀取慣例，但這裡讀的是數字而非密鑰字串——供 `create_app()` 的
    `anonymous_max_active_scenarios`／`anonymous_refresh_min_interval_
    minutes` 兩個 DI 參數在未被顯式覆寫（`None`）時的預設值來源。
    讀不到或解析不出數字時退回程式碼內建預設值，不讓一個打錯字的
    環境變數把整個 app 弄壞。"""
    raw = os.environ.get(name)
    if not raw:
        return default
    try:
        return int(raw)
    except ValueError:
        return default


def _env_float(name: str, default: float) -> float:
    """`_env_int()` 的浮點數版本（PB-11／#303，`chain_error_rate_
    threshold` 是比例而非整數）——同一套惰性讀取＋解析失敗落回預設值
    的慣例。"""
    raw = os.environ.get(name)
    if not raw:
        return default
    try:
        return float(raw)
    except ValueError:
        return default


# MVP 範圍（沿用既有 Streamlit 版與 spec #47 的三欄表單）：方向是固定值，
# 不由前端送。需要看空時再由對應的票加上（`direction` 欄位是 legacy
# 遺留，T06／#221 起不再被任何判斷邏輯讀取，見 `_scenario_json`）。
_MVP_DIRECTION = "bullish"

# 一次性分析（無劇本身分）時 view dict 的 scenario_id 欄位值，不影響
# 任何計算。公開端點已於 SECURITY-FIX-01 退休，只剩內部 seam 在用
# （見 `create_app()` 裡的 `_analyze_request`）。
_ADHOC_SCENARIO_ID = "adhoc"

_SYMBOL = Field(pattern=r"^[A-Za-z.\-]{1,10}$")
_MONTH = Field(pattern=r"^\d{4}-\d{2}$")


class AnalyzeRequest(BaseModel):
    """內部一次性分析 seam 的參數（`app.state.analyze_request`）——沒有
    任何 HTTP 路由接受這個形狀了。"""
    # symbol 會被代入資料源的 URL（`data/cboe.py`），因此限制成標的代號
    # 真正可能出現的字元，不讓 `../` 之類的東西有機會進到路徑裡。
    symbol: str = _SYMBOL
    target_price: float = Field(gt=0)
    target_month: str = _MONTH
    strategies: list[Literal[STRATEGIES]] = Field(min_length=1)  # type: ignore[valid-type]

    @field_validator("strategies")
    @classmethod
    def _dedupe(cls, v: list[str]) -> list[str]:
        """同一策略送兩次沒有意義（引擎會重算一遍），去重但保留順序。"""
        return list(dict.fromkeys(v))


class ConsensusUpdateRequest(BaseModel):
    """`POST /api/opportunity/consensus/update`（LIVE-T3／#398）。`symbols`
    省略＝整個更新母體（前端依 `remaining` 自動續跑）；給了＝只重試這幾檔
    （必須在更新母體裡），不能重試時回 409／429 並說明原因。"""
    symbols: list[str] | None = Field(
        default=None, min_length=1,
        max_length=consensus_cache.DEFAULT_REFRESH_SYMBOL_CAP)
    # V3.1-T0（#430）：手動「全部」（不帶 `symbols`）的一輪起點（ISO UTC）。第一次呼叫
    # 不帶——伺服器以「現在」當起點並在回應的 `run_since` 帶回；續跑的每一次原樣帶回
    # 它：同一個交易日已成功的也會被再抓一次（不因「今天已更新」跳過），但這一輪已經
    # 處理過的不重抓。
    since: str | None = Field(default=None, max_length=40)


class ScanRequest(BaseModel):
    """`POST /api/opportunity/scan`（V3.1-T8／#425）。**兩個不同的動作**：不帶 `scan_id`＝
    「刷新全部」開一個新掃描（`scope`：`all`＝完整範圍、`watch`＝只有我的關注）；帶 `scan_id`＝
    「繼續上次掃描」接續同一個掃描（只處理剩餘待辦，已完成的股票 0 次重抓、0 次重算）。
    全站同時至多一個未完成的掃描：已有未完成的卻要開新的，回 409 並附上那個掃描的狀態——
    使用者要嘛繼續它、要嘛帶 `abandon_scan_id`（已確認）放棄它再開新的。"""
    model_config = ConfigDict(extra="forbid")

    scope: str = Field(default="all", pattern="^(all|watch)$")
    # V3.5-PERF-02（#481）：`full`＝V3.4 以前的行為（一律重抓分析師資料）；`quotes`＝「刷新行情」（用已保存的
    # 共識，只補沒有共識的標的，其餘 0 次分析師上游請求）；`analyst`＝「分析師資料更新」（更新共識與入選，
    # 不抓選擇權行情）。API 預設維持 `full`（向下相容）；新版畫面送 `quotes`／`analyst`。
    mode: str = Field(default="full", pattern="^(full|quotes|analyst)$")
    scan_id: str | None = Field(default=None, max_length=64)
    abandon_scan_id: str | None = Field(default=None, max_length=64)


class AnalystAutoUpdateRequest(BaseModel):
    """`PUT /api/opportunity/analyst-auto-update`（#481）：分析師資料自動更新頻率（全站一份）。"""
    model_config = ConfigDict(extra="forbid")

    frequency: str = Field(min_length=1, max_length=16)


class WatchlistAddRequest(BaseModel):
    """`POST /api/opportunity/watchlist`（V3-02／#411）。代號格式在
    `watchlist.normalize()` 檢查，錯了回 400 並說明（不是 422）。"""
    model_config = ConfigDict(extra="forbid")
    symbol: str = Field(min_length=1, max_length=20)


class StrategyPolicyRequest(BaseModel):
    """Super Admin 設定全域策略政策（V3.1-T1／#421）。內容驗證在
    `strategy_policy.validate()`（未知、鎖定、空集合都擋）。"""
    enabled: list[str]


class CreateScenarioRequest(BaseModel):
    symbol: str = _SYMBOL
    target_price: float = Field(gt=0)
    target_month: str = _MONTH
    notes: str = ""
    # T10（#227，Initial V2 spec #217）：使用者勾選的 Strategy Family
    # ——白名單本身就是型別（`Literal[FAMILIES]`），前端下拉只是方便，
    # 這裡才是真正的防線；`min_length=1`＝「至少要選一個才能送出」。
    # 與 `AnalyzeRequest.strategies`（`Literal[STRATEGIES]`，具體
    # subtype 白名單）刻意用同一種寫法、不同的白名單來源——那個端點
    # 認 subtype，這裡認 family，兩者是不同層次的詞彙，不共用型別。
    strategies: list[Literal[FAMILIES]] = Field(min_length=1)  # type: ignore[valid-type]
    # V7（#55）劇本區間兩端，選填（留白＝未設定，不報錯）。
    best_price: float | None = Field(default=None, gt=0)
    worst_price: float | None = Field(default=None, gt=0)

    @model_validator(mode="after")
    def _ends_must_straddle_the_target(self) -> "CreateScenarioRequest":
        """方向合理性（票上「依工程判斷處理並記錄」的裁示）。

        本輪只有看漲策略（`_MVP_DIRECTION`），所以區間必然是
        最低 <= 目標 <= 最高。填反了幾乎一定是打錯欄位——擋在這裡，
        而不是靜靜算出一組「最高價位比目標價還低」的數字讓人自己看出不對。
        兩端可以等於目標價（等於就是「這一端沒有想像空間」，是有意義的
        主張，不擋）。
        """
        if self.best_price is not None and self.best_price < self.target_price:
            raise ValueError(
                f"最高價位（{self.best_price}）不可低於目標價（{self.target_price}）")
        if self.worst_price is not None and self.worst_price > self.target_price:
            raise ValueError(
                f"最低價位（{self.worst_price}）不可高於目標價（{self.target_price}）")
        return self


RECOMMENDATION_CHANGED_MESSAGE = "資料已更新，請重新查看"


class SaveOpportunityScenarioRequest(BaseModel):
    """V3.1-T12（#433）：機會排行榜「存成劇本」——只指名哪一列，數字全部取自已發布的記錄。"""
    symbol: str = _SYMBOL
    family: Literal[FAMILIES]  # type: ignore[valid-type]
    candidate_key: str = Field(min_length=1, max_length=256)
    # V3.3-B（#448）：使用者**看到的那一份**結果的版本識別（排行榜／展開明細回的 `computed_at` 與
    # `strategy_snapshot_id`）。送了就檢查：這一檔現在已發布的結果不是那一份 → 409，不默默存成另一份。
    computed_at: str | None = Field(default=None, max_length=64)
    consensus_snapshot_id: str | None = Field(default=None, max_length=64)


class EditScenarioRequest(BaseModel):
    """編輯劇本（#132）。

    **沒有 `symbol` 欄位**——標的不可改不是靠前端把輸入框反灰，而是這個
    請求模型根本沒有那個欄位可以送。要換 underlying 就是另一個劇本。
    """
    target_price: float = Field(gt=0)
    target_month: str = _MONTH
    notes: str = ""
    # T10（#227）：編輯時可以增減 family，與建立同一份白名單／同一條
    # 「至少選一個」規則——編輯表單永遠送出目前完整的勾選集合（不是
    # 差異），沒有勾任何一個就是不合法的送出，跟建立時一樣。
    strategies: list[Literal[FAMILIES]] = Field(min_length=1)  # type: ignore[valid-type]
    best_price: float | None = Field(default=None, gt=0)
    worst_price: float | None = Field(default=None, gt=0)

    @model_validator(mode="after")
    def _ends_must_straddle_the_target(self) -> "EditScenarioRequest":
        """與建立同一條規則（`CreateScenarioRequest`）：本輪只有看漲策略，
        區間必然是最低 <= 目標 <= 最高。編輯不該是繞過驗證的後門。"""
        if self.best_price is not None and self.best_price < self.target_price:
            raise ValueError(
                f"最高價位（{self.best_price}）不可低於目標價（{self.target_price}）")
        if self.worst_price is not None and self.worst_price > self.target_price:
            raise ValueError(
                f"最低價位（{self.worst_price}）不可高於目標價（{self.target_price}）")
        return self


class RefreshRunRequest(BaseModel):
    """一輪刷新（T06／#190）的請求體。`scenario_ids` 省略或 `null` ＝
    範圍是全部未過期劇本（開站／頂部刷新鈕）；帶一組 id ＝只刷新這幾個
    （建立新劇本，P4）。

    `manual`（PB-08／#300）：這個端點同時服務開站自動刷新（不算
    activity）與頂部刷新鈕（真人主動點擊，算 activity）——兩者在
    HTTP 層是同一種請求形狀，結構上無從分辨，改由呼叫端明確告知。
    預設 `False`（理由同 `refresh_scenario()` 的 `manual` 參數
    docstring：spec §7 警告的風險方向是誤把自動刷新算成 activity，
    不是反過來）。"""
    scenario_ids: list[str] | None = None
    manual: bool = False
    # V3.1-T0（#430）：這輪是「新增當下的補齊」——只處理還沒有任何結果的劇本，
    # 已有結果的原樣不動（0 上游）；補齊失敗有冷卻。沒帶＝使用者明確要求的刷新。
    auto_fill: bool = False


class SuperUserDeleteOwnerRequest(BaseModel):
    """PB-10（#301）：伺服器端可驗證的二次確認（票面 §8：「不能只靠
    前端 modal」）——呼叫端必須明確重複一次目標 owner_id，跟路徑參數
    不符就整個拒絕。前端 modal 只是 UX：略過它、直接打這個端點但不帶
    對的 `confirm_owner_id`，一樣會被拒絕。"""
    confirm_owner_id: str


class SuperUserBatchDeleteOwnersRequest(BaseModel):
    """批次版——`confirm_owner_ids` 必須與 `owner_ids` 集合相同（不分
    順序），不接受「確認了其中幾個就放行全部」這種部分確認。"""
    owner_ids: list[str] = Field(min_length=1)
    confirm_owner_ids: list[str]


class SuperUserSetProtectedRequest(BaseModel):
    """runtime 設定／取消 `protected` lifecycle 旗標，同一套二次確認
    紀律。"""
    protected: bool
    confirm_owner_id: str


class FeedbackRequest(BaseModel):
    """CLAUDE-BETA-LAUNCH-FINAL-001：意見回饋只有兩個使用者欄位，都是純
    文字。頭尾空白先去掉再驗長度——只有空白的欄位視同沒填。"""
    display_name: str
    content: str

    @field_validator("display_name")
    @classmethod
    def _name(cls, v: str) -> str:
        v = v.strip()
        if not v:
            raise ValueError("請填寫稱呼")
        if len(v) > FEEDBACK_NAME_MAX:
            raise ValueError(f"稱呼最多 {FEEDBACK_NAME_MAX} 個字")
        return v

    @field_validator("content")
    @classmethod
    def _content(cls, v: str) -> str:
        v = v.strip()
        if not v:
            raise ValueError("請填寫反饋內容")
        if len(v) > FEEDBACK_CONTENT_MAX:
            raise ValueError(f"反饋內容最多 {FEEDBACK_CONTENT_MAX} 個字")
        return v


# CLAUDE-BETA-LAUNCH-FINAL-001：Owner 明確裁定的封測清場確認字——逐字相同、
# 大小寫也要相同，不要求 owner_id、不要第二層 modal。
BETA_RESET_CONFIRM_PHRASE = "Reset"


class SuperAdminResetBetaRequest(BaseModel):
    """`confirm` 必須逐字等於 `BETA_RESET_CONFIRM_PHRASE`。"""
    confirm: str


class AuthLoginRequest(BaseModel):
    """AUTH-02（#309）：三層角色模型的登入請求體——**只有一個密碼
    欄位**，沒有 username／email／角色選單／account／OAuth。同一份
    表單依密碼命中哪一把（`SUPERADMIN_PASSWORD` 或 `SUPERUSER_
    PASSWORD`）決定角色，不由呼叫端指定。"""
    password: str


class UsageRequest(BaseModel):
    """`Data / API` 其中一列的送出值（Settings／#124）。"""
    mode: Literal[providers.MODES]  # type: ignore[valid-type]
    provider: str | None = None

    @model_validator(mode="after")
    def _provider_matches_mode(self) -> "UsageRequest":
        """自訂**只能**挑已內建 adapter 的資料源——白名單擋在這裡，前端
        送什麼都繞不過去（前端的下拉只是方便，不是防線）。

        預設模式一律把 provider 歸零，不留一個「模式是預設、卻還記著上次
        選的 provider」的狀態——那種資料讀回來時無從判斷該信哪一邊。
        """
        if self.mode == providers.MODE_DEFAULT:
            return self.model_copy(update={"provider": None})
        if self.provider is None:
            raise ValueError("自訂模式必須指定資料源")
        if not providers.is_supported(self.provider):
            raise ValueError(f"不支援的資料源：{self.provider}")
        return self


class SettingsRequest(BaseModel):
    market_data: UsageRequest
    historical_iv: UsageRequest
    # OS-02（#391）：選填。**省略＝保留已存的值**——只送既有兩鍵的舊版
    # 前端（例如只存資料來源）不能順手把機會搜尋設定抹掉。送了也只更新
    # 有送的欄位（`opportunity_settings.merge()`）。
    opportunity_search: opportunity_settings.OpportunitySearchRequest | None = None


class CredentialRequest(BaseModel):
    # 前後空白幾乎一定是貼上時多帶的，不是 token 的一部分；留著會讓
    # 驗證莫名其妙失敗。`min_length` 在去空白之後才檢查。
    token: str

    @field_validator("token")
    @classmethod
    def _strip_and_require(cls, v: str) -> str:
        out = v.strip()
        if not out:
            raise ValueError("token 不可為空")
        return out




# ---------- Historical IV 診斷接線（DG-03／#146） ----------
#
# 這一段只認識「怎麼把 Historical IV 這條路徑的事件送進 emit()」，不
# 認識 HTTP 或 storage 細節——`iv_history()` 端點負責組出真正寫庫的
# `emit`，這裡的函式都只吃一個 `emit` callable。

class _CollectingDiagnostics:
    """DG-03 的 per-request 緩衝：`emit()` 呼叫這個而不是直接呼叫真正
    的 storage，讓 structured log 照樣每筆都發，但 storage 寫入延後到
    這次 request 結束時才依 severity 取捨、限量落盤（見
    `_select_for_persistence`）。"""

    def __init__(self) -> None:
        self.events: list[diagnostics.DiagnosticEvent] = []

    def append_diagnostic(self, event: diagnostics.DiagnosticEvent) -> None:
        self.events.append(event)


# 一次 backfill 最多 25 天 × 數個到期日，每次 vendor 呼叫又拆成
# vendor_fetch／payload_parse 兩筆——不設限的話，一次 request 就能把
# 全域 200 筆的 retention 上限吃光，把先前的證據全部擠掉。
#
# HIVT-03（#154）之後 `metrics` stage 一次 request 最多可以有：舊
# (tenor,delta) 家族 4 筆（單腳 2 筆）＋新 exact-contract 家族每腿 5 筆
# 統計量（單腳 5 筆／兩腿 10 筆）＝最多 14 筆，全部落在 `_ALWAYS_KEPT_
# STAGES` 的無條件保留名額裡。原本 20 的上限在這個量級下會把
# `vendor_fetch`／`reanchor` 這類高診斷價值的逐次事件整批擠出去——調高
# 到 40，讓兩個家族的彙總結論都保留的同時，仍有餘裕留給其他 stage。
#
# HIVR-03（#162）：這個常數本身**不再調高**——legacy 家族的事件量結構上
# 會隨快照數持續成長，調高上限只是把同一個問題往後延。改成 exact-
# contract／legacy 重錨定各自的 subsystem 各自獨立享有一份完整的
# `cap` 名額（見 `_select_for_persistence`），大量 legacy 事件擠掉的
# 只會是同一個 subsystem 裡優先序較低的其他 legacy 事件，不會波及
# exact-contract 的名額。
_DIAGNOSTICS_STORAGE_CAP_PER_REQUEST = 40


# 這幾個 stage 各自是「這次 request 的彙總結論」——`backfill` 每次至多
# 一筆，`metrics` 每個欄位一筆（舊家族單腳 2 筆／兩腿 4 筆；HIVT-03 起
# 新家族每腿再加 5 筆統計量事件），`reconstruction`／`vendor_benchmark`
# 各自每腿一筆（HIVR-07／#166：「這張圖為什麼這麼稀疏」的帳本；
# HIVR-09／#168：vendor IV 合理性比較）。這些都不跟高流量的逐日／逐次
# 事件（`vendor_fetch`／`payload_parse`／`database_write`／`reanchor`，
# 一次 request 可能各自數十筆）搶名額——施工中發現：若混在同一個優先池
# 裡用 `list[:cap]` 前截斷，事件量一大時彙總結論反而會被排在後面而擠
# 出去，跟「使用者最想先看結論」的初衷相反。`staleness` 刻意不在這裡：
# 它本身量體就很低（每腿至多一筆，只在真的抓到新資料時才發），不需要
# 額外保留名額也不太可能被擠掉。
_ALWAYS_KEPT_STAGES = ("backfill", "metrics", "reconstruction",
                      "vendor_benchmark")


def _select_for_persistence(
        events: list[diagnostics.DiagnosticEvent],
        *, cap: int = _DIAGNOSTICS_STORAGE_CAP_PER_REQUEST,
) -> list[diagnostics.DiagnosticEvent]:
    """哪些 events 真的寫進 storage（#146／#147／#162）。log 不受這條
    限制——`emit()` 呼叫當下就已經全部印出去了，這裡只決定「留誰在
    capped 的 storage 裡」，回傳順序與輸入順序一致。

    HIVR-03（#162）：先依 `event.subsystem` 分組，**每個 subsystem 各自**
    套用 `_select_family_for_persistence()` 的三層優先序、各自享有一份
    完整的 `cap` 名額——exact-contract 與 legacy 重錨定互不相搶，大量
    legacy 事件不會把 exact-contract 的名額擠掉，反之亦然。單一
    subsystem 的情境（目前這裡只有這兩個 subsystem，見
    `diagnostics.SUBSYSTEMS`）分組前後行為完全一致。
    """
    by_subsystem: dict[str, list[diagnostics.DiagnosticEvent]] = {}
    for e in events:
        by_subsystem.setdefault(e.subsystem, []).append(e)
    kept_ids = {
        id(e)
        for family_events in by_subsystem.values()
        for e in _select_family_for_persistence(family_events, cap=cap)
    }
    return [e for e in events if id(e) in kept_ids]


def _select_family_for_persistence(
        events: list[diagnostics.DiagnosticEvent], *, cap: int,
) -> list[diagnostics.DiagnosticEvent]:
    """單一 subsystem 內部的三層優先序（`_select_for_persistence` 對
    每個 subsystem 各自呼叫一次）：

    1. `_ALWAYS_KEPT_STAGES`——保留名額最優先，跟它們自己的 severity
       無關（見上方常數的理由）。
    2. 其餘事件裡的 error／warning——依原始順序，額滿為止。
    3. 其餘事件裡的 info——依原始順序，用剩下的名額補滿。
    """
    if len(events) <= cap:
        return events
    reserved = [e for e in events if e.stage in _ALWAYS_KEPT_STAGES][:cap]
    others = [e for e in events if e.stage not in _ALWAYS_KEPT_STAGES]
    budget = cap - len(reserved)

    important = [e for e in others if e.severity in ("error", "warning")]
    info = [e for e in others if e.severity not in ("error", "warning")]
    kept_others_ids = {id(e) for e in important[:budget]}
    remaining = budget - len(kept_others_ids)
    if remaining > 0:
        kept_others_ids |= {id(e) for e in info[:remaining]}

    keep_ids = {id(e) for e in reserved} | kept_others_ids
    return [e for e in events if id(e) in keep_ids]


def _select_for_storage(
        events: list[diagnostics.DiagnosticEvent],
) -> list[diagnostics.DiagnosticEvent]:
    """PERF-02（#178）：`_select_for_persistence()` 選出「這次回應要
    顯示哪些 events」之後，這裡再決定「其中哪些真的值得寫進資料庫」——
    只有 `warning`／`error`，`info` 事件不落盤。這是**額外一層**、獨立
    於既有三層優先序（`_select_family_for_persistence`）之外的過濾，
    只影響落盤，不影響回應內容（呼叫端仍然用未經這層過濾的 `kept` 組
    回應）。回傳順序與輸入順序一致。"""
    return [e for e in events if e.severity in ("warning", "error")]


def _timing_json(sc: Scenario, today: date) -> dict:
    """卡片的「距到期天數」（V3／#51）與「是否已過期」（#68）。

    三件事都是領域規則、都不該讓瀏覽器自己猜：錨點＝該月第三個星期五
    （`timeframe.calendar_anchor`），「今天」＝紐約日曆（`ny_today`），
    「已過期」＝目標月最後一天已過完（`timeframe.month_is_over`）。
    已過期就是負數，夾成 0 會讓過期劇本看起來還有救。

    `expired` 與 `days_to_anchor < 0` 是**不同**的判準：後者以日曆錨點
    （第三個星期五）為準，會在月份真正過完之前就先轉負；前者才是
    `ensure_month_open` 與 `refresh_scenario` 用來擋下的那條規則，
    三處必須用同一個判準，否則清單上的「已過期，不再刷新」會跟批次
    刷新實際跳過的對象兜不起來。

    `today` 由呼叫端傳入、整個回應只取一次——沿用專案既有原則
    （`workspace.card_of(observed=...)`、`ensure_month_open(month, today)`、
    儲存層零 wall-clock）：可測，而且跨午夜的請求不會在同一份清單裡
    出現兩個「今天」。

    刻意不放進 `_scenario_json`：那個結構會原樣寫進 `SCENARIO_CREATED`
    事件，而事件是不可變的事實，不能塞「距今幾天」「是否已過期」這種
    隨時間改變的值。
    """
    month = TargetMonth.from_key(sc.target_month)
    anchor = calendar_anchor(month)
    return {"target_anchor": anchor.isoformat(),
            "days_to_anchor": (anchor - today).days,
            "expired": month_is_over(month, today)}


def _scenario_json(sc: Scenario) -> dict:
    # REPAIR-02（#239，FIX-01，#052 audit Root Cause A）：全站唯一序列化
    # `Scenario.strategies` 的地方——`_row_json()` 內嵌呼叫它，所以這裡
    # 正規化一次，等於同時修好 `list_scenarios`／`get_scenario` 兩個
    # GET 端點**與** `refresh_scenario`／`refresh_run`（走
    # `_refresh_and_save()` → `_row_json()`）對 legacy 劇本的回應——不是
    # 只挑兩個 GET 端點動。舊（pre-V2）劇本存的是 legacy subtype 字串，
    # 未正規化直接透傳的話，前端 checkbox 判斷式對不上、使用者不改動
    # 任何 checkbox 直接儲存都會被後端 family 白名單拒絕（422）。
    # `create_scenario()`／`edit_scenario()` 寫入前已各自正規化過，這裡
    # 再正規化一次是冪等的（不會改變已經是 family 代碼的值），OD-01：
    # 只修讀取端，不做任何 DB migration，stored 的原始值不受影響。
    return {"id": sc.id, "symbol": sc.symbol, "direction": sc.direction,
            "target_price": sc.target_price, "target_month": sc.target_month,
            "notes": sc.notes, "strategies": list(normalize_families(sc.strategies)),
            "created_at": sc.created_at, "archived_at": sc.archived_at,
            "best_price": sc.best_price, "worst_price": sc.worst_price,
            # V3.1-T12（#433）：從機會存成時的原始推薦（唯讀、永久保存），與劇本條件是否已被修改。
            "origin": sc.origin, "origin_modified": _origin_modified(sc)}


def _origin_modified(sc: Scenario) -> bool:
    """劇本的目標價／目標月份已不同於原始推薦當時的條件（原始推薦本身不動，只標示）。"""
    if not sc.origin:
        return False
    saved = sc.origin.get("scenario") or {}
    price = saved.get("target_price")
    return (saved.get("target_month") != sc.target_month
            or price is None or abs(float(price) - sc.target_price) > 1e-9
            or list(normalize_families(sc.strategies)) != list(saved.get("strategies") or []))


def _family_returns(sc: Scenario, per_family: dict | None, enabled: Sequence[str] | None, *,
                    has_result: bool, stale: bool, incomplete: Collection[str] = ()) -> dict:
    """V3.5（#483，D9–D11）：每個啟用的策略類型各自的最佳達標報酬與狀態——**直接取自已存的每類最佳策略**
    （`per_family`，每次分析都保存），不重抓、不重算，也不拿另一類的結果或 0 填補。狀態四選一：
    `ok`（有最佳策略，帶 `return`）／`not_selected`（這個劇本沒選這一類）／`not_calculated`（還沒算過、
    參數已改過待重算，或舊結果沒有每類資料——不自動重算）／`no_qualifying`（有算過、這一類沒有合格策略）。
    `incomplete`＝這次分析有策略逾時、沒算完的類型：沒有候選時是 `not_calculated`，不能說成 `no_qualifying`。
    「計算失敗」不在這裡：失敗不會留下結果列，畫面照舊用重新整理當下的錯誤訊息。"""
    families = list(enabled) if enabled is not None else sorted(set(STRATEGY_FAMILY.values()))
    selected = set(normalize_families(sc.strategies)) if sc.strategies else set()
    out: dict = {}
    for fam in families:
        if fam not in selected:
            out[fam] = {"state": "not_selected", "return": None, "strategy": None}
        elif stale or not has_result or per_family is None:
            out[fam] = {"state": "not_calculated", "return": None, "strategy": None}
        elif fam in per_family and per_family[fam]:
            c = per_family[fam]
            out[fam] = {"state": "ok", "return": c.get("baseline_return"), "strategy": c.get("strategy")}
        else:
            state = "not_calculated" if fam in incomplete else "no_qualifying"
            out[fam] = {"state": state, "return": None, "strategy": None}
    return out


def _row_json(sc: Scenario, today: date, *, analyzed_at: str | None,
              best_return: float | None,
              representative_candidate: dict | None,
              spot: float | None = None,
              family_eligibility: dict | None = None,
              enabled: Sequence[str] | None = None,
              analysis_state: str | None = None,
              previous_result: dict | None = None,
              per_family: dict | None = None) -> dict:
    """劇本在清單上的那一列。建立、列出、刷新三處共用同一個組裝函式——
    形狀只要差一個欄位，客戶端就得為同一個東西維護兩種型別。

    `representative_candidate`（MVP-v2／#77、#78）：代表候選的完整身分
    （策略／各腿履約價與權別／實際到期日），與 `best_return` 同一次走訪
    （`store.representative_candidate`），數值上不可能對不上。

    `spot`（QA 修正）：那次分析當下的標的現價，讓清單卡片有比較基準
    ——目標價／最高／最低（後兩者來自 `_scenario_json`）少了現價就只是
    三個孤立數字。尚未分析過時為 `None`。

    `family_eligibility`（T10／#227，Initial V2）：最近一次分析當下算出
    的 family 可選／不可選 verdict（`store._family_eligibility_map()`
    的輸出，鍵是 family 代碼）——編輯表單需要它才能顯示「這個 family
    現在為什麼不可選」，不該為此把整份 view 撈回來，與
    `representative_candidate`／`best_return` 同一個模式。尚未分析過
    時為 `None`（沒有可顯示的 verdict，不是假造一份「全部可選」）。

    SW-12（#342）：`cost_sparkline`（OG-04／#323，Spread 淨成本走勢
    清單頁 sparkline 欄）隨該功能整個退休，已從回應形狀移除。"""
    row = {**_scenario_json(sc), **_timing_json(sc, today),
           "latest_analyzed_at": analyzed_at, "best_return": best_return,
           "representative_candidate": representative_candidate,
           "spot": spot, "family_eligibility": family_eligibility,
           # V3.5（#483）：兩類策略各自的最佳達標報酬與狀態（加性；既有欄位與「兩類取高」的冠軍不變）。
           "family_returns": _family_returns(
               sc,
               # 分析跑完但零候選時存的是 `per_family=None`。`per_family` 欄位比 `family_eligibility` 早出現，
               # 有後者就代表寫入端一定會寫前者：空值＝算過、沒有合格策略，不是舊紀錄的「沒算過」。
               {} if per_family is None and best_return is None and family_eligibility is not None else per_family,
               enabled, has_result=analyzed_at is not None, stale=analysis_state == refresh_rules.STALE_PARAMS,
               incomplete={f for f, v in (family_eligibility or {}).items() if v.get("incomplete")})}
    if analysis_state is not None:
        # V3.1-T0（#430）：這份列的結果相對目前設定的狀態（current／stale_params／
        # missing）。`stale_params` 時 headline 欄位已被清成 None，舊結果只放在
        # `previous_result`（明確標示「舊參數結果」的區塊才讀它）。
        row["analysis_state"] = analysis_state
        row["previous_result"] = previous_result
    if enabled is not None:
        # V3.1-T1（#421）：這個劇本的策略在目前全域政策下的狀態——前端據此顯示
        # 「策略已停用，僅保留歷史結果」，不必自己重算一次交集。
        active, disabled = strategy_policy.split_families(sc.strategies, enabled)
        row["strategy_policy"] = {"active": list(active),
                                  "disabled": list(disabled),
                                  "all_disabled": not active}
    return row


def _policy_filtered(latest: ResultRecord | ResultSummary | None,
                     enabled: Sequence[str]) -> dict:
    """V3.1-T1（#421）：已存結果的卡片摘要在**讀取時**依目前的全域策略政策
    過濾——被停用 family 的代表候選不能當成 headline，也不顯示它的可選／不可選
    verdict。資料本身不改、不刪：政策切換回來時原樣還在。沒有 `per_family`
    的舊結果，只看已存代表候選的策略屬不屬於啟用的 family。"""
    on = set(enabled)
    per_family = latest.per_family
    elig = latest.family_eligibility
    elig_out = ({f: v for f, v in elig.items() if f in on} if elig else elig)
    if per_family and any(f not in on for f in per_family):
        # 有 family 被停用：headline 只能從仍啟用的 family 裡取。
        kept = {f: c for f, c in per_family.items() if f in on}
        rep = (max(kept.values(), key=lambda c: c["baseline_return"])
               if kept else None)
        best = rep["baseline_return"] if rep else None
    else:
        # 沒有任何已存 family 被停用：原樣回已存的值，不重算（舊資料的
        # `best_return` 與 `per_family` 不一定能逐位對上，這裡也不必對上）。
        rep = latest.representative_candidate
        if rep is not None and STRATEGY_FAMILY.get(rep.get("strategy")) not in on:
            rep, best = None, None
        else:
            best = latest.best_return
    kept_pf = ({f: c for f, c in per_family.items() if f in on} if per_family else per_family)
    return {"best_return": best, "representative_candidate": rep,
            "family_eligibility": elig_out, "per_family": kept_pf}


def _summary_of(latest: ResultRecord | ResultSummary | None,
                enabled: Sequence[str] | None = None) -> dict:
    """從一筆「最新結果」（`ResultRecord` 或 `ResultSummary`，兩者皆有
    `analyzed_at`／`best_return`／`representative_candidate`／
    `family_eligibility`）取出卡片要的欄位；沒有結果（`None`，劇本從未
    成功分析過）時皆為 `None`——卡片據此顯示「—」與「尚未分析」，不是
    0 或一組假的候選。列出、詳細頁、刷新（含過期短路）共用同一個形狀，
    不必各自重寫一次 `if x else None`。"""
    out = {"analyzed_at": latest.analyzed_at if latest else None,
           "best_return": latest.best_return if latest else None,
           "representative_candidate":
               latest.representative_candidate if latest else None,
           "spot": latest.spot if latest else None,
           "family_eligibility":
               latest.family_eligibility if latest else None,
           "per_family": latest.per_family if latest else None}
    if latest is not None and enabled is not None:
        out.update(_policy_filtered(latest, enabled))
    return out


def _card(sc: Scenario, today: date, latest: ResultRecord | ResultSummary | None,
          enabled: Sequence[str]) -> dict:
    """劇本卡片列（列出、詳細、編輯、刷新短路共用）：`_row_json()` ＋ 政策過濾後的
    摘要 ＋ `analysis_state`（V3.1-T0／#430）。

    結果相對目前設定已過期（`stale_params`，例如編輯了目標價）時：headline 欄位
    （`best_return`／`representative_candidate`／`family_eligibility`）清成
    `None`——不把舊參數的數字當成目前結果；舊結果完整保留在資料庫，並只放進
    `previous_result`（連同它當時的輸入），讓畫面在明確標示「舊參數結果」的區塊
    才顯示。"""
    active, _disabled = strategy_policy.split_families(sc.strategies, enabled)
    resolved = getattr(latest, "resolved_params", None)
    requested = getattr(latest, "requested_strategies", None)
    state = refresh_rules.analysis_state(
        target_price=sc.target_price, target_month=sc.target_month,
        best_price=sc.best_price, worst_price=sc.worst_price,
        active_families=active, has_result=latest is not None,
        resolved_params=resolved, requested_strategies=requested,
        enabled_families=enabled)
    summary = _summary_of(latest, enabled)
    previous = None
    if state == refresh_rules.STALE_PARAMS:
        previous = {"best_return": summary["best_return"],
                    "representative_candidate": summary["representative_candidate"],
                    "inputs": refresh_rules.previous_inputs(resolved, requested)}
        summary = {**summary, "best_return": None, "representative_candidate": None,
                   "family_eligibility": None, "per_family": None}
    return _row_json(sc, today, enabled=enabled, analysis_state=state,
                     previous_result=previous, **summary)


def _event_json(event: dict) -> dict:
    """`Storage.list_events()` 的原始 dict 直接序列化前先過這裡。

    SCALE-06（#256，Ownership A-1 Expand，`/code-review` Spec 軸抓到
    的真缺口）：`owner_id` 是儲存層的資料 boundary 標記，不是 wire
    contract 的一部分——AC-3「production 行為逐位元不變」要求本票
    純加法欄位不能悄悄變成任何既有 HTTP 回應的一部分。過濾發生在
    序列化邊界，不是在 `Storage.list_events()` 本身（那裡仍然如實
    回傳完整資料，未來需要真的用到 owner_id 的呼叫端不受影響）。"""
    return {k: v for k, v in event.items() if k != "owner_id"}


def _diagnostic_json(event) -> dict:
    """`DiagnosticEvent` 直接序列化前先過這裡——同一個理由、同一個
    修法，見 `_event_json()`。"""
    d = dataclasses.asdict(event)
    d.pop("owner_id", None)
    return d


def _fail(stage: str, status: int, message: str, **extra: object) -> HTTPException:
    """失敗分層（V4／#52）。

    錯誤主體帶 `stage`，而不是只給一句話：「抓不到報價」與「分析失敗」
    使用者能做的處置不同（前者重試有意義、後者沒有），畫面要能分開講。
    `message` 仍是給人看的完整句子——舊的字串型 detail 客戶端照樣可讀。

    `**extra`（SCALE-05／#260）：additive metadata，只有呼叫端明確
    傳入時才會出現在 `detail` 裡——既有三個呼叫端（`params`／
    `analyze`／`archived`）從未傳入，`detail` 因此逐位元不變（AC-1）。
    """
    detail: dict = {"stage": stage, "message": message}
    detail.update(extra)
    return HTTPException(status_code=status, detail=detail)


def _classify_fetch_failure(storage: Storage, e: FetchError, symbol: str) -> HTTPException:
    """抓鏈失敗的**唯一**分類點（SCALE-05／#260，AC-6；PB-06／#299
    擴充）——`_analyze()`（`refresh_scenario` 走這條）與 `refresh_run`
    的 group-level 抓鏈共用同一份判準，不在兩處各自判斷一次、避免
    分類邏輯漂移。

    三種結果，依序判斷：

    1. `e` 是 `vendor_fuse.GlobalVendorFuseTripped`（PB-06）——全站今日
       vendor 預算已用完，我們自己選擇不打，與 vendor 有沒有抱怨無關。
       這個判斷刻意放在最前面：`_vendor_attempt()` 的 fuse 檢查發生在
       **那一個** attempt 的上游呼叫之前，這個例外類別因此**保證**代表
       最後這次沒送出的真正原因（同一次抓鏈前面的 attempt 可能已經
       送出並失敗——例如自訂 provider 失敗後 fallback 前 fuse 剛好滿——
       回報的是最後擋下來的那一層）——不需要（也不該）回頭再問一次
       `chain_backoff.status()` 來猜測，那樣反而可能把「我們自己的預算」誤植成
       「vendor 剛剛回應限流」，讓使用者看到不實的理由。`"vendor_
       budget_exhausted"`（429，非 5xx——spec §14 明文要求；facts-only，
       不帶評價字眼）。
    2. 目前正處於 Cboe 的 provider-global 限流封鎖窗
       （`chain_backoff.status()`）——`"rate_limited"`（429，附上
       `chain_backoff.status()` 給的全部結構化事實，AC-2）。這與上面
       第 1 點是**兩個獨立、互不覆寫的判準**（PB-06 票面明文要求）：
       即使 fuse 沒有觸發、單純是 Cboe 真的在限流，這條分支照舊生效；
       兩者同時為真時，這次失敗究竟走哪一條完全由「這次呼叫到底有沒有
       真的碰到上游」決定，不是猜測，UI 因此不會出現自相矛盾的訊息。
    3. 其餘——維持既有 `"fetch"`（502）分層，逐字不變。

    `.detail` 是純 dict，`refresh_run` 直接拿去併進批次結果的一筆
    失敗項，不必重新包一次 HTTPException。"""
    if isinstance(e, quote_quality.QuoteCooldown):
        # V3.1-T2（#423）：這一檔近期才因為報價不足被擋下，冷卻中——這次沒有送出任何上游請求。
        return _fail("quote_insufficient", 429, e.reason,
                     next_retry_at=e.next_retry_at, cooldown=True)
    if isinstance(e, abuse_control.UsageLimited):
        # SECURITY-FIX-02：per-owner quota／source burst——我們自己擋下
        # 的，一樣不回 5xx、不假裝是 vendor 的問題。
        return _fail("usage_limited", 429, "查詢太頻繁，請稍後再試")
    if isinstance(e, vendor_fuse.GlobalVendorFuseTripped):
        return _fail("vendor_budget_exhausted", 429,
                     "今日全站報價查詢預算已用完，畫面沿用既有資料，"
                     "請稍後或明天再試")
    for source, label in (("cboe", "Cboe"), ("yahoo", "Yahoo")):
        rl = chain_backoff.status(storage, source)
        if rl is not None:
            return _fail("rate_limited", 429,
                         f"{symbol} 的報價來源目前受限流（{label}），請稍後再試",
                         **rl)
    return _fail("fetch", 502, f"抓不到 {symbol} 的報價：{e}")


def is_rate_limit_stop(e: BaseException) -> bool:
    """這次抓鏈失敗**本身**就是限流造成的（上游回 429，或來源在 429 封鎖窗內被跳過）——
    批次迴圈（刷新全部、機會搜尋、背景分析）據此停下整輪、記 `rate_limited`，不逐檔重試轟炸
    （V3.1-T6／#426）。一般失敗（找不到標的、連線失敗）不算。"""
    return isinstance(e, (RateLimitedError, chain_backoff.BlockedByBackoff))


def create_app(*, fetch: FetchChain = service.fetch_chain,
               storage: Storage | None = None,
               rate_loader: RateCurveLoader = service.default_rate_curve_loader,
               dividend_loader: DividendLoader = service.default_dividend_loader,
               verify_provider: VerifyProvider = providers.default_verify,
               custom_fetch: CustomFetch = providers.default_fetch_chain,
               historical_surface: HistoricalSurface =
                   providers.default_historical_surface,
               contract_history: ContractHistoryFetch =
                   providers.default_contract_history,
               rate_curve_rows: RateCurveRowsFetch =
                   treasury_data.fetch_curve_range,
               refresh_run_budget: timedelta = REFRESH_RUN_BUDGET,
               cron_run_budget: timedelta = CRON_RUN_BUDGET,
               opportunity_analysis_policy: opportunity_analysis.AnalysisPolicy =
                   opportunity_analysis.DEFAULT_POLICY,
               refresh_run_group_limit: int = REFRESH_RUN_GROUP_LIMIT,
               analysis_deadline_seconds: float | None = ANALYSIS_DEADLINE_SECONDS,
               split_check: Callable[[str], Sequence] | None = None,
               cboe_fetch: FetchChain | None = None,
               chain_backoff_default: timedelta = chain_backoff.DEFAULT_BACKOFF,
               lean_chain_fetch: bool | None = None,
               lean_scenario_fetch: bool | None = None,
               cboe_skip_threshold: int = chain_backoff.UNAVAILABLE_THRESHOLD,
               cboe_skip_cooldown: timedelta = chain_backoff.UNAVAILABLE_COOLDOWN,
               quote_min_valid_ratio: float | None = None,
               quote_retry_cooldown: timedelta | None = None,
               identity_resolver: IdentityResolver = cookie_identity_resolver,
               cron_secret: str | None = None,
               superuser_password: str | None = None,
               superadmin_password: str | None = None,
               enable_metrics: bool = True,
               anonymous_max_active_scenarios: int | None = None,
               global_vendor_daily_budget: int | None = None,
               anonymous_retention_days: int | None = None,
               anonymous_grace_period_days: int | None = None,
               anonymous_cleanup_batch_size: int | None = None,
               anonymous_empty_owner_retention_days: int | None = None,
               owner_cookie_renew_after_days: int | None = None,
               owner_vendor_quota: tuple[int, int, int] | None = None,
               source_vendor_burst: tuple[int, int] | None = None,
               new_owner_tier_share: float | None = None,
               new_owner_tier_age_hours: int | None = None,
               login_attempt_limits: tuple[int, int] | None = None,
               source_hmac_secret: str | None = None,
               trusted_ip_header: object = _AUTO,
               clock: Callable[[], float] | None = None,
               digest_smtp_host: str | None = None,
               digest_smtp_port: int | None = None,
               digest_smtp_user: str | None = None,
               digest_smtp_password: str | None = None,
               digest_email_from: str | None = None,
               digest_email_to: str | None = None,
               storage_alert_cap_bytes: int | None = None,
               cleanup_missed_days_threshold: int | None = None,
               chain_error_rate_threshold: float | None = None,
               analyst_source: AnalystSource | None = None,
               opportunity_fetch_cap: int | None = None,
               consensus_rules: ConsensusRules | None = None,
               target_month_rule: str | None = None,
               consensus_refresh_symbol_cap: int | None = None,
               consensus_refresh_policy: consensus_cache.RefreshPolicy | None = None,
               consensus_refresh_sleep: Callable[[float], None] | None = None,
               daily_cpu_budget_seconds: float | None = None,
               wake_scheduler: scan_wake.WakeScheduler | None = None,
               ) -> FastAPI:
    """`fetch`／`storage`／`rate_loader`／`dividend_loader` 皆可注入：
    測試傳入固定快照、記憶體假體與假來源，因此不打真網路、不碰真資料庫，
    決定性。

    `rate_curve_rows`（HIVR-06／#165）：Historical IV Trend reconstruction
    專用，回傳一段區間**全部**的曲線列（不是只回最新一列的
    `rate_loader`）——`ratecurve.curve_asof()` 用它逐一觀測日查表，
    每筆觀測的利率因此對齊自己的日期，不是套用「今天」的曲線。預設接
    HIVR-01（#160）新增的 `treasury.fetch_curve_range`，是這個參數本身
    收到的**未快取**來源——真正對外生效的是 `_cached_rate_curve_rows()`
    包出來、疊了 PERF-03（#179）年份為鍵持久快取的版本，見下方；失敗
    只讓那幾天的觀測記成 `no_rate`、不擋其餘計算。（HIVR-06 當時的決定
    「不疊持久快取、每次即時抓取」已由 PERF-03 的效能實測結果取代——
    同一 symbol 第二次以後的 iv-history 請求不必再對外打 Treasury 的
    即時 HTTP 請求。）

    `rate_loader`（#67）是資料源本身的介面——目前預設接的
    `service.default_rate_curve_loader`（Treasury）是 #73／#74 選型與
    production 實測後的落地結果（研究見
    `docs/research/interest-rate-source-selection.md`，探測結果見該文
    §6.4）；備援層（FRED／FMP，皆需金鑰）待需求方申請金鑰後再接，
    介面本身已是可替換的。真正對外生效的是 `_rate_curve_loader()`
    包出來、疊了持久快取的版本，見下方。

    `dividend_loader`（#123）同一套設計：預設接
    `service.default_dividend_loader`（Yahoo→FMP→Nasdaq），是 #120
    production 實測後的落地結果（`docs/research/dividend-yield-source-
    selection.md` §12.4）；真正對外生效的是 `_dividend_loader()` 包出來、
    疊了持久快取（per-symbol，90 天陳舊窗）的版本，見下方。

    `cboe_fetch`（SCALE-04／#255）：Cboe 這一步本身的抓取函式，預設
    `None`——**故意不直接把預設值定成 `cboe.fetch_chain`**：Python
    的預設參數值只在函式定義當下算一次，若寫成
    `cboe_fetch: FetchChain = cboe.fetch_chain`，之後任何
    `monkeypatch.setattr(cboe, "fetch_chain", ...)` 都會被這個提早
    綁死的參照繞過（既有大量測試正是這樣注入假體，不是透過這個新
    DI 參數）。`None` 時 `_default_fetch()` 內部改用延遲的模組屬性
    查找（`from option_chaser.data import cboe as cboe_module；
    cboe_module.fetch_chain`），行為與 `service.fetch_chain()` 既有
    的 lazy import 手法一致，monkeypatch 才吃得到。只在呼叫端沒有
    覆寫 `fetch` 時才生效（見 `_default_fetch()`）：`fetch` 是完整
    降級鏈（Cboe→yfinance）的複合入口，既有測試普遍直接整組覆寫它
    注入固定快照，那些呼叫根本不會走到 Cboe，backoff 包裝也無從
    套用，這是預期行為（測試決定性、零網路）。只有 production 預設
    （`fetch is service.fetch_chain`，未被覆寫）才會把 Cboe 呼叫點
    包上 provider-global backoff（`api_app.chain_backoff`）。

    `chain_backoff_default`（SCALE-04／#255，AC-7）：Retry-After 缺席時
    要封鎖多久的預設值，`create_app()` 的一般 DI 參數——與
    `refresh_run_budget`／`analysis_deadline_seconds` 同一種「不可變值
    當預設值」寫法，不受前面 `cboe_fetch` 那個 eager-binding 陷阱影響
    （陷阱只發生在把「函式」綁進預設值；`timedelta` 是不可變值，綁死
    在函式定義當下沒有問題）。這是 AC-7「可透過既有設定／DI 停用或設為
    0，作 rollback」字面要求的落地：先前只是
    `chain_backoff.backoff_aware_fetch()` 的私有參數，production 路徑
    完全碰不到；改成 `create_app()` 的建構參數後，未來要停用 backoff
    （例如懷疑它本身在搗亂）只需要用 `create_app(chain_backoff_default=
    timedelta(0))` 重新建構 app，不必修改 `chain_backoff.py` 或
    `main.py` 任何一行程式碼。

    `identity_resolver`（SCALE-06／#256 Ownership A-1 Expand；PB-02／
    #294 Anonymous Public Beta 起切換為 production enforce）：這次
    request「屬於誰」——**只是 data boundary 標記，不是 authentication／
    privacy**（那是軸二 Super User，PB-09）。

    **production 預設 `cookie_identity_resolver`**：讀取
    `identity.resolved_owner_scope()` 設定的 ContextVar，真正的解析／
    建立邏輯在 `_request_scope_middleware`（見下方，唯一判斷點）——
    未被覆寫時，任何真實請求都不再回傳 `SOLO_OWNER`。既有 27 處呼叫端
    不變：這仍是一個零參數、對整個 app 生命週期只需要讀一次的函式，
    直接當一般函式值傳入即可，不受 `cboe_fetch` 那個 eager-binding
    陷阱影響。

    **測試／未來需要固定身份的呼叫端**：顯式傳入
    `identity_resolver=default_identity_resolver`（或等價的
    `lambda: "solo"`／`lambda: "alice"`）即可完全繞開 cookie／storage
    owner 解析——`_request_scope_middleware` 用
    `identity_resolver is cookie_identity_resolver` 判斷是否要跑 cookie
    邏輯，只在**沒有被覆寫**（production 唯一路徑）時才觸發；一旦被
    覆寫，行為與 PB-02 之前逐位元相同（不讀 cookie、不寫 owner 表、不
    簽發 `Set-Cookie`）。這不是「一部分 production 請求走 solo」的雙軌
    設計——production 永遠只有一條路徑（cookie），這條分支只服務主動
    選擇繞過它的呼叫端（既有 `test_scale06`／`test_scale11` 大量依賴
    這個 DI 注入點做多身份隔離測試）。

    `analyst_source`（OS-03／#392）：分析師目標價資料來源
    （`api_app.analyst_source.AnalystSource`）。**預設 `None`＝尚未設定**：
    本輪沒有任何真實來源，共識清單回 `configured: false`、每日 cron
    回 `skipped`。測試與本機驗證腳本才注入 `FixtureAnalystSource`。

    `opportunity_fetch_cap`（OS-04／#393）：一次機會搜尋最多處理幾檔
    （入選數或 `symbols` 超過就只取前 N 檔、超出的放 `deferred`、回應標
    `truncated`）。`None` 讀環境變數 `OPPORTUNITY_FETCH_CAP`，再落回
    `opportunity_search.DEFAULT_FETCH_CAP`（50，數值待 #386）。

    `consensus_rules`／`target_month_rule`（user story 40：保持可設定、
    不寫死）：資料品質規則 R（`option_chaser.consensus.ConsensusRules`）與
    Consensus Scenario 的 target_month 規則（`consensus.TARGET_MONTH_RULES`
    之一）。`None` ＝暫定預設（`consensus_cache.DEFAULT_RULES`／
    `DEFAULT_TARGET_MONTH_RULE`，待 #385／#381）。注入的值同時用於每日
    更新、共識清單（`rules` 區塊照實回報）與搜尋；不認得的月份規則在
    建 app 時就拒絕（`ValueError`），不留到第一次請求才炸。

    `consensus_refresh_symbol_cap`：每日共識更新母體的總上限（超出時的截斷順序
    見 `consensus_cache.refresh_universe()`）。`None` 讀環境變數
    `CONSENSUS_REFRESH_SYMBOL_CAP`，再落回
    `consensus_cache.DEFAULT_REFRESH_SYMBOL_CAP`（600：S&P 500＋自訂清單，V2-02／#403）。

    `consensus_refresh_policy`（LIVE-T3／#398）：分析師資料更新的重試次數、
    冷卻、429 冷卻、每日上游呼叫上限、處理中標記逾時、呼叫間隔與 SU 端點
    每批檔數（`consensus_cache.RefreshPolicy`）。`None` 讀 `CONSENSUS_*`
    環境變數（`RefreshPolicy.from_env()`），再落回預設。cron 與 SU 的
    「更新分析師資料」共用同一份。`consensus_refresh_sleep`：呼叫間隔用的
    等待函式，預設 `time.sleep`（測試注入記錄器）；「現在幾點」沿用 `clock`。

    `cron_secret`（SCALE-07／#257，Treasury Cron）：`GET /api/cron/
    warm-rate-cache` 驗證 `Authorization: Bearer <cron_secret>` 用的
    比對值。預設 `None`——production 由呼叫端（`api/index.py`）留白，
    在函式本體裡才惰性讀 `os.environ.get("CRON_SECRET")`（比照
    `database_url()` 既有「呼叫時讀環境變數，可用顯式值覆寫供測試」
    的既有慣例，不是 `cboe_fetch` 那種函式參照的 eager-binding
    陷阱——這裡只是一個設定字串，讀一次環境變數沒有 monkeypatch
    失效的問題，但仍選擇惰性讀取以維持測試決定性：傳入顯式字串
    （含空字串）時完全不去看真實環境變數）。這把 secret 缺失或不符
    一律 401 fail-closed——不像 `provider_credentials` 那種使用者自己
    設定的 token，這是 Vercel 平台層級的基礎設施密鑰，沒有對應的
    Settings UI，本 app 只單純驗證有沒有對上。

    `superuser_password`／`superadmin_password`（AUTH-02／#309，
    正式接線於 AUTH-03／#310，spec #307 三層角色模型）：`POST
    /api/auth/login` 依序比對 `superadmin_password` → `superuser_
    password`（先比更高權限那把，兩把密碼不會重疊，順序本身不影響
    正確性，但讓程式碼讀起來與 `Role` 的等級順序一致）；命中即簽發
    對應角色的 role session（AUTH-01）。**軸二（User Level）唯一的
    驗證機制**——`api_app/superuser.py::require_role()` 是全站唯一
    的授權判斷點，全部受保護介面（`GET /api/ops/metrics`、
    `owner_credentials` 三個寫入端點、PB-10 的跨 owner 管理端點）皆
    要求 `minimum=Role.SUPERADMIN`，與軸一的 owner cookie 正交
    （`require_role()` 完全不讀 `identity_resolver()` 或任何
    owner_id，見 `superuser.py` 檔頭）。同一套「`None`＝呼叫時才讀
    環境變數」既有慣例（`SUPERUSER_PASSWORD`／`SUPERADMIN_
    PASSWORD`）；兩把密碼皆為人類自訂字串（非隨機 secret），預期
    長期不換——**沒有任何密碼輪替／變更偵測機制**：換掉環境變數
    重新部署，既有、尚未登出的 role session 依然有效（Owner 明確
    裁示取消 password rotation，見 #307 Further Notes、#309
    2026-09-17 修正）。

    ⚠ `admin_secret`（PB-09／#298）與它取代的更早的 `ops_secret`
    （SCALE-08）已於 AUTH-03（#310）**正式退役**（非降格）：舊
    `is_superuser()`／`require_superuser()`／`ADMIN_SECRET` 整組
    移除，全部原本受它們保護的端點改用上面的 `require_role()`。
    `ADMIN_SECRET`／`OPS_SECRET` 兩個環境變數即使還留在部署環境裡
    也不再被任何程式碼讀取（純死配置，Owner 可安全移除）；
    `CRON_SECRET` 完全不受影響，繼續服務 Vercel Cron 既有的機器對
    機器呼叫。

    `enable_metrics`（同票）：整組 S0 觀測的總開關（Rollback Point）。
    關閉時全部指標（SCALE-08 當時七類＋PB-08 新增的
    `abandoned_owner_cleanup_count`）的記錄呼叫直接是 no-op——AC-4
    要求觀測 ON/OFF
    對任何既有產品 API 回應的序列化 JSON **逐位元一致**，這個開關本身
    就是那個宣稱的可驗證落地點：兩種狀態下跑同一組請求，除了新增的
    `GET /api/ops/metrics` 端點本身，其餘回應必須無法分辨開關是開是關。

    `anonymous_max_active_scenarios`（PB-05／#297，Anonymous Public
    Beta §8）：per-owner 成本煞車——限制單一 owner 的**未封存**劇本數
    （`create_scenario()` 拒絕第 N+1 個，409，非 500；封存的劇本結構
    上不計入，`list_scenarios()` 的 `include_archived` 預設就是
    `False`）。比照 `ANONYMOUS_MAX_ACTIVE_SCENARIOS` 同名環境變數
    （`_env_int()` 讀取），`None` 時讀環境變數或落回上方常數；顯式
    傳入 `0`（或負數）停用，供測試與 rollback 使用。

    SW-10（#340，Owner 真機驗收）：原本這裡還有一個
    `anonymous_refresh_min_interval_minutes`（PB-05 節流，同一
    scenario 兩次「真正抓一份新鏈」之間至少要間隔幾分鐘）——這是
    Owner 直接裁示整段移除的產品層限制，`_refresh_throttled()`／
    `_sc_throttled()` 兩個既有函式與這個 DI 參數一併刪除，不是改成
    一個「不再生效」的旗標。

    `global_vendor_daily_budget`（PB-06／#299，Anonymous Public Beta
    §8）：per-owner 額度（上方）之上再加一道 system-wide 保險絲——
    全站今天累計真正打了幾次上游（`api_app.metrics` 既有
    `chain_fetch_count` 指標，見 `_vendor_attempt()`）達到這個
    數字後，**任何**新的抓鏈嘗試（不分 owner、不分是否為 Super User，
    spec §8 v3 明文「不豁免」）一律短路成
    `vendor_fuse.GlobalVendorFuseTripped`（見 `_vendor_attempt()`），由
    `_classify_fetch_failure()` 分類成 429＋`stage="vendor_budget_
    exhausted"`——與既有 `rate_limited`（真實 Cboe 429，被動反應）是
    兩個獨立分類，刻意不合併：那個代表「vendor 剛剛回我們沒有」，這個
    代表「我們自己決定今天打夠了」，語意不同、觸發條件也彼此獨立
    （見 `api_app/vendor_fuse.py` 檔頭）。`None` 時讀 `GLOBAL_VENDOR_
    DAILY_BUDGET` 環境變數或落回上方常數；`<=0` 停用（今天的行為，
    供 rollback／測試）。

    `anonymous_retention_days`／`anonymous_grace_period_days`／
    `anonymous_empty_owner_retention_days`（SECURITY-FIX-01：錨點改成
    browser identity 的 `last_seen_at`，見 `api_app.anonymous_lifecycle`）／
    `anonymous_cleanup_batch_size`（PB-08／#300，Anonymous Public
    Beta §7）：匿名擁有者三段式生命週期——`last_activity_at`（PB-01
    既有欄位）距今超過前者天數＝Abandoned，再超過後者天數＝Eligible
    for hard delete（`api_app.anonymous_lifecycle.classify()`，純
    函式、不持久化這個分類結果本身）。`GET /api/cron/cleanup-
    abandoned-owners`（下方）逐批掃描並清除，`protected` 的 owner
    （Owner 自己遷移過去的那個，PB-03）在進入分類判斷**之前**就已經
    被濾掉，不是分類結果剛好回 active。三者皆可經 DI 或同名環境變數
    覆寫，`None` 時落回同名常數。

    `digest_smtp_host`／`digest_smtp_port`／`digest_smtp_user`／
    `digest_smtp_password`／`digest_email_from`／`digest_email_to`
    （PB-11／#303）：每日摘要信的 SMTP 設定（`api_app/digest.py`），
    對應同名環境變數（`DIGEST_SMTP_HOST` 等）。**任一項缺席，
    `GET /api/cron/daily-digest` 一樣會算完整份快照＋回傳，只是不會
    真的寄信**——比照 PB-13 的 Sentry 接線「未設定即嚴格 no-op」，
    digest 端點本身在完全沒有信箱設定的環境（例如本地開發、測試）
    仍可被驗證。FREE-FIRST（spec §13）：任何提供免費 SMTP relay 的
    信箱皆可設定，程式碼不綁死特定 vendor。

    `storage_alert_cap_bytes`／`cleanup_missed_days_threshold`／
    `chain_error_rate_threshold`（PB-11／#303）：daily digest 四條
    alert 判準（`api_app/ops_alerts.py`）裡三條可調的數值門檻——
    `None` 時讀對應環境變數（`STORAGE_ALERT_CAP_BYTES`／
    `CLEANUP_MISSED_DAYS_THRESHOLD`／`CHAIN_ERROR_RATE_THRESHOLD`）
    或落回該模組自己的保守預設值。第四條（429 持續性事故）沿用既有
    `chain_backoff.INCIDENT_THRESHOLD_FAILURES`，不在這裡重複設定
    一次。"""
    app = FastAPI(title="Option Chaser API", version=__version__)

    # 延遲建構：Postgres adapter 建構本身不再連線（T02／#186——schema
    # 就緒檢查移到第一次真正呼叫 `_connect()`），這裡的快取純粹是省下
    # 重建物件本身，不是為了避免連線副作用；但保留「延遲」仍然重要，
    # 因為 `storage` 這個依賴注入參數要到 `create_app()` 呼叫時才決定。
    cached: dict[str, Storage] = {}

    def _db() -> Storage:
        if storage is not None:
            return storage
        if "db" not in cached:
            cached["db"] = storage_from_env()
        return cached["db"]

    # SCALE-04（#255）：production 預設抓鏈路徑——Cboe 呼叫點包上
    # provider-global backoff，失敗（含 `RateLimitedError`）原樣退回
    # 既有 yfinance 備援鏈，與 `service.fetch_chain` 逐一對齊，只是
    # Cboe 那一步多了 backoff 檢查與記錄。用 `fetch is service.
    # fetch_chain` 識別呼叫端有沒有覆寫整條複合鏈——覆寫時（幾乎全部
    # 既有測試都這樣做，注入固定快照）直接沿用呼叫端給的 `fetch`，
    # backoff 包裝無從套用也不需要套用。
    def _vendor_attempt(fn: FetchChain, source: str, *, meter: bool = True) -> FetchChain:
        """SECURITY-P1-VENDOR-ATTEMPT-001：**每一次真正要送出的上游請求**
        的唯一關卡——自訂 provider、Cboe、Yahoo 直連、yfinance 備援各自包一層，一次
        logical 抓鏈裡的每個 attempt 都各自過一次：

        1. global vendor fuse（不分角色）；
        2. `_enforce_vendor_limits()`：owner／source／new-owner tier 的
           bucket 一次原子扣一次（全有或全無）；
        3. 兩者都放行才真的呼叫 `fn`——成功或失敗都已經算這一次。

        被擋時丟出 `_ATTEMPT_REFUSALS` 之一、`fn` 完全不會被呼叫；呼叫端
        的降級邏輯看到它必須原樣往外拋，不能當成 provider 失敗去試下一個
        來源。

        `meter`：S0（SCALE-08／#258）指標 #1／#2——記錄「真的打了一次」
        （`chain_fetch_count`，global fuse 的計數來源）與「這次是不是被
        429 擋下來」。包在 `chain_backoff.backoff_aware_fetch()` 裡面：
        backoff 短路（封鎖窗內、零上游呼叫）時這層根本不會被呼叫，所以
        不扣額度、也不計 fetch。只有 DI 整組覆寫抓鏈（`fetch=`，測試用）
        時才關掉，沿用那條路徑一直以來不計數的既有行為。"""
        def attempt(symbol: str) -> ChainSnapshot:
            if vendor_fuse.tripped(_db(), ny_today(),
                                   _effective_global_vendor_daily_budget):
                _record_metric("global_fuse_block_count", ny_today())
                raise vendor_fuse.GlobalVendorFuseTripped(
                    f"全站今日 vendor 呼叫預算已用完，暫停 {symbol} 的新抓鏈")
            _enforce_vendor_limits(symbol)
            if source != "yahoo":            # Yahoo 的請求在 YahooClient 逐筆計數
                job_runs.count_upstream(source)
            if not meter:
                return fn(symbol)
            try:
                snap = fn(symbol)
            except RateLimitedError:
                _record_metric("chain_429_count", ny_today(),
                               source=source, symbol=symbol)
                _record_metric("chain_fetch_count", ny_today(),
                               source=source, symbol=symbol)
                raise
            except Exception:
                _record_metric("chain_fetch_count", ny_today(),
                               source=source, symbol=symbol)
                raise
            _record_metric("chain_fetch_count", ny_today(),
                           source=source, symbol=symbol)
            return snap
        return attempt

    # V3.1-T6（#426）：精簡（兩段式）抓取的總開關——`None`＝讀環境變數
    # `OPTION_CHAIN_LEAN_FETCH`（預設開；`0`／`false`／`off` 關），顯式傳入優先。關掉就回到
    # 原本的完整抓取（rollback 手段）。
    _effective_lean_fetch = (
        lean_chain_fetch if lean_chain_fetch is not None
        else os.environ.get("OPTION_CHAIN_LEAN_FETCH", "1").strip().lower()
        not in ("0", "false", "off", "no"))

    # 劇本（舊選擇權頁）的「原始資料」分頁與 CSV 把當次快照整份交給使用者稽核（「免得你亂掰
    # 我卻查不到證據」，QA1-10／#37）。精簡抓取只留六點視窗的到期日，會改變那份輸出——票面
    # 要求「詳細頁輸出不變」，所以劇本路徑**預設仍完整抓取**；機會掃描／背景分析／補齊（不存
    # 原始快照）才精簡。要讓劇本路徑也精簡，設環境變數 `OPTION_CHAIN_LEAN_SCENARIOS=1`
    # （Owner 決定「原始資料」分頁改成只含分析用到的到期日之後）。
    _effective_lean_scenarios = (
        lean_scenario_fetch if lean_scenario_fetch is not None
        else os.environ.get("OPTION_CHAIN_LEAN_SCENARIOS", "0").strip().lower()
        in ("1", "true", "on", "yes"))

    def _scenario_months(months):
        return months if _effective_lean_scenarios else None

    def _anchors_for(target_months) -> tuple[date, ...] | None:
        """目標月份 → 六點規則用的日曆錨點（去重、由早到晚）；沒有可用的月份＝`None`（完整抓取）。"""
        if not _effective_lean_fetch or not target_months:
            return None
        anchors: set[date] = set()
        for key in target_months:
            try:
                anchors.add(calendar_anchor(TargetMonth.from_key(key)))
            except (ValueError, ParamError):
                return None            # 有任何月份讀不懂就不精簡，寧可多抓也不漏
        return tuple(sorted(anchors)) or None

    def _default_fetch(symbol: str,
                       anchors: tuple[date, ...] | None = None,
                       baseline_only: bool = False) -> ChainSnapshot:
        from option_chaser.data import cboe as cboe_module

        actual_cboe_fetch = _vendor_attempt(
            cboe_fetch if cboe_fetch is not None else cboe_module.fetch_chain,
            "cboe")
        try:
            # 外層是 429 封鎖窗、內層是「連續失敗冷卻」：兩者都在 `_vendor_attempt` 之前
            # 短路——跳過的來源不送上游請求、也不扣全站保護額度。
            return chain_backoff.backoff_aware_fetch(
                _db(), "cboe",
                lambda sym: chain_backoff.unavailability_aware_fetch(
                    _db(), "cboe", actual_cboe_fetch, sym,
                    threshold=cboe_skip_threshold, cooldown=cboe_skip_cooldown,
                    passthrough=_ATTEMPT_REFUSALS),
                symbol, default_backoff=chain_backoff_default)
        except _ATTEMPT_REFUSALS:
            raise
        except FetchError:
            pass
        # OPTION-CHASER-PRODUCTION-DELIVERY-001：Cboe 失敗（含被 Cloudflare
        # 擋下）→ Yahoo 直連（stdlib，production 一定有）→ yfinance（選用）。
        # 每一步都是各自一個 `_vendor_attempt()`；模組屬性延遲查找，測試
        # monkeypatch `yahoo_options.fetch_chain` 才吃得到。
        from option_chaser.data import yahoo_options, yf

        def yahoo_fetch(sym: str) -> ChainSnapshot:
            # 只有真的有錨點才多帶參數（沒有就是原本的呼叫形狀）。
            if anchors:
                # V3.1-T11（#432）：機會只要基準到期日——只多帶這個參數，劇本庫的呼叫形狀不變。
                if baseline_only:
                    return yahoo_options.fetch_chain(sym, anchors=anchors, baseline_only=True)
                return yahoo_options.fetch_chain(sym, anchors=anchors)
            return yahoo_options.fetch_chain(sym)

        try:
            # V3.1-T6（#426）：Yahoo 也有自己的 provider-global 429 封鎖窗——一次限流之後，
            # 後面每一檔都直接短路（上游 0 次），不會逐檔重試轟炸；`Retry-After` 到期才放行。
            return chain_backoff.backoff_aware_fetch(
                _db(), "yahoo", _vendor_attempt(yahoo_fetch, "yahoo"), symbol,
                default_backoff=chain_backoff_default)
        except _ATTEMPT_REFUSALS:
            raise
        except FetchError:
            # yfinance 是選用依賴，production 沒裝：沒裝就不會有任何
            # 上游請求，這個 attempt 整個跳過（不扣額度、不計 fetch），
            # 直接讓 Yahoo 的失敗往外走。
            if not yf.available():
                raise
        return _vendor_attempt(yf.fetch_chain, "yfinance")(symbol)

    _injected_fetch = _vendor_attempt(fetch, "injected", meter=False)

    def _effective_fetch(symbol: str, target_months=None, *,
                         baseline_only: bool = False) -> ChainSnapshot:
        """預設抓鏈路徑（`fetch` 沒被覆寫）會用 `target_months` 精簡抓取；DI 注入的 `fetch`
        只認 `(symbol)`，照舊整份由注入端決定。`baseline_only`（#432）：只抓基準到期日。"""
        if fetch is service.fetch_chain:
            return _default_fetch(symbol, _anchors_for(target_months), baseline_only)
        return _injected_fetch(symbol)

    # SCALE-07（#257）：`None`＝呼叫端沒有覆寫，惰性讀真實環境變數；
    # 顯式傳入（含空字串）時完全採用那個值，測試才有決定性。
    _effective_cron_secret = (cron_secret if cron_secret is not None
                              else os.environ.get("CRON_SECRET"))

    def _cron_authorized(request: Request) -> bool:
        """`Authorization: Bearer <CRON_SECRET>`。SECURITY（#345 B-1）：
        固定時間比較（`secrets.compare_digest`），不用 `!=`；先轉 bytes，
        header 裡的非 ASCII 字元不會讓比較本身丟例外。secret 沒設一律拒絕。"""
        if not _effective_cron_secret:
            return False
        provided = (request.headers.get("authorization") or "").encode("utf-8", "replace")
        expected = f"Bearer {_effective_cron_secret}".encode("utf-8")
        return secrets.compare_digest(provided, expected)

    # V3.4-A（#452）：背景掃描的喚醒轉接器。`None`＝依環境決定（Vercel 上用 Queue、其他地方沒有 Queue，掃描
    # 退回 V3.3 的前端驅動）；測試與本機驗證注入 `InMemoryWake`。
    _wake: scan_wake.WakeScheduler = (
        wake_scheduler if wake_scheduler is not None else scan_wake.default_scheduler(os.environ))

    # AUTH-02／AUTH-03（#309／#310）：三層角色模型的登入密碼，軸二
    # 唯一的驗證機制，取代 PB-09 的 `admin_secret`（已整組退役，見
    # `create_app()` docstring）。同一套「`None`＝呼叫時才讀環境
    # 變數」慣例。
    _effective_superuser_password = (
        superuser_password if superuser_password is not None
        else os.environ.get("SUPERUSER_PASSWORD"))
    _effective_superadmin_password = (
        superadmin_password if superadmin_password is not None
        else os.environ.get("SUPERADMIN_PASSWORD"))
    # PB-05（#297）：同一套「`None`＝讀環境變數或落回常數」慣例，但這裡
    # 讀的是數字而非密鑰——`_env_int()` 內建自己的落回邏輯。`<=0` 由
    # 額度檢查判讀為停用，不在這裡另外轉換。
    _effective_max_active_scenarios = (
        anonymous_max_active_scenarios if anonymous_max_active_scenarios is not None
        else _env_int("ANONYMOUS_MAX_ACTIVE_SCENARIOS",
                      ANONYMOUS_MAX_ACTIVE_SCENARIOS))
    # PB-06（#299）：同一套慣例，`<=0` 由 `vendor_fuse.tripped()` 判讀
    # 為停用。
    _effective_global_vendor_daily_budget = (
        global_vendor_daily_budget if global_vendor_daily_budget is not None
        else _env_int("GLOBAL_VENDOR_DAILY_BUDGET", GLOBAL_VENDOR_DAILY_BUDGET))
    # OS-04（#393）：同一套慣例；至少 1 檔（0 或負數沒有「停用搜尋」的意思）。
    _effective_opportunity_fetch_cap = max(1, (
        opportunity_fetch_cap if opportunity_fetch_cap is not None
        else _env_int("OPPORTUNITY_FETCH_CAP", opportunity_search.DEFAULT_FETCH_CAP)))
    # V3.1-T5（#422）：每日程式測得 CPU 預算（共同預算，所有刷新與補齊入口共用）。
    # `None`＝讀環境變數 DAILY_CPU_BUDGET_SECONDS 或落回 300；≤ 0＝只記錄、不擋。
    _effective_daily_cpu_budget = (
        daily_cpu_budget_seconds if daily_cpu_budget_seconds is not None
        else _env_float("DAILY_CPU_BUDGET_SECONDS", job_runs.DEFAULT_DAILY_CPU_BUDGET))
    _effective_consensus_rules = consensus_rules or consensus_cache.DEFAULT_RULES
    _effective_target_month_rule = (target_month_rule
                                    or consensus_cache.DEFAULT_TARGET_MONTH_RULE)
    if _effective_target_month_rule not in TARGET_MONTH_RULES:
        raise ValueError(f"未知的 target_month 規則：{_effective_target_month_rule!r}"
                         f"（可用 {TARGET_MONTH_RULES}）")
    _effective_consensus_refresh_symbol_cap = max(1, (
        consensus_refresh_symbol_cap if consensus_refresh_symbol_cap is not None
        else _env_int("CONSENSUS_REFRESH_SYMBOL_CAP",
                      consensus_cache.DEFAULT_REFRESH_SYMBOL_CAP)))
    _effective_consensus_refresh_policy = (consensus_refresh_policy
                                           or consensus_cache.RefreshPolicy.from_env())
    _consensus_refresh_sleep = consensus_refresh_sleep or time.sleep
    # PB-08（#300）：同一套注入／環境變數慣例，但**沒有**「`<=0` 停用」
    # 語意——Codex P1（PR #346）：這三個是清理的天數，0 或負數不是
    # 「關掉清理」，而是「立刻就可以刪」。照其他變數的 `<=0` 慣例設下去
    # 會觸發破壞性清理，所以非正數一律忽略、退回內建預設值（文件也明寫）。
    def _positive_days(value: int | None, env: str, default: int) -> int:
        days = value if value is not None else _env_int(env, default)
        return days if days > 0 else default

    _effective_retention_days = _positive_days(
        anonymous_retention_days, "ANONYMOUS_RETENTION_DAYS", ANONYMOUS_RETENTION_DAYS)
    _effective_empty_owner_retention_days = _positive_days(
        anonymous_empty_owner_retention_days, "ANONYMOUS_EMPTY_OWNER_RETENTION_DAYS",
        ANONYMOUS_EMPTY_OWNER_RETENTION_DAYS)
    _effective_grace_period_days = _positive_days(
        anonymous_grace_period_days, "ANONYMOUS_GRACE_PERIOD_DAYS",
        ANONYMOUS_GRACE_PERIOD_DAYS)
    # IRI-03：cookie 續簽門檻（天）。非正數照 `_positive_days` 慣例退回預設。
    _effective_cookie_renew_after_days = _positive_days(
        owner_cookie_renew_after_days, "OWNER_COOKIE_RENEW_AFTER_DAYS",
        OWNER_COOKIE_RENEW_AFTER_DAYS)
    # 批次上限 `<=0`＝這次不刪任何 owner（停用）；負數不能當 slice 用
    # （`eligible[:-1]` 會變成「刪到只剩最後一個」）。
    _effective_cleanup_batch_size = max(0, (
        anonymous_cleanup_batch_size if anonymous_cleanup_batch_size is not None
        else _env_int("ANONYMOUS_CLEANUP_BATCH_SIZE",
                      ANONYMOUS_CLEANUP_BATCH_SIZE)))
    # SECURITY-FIX-02：vendor 濫用防護的 Launch Safety Defaults（見
    # `abuse_control` 檔頭）——同一套「DI 顯式傳入優先、否則讀環境變數、
    # 再否則用常數」慣例，`<=0` 停用該視窗，不必改 code 就能調。
    _clock: Callable[[], float] = clock or time.time
    _job_gate = job_runs.Gate(
        lambda: _db(), budget=_effective_daily_cpu_budget, today=lambda: ny_today(),
        now=lambda: datetime.fromtimestamp(_clock(), timezone.utc))
    # 每個實際送出的 Yahoo HTTP 請求都計入「進行中那個動作」的 upstream_requests。
    from option_chaser.data import yahoo_analyst as _yahoo_http
    _yahoo_http.REQUEST_OBSERVER = lambda url: job_runs.count_upstream(
        job_runs.classify_yahoo_url(url))
    ac = abuse_control
    _effective_owner_quota = owner_vendor_quota or (
        _env_int("OWNER_VENDOR_QUOTA_PER_MINUTE", ac.OWNER_VENDOR_QUOTA_PER_MINUTE),
        _env_int("OWNER_VENDOR_QUOTA_PER_HOUR", ac.OWNER_VENDOR_QUOTA_PER_HOUR),
        _env_int("OWNER_VENDOR_QUOTA_PER_DAY", ac.OWNER_VENDOR_QUOTA_PER_DAY))
    _effective_source_burst = source_vendor_burst or (
        _env_int("SOURCE_VENDOR_BURST_PER_MINUTE", ac.SOURCE_VENDOR_BURST_PER_MINUTE),
        _env_int("SOURCE_VENDOR_BURST_PER_HOUR", ac.SOURCE_VENDOR_BURST_PER_HOUR))
    _effective_tier_share = (
        new_owner_tier_share if new_owner_tier_share is not None
        else _env_float("NEW_OWNER_TIER_SHARE", ac.NEW_OWNER_TIER_SHARE))
    _effective_tier_age = timedelta(hours=(
        new_owner_tier_age_hours if new_owner_tier_age_hours is not None
        else _env_int("NEW_OWNER_TIER_AGE_HOURS", ac.NEW_OWNER_TIER_AGE_HOURS)))
    _effective_login_limits = login_attempt_limits or (
        _env_int("LOGIN_ATTEMPTS_PER_MINUTE", ac.LOGIN_ATTEMPTS_PER_MINUTE),
        _env_int("LOGIN_ATTEMPTS_PER_HOUR", ac.LOGIN_ATTEMPTS_PER_HOUR))
    # 獨立 secret，不重用任何密碼／cron secret。沒設（或空字串、或只有
    # 空白——Codex P2（PR #346）：只有空白的 key 等於公開的 key，HMAC
    # 假名化形同虛設）＝source 層與登入限流**明確停用**（`/api/ops/metrics`
    # 會標示），不會退回寫死的 key。
    _raw_source_hmac_secret = (
        source_hmac_secret if source_hmac_secret is not None
        else os.environ.get("SOURCE_HMAC_SECRET"))
    _effective_source_hmac_secret = (
        _raw_source_hmac_secret
        if _raw_source_hmac_secret and _raw_source_hmac_secret.strip() else None)
    _source_limiter_state = "enabled"
    if _effective_source_hmac_secret is None:
        _source_limiter_state = "disabled_missing_secret"
    elif _effective_source_hmac_secret.strip() in {
            (v or "").strip() for v in (_effective_cron_secret,
                                        _effective_superuser_password,
                                        _effective_superadmin_password)} - {""}:
        # 跟密碼／cron secret 同一個值：同樣明確停用（fail closed），
        # 不拿登入密碼當 HMAC key。
        _effective_source_hmac_secret = None
        _source_limiter_state = "disabled_reused_secret"
    _effective_trusted_ip_header = (
        ac.default_trusted_ip_header() if trusted_ip_header is _AUTO
        else trusted_ip_header)
    if _source_limiter_state != "enabled" and os.environ.get("VERCEL"):
        _logger.warning("SOURCE_HMAC_SECRET 未設定或與其他密鑰相同：source "
                        "burst 與登入限流已停用（%s）", _source_limiter_state)
    # PB-11（#303）：SMTP 設定沿用 `_effective_cron_secret`／
    # `_effective_superadmin_password` 同一套「顯式傳入（含空字串）
    # 完全採用，`None` 才讀環境變數」慣例——`digest_smtp_port` 是唯一
    # 的數字欄位，
    # 讀到字串環境變數時轉型失敗即視為未設定（no-op，不讓打錯字的埠號
    # 讓寄信半途噴例外）。
    def _env_str(name: str) -> str | None:
        return os.environ.get(name)

    _effective_digest_smtp_host = (digest_smtp_host if digest_smtp_host is not None
                                   else _env_str("DIGEST_SMTP_HOST"))
    if digest_smtp_port is not None:
        _effective_digest_smtp_port: int | None = digest_smtp_port
    else:
        _raw_port = _env_str("DIGEST_SMTP_PORT")
        try:
            _effective_digest_smtp_port = int(_raw_port) if _raw_port else None
        except ValueError:
            _effective_digest_smtp_port = None
    _effective_digest_smtp_user = (digest_smtp_user if digest_smtp_user is not None
                                   else _env_str("DIGEST_SMTP_USER"))
    _effective_digest_smtp_password = (
        digest_smtp_password if digest_smtp_password is not None
        else _env_str("DIGEST_SMTP_PASSWORD"))
    _effective_digest_email_from = (
        digest_email_from if digest_email_from is not None
        else _env_str("DIGEST_EMAIL_FROM"))
    _effective_digest_email_to = (digest_email_to if digest_email_to is not None
                                  else _env_str("DIGEST_EMAIL_TO"))
    _effective_storage_alert_cap_bytes = (
        storage_alert_cap_bytes if storage_alert_cap_bytes is not None
        else _env_int("STORAGE_ALERT_CAP_BYTES", ops_alerts.DEFAULT_STORAGE_CAP_BYTES))
    _effective_cleanup_missed_days_threshold = (
        cleanup_missed_days_threshold if cleanup_missed_days_threshold is not None
        else _env_int("CLEANUP_MISSED_DAYS_THRESHOLD",
                      ops_alerts.CLEANUP_MISSED_DAYS_THRESHOLD))
    _effective_chain_error_rate_threshold = (
        chain_error_rate_threshold if chain_error_rate_threshold is not None
        else _env_float("CHAIN_ERROR_RATE_THRESHOLD",
                        ops_alerts.CHAIN_ERROR_RATE_THRESHOLD))

    def _touch_activity(owner: str) -> None:
        """PB-08（#300）：標記這是一次真人明確操作——只在下方明列的
        六類端點各自呼叫一次（建立／編輯／手動刷新／封存／還原／
        永久刪除）。**開站自動刷新刻意不呼叫這裡**（`refresh_
        scenario`／`refresh_run` 只在 `manual=True` 時才呼叫）——
        spec §7 逐字警告這是整張票最容易做錯的地方：若開站自動刷新
        也算 activity，任何被背景分頁或搜尋引擎打開過的 owner 都會
        永遠不過期，清理機制形同虛設。

        `identity_resolver` 被 DI 覆寫（非 production cookie 路徑）時
        `owner` 可能是測試用的固定字串（例如 `"solo"`）——`touch_
        owner_activity()` 對不存在的 owner_id 安靜地什麼都不做（既有
        設計，見該方法 docstring），這裡因此不需要額外判斷「這個
        owner 是否真的存在於 `owners` 表」。"""
        _db().touch_owner_activity(owner, now=now_utc_iso())

    def _record_metric(metric: str, today: date, *, source: str = "",
                       symbol: str = "", count: int = 1,
                       amount: float = 0.0) -> None:
        """S0（SCALE-08／#258）的唯一記錄入口——`enable_metrics=False`
        時整組觀測是 no-op（AC-4 的 rollback 開關），開啟時委派給
        `api_app.metrics.record()`（本身已經是 fail-open，這裡不用
        再包一層 try/except）。"""
        if enable_metrics:
            metrics.record(_db(), metric, today, source=source,
                           symbol=symbol, count=count, amount=amount)

    def _record_audit(action: str, *, target_owner_id: str | None,
                      detail: dict) -> None:
        """PB-10（#301）的唯一寫入入口——每個高風險 Super Admin 操作
        （刪除 owner、批次刪除、變更 protected 旗標）各呼叫一次，紀錄
        「誰（固定 `"superadmin"`——AUTH-03／#310 起這些端點的授權
        門檻是 `minimum=SUPERADMIN`，只有這一層碰得到，見
        `SuperUserAuditEvent` docstring）／對誰／做了什麼／何時」。
        `detail` 只放安全欄位（列數、布林值）——呼叫端負責絕不把
        `ProviderCredential.token` 這類欄位塞進來，這裡不做內容檢查
        （信任呼叫端，這個函式本身只有本檔案内極少數幾個呼叫點）。"""
        _db().append_audit_event(SuperUserAuditEvent(
            event_id=str(uuid.uuid4()), ts=now_utc_iso(), actor="superadmin",
            action=action, target_owner_id=target_owner_id, detail=detail))

    # 合併 correlation id（DG-02／#145）與 storage 連線 scope
    # （PERF-01／#177，T02／#186 修形）成單一層 middleware——原本兩層
    # 各自的 `call_next()` 轉送對大 payload（`/iv-history` 十萬字元級）
    # 是多餘的額外一趟。PB-02（#294）在同一層加上 cookie-based owner
    # 解析／建立（spec §4／§22 AC1／AC15），理由同上：不新增第二個
    # middleware。
    #
    # `_db()` 本身現在是零連線的物件建構（見上），呼叫它拿
    # `request_scope` 不再是「進 scope 前先偷跑一條連線」——`memory.py`
    # 確實實作了這個方法（`request_scope`，純 no-op contextmanager，
    # 只是為了讓記憶體假體走跟 production 同一條控制流，見該方法
    # docstring），`getattr` 因此在兩個後端都拿得到；保留 `getattr`
    # 純粹是防禦性寫法（未來若有第三個 `Storage` 實作忘記補這個方法，
    # 這裡仍能優雅退回逐次開連線，而不是整個 app 起不來）。`_db()`
    # 本身可能丟出例外（例如環境變數沒設好）——這裡也要容忍，不然會連
    # `/api/health` 這種本來就設計成容忍連不上的端點都被這層擋在前面。
    #
    # `request_scope()` 現在是**惰性**的（進入不主動開連線，第一次
    # 真正用到 storage 才開）——完全不碰 storage 的 request（例如某些
    # 純驗證錯誤）因此不再付任何連線握手。
    _uses_cookie_identity = identity_resolver is cookie_identity_resolver

    def _well_formed(token: str | None) -> str | None:
        return token if token is not None and _OWNER_TOKEN_RE.match(token) else None

    def _revoked_credential(reason: str, keep: str | None,
                            cookie_token: str | None, stored_token: str | None) -> dict:
        """TOKEN-REPLAY-FIX-001：帶來的憑證有墓碑（`unknown`）時這個請求的憑證
        狀態——不綁任何 owner、寫入會被 409 拒絕；回應把兩腿換成 `keep`（另一腿
        還沒作廢、未綁定的候選）或一顆全新隨機 token，與作廢的 token 無任何可
        推導關係。哪一腿已經是這顆就不必再寫。"""
        token = keep or secrets.token_urlsafe(32)
        return {"token": token, "bound": False, "state": "unknown", "reason": reason,
                "issue": token != cookie_token, "echo": token != stored_token}

    def _cookie_due_for_renewal(cookie_issued_at: str | None) -> bool:
        """IRI-03：這顆 cookie 距上次簽發是否已滿門檻天數。還沒簽過（`None`，
        舊滑動窗 cookie）由既有的升級路徑處理；時間戳讀不懂時保守回 False
        ——寧可這次不續簽，也不要每個請求都重簽。"""
        if cookie_issued_at is None:
            return False
        try:
            issued = datetime.fromisoformat(cookie_issued_at)
        except ValueError:
            return False
        if issued.tzinfo is None:
            issued = issued.replace(tzinfo=timezone.utc)
        return (datetime.now(timezone.utc) - issued
                >= timedelta(days=_effective_cookie_renew_after_days))

    def _resolve_owner_for_request(request: Request) -> tuple[
            str | None, str | Callable[[], str], dict | None, Callable[[], str] | None]:
        """PB-02（#294）spec §4 的**唯一身分判斷點**——UNIFIED-IDENTITY-001
        起同時回答「這個請求是哪個 user、是什麼權限」，回傳
        `(owner_id, role, credential, materializer)`。

        憑證來源有兩份、是同一顆 token：HttpOnly cookie，以及前端本機儲存
        放在 `X-OC-Credential` header 的那份。依序用 cookie、再用 header
        去查（`resolve_credential()`，一次 JOIN 拿到 user 與權限）：

        - 查到：回真正的 owner_id 與它的權限，更新 `last_seen_at`（清理
          錨點）。`credential["issue"]`：這次查到的不是 cookie 那份（cookie
          不在或對不上），或是 IDENTITY-FIX-002 之前的滑動窗 cookie → 回應
          補發固定期限 cookie。`credential["echo"]`：前端那份不在或不一樣
          → 回應的 `X-OC-Credential` 把正確的 token 交給前端存。兩份因此
          每次回應都會收斂成同一顆；任何一份還在，身分就不會掉。
        - 都查不到：**不建立任何 user**（SECURITY-FIX-01 deferred
          creation）——回每個請求各自隨機的佔位 owner_id（讀取天然查不到
          任何東西），加上 materializer：只有 `_persistent_owner()`（建立
          劇本、存設定／credential、輸入 SU／SA 密碼）才會用它把憑證原子地
          綁到新 user（`claim_browser_token()`，靠 token PK 保證並發下只會
          得到一個 user）。綁的優先順序是前端那份（它活在本機儲存，所有
          分頁共用）、再來是 cookie、都沒有才隨機產生。

        只在**沒有被 DI 覆寫**（`_uses_cookie_identity`）時才碰憑證；顯式
        注入別的 `identity_resolver` 時（測試），權限就是被注入那個 owner
        記錄上的權限（第一次需要時才查）。
        """
        if _is_owner_exempt_route(request.url.path):
            return None, "normal", None, None
        if not _uses_cookie_identity:
            injected = identity_resolver()

            def role_of_injected_owner() -> str:
                rec = _db().get_owner(injected)
                return rec.role if rec else "normal"
            return None, role_of_injected_owner, None, None

        cookie_token = _well_formed(request.cookies.get(_OWNER_COOKIE_NAME))
        stored_token = _well_formed(request.headers.get(_CREDENTIAL_HEADER))
        for token in dict.fromkeys(t for t in (cookie_token, stored_token) if t):
            resolved = _db().resolve_credential(token)
            if resolved is None:
                continue
            _db().touch_browser_identity(token, now=now_utc_iso())
            renew = (token == cookie_token
                     and _cookie_due_for_renewal(resolved.cookie_issued_at))
            credential = {
                "token": token, "bound": True, "state": "bound", "reason": None,
                "issue": (token != cookie_token or resolved.cookie_issued_at is None
                          or renew),
                "echo": token != stored_token,
                # IRI-03：這次 Set-Cookie 是「同顆續簽」而不是補發／升級（指標用）。
                "renewed": renew,
                # IRI-05：哪一腿補回了哪一腿（指標用）。cookie 不在或不是解析到
                # 的那顆＝cookie 腿從本機那份補回；本機那份**有帶但不一樣**＝從
                # cookie 補回（正式站的前端一定帶 header——本機儲存被清掉時帶的
                # 是一顆新產生的 token，所以「不一樣」才是遺失訊號；完全沒帶
                # header 的是非前端呼叫端，不算）。
                "heal_metric": (
                    "identity_heal_cookie_from_local" if token != cookie_token
                    else "identity_heal_local_from_cookie"
                    if stored_token is not None and token != stored_token
                    else None)}
            return resolved.owner_id, resolved.role, credential, None

        # IRI-04／TOKEN-REPLAY-FIX-001：兩份都查不到。先問墓碑
        # （`lookup_identity_tombstone()`）：帶來的 token 是不是我們自己作廢過的
        # （retention 清理、自刪、併入主帳號、登出……）——是，這個瀏覽器**以前有過
        # 身分**（`unknown`）。**撤銷就是死**：這個請求不綁任何 owner（寫入會被
        # `materialize()` 以 409 拒絕）、不從舊 token 推導任何東西；回應只交回一顆
        # 全新、**隨機**、還沒綁定的憑證（跟首訪拿到的一樣什麼都開不了），兩腿一起
        # 換掉，下一個請求就是乾淨的首訪。多分頁同時拿著同一顆作廢 token 的收斂
        # 不靠伺服器（那會讓 A 永遠能換到 B＝重放），靠前端：回應沒有
        # `X-OC-Owner-Bound` → 分頁快取重置 → 重試的首寫進 Web Locks 排隊，後到的
        # 看見先到那顆已綁定的 cookie。不是（`none`）：首訪，前端自己產生還沒綁定的
        # token，照舊以它為候選——所有分頁共用同一顆、靠 token PK 保證只建一個
        # owner。墓碑之外被刪掉的 token（例如資料庫回復到更早時點）分不出來，當
        # `none` 處理，是已知的能力邊界。
        # `dict.fromkeys(...)`＝保序去重（cookie 與 header 常是同一顆）。
        presented = list(dict.fromkeys(t for t in (cookie_token, stored_token) if t))
        tombstoned = {t: _db().lookup_identity_tombstone(t) for t in presented}
        revoked = [t for t in presented if tombstoned[t] is not None]
        if revoked:
            # 兩腿裡若還有一顆**沒有**墓碑的候選（另一個分頁已經換發、鏡像過來
            # 的那顆），就沿用它、不再鑄新的——少一次隨機換發就少一次「遲到的
            # 回應把別人剛綁好的憑證蓋掉」的機會；完全沒有才隨機換發。
            survivors = [t for t in presented if tombstoned[t] is None]
            credential = _revoked_credential(
                tombstoned[revoked[0]], survivors[0] if survivors else None,
                cookie_token, stored_token)
        else:
            candidate = stored_token or cookie_token or secrets.token_urlsafe(32)
            credential = {"token": candidate, "bound": False, "state": "none",
                          "reason": None, "issue": False, "echo": False}

        def refuse_revoked() -> HTTPException:
            _record_metric("identity_unknown_write_refused", ny_today(),
                           source=credential["reason"] or "")
            return HTTPException(
                status_code=409,
                detail="這個瀏覽器先前的身分已失效；已換發新的憑證，請重試這個操作")

        def materialize() -> str:
            if credential["state"] == "unknown":
                # 已作廢的憑證不得綁任何 owner，也不得在這個請求裡「順便」用剛
                # 換發的那顆綁——那會讓兩個同時拿著作廢 token 的分頁各建一個
                # owner。拒絕，讓前端帶著新憑證重送（走 Web Locks 排隊）。
                raise refuse_revoked()
            now = now_utc_iso()
            candidate = credential["token"]
            try:
                bound, created = _db().claim_browser_token(
                    candidate, Owner(owner_id=secrets.token_urlsafe(32), created_at=now),
                    now=now)
            except RevokedCredential:
                # 解析與綁定之間剛好被作廢（極窄競態）：同樣視為 unknown。
                credential.update(_revoked_credential(
                    _db().lookup_identity_tombstone(candidate) or "deleted", None,
                    cookie_token, stored_token))
                raise refuse_revoked()
            if created:
                _record_metric("new_owner_count", ny_today())
            else:
                # 並發請求剛好先綁了這顆：沿用那個 user 與這顆憑證的權限。
                resolved = _db().resolve_credential(candidate)
                set_resolved_role(resolved.role if resolved else "normal")
            set_resolved_owner(bound)
            credential.update(bound=True, state="bound", issue=True,
                              echo=candidate != stored_token)
            return bound

        return pending_owner_placeholder(), "normal", credential, materialize

    def _persistent_owner() -> str:
        """要持久化 owner-scoped 資料（或寫入權限）的端點用這個取 owner，
        不是 `identity_resolver()`——這是 user 唯一的建立入口（見
        `identity.materialize_owner()`）。DI 覆寫身份時照舊用注入值。"""
        return materialize_owner() if _uses_cookie_identity else identity_resolver()

    def _is_main_account(owner_id: str | None) -> bool:
        """IRI-06：「這是不是全部裝置共用的主帳號」的**唯一**判斷點——cron
        清理、SA 單筆／批次刪除、自助刪除（`/api/me`）、重設權限都問這裡。"""
        main = _db().get_main_account()
        return main is not None and owner_id == main

    def _identity_state() -> tuple[str, str | None]:
        """IRI-04：這次請求的身分狀態（`bound`／`none`／`unknown`，見
        `_IDENTITY_STATE_HEADER`）與 `unknown` 時的墓碑原因。DI 覆寫身份時沒有
        憑證可言，注入的 owner 就是真的身分：`bound`。"""
        credential = _current_credential.get()
        if credential is None:
            return "bound", None
        return credential["state"], (credential["reason"]
                                     if credential["state"] == "unknown" else None)

    async def _call_within_owner_scope(request: Request, call_next) -> Response:
        request_token = _current_request.set(request)
        try:
            return await _call_within_owner_scope_inner(request, call_next)
        finally:
            _current_request.reset(request_token)

    async def _call_within_owner_scope_inner(request: Request, call_next) -> Response:
        owner_id, role, credential, materializer = _resolve_owner_for_request(request)
        effective_owner = owner_id if _uses_cookie_identity else identity_resolver()
        # 佔位 owner 不寫進診斷紀錄的 owner 欄位：它不屬於任何人，也不該
        # 被任何人的 `/api/diagnostics` 讀到。
        diag_owner = None if is_pending_owner(effective_owner) else effective_owner
        credential_token = _current_credential.set(credential)
        try:
            with diagnostics.owner_scope(diag_owner), \
                 resolved_owner_scope(owner_id, materializer, role):
                response = await call_next(request)
        finally:
            _current_credential.reset(credential_token)
        if credential is not None:
            if credential["issue"]:
                # `SameSite=Lax`：同源 SPA，沒有跨站表單提交或第三方 iframe
                # 內嵌的需求。`__Host-` 前綴要求 `Secure`＋`Path=/`＋不得設
                # `Domain`——production（Vercel）恆為 HTTPS；本地純 HTTP 的
                # 限制見 `docs/pb02-cookie-testing-notes.md`。
                response.set_cookie(
                    _OWNER_COOKIE_NAME, credential["token"],
                    max_age=_OWNER_COOKIE_MAX_AGE_SECONDS,
                    httponly=True, secure=True, samesite="lax", path="/")
                try:
                    _db().mark_owner_cookie_issued(credential["token"], now=now_utc_iso())
                except Exception:  # noqa: BLE001 — 記不成只代表下次請求再簽一次同一顆 cookie，不能讓已經成功的寫入回成 500
                    pass
            if credential["echo"]:
                response.headers[_CREDENTIAL_RESPONSE_HEADER] = credential["token"]
            if credential["bound"]:
                response.headers["X-OC-Owner-Bound"] = "1"
            response.headers[_IDENTITY_STATE_HEADER] = credential["state"]
            if credential["state"] == "unknown" and credential["reason"]:
                response.headers[_IDENTITY_REASON_HEADER] = credential["reason"]
            # IRI-05：身分健康指標（fail-open，`enable_metrics=False` 時全 no-op）。
            if credential["state"] == "unknown":
                _record_metric("identity_unknown_token", ny_today(),
                               source=credential["reason"])
            if credential.get("heal_metric"):
                _record_metric(credential["heal_metric"], ny_today())
            if credential.get("renewed"):
                _record_metric("identity_renew_cookie", ny_today())
            # 內容依 user 而異，而且可能帶著憑證（Set-Cookie／X-OC-Credential）：
            # 任何共享快取都不得存（Vercel 預設的 `public` 不適用這裡）。
            response.headers["Cache-Control"] = "private, no-store"
        if superuser.LEGACY_ROLE_COOKIE_NAME in request.cookies:
            # 退役的 AUTH-02 role cookie：權限已改掛在 user 記錄上，順手清掉。
            response.delete_cookie(superuser.LEGACY_ROLE_COOKIE_NAME, path="/",
                                   httponly=True, secure=True, samesite="lax")
        return response

    @app.middleware("http")
    async def _request_scope_middleware(request: Request, call_next):
        if _vercel_set_headers is not None and _wake.enabled:
            _vercel_set_headers(dict(request.headers))      # 讓 Queue SDK 找得到這個請求的 OIDC token
        with diagnostics.correlation_scope() as cid:
            try:
                # ARCH-REVIEW-001（#343）：`request_scope` 現在是 `Storage`
                # 契約的一部分（兩個後端本來就都實作了），不再 `getattr`
                # 去猜它在不在。外層的 try 保留——它防的是**另一件事**：
                # `_db()` 本身是惰性的，設定壞掉時這一行就會炸，那時整段
                # scope 跳過、交給下游端點自己的錯誤處理，是既有行為。
                scope = _db().request_scope
            except Exception:  # noqa: BLE001 — 拿不到 storage 就整個跳過，交給下游端點自己的錯誤處理
                scope = None
            if scope is None:
                response = await _call_within_owner_scope(request, call_next)
            else:
                with scope():
                    response = await _call_within_owner_scope(request, call_next)
            response.headers["X-Correlation-Id"] = cid
        return response

    # 同一個道理：包快取的動作本身不必每次分析重做一次，惰性建一次、
    # 快取物件重用即可（`cached_loader()` 回傳的閉包內部沒有狀態，
    # 重不重建都不影響行為，這裡只是省一次函式呼叫）。
    cached_rate: dict[str, RateCurveLoader] = {}

    def _metered_rate_loader(today: date) -> tuple:
        """S0（SCALE-08／#258）指標 #4——包在 `rate_loader` 本身（不是
        `cached_loader()` 外面），只在 `cached_loader()` 內部真的判定
        「這是 cache miss，得問一次底層來源」時才會被呼叫到，因此
        天然只計真正的冷抓取，不含快取命中。"""
        _record_metric("cold_miss_count", ny_today(), source="treasury")
        return rate_loader(today)

    def _rate_curve_loader() -> RateCurveLoader:
        if "loader" not in cached_rate:
            cached_rate["loader"] = cached_loader(_db(), _metered_rate_loader)
        return cached_rate["loader"]

    cached_dividend: dict[str, DividendLoader] = {}

    def _metered_dividend_loader(symbol: str, today: date) -> tuple:
        """同上，per-symbol（S0 允許的維度）。"""
        _record_metric("cold_miss_count", ny_today(),
                       source="dividend", symbol=symbol)
        return dividend_loader(symbol, today)

    def _dividend_loader() -> DividendLoader:
        if "loader" not in cached_dividend:
            cached_dividend["loader"] = cached_dividend_loader(
                _db(), _metered_dividend_loader)
        return cached_dividend["loader"]

    # PERF-03（#179）：同一個惰性建一次、重用閉包的模式，鍵是年份而非
    # 固定一筆／symbol，見 `treasury_cache.cached_rate_curve_rows`。
    cached_treasury_rows: dict[str, Callable] = {}

    def _cached_rate_curve_rows() -> Callable[[date, date, date], tuple]:
        if "fn" not in cached_treasury_rows:
            cached_treasury_rows["fn"] = cached_rate_curve_rows(_db(), rate_curve_rows)
        return cached_treasury_rows["fn"]

    def _source_limiter_status() -> str:
        return _source_limiter_state

    def _request_source_key(request: Request | None) -> str | None:
        """這次 request 的 source key（HMAC，不是 IP）；secret 沒設、
        拿不到可信 IP 時回 `None`＝這一層不擋。"""
        if request is None or _effective_source_hmac_secret is None:
            return None
        peer = request.client.host if request.client else None
        ip = ac.client_ip(request.headers, peer, _effective_trusted_ip_header)
        if ip is None:
            return None
        return ac.source_key(ip, _effective_source_hmac_secret, _clock())

    def _buckets(scope: str, key: str, now: float,
                 *pairs: tuple[int, int]) -> list[RateLimitBucket]:
        """`(視窗秒數, 上限)` → 對齊好起點的 bucket；上限 `<=0` 的視窗停用。"""
        return [RateLimitBucket(scope, key, seconds, ac.window_start(now, seconds), limit)
                for seconds, limit in pairs if limit > 0]

    def _is_new_owner(owner_id: str, now: float) -> bool:
        # 還沒綁定的佔位 owner（正常流程不會走到抓鏈，見
        # `_persistent_owner()`）保守視為新 owner：寧可多算進 tier。
        if is_pending_owner(owner_id):
            return True
        rec = _db().get_owner(owner_id)
        if rec is None or rec.protected:
            return False
        try:
            created = datetime.fromisoformat(rec.created_at)
        except ValueError:
            return False
        return datetime.fromtimestamp(now, timezone.utc) - created < _effective_tier_age

    def _enforce_vendor_limits(symbol: str) -> None:
        """SECURITY-FIX-02：global fuse 之後、真的打上游之前的三層檢查
        （見 `abuse_control` 檔頭）。只從 `_vendor_attempt()` 呼叫——每個
        真正要送出的上游 attempt 各一次（自訂失敗退回 Cboe、Cboe 失敗
        退回 yfinance，就是二到三次）；頁面、詳細頁、usage-summary 等
        讀取完全不消耗任何額度。

        三層的 bucket 一次交給 `rate_limit_consume()`（全有或全無）：
        被任何一層擋下的那次不打上游，**也不扣任何一層的額度**——額度
        只算真的放行的上游抓取。

        Super User／Super Admin 豁免 owner 層（per-owner quota、new-owner
        tier），source burst 與 global fuse（已在呼叫端先擋）照樣適用。

        背景系統工作（V3-03／#412 選擇權背景分析，`_system_job`）不是任何人的
        請求：沒有 owner、來源是排程呼叫端，三層都不適用；只受 global fuse
        （呼叫端先擋）與每日 CPU 預算（`job_runs`）約束，沒有固定的分析檔數上限。
        被擋時丟出 `FetchError` 子類，交給既有 `_classify_fetch_failure()`
        分類。"""
        if _system_job.get():
            return
        request = _current_request.get()
        role = superuser.current_role()
        now = _clock()
        owner = identity_resolver()
        layers: list[str] = []
        buckets: list[RateLimitBucket] = []

        def add(layer: str, layer_buckets: list[RateLimitBucket]) -> None:
            layers.extend([layer] * len(layer_buckets))
            buckets.extend(layer_buckets)

        if role < superuser.Role.SUPERUSER:
            per_min, per_hour, per_day = _effective_owner_quota
            add("owner", _buckets(OWNER_RATE_LIMIT_SCOPE, owner, now,
                                  (ac.MINUTE, per_min), (ac.HOUR, per_hour),
                                  (ac.DAY, per_day)))
        source = _request_source_key(request)
        if source is not None:
            src_min, src_hour = _effective_source_burst
            add("source", _buckets("source_vendor", source, now,
                                   (ac.MINUTE, src_min), (ac.HOUR, src_hour)))
        pool = ac.new_owner_tier_pool(_effective_global_vendor_daily_budget,
                                      _effective_tier_share)
        if role < superuser.Role.SUPERUSER and pool > 0 and _is_new_owner(owner, now):
            day, day_start = ac.ny_day_bounds(now)
            add("tier", [RateLimitBucket("new_owner_tier", day, ac.DAY, day_start, pool)])
        blocked = _db().rate_limit_consume(buckets) if buckets else None
        if blocked is None:
            return
        layer = layers[blocked]
        if layer == "owner":
            _record_metric("owner_quota_block_count", ny_today())
            raise ac.UsageLimited(f"{symbol}：這個瀏覽器短時間內查詢太多次")
        if layer == "source":
            _record_metric("source_burst_block_count", ny_today())
            raise ac.UsageLimited(f"{symbol}：這個網路來源短時間內查詢太多次")
        _record_metric("new_owner_tier_block_count", ny_today())
        raise ac.NewOwnerTierExhausted(
            f"新使用者今日共用的查詢預算已用完，暫停 {symbol} 的新抓鏈")

    def _fetch_chain(symbol: str, target_months=None, *,
                     baseline_only: bool = False) -> ChainSnapshot:
        """依設定挑抓鏈路徑（Settings／#125）。

        `target_months`（V3.1-T6／#426）：這次要分析的目標月份（一或多個，同一檔多個劇本時給聯集）；
        預設路徑據此只抓六點規則會用到的到期日。自訂 provider 路徑不受影響。

        Market Data 選「自訂」且該 Provider 有 credential 時先走自訂；
        **失敗就退回預設來源**（`_effective_fetch`，即既有的 Cboe →
        Yahoo 直連 → yfinance 降級鏈，SCALE-04／#255 起 Cboe 那一步多了
        provider-global backoff），而且把失敗如實記成一次驗證失敗——
        設定頁的三態
        因此會自己變成「驗證失敗」並說出原因，不需要另一套「上次
        fallback 過」的機制，也不會出現靜默退回。

        自訂成功時同樣記一次成功：那是比任何測試連線都真實的證據。

        PB-06（#299）：**這是全站唯一會真正打上游的入口**——不論走
        自訂還是預設路徑，都得先經過這裡。SECURITY-P1-VENDOR-ATTEMPT-001：
        Global Vendor Fuse 與 abuse-control 額度不再只在這裡最上方檢查
        一次，而是在**每一個真正的上游 attempt** 前各檢查一次（自訂
        provider、Cboe、Yahoo 直連、yfinance 備援各自包一層 `_vendor_attempt()`）：
        一次 logical 抓鏈最多會送出四個上游請求，每一個都算。Super User
        使用產品本身（即使切了自訂 provider）同樣受 fuse 約束，不豁免
        （spec §8 v3）。
        """
        _guard_quote_cooldown(symbol, baseline_only)   # 報價不足的冷卻內：0 次上游
        db = _db()
        owner = identity_resolver()
        stored = db.get_settings(owner=owner)
        md = stored.market_data if stored else None
        if md is None or md.mode != providers.MODE_CUSTOM or not md.provider:
            return _effective_fetch(symbol, target_months, baseline_only=baseline_only)

        cred = db.get_credential(md.provider, owner=owner)
        if cred is None:
            # 選了自訂卻沒有 token：不是錯誤，是還沒設定完——照常分析，
            # 設定頁那邊會顯示「尚未設定 token，改用預設來源」。
            return _effective_fetch(symbol, target_months, baseline_only=baseline_only)

        try:
            snap = _vendor_attempt(
                lambda sym: custom_fetch(md.provider, sym, cred.token),
                md.provider)(symbol)
        except _ATTEMPT_REFUSALS:
            # 我們自己擋下的，不是 provider 失敗：不記驗證結果、不退回
            # 預設來源（那只會是另一個同樣會被擋的 attempt）。
            raise
        except FetchError as e:
            db.save_verification(ProviderVerification(
                provider=md.provider, ok=False, reason=str(e),
                checked_at=now_utc_iso(), owner_id=owner))
            return _effective_fetch(symbol, target_months, baseline_only=baseline_only)
        db.save_verification(ProviderVerification(
            provider=md.provider, ok=True, reason=None,
            checked_at=now_utc_iso(), owner_id=owner))
        return snap

    def _enabled_families() -> tuple[str, ...]:
        """目前全域策略政策允許的 family（V3.1-T1／#421）——所有產品入口的唯一
        取值點。沒有資料列時是預設值（單腿＋垂直價差）。"""
        entry = _db().get_system_setting(strategy_policy.SETTING_KEY)
        return strategy_policy.effective(entry["value"] if entry else None)

    def _opp_effective(stored) -> dict:
        return opportunity_settings.effective(stored, _enabled_families())

    def _policy_refuse(families, enabled) -> None:
        refused = [f for f in normalize_families(tuple(families)) if f not in enabled]
        if refused:
            raise HTTPException(
                status_code=422,
                detail=f"這些策略類型目前未啟用：{'、'.join(refused)}")

    def _require(scenario_id: str) -> Scenario:
        """SCALE-11（#262，Ownership A-1 Enforce）：這是幾乎全部
        scenario-derived 端點共用的唯一 chokepoint——存在但屬於別的
        owner 的劇本與根本不存在的劇本回應一致（皆 404），使呼叫端
        無法從回應差異分辨兩者。凡是經過這裡授權過的 `Scenario`，
        往後對同一個 scenario_id 的其餘查詢即使沒有再次帶 owner 過濾
        也已在授權邊界內——但 Storage 層仍逐一要求 `owner` 參數，
        提供第二層防禦（AC-2 的「不得新增任何不經 owner scope 的
        scenario lookup shortcut」）。"""
        sc = _db().get_scenario(scenario_id, owner=identity_resolver())
        if sc is None:
            raise HTTPException(status_code=404, detail=f"劇本不存在：{scenario_id}")
        return sc

    def _analyze(*, scenario_id: str, symbol: str, target_price: float,
                 target_month: str, strategies: tuple[str, ...],
                 best_price: float | None = None,
                 worst_price: float | None = None,
                 snap: ChainSnapshot | None = None,
                 apply_policy: bool = True,
                 expiry_scope: str = service.EXPIRY_SCOPE_WINDOW) -> tuple[dict, dict]:
        """跑一次分析，回傳 (view dict, 原始快照 dict)。

        只吃分析真正需要的欄位——不要求一個完整的 `Scenario`，一次性
        分析端點才不必為了呼叫它而捏造一個沒有建立時間的假劇本。
        原始快照一併回傳：view dict 裡沒有逐筆合約報價，而 V8 的
        「原始資料」要的正是那個。

        `snap`（T06／#190）：Refresh Run 批次端點在呼叫這裡之前，已經
        依 symbol 分組抓過一次（ADR-0001，Run 內記憶體去重），這裡就不
        重複抓。單一劇本刷新端點不傳這個參數，走下面的直接抓取——
        chain 快取已隨 ADR-0001 整組移除，重複抓取的去重範圍現在只在
        單一 Refresh Run 內，不再跨 invocation。

        REPAIR-08（#245）：`analysis_deadline_seconds` 的計時點必須在
        抓鏈**之前**就啟動（`/code-review` Spec 軸抓到的真發現）——
        票面點名的異常輸入情境就包含「vendor 回應異常慢」，deadline
        若只在抓鏈之後才起算，抓鏈本身耗時異常時完全不受保護、也讓
        `service.run()` 與這裡宣稱的「同一種寫法」名不符實。`deadline`
        在函式最上方算好絕對時間點，`snap is not None`（Refresh Run
        批次路徑，抓鏈發生在呼叫這裡之前）時同樣適用——差別只是抓鏈
        那段已經花掉的時間發生在呼叫端，這裡起算的時間點本來就已經
        比那更早，涵蓋範圍不會漏掉。"""
        if apply_policy:
            # V3.1-T1（#421）：產品分析入口的最後一道防線——被停用 family 的
            # subtype 在這裡一律濾掉，抓鏈與引擎都不會為它們做任何事。
            strategies = strategy_policy.filter_subtypes(strategies, _enabled_families())
            if not strategies:
                raise _fail("strategies_disabled", 409,
                            "這個分析要求的策略類型目前未啟用，不會計算")
        deadline = (time.monotonic() + analysis_deadline_seconds
                   if analysis_deadline_seconds is not None else None)
        # base_params.strategy 只是引擎逐策略覆寫前的起點（`_analyze` 會
        # 對 `strategies` 每一項各自替換），取第一項即可——與既有
        # `workspace._request_for` 同樣的做法。
        params = AnalysisParams(target_price=target_price,
                                target_month=target_month,
                                strategy=strategies[0],
                                best_price=best_price, worst_price=worst_price)
        req = service.AnalysisRequest(symbol=symbol, base_params=params,
                                      strategies=tuple(strategies), expiry_scope=expiry_scope)
        baseline_only = expiry_scope == service.EXPIRY_SCOPE_BASELINE
        # 兩段各自 try：抓鏈與分析是兩個不同的失敗環節（V4／#52），
        # 包在同一個 try 裡就只能事後靠例外型別猜是哪一段出的事。
        if snap is None:
            try:
                snap = (_fetch_chain(symbol, (target_month,), baseline_only=True) if baseline_only
                        else _fetch_chain(symbol, _scenario_months((target_month,))))
            except FetchError as e:
                # 上游報價來源不可用（Cboe 與 yfinance 皆失敗）＝下游依賴
                # 問題。只認 FetchError：把這裡寫成 `except Exception` 的話，
                # 我們自己程式裡的 bug 會被貼上「抓不到報價、可稍後重試」的
                # 標籤，正好是這張票要消滅的那種誤導。其他例外照樣往上走成
                # 500——「不知道是哪一段」時說不知道，好過說一個錯的分層。
                raise _classify_fetch_failure(_db(), e, symbol) from e
        # V3.1-T2（#423）：報價有效性——選中到期日的買價大多是 0（休市、盤前、上游暫時沒有報價）
        # 時不跑引擎：那只會把「沒有報價」寫成「沒有策略」。這一輪的請求已經發生（計入上游
        # 請求），所以記冷卻、拒絕寫入結果，呼叫端保留上一份結果。
        try:
            assessment = quote_quality.assess(snap, target_month,
                                              min_ratio=_effective_quote_min_ratio,
                                              baseline_only=baseline_only)
        except (ParamError, ValueError):
            assessment = None                    # 月份無效等由引擎自己的驗證回報
        if assessment is not None:
            if not assessment.sufficient:
                next_retry = _quote_record_insufficient(symbol, assessment, baseline_only)
                raise _fail("quote_insufficient", 409,
                            quote_quality.insufficient_message(symbol, assessment),
                            next_retry_at=next_retry, quote=assessment.to_json())
            _quote_clear(symbol, baseline_only)
        try:
            result = service.run_with_snapshot(
                req, snap, rate_curve_loader=_rate_curve_loader(),
                dividend_loader=_dividend_loader(),
                # `run_with_snapshot()` 要的是**剩餘**秒數（它自己不做
                # 抓鏈，見該函式 docstring），這裡把抓鏈已經花掉的時間
                # 扣掉再傳——負值一樣正確傳達「已經超時」，`_absolute_
                # deadline()` 的加法會把它算回過去的時間點。
                deadline_seconds=(deadline - time.monotonic()
                                  if deadline is not None else None))
        except ParamError as e:
            raise _fail("params", 400, str(e)) from e
        except Exception as e:  # noqa: BLE001 — 引擎任何失敗都要說是哪一段，不留白畫面
            # SECURITY（#345 B-3）：非預期例外的原文可能帶內部細節，不直達
            # client——分層（`analyze`）照舊，訊息固定，原文進 server log
            # （回應 header 的 X-Correlation-Id 可以對上這一筆）。
            _logger.error("analysis failed for %s", symbol, exc_info=True)
            raise _fail("analyze", 500, "分析失敗（內部錯誤），請稍後重試") from e
        return (store.serialize_result(result, scenario_id, capital=None),
                dataclasses.asdict(snap))

    # ---------- 健康檢查 ----------

    @app.get("/api/health")
    def health(request: Request) -> dict:
        # `storage` 如實回報實際用的後端：部署上若因環境變數沒設而落到
        # 記憶體假體，資料不會存活——這一行讓它在畫面上看得見，而不是
        # 靜默丟失（與快照的 `source` 欄位同樣的用意）。
        # `path` 回報 app 收到的路徑，供確認 Vercel rewrite 的行為。
        #
        # T02（#186）：`kind` 與 `rate` 共用同一個 try/except——`_db()`
        # 建構本身不再連線（schema 就緒檢查移到第一次真正呼叫
        # `_connect()`），`.kind` 因此不再是一次真連線的副作用。改成
        # 靠緊接著的 `get_rate_cache()`（本來就有的真連線）來偵測「連
        # 不上」，`kind` 的成功／失敗跟著同一次嘗試走，維持修正前
        # 「連不上時 storage 欄位如實顯示 unavailable」的既有行為。
        #
        # 利率狀態（#67）：最近一次嘗試的結果——尚無任何分析跑過時為
        # `None`（不是「失敗」，是「還沒發生過」）；讀不到快取比照
        # `storage` 的做法，同樣不讓 /api/health 本身炸掉。
        #
        # #123 刻意不比照加一個 `dividend` 區塊：`rate_cache` 是單一
        # 全站狀態，這裡直接讀「那一筆」就是完整答案；`dividend_cache`
        # 是 per-symbol（研究文件 §11 裁示），沒有「那一筆」可讀——秀
        # 任一 symbol 的狀態既武斷又誤導（像是在講全站健康度，其實只是
        # 剛好被誰分析過的某個標的）。運維若要查特定標的的配息快取狀態，
        # 該症狀（q_by_symbol 一直是 None）已經會反映在該劇本自己的
        # 分析結果 `q_note` 欄位裡，不需要另開一條全站端點。
        rate: dict | None = None
        try:
            db = _db()
            kind = db.kind
            entry = db.get_rate_cache()
            if entry is not None:
                rate = {"fetched_at": entry.fetched_at,
                       "ok": entry.curve is not None, "note": entry.note,
                       "last_success_at": entry.last_success_at}
        except Exception:  # noqa: BLE001 — 連不上也要能回答，這正是本端點的用途
            # SECURITY（#345 B-2）：這是未認證端點，例外原文（DB host／user
            # 等連線細節）只進 server log，回應只說「unavailable」。
            _logger.warning("health check: storage unavailable", exc_info=True)
            kind = "unavailable"
        return {"status": "ok", "engine_version": __version__,
                "storage": kind, "path": request.url.path, "rate": rate,
                "backend": _backend_identity(),
                "opportunity": _opportunity_identity()}

    def _opportunity_identity() -> dict:
        """OPTION-CHASER-PRODUCTION-DELIVERY-001：匿名探測就能確認部署的後端
        有沒有接上分析師資料來源——只讀建構時注入的物件，不連外、不含秘密。"""
        return {"analyst_source": analyst_source.name if analyst_source else None,
                "configured": analyst_source is not None}

    def _backend_identity() -> dict:
        """OPTION-CHASER-CROSS-DEVICE-ACCOUNT-001：任何網址（正式網域、分支
        預覽、外部檢視器開的連結）打 `/api/health` 比對這一段，就知道是不是
        同一份後端——部署環境、commit，以及資料庫端點指紋（連線字串的
        host＋資料庫名稱取 SHA-256 前 12 碼：不含帳密，也還原不回 host）。"""
        url = database_url()
        database = None
        if url:
            parts = urlsplit(url)
            database = hashlib.sha256(
                f"{parts.hostname or ''}/{parts.path.lstrip('/')}".encode()
            ).hexdigest()[:12]
        commit = os.environ.get("VERCEL_GIT_COMMIT_SHA")
        return {"env": os.environ.get("VERCEL_ENV"),
                "commit": commit[:7] if commit else None,
                "database": database}

    # ---------- Treasury Cron 預熱（SCALE-07／#257） ----------

    @app.get("/api/cron/warm-rate-cache")
    def cron_warm_rate_cache(request: Request) -> dict:
        """只做刷新、不服務使用者請求——Vercel Cron 每個市場日觸發一次，
        把 shared `rate_cache` 填新，讓當天第一個真正的使用者不必自己
        承擔 Treasury cold fetch。**只是預熱，不是 correctness 唯一
        來源**：與 `_rate_curve_loader()` 是同一條 canonical live
        loader/cache pipeline（`api_app/rate_cache.py::cached_loader()`
        本已有的既有機制），不另外寫一套 Treasury 解析邏輯——同一市場日
        內既有的 `market_day` 判準本身就讓重複呼叫 idempotent（第二次
        直接命中快取、零 vendor 呼叫），非交易日／vendor 尚未發布時
        loader 既有的 stale／failure 語意原樣適用，不在這裡另外偽造
        「今天已經新鮮」。既有同步 refresh-on-miss＋7 日陳舊備援
        （`api_app/rate_cache.py`）完全不受這個端點存在與否影響——
        Cron 沒跑到或跑失敗，當天第一次真正的分析仍會自己觸發同一條
        pipeline 補救。

        授權失敗（secret 未設定或不符）**先驗證再呼叫 pipeline**——
        不合法的請求零 vendor／cache mutation（AC-2）。
        """
        if not _cron_authorized(request):
            raise HTTPException(status_code=401, detail="unauthorized")
        curve, note = _rate_curve_loader()(ny_today())
        return {"ok": curve is not None, "note": note}

    # ---------- 分析師共識每日更新（OS-03／#392） ----------

    def _refresh_pass(*, options: bool = True) -> dict:
        """一個預算內的「分析師資料更新 → 選擇權背景分析」一輪（舊每日排程的本體）。

        V3.1-T0（#430）：**沒有任何路由、也沒有任何排程會呼叫它**——市場資料的更新只剩
        新增補齊、手動單筆、手動全部三種（`refresh_rules`）。`vercel.json` 的 8 個
        `consensus-refresh` 排程與 `/api/cron/consensus-refresh` 端點已移除；這裡只留
        一個內部 seam（`app.state.refresh_pass`），給測試與 #425 手動掃描共用的核心
        （`_refresh_consensus()`、`_run_opportunity_analysis()`）做整輪驗證。"""
        started = time.monotonic()
        if analyst_source is None:
            return {"skipped": "source_not_configured"}
        result = _refresh_consensus(_consensus_update_universe(), batch_limit=None,
                                    budget=cron_run_budget)
        # 分析師資料這一輪已經沒有要抓的（或今天的上限到了），就用剩下的預算接著跑
        # 選擇權背景分析。
        if (options and (not result.get("remaining")
                         or result.get("stopped_reason") == "daily_cap")
                and result.get("stopped_reason") not in ("another_run_active",
                                                         "rate_limited")):
            result["option_analysis"] = _run_opportunity_analysis(
                deadline=started + cron_run_budget.total_seconds())
        return result

    app.state.refresh_pass = _refresh_pass
    # 內部 seam（沒有路由）：測試直接寫入 storage 準備前提狀態，不必走會觸發補齊的 API。
    app.state.db = lambda: _db()
    app.state.job_gate = _job_gate            # 測試用：換掉 `_process_time` 就能決定性地模擬 CPU 消耗

    def _consensus_update_universe() -> list[str]:
        return consensus_cache.refresh_universe(
            _db(), cap=_effective_consensus_refresh_symbol_cap)

    def _refresh_consensus(symbols: list[str], *, batch_limit: int | None,
                           budget: timedelta,
                           force_since: float | None = None,
                           continuing: bool = False) -> dict:
        """cron 與 SU 端點共用的唯一入口（LIVE-T3／#398）。`budget`：cron 用
        `cron_run_budget`（V3-01／#410），SU 用 `refresh_run_budget`。"""
        deadline = time.monotonic() + budget.total_seconds()
        return consensus_cache.refresh_symbols(
            _db(), analyst_source, symbols, ny_today(),
            budget_exhausted=lambda: time.monotonic() >= deadline,
            rules=_effective_consensus_rules,
            policy=_effective_consensus_refresh_policy,
            clock=_clock, sleep=_consensus_refresh_sleep, batch_limit=batch_limit,
            force_since=force_since, continuing=continuing,
            # 全站單一執行鎖的期限：函式上限＋餘裕（V3-01／#410）——不論
            # 這次的預算多短，函式被砍之前鎖都不會先過期。
            run_lock_seconds=(FUNCTION_MAX_DURATION_SECONDS
                              + consensus_cache.RUN_LOCK_MARGIN_SECONDS))

    # ---------- 新增當下的補齊：關注與自訂清單（V3.1-T0／#430） ----------
    #
    # 規則：沒有資料才補、只補缺的那一部分、最多一次嘗試、沒有背景重試；補齊的結果
    # 只放在回應的 `auto_fill`（加入本身已成功，補齊失敗不讓加入失敗）。同一個項目
    # 併發只抓一次（全站單一執行鎖＋逐檔「處理中」標記），失敗冷卻沿用 #398 的
    # 15 分鐘（`consensus_cache` 的每檔失敗狀態），並通過同一份每日 CPU 預算守門。

    def _budget_status(refusal: job_runs.Refusal) -> dict:
        info = refusal.to_json()
        return {"status": job_runs.BUDGET_REASON,
                **{k: v for k, v in info.items() if k != "reason"}}

    def _fill_analyst(symbols: list[str]) -> dict:
        """只補「還沒有分析師資料」的那幾檔。回傳這一步的結果（供回應的 `auto_fill`）。"""
        if analyst_source is None:
            return {"status": "not_configured", "symbols": []}
        db = _db()
        have = db.latest_consensus_snapshots(list(symbols), source=analyst_source.name)
        missing = [s for s in dict.fromkeys(symbols) if s not in have]
        if not missing:
            return {"status": "had", "symbols": []}
        in_scope = set(_consensus_update_universe())
        outside = [s for s in missing if s not in in_scope]
        missing = [s for s in missing if s in in_scope]
        if not missing:
            return {"status": "out_of_scope", "symbols": [], "outside": outside}
        started = _job_gate.start("consensus_refresh", "auto_fill", scope="analyst_data")
        if isinstance(started, job_runs.Refusal):
            return {**_budget_status(started), "symbols": missing}
        run = started
        try:
            with job_runs.activate(run):
                result = _refresh_consensus(missing, batch_limit=None,
                                            budget=refresh_run_budget)
        except BaseException:       # noqa: BLE001 — 補齊失敗不讓「加入」失敗
            run.stopped_reason = "error"
            run.finish(outcome="failed")
            _logger.error("auto_fill analyst failed", exc_info=True)
            return {"status": "failed", "symbols": missing}
        run.attempted = len(result.get("processed_symbols") or [])
        run.succeeded = int(result.get("succeeded") or 0)
        run.failed = int(result.get("failed") or 0)
        run.skipped = len(result.get("skipped") or [])
        rem = result.get("remaining")
        run.remaining = len(rem) if isinstance(rem, (list, tuple)) else int(rem or 0)
        run.stopped_reason = result.get("stopped_reason")
        run.finish()
        out: dict = {"symbols": missing, "succeeded": run.succeeded, "failed": run.failed}
        if result.get("stopped_reason") in ("another_run_active", "rate_limited",
                                             "daily_cap"):
            out.update(status=result["stopped_reason"], message=result.get("message"))
        elif run.failed and not run.succeeded:
            out["status"] = "failed"
        elif result.get("skipped"):
            skip = result["skipped"][0]
            out.update(status="cooldown", next_retry_at=skip.get("next_retry_at"),
                       message=skip.get("message"))
        else:
            out["status"] = "done"
        return out

    def _fill_option_analysis(symbol: str) -> dict:
        """只補「還沒有選擇權分析結果」的這一檔（已完成但沒有合格策略也算有）。"""
        db = _db()
        rec = db.opportunity_analyses().get(symbol)
        if rec is not None and rec.status in (opportunity_analysis.DONE,
                                              opportunity_analysis.NO_CANDIDATES):
            return {"status": "had"}
        today = ny_today()
        item = next(iter(consensus_cache.watch_items(
            db, analyst_source, [symbol], _opp_effective(None), today,
            target_month_rule=_effective_target_month_rule)), None)
        if item is None or item.get("mean") is None:
            return {"status": "unavailable",
                    "message": "沒有平均目標價，無法計算選擇權策略"}
        retry_at = _autofill_next_retry("option", symbol)
        if retry_at is not None:
            return {"status": "cooldown", "next_retry_at": retry_at}
        started = _job_gate.start("option_analysis", "auto_fill", scope="option_analysis")
        if isinstance(started, job_runs.Refusal):
            return _budget_status(started)
        run = started
        holder = f"autofill-option:{uuid.uuid4().hex}"
        lock_ttl = FUNCTION_MAX_DURATION_SECONDS + consensus_cache.RUN_LOCK_MARGIN_SECONDS
        if not db.acquire_consensus_refresh_lease(consensus_cache.RUN_LOCK_KEY, holder,
                                                  now=_clock(), ttl_seconds=lock_ttl):
            run.stopped_reason = "another_run_active"
            run.finish(outcome="skipped")
            return {"status": "another_run_active"}
        token = _system_job.set(True)
        try:
            td = consensus_cache.trading_day(today).isoformat()
            run.attempted = 1
            with job_runs.activate(run):
                outcome = _analyze_one(db, symbol, item, rec, td,
                                       opportunity_analysis_policy)
        except BaseException:        # noqa: BLE001 — 補齊失敗不讓「加入」失敗
            run.failed, run.stopped_reason = 1, "error"
            run.finish(outcome="failed")
            _logger.error("auto_fill option analysis failed", exc_info=True)
            _autofill_record_failure("option", symbol, "分析失敗")
            return {"status": "failed"}
        finally:
            _system_job.reset(token)
            db.release_consensus_refresh_lease(consensus_cache.RUN_LOCK_KEY, holder)
        status = outcome.get("status")
        if status == "superseded":      # V3.2：同時有人用更新的共識算完了，這次不必再算
            run.skipped = 1
            run.finish()
            return {"status": "had"}
        if status in (opportunity_analysis.DONE, opportunity_analysis.NO_CANDIDATES):
            run.succeeded = 1
            run.finish()
            _autofill_clear("option", symbol)
            return {"status": "done", "analysis": status}
        if status == opportunity_analysis.QUOTE_INSUFFICIENT:
            # V3.1-T2（#423）：報價不足不是失敗也不是沒有策略——自己有冷卻（`quote_attempt:*`），
            # 不再另記補齊失敗冷卻；沒有舊結果可保留時，畫面顯示「報價不足」。
            run.failed = 1
            run.stopped_reason = "quote_insufficient"
            run.finish(outcome="skipped" if outcome.get("cooldown") else "failed")
            return {"status": "quote_insufficient", "next_retry_at": outcome.get("next_retry_at"),
                    "message": outcome.get("error")}
        run.failed = 1
        run.stopped_reason = outcome.get("stop") or "failed"
        run.finish(outcome="failed")
        _autofill_record_failure("option", symbol, str(outcome.get("error") or "")[:200])
        return {"status": "failed", "message": outcome.get("error")}

    def _fill_watch(symbol: str) -> dict:
        """加入我的關注當下的補齊：缺分析師資料補分析師資料、缺選擇權分析補選擇權分析，
        兩者都有就 0 請求。"""
        out: dict = {"analyst": _fill_analyst([symbol])}
        if out["analyst"]["status"] in ("had", "done"):
            out["option"] = _fill_option_analysis(symbol)
        else:
            out["option"] = {"status": "skipped",
                             "message": "分析師資料還沒有，先不算選擇權策略"}
        return out

    # ---------- 選擇權背景分析（V3-03／#412） ----------

    def _default_recommended(db, today: date) -> list[str]:
        """系統推薦（預設門檻 PR ≥ 80、分歧率 ≤ 10%）的股票：背景排程每天都會算。"""
        return [i["symbol"] for i in consensus_cache.selected_items(
            db, analyst_source, _opp_effective(None), today,
            target_month_rule=_effective_target_month_rule)]

    def _default_recommended_among(db, symbols: Sequence[str], latest: Mapping[str, ConsensusSnapshotRecord],
                                   states: Mapping[str, ConsensusRefreshState], today: date) -> set[str]:
        """`_default_recommended` 裡**屬於 `symbols` 的那幾檔**（DB-01／#469）。

        排行榜與展開明細只用「這一檔是不是系統預設推薦」（`symbol in scheduled`）——只會問畫面上那幾檔。逐檔的篩選結果只看那一檔
        自己的快照與門檻，所以只算那幾檔、用呼叫端已讀好的最新版本與更新狀態，結果與「算整個 S&P 500 再取交集」相同，
        卻不必把 503 檔最新快照（約 1.8 MB）再讀一遍。語意不變：依**最新**版本、預設門檻、預設母體。"""
        default = _opp_effective(None)
        in_default_universe = set(search_universe.resolve_universe(default).symbols)
        wanted = [s for s in dict.fromkeys(symbols) if s in in_default_universe]
        return {i["symbol"] for i in consensus_cache.watch_items(
            db, analyst_source, wanted, default, today,
            target_month_rule=_effective_target_month_rule, snapshots=latest, states=states)
            if i["gate"]["selected"]}

    def _analysis_targets(db, today: date) -> dict:
        """要算的三組股票與每檔的共識項目（只讀快取）。"""
        default_opp = _opp_effective(None)
        recommended = _default_recommended(db, today)
        watched = db.opportunity_watch_symbols()
        personal: list[str] = []
        for stored in db.privileged_opportunity_settings():
            personal.extend(i["symbol"] for i in consensus_cache.selected_items(
                db, analyst_source, _opp_effective(stored), today,
                target_month_rule=_effective_target_month_rule))
        symbols = list(dict.fromkeys([*watched, *recommended, *personal]))
        items = {i["symbol"]: i for i in consensus_cache.watch_items(
            db, analyst_source, symbols, default_opp, today,
            target_month_rule=_effective_target_month_rule)}
        return {"recommended": recommended, "watched": watched,
                "personal": list(dict.fromkeys(personal)), "items": items}

    def _run_opportunity_analysis(*, deadline: float) -> dict:
        """內部接縫（沒有路由）：把「還沒有（對目前輸入的）結果」的目標逐檔分析一次，直接寫入
        已發布的結果——單筆與補齊那一類操作的整輪版本，給測試用。**沒有任何檔數上限、不依日期
        輪替**（V3.1-T8／#425）；順序沿用掃描的處理順序（`scan.order`），直到時間預算、429 或
        全站供應商保護叫停。真正的「刷新全部」是 `POST /api/opportunity/scan`（暫存、統一發布、
        可續跑）。同一時間只跑一個（與分析師資料更新共用全站執行鎖）。"""
        policy = opportunity_analysis_policy
        db = _db()
        holder = f"opportunity-analysis:{uuid.uuid4().hex}"
        lock_ttl = FUNCTION_MAX_DURATION_SECONDS + consensus_cache.RUN_LOCK_MARGIN_SECONDS
        if not db.acquire_consensus_refresh_lease(consensus_cache.RUN_LOCK_KEY, holder,
                                                  now=_clock(), ttl_seconds=lock_ttl):
            return {"processed": [], "stopped_reason": "another_run_active"}
        token = _system_job.set(True)
        processed: list[dict] = []
        stopped_reason = None
        try:
            today = ny_today()
            td = consensus_cache.trading_day(today).isoformat()
            targets = _analysis_targets(db, today)
            items = targets["items"]
            records = db.opportunity_analyses()
            enabled = _enabled_families()
            now_iso = _iso(_now_dt())
            watched, recommended = set(targets["watched"]), set(targets["recommended"])
            queue = scan.order(
                scan.Candidate(symbol=s, watched=s in watched, recommended=s in recommended,
                               personal=s not in watched and s not in recommended,
                               has_data=bool(records.get(s) and records[s].computed_at),
                               est_cost=scan.estimate_cost(
                                   records[s].cpu_seconds if records.get(s) else None))
                for s in items
                if opportunity_analysis.needs_analysis(
                    records.get(s), items[s].get("mean"), items[s].get("target_month"),
                    enabled, now_iso))
            for cand in queue:
                if deadline - time.monotonic() < policy.min_seconds_left:
                    stopped_reason = "budget"
                    break
                outcome = _analyze_one(db, cand.symbol, items[cand.symbol],
                                       records.get(cand.symbol), td, policy)
                processed.append({"symbol": cand.symbol, "origin": cand.origin, **outcome})
                if outcome.get("stop"):
                    stopped_reason = outcome["stop"]
                    break
        finally:
            _system_job.reset(token)
            db.release_consensus_refresh_lease(consensus_cache.RUN_LOCK_KEY, holder)
        done = [p for p in processed if p["status"] in (opportunity_analysis.DONE,
                                                         opportunity_analysis.NO_CANDIDATES)]
        _record_metric("opportunity_analysis_count", ny_today(), count=len(done),
                       amount=round(sum(p.get("cpu_seconds") or 0 for p in done), 3))
        return {"processed": processed, "queued": len(queue),
                "stopped_reason": stopped_reason}

    def _split_events(symbol: str) -> Sequence:
        """D6 的分割日曆確認（只在現價疑似分割時才呼叫）。測試注入 `split_check`；沒注入時，真實分析師來源
        用 Yahoo 的小型 chart 查詢，測試資料來源沒有上游＝不查。回 `SplitEvent` 序列。"""
        if split_check is not None:
            return split_check(symbol)
        if analyst_source is None or analyst_source.is_fixture:
            return ()
        from option_chaser.consensus import SplitEvent
        from option_chaser.data import yahoo_options
        return tuple(SplitEvent(symbol=symbol, effective_on=d, ratio=r)
                     for d, r in yahoo_options.fetch_recent_splits(symbol))

    def _chain_quote(symbol: str, item: dict, snap) -> tuple[dict | None, bool]:
        """V3.5（#481）：現價取自這次選擇權頁面（與選擇權行情同一個請求、同一批——解耦後不再靠分析師更新
        順手帶回股價）。回 `(報價紀錄, 是否確認共識日之後發生分割)`。疑似分割（現價相對共識時股價跳動超過
        1.4 倍）才發分割日曆查詢確認；查不到＝沒有證據，不聲稱沒有分割也不聲稱有。"""
        price = price_quote.positive_price(snap.spot)
        at = _parse_iso(snap.spot_as_of)
        if price is None or at is None:
            return None, False
        try:
            as_of = date.fromisoformat(item["as_of"]) if item.get("as_of") else None
        except (TypeError, ValueError):
            as_of = None
        splits: Sequence = ()
        if price_quote.suspected_split(price_quote.positive_price(item.get("price")), price):
            try:
                splits = tuple(_split_events(symbol))
            except Exception:  # noqa: BLE001 — 確認失敗＝沒有證據；不阻擋分析
                _logger.warning("split check failed for %s", symbol, exc_info=True)
        rec = price_quote.chain_quote_record(price, at, consensus_as_of=as_of, splits=splits,
                                             today=ny_today())
        return rec, bool(rec and rec["split_basis_mismatch"])

    def _analyze_core(db, symbol: str, item: dict,
                      prev: OpportunityAnalysisRecord | None, td: str,
                      policy: opportunity_analysis.AnalysisPolicy
                      ) -> tuple[dict, OpportunityAnalysisRecord | None]:
        """分析一檔：抓鏈（走既有預設路徑）→ `_analyze()` → 組成要存的記錄。**不寫資料庫**——
        回傳 `(outcome, record)`：`outcome` 是結果摘要（`status`／`stop`／`next_retry_at`…），
        `record` 是這次要存的記錄（成功的結果、或保留上一份結果的失敗／報價不足記錄；報價不足冷卻內
        沒有送出任何請求＝`None`）。單筆與補齊（`_analyze_one`）直接存；手動掃描（#425）先把它
        暫存在 `scan_items`，掃描走完才一次發布。"""
        now = datetime.fromtimestamp(_clock(), timezone.utc)
        month = item.get("target_month")
        if item.get("mean") is None or month is None or month_is_over(
                TargetMonth.from_key(month), ny_today()):
            return ({"status": opportunity_analysis.UNAVAILABLE},
                    OpportunityAnalysisRecord(
                        symbol=symbol, status=opportunity_analysis.UNAVAILABLE,
                        attempted_day=td, attempted_at=now_utc_iso(),
                        error="沒有平均目標價或目標月份無效"))
        enabled = _enabled_families()
        scenario = opportunity_search.scenario_params(symbol, item, month, list(enabled))
        t0, c0 = time.monotonic(), time.process_time()
        try:
            _guard_quote_cooldown(symbol, baseline_only=True)   # 冷卻內：0 次上游、不寫新紀錄
            # V3.1-T11（#432）：12 個月公平比較——只抓、只分析唯一的基準到期日。
            snap = _effective_fetch(symbol, (month,), baseline_only=True)
        except quote_quality.QuoteCooldown as e:
            return ({"status": opportunity_analysis.QUOTE_INSUFFICIENT, "cooldown": True,
                     "next_retry_at": e.next_retry_at, "error": e.reason}, None)
        except FetchError as e:
            stop = None
            if isinstance(e, vendor_fuse.GlobalVendorFuseTripped):
                stop = "fused"
            elif is_rate_limit_stop(e):
                stop = "rate_limited"
            message = _classify_fetch_failure(db, e, symbol).detail["message"]
            return ({"status": opportunity_analysis.FAILED, "error": message,
                     **({"stop": stop} if stop else {}),
                     **({"retry_after_seconds": e.retry_after_seconds}
                        if isinstance(e, RateLimitedError)
                        and e.retry_after_seconds is not None else {})},
                    opportunity_analysis.failure_record(
                        prev, symbol=symbol, trading_day=td, now=now, error=message,
                        policy=policy))
        chain_quote, split_hit = _chain_quote(symbol, item, snap)
        if split_hit:
            # D6：共識是分割前的基準、現價是分割後的——不計算基準不一致的報酬；保留上一份有效結果與它的原始時間，
            # 並安排這一檔必要的分析師資料補更新（只補它，共用既有預算、冷卻與重試）。
            message = ("分割基準不一致：共識資料早於這次分割，已安排這一檔的分析師資料補更新；"
                       "更新成功前不計算報酬，沿用上一份結果")
            return ({"status": opportunity_analysis.FAILED, "error": message, "split_refresh": True},
                    opportunity_analysis.failure_record(
                        prev, symbol=symbol, trading_day=td, now=now, error=message, policy=policy))
        try:
            view, _snapshot = _analyze(
                scenario_id=f"opportunity-analysis:{symbol}", symbol=symbol,
                target_price=scenario["target_price"], target_month=month,
                strategies=subtypes_of(enabled), snap=snap,
                expiry_scope=service.EXPIRY_SCOPE_BASELINE)
        except HTTPException as e:
            detail = e.detail if isinstance(e.detail, dict) else {}
            message = detail.get("message", str(e.detail))
            if detail.get("stage") == "quote_insufficient":
                # V3.1-T2（#423）：報價不足——保留上一份結果與它的原始時間，另記這次嘗試
                # （時間、原因）與可再試時間；請求已經發生，上游請求數照常計入。
                return ({"status": opportunity_analysis.QUOTE_INSUFFICIENT, "error": message,
                         "next_retry_at": detail.get("next_retry_at")},
                        opportunity_analysis.failure_record(
                            prev, symbol=symbol, trading_day=td, now=now, error=message,
                            policy=policy, status=opportunity_analysis.QUOTE_INSUFFICIENT,
                            next_retry_at=detail.get("next_retry_at")))
            return ({"status": opportunity_analysis.FAILED, "error": message},
                    opportunity_analysis.failure_record(
                        prev, symbol=symbol, trading_day=td, now=now, error=message,
                        policy=policy))
        families = opportunity_search.family_rows(
            view, item=item, scenario=scenario, limit=policy.rows_per_family)
        result: dict = {"families": families}
        # V3.1-T3（#424）：沒有最佳策略的 family 各有獨立的狀態（到期日不足／無正報酬／
        # 方向不明確／真正無合格策略），並存下方向依據；方向與上一次完成的分析不同（同一
        # 個平均目標價）只標示「方向近期切換」，照常排名。
        result["family_status"] = opportunity_search.family_statuses(
            view, scenario=scenario, families=list(enabled))
        direction = opportunity_search.direction_info(view, item=item)
        prev_direction = ((prev.result or {}).get("direction")
                          if prev is not None and prev.status in (
                              opportunity_analysis.DONE, opportunity_analysis.NO_CANDIDATES)
                          else None)
        direction["flipped"] = opportunity_search.flipped(
            prev_direction, direction,
            same_mean=(prev is not None and prev.target_price is not None
                       and abs(prev.target_price - float(scenario["target_price"])) < 1e-9))
        result["direction"] = direction
        # V3.1-T2（#423）：五種時間，各自獨立、不互相冒充，存在結果裡（更新失敗時整份結果連同
        # 這些時間原樣保留）。`fetched_at` 與 `computed_at` 在記錄的 `chain_as_of`／`computed_at`。
        view_meta = view.get("meta") or {}
        result["times"] = {
            "target_published_latest": item.get("latest_published_on"),
            "target_published_median": item.get("median_published_on"),
            "spot_time": view_meta.get("spot_as_of"),
            "option_quote_time": view_meta.get("option_quote_time")}
        result["quote"] = chain_quote          # 這份結果用的現價與時間（同一次抓取，與選擇權行情同批）
        # 算這份結果時啟用的策略類型：之後全域政策新增了類型，這份結果就是「待重新分析」。
        result["enabled_families"] = list(enabled)
        # V3.1-T11（#432）：選取規則版本與到期日依據（目標月份、12 個月錨點、實際基準到期日、天數差）。
        result["selection_rule"] = opportunity_search.SELECTION_RULE
        result["expiry_selection"] = opportunity_search.expiry_selection(view, target_month=month)
        if not families:
            detail = opportunity_search.no_candidates_detail(
                view, symbol=symbol, target_month=month)
            result["no_candidates"] = detail
        elapsed = round(time.monotonic() - t0, 3)
        cpu = round(time.process_time() - c0, 3)
        meta = view.get("meta") or {}
        status = opportunity_analysis.DONE if families else opportunity_analysis.NO_CANDIDATES
        record = OpportunityAnalysisRecord(
            symbol=symbol, status=status, attempted_day=td, attempted_at=now_utc_iso(),
            attempts=(prev.attempts + 1 if prev is not None and prev.attempted_day == td
                      else 1),
            computed_at=now_utc_iso(), trading_day=td,
            target_price=float(scenario["target_price"]), target_month=month,
            consensus_as_of=item.get("as_of"), chain_source=meta.get("source"),
            chain_as_of=meta.get("fetched_at"), elapsed_seconds=elapsed, cpu_seconds=cpu,
            result=result, consensus_snapshot_id=item.get("snapshot_id"))
        return ({"status": status, "elapsed_seconds": elapsed, "cpu_seconds": cpu,
                 "families": {f: v["kept"] for f, v in families.items()}}, record)

    def _analyze_one(db, symbol: str, item: dict,
                     prev: OpportunityAnalysisRecord | None, td: str,
                     policy: opportunity_analysis.AnalysisPolicy) -> dict:
        """單筆與補齊：分析一檔並**直接寫入已發布的結果**（使用者對單一項目的明確操作，
        不經掃描的暫存區）。"""
        outcome, record = _analyze_core(db, symbol, item, prev, td, policy)
        if record is not None:
            # V3.1-T13（#434）：沒有全部算完的嘗試不覆蓋上一份完整結果（同一條 `settle_attempt`）。
            # V3.1-T14（#435）：讀目前紀錄（鎖住）、決定、寫入結果與已發布共識指標在同一個交易裡——
            # 與掃描發布競爭時不會互相蓋掉，也不會讀到半新半舊。
            with db.transaction():
                current = db.opportunity_analyses_for_update([symbol]).get(symbol, prev)
                if _consensus_older(db, current, record):
                    # V3.2（#443）：依較舊共識算出來的結果（例如分析期間掃描已經發布了新共識、並依新共識
                    # 完成了策略），不得覆蓋依較新共識完成的那一份——什麼都不寫，維持目前的結果。
                    return {**outcome, "status": "superseded",
                            "error": "共識已有更新的版本，這次依舊版本算出的結果沒有寫入"}
                record = opportunity_analysis.settle_attempt(
                    current, record, trading_day=td, now=_now_dt(), policy=policy)
                db.save_opportunity_analysis(record)
                if record.consensus_snapshot_id:
                    # 已發布共識指標只往較新的版本移動，不被較舊版本的單筆刷新拉回去（#443）。
                    db.publish_consensus_forward({symbol: record.consensus_snapshot_id},
                                                 published_at=now_utc_iso())
            if record.status in (opportunity_analysis.TIMED_OUT, opportunity_analysis.PARTIAL):
                outcome = {**outcome, "status": record.status, "error": record.error}
        return outcome

    # ---------- 匿名擁有者生命週期清理（PB-08／#300） ----------

    @app.get("/api/cron/cleanup-abandoned-owners")
    def cron_cleanup_abandoned_owners(request: Request) -> dict:
        """Vercel Cron 每日觸發一次（Hobby 方案上限，研究 #276），
        對匿名擁有者執行三段式生命週期判定（`anonymous_lifecycle.
        classify()`）並清除逾期者——這是 spec §16 Line 1 擋「成本
        失控」的 blocker。

        **`protected` 的 owner（Owner 自己遷移過去的那個，PB-03）在
        進入分類判斷之前就已經被濾掉**——不是分類結果剛好回
        `"active"`。這是「結構性排除在清理查詢之外」（spec §7）的
        字面落地：把關點只有這一處，不依賴 `classify()` 內部再判斷
        一次（分散成好幾個各自都要做對的判斷，比集中一處更容易出錯）。

        `abandoned`（30 天無真人活動）本身**不觸發任何寫入**——它是
        衍生狀態，不持久化（比照既有 Direction 衍生三態的既有設計
        原則），這裡只是計數供本端點回應引用。真正的動作只有一種：
        `eligible_for_hard_delete`（再加 `ANONYMOUS_GRACE_PERIOD_DAYS`
        天）呼叫 PB-04 既有的 `delete_owner()` 原語——本票不重寫一份
        可能漂移的複本。

        **cleanup volume 被記錄**（spec §7／§22 AC5，非僅回在這次 HTTP
        回應裡）：`_record_metric("abandoned_owner_cleanup_count", ...)`
        寫進 S0 既有的 `operational_metrics` 表——`api_app.metrics.
        METRIC_CATALOGUE` 因此從 SCALE-08 當時的七類擴為八類，這是有
        意識的擴充（見該模組 docstring），不是隨意破例。`/api/ops/
        metrics`（PB-09 起 Super User-only）自動涵蓋這個新類別，供
        PB-11 的每日摘要信引用，不需要額外接線。

        **批次上限**（`ANONYMOUS_CLEANUP_BATCH_SIZE`）**不是**
        Continuation（那需要同一天能再被觸發一次，Hobby 方案的
        cron 做不到）——單純是時間預算保護：處理不完的候選留給
        **明天**那次 cron 觸發，不強行在一次執行內塞爆、撞上
        `vercel.json` 的 `maxDuration: 60`。`list_owners()` 本身
        沒有穩定排序保證，這代表候選清單超過批次上限時，哪些 owner
        今天被處理、哪些留到明天並非決定性的——可接受：不影響正確性
        （每個 owner 遲早都會被處理到），只影響處理順序。

        清理**失敗不得影響任何使用者可見行為**（spec §14）——這個
        端點本身不服務任何使用者請求（`/api/cron/*` 已在 PB-02 的
        `_OWNER_EXEMPT_PREFIXES` 排除清單內，缺 cookie 不建立
        owner），失敗只會讓這次批次少清幾個、下次 cron 再試，不會讓
        任何一般端點跟著出錯。

        授權失敗先驗證再動作，比照既有 `cron_warm_rate_cache()`
        同一套 fail-closed 寫法（secret 未設定時一律視同不符）。
        """
        if not _cron_authorized(request):
            raise HTTPException(status_code=401, detail="unauthorized")

        now = datetime.now(timezone.utc)
        # SECURITY-FIX-01：**先**判定、**再**套批次上限。原本是「全部
        # owner 依建立時間排序 → 取最舊 200 個 → 才判定」：只要最舊的
        # 200 個都還活躍，後面真正該清的 owner 永遠輪不到。現在先從全部
        # （非 protected）owner 裡挑出真的可刪的，批次上限只限制「這次
        # 刪幾個」，活躍的 owner 不再佔用任何批次名額。
        # UNIFIED-IDENTITY-001：有權限的 user 跟 protected 一樣不清——權限
        # 永久保留，除非使用者主動重設。
        # IRI-06：主帳號**明確**排除——不再只靠它剛好是 protected／有權限。
        # 主帳號 id 一次查好再比對：逐個 owner 呼叫 `_is_main_account()` 在
        # Postgres 上是每個匿名 owner 一次連線＋SELECT，owner 一多就吃掉
        # 60 秒預算。
        main_account_id = _db().get_main_account()
        facts = [f for f in _db().owner_lifecycle_facts()
                 if not f.protected and f.role == "normal"
                 and f.owner_id != main_account_id]
        abandoned = 0
        eligible = []
        for f in facts:
            state = anonymous_lifecycle.classify(
                last_seen_at=f.last_seen_at, created_at=f.created_at,
                has_data=f.has_data, now=now,
                retention_days=_effective_retention_days,
                grace_period_days=_effective_grace_period_days,
                empty_retention_days=_effective_empty_owner_retention_days)
            if state == "abandoned":
                abandoned += 1
            elif state == "eligible_for_hard_delete":
                eligible.append(f)
        batch = eligible[:_effective_cleanup_batch_size]
        data_deleted = empty_deleted = 0
        data_rows = empty_rows = 0
        for f in batch:
            rows = sum(_db().delete_owner(
                f.owner_id,
                reason="retention_expired" if f.has_data else "empty_owner_cleanup",
            ).values())
            if f.has_data:
                data_deleted += 1
                data_rows += rows
            else:
                empty_deleted += 1
                empty_rows += rows
        # 每次執行都記一筆（含 0），不只在真的刪到東西時才記——「今天
        # cron 有沒有真的跑過」本身也是有價值的訊號（PB-11）。
        _record_metric("abandoned_owner_cleanup_count", ny_today(),
                       count=data_deleted, amount=data_rows)
        _record_metric("empty_owner_cleanup_count", ny_today(),
                       count=empty_deleted, amount=empty_rows)
        # SECURITY-FIX-02：短時間窗計數（含 source key）的保留期——視窗
        # 結束一小時後就清掉，source 狀態不會被永久保存。
        purged = _db().purge_rate_limits(
            before_epoch=int(_clock()) - abuse_control.RATE_LIMIT_RETENTION_SECONDS)
        # CLAUDE-DB-HYGIENE-002：活躍 owner 與 protected owner 不會被上面的
        # owner 清理碰到，它們的 snapshots／events 以及全站的 role
        # sessions／audit log 靠這裡保持有界（政策見 `data_lifecycle`）。
        retention = data_lifecycle.run_retention(_db(), now=now)
        # V3.5（#463）：共識版本修剪（預設 dry-run，只盤點並記錄；失敗只回報在這一項）。
        consensus_versions = data_lifecycle.run_consensus_version_maintenance(_db(), now=now)
        # DB-04（#472）：掃描紀錄的保留清理（預設 dry-run；未完成與最近一次已發布的掃描永遠保留）。
        scan_records = data_lifecycle.run_scan_record_maintenance(_db(), now=now)
        return {"owners_checked": len(facts), "eligible": len(eligible),
               "rate_limit_rows_purged": purged,
               "retention_rows_purged": retention,
               "consensus_versions": consensus_versions,
               "scan_records": scan_records,
               "batch_size": len(batch), "abandoned": abandoned,
               "hard_deleted": data_deleted + empty_deleted,
               "empty_owners_deleted": empty_deleted,
               "rows_deleted": data_rows + empty_rows}

    def _anonymous_owner_distribution(today: date) -> dict:
        """PB-11（#303）：query-time gauge——現在去數一次就有答案的東西，
        不持久化、不進 `METRIC_CATALOGUE`。分類邏輯直接重用
        `anonymous_lifecycle.classify()`（SECURITY-FIX-01 起錨點是
        `last_seen_at`），不在這裡另外寫一份可能漂移的版本。"""
        now = datetime.combine(today, datetime.min.time(), tzinfo=timezone.utc)
        active = abandoned = eligible = protected = 0
        for o in _db().owner_lifecycle_facts():
            # UNIFIED-IDENTITY-001：有權限的 user（SU／SA）不屬於匿名生命週期
            # ——清理排程跳過它們，這個分布也跟清理用同一個口徑。
            if o.role != "normal":
                continue
            if o.protected:
                protected += 1
            state = anonymous_lifecycle.classify(
                last_seen_at=o.last_seen_at, created_at=o.created_at,
                has_data=o.has_data, now=now,
                retention_days=_effective_retention_days,
                grace_period_days=_effective_grace_period_days,
                empty_retention_days=_effective_empty_owner_retention_days)
            if state == "active":
                active += 1
            elif state == "abandoned":
                abandoned += 1
            else:
                eligible += 1
        total = active + abandoned + eligible
        return {"active": active, "abandoned": abandoned,
               "eligible_for_hard_delete": eligible, "protected": protected,
               "total": total}

    def _cleanup_missed_days(today: date) -> int:
        """PB-11（#303）：`abandoned_owner_cleanup_count` **這個 bucket
        是否存在**（不是看 `count` 數值——PB-08 設計是「即使清了 0 個
        owner 也留一筆 count=0 的紀錄」，`count=0` 代表排程跑了、剛好
        沒東西可清；查無這個桶才代表排程根本沒跑到）連續缺席幾天，
        從今天往回數。"""
        buckets = {e.bucket for e in _db().metric_summary()
                  if e.metric == "abandoned_owner_cleanup_count"}
        missed = 0
        day = today
        while str(day) not in buckets:
            missed += 1
            day = day - timedelta(days=1)
            if missed > metrics.RETENTION_DAYS:
                break  # 超過保留窗仍找不到，不再往更早的日子猜
        return missed

    def _ops_snapshot(today: date) -> DigestSnapshot:
        """PB-11（#303）：`/api/ops/metrics`（互動式 JSON）與
        `GET /api/cron/daily-digest`（每日摘要信）共用同一份計算——
        兩處要是各自重算，遲早會算出兜不起來的兩個答案（沿用既有
        `_classify_fetch_failure()`／`chain_backoff.status()`「唯一
        判斷點」慣例）。"""
        owners = _anonymous_owner_distribution(today)
        scenarios_total = _db().scenario_count_total()
        avg_per_owner = (scenarios_total / owners["total"]
                         if owners["total"] > 0 else 0.0)
        cleanup_today = int(_db().metric_total(
            "abandoned_owner_cleanup_count", str(today)))
        cleanup_rows_today = 0
        for e in _db().metric_summary():
            if e.metric == "abandoned_owner_cleanup_count" and e.bucket == str(today):
                cleanup_rows_today += e.total
        # IRI-05：身分健康——同一天的四個計數。
        def _today_total(metric: str) -> int:
            return int(_db().metric_total(metric, str(today)))
        identity_unknown = _today_total("identity_unknown_token")
        identity_heals = (_today_total("identity_heal_cookie_from_local")
                          + _today_total("identity_heal_local_from_cookie"))
        identity_unknown_refused = _today_total("identity_unknown_write_refused")
        identity_renewals = _today_total("identity_renew_cookie")

        incident_sources = tuple(
            src for src in ("cboe", "yahoo", "yfinance")
            if (chain_backoff.status(_db(), src) or {}).get("incident"))
        table_stats = _db().table_size_metrics()
        storage_bytes = sum(
            (t.get("total_bytes") or 0) for t in table_stats.values())
        chain_429 = sum(int(_db().metric_total("chain_429_count", str(today - timedelta(days=i))))
                        for i in range(7))
        chain_fetch = sum(int(_db().metric_total("chain_fetch_count", str(today - timedelta(days=i))))
                          for i in range(7))
        alerts = ops_alerts.evaluate_alerts(
            sustained_incident_sources=incident_sources,
            cleanup_missed_days=_cleanup_missed_days(today),
            storage_bytes=storage_bytes,
            chain_429_count=chain_429,
            chain_fetch_count=chain_fetch,
            cleanup_missed_days_threshold=_effective_cleanup_missed_days_threshold,
            storage_cap_bytes=_effective_storage_alert_cap_bytes,
            chain_error_rate_threshold=_effective_chain_error_rate_threshold,
        )
        return DigestSnapshot(
            date=str(today),
            owners_active=owners["active"], owners_abandoned=owners["abandoned"],
            owners_eligible_for_hard_delete=owners["eligible_for_hard_delete"],
            owners_protected=owners["protected"], owners_total=owners["total"],
            scenarios_total=scenarios_total,
            scenarios_average_per_owner=avg_per_owner,
            cleanup_owners_deleted_today=cleanup_today,
            cleanup_rows_deleted_today=int(cleanup_rows_today),
            alerts=alerts,
            identity_unknown_today=identity_unknown,
            identity_heals_today=identity_heals,
            identity_unknown_writes_refused_today=identity_unknown_refused,
            identity_cookie_renewals_today=identity_renewals,
            consensus=consensus_cache.digest_counts(
                _db(), analyst_source, today,
                _consensus_update_universe() if analyst_source is not None else (),
                metrics_enabled=enable_metrics),
            job_runs=job_runs.digest_summary(
                [r for r in _db().list_job_runs(limit=200)
                 if r.budget_day == job_runs.budget_day(today)]),
            option_analysis=(opportunity_analysis.digest_counts(
                _db().opportunity_analyses(),
                consensus_cache.trading_day(today).isoformat())
                if analyst_source is not None else None))

    # ---------- S0 最小可觀測性（SCALE-08／#258） ----------

    @app.get("/api/ops/metrics")
    def ops_metrics(request: Request) -> dict:
        """指標的單一 operator 查詢入口（AC-1，SCALE-08 當時七類、
        PB-08／#300 擴為八類，SW-12／#342 隨 Spread 淨成本走勢退休移除
        `history_read_volume` 後現有七類），逐一列出：

        1. `chain_fetch_count`——上游抓鏈實際被呼叫的次數（`source`／
           `symbol` 維度）
        2. `chain_429_count`——其中被限流擋下的次數
        3. `stale_serve_count`——這次分析實際用了陳舊利率／股利備援值
           的次數
        4. `cold_miss_count`——Treasury／Dividend 真正問過底層來源
           （快取沒命中）的次數
        5. `refresh_duration_ms`——一次刷新（抓鏈＋分析＋落盤）耗時，
           `count`／`total`／`max_value` 供算平均與量級
        6. `table_size`——`results`／`snapshots` 兩表即時查詢的列數、
           大小、單列大小分布（query-time gauge，不在上面的桶裡）
        7. `abandoned_owner_cleanup_count`（PB-08／#300）——匿名擁有者
           清理排程每次執行 hard-delete 掉幾個 owner（`count`）、加總
           刪掉幾列資料（`amount`），供 PB-11 的每日摘要信引用

        **PB-11（#303）純加法擴充**（AC8）：`anonymous_owners`（三態
        分佈＋protected 數＋總數）／`scenarios`（site-wide 總數與
        per-owner 平均）皆為 query-time gauge，不進上面的 7 個桶；
        `alerts` 是四條 alert 判準的目前結果（`api_app/ops_alerts.
        py::evaluate_alerts()`）。回應**只含聚合數字**——個別 owner
        的可識別內容或第三方 token 屬 PB-10 獨立端點的職責，兩者不
        混在同一個回應裡（票面 §10 安全考量）。

        **OG-05（#324）純加法**：`vendor_fuse`（今天全站 chain fetch
        用量對照 `GLOBAL_VENDOR_DAILY_BUDGET`，`budget<=0` 時為
        `None`）——供劇本庫 stats strip 的 Super Admin-only 方塊使用。

        **Super Admin-only**（AC-6，PB-09／#298 起由軸二守門，
        AUTH-03／#310 起改用三層角色的 `require_role(minimum=
        SUPERADMIN)`，取代已退役的 `ADMIN_SECRET`）：fail-closed，
        未帶有效 Super Admin role session 一律 401；不對一般使用者
        或 Super User 開放，前端一般瀏覽路徑不會呼叫這個端點。
        """
        superuser.require_role(superuser.Role.SUPERADMIN)

        by_metric: dict[str, list[dict]] = {m: [] for m in metrics.PERSISTED_METRICS}
        for e in _db().metric_summary():
            by_metric.setdefault(e.metric, []).append(
                {"bucket": e.bucket, "source": e.source or None,
                 "symbol": e.symbol or None, "count": e.count,
                 "total": e.total, "max_value": e.max_value})
        snapshot = _ops_snapshot(ny_today())
        return {**by_metric, "table_size": _db().table_size_metrics(),
               "anonymous_owners": {
                   "active": snapshot.owners_active,
                   "abandoned": snapshot.owners_abandoned,
                   "eligible_for_hard_delete":
                       snapshot.owners_eligible_for_hard_delete,
                   "protected": snapshot.owners_protected,
                   "total": snapshot.owners_total},
               "scenarios": {"total": snapshot.scenarios_total,
                            "average_per_owner":
                                snapshot.scenarios_average_per_owner},
               # OG-05（#324）純加法：劇本庫 stats strip 的 Super
               # Admin-only「全站 vendor 每日預算用量」方塊要對照
               # `GLOBAL_VENDOR_DAILY_BUDGET`，但這個常數本身過去從沒
               # 序列化到任何回應——這裡補上，讀的是
               # `vendor_fuse.today_chain_fetch_count()`，跟真正決定
               # 要不要觸發 `GlobalVendorFuseTripped` 的**同一個**函式
               # （見上方 `_vendor_attempt()` 呼叫 `vendor_fuse.tripped()`
               # 那段），不是自己另外對 `by_metric["chain_fetch_count"]`
               # 的 30 天視窗桶重新加總算出可能兜不起來的第二個「今天」
               # 定義。`budget <= 0`＝停用，誠實回 `None`。
               # SECURITY-FIX-02：防護層現況（不含任何 secret 或 IP）。
               "abuse_control": {
                   "source_limiter": _source_limiter_status(),
                   "client_ip_source": _effective_trusted_ip_header or "peer",
                   "owner_vendor_quota": list(_effective_owner_quota),
                   "source_vendor_burst": list(_effective_source_burst),
                   "new_owner_tier_share": _effective_tier_share},
               "vendor_fuse": {
                   "used": vendor_fuse.today_chain_fetch_count(_db(), ny_today()),
                   "budget": (_effective_global_vendor_daily_budget
                             if _effective_global_vendor_daily_budget > 0 else None)},
               "alerts": [{"key": a.key, "triggered": a.triggered,
                          "message": a.message} for a in snapshot.alerts]}

    # ---------- PB-11（#303）：daily email digest ----------

    @app.get("/api/cron/daily-digest")
    def cron_daily_digest(request: Request) -> dict:
        """每日彙整信——`CRON_SECRET` 保護（比照既有
        `cron_warm_rate_cache()`／`cron_cleanup_abandoned_owners()`
        同一套 fail-closed 慣例），由 Vercel Cron 從外部觸發，不是
        給一般使用者互動用的端點（`/api/cron/*` 前綴早已在
        `_OWNER_EXEMPT_PREFIXES`，本端點缺 cookie 不會建立 owner）。

        內容與 `/api/ops/metrics` 共用同一份 `_ops_snapshot()`，只是
        多做兩件事：組成人類可讀的純文字（`build_digest_text()`）、
        真的寄出去（`send_digest_email()`，SMTP 設定不完整時是嚴格
        no-op，回應的 `sent` 欄位誠實回報有沒有真的寄出，不假裝
        成功）。回應同樣只含聚合數字與 alert key，不回傳信件全文
        （信件全文只會出現在真正寄出的那封信裡）。"""
        if not _cron_authorized(request):
            raise HTTPException(status_code=401, detail="unauthorized")

        today = ny_today()
        snapshot = _ops_snapshot(today)
        text = build_digest_text(snapshot)
        sent = send_digest_email(
            text,
            smtp_host=_effective_digest_smtp_host,
            smtp_port=_effective_digest_smtp_port,
            smtp_user=_effective_digest_smtp_user,
            smtp_password=_effective_digest_smtp_password,
            mail_from=_effective_digest_email_from,
            mail_to=_effective_digest_email_to,
            subject=f"Option Chaser 每日摘要 — {today}")
        return {"sent": sent, "date": str(today),
               "alerts_triggered": [a.key for a in snapshot.alerts if a.triggered]}

    # ---------- 三層權限：登入主帳號／登出／狀態查詢 ----------
    #
    # OPTION-CHASER-CROSS-DEVICE-ACCOUNT-001（見 `main_account.py` 檔頭）：
    # 任何裝置輸入正確的 SU／SA 密碼都登入同一個主帳號（發一顆新的裝置憑證、
    # 舊的作廢、這台裝置原本的匿名資料併進來）；權限掛在每一顆憑證上。
    # DI 覆寫身分的測試路徑沒有裝置憑證可換，維持權限寫在被注入的 owner 上。

    def _login_main_account(role: superuser.Role) -> dict:
        credential = _current_credential.get()
        db = _db()
        now = now_utc_iso()
        with db.transaction():
            main = main_account.resolve(db, now=now)
            if main is None:
                # 全新部署還沒有主帳號：正在登入的這台裝置的 owner 就是主帳號
                # （並發下另一台先建好的話，下面把這台併進去）。
                main = main_account.designate(db, _persistent_owner(), now=now,
                                              stale=db.get_main_account())
            device_owner = identity_resolver()
            if not is_pending_owner(device_owner) and device_owner != main:
                # 這台裝置原本的匿名資料安全併進主帳號；它的舊憑證一併作廢，
                # **不**改綁到主帳號。
                db.absorb_owner(device_owner, into=main, now=now)
            elif credential is not None and credential["bound"]:
                # 已經是主帳號的裝置重新登入：舊憑證作廢，換一顆新的（輪替）。
                db.delete_browser_identity(credential["token"], reason="rotated")
            token = secrets.token_urlsafe(32)
            db.add_browser_identity(BrowserIdentity(
                token=token, owner_id=main, issued_at=now, last_seen_at=now,
                role=role.value))
        if credential is not None:
            # middleware 據此回寫 HttpOnly cookie 與 `X-OC-Credential`（前端
            # 存進本機副本）——兩份同時換成新憑證。
            credential.update(token=token, bound=True, state="bound", reason=None,
                              issue=True, echo=True)
        set_resolved_owner(main)
        set_resolved_role(role.value)
        return {"role": role.value}

    @app.post("/api/auth/login")
    def auth_login(body: AuthLoginRequest, request: Request) -> dict:
        """依序比對 `SUPERADMIN_PASSWORD` → `SUPERUSER_PASSWORD`
        （`secrets.compare_digest`，常數時間，避免時序側信道洩漏
        比對結果），命中即讓這台裝置登入主帳號（CROSS-DEVICE-ACCOUNT-001，
        見 `_login_main_account()`：換發一顆權限＝命中那一級的新憑證）；
        兩者都不中一律 401——回應本身不透露密碼欄位是空的、缺席、
        還是純粹打錯，也不透露環境變數有沒有設定，三種情況對外
        觀察不到差異（fail-closed，同 `require_role()` 精神）。
        回應只有角色名稱，**絕不回傳 token 本身或密碼**。

        SW-10（#340，Owner 真機驗收）：兩側都先 `.strip()` 再比對——
        真機驗收回報 Super User／Super Admin 兩組密碼皆顯示
        unauthorized，追查後這是**唯二**能在不觸碰／不記錄任何真實
        密碼明文的前提下、僅憑程式碼審閱就能確認並修正的成因之一
        （CLAUDE.md 規則 5：絕不揭露、要求、記錄、複製或測試真實明文
        密碼／密鑰）：部署平台的環境變數設定介面（例如透過 CLI／CI
        腳本寫入、或從別處複製貼上）很容易在值的尾端多帶一個換行字元
        或空白，`secrets.compare_digest()` 是逐位元組精確比對，任一側
        多一個看不見的字元就整把比對失敗、且從外部觀察不出差異（這正是
        它的 fail-closed 設計刻意的行為，不會印出「差在哪裡」）。
        `.strip()` 只影響頭尾空白／換行，不影響密碼本身的可辨識字元，
        對真正的密碼沒有實質風險，但能修正這一類極常見的部署期
        踩坑。另一個成因（環境變數在目前這個 preview 部署的 scope
        設定，例如 Vercel 專案設定裡只勾了 Production 卻沒勾 Preview）
        不是程式碼能修的——已回報 Owner 另外確認部署平台設定，不在
        這裡假裝修好。"""
        # SECURITY-FIX-02：來源層的高速猜密碼防護——每個來源（HMAC key，
        # 不是 IP）各自計數，每次嘗試都算。刻意**沒有**全站或帳號層級
        # 的鎖定：那會讓攻擊者可以故意讓 Owner 登不進去；這裡被擋的只有
        # 那個來源本身。secret 沒設時這一層跟 source burst 一起停用。
        login_source = _request_source_key(request)
        if login_source is not None:
            per_min, per_hour = _effective_login_limits
            login_buckets = _buckets("login", login_source, _clock(),
                                     (abuse_control.MINUTE, per_min),
                                     (abuse_control.HOUR, per_hour))
            if login_buckets and _db().rate_limit_consume(login_buckets) is not None:
                _record_metric("login_rate_limit_block_count", ny_today())
                raise HTTPException(status_code=429,
                                    detail="登入嘗試太頻繁，請稍後再試")
        role: superuser.Role | None = None
        submitted = body.password.strip()
        # AUTH-P1-FIX-001（PR #344 Codex review P1）：設定值先 normalize、
        # 再判斷有沒有設定。舊寫法的 truthy 檢查做在 strip 之前——設定值
        # 整串只有空白（例如不小心存成一個換行字元）時檢查會過，strip 後
        # 卻是空字串，配上同樣 strip 成空字串的空密碼提交，
        # `compare_digest("", "")` 為真，直接拿到該角色。normalize 後為
        # 空字串一律視同「未設定」，不參與比對，跟兩把都沒設定時的
        # fail-closed 行為一致。只在這裡 normalize，不改寫
        # `_effective_*_password` 本身（secret redaction 清單另外在用）。
        superadmin_secret = (_effective_superadmin_password or "").strip()
        superuser_secret = (_effective_superuser_password or "").strip()
        if superadmin_secret and secrets.compare_digest(
                submitted, superadmin_secret):
            role = superuser.Role.SUPERADMIN
        elif superuser_secret and secrets.compare_digest(
                submitted, superuser_secret):
            role = superuser.Role.SUPERUSER
        if role is None:
            raise HTTPException(status_code=401, detail="unauthorized")

        if _uses_cookie_identity:
            return _login_main_account(role)
        owner = _persistent_owner()
        current = superuser.current_role()
        granted = role if role > current else current
        if granted != current:
            _db().set_owner_role(owner, granted.value)
        set_resolved_role(granted.value)
        return {"role": granted.value}

    @app.post("/api/auth/reset-role")
    def auth_reset_role() -> dict:
        """明確的權限重設——全站唯一會把權限降回 Normal 的路徑。還沒有 user
        （首訪）或本來就是 Normal 時什麼都不寫，一律回 200。

        CROSS-DEVICE-ACCOUNT-001：這台裝置若登入的是主帳號，重設＝**登出**：
        作廢這顆裝置憑證、換成一顆還沒綁定的新憑證，這台裝置回到全新的匿名
        Normal User；主帳號、它的劇本與其他裝置都不受影響。不是主帳號的特權
        憑證（舊版遺留）只把這顆憑證降回 Normal。"""
        normal = superuser.Role.NORMAL.value
        if superuser.current_role() == superuser.Role.NORMAL:
            return {"role": normal}
        owner = identity_resolver()
        credential = _current_credential.get()
        if not _uses_cookie_identity or credential is None:
            _db().set_owner_role(owner, normal)
            set_resolved_role(normal)
            return {"role": normal}
        if _is_main_account(owner):
            _db().delete_browser_identity(credential["token"], reason="logged_out")
            credential.update(token=secrets.token_urlsafe(32), bound=False,
                              state="none", issue=True, echo=True)
            set_resolved_owner(pending_owner_placeholder())
            set_resolved_role(normal)
            return {"role": normal}
        _db().set_credential_role(credential["token"], None)
        # owner 層級的舊權限標記也拿掉，冷啟動的回填才不會把它又補回來。
        _db().set_owner_role(owner, normal)
        set_resolved_role(normal)
        return {"role": normal}

    @app.get("/api/auth/status")
    def auth_status() -> dict:
        """無條件 200——這個 user 現在的權限（還沒有 user 就是 normal）。
        只讀、不建立 user；回應只有權限名稱，不含任何憑證或密碼資訊。前端
        判斷要不要顯示 SU／SA 專屬介面的唯一真相來源。"""
        return {"role": superuser.current_role().value}

    # ---------- Super Admin system/admin operations（PB-10／#301，
    # AUTH-03／#310 起改由 `require_role(minimum=SUPERADMIN)` 守門，
    # 取代已退役的 `ADMIN_SECRET`） ----------
    #
    # PB-09（#298）v3 correction 正式落地：這一層是 Normal User 完整
    # 權限超集合，v2 版「不得任意瀏覽個別使用者資料／不得刪除他人
    # 資料」的限制已被 Owner 裁示撤回（見票面 §1）。這裡是全站唯一
    # 一組讓 `owner_id` 出現在 HTTP 回應 body 裡的端點——刻意、明確、
    # 獨立於一般使用者路徑（`_require()` chokepoint 完全不參與這裡的
    # 任何一個 handler，跨 owner 讀寫一律明確傳入目標 `owner_id`，
    # 見票面 §8 constraint）。

    def _require_owner_confirmation(confirm: str, target: str) -> None:
        if confirm != target:
            raise HTTPException(
                status_code=400,
                detail="二次確認不符：confirm_owner_id 必須等於目標 "
                       "owner_id，操作已取消")

    @app.get("/api/superuser/owners")
    def superuser_list_owners(request: Request) -> list[dict]:
        """跨 owner 檢視第一步：列出全部使用者／owner 資訊。既有
        `test_scale06_ownership_expand.py::test_owner_id_never_
        appears_in_any_http_response_body` 只涵蓋一般使用者路徑
        （清單／詳細頁／建立／events／diagnostics）——這裡是新增、
        獨立、被軸二守門的例外，不與那條既有斷言衝突。

        純瀏覽，不強制二次確認、不記 audit（票面 §3「純瀏覽不強制」
        條款下的明確選擇：列出全部 owner 是最低風險的瀏覽動作，
        逐次記錄只會製造噪音、不會提升任何實質可稽核性）。"""
        superuser.require_role(superuser.Role.SUPERADMIN)
        return [dataclasses.asdict(o) for o in _db().list_owners()]

    @app.get("/api/superuser/owners/{owner_id}/scenarios")
    def superuser_list_owner_scenarios(
            owner_id: str, request: Request,
            include_archived: bool = False) -> list[dict]:
        """跨 owner 檢視第二步：某個 owner 名下的劇本清單。**明確傳入
        目標 `owner_id`**（票面 §8：不得靠傳 `None` 繞過 `require_
        owner()` 的 fail-closed 行為）——這不是走 `identity_
        resolver()`，Super Admin 檢視的是別人的資料，不是自己的。"""
        superuser.require_role(superuser.Role.SUPERADMIN)
        summaries = _db().latest_summaries(owner=owner_id)
        today = ny_today()
        scenarios = _db().list_scenarios(
            owner=owner_id, include_archived=include_archived)
        enabled = _enabled_families()
        return [_card(sc, today, summaries.get(sc.id), enabled)
                for sc in scenarios]

    @app.get("/api/superuser/owners/{owner_id}/scenarios/{scenario_id}")
    def superuser_get_owner_scenario(
            owner_id: str, scenario_id: str, request: Request) -> dict:
        """跨 owner 檢視第三步：單一劇本的完整內容——與一般使用者
        `GET /api/scenarios/{id}` 同一份投影（`store.project_for_
        detail()`），刻意重用同一個序列化函式：Super Admin 看到的形狀
        與該 owner 自己看到的一致，不是另外發明一種精簡格式。"""
        superuser.require_role(superuser.Role.SUPERADMIN)
        sc = _db().get_scenario(scenario_id, owner=owner_id)
        if sc is None:
            raise HTTPException(status_code=404,
                                detail=f"劇本不存在：{scenario_id}")
        latest = _db().latest_result(scenario_id, owner=owner_id)
        enabled = _enabled_families()
        return {**_card(sc, ny_today(), latest, enabled),
                "latest_result": (store.project_for_detail(latest.view)
                                  if latest else None)}

    @app.post("/api/superuser/owners/{owner_id}/delete")
    def superuser_delete_owner(owner_id: str,
                               body: SuperUserDeleteOwnerRequest,
                               request: Request) -> dict:
        """高風險操作：刪除單一 owner 全部資料（票面 §3 第一項）。
        呼叫 PB-04（#296）既有的 `delete_owner()` 原語——不重寫第二份
        可能漂移的清除邏輯。二次確認＋audit trail 兩者皆為硬性要求。
        """
        superuser.require_role(superuser.Role.SUPERADMIN)
        _require_owner_confirmation(body.confirm_owner_id, owner_id)
        # IRI-06：主帳號是全部裝置共用的那一個，從任何入口都不能整個刪掉
        # （自助刪除 `/api/me` 同一條邊界）。protected 仍可走單筆刪除（既有設計：
        # 批次擋 protected，單筆是刻意的例外）。
        if _is_main_account(owner_id):
            raise HTTPException(status_code=409,
                                detail="這是主帳號，不能刪除；操作已取消")
        counts = _db().delete_owner(owner_id, reason="admin_deleted")
        _record_audit("delete_owner", target_owner_id=owner_id,
                      detail={"deleted_rows": counts})
        return {"deleted": True, "counts": counts}

    @app.post("/api/superuser/owners/batch-delete")
    def superuser_batch_delete_owners(
            body: SuperUserBatchDeleteOwnersRequest, request: Request) -> dict:
        """高風險操作：批次刪除（票面 §3 第二項，與單筆刪除分開列出的
        獨立高風險項）。確認清單必須與目標清單**逐一相同**（集合
        比對，不要求順序一致）——不接受「確認了其中幾個就放行全部」
        這種部分確認。每個 owner 各自呼叫一次 `delete_owner()`、各自
        留一筆 audit 紀錄（保持「一筆紀錄對應一個目標」的既有粒度，
        不因為是批次操作就把多個目標塞進同一筆看不出各自結果的
        紀錄）。

        CLAUDE-BETA-LAUNCH-FINAL-001：整批包在同一個交易裡（任何一筆刪除
        或 audit 寫入失敗 → 全部 rollback，不留「刪了一半」），而且
        **protected owner 不能被批次刪除**——清單裡只要有一個 protected
        就整批 409、零寫入（要刪 protected owner 必須先取消 protected，
        或走單筆刪除）。"""
        superuser.require_role(superuser.Role.SUPERADMIN)
        if set(body.confirm_owner_ids) != set(body.owner_ids):
            raise HTTPException(
                status_code=400,
                detail="二次確認不符：confirm_owner_ids 必須等於 "
                       "owner_ids，操作已取消")
        targets = list(dict.fromkeys(body.owner_ids))
        results: dict[str, dict[str, int]] = {}
        with _db().transaction():
            # 鎖住目標 owner 列到交易結束（Codex P2，PR #351）：檢查完之後
            # 別人才能改 protected 旗標，不會「剛被設成 protected 卻照刪」。
            protected = [o.owner_id for o in _db().lock_owners(targets) if o.protected]
            if protected:
                raise HTTPException(
                    status_code=409,
                    detail=f"protected owner 不能批次刪除（{len(protected)} 個），"
                           "操作已取消")
            # IRI-06：主帳號即使被取消 protected 也不能被批次刪掉。
            if any(_is_main_account(oid) for oid in targets):
                raise HTTPException(status_code=409,
                                    detail="清單含主帳號，不能批次刪除；操作已取消")
            for oid in targets:
                counts = _db().delete_owner(oid, reason="admin_deleted")
                results[oid] = counts
                _record_audit("batch_delete_owner", target_owner_id=oid,
                              detail={"deleted_rows": counts})
        return {"deleted": targets, "counts": results}

    @app.post("/api/superuser/reset-beta-data")
    def superuser_reset_beta_data(body: SuperAdminResetBetaRequest,
                                  request: Request) -> dict:
        """CLAUDE-BETA-LAUNCH-FINAL-001：封測一鍵清場（Danger Zone）。
        語意全部在 canonical 的 `Storage.reset_beta_data()`，這裡只負責
        授權、確認字與 audit；reset 和 audit 在**同一個交易**裡，audit
        寫不進去就整批 rollback（不會有「清掉了卻沒留紀錄」）。

        今天的 `chain_fetch_count` 刻意保留：它是 global vendor fuse 唯一
        的真相來源（`vendor_fuse.today_chain_fetch_count()`），清掉等於
        把今天的 vendor 預算歸零。回應只有各表列數，沒有任何 owner_id
        或 credential。"""
        superuser.require_role(superuser.Role.SUPERADMIN)
        if body.confirm != BETA_RESET_CONFIRM_PHRASE:
            raise HTTPException(
                status_code=400,
                detail=f"確認字不符：請輸入「{BETA_RESET_CONFIRM_PHRASE}」，"
                       "操作已取消")
        with _db().transaction():
            counts = _db().reset_beta_data(
                keep_metrics=[("chain_fetch_count", ny_today().isoformat())])
            _record_audit("reset_beta_data", target_owner_id=None,
                          detail={"deleted_rows": counts})
        return {"reset": True, "counts": counts}

    @app.get("/api/strategy-policy")
    def get_strategy_policy() -> dict:
        """全域策略政策（V3.1-T1／#421）：策略目錄＋目前啟用的 family。所有角色
        都能讀（建立表單、機會設定、排行榜的可選清單都從這裡取，前端不自己寫
        一份）；只有 Super Admin 能改。"""
        entry = _db().get_system_setting(strategy_policy.SETTING_KEY)
        enabled = strategy_policy.effective(entry["value"] if entry else None)
        return {"catalog": strategy_policy.catalog(), "enabled": list(enabled),
                "default": list(strategy_policy.DEFAULT_ENABLED),
                "updated_at": entry["updated_at"] if entry else None}

    @app.put("/api/superuser/strategy-policy")
    def put_strategy_policy(body: StrategyPolicyRequest) -> dict:
        """Super Admin 設定全站可用的策略類型。只是儲存設定：0 次上游請求、
        0 次重新分析；既有結果在讀取時依新政策過濾，資料不刪。鎖定的類型
        （Butterfly）不能啟用。"""
        superuser.require_role(superuser.Role.SUPERADMIN)
        try:
            enabled = strategy_policy.validate(body.enabled)
        except strategy_policy.PolicyError as e:
            raise HTTPException(status_code=422, detail=str(e)) from e
        _db().set_system_setting(strategy_policy.SETTING_KEY, list(enabled),
                                 now=now_utc_iso())
        _record_audit("set_strategy_policy", target_owner_id=None,
                      detail={"enabled": list(enabled)})
        return get_strategy_policy()

    @app.get("/api/superuser/job-runs")
    def superuser_job_runs(request: Request, limit: int = 20, job: str | None = None,
                           trigger: str | None = None) -> dict:
        """最近的執行紀錄與今日 CPU 帳（V3.1-T5／#422）。SU／SA 可讀；唯讀。
        沒有任何使用者資料。`cpu_*` 都是程式測得 CPU（process_time），不是
        Vercel 計費用量。"""
        superuser.require_role(superuser.Role.SUPERUSER)
        limit = max(1, min(limit, 200))
        if job is not None and job not in job_runs.JOBS:
            raise HTTPException(status_code=400, detail=f"不認得的 job：{job}")
        if trigger is not None and trigger not in job_runs.TRIGGERS:
            raise HTTPException(status_code=400, detail=f"不認得的 trigger：{trigger}")
        return {"runs": [job_runs.run_json(r) for r in
                         _db().list_job_runs(limit=limit, job=job, trigger=trigger)],
                "cpu_today": _job_gate.ledger()}

    @app.put("/api/superuser/owners/{owner_id}/protected")
    def superuser_set_protected(owner_id: str,
                                body: SuperUserSetProtectedRequest,
                                request: Request) -> dict:
        """高風險操作：runtime 設定／取消 `protected` 旗標（票面 §3
        第四項）。owner 不存在時回 404——與 `set_owner_protected()`
        本身「不存在就安靜地什麼都不做」的既有寫入端行為不同，這裡是
        Super Admin 主動操作的端點，應該誠實回報「你要改的東西不存在」
        而不是假裝成功。"""
        superuser.require_role(superuser.Role.SUPERADMIN)
        _require_owner_confirmation(body.confirm_owner_id, owner_id)
        if _db().get_owner(owner_id) is None:
            raise HTTPException(status_code=404,
                                detail=f"owner 不存在：{owner_id}")
        _db().set_owner_protected(owner_id, body.protected)
        _record_audit("set_owner_protected", target_owner_id=owner_id,
                      detail={"protected": body.protected})
        return {"owner_id": owner_id, "protected": body.protected}

    @app.get("/api/superuser/audit-log")
    def superuser_get_audit_log(request: Request, limit: int = 200) -> list[dict]:
        """audit trail 本身的查閱端點，Super Admin 專用。純瀏覽，
        不另外對「查閱 audit log」這件事本身再記一筆 audit——避免
        自我指涉的無限累積；查閱行為本身風險極低，記錄它不會提升
        任何實質可稽核性（票面 §3「純瀏覽不強制」條款下的另一個明確
        選擇）。"""
        superuser.require_role(superuser.Role.SUPERADMIN)
        # SECURITY（#345 B-4）：比照 `/api/diagnostics` 夾住範圍——負值或
        # 超大值不會變成 500 或一次撈整張表。
        clamped = max(1, min(limit, _AUDIT_LOG_MAX_LIMIT))
        return [dataclasses.asdict(e)
                for e in _db().list_audit_events(limit=clamped)]

    def _feedback_owner_hint(owner_id: str | None) -> str | None:
        """inbox 只顯示 owner_id 的前 6 碼——夠 Super Admin 看出「同一個人
        送了好幾則」，又不把完整 owner_id 攤在畫面上。"""
        return None if owner_id is None else owner_id[:6] + "…"

    @app.get("/api/superuser/feedback")
    def superuser_list_feedback(request: Request, limit: int = 100) -> list[dict]:
        """CLAUDE-BETA-LAUNCH-FINAL-001：Super Admin 的意見回饋 inbox，最新在
        最上。純瀏覽，不記 audit（同 audit-log 端點的理由）。"""
        superuser.require_role(superuser.Role.SUPERADMIN)
        clamped = max(1, min(limit, _FEEDBACK_LIST_MAX_LIMIT))
        return [{"feedback_id": f.feedback_id, "display_name": f.display_name,
                 "content": f.content, "created_at": f.created_at,
                 "owner_hint": _feedback_owner_hint(f.owner_id)}
                for f in _db().list_feedback(limit=clamped)]

    # ---------- Application diagnostics（DG-02／#145） ----------

    @app.get("/api/diagnostics")
    def list_diagnostics(limit: int = 50) -> list[dict]:
        """近期 diagnostic events，最新在最上。`limit` 夾在
        `[1, diagnostics.RETENTION_LIMIT]`——查得到的最多就是留著的
        那些，沒有 pagination、沒有搜尋。"""
        clamped = max(1, min(limit, diagnostics.RETENTION_LIMIT))
        return [_diagnostic_json(e)
               for e in _db().list_diagnostics(limit=clamped,
                                               owner=identity_resolver())]

    @app.delete("/api/diagnostics")
    def clear_diagnostics() -> dict:
        """清空這個 owner 名下的診斷事件，回傳清掉的筆數（SCALE-11：
        過去無條件清空全部 owner 的資料）。"""
        return {"cleared": _db().clear_diagnostics(owner=identity_resolver())}

    # ---------- 意見回饋（CLAUDE-BETA-LAUNCH-FINAL-001） ----------

    @app.post("/api/feedback", status_code=201)
    def submit_feedback(body: FeedbackRequest, request: Request) -> dict:
        """任何人都能送（含沒登入的 Normal User）。記下這個瀏覽器**已經
        綁定**的 owner；還沒綁定的新訪客記 `None`——刻意不呼叫
        `materialize_owner()`：只填一張回饋不該製造一個 ghost owner。

        輕量防灌沿用既有 rate-limit primitive：per source（HMAC，secret
        沒設時停用）、per 已綁定 owner、再加一條全站每小時上限。回應不帶
        任何 owner 資訊。"""
        owner = identity_resolver()
        owner_id = None if is_pending_owner(owner) else owner
        now = _clock()
        buckets = _buckets("feedback_global", "all", now,
                           (ac.HOUR, ac.FEEDBACK_GLOBAL_PER_HOUR))
        source = _request_source_key(request)
        if source is not None:
            buckets += _buckets("feedback_source", source, now,
                                (ac.MINUTE, ac.FEEDBACK_PER_MINUTE),
                                (ac.HOUR, ac.FEEDBACK_PER_HOUR))
        if owner_id is not None:
            buckets += _buckets("feedback_owner", owner_id, now,
                                (ac.MINUTE, ac.FEEDBACK_PER_MINUTE),
                                (ac.HOUR, ac.FEEDBACK_PER_HOUR))
        if _db().rate_limit_consume(buckets) is not None:
            raise HTTPException(status_code=429,
                                detail="送出太頻繁，請稍後再試")
        _db().add_feedback(Feedback(
            feedback_id=str(uuid.uuid4()), display_name=body.display_name,
            content=body.content, created_at=now_utc_iso(), owner_id=owner_id))
        return {"ok": True}

    # ---------- 自助刪除（PB-04／#296，Anonymous Public Beta） ----------

    @app.delete("/api/me", status_code=204)
    def delete_my_data() -> None:
        """Normal User 對**自己**的操作——立即執行，跳過 PB-08
        （閒置清理排程）的 Abandoned／Grace Period 判斷：那套語意服務
        「使用者忘記了、系統代為清理」，這裡是使用者主動明確要求刪除，
        不需要緩衝期。

        `owner_id` 完全來自 `identity_resolver()`（middleware 已對
        這次 request 解析出的身份），**不接受任何呼叫端傳入的
        owner_id 參數**——硬性安全邊界：這個端點如果接受任意 owner_id，
        就會變成任何人都能刪除別人資料的漏洞（PB-04 §10）。

        IRI-04：刪除後這顆憑證進墓碑（`self_deleted`），回應立刻把兩腿都
        換成一顆全新、還沒綁定的憑證（跟登出主帳號同一套做法）——瀏覽器
        不會帶著一顆已作廢的 token 繼續走，下一次寫入是乾淨的首訪
        （`none`）；回應也不再說「已綁定」，前端據此重置分頁快取。

        CROSS-DEVICE-ACCOUNT-001：主帳號是很多台裝置共用的那一個帳號，不能
        從某一台裝置的「刪除我的資料」整個刪掉——一律 409，什麼都不刪。"""
        owner = identity_resolver()
        if _is_main_account(owner):
            raise HTTPException(
                status_code=409,
                detail="這是主帳號，不能在這裡刪除；如果只是要讓這台裝置離開"
                       "主帳號，請到「登入」按「重設為 Normal User」")
        _db().delete_owner(owner, reason="self_deleted")
        credential = _current_credential.get()
        if credential is not None and credential["bound"]:
            credential.update(token=secrets.token_urlsafe(32), bound=False,
                              state="none", reason=None, issue=True, echo=True)
            set_resolved_owner(pending_owner_placeholder())

    # ---------- OG-05（#324）：唯讀使用量摘要 ----------

    @app.get("/api/me/usage-summary")
    def my_usage_summary(request: Request) -> dict:
        """劇本庫頁首 stats strip 要的「我自己」用量摘要——數字全部由
        後端一次給、前端零推算（票面明文）。

        `owner_id` 一律來自 `identity_resolver()`，跟上面刪除自己資料
        那個既有端點（`/api/me`）同一條安全邊界（不接受呼叫端傳入的
        owner_id）；這是一般
        owner-scoped 端點（不在 `_OWNER_EXEMPT_PREFIXES`／`_OWNER_
        EXEMPT_EXACT` 清單裡），缺 cookie 時走既有 PB-02 lazy-creation
        規則，不需要特殊處理。**純讀取，不呼叫 `_touch_activity()`**——
        查看自己的用量不算真人操作，不得推進 `last_activity_at`（票面
        AC 明文、測試鎖住）；`Storage.get_owner()` 本身也是純讀取
        （見其 docstring），這裡沒有任何寫入路徑。

        `active_scenarios`：跟 `create_scenario()` 額度檢查同一個算法
        （預設排除已封存）——不是另外發明一個「什麼算 active」的定義。

        `max_active_scenarios`：直接讀 `_effective_max_active_scenarios`
        這個既有 closure 變數——跟 `create_scenario()` 實際用來擋人的
        **同一份**數字（票面 AC：「端點對 quota 設定值的來源與既有
        create 閘門是同一份」），不是自己重讀一次環境變數算出可能兜
        不起來的第二份答案。`<=0`＝停用，誠實回 `None`（不是一個沒有
        意義的 0 或負數）。

        `quota_exempt`：AUTH-05（#312）豁免規則 `role >= Role.
        SUPERUSER`——沿用 `create_scenario()` 既有豁免檢查本身「不與
        任何其他角色豁免共用判斷式或工具函式」的既有紀律，這裡是那個
        檢查的**回報**，不是另外發明一次判斷。

        SW-10（#340，Owner 真機驗收）：原本這裡還有 `refresh_min_
        interval_minutes`／`throttle_exempt` 兩個回應欄位——那是
        PB-05 節流的設定值與豁免旗標，節流本身已經整段移除，這兩個
        欄位不再有意義，一併從回應刪除。取而代之的是 `best_return`
        這組欄位（Artifact A 首頁 stats 板第二格「最佳劇本報酬」要的
        資料），跟 `active_scenarios` 共用同一次 `list_scenarios()`／
        `latest_summaries()` 查詢結果，不是為了這一格新增第二次
        owner-scoped 全表掃描；數字全部由後端一次給、前端零推算
        （沿用本端點自己的既有原則）。從未成功分析過任何劇本時全部
        回 `None`（不是 0 或假造一個劇本）。
        """
        owner = identity_resolver()
        role = superuser.current_role()
        owner_row = _db().get_owner(owner)
        scenarios = _db().list_scenarios(owner=owner)
        summaries = _db().latest_summaries(owner=owner)
        best_scenario: Scenario | None = None
        best_return: float | None = None
        for sc in scenarios:
            summary = summaries.get(sc.id)
            if summary is None or summary.best_return is None:
                continue
            if best_return is None or summary.best_return > best_return:
                best_return = summary.best_return
                best_scenario = sc
        best_representative = (
            summaries[best_scenario.id].representative_candidate
            if best_scenario is not None else None)
        return {
            "active_scenarios": len(scenarios),
            # IRI-04：讀取端的身分狀態（跟回應 header 同一個值），讓前端能分
            # 「還沒有劇本」與「這個瀏覽器以前的身分已不在」；後者附墓碑原因。
            "identity": _identity_state()[0],
            "identity_reason": _identity_state()[1],
            "max_active_scenarios": (
                _effective_max_active_scenarios
                if _effective_max_active_scenarios > 0 else None),
            "quota_exempt": role >= superuser.Role.SUPERUSER,
            "last_activity_at": owner_row.last_activity_at if owner_row else None,
            "best_return": best_return,
            "best_return_symbol":
                best_scenario.symbol if best_scenario is not None else None,
            "best_return_strategy":
                best_representative["strategy"] if best_representative else None,
            "best_return_target_month":
                best_scenario.target_month if best_scenario is not None else None,
        }

    # ---------- 一次性分析：已退休的公開端點，只剩內部 seam ----------
    #
    # SECURITY-FIX-01：`POST /api/analyze`（V1 遺留）已經移除——前端從
    # V3 起就不再呼叫它，但它一直是一條不用建劇本、不受劇本額度限制、
    # 任意 symbol 就打一次上游的公開攻擊面。
    #
    # 「引擎對某組參數算出來的完整 view」本身仍然有用：前端共用的契約
    # 樣本（`contracts/*.json`，`scripts/gen_contract_sample.py`）與
    # 一批引擎契約測試都靠它。所以留一個**不掛任何路由**的內部入口，
    # 只能從 process 內（測試、產樣本腳本）呼叫，HTTP 碰不到。
    def _analyze_request(body: dict) -> dict:
        req = AnalyzeRequest(**body)
        view, _snapshot = _analyze(
            scenario_id=_ADHOC_SCENARIO_ID, symbol=req.symbol,
            target_price=req.target_price, target_month=req.target_month,
            strategies=tuple(req.strategies),
            # 沒有掛任何路由的內部 seam（契約樣本與引擎契約測試用）：不是產品
            # 入口，仍可算 Butterfly 這類被停用的策略，HTTP 碰不到它。
            apply_policy=False)
        return view

    app.state.analyze_request = _analyze_request

    # ---------- 劇本 ----------

    @app.post("/api/scenarios", status_code=201)
    def create_scenario(req: CreateScenarioRequest, request: Request) -> dict:
        return _create_scenario(req)

    def _create_scenario(req: CreateScenarioRequest, *, origin: dict | None = None) -> dict:
        """建立劇本（一般建立與「從機會存成劇本」共用：額度、月份、策略政策同一套規則）。
        `origin`（V3.1-T12／#433）：機會原始推薦，唯讀、永久保存；不觸發任何抓取或分析。"""
        try:
            # 月級驗證（既有規則）：目標月已過完就拒絕——生下來就過期的
            # 劇本不該存在；當月仍允許。
            ensure_month_open(TargetMonth.from_key(req.target_month), ny_today())
        except ParamError as e:
            raise HTTPException(status_code=400, detail=str(e)) from e

        # PB-05（#297）：per-owner 額度——只算**未封存**劇本（`list_
        # scenarios()` 預設 `include_archived=False`，封存本就是使用者
        # 主動整理，不該倒扣額度）。`<=0` 是停用語意，直接跳過整段檢查
        # 不必為此多查一次 storage。事實陳述、非評價字眼（facts-only），
        # 沿用既有 `ScenarioExists` 409＋純字串 detail 的既有慣例，不是
        # 刷新失敗那種 `{stage, message}` 分層格式——這裡是建立失敗，
        # 不是刷新失敗。
        #
        # AUTH-05（#312）：Super User／Super Admin 豁免這道額度——判斷點
        # 就緊鄰這個既有檢查本身，不與任何其他角色豁免共用判斷式或工具
        # 函式（票面明確警告：絕不得意外波及 `vendor_fuse.tripped()`，
        # 那條檢查對三層角色一視同仁，PB-06 既有決策維持不變）。
        #
        # SECURITY-FIX-01：建立劇本是第一個真正需要持久化 owner 的動作
        # ——匿名 owner 在這裡（而不是第一次讀取時）才被建立。
        owner = _persistent_owner()
        role = superuser.current_role()
        if role < superuser.Role.SUPERUSER and _effective_max_active_scenarios > 0:
            active_count = len(_db().list_scenarios(owner=owner))
            if active_count >= _effective_max_active_scenarios:
                raise HTTPException(
                    status_code=409,
                    detail=(f"目前有 {active_count} 個進行中劇本，已達上限"
                            f"（{_effective_max_active_scenarios} 個）。"
                            "請先封存或刪除既有劇本後再建立新的。"))

        ts = now_utc_iso()
        # T10（#227，Initial V2 spec #217）：使用者第一次可以自己決定
        # 要看哪幾類策略——`_MVP_STRATEGIES` 這個寫死的預設值退場，
        # 改存使用者實際勾選的 family 集合（`normalize_families()` 去重
        # 保序，pydantic `Literal[FAMILIES]` 已經擋掉白名單外的字串）。
        _policy_refuse(req.strategies, _enabled_families())
        sc = Scenario(id=uuid.uuid4().hex[:12], symbol=canonical_symbol(req.symbol),
                      direction=_MVP_DIRECTION, target_price=req.target_price,
                      target_month=req.target_month, notes=req.notes,
                      strategies=normalize_families(tuple(req.strategies)),
                      created_at=ts,
                      best_price=req.best_price, worst_price=req.worst_price,
                      owner_id=owner, origin=origin)
        try:
            _db().create_scenario(sc)
        except ScenarioExists as e:   # 48-bit 隨機 id，實務上碰不到；不留 500 的縫
            raise HTTPException(status_code=409, detail=str(e)) from e
        _db().append_event(ts=ts, scenario_id=sc.id,
                           event="SCENARIO_CREATED", payload=_scenario_json(sc),
                           owner_id=owner)
        _touch_activity(owner)  # PB-08（#300）：建立劇本＝真人明確操作
        # 回傳與清單同一個形狀（含 timing、尚未分析故摘要欄位皆為 None），
        # 客戶端才不必為「剛建立的」與「列出來的」維護兩種型別。
        return _row_json(sc, ny_today(), analyzed_at=None, best_return=None,
                         representative_candidate=None, spot=None,
                         family_eligibility=None, enabled=_enabled_families(),
                         analysis_state=refresh_rules.MISSING)

    @app.patch("/api/scenarios/{scenario_id}")
    def edit_scenario(scenario_id: str, req: EditScenarioRequest) -> dict:
        """編輯劇本的 thesis 欄位（#132）。

        **同一個 id**——不是刪除＋重建。重建會讓所有以 scenario_id 為鍵的
        東西變成孤兒，而使用者只是改了個目標價。標的與建立時間原樣帶回。

        **只儲存設定**（V3.1-T0／#430，取代 #132 的「thesis 變了就清掉舊結果」）：
        不呼叫上游、不呼叫引擎、不清結果。目標價餵進 baseline_return、目標月決定
        選哪些到期日，兩者一改，舊結果的每個數字都是對著另一個問題算出來的——所以
        它不能被當成目前結果：讀取時 `refresh_rules.analysis_state()` 判成
        `stale_params`，卡片清掉 headline、舊結果只放在 `previous_result`。歷史
        結果不刪。

        **V3.4-C（#454）：影響計算的參數實際改變＝新的分析需求。** 回應多一個 `reanalysis`：
        `needed`（是否要自動重新分析一次）與 `reason`。判斷只在這裡（`refresh_rules.
        calc_params_changed`，單一來源）；實際分析由前端立刻呼叫既有的單筆刷新端點（與新增劇本的分析
        同一條路徑、同一份預算守門）。這個端點本身仍然 0 上游、0 引擎。只改備註、儲存未改變的參數、
        存的策略全被停用（沒有東西可算）→ `needed=False`。
        """
        sc = _require(scenario_id)
        # ARCH-REVIEW-001（#343）：垃圾桶劇本硬擋，跟 `refresh_scenario()`
        # 同一條理由——「使用者主動丟掉的，任何背景動作都不該再發生」。
        # 在這之前這個端點是這條規則唯一的缺口：`refresh` 擋（409）、
        # `delete` 要求必須已在垃圾桶，只有 `edit` 不看 `archived_at`，
        # 而它在 thesis 改變時會 `clear_results()` 並寫一筆
        # `SCENARIO_EDITED`——等於對一個已丟棄的劇本改狀態、留紀錄。
        # 現行前端走不到這條路（`TrashView` 沒有編輯入口），所以這是
        # 補一個 API 層的一致性缺口，不是修一個使用者看得到的行為。
        # 沿用 `refresh_scenario()` 的 `_fail("archived", 409, ...)` 分層
        # 形狀而非純字串，讓前端能用既有的 `failureLabel` 分辨原因。
        if sc.archived_at is not None:
            raise _fail("archived", 409, f"劇本已在垃圾桶，無法編輯：{scenario_id}")
        try:
            ensure_month_open(TargetMonth.from_key(req.target_month), ny_today())
        except ParamError as e:
            raise HTTPException(status_code=400, detail=str(e)) from e

        # T10（#227）：編輯表單永遠送出目前完整的 family 勾選集合，
        # 正規化去重保序後直接覆蓋——不是差異合併。
        try:
            new_strategies = strategy_policy.merge_edit(
                requested=req.strategies, stored=sc.strategies,
                enabled=_enabled_families())
        except strategy_policy.PolicyError as e:
            raise HTTPException(status_code=422, detail=str(e)) from e
        updated = dataclasses.replace(
            sc, target_price=req.target_price, target_month=req.target_month,
            notes=req.notes, best_price=req.best_price,
            worst_price=req.worst_price, strategies=new_strategies)
        owner = identity_resolver()
        _db().update_scenario(updated, owner=owner)
        # V3.1-T0（#430）：編輯只儲存設定——不呼叫上游、不呼叫引擎、**不清掉舊結果**
        # （#132 的 clear_results 已取消）。結果相對新設定的狀態在讀取時由
        # `refresh_rules.analysis_state()` 判斷（輸入不同就是 `stale_params`），
        # 卡片與詳細頁因此顯示「參數已修改，待重新分析」，舊結果只出現在標示「舊參數
        # 結果」的區塊；使用者按單筆「刷新」才重算，成功後回到 `current`。沒有任何
        # 結果的劇本被編輯：只存設定，維持 `missing`，不因編輯而補齊。
        ts = now_utc_iso()
        _db().append_event(ts=ts, scenario_id=scenario_id,
                           event="SCENARIO_EDITED",
                           payload=_scenario_json(updated),
                           owner_id=owner)
        _touch_activity(owner)  # PB-08（#300）：編輯劇本＝真人明確操作

        latest = _db().latest_result(scenario_id, owner=owner)
        enabled = _enabled_families()
        changed = refresh_rules.calc_params_changed(sc, updated, enabled)
        has_active = bool(strategy_policy.split_families(updated.strategies, enabled)[0])
        if not changed:
            reanalysis = {"needed": False,
                          "reason": "notes_only" if sc.notes != updated.notes else "no_change"}
        elif not has_active:
            reanalysis = {"needed": False, "reason": "strategies_disabled"}
        else:
            reanalysis = {"needed": True, "reason": "params_changed"}
        return {**_card(updated, ny_today(), latest, enabled), "reanalysis": reanalysis}

    @app.get("/api/scenarios")
    def list_scenarios(include_archived: bool = False) -> list[dict]:
        # 卡片要的兩個數字跟著清單一起回（V3／#51）：否則前端得為每張卡
        # 各打一次 detail，而 detail 會拖回整份 view（十萬字元等級）。
        # 沒跑過的劇本兩欄皆 None ＝ 卡片顯示「—」，不是 0。
        owner = identity_resolver()
        summaries = _db().latest_summaries(owner=owner)
        today = ny_today()          # 整份清單共用同一個「今天」
        scenarios = _db().list_scenarios(owner=owner, include_archived=include_archived)
        rows = []
        enabled = _enabled_families()
        for s in scenarios:
            rows.append(_card(s, today, summaries.get(s.id), enabled))
        return rows

    @app.get("/api/scenarios/{scenario_id}")
    def get_scenario(scenario_id: str) -> dict:
        sc = _require(scenario_id)
        latest = _db().latest_result(scenario_id, owner=identity_resolver())
        enabled = _enabled_families()
        # `best_return` 也要在——detail 少一個欄位的話，客戶端就沒辦法把
        # 同一個型別套用在清單列與詳細回應上（V5 的詳細頁會踩到）。
        # T13（#231，Initial V2）：回應走 `store.project_for_detail()`
        # 傳輸投影，不是落盤的那份原樣——儲存本身（`latest.view`）維持
        # 全保真，只有這個端點回給前端的那份瘦身。
        return {**_card(sc, ny_today(), latest, enabled),
                "latest_result": (store.project_for_detail(latest.view)
                                  if latest else None)}

    @app.post("/api/scenarios/{scenario_id}/archive")
    def archive_scenario(scenario_id: str) -> dict:
        _require(scenario_id)
        owner = identity_resolver()
        ts = now_utc_iso()
        # 重複封存回 False——對呼叫端而言結果相同（已經封存了），因此
        # 視為冪等成功，不當成錯誤。
        if _db().archive_scenario(scenario_id, owner=owner, ts=ts):
            _db().append_event(ts=ts, scenario_id=scenario_id,
                               event="SCENARIO_ARCHIVED", payload={},
                               owner_id=owner)
        # PB-08（#300）：封存＝真人明確操作——不論這次是否真的改變了
        # 儲存狀態（重複點擊也是使用者主動的動作，不是背景行為）。
        _touch_activity(owner)
        return {"archived": True}

    @app.post("/api/scenarios/{scenario_id}/restore")
    def restore_scenario(scenario_id: str) -> dict:
        """TR2（#89）：垃圾桶單筆還原——清空 `archived_at`，
        results／snapshots／events 不受影響（只是軟刪除的反向操作）。
        還原後 TR1（#88）的硬擋自然解除，不需要另外處理。批量還原不在
        這裡：前端沿用既有序列佇列模式，對選中的每個劇本各打一次這個
        端點（比照批次刷新／批次移入垃圾桶），不新增後端批次端點。

        重複呼叫（本來就不在垃圾桶）視為冪等成功，比照 `archive_
        scenario` 對重複封存的處理——不留一筆沒意義的事件。
        """
        _require(scenario_id)
        owner = identity_resolver()
        ts = now_utc_iso()
        if _db().restore_scenario(scenario_id, owner=owner, ts=ts):
            _db().append_event(ts=ts, scenario_id=scenario_id,
                               event="SCENARIO_RESTORED", payload={},
                               owner_id=owner)
        _touch_activity(owner)  # PB-08（#300）：還原＝真人明確操作
        return {"restored": True}

    @app.delete("/api/scenarios/{scenario_id}", status_code=204)
    def delete_scenario(scenario_id: str) -> Response:
        """TR3（#90）：永久刪除，cascade 清掉 results／snapshots／events
        （`Storage.delete_scenario` 的職責）。安全閘門：只允許刪除已
        封存的劇本，未封存的回 409——永久刪除必須先進垃圾桶，不能一步
        到位刪掉還在使用中的劇本。不留刪除事件——劇本本身連同它的
        events 一起沒了，繼續保留一筆「它被刪除了」的事件沒有意義。
        批量刪除不在這裡：前端沿用既有序列佇列模式，對選中的每個劇本
        各打一次這個端點，不新增後端批次端點。
        """
        sc = _require(scenario_id)
        # 純字串 detail（不是 `_fail()` 的 `{stage, message}` 分層形狀）：
        # 這不是刷新／分析的失敗分層概念（那組字彙專屬 `RefreshFailure`／
        # `failureLabel`），是這個端點自己的前置條件——沿用
        # `create_scenario` 對驗證錯誤同樣用純字串 `detail` 的既有寫法。
        if sc.archived_at is None:
            raise HTTPException(
                status_code=409,
                detail=f"劇本尚未移入垃圾桶，無法永久刪除：{scenario_id}")
        owner = identity_resolver()
        _db().delete_scenario(scenario_id, owner=owner)
        _touch_activity(owner)  # PB-08（#300）：刪除＝真人明確操作
        return Response(status_code=204)

    def _refresh_and_save(sc: Scenario, today: date, *,
                          snap: ChainSnapshot | None) -> dict:
        """一個劇本的刷新→入庫，`refresh_scenario`／`refresh_run`
        共用的核心（T06／#190 從前者抽出，理由是批次端點需要同一套
        過期短路與落地邏輯，不能各寫一份）。

        目標月已過完的劇本是所有刷新入口共用的**唯一**擋點（#68）：
        直接短路成一次無害的讀取（不抓鏈、不跑引擎、不入庫、不留
        事件），回傳目前既有的卡片列。這裡是唯一必須擋住的地方——批次
        流程本該在排隊前就先篩掉這類劇本以免浪費一趟網路往返，但擋點
        設在這裡才能保證「任何入口都擋得住」，含日後新增的、忘記先篩
        的呼叫端。

        垃圾桶擋點**不**在這裡——`refresh_scenario` 與 `refresh_run`
        對垃圾桶劇本要給的回應形狀不同（前者是一次 HTTP 409、後者是
        批次結果裡的一筆失敗項），各自在呼叫這裡之前自己判斷。

        `snap`：`None` 時直接呼叫 `_analyze()` 自己抓（單一劇本刷新走
        這條）；非 `None` 時是呼叫端已經抓好、要求跳過重複抓取的那份
        （Refresh Run 批次端點走這條，ADR-0001 的 Run 內 symbol 去重）。

        任何分析失敗（`_analyze()` 丟出的 `HTTPException`）原樣往外炸——
        `refresh_scenario` 讓它變成一次 HTTP 錯誤回應，`refresh_run`
        接住它轉成批次結果裡的一筆失敗項，兩邊的失敗語意（`stage`／
        `message`）完全共用同一份，不重複定義。

        SW-10（#340，Owner 真機驗收）：原本這裡在 `month_is_over` 之後
        還有第二道 PB-05（#297）節流短路——同一劇本 30 分鐘窗內一律
        沿用既有資料、Super User／Super Admin 豁免。Owner 直接裁示
        整段移除：「所有人都可以隨時按重新整理」，不再有這道「按了要
        等」的產品層限制。成本控制唯一剩下的防線是下面
        每個上游 attempt 前（`_vendor_attempt()`）的 `vendor_fuse.tripped()`
        （PB-06，對三層角色一視同仁，這輪沒有放寬），不是另外新增一套
        取代節流的防禦架構——這輪不堆新機制，上線前另外排一次完整的
        安全掃描。
        """
        enabled = _enabled_families()
        if month_is_over(TargetMonth.from_key(sc.target_month), today):
            owner = identity_resolver()
            latest = _db().latest_result(sc.id, owner=owner)
            return _card(sc, today, latest, enabled)
        # V3.1-T1（#421）：劇本存的策略全部被全域政策停用——不抓鏈、不跑引擎、
        # 不入庫、不留事件，回既有的卡片列（帶 `strategy_policy.all_disabled`，
        # 前端顯示「策略已停用，僅保留歷史結果」）。批次與單筆都走這裡，所以
        # 不會讓整個清單或批次刷新失敗。
        active_families, _disabled = strategy_policy.split_families(sc.strategies, enabled)
        if not active_families:
            owner = identity_resolver()
            latest = _db().latest_result(sc.id, owner=owner)
            return _card(sc, today, latest, enabled)
        # T06（#221）：`sc.strategies` 存的是 family 代碼（新資料）或
        # legacy subtype 字串（舊資料，無遷移）——這是**唯一**的展開點，
        # 把它換算成 `AnalysisRequest.strategies` 要的具體 subtype 清單。
        subtypes = subtypes_of(active_families)
        # S0（SCALE-08／#258）指標 #5：從真正開始做事（抓鏈＋分析＋
        # 落盤，跳過上面 `month_is_over` 的無害短路）到全部寫完為止，
        # 這是對「一次刷新要花多久」最有用的定義——短路那條路徑不算
        # 一次真正的刷新，混進來只會讓平均值失真。
        _refresh_started = time.monotonic()
        view, snapshot = _analyze(
            scenario_id=sc.id, symbol=sc.symbol, target_price=sc.target_price,
            target_month=sc.target_month, strategies=subtypes,
            best_price=sc.best_price, worst_price=sc.worst_price, snap=snap)
        # V3.1-T13（#434）：與機會同一條規則——有策略沒算完（計算逾時）時，上一份**完整**結果
        # 不被覆蓋：拒絕寫入、照實回報（呼叫端保留舊結果並顯示這次嘗試失敗）。沒有完整舊結果時
        # 才保存這份部分結果（逾時的策略在 View 裡各自標「計算逾時」）。
        timed_out = [r["strategy"] for r in view.get("results") or ()
                     if r.get("status") == "timed_out"]
        if timed_out:
            prior = _db().latest_result(sc.id, owner=identity_resolver())
            prior_complete = prior is not None and prior.view is not None and not any(
                r.get("status") == "timed_out" for r in prior.view.get("results") or ())
            if prior_complete:
                names = "、".join(STRATEGY_LABELS.get(t, t) for t in timed_out)
                raise _fail("timed_out", 503,
                            f"分析耗時超過安全上限（未完成：{names}），沿用上一份完整結果；"
                            "請稍後重試")
        analyzed_at = view["analyzed_at"]
        # V3.4-C（#454）：分析進行的這段時間，使用者又改了計算參數（連續修改）——這份結果是對著舊參數算的，
        # **不寫入**（不成為這個劇本的最新結果，也不蓋過依較新參數算的結果）；呼叫端（前端的最新者為準協調器）
        # 會依最新參數再分析一次。舊的歷史結果原樣保留。
        current = _db().get_scenario(sc.id, owner=identity_resolver())
        if current is not None and refresh_rules.calc_params_changed(sc, current, enabled):
            raise _fail("superseded", 409,
                        "分析進行中參數又被修改，這份依舊參數計算的結果已丟棄；會依最新參數重新分析")
        # S0 指標 #3：這次分析實際用掉的是不是陳舊的利率／股利備援值
        # ——直接讀 `view["params"]`（`dataclasses.asdict(AnalysisParams)`
        # 的既有欄位，RC1／#87 與 #123 早已存在），不重新判斷一次。
        params = view.get("params") or {}
        if params.get("rate_curve_stale"):
            _record_metric("stale_serve_count", today, source="treasury")
        if params.get("q_stale"):
            _record_metric("stale_serve_count", today, source="dividend",
                           symbol=sc.symbol)
        # T07（#224，Initial V2）：per-family map 只走訪一次
        # （`representative_candidates_by_family`），scalar 冠軍改由它
        # 取 `max()` 導出而非各自獨立呼叫 `store.representative_
        # candidate()` 再走一次——與既有 `best_return` 由
        # `representative_candidate()` 導出、`main.py` 為避免重複走訪
        # 而內聯同一條算式，是同一種既有作法（見 `store.best_return()`
        # docstring）；`store.representative_candidate()` 本身作為獨立
        # 公開純函式維持不變，多處測試仍拿它當交叉驗證的真相來源。
        per_family = store.representative_candidates_by_family(view)
        representative_candidate = (
            max(per_family.values(), key=lambda v: v["baseline_return"])
            if per_family else None)
        best_return = (representative_candidate["baseline_return"]
                       if representative_candidate is not None else None)
        # T10（#227，Initial V2）：`view["family_eligibility"]`（T08 已
        # 算好、隨 `serialize_result()` 寫進 view）額外落到卡片列這個
        # 輕量形狀——編輯表單需要它顯示「這個 family 現在為什麼不可選」，
        # 不必為此把整份 view 撈回來，與 `representative_candidate`／
        # `per_family` 同一個模式，不重算方向、不重呼叫 `family_
        # eligibility()`。
        family_elig = view["family_eligibility"]
        if timed_out and family_elig:
            # 沒算完的類型記在卡片列的 verdict 上（加性鍵，不改 schema、舊版讀到會忽略）：
            # 否則清單讀不出「逾時」與「算完了、沒有合格策略」的差別。`view` 本身不動。
            unfinished = {STRATEGY_FAMILY.get(t, t) for t in timed_out}
            family_elig = {f: ({**v, "incomplete": True} if f in unfinished else v)
                           for f, v in family_elig.items()}
        # SCALE-01（#252，Scaling Foundation Stage 1-0）：把這次分析的
        # 完整 resolved params／請求的 subtype 清單／引擎與 view schema
        # 版本／history replay 版本，獨立複製成 `ResultRecord` 的一等
        # 公民欄位（唯一的計算邏輯在 `store.historical_fact_context()`，
        # 這裡與既有資料 backfill 腳本共用同一份，不重寫第二次）。
        # `view` 本身完全不變——這幾個欄位純粹是它的複本。
        fact_context = store.historical_fact_context(view)
        owner_id = identity_resolver()
        rec = ResultRecord(
            scenario_id=sc.id, analyzed_at=analyzed_at, view=view,
            best_return=best_return,
            representative_candidate=representative_candidate,
            spot=store.spot(view), per_family=per_family or None,
            family_eligibility=family_elig, owner_id=owner_id, **fact_context)
        # SCALE-16（#267，Stage 1-5）：分離 historical fact ledger 與
        # current full-view materialization——同一個 `rec` 對象各自
        # 供給兩次獨立的落盤呼叫。ledger（`save_result()`）從此不再
        # 背負完整 `view`（AC-4：永久成長改由 fact＋narrow＋snapshot＋
        # 極小 events 主導，不再是每次刷新都複製一份十萬字元級 payload）
        # ——SCALE-01 的 6 個 fact context 欄位＋summary 欄位仍照常寫入，
        # 「這個歷史時刻當時發生了什麼」的能力完整保留。current
        # materialization（`save_current_result()`）拿到的才是完整
        # `view`，供 current detail／heatmap／champion／ranking 等既有
        # hot read path 使用（`latest_result()` 自本票起改讀這裡）。
        # SCALE-17（#268，C1）：current materialization 落盤前先剝除
        # `all_candidates`（`store.strip_persisted_all_candidates()`）
        # ——這是 audit 實測佔 stored view 97.82%、且前端／current
        # detail 投影從未消費的欄位；`POST /api/analyze` 的直接回應
        # 用的是這裡的 `view`（未經剝除的原始物件），contract 因此不受
        # 影響。narrow-history／fact-context／per_family／
        # representative_candidate 全部已經在剝除之前算完，剝除動作
        # 因此不影響任何既有計算或既有欄位。
        _db().save_result(dataclasses.replace(rec, view=None))
        _db().save_current_result(dataclasses.replace(
            rec, view=store.strip_persisted_all_candidates(view)))
        _db().save_snapshot(sc.id, analyzed_at, snapshot, owner_id=owner_id)
        # SW-12（#342）：Spread 淨成本走勢（narrow history dual-write，
        # SCALE-09／#261）整個退休——這裡原本每次刷新都會為每個 visible
        # candidate 寫一筆 `narrow_history` 列，永久累積、無 retention；
        # Owner 明講「停止未來繼續累積這類歷史資料」，這裡就是那個累積
        # 點，已停止呼叫。`results.view`／`save_current_result()` 等其餘
        # 落盤路徑不受影響。
        _db().append_event(ts=now_utc_iso(), scenario_id=sc.id,
                           event="ANALYSIS_COMPLETED",
                           payload={"analyzed_at": analyzed_at,
                                    "snapshot_ref": view["snapshot_ref"]},
                           owner_id=owner_id)
        _record_metric("refresh_duration_ms", ny_today(),
                       amount=(time.monotonic() - _refresh_started) * 1000)
        return _row_json(
            sc, today, analyzed_at=analyzed_at,
            best_return=best_return,
            representative_candidate=representative_candidate,
            spot=store.spot(view),
            # 落盤的 verdict 保留全部 family（歷史不改）；回給卡片的與清單同一個
            # 形狀——讀取時依全域策略政策過濾（V3.1-T1／#421）。
            family_eligibility=({f: v for f, v in family_elig.items() if f in enabled}
                                if family_elig else family_elig),
            enabled=enabled, analysis_state=refresh_rules.CURRENT,
            per_family=({f: c for f, c in per_family.items() if f in enabled}
                        if per_family else per_family))

    # ---------- 補齊（auto_fill）保護與每日 CPU 預算（V3.1-T0／#430） ----------

    def _now_dt() -> datetime:
        return datetime.fromtimestamp(_clock(), timezone.utc)

    def _iso(dt: datetime) -> str:
        return dt.strftime("%Y-%m-%dT%H:%M:%SZ")

    def _autofill_key(kind: str, ident: str) -> str:
        return f"autofill_failure:{kind}:{ident}"

    def _autofill_next_retry(kind: str, ident: str) -> str | None:
        """補齊失敗後的冷卻（沿用 #398 的 15 分鐘）：回可再補齊的時間，沒有冷卻回
        `None`。沒有任何背景自動重試——冷卻只是擋「又一次補齊」。"""
        entry = _db().get_system_setting(_autofill_key(kind, ident))
        value = entry["value"] if entry else None
        if not isinstance(value, dict) or not value.get("failed_at"):
            return None
        nxt = (datetime.fromisoformat(value["failed_at"].replace("Z", "+00:00"))
               + timedelta(seconds=refresh_rules.AUTOFILL_COOLDOWN_SECONDS))
        return _iso(nxt) if _now_dt() < nxt else None

    def _autofill_record_failure(kind: str, ident: str, message: str) -> None:
        _db().set_system_setting(
            _autofill_key(kind, ident),
            {"failed_at": _iso(_now_dt()), "error": str(message)[:200]},
            now=now_utc_iso())

    def _autofill_clear(kind: str, ident: str) -> None:
        if _db().get_system_setting(_autofill_key(kind, ident)):
            _db().set_system_setting(_autofill_key(kind, ident), {}, now=now_utc_iso())

    # ---------- 報價不足（V3.1-T2／#423） ----------
    # 抓到的鏈裡，選中到期日有有效買價的合約比例低於門檻＝報價不足（休市、盤前、上游暫時沒有
    # 報價）：不寫成「沒有策略」，保留上一份結果、記下這次嘗試、設重試冷卻（請求已經打了
    # 上游、計入 `upstream_requests`）。數值與理由見 `quote_quality`；可用參數／環境變數調整。
    _effective_quote_min_ratio = (
        quote_min_valid_ratio if quote_min_valid_ratio is not None
        else float(os.environ.get("QUOTE_MIN_VALID_RATIO", quote_quality.MIN_VALID_BID_RATIO)))
    _effective_quote_cooldown = (
        quote_retry_cooldown if quote_retry_cooldown is not None
        else timedelta(seconds=_env_int("QUOTE_RETRY_COOLDOWN_SECONDS",
                                        int(quote_quality.DEFAULT_RETRY_COOLDOWN.total_seconds()))))

    def _quote_key(symbol: str, baseline_only: bool = False) -> str:
        # V3.1-T11（#432）：只分析基準期的請求（機會）與六點視窗（劇本庫）看的到期日範圍不同，
        # 各自記冷卻——基準期整期沒有報價，不該擋住同一檔的劇本刷新。
        return f"quote_attempt:{symbol}" + (":baseline" if baseline_only else "")

    def _quote_cooldown(symbol: str, baseline_only: bool = False) -> tuple[str, str] | None:
        """這一檔近期才因為報價不足被擋下、現在還在冷卻：回 `(next_retry_at, 原因)`，否則 `None`。"""
        entry = _db().get_system_setting(_quote_key(symbol, baseline_only))
        value = entry["value"] if entry else None
        if not isinstance(value, dict) or not value.get("next_retry_at"):
            return None
        nxt = datetime.fromisoformat(value["next_retry_at"].replace("Z", "+00:00"))
        if _now_dt() >= nxt:
            return None
        return value["next_retry_at"], str(value.get("reason") or "選擇權報價不足，冷卻中")

    def _guard_quote_cooldown(symbol: str, baseline_only: bool = False) -> None:
        """冷卻內的抓取：0 次上游，丟 `QuoteCooldown`（帶 `next_retry_at` 與原因）。"""
        hit = _quote_cooldown(symbol, baseline_only)
        if hit is not None:
            raise quote_quality.QuoteCooldown(symbol, hit[0], hit[1])

    def _quote_record_insufficient(symbol: str, a: quote_quality.QuoteAssessment,
                                   baseline_only: bool = False) -> str:
        next_retry = _iso(_now_dt() + _effective_quote_cooldown)
        _db().set_system_setting(
            _quote_key(symbol, baseline_only),
            {"attempted_at": _iso(_now_dt()), "next_retry_at": next_retry,
             "reason": quote_quality.insufficient_message(symbol, a), **a.to_json()},
            now=now_utc_iso())
        return next_retry

    def _quote_clear(symbol: str, baseline_only: bool = False) -> None:
        if _db().get_system_setting(_quote_key(symbol, baseline_only)):
            _db().set_system_setting(_quote_key(symbol, baseline_only), {}, now=now_utc_iso())

    def _budget_failure(refusal: job_runs.Refusal) -> HTTPException:
        """每日 CPU 預算用完：429，帶可恢復時間；已完成的結果與未完成的工作原樣保留。"""
        info = refusal.to_json()
        message = info.pop("message")
        return _fail(job_runs.BUDGET_REASON, 429, message, **info)

    def _fill_scenario(sc: Scenario) -> dict:
        """新增當下的補齊（`auto_fill`）：只在缺資料時補這一筆。已有結果一律 no-op
        （0 上游、不留紀錄，不信任前端）；同一筆併發只抓一次；失敗有冷卻、且最多一次
        嘗試（沒有背景重試）；通過同一份每日 CPU 預算守門。"""
        today = ny_today()
        owner = identity_resolver()
        enabled = _enabled_families()
        latest = _db().latest_result(sc.id, owner=owner)
        if latest is not None:
            return _card(sc, today, latest, enabled)
        if sc.origin is not None:
            # V3.1-T12（#433）：從機會存成的劇本已經帶著原始推薦——不為補足畫面自動抓取或重算；
            # 完整計算機分析只在使用者主動「重新整理」時才跑。
            return _card(sc, today, latest, enabled)
        retry_at = _autofill_next_retry("scenario", sc.id)
        if retry_at is not None:
            raise _fail("autofill_cooldown", 429,
                        f"這個劇本上次補齊失敗，{retry_at} 之後才能再自動補齊；"
                        "也可以按「重新整理」手動重試",
                        next_retry_at=retry_at)
        holder = f"autofill:{uuid.uuid4().hex}"
        lease_key = f"autofill:scenario:{sc.id}"
        if not _db().acquire_consensus_refresh_lease(
                lease_key, holder, now=_clock(),
                ttl_seconds=FUNCTION_MAX_DURATION_SECONDS + 30):
            return _card(sc, today, latest, enabled)         # 別人正在補，這次不重複抓
        try:
            started = _job_gate.start("scenario_refresh", "auto_fill", scope="scenario")
            if isinstance(started, job_runs.Refusal):
                raise _budget_failure(started)
            run = started
            run.attempted = 1
            try:
                with job_runs.activate(run):
                    row = _refresh_and_save(sc, today, snap=None)
            except HTTPException as e:
                run.failed = 1
                run.stopped_reason = (e.detail.get("stage") if isinstance(e.detail, dict)
                                      else None) or "error"
                run.finish(outcome="failed")
                _autofill_record_failure(
                    "scenario", sc.id,
                    e.detail.get("message") if isinstance(e.detail, dict) else str(e.detail))
                raise
            except BaseException:
                run.failed, run.stopped_reason = 1, "error"
                run.finish(outcome="failed")
                raise
            run.succeeded = 1
            run.finish()
            _autofill_clear("scenario", sc.id)
            return row
        finally:
            _db().release_consensus_refresh_lease(lease_key, holder)

    @app.post("/api/scenarios/{scenario_id}/refresh")
    def refresh_scenario(scenario_id: str, manual: bool = False,
                         auto_fill: bool = False) -> dict:
        """單劇本刷新（V4／#52）：抓鏈→分析→結果與原始快照入庫。

        回傳的是**卡片列**而非整份 view：客戶端要依序刷新 N 個劇本、
        每完成一個就更新那張卡，每次拖回十萬字元級的 view 在手機上是
        實打實的浪費。要看完整 view 走 detail 端點。

        過期短路與落地邏輯見 `_refresh_and_save()`；這裡只負責垃圾桶
        擋點（下方）與把結果包成單一 HTTP 回應。

        `manual`（PB-08／#300）：這個端點同時服務兩種語意完全不同的
        呼叫端——單卡重試／詳細頁刷新鈕（真人主動點擊，算 activity）
        與 `App.tsx::runBatch()` 內部的失敗隔離 fallback（可能是開站
        自動刷新的一部分，**不算** activity）。兩者在 HTTP 層是同一種
        請求形狀，結構上無從分辨，因此改由呼叫端明確告知：前端在每個
        真正的「使用者按下去」入口帶上 `manual=true`，其餘（含開站、
        建立劇本後的自動重跑、編輯後的自動重新分析）維持預設 `False`。
        **預設值刻意選 `False` 而非 `True`**——spec §7 明確警告的風險
        方向是「不小心把自動刷新算成 activity」，不是反過來，預設
        偏保守才不會不小心把清理機制形同虛設。"""
        sc = _require(scenario_id)
        # TR1（#88）：垃圾桶劇本硬擋——跟過期擋點（下面）刻意不同，過期
        # 是「還是能看，只是不再花資源更新」的靜默短路（回既有卡片列，
        # 200）；垃圾桶是使用者主動丟掉的，任何背景動作都不該再發生，
        # 錯誤要明確到前端分辨得出「這是因為在垃圾桶」，不是靜靜地回一
        # 份「無害的舊資料」。擋在 `_require` 之後、任何抓鏈／分析動作
        # 之前——不抓鏈、不跑引擎、不入庫、不留事件。
        if sc.archived_at is not None:
            raise _fail("archived", 409, f"劇本已在垃圾桶，不再刷新：{scenario_id}")
        if manual:
            _touch_activity(identity_resolver())
        if auto_fill:
            # V3.1-T0（#430）：新增當下的補齊——只在缺資料時抓（見 `_fill_scenario`）。
            return _fill_scenario(sc)
        # 手動單筆：只處理這一筆。每次留一列執行紀錄，並通過同一份每日 CPU 預算守門
        # （V3.1-T5／#422 提供守門，#430 接上所有入口）。
        started = _job_gate.start("scenario_refresh", "manual_single", scope="scenario")
        if isinstance(started, job_runs.Refusal):
            raise _budget_failure(started)
        run = started
        run.attempted = 1
        try:
            with job_runs.activate(run):
                row = _refresh_and_save(sc, ny_today(), snap=None)
        except HTTPException as e:
            run.failed = 1
            run.stopped_reason = (e.detail.get("stage") if isinstance(e.detail, dict)
                                  else None) or "error"
            run.finish(outcome="failed")
            raise
        except BaseException:
            run.failed, run.stopped_reason = 1, "error"
            run.finish(outcome="failed")
            raise
        run.succeeded = 1
        run.finish()
        return row

    def _run_targets(body: RefreshRunRequest) -> list[Scenario]:
        """這一輪的範圍（只限這個 owner 的劇本）：省略 `scenario_ids` ＝全部未過期
        劇本；帶 id ＝只這幾個（猜到別人的 id 與不存在的 id 同一種結果：被篩掉）。"""
        today = ny_today()
        owner = identity_resolver()
        if body.scenario_ids is None:
            return [sc for sc in _db().list_scenarios(owner=owner)
                    if not month_is_over(TargetMonth.from_key(sc.target_month), today)]
        return [sc for sc in (_db().get_scenario(sid, owner=owner)
                              for sid in body.scenario_ids) if sc is not None]

    def _fill_run(body: RefreshRunRequest) -> dict:
        """新增當下的補齊那一輪（`auto_fill`）：逐一對還沒有結果的劇本補齊，已有結果
        的原樣回傳目前的卡片列（0 上游）。預算用完就停，剩下的進 `remaining`。"""
        if body.scenario_ids is None:
            raise HTTPException(status_code=422,
                                detail="auto_fill 必須指定要補齊的 scenario_ids")
        if body.manual:
            _touch_activity(identity_resolver())
        results: list[dict] = []
        remaining: list[str] = []
        out: dict = {}
        targets = _run_targets(body)
        for i, sc in enumerate(targets):
            if sc.archived_at is not None:
                results.append({"scenario_id": sc.id, "ok": False, "stage": "archived",
                                "message": f"劇本已在垃圾桶，不再刷新：{sc.id}"})
                continue
            try:
                row = _fill_scenario(sc)
            except HTTPException as e:
                detail = e.detail if isinstance(e.detail, dict) else {}
                results.append({"scenario_id": sc.id, "ok": False,
                                **({"stage": detail.get("stage"),
                                    "message": detail.get("message", str(e.detail))})})
                if detail.get("stage") == job_runs.BUDGET_REASON:
                    remaining = [t.id for t in targets[i + 1:]]
                    out = {"stopped_reason": job_runs.BUDGET_REASON,
                           "budget": {k: v for k, v in detail.items()
                                      if k not in ("stage", "message")}}
                    break
            else:
                results.append({"scenario_id": sc.id, "ok": True, "row": row})
        return {"results": results, "remaining": remaining, **out}

    @app.post("/api/scenarios/refresh-run")
    def refresh_run(body: RefreshRunRequest) -> dict:
        """一輪刷新；每一輪（含續跑的每一批）留一列執行紀錄（V3.1-T5／#422），並通過
        同一份每日 CPU 預算守門（V3.1-T0／#430，所有入口一視同仁）：預算用完就不啟動、
        0 上游，回 `stopped_reason: "daily_cpu_budget"`、可恢復時間與原樣的 `remaining`
        ——前端停止續跑，已完成的結果與待辦都保留，等使用者在額度恢復後手動繼續。
        實際邏輯在 `_refresh_run_core()`。"""
        if body.auto_fill:
            return _fill_run(body)
        trigger = "manual_all" if body.scenario_ids is None else "manual_single"
        started = _job_gate.start("scenario_refresh", trigger, scope="scenario")
        if isinstance(started, job_runs.Refusal):
            info = started.to_json()
            return {"results": [], "remaining": [sc.id for sc in _run_targets(body)],
                    "stopped_reason": job_runs.BUDGET_REASON,
                    "budget": {k: v for k, v in info.items() if k != "message"},
                    "message": info["message"]}
        run = started
        try:
            with job_runs.activate(run):
                out = _refresh_run_core(body, run)
        except BaseException:
            run.stopped_reason = run.stopped_reason or "error"
            run.finish(outcome="failed")
            raise
        run.attempted = len(out["results"])
        run.succeeded = sum(1 for r in out["results"] if r.get("ok"))
        run.failed = run.attempted - run.succeeded
        run.remaining = len(out["remaining"])
        run.finish()
        return out

    def _refresh_run_core(body: RefreshRunRequest, run) -> dict:
        """一輪刷新（E1／#190，T06；Continuation／T07／#193）：批次版的
        `refresh_scenario`。

        `scenario_ids` 省略或為 `null` ＝範圍是全部未過期劇本（開站／
        頂部刷新鈕兩個 Refresh Trigger，CONTEXT.md 的 Refresh Trigger
        定義）；帶一組 id ＝只刷新這幾個（建立新劇本的 Refresh
        Trigger，P4）。垃圾桶劇本不會出現在省略時的預設範圍
        （`list_scenarios()` 預設排除），過期劇本也一併篩掉——不是
        「抓了但短路」，是根本不排進這一輪，省下無謂的一次結果讀取；
        顯式帶 id 時垃圾桶／過期劇本仍可能出現（呼叫端的競態，或就是
        故意要用單一劇本刷新既有的短路讀取行為），照樣個別回報、不
        中止整輪。

        **Run 內 symbol 去重**（ADR-0001）：先把這批劇本依 symbol 分組，
        每個 distinct symbol 只呼叫一次 `_fetch_chain()`，同組全部劇本
        共用那次抓取結果，純記憶體 dict、不寫任何跨 invocation 的快取。
        一個 symbol 抓取失敗時，那一組全部劇本各自記一筆 `stage=fetch`
        的失敗，其他 symbol 不受影響（Partial Success／P2）。

        **Continuation（T07／#193）**：`refresh_run_budget` 是明顯小於
        serverless 函式硬性時間上限（CONTEXT.md：60 秒）的時間預算，
        留出寫回與回應序列化的餘裕。每處理完一個劇本（不論成功失敗）
        就檢查剩餘預算；預算用完時，這個劇本之後的全部劇本（含還沒
        開始的 symbol 分組）一個都不處理，原樣進 `remaining`——不遺漏、
        不重複，呼叫端拿同一組 `remaining` 再打一次這個端點即可接續。
        分組的處理順序等於 `dict` 的插入順序（劇本依 `targets` 原序
        依序分組），因此「已完成」與「remaining」合起來、順序不重疊，
        永遠等於 `targets` 的全集。

        **注意（ADR-0001 的直接後果）**：續跑那次呼叫是全新的
        serverless invocation，這裡的 symbol 去重 dict 不會跨呼叫存活
        ——remaining 裡如果又出現同一個 symbol，續跑那次一樣會重新抓一次
        它的 Chain。這不是 bug，是「去重範圍只在單一 invocation 內」
        這個既有決策在分段時的自然結果，兩次呼叫各自仍然享有「同一次
        invocation 內」的去重。

        **逐組漸進回應**（2026-08-26 真機驗收）：`refresh_run_group_limit`
        （預設 1）限制單次回應最多完成幾個 symbol 分組就要回傳，跟
        `refresh_run_budget` 是兩條獨立的提前返回條件（任一個成立就
        停止取新分組，`or` 關係）——後者是安全網（防止單一分組本身
        耗時過久撞到 60 秒硬上限），前者才是本段真正要的行為：讓前端
        既有的 Continuation 迴圈（`response.remaining` 非空就立刻打下
        一次請求）在**每個分組完成的當下**就拿到那批結果，逐張／逐組
        解鎖顯示，不必等這一整輪全部 targets 都處理完。分組本身不會
        被這個限流從中間切開（下面的迴圈只在**完整處理完一個分組後**
        才檢查是否已達上限）——切開的話 remaining 裡剩下那半個分組
        會在續跑時重新抓一次同一張 Chain，白白多付一次代價。同一個
        symbol 底下的多個劇本因此仍會一起送達（它們本來就共用同一次
        抓取，同時就緒是誠實的結果，不是退步）；不同 symbol 的劇本則
        天生分屬不同分組，各自那組一完成就先送出、不等其餘分組。

        SW-10（#340，Owner 真機驗收）：原本這裡還有一段 PB-05（#297）
        節流——`needs_chain` 額外排除節流窗內的劇本，一組裡每個劇本
        都被節流時整組不打上游。這段邏輯與它依賴的 `_sc_throttled()`／
        `summaries` 查詢已經整段移除：節流本身是 Owner 直接裁示移除
        的產品層限制，這裡不必再幫它先做「值不值得抓」的效率預判，
        每個未封存、未過期的劇本一律視為需要抓一份新 Chain。
        """
        today = ny_today()
        owner = identity_resolver()
        if body.manual:
            # PB-08（#300）：整個 Run 只屬於這一個 owner（下方全部
            # scenario 查詢皆限定在同一個 `owner`），因此一次呼叫只
            # 需要記一次 activity，不必逐 scenario 各記一次。
            _touch_activity(owner)
        # SCALE-11（#262）AC-3：目標集合不論走哪個分支都限定在這個
        # owner 名下——省略 `scenario_ids` 時只列舉自己的未過期劇本；
        # 帶了 id 時逐一以 owner 授權查找，猜到的別人 id 直接回
        # `None` 被下面的 `if sc is not None` 篩掉，跟這個 id 根本
        # 不存在時同一種結果（AC-2 的批次版本）。
        targets = _run_targets(body)

        groups: dict[str, list[Scenario]] = {}
        for sc in targets:
            groups.setdefault(sc.symbol, []).append(sc)
        enabled_now = _enabled_families()

        results: list[dict] = []
        remaining: list[str] = []
        deadline = time.monotonic() + refresh_run_budget.total_seconds()
        budget_exhausted = False
        rate_limited = False
        groups_completed = 0
        for symbol, scenarios in groups.items():
            if (budget_exhausted or rate_limited
                    or groups_completed >= refresh_run_group_limit):
                remaining.extend(sc.id for sc in scenarios)
                continue
            # 這一組裡有沒有任何劇本真的需要一份 Chain——垃圾桶、過期的
            # 不需要，全組都不需要時就不必為這個 symbol 打一趟網路。
            # SW-10（#340）：這裡原本還會排除 PB-05 節流窗內的劇本，
            # 節流整段移除後，未封存、未過期一律視為需要。
            needs_chain = any(
                sc.archived_at is None
                and not month_is_over(TargetMonth.from_key(sc.target_month), today)
                # V3.1-T1（#421）：策略全被停用的劇本不需要鏈（也不會被分析）。
                and strategy_policy.split_families(sc.strategies, enabled_now)[0]
                for sc in scenarios)
            snap: ChainSnapshot | None = None
            fetch_error: FetchError | None = None
            if needs_chain:
                try:
                    # 同一檔的多個劇本可能目標月份不同：給聯集，一次抓夠。
                    snap = _fetch_chain(symbol, _scenario_months(sorted({
                        sc.target_month for sc in scenarios
                        if sc.archived_at is None
                        and not month_is_over(TargetMonth.from_key(sc.target_month), today)})))
                except FetchError as e:
                    fetch_error = e
                    # V3.1-T6（#426）：上游限流（或來源在封鎖窗內）→ 這一組照常記失敗，之後
                    # 的組別不再打上游（留在 `remaining`），整輪記 `rate_limited`；不逐檔重試。
                    if is_rate_limit_stop(e):
                        rate_limited = True
            for sc in scenarios:
                if budget_exhausted:
                    remaining.append(sc.id)
                    continue
                if sc.archived_at is not None:
                    results.append({"scenario_id": sc.id, "ok": False,
                                    "stage": "archived",
                                    "message": f"劇本已在垃圾桶，不再刷新：{sc.id}"})
                elif (fetch_error is not None and not month_is_over(
                        TargetMonth.from_key(sc.target_month), today)):
                    # SCALE-05（#260，AC-6）：與 `_analyze()` 共用同一個
                    # 分類點，不在這裡重新判斷一次失敗分類。
                    detail = _classify_fetch_failure(
                        _db(), fetch_error, symbol).detail
                    results.append({"scenario_id": sc.id, "ok": False,
                                    **detail})
                else:
                    try:
                        row = _refresh_and_save(sc, today, snap=snap)
                    except HTTPException as e:
                        detail = e.detail if isinstance(e.detail, dict) else {}
                        results.append({"scenario_id": sc.id, "ok": False,
                                        "stage": detail.get("stage"),
                                        "message": detail.get("message", str(e.detail))})
                    else:
                        results.append({"scenario_id": sc.id, "ok": True, "row": row})
                if time.monotonic() >= deadline:
                    budget_exhausted = True
            groups_completed += 1
        if rate_limited:
            run.stopped_reason = "rate_limited"
        elif remaining:
            # 續跑的原因：時間預算用完，或逐組漸進回應（每組完成就先送出）。
            run.stopped_reason = "time_budget" if budget_exhausted else "group_limit"
        out = {"results": results, "remaining": remaining}
        if rate_limited:
            out["stopped_reason"] = "rate_limited"
            out["message"] = "報價來源目前限流，已暫停；稍後可再按「刷新全部」繼續，已完成的結果都保留。"
        return out

    @app.get("/api/scenarios/{scenario_id}/results")
    def list_results(scenario_id: str) -> list[dict]:
        """歷史索引：只回時間戳，不回整份 view（一份十萬字元等級）。
        需要單次完整結果時走 detail／後續票的專屬端點。

        SCALE-02（#253）：索引來源改為 `Storage.result_timestamps()`
        ——主要走 `snapshots` 的主鍵（比對舊版 `result_history()` 快
        約 1.58×，後者連每一列的完整 `view` JSONB 都撈出來，Prototype
        #065 實測那條路徑對未來 narrow 表做 `DISTINCT` 會慢 12.6×，
        本票直接繞開這整條問題路徑），輔以 `results` 表窄查詢 UNION
        補回任何缺 snapshot 的孤兒列（見該方法 docstring）。

        `raw_snapshot_available`（CLAUDE-DB-HYGIENE-002，純加法）：那個
        時間點的原始快照還在不在——歷史快照最多留 30 天／10 份。"""
        _require(scenario_id)
        owner = identity_resolver()
        # CLAUDE-DB-HYGIENE-002：snapshot 有 bounded retention 之後，歷史
        # 時間點不一定還留著原始快照（`results` fact 列仍在，當作輕量
        # ledger）。每一筆明講那個時間點的原始資料還在不在，不讓人誤以為
        # 每個時間戳都能重播。
        with_snapshot = set(_db().snapshot_timestamps(scenario_id, owner=owner))
        return [{"analyzed_at": ts, "raw_snapshot_available": ts in with_snapshot}
               for ts in _db().result_timestamps(scenario_id, owner=owner)]

    def _load_raw_snapshot(scenario_id: str) -> ChainSnapshot:
        """V8（#56）：原始資料（當次快照）——`refresh_scenario` 早就在
        `save_snapshot` 把它跟結果一起存進去了（`main.py` 既有邏輯，
        `analyzed_at` 是兩者共用的鍵），這裡只是第一次把它讀出來。
        取「最新一次結果」的 `analyzed_at`，不接受呼叫端指定：詳細頁
        只看得到最新一份分析，原始資料照理跟著它走，不需要另開一個
        「選歷史哪一版」的介面。"""
        owner = identity_resolver()
        latest = _db().latest_result(scenario_id, owner=owner)
        if latest is None:
            raise HTTPException(status_code=404,
                                detail=f"劇本尚未分析，無原始資料：{scenario_id}")
        data = _db().get_snapshot(scenario_id, latest.analyzed_at, owner=owner)
        if data is None:
            raise HTTPException(status_code=404,
                                detail=f"找不到原始快照：{scenario_id}")
        return snapshot_from_dict(data)

    @app.get("/api/scenarios/{scenario_id}/raw-data")
    def get_raw_data(scenario_id: str) -> dict:
        """V8（#56）：原始資料表（畫面查看用）——逐筆合約報價，
        「免得你亂掰我卻查不到證據」（QA1-10／#37 原話）。"""
        _require(scenario_id)
        return store.raw_snapshot_json(_load_raw_snapshot(scenario_id))

    @app.get("/api/scenarios/{scenario_id}/raw-data.csv")
    def get_raw_data_csv(scenario_id: str) -> Response:
        """V8（#56）：同一份原始資料的 CSV 下載——內容產生走既有純函式
        `data.snapshot.snapshot_to_csv`（QA1-10／#37 已測試覆蓋內容
        正確性），本端點只負責接線與下載標頭。"""
        _require(scenario_id)
        snap = _load_raw_snapshot(scenario_id)
        csv_text = snapshot_to_csv(snap)
        filename = f"{snap.symbol}_{snap.fetched_at[:10]}_raw.csv"
        return Response(content=csv_text, media_type="text/csv",
                        headers={"Content-Disposition":
                                f'attachment; filename="{filename}"'})

    @app.get("/api/scenarios/{scenario_id}/events")
    def list_events(scenario_id: str) -> list[dict]:
        _require(scenario_id)
        return [_event_json(e) for e in
               _db().list_events(scenario_id=scenario_id, owner=identity_resolver())]

    # ---------- Historical IV：快取、漸進補齊、額度（#126／#130） ----------

    def _credential_map(*, owner: str | None = None
                        ) -> dict[str, ProviderCredential | None]:
        """一次拿齊全部 Provider 的 credential（PERF-01／#177）——
        `_settings_view()`／`_known_secrets()`／iv-history 端點裡挑選中
        Provider 的 token 取得，原本三處各自對 storage 重新查一次同一批
        資料，這裡改成算一次、往下傳給需要的地方使用。

        `owner`（AUTH-04／#311）：省略時沿用既有行為（查
        `identity_resolver()` 解出的這次請求自己的 owner——Settings
        端點等既有呼叫端不受影響）；`_iv_history_gate()` 是唯一會顯式
        傳入 protected owner id 的呼叫端，向它借用已驗證的 Historical
        IV credential。"""
        db = _db()
        resolved_owner = owner if owner is not None else identity_resolver()
        return {p.id: db.get_credential(p.id, owner=resolved_owner)
               for p in providers.SUPPORTED_PROVIDERS}

    def _known_secrets(*, credentials: dict[str, ProviderCredential | None] | None = None
                       ) -> tuple[str, ...]:
        """目前現行的祕密值——provider token、`DATABASE_URL` 家族環境
        變數的值（DG-03／#146），以及 AUTH-02／AUTH-03（#309／#310）
        的兩把角色密碼（`ADMIN_SECRET` 已隨舊機制整組退役，不再是
        現行祕密值）。這是 redaction 白名單以外的最後一道防線：即使
        某個字串意外落在白名單欄位裡，只要逐字等於這裡的任何一個值，
        一樣會被換成 `[redacted]`——安全考量明文要求這兩把密碼也
        涵蓋在內（不得進 log／diagnostic／回應 body）。

        `credentials` 可選——傳入時直接使用（PERF-01／#177，呼叫端已經
        算過一次），不傳時照舊自己查一次，行為不變。"""
        creds = credentials if credentials is not None else _credential_map()
        tokens = tuple(cred.token for cred in creds.values() if cred is not None)
        role_passwords = diagnostics.secret_forms(_effective_superuser_password,
                                                  _effective_superadmin_password,
                                                  _effective_source_hmac_secret)
        return tokens + role_passwords + database_url_candidates()

    def _flush_diagnostics(diag: _CollectingDiagnostics) -> dict:
        """這次 request 收集到的 events 依優先序選出 `kept`（per-request
        上限，#146），組出要塞進回應的 `diagnostics` 欄位——回應永遠用
        完整的 `kept`，畫面上看到的是這次 request 實際發生過的全部
        重要事件。

        PERF-02（#178）：`kept` 不是原封不動全部落盤——`_select_for_
        storage()` 只留 `warning`／`error`，`info` 事件不佔用資料庫寫入
        次數（這個過濾只影響「寫進資料庫」這一步，不影響上面回應用的
        `kept`，也不動 `_select_for_persistence()` 既有的三層優先序）。
        批次寫入取代逐筆呼叫 `append_diagnostic()`。
        """
        kept = _select_for_persistence(diag.events)
        try:
            _db().append_diagnostics(_select_for_storage(kept))
        except Exception:  # noqa: BLE001 — 落盤失敗不影響這次回應
            pass
        return {"correlation_id": diagnostics.current_correlation_id(),
               "events": [_diagnostic_json(e) for e in kept]}

    def _iv_diagnostics_emitters(
            diag: _CollectingDiagnostics, *,
            credentials: dict[str, ProviderCredential | None] | None = None,
    ) -> tuple[Callable, Callable]:
        """建立 exact-contract／legacy 兩個 subsystem 各自的 emit closure
        （HIVR-03／#162 既有的兩線分離）。T11（#194）從 `iv_history()`
        內嵌的 `_make_emit` 抽出，供新增的 `/iv-history/backfill` 端點
        共用同一套 redaction 邏輯，不必各自重寫一份。

        `credentials`（AUTH-04／#311 起）：呼叫端必須傳入**實際流向
        vendor 呼叫的那份 credential map**——`_iv_history_gate()` 通過
        角色與 protected owner 檢查後借用的是 protected owner 的
        token，不是這次請求自己（可能沒有任何 credential）的 owner，
        redaction 白名單因此也必須基於同一份 map，否則借來的 token
        萬一意外出現在例外訊息裡（例如 vendor 連線瞬斷）將不會被
        遮蔽——這是本票 Security considerations 的直接落地。"""
        secrets = _known_secrets(credentials=credentials)

        def _make_emit(subsystem: str):
            def _emit(*, stage: str, severity: str, message: str,
                     user_facing: bool | None = None, **context):
                return diagnostics.emit(diag, subsystem=subsystem,
                                        stage=stage, severity=severity,
                                        message=message, ts=now_utc_iso(),
                                        secrets=secrets,
                                        user_facing=user_facing, **context)
            return _emit

        return (_make_emit(diagnostics.SUBSYSTEM_EXACT_CONTRACT),
               _make_emit(diagnostics.SUBSYSTEM_LEGACY_REANCHOR))

    # 未達 Super User，或找不到唯一 protected owner，或該 owner 的
    # Historical IV 尚未啟用——三種情況對外必須逐位元相同（AUTH-04／
    # #311 AC：Normal User 行為不變、且不得洩漏「哪一種原因」），故
    # 共用同一句既有訊息，不新增第二種措辭。
    _HISTORICAL_IV_DISABLED_DETAIL = (
        "Historical IV 未啟用——請在設定頁選擇自訂資料源並通過測試連線")

    def _iv_history_gate(
            scenario_id: str, candidate_key: str, *, request: Request,
            diag: _CollectingDiagnostics,
    ) -> tuple:
        """iv-history 相關端點共用的權限 gate＋candidate 查找（T11／#194
        從 `iv_history()` 抽出，供新增的 `/iv-history/backfill` 端點
        共用——兩個端點面對同一個 scenario_id／candidate_key 因此不會
        給出不一致的答案）。

        AUTH-04（#311）：這個劇本／候選本身仍是**這次請求自己的
        owner**（`identity_resolver()`）名下的——只有 Historical IV
        credential／settings 的讀取來源改成借用 protected owner。
        `_require(scenario_id)` 必須排在角色檢查**之前**，維持既有
        404（劇本不存在／不屬於自己）優先於 403 的既有順序，Normal
        User 對不存在的 scenario_id 因此依然先拿到 404，不會因為新增
        的角色檢查而變成 403。

        角色檢查通過**之前**不觸碰 `list_owners()`／任何 owner 的
        credential——即使只是「有沒有 protected owner 存在」這種
        存在性資訊，也不該讓 Normal User 的請求觸發查詢（票面
        Security considerations）。

        candidate 找不到時已經把 diagnostics flush 進 storage 才拋
        404（呼叫端不需要再處理這件事）。回傳
        `(sc, rec, cand, provider, token, known_expiries, emit_exact,
        emit_legacy)`。
        """
        sc = _require(scenario_id)

        role = superuser.current_role()
        if role < superuser.Role.SUPERUSER:
            raise HTTPException(status_code=403,
                                detail=_HISTORICAL_IV_DISABLED_DETAIL)

        protected_owner = _the_protected_owner_id(_db().list_protected_owners())
        if protected_owner is None:
            raise HTTPException(status_code=403,
                                detail=_HISTORICAL_IV_DISABLED_DETAIL)

        creds = _credential_map(owner=protected_owner)
        emit_exact, emit_legacy = _iv_diagnostics_emitters(
            diag, credentials=creds)
        settings_view = _settings_view(credentials=creds, owner=protected_owner)
        if not settings_view["historical_iv_enabled"]:
            raise HTTPException(status_code=403,
                                detail=_HISTORICAL_IV_DISABLED_DETAIL)

        rec = _db().latest_result(scenario_id, owner=identity_resolver())
        if rec is None:
            raise HTTPException(status_code=404, detail="這個劇本還沒有分析結果")
        cand = store.find_candidate(rec.view, candidate_key)
        groups_scanned = sum(len(r.get("expiry_top10") or [])
                             for r in rec.view.get("results") or [])
        emit_exact(stage="candidate_lookup",
                  severity="info" if cand is not None else "error",
                  message="找到候選" if cand is not None else "找不到候選",
                  scenario_id=scenario_id, candidate_key=candidate_key,
                  found=cand is not None, groups_scanned=groups_scanned)
        if cand is None:
            _flush_diagnostics(diag)
            raise HTTPException(status_code=404,
                                detail=f"找不到候選：{candidate_key}")

        provider = settings_view["historical_iv"]["provider"]
        token = creds[provider].token

        # `expiry_counts` 掛在每個策略結果（`results[i]`）底下，不是
        # view 頂層——這裡只要「有哪些到期日」，跨策略去重即可。
        known_expiries = sorted({
            e for r in rec.view.get("results") or []
            for e, _ in r.get("expiry_counts") or []
        })
        return (sc, rec, cand, provider, token, known_expiries,
               emit_exact, emit_legacy)

    def _iv_pipeline_ports() -> tuple:
        """`ivpipeline` 認得的 Vendor／Storage port 組裝（T11／#194 從
        `iv_history()` 抽出，`/iv-history/backfill` 共用同一套接線，
        兩個端點打到同一組資料源與 storage adapter）。回傳
        `(vendor, storage_ports)`。"""
        db = _db()
        # `ivpipeline` 的 port 型別只認識未包裝的關鍵字參數／原始形狀——
        # `save_contract_history`／`save_iv_backfill_run`／
        # `save_iv_observation` 三個 storage 寫入方法在 `Storage` 這一層
        # 收的是各自的 dataclass，這裡用小轉接 lambda 包起來，模組本身
        # 不需要認識 `api_app.storage` 的型別。
        vendor = ivpipeline.VendorPorts(
            historical_surface=historical_surface,
            contract_history=contract_history,
            rate_curve_rows=_cached_rate_curve_rows(),
            dividend_loader=_dividend_loader(),
        )
        storage_ports = ivpipeline.StoragePorts(
            get_contract_history=db.get_contract_history,
            save_contract_history=lambda **kw:
                db.save_contract_history(ContractHistory(**kw)),
            get_iv_backfill_run=db.get_iv_backfill_run,
            save_iv_backfill_run=lambda symbol, ran_on, outcome, note:
                db.save_iv_backfill_run(IvBackfillRun(
                    symbol=symbol, ran_on=ran_on, outcome=outcome, note=note)),
            iv_observation_dates=db.iv_observation_dates,
            save_iv_observation=lambda symbol, observed_on, surface, fetched_at:
                db.save_iv_observation(IvObservation(
                    symbol=symbol, observed_on=observed_on, surface=surface,
                    fetched_at=fetched_at)),
            iv_observations=db.iv_observations,
        )
        return vendor, storage_ports

    @app.get("/api/scenarios/{scenario_id}/iv-history")
    def iv_history(scenario_id: str, candidate_key: str, request: Request) -> dict:
        """候選的 Historical IV 完整回應（Exact-Contract Series 逐腿＋
        Legacy (tenor, delta) Re-anchor Series）。

        T10（#192）：金融決策邏輯全部下沉到 `ivpipeline.build_iv_history()`
        （T05／#189 建置、已由 `tests/test_ivpipeline_parity.py` 證明與
        切換前的內嵌編排逐位元一致）——這裡只做 HTTP 邊界的事：權限
        gate、candidate 404、把 `create_app()` 收到的資料源與 storage
        接成 `ivpipeline` 認得的 port 形狀、呼叫模組、把 diagnostics
        信封疊上去。

        資料來自 **per-symbol 快取**（#129）：同一 ticker 的所有 Scenario
        共用同一份 Legacy 家族歷史，各自只是投影到自己的座標；
        Exact-Contract 家族則是逐張合約各自快取（HIVT-02／#153）。

        **閘門**（AUTH-04／#311 起）：角色必須至少 Super User，且存在
        唯一一個 protected owner 且該 owner 的 Historical IV 已啟用，
        缺一不可；三種未通過的情況一律回同一句既有 403（
        `_iv_history_gate()`），一個 vendor 請求都不發。這個劇本／
        候選本身仍是這次請求自己的 owner 名下——只有 credential 來源
        改為借用 protected owner，見 `_iv_history_gate()` docstring。

        T11（#194，兩段式補建 P3-a）：**Legacy 家族的冷 backfill 不再
        同步夾在這個請求裡**——這裡只讀「今天跑過了嗎」（`backfill_
        pending` 欄位），既有歷史立刻回傳把圖畫出來；真正觸發補建交給
        `POST .../iv-history/backfill`。Exact-Contract 家族的漸進式
        `ensure_contract_history()` 不受影響，仍在這個請求內同步跑
        （成本只補缺口、不是整批冷抓）。

        回應的 `status`（`ok`／`quota`／`vendor`）只描述**最近一次
        backfill 嘗試**的結果，不代表資料能不能看——已快取的觀測算出的
        percentile 不因今天補不下去就被藏起來（#133）。

        **`diagnostics`（DG-03／#146）**：這次 request 產生的 sanitized
        events，跟資料一起回——目前最常見的症狀是 HTTP 200 但資料是空
        的，詳情不夾在回應裡的話，前端得先猜這次的 correlation id 是
        什麼才查得到。
        """
        diag = _CollectingDiagnostics()
        gate = _iv_history_gate(scenario_id, candidate_key,
                                request=request, diag=diag)
        sc, rec, cand, provider, token, known_expiries, emit_exact, emit_legacy = gate

        vendor, storage_ports = _iv_pipeline_ports()
        payload = ivpipeline.build_iv_history(
            symbol=sc.symbol, candidate=cand, spot=rec.view["meta"]["spot"],
            known_expiries=known_expiries, provider=provider, token=token,
            today=ny_today(), now_utc_iso=now_utc_iso,
            vendor=vendor, storage=storage_ports,
            emit_exact=emit_exact, emit_legacy=emit_legacy)

        diag_payload = _flush_diagnostics(diag)
        return {**payload, "diagnostics": diag_payload}

    @app.post("/api/scenarios/{scenario_id}/iv-history/backfill")
    def iv_history_backfill(scenario_id: str, candidate_key: str,
                            request: Request) -> dict:
        """T11（#194，兩段式補建 P3-a）：Legacy (tenor, delta) 家族的
        獨立補建進入點——`GET .../iv-history` 不再同步觸發這件事（見
        該端點回應裡的 `backfill_pending`），前端在收到 `backfill_
        pending: true` 時另外呼叫這裡，完成後重打一次
        `GET .../iv-history` 就能看到補全後的圖表。

        Progressive Backfill 本身（配額、取樣排程、到期日梯子演算法）
        完全不變——這裡呼叫的就是既有 `backfill_iv()`（`ivpipeline.
        run_legacy_backfill`），連同它既有的「今天已經跑過就直接沿用
        結論」短路：同一個 symbol 同一天重複呼叫這個端點不會重複燒
        vendor 額度，這個保證在引擎層、不是靠這裡另外擋一次。

        閘門與 candidate 查找跟主端點共用同一套規則（`_iv_history_
        gate()`）——AUTH-04（#311）起同樣要求角色至少 Super User＋
        存在唯一 protected owner 且已啟用，未過一樣 403、候選找不到
        一樣 404，兩個端點面對同一個 scenario_id／candidate_key 不會
        給出不一致的答案。
        """
        diag = _CollectingDiagnostics()
        gate = _iv_history_gate(scenario_id, candidate_key,
                                request=request, diag=diag)
        sc, rec, cand, provider, token, known_expiries, emit_exact, emit_legacy = gate

        vendor, storage_ports = _iv_pipeline_ports()
        target_expirations = ivpipeline.legacy_target_expirations(
            cand, known_expiries, ny_today())
        outcome, note = ivpipeline.run_legacy_backfill(
            sc.symbol, provider, token, target_expirations,
            today=ny_today(), now_utc_iso=now_utc_iso,
            vendor=vendor, storage=storage_ports, emit=emit_legacy)

        diag_payload = _flush_diagnostics(diag)
        return {"outcome": outcome, "note": note, "diagnostics": diag_payload}

    # ---------- 設定：資料源與 Provider credential（Settings／#124） ----------

    def _settings_view(*, credentials: dict[str, ProviderCredential | None] | None = None,
                       owner: str | None = None) -> dict:
        """設定頁的完整 view dict。

        **這裡是 token 的邊界**：回應只帶 `providers.mask_token()` 的遮罩
        形式，完整 token 不曾出現在任何欄位裡（#124 硬性 AC，有測試明文
        斷言）。`credentials` 回應欄位以 **provider** 為 key，不是以資料
        用途為 key——兩列選同一個 Provider 時看到的是同一筆，前端因此
        不會要求使用者輸入同一把 token 兩次。

        `credentials` 參數（PERF-01／#177）：呼叫端已經算過一次 provider
        → credential 的對照時可以直接傳進來，不傳就照舊自己查一次
        （`_credential_map()`），行為不變——只有 `credential` 這批資料
        會被重用，`get_verification()` 仍然照舊逐一查（沒有重複讀取的
        問題，`_known_secrets()` 不需要驗證結果）。

        `owner`（AUTH-04／#311）：同 `_credential_map()`——省略時查
        `identity_resolver()`，`_iv_history_gate()` 才會顯式傳入
        protected owner id。"""
        db = _db()
        resolved_owner = owner if owner is not None else identity_resolver()
        stored = db.get_settings(owner=resolved_owner)
        usages = {
            providers.MARKET_DATA:
                stored.market_data if stored else UsageSetting(mode=providers.MODE_DEFAULT),
            providers.HISTORICAL_IV:
                stored.historical_iv if stored else UsageSetting(mode=providers.MODE_DEFAULT),
        }
        creds_map = (credentials if credentials is not None
                    else _credential_map(owner=resolved_owner))
        creds: dict[str, dict] = {}
        for p in providers.SUPPORTED_PROVIDERS:
            got = creds_map[p.id]
            checked = db.get_verification(p.id, owner=resolved_owner)
            creds[p.id] = {
                "configured": got is not None,
                "masked": providers.mask_token(got.token) if got else None,
                "updated_at": got.updated_at if got else None,
                # 三態（#125）：沒 credential ＝未設定；有 credential 但
                # 沒測過＝尚未驗證；測過就是它的結果。刻意不把「沒測過」
                # 當成「已連線」——那是在替使用者宣稱一件沒驗證過的事。
                "status": ("unset" if got is None
                           else "unverified" if checked is None
                           else "ok" if checked.ok else "failed"),
                "reason": checked.reason if checked else None,
                "checked_at": checked.checked_at if checked else None,
            }

        # Market Data 實際生效的來源（#125）：選了自訂但那家不可用時，
        # 分析走的是預設 Cboe——這件事必須說出來，不能靜默退回。
        md = usages[providers.MARKET_DATA]
        fallback = _market_data_fallback(md, creds)

        return {
            "supported_providers": [{"id": p.id, "label": p.label}
                                    for p in providers.SUPPORTED_PROVIDERS],
            **{usage: {"mode": u.mode, "provider": u.provider,
                       "default_label": providers.DEFAULT_LABELS[usage]}
               for usage, u in usages.items()},
            "credentials": creds,
            "market_data_effective": fallback,
            # #126：Historical IV 模組解不解鎖，由後端算好給一個旗標。
            # 前端不自己重推這條規則——推兩份遲早會漂移，而漂移的後果是
            # 「畫面以為鎖著、其實已經發了請求」這種正好違反 AC 的狀態。
            "historical_iv_enabled": _historical_iv_enabled(
                usages[providers.HISTORICAL_IV], creds),
            # OS-02（#391）：沒存過就是預設；選項清單與預設值也由後端給，
            # 前端不自己寫一份母體文案或家族清單。
            "opportunity_search": _opp_effective(
                stored.opportunity_search if stored else None),
            "opportunity_search_options": opportunity_settings.options(_enabled_families()),
            "updated_at": stored.updated_at if stored else None,
        }

    # ---------- 機會搜尋：共識清單（OS-03／#392） ----------

    def _require_opportunity_role() -> None:
        """資料顯示授權未確認前只開放 SU／SA（#389 §7）；Normal 回 403。"""
        if superuser.current_role() < superuser.Role.SUPERUSER:
            raise HTTPException(status_code=403,
                                detail="分析師頁目前只開放 Super User／Super Admin")

    @app.get("/api/opportunity/consensus")
    def opportunity_consensus() -> dict:
        """共識清單：只讀全站共識快取、不打上游；讀取時才套用這位使用者的
        兩道門檻（`opportunity_search` 設定），改門檻立即生效。"""
        _require_opportunity_role()
        stored = _db().get_settings(owner=identity_resolver())
        opportunity = _opp_effective(
            stored.opportunity_search if stored else None)
        view = consensus_cache.consensus_view(
            _db(), analyst_source, opportunity, ny_today(),
            rules=_effective_consensus_rules,
            target_month_rule=_effective_target_month_rule,
            refresh_symbols=(_consensus_update_universe()
                             if analyst_source is not None else None))
        return {**view, "auto_update": _auto_update_view()}

    @app.put("/api/opportunity/analyst-auto-update")
    def set_analyst_auto_update(body: AnalystAutoUpdateRequest) -> dict:
        """分析師資料自動更新頻率（全站共用的排程，只有 Super Admin 能改；比照全域策略管理）。"""
        _require_opportunity_role()
        superuser.require_role(superuser.Role.SUPERADMIN)
        if body.frequency not in analyst_auto_update.FREQUENCIES:
            raise HTTPException(status_code=400, detail=f"不認得的更新頻率：{body.frequency}")
        _db().set_system_setting(analyst_auto_update.SETTING_KEY, {"frequency": body.frequency},
                                 now=_iso(_now_dt()))
        return _auto_update_view()

    # ---------- 我的關注（V3-02／#411） ----------

    def _watchlist_view(owner: str) -> dict:
        """這位使用者的關注清單：每檔附公司名（S&P 500 才有）、是否在 S&P
        500、是否在每日更新範圍裡，以及共識快取裡的資料（只讀快取、不打上游；
        `gate` 依他自己的門檻算，但**不影響**是否列出——關注不受門檻限制）。"""
        stored = _db().get_settings(owner=owner)
        entries = list((stored.opportunity_watch if stored else None) or ())
        symbols = watchlist.symbols(entries)
        opportunity = _opp_effective(
            stored.opportunity_search if stored else None)
        consensus = ({i["symbol"]: i for i in consensus_cache.watch_items(
            _db(), analyst_source, symbols, opportunity, ny_today(),
            target_month_rule=_effective_target_month_rule)}
            if analyst_source is not None else {})
        in_scope = (set(_consensus_update_universe())
                    if analyst_source is not None else set())
        return {
            "items": [{"symbol": e["symbol"], "added_at": e.get("added_at"),
                       "name": watchlist.NAMES.get(e["symbol"]),
                       "in_sp500": e["symbol"] in watchlist.NAMES,
                       "in_refresh_scope": e["symbol"] in in_scope,
                       "consensus": consensus.get(e["symbol"])}
                      for e in entries],
            "limit": watchlist.PER_OWNER_CAP,
            "source": ({"configured": True, "name": analyst_source.name,
                        "is_fixture": bool(analyst_source.is_fixture)}
                       if analyst_source is not None else
                       {"configured": False, "name": None, "is_fixture": False}),
        }

    def _watch_error(e: watchlist.WatchlistError, status: int) -> HTTPException:
        return HTTPException(status_code=status,
                             detail={"code": e.code, "message": e.message})

    @app.get("/api/opportunity/watchlist")
    def opportunity_watchlist() -> dict:
        _require_opportunity_role()
        return _watchlist_view(identity_resolver())

    @app.get("/api/opportunity/watchlist/suggest")
    def opportunity_watchlist_suggest(q: str = "") -> dict:
        """輸入時的建議（只比對 S&P 500 名單，不打上游）。其他美股直接用代號
        加入，由前端提示。"""
        _require_opportunity_role()
        return {"items": watchlist.suggest(q[:40])}

    @app.post("/api/opportunity/watchlist", status_code=201)
    def opportunity_watchlist_add(body: WatchlistAddRequest, response: Response) -> dict:
        """加入「我的關注」。格式不對 400；超過每人上限或全站更新範圍上限
        409（不讓關注把成分股擠出每日更新範圍，也不突破上游保護）。已在清單裡
        200（冪等）。加入後這檔就在每日更新範圍裡：從沒抓過的股票在公平輪替
        中排最前面，下一次更新優先處理。"""
        _require_opportunity_role()
        try:
            symbol = watchlist.normalize(body.symbol)
        except watchlist.WatchlistError as e:
            raise _watch_error(e, 400) from None
        owner = _persistent_owner()
        full = consensus_cache.full_refresh_universe(_db())
        if (symbol not in full
                and len(full) >= _effective_consensus_refresh_symbol_cap):
            raise HTTPException(status_code=409, detail={
                "code": "global_cap",
                "message": (f"全站每日更新範圍已滿（{_effective_consensus_refresh_symbol_cap} 檔），"
                            "暫時無法加入新的股票")})
        added = {"value": False}

        def merged(stored: DataSourceSettings | None) -> DataSourceSettings:
            items, added["value"] = watchlist.add(
                stored.opportunity_watch if stored else None, symbol, now_utc_iso())
            base = stored or DataSourceSettings(
                market_data=UsageSetting(mode="default", provider=None),
                historical_iv=UsageSetting(mode="default", provider=None),
                updated_at=now_utc_iso(), owner_id=owner)
            return dataclasses.replace(base, opportunity_watch=items,
                                       updated_at=now_utc_iso(), owner_id=owner)

        try:
            _db().update_settings(owner, merged)
        except watchlist.WatchlistError as e:
            raise _watch_error(e, 409) from None
        if not added["value"]:
            response.status_code = 200
            return _watchlist_view(owner)       # 已在清單裡：沒有新增，不補齊、0 請求
        # V3.1-T0（#430）：新增當下才補齊（只補缺的、失敗不讓加入失敗）。
        return {**_watchlist_view(owner), "auto_fill": _fill_watch(symbol)}

    @app.delete("/api/opportunity/watchlist/{symbol}")
    def opportunity_watchlist_remove(symbol: str) -> dict:
        """移出「我的關注」（冪等）。已存的共識與選擇權資料不刪；一檔股票從
        所有人的關注移除、又不在 S&P 500 或自訂清單時，就退出每日更新範圍。"""
        _require_opportunity_role()
        try:
            canonical = watchlist.normalize(symbol)
        except watchlist.WatchlistError as e:
            raise _watch_error(e, 400) from None
        owner = _persistent_owner()
        current = _db().get_settings(owner=owner)
        if current is not None and canonical in watchlist.symbols(current.opportunity_watch):
            class _Gone(Exception):
                pass

            def merged(stored: DataSourceSettings | None) -> DataSourceSettings:
                if stored is None:      # 設定列在這中間被刪了（例如刪除我的資料）：沒東西可移
                    raise _Gone
                items, _ = watchlist.remove(stored.opportunity_watch, canonical)
                return dataclasses.replace(stored, opportunity_watch=items,
                                           updated_at=now_utc_iso(), owner_id=owner)

            try:
                _db().update_settings(owner, merged)
            except _Gone:
                pass
        return _watchlist_view(owner)

    # ---------- 排行榜（V3-04／#413） ----------

    def _analyst_source_view() -> dict:
        if analyst_source is None:
            return {"configured": False, "name": None, "is_fixture": False}
        return {"configured": True, "name": analyst_source.name,
                "is_fixture": bool(analyst_source.is_fixture)}

    def _parse_families(raw: str | None, default: Sequence[str]) -> list[str]:
        enabled = _enabled_families()
        if raw is None or not raw.strip():
            return [f for f in enabled if f in default] or list(enabled)
        picked = list(dict.fromkeys(p.strip() for p in raw.split(",") if p.strip()))
        unknown = [p for p in picked if p not in FAMILIES]
        if unknown or not picked:
            raise HTTPException(status_code=400,
                                detail=f"不認得的策略類型：{'、'.join(unknown) or '（空白）'}")
        _policy_refuse(picked, enabled)        # V3.1-T1：停用的策略類型回 422
        return [f for f in enabled if f in picked]

    @app.get("/api/opportunity/leaderboard")
    def opportunity_leaderboard(families: str | None = None, sort: str | None = None,
                                direction: str | None = None, offset: int = 0,
                                limit: int = leaderboard.DEFAULT_PAGE) -> dict:
        """機會頁排行榜：我的關注與系統推薦兩區，每個勾選的策略類型一張獨立
        排行榜。只讀背景分析存好的結果與共識快取——**不打上游**。`offset`／
        `limit` 只作用在系統推薦（「顯示更多」）；我的關注全部回。"""
        _require_opportunity_role()
        owner = identity_resolver()
        db = _db()
        stored = db.get_settings(owner=owner)
        opportunity = _opp_effective(
            stored.opportunity_search if stored else None)
        picked = _parse_families(families, opportunity["strategies"])
        sort_key = sort or opportunity["sort"]
        if sort_key not in opportunity_settings.SORTS:
            raise HTTPException(status_code=400, detail=f"不認得的排序：{sort_key}")
        if direction is not None and direction not in opportunity_search.DIRECTIONS:
            raise HTTPException(status_code=400, detail=f"不認得的排序方向：{direction}")
        direction = direction or opportunity_search.DEFAULT_DIRECTIONS[sort_key]
        offset = max(0, offset)
        limit = max(1, min(limit, leaderboard.MAX_PAGE))
        base = {"families": picked, "sort": sort_key, "direction": direction,
                "sort_options": opportunity_settings.sort_options(),
                "scope_note": "每檔股票分別列出各策略類型的最佳策略；展開可看引擎已分析的其他合格策略"}
        if analyst_source is None:
            return {**base, "source": _analyst_source_view(),
                    "message": consensus_cache.NOT_CONFIGURED_MESSAGE,
                    "watch": {"boards": {}, "symbols": []},
                    "picks": {"boards": {}, "symbols": []}}
        today = ny_today()
        td = consensus_cache.trading_day(today).isoformat()
        watch_symbols = watchlist.symbols(stored.opportunity_watch if stored else None)
        # V3.1-T14（#435）：推薦名單、共識摘要與策略結果全部出自**已發布版本**，在一次一致性讀取
        # 裡讀完——掃描期間分析師資料逐檔更新不會提前改變排行榜，發布到一半也讀不到半新半舊。
        with db.snapshot_read():
            universe = search_universe.resolve_universe(opportunity).symbols
            all_symbols = list(dict.fromkeys([*universe, *watch_symbols]))
            # DB-01（#469）：每一種資料**一次請求只讀一次**——更新狀態讀一次、已發布版本的完整快照讀一次；
            # 「有沒有更新版」只比版本識別，只有「最新版本不同於已發布」的那幾檔才補讀完整快照（`latest_snapshots`）。
            published = consensus_cache.published_snapshots(db, analyst_source, all_symbols)
            states = db.consensus_refresh_states()
            pick_symbols = [i["symbol"] for i in consensus_cache.selected_items(
                db, analyst_source, opportunity, today,
                target_month_rule=_effective_target_month_rule, snapshots=published, states=states)]
            items = {i["symbol"]: i for i in consensus_cache.watch_items(
                db, analyst_source, list(dict.fromkeys([*watch_symbols, *pick_symbols])),
                opportunity, today, target_month_rule=_effective_target_month_rule,
                snapshots=published, states=states)}
            latest = consensus_cache.latest_snapshots(db, analyst_source, list(items), published=published)
            # 只讀畫面上這幾檔（我的關注＋系統推薦）的分析結果：排行榜只會 `records.get(這幾檔)`，其餘列讀回來也用不到。
            records = db.opportunity_analyses_for(list(items))
            _mark_newer_consensus(items, latest, opportunity, today, states=states)
            scheduled = {*_default_recommended_among(db, list(items), latest, states, today),
                         *db.opportunity_watch_symbols()}
        common = dict(records=records, items=items, trading_day=td, now_iso=_iso(_now_dt()),
                      sort=sort_key, direction=direction, names=watchlist.NAMES,
                      policy=opportunity_analysis_policy, scheduled=scheduled,
                      enabled=_enabled_families())
        picks_full = leaderboard.boards(pick_symbols, picked, **common,
                                        other={s: {"watched": True} for s in watch_symbols})
        pick_ranks = leaderboard.ranks(picks_full)
        watch_boards = leaderboard.boards(
            watch_symbols, picked, **common,
            other={s: {"picks_rank": pick_ranks.get(s, {})} for s in pick_symbols})
        picks_page = {f: {**b, "entries": b["entries"][offset:offset + limit],
                          "offset": offset, "limit": limit}
                      for f, b in picks_full.items()}
        watch_boards = {f: {**b, "offset": 0, "limit": None} for f, b in watch_boards.items()}
        # V3.3-C（#449）：每一列的精簡 Trend Chart 資料**隨這一次回應批次帶回**——只有目前分頁顯示的列
        # （我的關注全部＋系統推薦這一頁）；與列同一個已發布共識版本；只讀資料庫，0 次上游。
        page_symbols = [e["symbol"] for b in (*watch_boards.values(), *picks_page.values())
                        for e in b["entries"]]
        trends = consensus_cache.trend_views(
            db, analyst_source, items, published, page_symbols, opportunity,
            rules=_effective_consensus_rules)
        return {**base,
                "source": _analyst_source_view(),
                "trading_day": td,
                # 美東現在是不是常規交易時段（只看時鐘，不是資料時間）：#425 在「刷新全部」開始前
                # 提醒使用者休市時選擇權報價可能不足。
                "market_open": market_session.market_open(_now_dt()),
                # 最近一次發布的掃描：頂端標示「完整結果」「部分結果：N 檔已更新、M 檔沿用上次
                # 結果」或「不完整：分析師資料未全部更新」，附發布時間（V3.1-T8／#425）。
                "scan": _scan_view(db.latest_published_scan()),
                "thresholds": {"percentile_max": opportunity["percentile_max"],
                               "dispersion_max": opportunity["dispersion_max"]},
                "watch": {"boards": watch_boards, "symbols": watch_symbols},
                "picks": {"boards": picks_page, "symbols": pick_symbols},
                "trends": trends}

    @app.get("/api/opportunity/leaderboard/{symbol}")
    def opportunity_leaderboard_detail(symbol: str, family: str) -> dict:
        """展開一檔：該策略類型引擎保留的其他合格策略（`kept`／`shown`）與
        共識明細。只讀、不打上游。"""
        _require_opportunity_role()
        if family not in FAMILIES:
            raise HTTPException(status_code=400, detail=f"不認得的策略類型：{family}")
        _policy_refuse([family], _enabled_families())
        canonical = canonical_symbol(symbol)
        if analyst_source is None:
            raise HTTPException(status_code=409, detail=consensus_cache.NOT_CONFIGURED_MESSAGE)
        stored = _db().get_settings(owner=identity_resolver())
        opportunity = _opp_effective(
            stored.opportunity_search if stored else None)
        today = ny_today()
        db = _db()
        with db.snapshot_read():                       # #435：同一個已發布版本、一次讀完
            published = consensus_cache.published_snapshots(db, analyst_source, [canonical])
            states = db.consensus_refresh_states()
            items = consensus_cache.watch_items(
                db, analyst_source, [canonical], opportunity, today,
                target_month_rule=_effective_target_month_rule, snapshots=published, states=states)
            latest = consensus_cache.latest_snapshots(db, analyst_source, [canonical], published=published)
            rec = db.opportunity_analyses_for([canonical]).get(canonical)      # DB-01：只讀這一檔，不讀全部分析結果
            # V3.1-T16（#437）：第一層直接顯示個別券商、Yahoo 對照與 60 個月序列——同一個已發布
            # 版本、同一次一致性讀取（巢狀 snapshot_read 併入這一個），展開時不必再打第二個端點。
            consensus_detail = consensus_cache.detail_view(
                db, analyst_source, canonical, opportunity, today,
                rules=_effective_consensus_rules,
                target_month_rule=_effective_target_month_rule, states=states)
            _mark_newer_consensus({i["symbol"]: i for i in items}, latest, opportunity, today, states=states)
            scheduled = {*_default_recommended_among(db, [canonical], latest, states, today),
                         *db.opportunity_watch_symbols()}
        return {**leaderboard.detail(
            canonical, family, rec=rec,
            item=items[0] if items else None,
            trading_day=consensus_cache.trading_day(today).isoformat(),
            now_iso=_iso(_now_dt()), names=watchlist.NAMES,
            policy=opportunity_analysis_policy, scheduled=scheduled,
            enabled=_enabled_families()),
            "market_open": market_session.market_open(_now_dt()),
            "analyst_source": _analyst_source_view(),
            "consensus_detail": consensus_detail}

    @app.post("/api/opportunity/save-as-scenario", status_code=201)
    def save_opportunity_as_scenario(req: SaveOpportunityScenarioRequest) -> dict:
        """V3.1-T12（#433）：把排行榜上被點的那一列存成劇本，**直接保留原始推薦與計算依據**。

        0 次上游請求、0 次重新計算：讀已發布的機會分析記錄、原樣複製那一列；目標價與月份就是那一列
        的參數，策略類型帶全部已啟用的（V3.5 D2）。建立走一般建立的同一套規則（額度、目標月份、策略政策）。
        建立後**不自動補齊**——完整計算機分析只在使用者主動「重新整理」時才跑。"""
        _require_opportunity_role()
        canonical = canonical_symbol(req.symbol)
        db = _db()
        with db.snapshot_read():
            rec = db.opportunity_analyses().get(canonical)
        row = opportunity_search.published_row(
            rec, family=req.family, candidate_key=req.candidate_key)
        if rec is None or rec.computed_at is None:
            raise HTTPException(status_code=404, detail="這檔還沒有分析師頁的分析結果，沒有可以存的推薦")
        # V3.3-B（#448）：使用者看到的那一列已經不是現在發布的那一份（重新分析、共識換版、候選消失）→ 409。
        # **不默默換成排行榜上現在的另一個候選**：存下去的必須是使用者實際點的那一列與它的原始計算依據。
        changed = (row is None
                   or (req.computed_at is not None and req.computed_at != rec.computed_at)
                   or (req.consensus_snapshot_id is not None
                       and req.consensus_snapshot_id != rec.consensus_snapshot_id))
        if changed:
            raise HTTPException(status_code=409, detail={
                "stage": "recommendation_changed", "message": RECOMMENDATION_CHANGED_MESSAGE})
        # V3.5（D2）：預設帶全部已啟用策略類型；目標價與月份仍是被點那一列的，原始推薦原樣保存。
        strategies = normalize_families(_enabled_families())
        origin = opportunity_search.scenario_origin(rec, row, saved_at=now_utc_iso(),
                                                    strategies=list(strategies))
        return _create_scenario(
            CreateScenarioRequest(**{**row["scenario"], "strategies": list(strategies)}),
            origin=origin)

    def _mark_newer_consensus(items: dict, latest: dict, opportunity: dict, today, *,
                              states: Mapping[str, ConsensusRefreshState] | None = None) -> None:
        """V3.1-T14（#435）：顯示用已發布版本，但「待重新分析」照舊依**最新**的平均目標價與目標月份
        判斷——分析師資料已更新、策略還沒重算的股票照實標示，而不是拿新共識配舊策略。"""
        newer = {s: r for s, r in latest.items()
                 if s in items and r.snapshot_id != items[s].get("snapshot_id")}
        for s_, r_ in newer.items():
            if not items[s_].get("snapshot_id"):
                # 有分析師資料、但還沒有已發布版本：照實標「尚未發布」（畫面不顯示它的共識數字）。
                items[s_]["unpublished_as_of"] = r_.as_of
        if not newer:
            return
        fresh = {i["symbol"]: i for i in consensus_cache.watch_items(
            _db(), analyst_source, list(newer), opportunity, today,
            target_month_rule=_effective_target_month_rule, snapshots=newer, states=states)}
        for symbol, it in fresh.items():
            items[symbol]["latest_mean"] = it.get("mean")
            items[symbol]["latest_target_month"] = it.get("target_month")
            items[symbol]["newer_consensus_as_of"] = it.get("as_of")

    # ---------- 手動掃描（V3.1-T8／#425 → V3.2 逐檔增量發布 #443） ----------
    #
    # 「刷新全部」一次手動操作，**逐檔**推進（沒有全量階段屏障）：每檔分析師資料更新完，就發布那一檔的共識 →
    # 篩選 → 入選的排進選擇權待辦 → 每檔策略算完就發布。每次 HTTP 呼叫只處理一批（單批時間預算），前端依
    # 回應續跑；兩種工作（analyst／options）交替，誰被擋（上游上限、限流、冷卻）就先做另一種，兩種都做不了才
    # 把掃描標為中斷。沒有排程、沒有伺服器自我串接、沒有背景自動續跑，沒有任何固定的分析檔數上限：做多少由
    # 每日 CPU 預算與上游保護決定，做不完的留在待辦。進度每完成一檔就寫入 `scan_items`（進度紀錄，不是工作
    # 佇列；V3.2 不再有「發布前的暫存結果」）。規格：docs/spec/options-scanner/manual-scan.md。
    #
    # V3.2 的未完成掃描用獨立狀態值（`running_v2`／`interrupted_v2`）：回滾後的 V3.1 程式看不到它、不會
    # 誤續跑；V3.1 形狀（`running`／`interrupted`）的未完成掃描在第一次被「繼續」或「放棄」時一次性轉換。

    def _scan_budget() -> dict:
        led = _job_gate.ledger()
        return {k: led[k] for k in ("used", "budget", "over_budget", "budget_day",
                                     "resume_at", "label")}

    def _parse_iso(value: str | None) -> datetime | None:
        if not value:
            return None
        try:
            parsed = datetime.fromisoformat(value.replace("Z", "+00:00"))
        except ValueError:
            return None
        return parsed if parsed.tzinfo is not None else parsed.replace(tzinfo=timezone.utc)

    def _analyst_progress(symbols: Sequence[str], since_iso: str) -> dict:
        """分析師資料步驟的進度：**本次掃描已成功更新**（最後成功時間 ≥ 掃描起點）的股票數；
        來自逐檔狀態（每檔處理完就已經寫入），不是另外累加的計數器。"""
        since = _parse_iso(since_iso) or _now_dt()
        states = _db().consensus_refresh_states()
        done = failed = 0
        for symbol in symbols:
            st = states.get(symbol)
            if st is None:
                continue
            ok_at = _parse_iso(st.last_success_at)
            if ok_at is not None and ok_at >= since:
                done += 1
            elif st.error and (_parse_iso(st.attempted_at) or since) >= since:
                failed += 1
        return {"total": len(symbols), "done": done, "failed": failed}

    def _scan_mode(run: ScanRun) -> str:
        return ((run.v32 or {}).get("mode")) or "full"

    def _scan_analyst_symbols(run: ScanRun) -> list[str]:
        """這個掃描**要打分析師上游**的標的：`full`／`analyst`＝整個範圍；`quotes`＝只有初始化名單（沒有
        任何已保存共識者）加上分割補更新名單（#481 D5／D6）。已有共識的標的不在裡面＝0 次分析師請求。"""
        if _scan_mode(run) != "quotes":
            return _scan_symbols(run)
        v = run.v32 or {}
        return list(dict.fromkeys([*(v.get("init_symbols") or []), *(v.get("split_refresh") or [])]))

    def _scan_symbols(run: ScanRun) -> list[str]:
        """分析師資料步驟的範圍：完整掃描＝現有更新範圍；關注掃描＝這位使用者的我的關注。"""
        universe = _consensus_update_universe()
        if run.scope == "watch":
            stored = _db().get_settings(owner=run.owner_id)
            watch = watchlist.symbols(stored.opportunity_watch if stored else None)
            allowed = set(universe)
            return [s for s in watch if s in allowed]
        return universe

    def _item_rows(items: Sequence[ScanItem], frozen: list | None = None) -> list[dict]:
        """完成率與排程用的列。`filtered`（共識已發布、未通過篩選）不是選擇權待辦，不在裡面。V3.1 形狀的
        掃描沒有 `entry`，推薦旗標從凍結名單取。"""
        recommended = {e["symbol"] for e in (frozen or []) if e.get("recommended")}
        return [{"symbol": i.symbol, "status": i.status, "result_state": i.result_state,
                 "next_try_at": i.next_try_at,
                 "recommended": (bool(i.entry.get("recommended")) if i.entry is not None
                                 else i.symbol in recommended)}
                for i in items if i.status != scan.FILTERED]

    def _scan_metrics(run: ScanRun, items: Sequence[ScanItem]) -> dict:
        progress = _analyst_progress(_scan_analyst_symbols(run), run.analyst_since)
        m = scan.compute_metrics(
            analyst_total=progress["total"], analyst_done=progress["done"],
            analyst_failed=progress["failed"], items=_item_rows(items, run.frozen_scope),
            scope=run.scope)
        m["options"]["filtered"] = sum(1 for i in items if i.status == scan.FILTERED)
        m["options"]["selected"] = sum(1 for i in items if i.status != scan.FILTERED)
        return m

    # ---- V3.2 掃描狀態（`scan_runs.v32`）：門檻與關注快照、每種工作的進度與封鎖 ----

    def _work_state(run: ScanRun) -> dict:
        work = ((run.v32 or {}).get("work")) or {}
        return {"analyst": {"done": False, "block": None, **(work.get("analyst") or {})},
                "options": {"block": None, **(work.get("options") or {})},
                "last": work.get("last")}

    def _save_v32(run_id: str, mutate) -> ScanRun | None:
        """讀最新的 `v32`、套用變更、寫回。掃描批次都在全站單一執行鎖內，一次只有一個寫入者。"""
        db = _db()
        fresh = db.get_scan_run(run_id)
        if fresh is None:
            return None
        v = json.loads(json.dumps(fresh.v32 or {"v": 2}))
        v.setdefault("work", {})
        mutate(v)
        db.update_scan_run(run_id, {"v32": v, "updated_at": _iso(_now_dt())})
        return db.get_scan_run(run_id)

    def _scan_block(run_id: str, works: Sequence[str], block: dict | None) -> None:
        """記下某種（或全部）工作被擋住的原因與可恢復時間；`None`＝解除。"""
        def mutate(v):
            for w in works:
                v["work"].setdefault(w, {})["block"] = block
        _save_v32(run_id, mutate)

    def _scan_set_last(run_id: str, work: str) -> None:
        def mutate(v):
            v["work"]["last"] = work
        _save_v32(run_id, mutate)

    def _scan_gate_snapshot(owner_id: str | None, scope: str) -> dict:
        """掃描開始時保存按下者**當下**的門檻與關注清單：掃描期間使用者改設定，不影響這次掃描已做或待做的
        判斷（#443）。"""
        stored = _db().get_settings(owner=owner_id)
        return {"watch": watchlist.symbols(stored.opportunity_watch if stored else None),
                "default": _opp_effective(None),
                "personal": (_opp_effective(stored.opportunity_search if stored else None)
                             if scope == "all" else None),
                "target_month_rule": _effective_target_month_rule,
                "enabled": list(_enabled_families())}

    def _scan_ingest(run: ScanRun) -> int:
        """對帳（冪等、0 上游）：範圍內**本次掃描已成功更新**、還沒有掃描項目的股票 → 發布這一檔的共識（只往
        較新的版本移動）→ 用掃描開始時的門檻篩選 → 入選的排進選擇權待辦、綁定這一版共識；未通過的照實記成
        `filtered`，不抓選擇權資料。一批一個交易（發布指標與掃描項目一起成功或一起不發生）。用「對帳」而不是
        「只處理這一批」：平台中途砍掉函式時，已更新成功的股票下一批仍會被補發布，不會漏。"""
        db = _db()
        gate = (run.v32 or {}).get("gate") or {}
        since = _parse_iso(run.analyst_since)
        have = {i.symbol for i in db.list_scan_items(run.scan_id)}
        states = db.consensus_refresh_states()
        todo: list[str] = []
        for s in _scan_symbols(run):
            if s in have:
                continue
            st = states.get(s)
            ok_at = _parse_iso(st.last_success_at) if st is not None else None
            if ok_at is not None and since is not None and ok_at >= since:
                todo.append(s)
        if not todo:
            return 0
        latest = db.latest_consensus_snapshots(todo, source=analyst_source.name)
        todo = [s for s in todo if s in latest]
        if not todo:
            return 0
        today = ny_today()
        rule = gate.get("target_month_rule") or _effective_target_month_rule
        default_opp = gate.get("default") or _opp_effective(None)
        default_items = {i["symbol"]: i for i in consensus_cache.watch_items(
            db, analyst_source, todo, default_opp, today, target_month_rule=rule,
            snapshots=latest)}
        personal_items = ({i["symbol"]: i for i in consensus_cache.watch_items(
            db, analyst_source, todo, gate["personal"], today, target_month_rule=rule,
            snapshots=latest)} if gate.get("personal") else {})
        records = db.opportunity_analyses_for_update(todo)
        watch = set(gate.get("watch") or [])
        enabled = gate.get("enabled") or list(_enabled_families())
        now = _iso(_now_dt())
        new_items: list[ScanItem] = []
        for n, s in enumerate(todo):
            d = default_items.get(s) or {}
            on_all = run.scope == "all"
            rec_sel = on_all and bool((d.get("gate") or {}).get("selected"))
            pers = on_all and bool(((personal_items.get(s) or {}).get("gate") or {}).get("selected"))
            watched = s in watch
            selected = watched or rec_sel or pers
            prev = records.get(s)
            cand = scan.Candidate(
                symbol=s, watched=watched, recommended=rec_sel,
                personal=pers and not watched and not rec_sel,
                has_data=bool(prev and prev.computed_at),
                est_cost=scan.estimate_cost(prev.cpu_seconds if prev else None))
            entry = scan.v2_entry(cand, mean=d.get("mean"), month=d.get("target_month"),
                                  enabled=enabled, snapshot_id=latest[s].snapshot_id)
            queued = selected and _scan_mode(run) != "analyst"   # 分析師資料更新不啟動選擇權抓取（D5）
            new_items.append(ScanItem(
                scan_id=run.scan_id, symbol=s,
                status=scan.PENDING if queued else scan.FILTERED,
                origin=cand.origin if queued else "filtered",
                position=len(have) + n, updated_at=now, entry=entry))
        # 一批一個交易：這一批每一檔「發布共識指標＋記下篩選結果」一起成功或一起不發生（比逐檔更強）；
        # 失敗就整批不留痕跡，下一次對帳重做（冪等）。
        with db.transaction():
            db.publish_consensus_forward({s: latest[s].snapshot_id for s in todo}, published_at=now)
            db.put_scan_items(run.scan_id, new_items)
        return len(todo)

    def _scan_ready(items: Sequence[ScanItem], now_iso: str) -> list[ScanItem]:
        return sorted(
            (i for i in items if i.status in (scan.PENDING, scan.COOLDOWN)
             and not (i.next_try_at and i.next_try_at > now_iso)),
            key=lambda i: scan.entry_sort_key(i.entry or {"symbol": i.symbol}, i.position))

    def _block_view(block: dict | None, now_iso: str) -> dict | None:
        if not scan.block_active(block, now_iso):
            return None
        return {"reason": block["reason"], "label": block.get("label")
                or scan.INTERRUPT_LABELS.get(block["reason"]),
                "resume_at": block["resume_at"], "message": block.get("message")}

    def _scan_view(run: ScanRun | None, items: Sequence[ScanItem] | None = None) -> dict | None:
        if run is None:
            return None
        if items is None:
            items = _db().list_scan_items(run.scan_id)
        opened = scan.is_open(run.status)
        metrics = _scan_metrics(run, items) if opened else (run.metrics or {})
        now = _now_dt()
        now_iso = _iso(now)
        started = _parse_iso(run.started_at) or now
        end = _parse_iso(run.finished_at) if run.finished_at else now
        rows = _item_rows(items, run.frozen_scope)
        cooling = scan.cooling_items(rows, now_iso)
        v2 = run.v32 is not None
        view: dict = {
            "scan_id": run.scan_id, "scope": run.scope, "mode": _scan_mode(run),
            "trigger": "auto" if _is_auto_scan(run) else "manual",
            "status": scan.public_status(run.status),
            "step": run.step, "step_number": scan.STEP_NUMBER.get(run.step), "steps_total": 5,
            "step_label": scan.STEP_LABELS.get(run.step),
            "started_at": run.started_at, "updated_at": run.updated_at,
            "published_at": run.published_at, "finished_at": run.finished_at,
            "elapsed_seconds": round(max(0.0, (end - started).total_seconds()), 1),
            "interrupt": ({"reason": run.interrupt_reason,
                           "label": scan.INTERRUPT_LABELS.get(run.interrupt_reason),
                           "resume_at": run.resume_at,
                           "message": (_lock_busy_message()
                                       if run.interrupt_reason == scan.ANOTHER_RUN_ACTIVE
                                       else None),
                           # V3.4-A：背景模式下，額度／限流類中斷會在恢復時間之後自動續跑
                           "auto_resume": bool(
                               ((run.v32 or {}).get("bg") or {}).get("mode") == scan_wake.MODE_BACKGROUND
                               and not ((run.v32 or {}).get("bg") or {}).get("paused")
                               and run.interrupt_reason in scan_wake.AUTO_RESUME_REASONS)}
                          if run.status in (scan.INTERRUPTED, scan.INTERRUPTED_V2) else None),
            "metrics": metrics,
            "cooling": {"count": len(cooling),
                        "earliest": scan.earliest(i.get("next_try_at") for i in cooling)},
            "can_continue": opened,
            "banner": (scan.banner(run.status, metrics,
                                   updated=int((run.metrics or {}).get("updated", 0)),
                                   reused=int((run.metrics or {}).get("reused", 0)))
                       if run.published_at else None),
            # V3.2：這個掃描是不是 V3.2 形狀、是不是 V3.1 形狀的未完成掃描（繼續時會一次性轉換，已完成的
            # 工作不重抓）。
            "v2": v2, "legacy": run.status in scan.OPEN,
        }
        # V3.4-A（#452）：驅動模式與畫面相位（背景掃描中／等待額度／等待限流／手動暫停／異常中斷／完成）。
        bg = (run.v32 or {}).get("bg") or {}
        background = bg.get("mode") == scan_wake.MODE_BACKGROUND
        view["driver"] = scan_wake.MODE_BACKGROUND if background else scan_wake.MODE_CLIENT
        view["phase"] = scan_wake.phase(status=scan.public_status(run.status),
                                        reason=run.interrupt_reason, bg=bg)
        due = scan_wake.parse_iso(bg.get("next_wake_at"))
        view["wake"] = ({
            "next_at": bg.get("next_wake_at"), "last_at": bg.get("last_wake_at"),
            "overdue": bool(opened and not bg.get("paused") and due is not None
                            and now - due > scan_wake.WATCHDOG_GRACE),
            "retry": {"n": int(bg.get("retries") or 0), "max": len(scan_wake.ERROR_RETRY_DELAYS),
                      "at": bg.get("retry_at")}} if background else None)
        if v2 or run.status in scan.OPEN:
            ws = _work_state(run)
            prog = (metrics.get("analyst") or {})
            opt = (metrics.get("options") or {})
            a_total, a_done = int(prog.get("total") or 0), int(prog.get("done") or 0)
            a_failed = int(prog.get("failed") or 0)
            pending = sum(1 for r in rows if r["status"] in (scan.PENDING, scan.COOLDOWN))
            valid = sum(1 for r in rows if r["status"] == scan.DONE and scan.is_valid(r["result_state"]))
            analyst_done = bool(ws["analyst"].get("done")) or run.step != scan.STEP_ANALYST and not v2
            view["work"] = {
                "analyst": {"total": a_total, "done": a_done, "failed": a_failed,
                            "remaining": max(0, a_total - a_done - a_failed),
                            "finished": analyst_done,
                            "block": _block_view(ws["analyst"].get("block"), now_iso)},
                "options": {"selected": int(opt.get("selected") or len(rows)),
                            "filtered": int(opt.get("filtered") or 0),
                            "done": sum(1 for r in rows if r["status"] in (scan.DONE, scan.FAILED)),
                            "valid": valid, "pending": pending,
                            "cooling": len(cooling),
                            "block": _block_view(ws["options"].get("block"), now_iso)},
            }
            # 已發布的成果：每檔一發布就算（共識已發布的檔數、已有有效策略的檔數）。
            view["published"] = {"consensus": len(items), "strategies": valid}
            view["pending"] = pending + (0 if analyst_done else max(0, a_total - a_done - a_failed))
            if opened:
                view["converted_from"] = (run.v32 or {}).get("converted_from")
        return view

    def _scan_stale_check(run: ScanRun) -> ScanRun:
        """`running` 卻很久沒有進度（頁面已關閉或被平台中止）視為中斷——**不自動續跑**，只標記。"""
        # V3.4-A：背景驅動的掃描不看「頁面有沒有開著」（沒有人需要維持它）；遺失的喚醒由備援排程接手。
        if (run.status in (scan.RUNNING, scan.RUNNING_V2)
                and _bg_of(run).get("mode") != scan_wake.MODE_BACKGROUND
                and scan.stale_running(run.updated_at, _now_dt())):
            _db().update_scan_run(run.scan_id, {
                "status": (scan.INTERRUPTED_V2 if run.status == scan.RUNNING_V2
                           else scan.INTERRUPTED),
                "interrupt_reason": scan.PAGE_CLOSED, "resume_at": None,
                "updated_at": _iso(_now_dt())})
            return _db().get_scan_run(run.scan_id)
        return run

    def _scan_current(*, convert: bool = False) -> ScanRun | None:
        """未完成的掃描。V3.2 形狀的優先；V3.1 形狀的只在 `convert=True`（使用者按了繼續／放棄／刷新全部）
        時一次性轉換成 V3.2 形狀——唯讀的 GET 不寫任何東西（除了標記頁面關閉）。"""
        runs = [_scan_stale_check(r) for r in _db().open_scan_runs()]
        legacy = [r for r in runs if r.status in scan.OPEN]
        v2 = [r for r in runs if r.status in scan.OPEN_V2]
        if convert:
            for r in legacy:
                # 已經有 V3.2 的未完成掃描（回滾又升級的邊角情況）：只搶救 V3.1 那個已完成的暫存結果、
                # 然後放棄它，不讓兩個未完成掃描並存。
                _convert_legacy_scan(r, salvage_only=bool(v2))
            runs = [_scan_stale_check(r) for r in _db().open_scan_runs()]
            v2 = [r for r in runs if r.status in scan.OPEN_V2]
            return v2[0] if v2 else None
        if v2:
            return v2[0]
        return legacy[0] if legacy else None

    def _scan_interrupt(run: ScanRun, reason: str, *, resume_at: str | None = None) -> None:
        _db().update_scan_run(run.scan_id, {
            "status": scan.INTERRUPTED_V2, "interrupt_reason": reason, "resume_at": resume_at,
            "updated_at": _iso(_now_dt())})

    def _lock_busy_message() -> str:
        """「另一個更新正在執行」的說明。**不捏造恢復時間**：對方什麼時候做完我們不知道（通常幾十秒內），
        所以 `resume_at` 不填；唯一確定的是執行鎖的期限——對方就算被平台中止，鎖最晚到期就自動釋放——
        只把這個「最晚」時間寫進說明（台灣時間）。每次現算，不存。"""
        expires = _db().consensus_refresh_leases(now=_clock()).get(consensus_cache.RUN_LOCK_KEY)
        detail = consensus_cache.RUN_ACTIVE_MESSAGE
        if expires is not None:
            at = datetime.fromtimestamp(expires, timezone.utc) + timedelta(hours=8)
            detail += f"若對方已被中止，執行鎖最晚台灣時間 {at:%H:%M} 自動釋放。"
        return detail

    def _scan_lock_busy(run: ScanRun) -> dict:
        """V3.3-A（#447）：使用者按「繼續上次掃描」、這一批卻拿不到全站執行鎖（離開頁面前送出的那一批
        伺服器還在跑，單批約 45 秒）。`_scan_batch` 開頭已把掃描從「中斷」標成「進行中」，但這一批什麼都沒做、
        也沒有人在驅動：不能讓它停在「進行中」（畫面會顯示「另一個分頁正在進行」、再等 120 秒才被判成離開
        頁面）。恢復成原本的「中斷」、寫明原因；0 次上游請求、進度與已發布的成果都不動。
        只在**原本就是中斷**時才恢復；原本就是「進行中」的（別的分頁正在驅動）不動它，免得把別人的驅動
        迴圈停掉。"""
        _scan_interrupt(run, scan.ANOTHER_RUN_ACTIVE)
        return _scan_response(run.scan_id, stopped_reason=scan.ANOTHER_RUN_ACTIVE,
                              message=_lock_busy_message())

    def _scan_response(run_id: str, *, stopped_reason: str | None = None,
                       message: str | None = None, extra: dict | None = None) -> dict:
        run = _db().get_scan_run(run_id)
        return {"scan": _scan_view(run), "budget": _scan_budget(),
                "market_open": market_session.market_open(_now_dt()),
                "stopped_reason": stopped_reason, "message": message,
                "done": run is not None and not scan.is_open(run.status), **(extra or {})}

    # ---- V3.4-A（#452）：背景任務。Neon（`scan_runs.v32.bg`）是唯一真相；Queue 只負責喚醒 ----
    # 一次喚醒（`_scan_advance`）＝在全站單一執行鎖之下，連續做幾批有界的工作（最多 `WAKE_BUDGET_SECONDS`），
    # 然後依掃描現況排定下一次喚醒：還有工作→馬上；額度／限流→恢復時間；暫停、完成、放棄→不再排定。
    # 喚醒冪等（`bg.seq` 不符＝過期、重複投遞無害）、可復原（進度都在資料庫）、不空轉（遞增退避＋上限）。

    def _scan_budget_message(info: dict) -> str:
        """掃描內的預算用盡說明：不寫「請手動繼續」——背景模式會自動接續，前端驅動模式由面板依驅動模式說明。"""
        return (f"今日程式測得 CPU 已用 {info['used']:.1f}／{info['budget']:g} 秒，已停止；額度在 "
                f"{info['resume_at']} 恢復，已完成的結果與未完成的工作都保留")

    def _bg_of(run: ScanRun | None) -> dict:
        return dict(((run.v32 or {}).get("bg")) or {}) if run is not None else {}

    def _bg_patch(run_id: str, patch: dict) -> ScanRun | None:
        def mutate(v):
            bg = dict(v.get("bg") or {})
            bg.update(patch)
            v["bg"] = bg
        return _save_v32(run_id, mutate)

    def _bg_arm(run_id: str, *, delay: float, patch: dict | None = None,
                keep_background: bool = False) -> bool:
        """排定下一次喚醒：`bg.seq` 加一並記下預定時間（先寫資料庫，再送出），冪等鍵 `scan_id:seq`。
        Queue 拒收（沒有可用的 Queue、送出失敗）＝回傳 `False`。初次交棒（使用者剛按開始／繼續，`keep_background=False`）
        退回前端驅動模式——掃描不會因此壞掉；已經是背景任務的掃描（`keep_background=True`）**維持背景模式**，
        只是沒有下一則喚醒（`next_wake_at=None`、`arm_failed_at`），由備援排程補送並就地推進——一次暫時性的送出失敗
        不能把已經沒有人看著的掃描丟回「需要瀏覽器」的模式。"""
        run = _db().get_scan_run(run_id)
        if run is None or not _wake.enabled:
            return False
        delay = scan_wake.clamp_delay(delay)
        seq = int(_bg_of(run).get("seq") or 0) + 1
        due = _now_dt() + timedelta(seconds=delay)
        _bg_patch(run_id, {**(patch or {}), "mode": scan_wake.MODE_BACKGROUND, "seq": seq,
                           "next_wake_at": scan_wake.iso(due)})
        if _wake.schedule(run_id, seq, delay_seconds=delay):
            return True
        if keep_background:
            _bg_patch(run_id, {"next_wake_at": None, "arm_failed_at": scan_wake.iso(_now_dt())})
        else:
            _bg_patch(run_id, {"mode": scan_wake.MODE_CLIENT, "next_wake_at": None})
        return False

    def _bg_plan(run: ScanRun, bg: dict, *, progressed: bool, locked_out: bool,
                 now: datetime) -> tuple[float | None, dict]:
        """這次喚醒做完之後：下一次喚醒的延遲（`None`＝不需要）與要記下的 `bg` 欄位。不得無限空轉：連續沒有
        進展就遞增退避，超過上限（次數或天數）就停下來等人。"""
        if not scan.is_open(run.status) or bg.get("paused"):
            return None, {"next_wake_at": None}
        patch: dict = {}
        if progressed:
            idle = 0
            patch.update(idle=0, retries=0, retry_at=None, last_progress_at=_iso(now))
        else:
            idle = int(bg.get("idle") or 0) + 1
            patch["idle"] = idle
            last = scan_wake.parse_iso(bg.get("last_progress_at")) or _parse_iso(run.started_at) or now
            if idle > scan_wake.MAX_IDLE_WAKES or now - last > scan_wake.MAX_NO_PROGRESS_AGE:
                return None, {**patch, "next_wake_at": None, "retry_at": None, "stalled": True}
        if run.status == scan.RUNNING_V2:
            if locked_out:
                return max(scan_wake.LOCK_BUSY_DELAY, scan_wake.idle_delay(idle)), patch
            return (scan_wake.NEXT_BATCH_DELAY if progressed else scan_wake.idle_delay(idle - 1)), patch
        reason = run.interrupt_reason
        if reason in scan_wake.AUTO_RESUME_REASONS:
            d = scan_wake.resume_delay(run.resume_at, now)
            if reason == scan.ANOTHER_RUN_ACTIVE or d is None:
                d = scan_wake.LOCK_BUSY_DELAY
            if not progressed:
                d = max(d, scan_wake.idle_delay(idle - 1))
            return d, patch
        return None, {**patch, "next_wake_at": None}            # 異常中斷（另有有上限的重試）、暫停、停滯：等人

    def _bg_after_error(run_id: str, exc: BaseException, batches: int) -> dict:
        """一批丟出例外（`_scan_batch` 已把掃描標成「異常中斷」並記錄堆疊）：有上限的自動重試（5／15／45 分鐘，
        最多三次），超過就停下來等人。回應只帶例外類別名稱，不帶訊息。"""
        run = _db().get_scan_run(run_id)
        if run is not None and scan.is_open(run.status):
            _scan_interrupt(run, scan.ERROR)          # 不論錯誤發生在哪裡，畫面都要是「異常中斷」而不是卡在進行中
        bg = _bg_of(run)
        retries = int(bg.get("retries") or 0) + 1
        d = scan_wake.error_delay(retries)
        info = {"result": "error", "error": type(exc).__name__, "batches": batches, "retries": retries}
        if d is None or run is None or not scan.is_open(run.status):
            _bg_patch(run_id, {"retries": retries, "retry_at": None, "next_wake_at": None})
            return {**info, "retrying": False}
        at = _now_dt() + timedelta(seconds=d)
        armed = _bg_arm(run_id, delay=d, keep_background=True,
                        patch={"retries": retries, "retry_at": scan_wake.iso(at)})
        return {**info, "retrying": armed, "retry_in": d if armed else None}

    def _scan_advance(scan_id: str, seq: int | None) -> dict:
        """一次喚醒。回傳 `{"result": ...}`：`closed`／`legacy`／`not_background`／`stale`／`paused`／
        `waiting_manual`／`early`／`done`／`continues`／`waiting`／`stalled`／`error`。**絕不建立新掃描。**
        任何錯誤（含讀不到資料庫的暫時性故障）都走同一條有上限的重試，不讓例外直接變成無限重投遞。"""
        batches = [0]
        try:
            return _scan_advance_inner(scan_id, seq, batches)
        except Exception as exc:                      # noqa: BLE001
            _logger.error("scan wake failed", exc_info=True)
            return _bg_after_error(scan_id, exc, batches[0])

    def _scan_advance_inner(scan_id: str, seq: int | None, batches_done: list) -> dict:
        db = _db()
        run = db.get_scan_run(scan_id)
        if run is None or not scan.is_open(run.status):
            return {"result": "closed"}
        if run.status not in scan.OPEN_V2:
            return {"result": "legacy"}              # V3.1 形狀：先由使用者按「繼續」轉換，背景不碰
        bg = _bg_of(run)
        if bg.get("mode") != scan_wake.MODE_BACKGROUND:
            return {"result": "not_background"}
        if seq is not None and int(seq) != int(bg.get("seq") or 0):
            return {"result": "stale"}              # 已有更新的喚醒取代它（重複投遞、重疊）
        if bg.get("paused"):
            return {"result": "paused"}
        now = _now_dt()
        _bg_patch(scan_id, {"last_wake_at": _iso(now)})
        if run.status == scan.INTERRUPTED_V2:
            reason = run.interrupt_reason
            retrying = reason == scan.ERROR and bg.get("retry_at")
            if reason not in scan_wake.AUTO_RESUME_REASONS and not retrying:
                _bg_patch(scan_id, {"next_wake_at": None})
                return {"result": "waiting_manual", "reason": reason}
            due = scan_wake.parse_iso(bg.get("retry_at") if retrying else run.resume_at)
            if due is not None and (due - now).total_seconds() > scan_wake.EARLY_TOLERANCE:
                _bg_arm(scan_id, delay=scan_wake.resume_delay(scan_wake.iso(due), now) or 60.0,
                        keep_background=True)
                return {"result": "early"}           # 還沒到恢復時間：0 次上游，只重新排定
        deadline = time.monotonic() + scan_wake.WAKE_BUDGET_SECONDS
        batches, progressed_any, locked = 0, False, False
        view = _scan_view(run)
        before = scan_wake.progress_signature(view)
        while True:
            run = db.get_scan_run(scan_id)
            if run is None or not scan.is_open(run.status):
                return {"result": "closed", "batches": batches}
            if _bg_of(run).get("paused"):            # 暫停最多讓進行中的那一批做完
                return {"result": "paused", "batches": batches}
            out = _scan_batch(run)                         # 例外由外層統一走有上限的重試
            batches += 1
            batches_done[0] = batches
            after = scan_wake.progress_signature(out.get("scan"))
            progressed = after != before
            progressed_any = progressed_any or progressed
            before = after
            run = db.get_scan_run(scan_id)
            if out.get("done") or run is None or not scan.is_open(run.status):
                _bg_patch(scan_id, {"next_wake_at": None, "idle": 0, "retries": 0, "retry_at": None})
                return {"result": "done", "batches": batches}
            locked = out.get("stopped_reason") == scan.ANOTHER_RUN_ACTIVE
            if (run.status == scan.RUNNING_V2 and progressed and not locked
                    and time.monotonic() < deadline):
                continue
            break
        bg = _bg_of(run)
        delay, patch = _bg_plan(run, bg, progressed=progressed_any, locked_out=locked, now=_now_dt())
        if patch.pop("stalled", False):
            _bg_patch(scan_id, patch)
            _scan_interrupt(run, scan.STALLED)
            return {"result": "stalled", "batches": batches}
        if delay is None:
            _bg_patch(scan_id, patch)
            return {"result": "waiting_manual", "batches": batches, "reason": run.interrupt_reason}
        if not _bg_arm(scan_id, delay=delay, patch=patch, keep_background=True):
            return {"result": "unscheduled", "batches": batches}
        return {"result": "continues" if run.status == scan.RUNNING_V2 else "waiting",
                "batches": batches, "next_in": round(delay, 1)}

    def _bg_after_inline(out: dict, run_id: str) -> dict:
        """使用者按「開始／繼續」那一批做完之後：把掃描交給背景任務（Queue 可用時），並解除暫停。Queue 不可用
        ＝維持 V3.3 的前端驅動（回應的 `scan.driver` 是 `client`）。"""
        if not _wake.enabled:
            return out
        run = _db().get_scan_run(run_id)
        if run is None or not scan.is_open(run.status) or run.status not in scan.OPEN_V2:
            return out
        now = _now_dt()
        base = {"paused": False, "stalled": False, "idle": 0, "retries": 0, "retry_at": None,
                "last_progress_at": _iso(now)}
        bg = _bg_of(run)
        if run.status == scan.RUNNING_V2:
            delay = scan_wake.NEXT_BATCH_DELAY
        elif run.interrupt_reason in scan_wake.AUTO_RESUME_REASONS:
            delay = (scan_wake.LOCK_BUSY_DELAY if run.interrupt_reason == scan.ANOTHER_RUN_ACTIVE
                     else scan_wake.resume_delay(run.resume_at, now) or scan_wake.LOCK_BUSY_DELAY)
        else:
            _bg_patch(run_id, {**base, "mode": scan_wake.MODE_BACKGROUND, "next_wake_at": None,
                               "seq": int(bg.get("seq") or 0)})
            return _scan_response(run_id, stopped_reason=out.get("stopped_reason"),
                                  message=out.get("message"))
        _bg_arm(run_id, delay=delay, patch=base)
        return _scan_response(run_id, stopped_reason=out.get("stopped_reason"),
                              message=out.get("message"))

    @app.get("/api/cron/scan-wake")
    def cron_scan_wake(request: Request, scan_id: str, seq: int | None = None) -> dict:
        """Queue 喚醒的入口（由 `api/queues/scan-wake.ts` 轉呼叫；`CRON_SECRET` 保護、不建立 owner）。回傳 200
        代表這則訊息已處理（含「過期」「已暫停」等 no-op）；只有未預期的基礎設施錯誤才讓呼叫端重試。"""
        if not _cron_authorized(request):
            raise HTTPException(status_code=401, detail="unauthorized")
        token = _system_job.set(True)
        try:
            return _scan_advance(scan_id, seq)
        finally:
            _system_job.reset(token)

    @app.get("/api/cron/scan-watchdog")
    def cron_scan_watchdog(request: Request) -> dict:
        """備援（每天兩次）：背景任務的喚醒遺失（Queue 訊息沒送達、消費端壞掉、部署切換）時接手。**只接續已存在的
        未完成背景掃描，絕不建立新掃描。** 該醒而沒醒（預定時間已晚了 `WATCHDOG_GRACE` 以上）→ 重新排定一次喚醒，
        並**直接在這次呼叫裡推進一段**（不依賴 Queue 是否正常）。"""
        if not _cron_authorized(request):
            raise HTTPException(status_code=401, detail="unauthorized")
        if analyst_source is None:
            return {"ok": True, "result": "source_not_configured"}
        token = _system_job.set(True)
        try:
            now = _now_dt()
            results = []
            for run in _db().open_scan_runs():
                bg = _bg_of(run)
                if (run.status not in scan.OPEN_V2 or bg.get("mode") != scan_wake.MODE_BACKGROUND
                        or bg.get("paused")):
                    continue
                due = scan_wake.parse_iso(bg.get("next_wake_at"))
                if due is not None and now - due < scan_wake.WATCHDOG_GRACE:
                    results.append({"scan_id": run.scan_id, "result": "on_schedule"})
                    continue
                if run.status == scan.INTERRUPTED_V2 and run.interrupt_reason not in \
                        scan_wake.AUTO_RESUME_REASONS and not bg.get("retry_at"):
                    continue                              # 等人：不動
                _bg_arm(run.scan_id, delay=scan_wake.NEXT_BATCH_DELAY, keep_background=True)
                fresh = _db().get_scan_run(run.scan_id)
                results.append({"scan_id": run.scan_id, "rearmed": True,
                                **_scan_advance(run.scan_id, int(_bg_of(fresh).get("seq") or 0))})
            # 分析師資料自動更新（#481）：沿用這個排程，不另加排程項目。
            return {"ok": True, "scans": results, "auto_update": _analyst_auto_tick()}
        finally:
            _system_job.reset(token)

    @app.post("/api/opportunity/scan/pause")
    def opportunity_scan_pause(body: ScanRequest) -> dict:
        """手動暫停：背景任務不再喚醒（進行中的那一批做完為止，最多一批），等使用者手動繼續。已發布成果與進度都保留。"""
        _require_opportunity_role()
        if body.scan_id is None:
            raise HTTPException(status_code=400, detail="需要 scan_id")
        target = _db().get_scan_run(body.scan_id)
        if target is None or not scan.is_open(target.status):
            raise HTTPException(status_code=404, detail="找不到可以暫停的未完成掃描")
        if target.status not in scan.OPEN_V2:
            raise HTTPException(status_code=409, detail="這是舊版的未完成掃描，請先按「繼續上次掃描」")
        _bg_patch(target.scan_id, {"paused": True, "next_wake_at": None, "retry_at": None})
        _scan_interrupt(_db().get_scan_run(target.scan_id) or target, scan.PAUSED)
        return _scan_response(target.scan_id)

    # ---- 單檔策略發布（V3.2：每檔一個交易；與 V3.1 掃描發布、單筆刷新同一套保護規則） ----

    def _attempt_is_stale(current: OpportunityAnalysisRecord | None, seen) -> bool:
        """這一檔已發布的結果在處理它的期間被別的操作改過了嗎（指紋＝嘗試時間＋完成時間，見 `_fingerprint`）？
        改過的話，失敗／逾時／沒有資料這類紀錄不能蓋過去。**用指紋而不是比時間戳**：結果列與掃描各用自己的
        時鐘，時間戳不可靠，指紋變了就是變了（V3.1 收尾，保留）。`seen` 是 `"absent"`（沒有指紋的舊暫存）時
        照舊不判斷。"""
        if isinstance(seen, str) and seen == "absent":
            return False
        now = None if current is None else [current.attempted_at, current.computed_at]
        return now != (list(seen) if seen is not None else None)

    def _fingerprint(prev: OpportunityAnalysisRecord | None) -> list | None:
        return None if prev is None else [prev.attempted_at, prev.computed_at]

    def _consensus_older(db, current: OpportunityAnalysisRecord | None, new) -> bool:
        """新結果依據的共識版本比目前掛在排行榜上那份結果依據的**更舊**嗎（比 `(as_of, computed_at)`）？
        是的話不能蓋過去——依舊共識算出來的策略不得覆蓋依新共識完成的策略（#443）。版本未知的一方視為
        可被取代；兩邊相同或其中一邊版本不存在於資料庫，不判斷。"""
        a = getattr(new, "consensus_snapshot_id", None)
        b = current.consensus_snapshot_id if current is not None else None
        if not a or not b or a == b:
            return False
        versions = db.consensus_snapshots_by_id([a, b])
        va, vb = versions.get(a), versions.get(b)
        return (va is not None and vb is not None
                and (va.as_of, va.computed_at) < (vb.as_of, vb.computed_at))

    def _publish_item(db, *, symbol: str, status: str, result_state: str | None, rec: dict,
                      seen, td: str, policy, bound_sid: str | None
                      ) -> tuple[OpportunityAnalysisRecord | None, bool]:
        """把一檔的分析結果發布到排行榜用的 `opportunity_analyses`（呼叫端的交易內）：有更新的換成新結果；
        失敗、逾時、報價不足、無法計算的保留上一版結果與各自的原始時間（只加上最近一次嘗試）。回傳
        `(實際寫入的結果, 是不是一次有效更新)`。V3.1 掃描發布與 V3.2 逐檔發布共用這一份。"""
        current = db.opportunity_analyses_for_update([symbol]).get(symbol)
        rec = dict(rec or {})
        attempted = _parse_iso(rec.get("attempted_at")) or _now_dt()
        written: OpportunityAnalysisRecord | None = None
        updated = False
        if status == scan.DONE and result_state in (opportunity_analysis.DONE,
                                                    opportunity_analysis.NO_CANDIDATES):
            new = OpportunityAnalysisRecord(**rec)
            # 別的操作（單筆刷新）已經寫入更新的結果就不倒退；依舊共識算的也不蓋依新共識完成的。
            if not _consensus_older(db, current, new) and (
                    current is None or current.computed_at is None or (
                        new.computed_at is not None and current.computed_at <= new.computed_at)):
                written = new
            updated = True
        elif status == scan.DONE and result_state == scan.TIMED_OUT:
            # V3.1-T13（#434）：逾時的嘗試不當成完成寫入——有完整舊結果就沿用、另記嘗試；沒有才存「部分
            # 完成」（不排名、不算有效完成）。與單筆刷新同一條規則。
            new = OpportunityAnalysisRecord(**rec)
            if not _attempt_is_stale(current, seen) and not _consensus_older(db, current, new):
                written = opportunity_analysis.settle_attempt(
                    current, new, trading_day=td, now=attempted, policy=policy)
        elif result_state == "unavailable":
            if rec and not _attempt_is_stale(current, seen):
                written = OpportunityAnalysisRecord(**rec)
        else:
            if not _attempt_is_stale(current, seen):
                written = opportunity_analysis.failure_record(
                    current, symbol=symbol, trading_day=td, now=attempted,
                    error=rec.get("error") or "沒有更新", policy=policy,
                    status=(opportunity_analysis.QUOTE_INSUFFICIENT
                            if result_state == "quote_insufficient"
                            else opportunity_analysis.FAILED),
                    next_retry_at=rec.get("next_retry_at"))
        if written is not None:
            db.save_opportunity_analysis(written)
        # 已發布共識指標只往較新的版本移動（共識在掃描逐檔入選時已發布，這裡通常什麼都不動）。
        shown = written or current
        sid = (shown.consensus_snapshot_id if shown is not None else None) or bound_sid
        if sid:
            db.publish_consensus_forward({symbol: sid}, published_at=now_utc_iso())
        return written, updated

    # ---- V3.1 形狀的未完成掃描 → V3.2（一次性、0 上游、可重入） ----

    def _convert_legacy_scan(run: ScanRun, *, salvage_only: bool = False) -> ScanRun | None:
        """V3.1 形狀（`running`／`interrupted`）的未完成掃描 → V3.2 形狀。**已完成的工作一律不重抓**：
        - 暫存在 `scan_items.record` 的結果逐檔照單檔規則發布（綁定它們凍結時的版本；較舊不蓋較新），
          發布後清掉暫存；
        - 範圍內未被分析、凍結時有版本的股票：發布凍結的版本（只往較新移動）並記成 `filtered`；
        - 停在分析師資料步驟的：已成功更新的版本由下一次對帳（`_scan_ingest`）逐檔發布並篩選；
        - 還在待辦的維持待辦，綁定它們凍結時的版本，用 V3.2 規則續做。
        門檻以轉換當下按下者的設定為準並存成快照。`salvage_only`：已經有 V3.2 的未完成掃描，這個只搶救
        已完成的結果，然後標成已放棄。可重入：中途失敗後再做一次，結果相同。"""
        if run.status not in scan.OPEN:
            return run
        db = _db()
        now = _iso(_now_dt())
        td = consensus_cache.trading_day(ny_today()).isoformat()
        frozen = {e["symbol"]: e for e in (run.frozen_scope or [])}
        items = db.list_scan_items(run.scan_id)
        counts = {"published": 0, "pending": 0, "filtered": 0}
        for item in items:
            fe = frozen.get(item.symbol)
            entry = ({**fe, "has_data": True} if fe else (item.entry or None))
            if item.status in (scan.DONE, scan.FAILED) and item.record is not None:
                rec = dict(item.record)
                seen = rec.pop("_seen", "absent")
                with db.transaction():
                    _publish_item(db, symbol=item.symbol, status=item.status,
                                  result_state=item.result_state, rec=rec, seen=seen, td=td,
                                  policy=opportunity_analysis_policy,
                                  bound_sid=(fe or {}).get("snapshot_id"))
                    db.update_scan_item(run.scan_id, item.symbol,
                                        {"record": None, "entry": entry})
                counts["published"] += 1
            else:
                if item.status in (scan.PENDING, scan.COOLDOWN):
                    counts["pending"] += 1
                if entry is not None and item.entry is None:
                    db.update_scan_item(run.scan_id, item.symbol, {"entry": entry})
        have = {i.symbol for i in items}
        extra = {s: sid for s, sid in (run.frozen_consensus or {}).items() if s not in have}
        if extra:
            with db.transaction():
                db.publish_consensus_forward(extra, published_at=now)
                db.put_scan_items(run.scan_id, [
                    ScanItem(scan_id=run.scan_id, symbol=s, status=scan.FILTERED,
                             origin="filtered", position=len(have) + n, updated_at=now,
                             entry={"symbol": s, "snapshot_id": sid})
                    for n, (s, sid) in enumerate(extra.items())])
            counts["filtered"] += len(extra)
        if salvage_only:
            db.update_scan_run(run.scan_id, {"status": scan.ABANDONED, "updated_at": now,
                                             "finished_at": now})
            return None
        # 舊的中斷原因換成對應工作的封鎖（保留可恢復時間）。
        blocks: dict[str, dict | None] = {"analyst": None, "options": None}
        if run.status == scan.INTERRUPTED and run.interrupt_reason and run.resume_at:
            blk = scan.make_block(run.interrupt_reason, run.resume_at)
            if run.interrupt_reason == scan.DAILY_CPU:
                blocks = {"analyst": blk, "options": blk}
            elif run.interrupt_reason == scan.UPSTREAM_CAP:
                blocks["analyst"] = blk
            elif run.step == scan.STEP_ANALYST:
                blocks["analyst"] = blk
            else:
                blocks["options"] = blk
        v = {"v": 2, "converted_from": "v3.1", "converted_at": now, "converted": counts,
             "gate": _scan_gate_snapshot(run.owner_id, run.scope),
             "work": {"analyst": {"done": run.step != scan.STEP_ANALYST, "block": blocks["analyst"]},
                      "options": {"block": blocks["options"]}, "last": None}}
        db.update_scan_run(run.scan_id, {
            "status": (scan.INTERRUPTED_V2 if run.status == scan.INTERRUPTED
                       else scan.RUNNING_V2),
            "v32": v, "updated_at": now})
        return db.get_scan_run(run.scan_id)

    # ---- API ----

    @app.get("/api/opportunity/scan")
    def opportunity_scan_state() -> dict:
        """掃描進度（**0 上游請求**，只讀資料庫）：目前未完成的掃描（若有）、最近一次發布的結果標示、
        今日程式測得 CPU 用量、美東目前是否常規交易時段。前端只在掃描進行中輪詢它。"""
        _require_opportunity_role()
        run = _scan_current()
        last = _db().latest_published_scan()
        return {"scan": _scan_view(run), "last_published": _scan_view(last),
                "budget": _scan_budget(),
                "market_open": market_session.market_open(_now_dt()),
                # 系統自動更新不擋手動「刷新行情」（伺服器收到後讓它讓路）。
                "can_start": (run is None or _is_auto_scan(run)) and analyst_source is not None,
                "source": _analyst_source_view()}

    # ---- 分析師資料自動更新（#481）：到期時由 `scan-watchdog` 以系統身分開一個 `analyst` 掃描 ----

    def _new_scan_run(*, owner_id: str, role: str, scope: str, mode: str, trigger: str) -> ScanRun:
        """新掃描的初始形狀（手動與自動共用）。`quotes`：分析師起點設在紀元——「已成功更新過」的標的
        都算這一輪已完成，不重抓（#481）。"""
        now = _now_dt()
        return ScanRun(
            scan_id=uuid.uuid4().hex, scope=scope, owner_id=owner_id, owner_role=role,
            started_at=_iso(now), updated_at=_iso(now),
            step=scan.STEP_ANALYST, status=scan.RUNNING_V2,
            analyst_since=(scan.QUOTES_SINCE if mode == "quotes" else _iso(now)),
            budget_day=job_runs.budget_day(ny_today()),
            v32={"v": 2, "mode": mode, "trigger": trigger,
                 "gate": _scan_gate_snapshot(owner_id, scope),
                 "work": {"analyst": {"done": False, "block": None},
                          "options": {"block": None}, "last": None}})

    def _is_auto_scan(run: ScanRun) -> bool:
        return (run.v32 or {}).get("trigger") == "auto"

    def _auto_update_state() -> dict:
        return dict((_db().get_system_setting(analyst_auto_update.STATE_KEY) or {}).get("value") or {})

    def _save_auto_update_state(**changes) -> None:
        state = {**_auto_update_state(), **changes}
        _db().set_system_setting(analyst_auto_update.STATE_KEY, state, now=_iso(_now_dt()))

    def _auto_update_frequency() -> str:
        stored = _db().get_system_setting(analyst_auto_update.SETTING_KEY)
        return analyst_auto_update.frequency_of(None if stored is None else stored.get("value"))

    def _auto_run_stranded(run: ScanRun) -> bool:
        """系統自己開的掃描停在只有人能讓它繼續的狀態（重試用盡／停滯）超過一天。使用者暫停的不算。"""
        if not _is_auto_scan(run) or run.status != scan.INTERRUPTED_V2:
            return False
        bg = _bg_of(run)
        if (bg.get("paused") or bg.get("retry_at")
                or run.interrupt_reason in scan_wake.AUTO_RESUME_REASONS):
            return False
        updated = _parse_iso(run.updated_at)
        return updated is not None and _now_dt() - updated >= analyst_auto_update.MIN_RETRY_GAP

    def _record_analyst_update(run: ScanRun) -> None:
        """一輪涵蓋全範圍的分析師資料更新（手動或自動）走完且至少九成成功＝週期重新起算。"""
        progress = _analyst_progress(_scan_analyst_symbols(run), run.analyst_since)
        if analyst_auto_update.succeeded(progress["total"], progress["done"]):
            _save_auto_update_state(last_success_at=_iso(_now_dt()), scan_id=run.scan_id)

    def _analyst_auto_tick() -> dict:
        """到期判定＋重複保護＋建立掃描。建立之後完全走 V3.4 的背景續跑（預算、冷卻、有上限的重試）。
        0 上游的早退：未啟用、頻率關閉、沒有 Queue、已有未完成掃描、未到期、一天內剛試過。"""
        if not analyst_auto_update.enabled():
            return {"result": "disabled"}
        frequency = _auto_update_frequency()
        if frequency == analyst_auto_update.OFF:
            return {"result": "off"}
        if not _wake.enabled:                      # 沒有人會繼續推進：不建立一個會卡住手動操作的掃描
            return {"result": "background_unavailable"}
        db = _db()
        open_runs = db.open_scan_runs()
        if any(not _auto_run_stranded(run) for run in open_runs):
            return {"result": "scan_open"}
        for run in open_runs:                      # 卡住的自動掃描收掉（已發布的保留），不讓它永遠擋住
            _abandon_run(run)
        state = _auto_update_state()
        now = _now_dt()
        if not analyst_auto_update.due(frequency, _parse_iso(state.get("last_success_at")), now):
            return {"result": "not_due"}
        last_try = _parse_iso(state.get("last_attempt_at"))
        if last_try is not None and now - last_try < analyst_auto_update.MIN_RETRY_GAP:
            return {"result": "recently_attempted"}
        run = _new_scan_run(owner_id=analyst_auto_update.SYSTEM_OWNER, role="superuser",
                            scope="all", mode="analyst", trigger="auto")
        if not db.create_scan_run(run):            # 並行：剛好有人開了手動掃描
            return {"result": "scan_open"}
        _save_auto_update_state(last_attempt_at=_iso(now))
        _bg_arm(run.scan_id, delay=scan_wake.NEXT_BATCH_DELAY, keep_background=True)
        fresh = db.get_scan_run(run.scan_id)
        out = _scan_advance(run.scan_id, int(_bg_of(fresh).get("seq") or 0))
        return {"result": "started", "scan_id": run.scan_id, "advance": out.get("result")}

    def _auto_update_view() -> dict:
        frequency = _auto_update_frequency()
        state = _auto_update_state()
        last = _parse_iso(state.get("last_success_at"))
        upcoming = analyst_auto_update.next_due_at(frequency, last)
        return {"enabled": analyst_auto_update.enabled(), "frequency": frequency,
                "options": [{"id": f, "label": analyst_auto_update.LABELS[f]}
                            for f in analyst_auto_update.FREQUENCIES],
                "last_success_at": state.get("last_success_at"),
                "next_due_at": None if upcoming is None else _iso(upcoming),
                "can_edit": superuser.current_role() >= superuser.Role.SUPERADMIN}

    def _abandon_run(target: ScanRun) -> None:
        """放棄一個未完成的掃描：**只停止剩餘工作**，已發布的共識與策略全部保留、不撤回。V3.1 形狀的先
        轉換（把已完成的暫存結果發布出來），免得放棄就丟掉已經做完的工作。"""
        db = _db()
        if target.status in scan.OPEN:
            _convert_legacy_scan(target, salvage_only=True)
            return
        db.update_scan_run(target.scan_id, {
            "status": scan.ABANDONED, "updated_at": _iso(_now_dt()),
            "finished_at": _iso(_now_dt())})
        if _bg_of(target):
            _bg_patch(target.scan_id, {"next_wake_at": None, "retry_at": None})   # 放棄後不再喚醒

    @app.post("/api/opportunity/scan")
    def opportunity_scan(body: ScanRequest) -> dict:
        """「刷新全部」（不帶 `scan_id`，開新掃描）或「繼續上次掃描」（帶 `scan_id`）——每次呼叫
        處理一批，前端依回應的 `done`／`scan.status` 自動續跑；中斷（預算、上限、限流、錯誤）時
        停止並回報原因與可恢復時間，**不自動續跑**。只有 SU／SA。"""
        _require_opportunity_role()
        if analyst_source is None:
            raise HTTPException(status_code=409, detail=consensus_cache.NOT_CONFIGURED_MESSAGE)
        db = _db()
        if body.scan_id is None:
            if body.abandon_scan_id is not None:
                target = db.get_scan_run(body.abandon_scan_id)
                if target is None or not scan.is_open(target.status):
                    raise HTTPException(status_code=404, detail="找不到可以放棄的未完成掃描")
                _abandon_run(target)
            current = _scan_current(convert=True)
            if current is not None and body.mode == "quotes" and _is_auto_scan(current):
                # 手動「刷新行情」優先：系統自動發起的分析師資料更新讓路（已發布的共識保留；這一輪不算
                # 成功，之後的排程檢查至少隔一天再補跑）。只有 `quotes`——分析師更新之間互斥，避免重抓。
                _abandon_run(current)
                current = None
            if current is not None:
                raise HTTPException(status_code=409, detail={
                    "stage": "scan_open",
                    "message": "已經有一個未完成的掃描：請繼續它，或放棄後重新刷新全部",
                    "scan": _scan_view(current)})
            role = "superadmin" if superuser.current_role() >= superuser.Role.SUPERADMIN \
                else "superuser"
            run = _new_scan_run(owner_id=identity_resolver(), role=role, scope=body.scope,
                                mode=body.mode, trigger="manual")
            if body.mode == "quotes":
                # 初始化名單：範圍內**完全沒有已保存共識**的標的（「缺資料才補齊」，只補一次；失敗進既有冷卻）。
                # 其餘標的這一輪對分析師上游的請求為 0。
                have_data = _db().latest_consensus_snapshots(
                    _scan_symbols(run), source=analyst_source.name)
                run.v32["init_symbols"] = [s for s in _scan_symbols(run) if s not in have_data]
            if not db.create_scan_run(run):                   # 並行：另一個人剛開了
                raise HTTPException(status_code=409, detail={
                    "stage": "scan_open", "message": "已經有一個未完成的掃描",
                    "scan": _scan_view(_scan_current())})
        else:
            target = db.get_scan_run(body.scan_id)
            if target is None or not scan.is_open(target.status):
                raise HTTPException(status_code=404, detail="找不到這個未完成的掃描")
            run = _scan_current(convert=True)
            if run is None or run.scan_id != body.scan_id:
                raise HTTPException(status_code=404, detail="找不到這個未完成的掃描")
        try:
            out = _scan_batch(run)
        except Exception as exc:                      # noqa: BLE001 — 背景模式下錯誤也走有上限的自動重試
            if _wake.enabled:
                _bg_after_error(run.scan_id, exc, 0)
            raise
        return _bg_after_inline(out, run.scan_id)

    @app.post("/api/opportunity/scan/abandon")
    def opportunity_scan_abandon(body: ScanRequest) -> dict:
        """放棄一個未完成的掃描（前端已確認）：只停止剩餘工作，已發布的共識與策略全部保留。"""
        _require_opportunity_role()
        if body.scan_id is None:
            raise HTTPException(status_code=400, detail="需要 scan_id")
        target = _db().get_scan_run(body.scan_id)
        if target is None or not scan.is_open(target.status):
            raise HTTPException(status_code=404, detail="找不到可以放棄的未完成掃描")
        _abandon_run(target)
        return {"scan": _scan_view(_db().get_scan_run(target.scan_id)),
                "last_published": _scan_view(_db().latest_published_scan())}

    # ---- 一批（一種工作）與結算 ----

    def _scan_batch(run: ScanRun) -> dict:
        """處理這個掃描的下一批——**一批只做一種工作**（分析師資料或選擇權），兩種都能做時交替，沒有階段
        屏障。恢復前先檢查（不通過就 0 次上游請求、進度不動）：被擋住的工作先跳過（恢復時間已到的解除封鎖）；
        兩種都做不了就依剩餘工作結算（完成或中斷）。"""
        db = _db()
        now_iso = _iso(_now_dt())
        was_interrupted = run.status == scan.INTERRUPTED_V2
        db.update_scan_run(run.scan_id, {"status": scan.RUNNING_V2, "interrupt_reason": None,
                                         "resume_at": None, "updated_at": now_iso})
        run = db.get_scan_run(run.scan_id)
        if was_interrupted:
            # 使用者手動「繼續上次掃描」＝被擋的工作**重新嘗試一次**：預算、上限可能已經恢復（或被調整）；
            # 仍然被擋的會在 0 上游成本下再次記下封鎖（預算守門、上限計數都是先檢查再動作），所以重試不會多打
            # 任何請求。**例外：上游給的 Retry-After（限流）還在有效期內就保留**——那是對方的指示、我們沒有辦法
            # 不打上游就重新檢查，繼續只會在暫停期間打擾上游（恢復時間到了才會解除）。
            ws0 = _work_state(run)
            clear = [w for w in scan.WORKS
                     if not ((ws0[w].get("block") or {}).get("reason") == scan.RATE_LIMITED
                             and scan.block_active(ws0[w].get("block"), now_iso))]
            if clear:
                _scan_block(run.scan_id, clear, None)
            run = db.get_scan_run(run.scan_id)
        try:
            for w in scan.WORKS:                      # 恢復時間已到的封鎖：解除
                if not scan.block_active(_work_state(run)[w].get("block"), now_iso):
                    if _work_state(run)[w].get("block"):
                        _scan_block(run.scan_id, [w], None)
            _scan_ingest(run)
            run = db.get_scan_run(run.scan_id)
            ws = _work_state(run)
            items = db.list_scan_items(run.scan_id)
            ready = _scan_ready(items, now_iso)
            pick = scan.next_work(
                analyst_pending=not ws["analyst"].get("done"), options_ready=bool(ready),
                analyst_block=ws["analyst"].get("block"),
                options_block=ws["options"].get("block"), last=ws["last"], now_iso=now_iso)
            if pick == scan.WORK_ANALYST:
                out = _scan_analyst_batch(run)
            elif pick == scan.WORK_OPTIONS:
                out = _scan_options_batch(run, ready)
            else:
                return _scan_settle(run)
            if out.get("stopped_reason") == scan.ANOTHER_RUN_ACTIVE and was_interrupted:
                return _scan_lock_busy(run)             # 沒有人在驅動：恢復成「中斷」並寫明原因（#447）
            return out
        except BaseException:           # noqa: BLE001 — 任何錯誤都要讓掃描停在可繼續的狀態
            _logger.error("scan batch failed", exc_info=True)
            _scan_interrupt(db.get_scan_run(run.scan_id) or run, scan.ERROR)
            raise

    def _scan_settle(run: ScanRun, *, message: str | None = None) -> dict:
        """一批做完（或沒有工作可做）之後結算：寫進度指標；沒有剩餘工作＝掃描結束；有剩餘但兩種工作都被擋＝
        中斷（顯示最早能恢復的原因與時間）；其餘維持進行中。"""
        db = _db()
        run = db.get_scan_run(run.scan_id)
        items = db.list_scan_items(run.scan_id)
        metrics = _scan_metrics(run, items)
        now = _now_dt()
        now_iso = _iso(now)
        ws = _work_state(run)
        rows = _item_rows(items, run.frozen_scope)
        ready = scan.ready_items(rows, now_iso)
        cooling = scan.cooling_items(rows, now_iso)
        pending = [r for r in rows if r["status"] in (scan.PENDING, scan.COOLDOWN)]
        analyst_pending = not ws["analyst"].get("done")
        options_block = ws["options"].get("block")
        if pending and not ready and cooling:       # 剩下的全在冷卻中：顯示最早可試時間，0 次上游
            options_block = scan.make_block(
                scan.COOLING, scan.earliest(i.get("next_try_at") for i in cooling))
        step = scan.STEP_ANALYST if analyst_pending else scan.STEP_OPTIONS
        if not analyst_pending and not pending:
            status = scan.finished_status(metrics, rows)
            updated = sum(1 for r in rows if r["status"] == scan.DONE and scan.is_valid(r["result_state"]))
            applied = db.update_scan_run(run.scan_id, {
                "status": status, "step": scan.STEP_DONE,
                "metrics": {**metrics, "updated": updated, "reused": len(rows) - updated},
                # `published_at`＝「這次掃描發布了行情結果」。分析師資料更新（`analyst`）不發布任何策略，
                # 不能取代排行榜頂部／掃描面板上一次行情刷新的結果標示（#481），只記 `finished_at`。
                "published_at": None if _scan_mode(run) == "analyst" else _iso(now),
                "finished_at": _iso(now), "updated_at": _iso(now),
                "interrupt_reason": None, "resume_at": None})
            if applied and _scan_mode(run) in ("analyst", "full") and run.scope == "all":
                _record_analyst_update(run)
            return _scan_response(run.scan_id)
        nxt = scan.next_work(
            analyst_pending=analyst_pending, options_ready=bool(ready),
            analyst_block=ws["analyst"].get("block"), options_block=options_block,
            last=ws["last"], now_iso=now_iso)
        if nxt is None:
            blk = scan.primary_block({"analyst": ws["analyst"].get("block"),
                                      "options": options_block}, now_iso)
            if blk is not None:
                db.update_scan_run(run.scan_id, {"metrics": metrics, "step": step})
                _scan_interrupt(run, blk["reason"], resume_at=blk["resume_at"])
                return _scan_response(run.scan_id, stopped_reason=blk["reason"],
                                      message=message or blk.get("message"))
        db.update_scan_run(run.scan_id, {"metrics": metrics, "step": step,
                                         "updated_at": now_iso})
        return _scan_response(run.scan_id, message=message)

    def _request_split_refresh(run: ScanRun, symbol: str) -> None:
        """D6：把這一檔排進「刷新行情」掃描的分析師資料補更新名單（只有 quotes 模式；其餘模式的分析師資料
        本來就是這一輪新抓的）。同一檔不會重複排入；補更新交給既有的分析師批次（預算、冷卻、重試照舊）。"""
        if _scan_mode(run) != "quotes":
            return

        def mutate(v):
            lst = v.setdefault("split_refresh", [])
            if symbol not in lst:
                lst.append(symbol)
            v.setdefault("split_refresh_since", _iso(_now_dt()))
            v["work"].setdefault("analyst", {})["done"] = False
        _save_v32(run.scan_id, mutate)

    def _scan_analyst_batch(run: ScanRun) -> dict:
        db = _db()
        symbols = _scan_analyst_symbols(run)
        refresh_since = _parse_iso(run.analyst_since)
        if _scan_mode(run) == "quotes" and symbols:
            # 只留還需要打上游的：沒有任何已保存共識的（初始化），或剛確認分割的（補更新，起點＝排入時間，
            # 補更新成功後同一輪不會再抓第二次）。
            v = run.v32 or {}
            split_set = set(v.get("split_refresh") or [])
            have_data = db.latest_consensus_snapshots(symbols, source=analyst_source.name)
            symbols = [s for s in symbols if s in split_set or s not in have_data]
            if split_set:
                refresh_since = _parse_iso(v.get("split_refresh_since")) or refresh_since
        if not symbols:
            # `quotes`：每一檔都已有保存的共識——分析師資料工作直接完成，0 次上游、不開 job_run。
            def mutate_done(v):
                v["work"].setdefault("analyst", {})["done"] = True
            _save_v32(run.scan_id, mutate_done)
            return _scan_settle(run)
        started = _job_gate.start("consensus_refresh", "manual_all", scope="scan",
                                  scan_run_id=run.scan_id)
        if isinstance(started, job_runs.Refusal):
            info = started.to_json()                  # 每日 CPU 預算：兩種工作都擋
            msg = _scan_budget_message(info)
            _scan_block(run.scan_id, scan.WORKS,
                        scan.make_block(scan.DAILY_CPU, info["resume_at"], msg))
            return _scan_settle(run, message=msg)
        job = started
        since = refresh_since
        try:
            with job_runs.activate(job):
                result = _refresh_consensus(
                    symbols, batch_limit=_effective_consensus_refresh_policy.batch_size,
                    budget=refresh_run_budget,
                    force_since=since.timestamp() if since else None,
                    continuing=True)
        except BaseException:
            job.stopped_reason = "error"
            job.finish(outcome="failed")
            raise
        job.attempted = len(result.get("processed_symbols") or [])
        job.succeeded = int(result.get("succeeded") or 0)
        job.failed = int(result.get("failed") or 0)
        rem = result.get("remaining")
        job.remaining = len(rem) if isinstance(rem, (list, tuple)) else int(rem or 0)
        job.stopped_reason = result.get("stopped_reason")
        reason = result.get("stopped_reason")
        progress = _analyst_progress(symbols, run.analyst_since)
        job.detail = {"scan_id": run.scan_id, "step": "analyst", "analyst": progress}
        job.finish()
        if reason == "another_run_active":
            return _scan_response(run.scan_id, stopped_reason="another_run_active",
                                  message=result.get("message"))
        _scan_set_last(run.scan_id, scan.WORK_ANALYST)
        # 先對帳：這一批（以及先前中途被砍的批次）已更新成功的股票，逐檔發布共識、篩選、排進待辦。
        _scan_ingest(db.get_scan_run(run.scan_id))
        if reason == "rate_limited":
            _scan_block(run.scan_id, [scan.WORK_ANALYST],
                        scan.make_block(scan.RATE_LIMITED, result.get("rate_limited_until"),
                                        result.get("message")))
        elif reason == "daily_cap":
            _scan_block(run.scan_id, [scan.WORK_ANALYST],
                        scan.make_block(scan.UPSTREAM_CAP,
                                        job_runs.resume_at(job_runs.budget_day(ny_today())),
                                        result.get("message")))
        if not result.get("remaining"):
            # 沒有剩下可以抓的了（最後一檔剛好觸發限流／上限也一樣）：分析師資料工作做完。
            def mutate(v):
                v["work"].setdefault("analyst", {})["done"] = True
            _save_v32(run.scan_id, mutate)
        return _scan_settle(run, message=result.get("message"))

    def _scan_options_batch(run: ScanRun, ready: Sequence[ScanItem]) -> dict:
        db = _db()
        policy = opportunity_analysis_policy
        # (c) 上游 429 暫停中：只擋選擇權這一種工作，顯示可恢復時間；0 次上游
        for source in ("yahoo", "cboe"):
            blocked = chain_backoff.status(db, source)
            if blocked is not None and source == "yahoo":
                _scan_block(run.scan_id, [scan.WORK_OPTIONS],
                            scan.make_block(scan.RATE_LIMITED, blocked["blocked_until"]))
                return _scan_settle(run)
        first = db.opportunity_analyses_for_update([ready[0].symbol]).get(ready[0].symbol)
        first_cost = scan.estimate_cost(first.cpu_seconds if first else None)
        started = _job_gate.start("option_analysis", "manual_all", scope="scan",
                                  scan_run_id=run.scan_id, estimate=first_cost)
        if isinstance(started, job_runs.Refusal):
            info = started.to_json()
            msg = _scan_budget_message(info)
            _scan_block(run.scan_id, scan.WORKS,
                        scan.make_block(scan.DAILY_CPU, info["resume_at"], msg))
            return _scan_settle(run, message=msg)
        job = started
        holder = f"scan-options:{uuid.uuid4().hex}"
        lock_ttl = FUNCTION_MAX_DURATION_SECONDS + consensus_cache.RUN_LOCK_MARGIN_SECONDS
        if not db.acquire_consensus_refresh_lease(consensus_cache.RUN_LOCK_KEY, holder,
                                                  now=_clock(), ttl_seconds=lock_ttl):
            job.stopped_reason = "another_run_active"
            job.finish(outcome="skipped")
            return _scan_response(run.scan_id, stopped_reason="another_run_active")
        token = _system_job.set(True)
        deadline = time.monotonic() + refresh_run_budget.total_seconds()
        td = consensus_cache.trading_day(ny_today()).isoformat()
        stop: str | None = None
        message: str | None = None
        processed = 0
        try:
            with job_runs.activate(job):
                for item in ready:
                    if time.monotonic() >= deadline and processed:
                        break                       # 單批時間用完＝換下一批，不算中斷
                    prev = db.opportunity_analyses_for_update([item.symbol]).get(item.symbol)
                    # 開始處理下一檔前：剩餘預算夠不夠這一檔的預估成本（進行中的那一檔不中斷）
                    est = scan.estimate_cost(prev.cpu_seconds if prev else None)
                    room = _job_gate.headroom(job)
                    if room is not None and room < est:
                        _scan_block(run.scan_id, scan.WORKS, scan.make_block(
                            scan.DAILY_CPU, job_runs.resume_at(job_runs.budget_day(ny_today())),
                            f"今日程式測得 CPU 預算不足以處理下一檔（剩 {max(room, 0):.1f} 秒、"
                            f"預估 {est:.1f} 秒），已停止；進度保留，額度恢復後接續"))
                        break
                    entry = item.entry or {}
                    cons = {"mean": entry.get("mean"), "target_month": entry.get("target_month")}
                    # 分析**入選當下綁定的那一版**共識（跨日續跑也一樣），不重讀最新資料混入。
                    sid = entry.get("snapshot_id")
                    bound = db.consensus_snapshots_by_id([sid]) if sid else {}
                    live = {i["symbol"]: i for i in consensus_cache.watch_items(
                        db, analyst_source, [item.symbol], _opp_effective(None), ny_today(),
                        target_month_rule=_effective_target_month_rule,
                        snapshots=({item.symbol: bound[sid]} if sid in bound else None))}
                    consensus_item = {**(live.get(item.symbol) or cons),
                                      **{k: v for k, v in cons.items() if v is not None}}
                    seen = _fingerprint(prev)      # 這一檔分析開始時的結果指紋（V3.1 收尾，保留）
                    c0 = time.process_time()
                    outcome, record = _analyze_core(db, item.symbol, consensus_item, prev, td,
                                                    policy)
                    cpu = round(time.process_time() - c0, 3)
                    job.attempted += 1
                    status_ = outcome.get("status")
                    now_s = _iso(_now_dt())
                    if outcome.get("stop") in ("fused", "rate_limited"):
                        # 沒有真的算成：這一檔留在待辦，這種工作先停、等恢復（另一種工作不受影響）
                        stop = (scan.VENDOR_FUSE if outcome["stop"] == "fused"
                                else scan.RATE_LIMITED)
                        message = outcome.get("error")
                        resume_at = None
                        if stop == scan.RATE_LIMITED:
                            for source in ("yahoo", "cboe"):
                                blocked = chain_backoff.status(db, source)
                                if blocked is not None:
                                    resume_at = blocked["blocked_until"]
                                    break
                            if resume_at is None:        # 沒有封鎖窗（例如自訂來源）：用上游給的 Retry-After
                                resume_at = _iso(_now_dt() + timedelta(
                                    seconds=outcome.get("retry_after_seconds") or 60))
                        else:
                            resume_at = job_runs.resume_at(job_runs.budget_day(ny_today()))
                        _scan_block(run.scan_id, [scan.WORK_OPTIONS],
                                    scan.make_block(stop, resume_at, message))
                        job.failed += 1
                        break
                    processed += 1
                    rec_dict: dict | None
                    if status_ in (opportunity_analysis.DONE, opportunity_analysis.NO_CANDIDATES):
                        job.succeeded += 1
                        fields = {"status": scan.DONE,
                                  "result_state": scan.result_state_of(
                                      status_, (record.result if record else None)),
                                  "attempts": item.attempts + 1}
                        rec_dict = dataclasses.asdict(record)
                    elif status_ == opportunity_analysis.UNAVAILABLE:
                        job.skipped += 1
                        fields = {"status": scan.DONE, "result_state": "unavailable",
                                  "attempts": item.attempts + 1}
                        rec_dict = dataclasses.asdict(record) if record else None
                    elif status_ == opportunity_analysis.QUOTE_INSUFFICIENT:
                        job.failed += 1
                        cooldown_hit = bool(outcome.get("cooldown"))
                        # 冷卻內（這次沒有請求）：留待冷卻結束再試；剛剛才打過的：這次掃描的終局，列入
                        # 「報價不足」由使用者稍後再按。
                        fields = {"status": scan.COOLDOWN if cooldown_hit else scan.DONE,
                                  "result_state": "quote_insufficient",
                                  "attempts": item.attempts + (0 if cooldown_hit else 1),
                                  "next_try_at": outcome.get("next_retry_at"),
                                  "error": outcome.get("error")}
                        rec_dict = (None if cooldown_hit else
                                    {"status": status_, "error": outcome.get("error"),
                                     "next_retry_at": outcome.get("next_retry_at"),
                                     "attempted_at": now_s})
                    else:
                        job.failed += 1
                        fields = {"status": scan.FAILED, "result_state": "failed",
                                  "attempts": item.attempts + 1, "error": outcome.get("error")}
                        rec_dict = {"status": opportunity_analysis.FAILED,
                                    "error": outcome.get("error"), "attempted_at": now_s}
                        if outcome.get("split_refresh"):
                            _request_split_refresh(run, item.symbol)
                    # V3.2：每檔算完就發布（結果列、共識指標與這一檔的掃描進度在同一個交易）；沒有暫存區。
                    with db.transaction():
                        if rec_dict is not None:
                            _publish_item(db, symbol=item.symbol, status=fields["status"],
                                          result_state=fields["result_state"], rec=rec_dict,
                                          seen=seen, td=td, policy=policy,
                                          bound_sid=entry.get("snapshot_id"))
                        db.update_scan_item(run.scan_id, item.symbol, {
                            **fields, "cpu_seconds": cpu, "record": None, "updated_at": now_s})
                    db.update_scan_run(run.scan_id, {"updated_at": now_s})
        except BaseException:
            job.stopped_reason = "error"
            job.finish(outcome="failed")
            raise
        finally:
            _system_job.reset(token)
            db.release_consensus_refresh_lease(consensus_cache.RUN_LOCK_KEY, holder)
        items = db.list_scan_items(run.scan_id)
        metrics = _scan_metrics(run, items)
        job.remaining = sum(1 for i in items if i.status in (scan.PENDING, scan.COOLDOWN))
        job.stopped_reason = stop
        job.detail = {"scan_id": run.scan_id, "step": "options", "processed": processed,
                      "metrics": metrics}
        job.finish()
        _record_metric("opportunity_analysis_count", ny_today(), count=processed)
        _scan_set_last(run.scan_id, scan.WORK_OPTIONS)
        return _scan_settle(run, message=message)

    # ---------- 機會搜尋：更新分析師資料（LIVE-T3／#398） ----------

    @app.post("/api/opportunity/consensus/update")
    def opportunity_consensus_update(body: ConsensusUpdateRequest) -> dict:
        """SU／SA 的「更新分析師資料」與單檔「重試」，與每日 cron 同一套核心
        （`_refresh_consensus()`）：每次呼叫只處理一小批（`batch_size`，受
        `refresh_run_budget` 約束），其餘放 `remaining`，前端依它自動續跑；
        回應帶全體進度（`progress`）。

        指定 `symbols`（重試）時：不在更新母體裡 400；一檔都不能抓時照實
        拒絕、不打上游——每日上限已滿 429（`consensus_daily_cap`），來源 429
        後的全站暫停中 429（`consensus_rate_limited`，帶 `rate_limited_until`），其餘
        （今天已成功、冷卻中、重試用完、別人正在處理）409
        （`consensus_not_retryable`，帶第一檔的 `state`／`next_retry_at` 與
        每一檔的 `skipped`）；另一個更新（其他使用者或另一次手動更新）正在跑時 409
        （`consensus_run_active`）。不指定 `symbols`（繼續更新）時則照常 200，
        `stopped_reason: "another_run_active"`、`message` 說明。代號先 canonical 化（去空白、轉大寫、`BRK-B` →
        `BRK.B`，#404）再比對更新母體。"""
        _require_opportunity_role()
        if analyst_source is None:
            raise HTTPException(status_code=409,
                                detail=consensus_cache.NOT_CONFIGURED_MESSAGE)
        universe = _consensus_update_universe()
        symbols = universe
        if body.symbols is not None:
            symbols = list(dict.fromkeys(canonical_symbol(s) for s in body.symbols))
            allowed = set(universe)
            outside = [s for s in symbols if s not in allowed]
            if outside:
                raise HTTPException(
                    status_code=400,
                    detail=f"這些代號不在分析師資料的更新範圍：{'、'.join(outside)}")
        manual_all = body.symbols is None
        force_since = None
        since_iso = None
        if manual_all:
            # 手動「全部」：這一輪的起點。續跑帶回同一個起點；讀不懂就當第一次。
            since_iso = body.since or _iso(_now_dt())
            try:
                force_since = datetime.fromisoformat(
                    since_iso.replace("Z", "+00:00")).timestamp()
            except ValueError:
                since_iso = _iso(_now_dt())
                force_since = _now_dt().timestamp()
        started = _job_gate.start("consensus_refresh",
                                  "manual_all" if manual_all else "manual_single",
                                  scope="analyst_data")
        if isinstance(started, job_runs.Refusal):
            # 每日 CPU 預算用完：0 上游。已更新的資料與待辦都保留，額度恢復後手動繼續。
            info = started.to_json()
            if not manual_all:
                raise _budget_failure(started)
            return {"source": analyst_source.name, "as_of": ny_today().isoformat(),
                    "processed": 0, "processed_symbols": [], "succeeded": 0, "failed": 0,
                    "already_attempted_today": 0, "remaining": list(symbols),
                    "skipped": [], "stopped_reason": job_runs.BUDGET_REASON,
                    "message": info["message"],
                    "budget": {k: v for k, v in info.items() if k != "message"},
                    "rate_limited_until": None, "run_since": since_iso,
                    "progress": _consensus_status(universe)["progress"]}
        run = started
        try:
            with job_runs.activate(run):
                result = _refresh_consensus(
                    symbols, batch_limit=_effective_consensus_refresh_policy.batch_size,
                    budget=refresh_run_budget, force_since=force_since,
                    continuing=body.since is not None)
        except BaseException:
            run.stopped_reason = "error"
            run.finish(outcome="failed")
            raise
        run.attempted = len(result.get("processed_symbols") or [])
        run.succeeded = int(result.get("succeeded") or 0)
        run.failed = int(result.get("failed") or 0)
        run.skipped = len(result.get("skipped") or [])
        rem = result.get("remaining")
        run.remaining = len(rem) if isinstance(rem, (list, tuple)) else int(rem or 0)
        run.stopped_reason = result.get("stopped_reason")
        run.finish()
        if manual_all:
            result = {**result, "run_since": since_iso}
        if body.symbols is not None and not result["processed_symbols"]:
            if result["stopped_reason"] == "another_run_active":
                raise HTTPException(status_code=409, detail={
                    "stage": consensus_cache.RUN_ACTIVE_STAGE,
                    "message": result["message"]})
            if result["stopped_reason"] == "rate_limited":
                raise HTTPException(status_code=429, detail={
                    "stage": consensus_cache.RATE_LIMITED_STAGE,
                    "message": result["message"],
                    "rate_limited_until": result["rate_limited_until"]})
            if result["stopped_reason"] == "daily_cap":
                raise HTTPException(status_code=429, detail={
                    "stage": consensus_cache.DAILY_CAP_STAGE,
                    "message": result["message"],
                    "upstream_calls_today": result["upstream_calls_today"],
                    "daily_cap": result["daily_cap"]})
            if result["skipped"]:
                # `symbol`／`state`／`next_retry_at` 沿用第一檔（相容舊前端）；
                # `skipped` 列出每一檔與原因。
                skip = result["skipped"][0]
                raise HTTPException(status_code=409, detail={
                    "stage": consensus_cache.NOT_RETRYABLE_STAGE,
                    "message": "；".join(f"{s['symbol']}：{s['message']}"
                                        for s in result["skipped"]),
                    "symbol": skip["symbol"], "state": skip["state"],
                    "next_retry_at": skip["next_retry_at"],
                    "skipped": result["skipped"]})
        status = _consensus_status(universe)
        return {**result, "progress": status["progress"]}

    @app.get("/api/opportunity/consensus/status")
    def opportunity_consensus_status() -> dict:
        """更新狀態（只限 SU／SA）：每檔最後成功／嘗試時間、失敗原因、今日已
        重試次數、下次可重試時間；全體進度、資料日期、今日上游呼叫數與參數。"""
        _require_opportunity_role()
        if analyst_source is None:
            return _consensus_status([])
        stored = _db().get_settings(owner=identity_resolver())
        opportunity = _opp_effective(
            stored.opportunity_search if stored else None)
        return _consensus_status(
            _consensus_update_universe(),
            search_symbols=search_universe.resolve_universe(opportunity).symbols)

    def _consensus_status(universe: list[str], *,
                          search_symbols: Sequence[str] = ()) -> dict:
        return consensus_cache.refresh_status(
            _db(), analyst_source, universe, ny_today(), now=_clock(),
            policy=_effective_consensus_refresh_policy, search_symbols=search_symbols,
            metrics_enabled=enable_metrics)

    @app.get("/api/opportunity/consensus-detail/{symbol}")
    def opportunity_consensus_detail(symbol: str) -> dict:
        """個股共識詳細資料（LIVE-T2／#399）：目前有效的個別券商目標價（原始
        值、發布日、分割換算後的值）、平均／標準差／D／自身歷史百分位、每月
        D 序列與合格點數、不合格原因。只讀全站共識快取、不打上游；`item`
        與共識清單同一份（含依這位使用者門檻的 `gate`）。"""
        _require_opportunity_role()
        ticker = canonical_symbol(symbol)    # BRK-B → BRK.B（#404）
        if not search_universe.is_valid_ticker(ticker):
            raise HTTPException(status_code=400, detail="股票代號格式不正確")
        stored = _db().get_settings(owner=identity_resolver())
        opportunity = _opp_effective(
            stored.opportunity_search if stored else None)
        return consensus_cache.detail_view(
            _db(), analyst_source, ticker, opportunity, ny_today(),
            rules=_effective_consensus_rules,
            target_month_rule=_effective_target_month_rule)

    # ---------- 機會搜尋：跨標的搜尋（OS-04／#393） ----------

    @app.post("/api/opportunity/search")
    def opportunity_search_run(body: opportunity_search.SearchRequest) -> dict:
        """為共識入選股逐檔跑**既有**分析，回傳每個家族的代表候選摘要列。

        - 省略 `symbols` ＝ 共識清單的入選集合（`consensus_cache.
          selected_items()`，與 `GET /api/opportunity/consensus` 同一份）；
          傳了必須是它的子集（續跑時傳回上次的 `remaining`），否則 400。
          超過 `fetch_cap` 只取前 N 檔、其餘原樣放 `deferred`（`truncated:
          true`），不自動續跑——使用者明確以 `symbols=deferred` 再搜尋一次。
        - 每檔：`target_price = mean`、`target_month` 取清單項目（#390 暫定
          規則）→ **既有** `_fetch_chain()`（Global Vendor Fuse、429 退避）
          → **既有** `_analyze()` → `opportunity_search.rows_for_symbol()`
          （既有 `store.representative_candidates_by_family()` 投影）。搜尋
          自己不算任何損益／報酬／成本、不過濾；完整 view 不落地。
        - 沿用 Refresh Run 的 `refresh_run_group_limit`（每次一檔）與
          `refresh_run_budget`；其餘放 `remaining`。`processed` ∪
          `remaining` ＝ 本次輸入，互不重疊；`failures` ⊆ `processed`。
        - Global Vendor Fuse 熔斷：停止、該檔與其後全部回 `remaining`、
          `stopped_reason: "fused"`，`message` 沿用既有降級文案。
        - 失敗原因照實（LIVE-T4／#400）：零候選帶基準到期日、其他有候選的
          到期日與引擎對每個策略的訊息；有結果但缺了選定家族的股票放
          `incomplete`（例如大型 chain 的 Butterfly 窮舉逾時）。只搬引擎
          已算好的欄位，不放寬任何過濾。
        """
        _require_opportunity_role()
        if analyst_source is None:
            raise HTTPException(status_code=409,
                                detail=consensus_cache.NOT_CONFIGURED_MESSAGE)
        db = _db()
        today = ny_today()
        stored = db.get_settings(owner=identity_resolver())
        settings = _opp_effective(
            stored.opportunity_search if stored else None)
        enabled = _enabled_families()
        if body.strategies:
            _policy_refuse(body.strategies, enabled)
        families = [f for f in enabled
                    if f in (body.strategies or settings["strategies"])]
        sort = body.sort or settings["sort"]
        selected = {i["symbol"]: i for i in consensus_cache.selected_items(
            db, analyst_source, settings, today,
            target_month_rule=_effective_target_month_rule)}
        if body.symbols is None:
            requested = list(selected)
        else:
            requested = list(dict.fromkeys(canonical_symbol(s) for s in body.symbols))
            outside = [s for s in requested if s not in selected]
            if outside:
                raise HTTPException(
                    status_code=400,
                    detail=f"這些代號不在目前符合條件的股票中：{'、'.join(outside)}")
        # 超過單次上限的檔不丟掉、也不自動續跑（那會繞過上限）：放進
        # `deferred` 交回去，使用者明確再發一次搜尋才處理（#389 §8）。
        cap = _effective_opportunity_fetch_cap
        queue, deferred = requested[:cap], requested[cap:]
        subtypes = subtypes_of(normalize_families(families))

        rows: list[dict] = []
        failures: list[dict] = []
        incomplete: list[dict] = []
        processed: list[str] = []
        remaining: list[str] = []
        stopped_reason: str | None = None
        message: str | None = None
        fetches_used = 0
        deadline = time.monotonic() + refresh_run_budget.total_seconds()

        def fail(symbol: str, reason: str, text: str, **extra) -> None:
            failures.append({"symbol": symbol, "reason": reason,
                             "message": text, **extra})

        for index, symbol in enumerate(queue):
            if fetches_used and (fetches_used >= refresh_run_group_limit
                                 or time.monotonic() >= deadline):
                remaining = queue[index:]
                break
            item = selected[symbol]
            month = item["target_month"]
            if month is None or month_is_over(TargetMonth.from_key(month), today):
                processed.append(symbol)
                fail(symbol, "invalid_month", f"{symbol} 的目標月份無效，略過")
                continue
            scenario = opportunity_search.scenario_params(symbol, item, month, families)
            fetches_used += 1
            try:
                snap = _fetch_chain(symbol, (month,), baseline_only=True)     # #432
            except FetchError as e:
                detail = _classify_fetch_failure(db, e, symbol).detail
                if isinstance(e, vendor_fuse.GlobalVendorFuseTripped):
                    stopped_reason, message = "fused", detail["message"]
                    remaining = queue[index:]
                    break
                if is_rate_limit_stop(e):
                    # V3.1-T6（#426）：限流 → 這一檔記失敗、之後的不再打上游，留給使用者稍後續跑。
                    processed.append(symbol)
                    fail(symbol, "fetch_failed", detail["message"], stage=detail["stage"])
                    stopped_reason, message = "rate_limited", detail["message"]
                    remaining = queue[index + 1:]
                    break
                processed.append(symbol)
                if detail["stage"] == "quote_insufficient":     # 報價不足的冷卻內（0 次上游）
                    fail(symbol, "quote_insufficient", detail["message"],
                         stage="quote_insufficient", next_retry_at=detail.get("next_retry_at"))
                    continue
                fail(symbol, "fetch_failed", detail["message"], stage=detail["stage"])
                continue
            processed.append(symbol)
            try:
                view, _snapshot = _analyze(
                    scenario_id=f"opportunity-search:{symbol}", symbol=symbol,
                    target_price=scenario["target_price"], target_month=month,
                    strategies=subtypes, snap=snap,
                    expiry_scope=service.EXPIRY_SCOPE_BASELINE)
            except HTTPException as e:
                detail = e.detail if isinstance(e.detail, dict) else {}
                if detail.get("stage") == "quote_insufficient":
                    # V3.1-T2（#423）：報價不足——這一檔列入「報價不足」，稍後再按；同一次搜尋
                    # 內不立即重打（冷卻已記）。
                    fail(symbol, "quote_insufficient", detail.get("message", str(e.detail)),
                         stage="quote_insufficient", next_retry_at=detail.get("next_retry_at"))
                    continue
                fail(symbol, "analysis_failed",
                     detail.get("message", str(e.detail)), stage=detail.get("stage"))
                continue
            found = opportunity_search.rows_for_symbol(view, item=item,
                                                       scenario=scenario)
            if not found:
                # 沒有任何家族有最佳策略：原因各自獨立（V3.1-T3／#424）——方向不明確、
                # 選擇權到期日不足、目標價成立仍無獲利策略、真正沒有合格策略，不混成同
                # 一種「無合格策略」。
                statuses = opportunity_search.family_statuses(
                    view, scenario=scenario, families=families)
                codes = {st["code"] for st in statuses.values()}
                reason = next((c for c in (opportunity_search.DIRECTION_UNCLEAR,
                                           opportunity_search.EXPIRY_INSUFFICIENT,
                                           opportunity_search.NO_PROFITABLE) if c in codes),
                              "no_candidates")
                if reason != "no_candidates":
                    why = "；".join(f"{opportunity_search.FAMILY_LABELS[f]}：{st['label']}"
                                    f"（{st['message']}）" for f, st in statuses.items())
                    fail(symbol, reason, f"{symbol} 沒有可推薦的最佳策略：{why}",
                         statuses=statuses,
                         direction=opportunity_search.direction_info(view, item=item))
                    continue
                # 引擎自己對每個策略的原因照實帶出（LIVE-T4／#400）：真實
                # chain 的零候選多半是長天期流動性差或到期日稀疏，說清楚
                # 卡在哪，不放寬過濾。
                detail = opportunity_search.no_candidates_detail(
                    view, symbol=symbol, target_month=month)
                fail(symbol, "no_candidates", detail.pop("message"), **detail)
                continue
            rows.extend(found)
            missing = opportunity_search.missing_families(
                view, symbol=symbol, families=families, rows=found, scenario=scenario)
            if missing is not None:
                incomplete.append(missing)
        return {"rows": opportunity_search.sort_rows(rows, sort),
                "failures": failures, "incomplete": incomplete,
                "remaining": remaining,
                "processed": processed, "fetches_used": fetches_used,
                "fetch_cap": cap, "truncated": bool(deferred),
                "deferred": deferred,
                "stopped_reason": stopped_reason, "message": message,
                "sort": sort, "strategies": families,
                "sort_options": opportunity_settings.sort_options()}

    def _historical_iv_enabled(iv: UsageSetting, creds: dict[str, dict]) -> bool:
        """Historical IV 模組解鎖的唯一判準（#126）。

        預設（無）＝鎖著；選了自訂但 credential 未設定或驗證沒過，也是
        鎖著——**不進半殘狀態**。這條規則只寫一次，端點的守門與畫面的
        顯示都讀它。
        """
        if iv.mode != providers.MODE_CUSTOM or not iv.provider:
            return False
        return creds.get(iv.provider, {}).get("status") == "ok"

    def _market_data_fallback(md: UsageSetting, creds: dict[str, dict]) -> dict:
        """Market Data 這一列現在實際會用哪個來源，以及（若有）退回的原因。

        判準與 `_chain_fetcher()` 真正執行時走的分支同一套，兩者若分家，
        設定頁就會顯示一個跟實際抓取行為不符的來源。
        """
        default = {"source": providers.DEFAULT_LABELS[providers.MARKET_DATA],
                   "fallback": False, "reason": None}
        if md.mode != providers.MODE_CUSTOM or not md.provider:
            return default
        cred = creds.get(md.provider, {})
        label = providers.label_for(md.provider) or md.provider
        if cred.get("status") == "ok":
            return {"source": label, "fallback": False, "reason": None}
        reason = ({"unset": "尚未設定 token",
                   "unverified": "尚未測試連線"}.get(cred.get("status"))
                  or cred.get("reason") or "驗證失敗")
        return {"source": providers.DEFAULT_LABELS[providers.MARKET_DATA],
                "fallback": True, "reason": f"{label}{reason}，改用預設來源"}

    @app.get("/api/settings")
    def get_settings() -> dict:
        return _settings_view()

    @app.put("/api/settings")
    def put_settings(req: SettingsRequest) -> dict:
        # 機會搜尋設定只開放 SU／SA 寫（#389 §7）：Normal／匿名送了
        # `opportunity_search` 就整個請求 403、什麼都不寫——它的自訂清單
        # 會進全站每日共識更新的母體，不能讓任何人往裡塞。不帶這個鍵的
        # 請求（既有兩列資料源）對所有人照舊。先檢查權限、才建立 owner。
        if req.opportunity_search is not None:
            _require_opportunity_role()
        owner = _persistent_owner()

        custom_before: set[str] = set()
        custom_after: set[str] = set()

        def merged(stored: DataSourceSettings | None) -> DataSourceSettings:
            previous = stored.opportunity_search if stored else None
            opportunity = previous
            custom_before.clear()
            custom_before.update((previous or {}).get("custom_symbols") or [])
            if req.opportunity_search is not None:
                try:
                    opportunity = opportunity_settings.merge(
                        previous, req.opportunity_search, _enabled_families())
                except opportunity_settings.OpportunitySearchInvalid as e:
                    # 跨欄位規則合併後才看得出來；組成與欄位驗證相同形狀的
                    # 422，前端只需要認一種錯誤格式。
                    raise RequestValidationError([{
                        "type": "value_error",
                        "loc": ("body", "opportunity_search", e.field),
                        "msg": f"Value error, {e}",
                        "input": None}]) from None
            custom_after.clear()
            custom_after.update((opportunity or {}).get("custom_symbols") or [])
            return DataSourceSettings(
                market_data=UsageSetting(mode=req.market_data.mode,
                                         provider=req.market_data.provider),
                historical_iv=UsageSetting(mode=req.historical_iv.mode,
                                           provider=req.historical_iv.provider),
                updated_at=now_utc_iso(), owner_id=owner,
                opportunity_search=opportunity,
                # V3-02（#411）：「我的關注」只由自己的端點改，這裡原樣保留。
                opportunity_watch=stored.opportunity_watch if stored else None)

        # 部分更新的「讀 → 合併 → 寫」必須原子：兩個分頁同時各存一道門檻，
        # 兩個都要留下（`Storage.update_settings()` 鎖住這個 owner 的設定）。
        _db().update_settings(owner, merged)
        # 刻意不寫事件紀錄：這條路徑上有 provider id 沒問題，但把設定變更
        # 寫進 append-only 紀錄會讓「token 絕不進事件紀錄」這條 AC 從
        # 「結構上不可能」退成「靠這裡沒寫錯」。設定是單一狀態、不是需要
        # 稽核序列的東西，不值得為此擴大 token 的暴露面。
        view = _settings_view()
        # V3.1-T0（#430）：自訂清單新增了代號——只補這些新代號缺少的分析師資料
        # （其餘動作：改門檻、排序、策略、移除代號……一律不抓）。
        new_symbols = sorted(custom_after - custom_before) if req.opportunity_search else []
        if new_symbols:
            view = {**view, "auto_fill": {"custom_list": _fill_analyst(new_symbols)}}
        return view

    @app.put("/api/settings/credentials/{provider}")
    def put_credential(provider: str, req: CredentialRequest,
                       request: Request) -> dict:
        """PB-09（#298）第一個 User Level 授權規則、AUTH-03（#310）
        起改用三層角色：Normal User 的 Anonymous Owner 結構性寫不進任何
        第三方 token（OD-3）。CLAUDE-BETA-LAUNCH-FINAL-001：最低角色從
        Super Admin 降為 **Super User**（Owner 決策：SU 要能管理自己的
        API／Data Source credential）。**先驗證軸二、再驗證 provider
        白名單、才碰 storage**。owner_id（軸一）維持不變——寫進去的
        永遠是這次請求解析出的那個 owner，沒有任何 owner 參數，SU／SA
        都不會因為這個動作而變成別人、也管不到別人的 token。"""
        superuser.require_role(superuser.Role.SUPERUSER)
        if not providers.is_supported(provider):
            # 自訂不等於任意資料源：不在白名單就是不支援，不接受任何
            # 「先存起來再說」的 provider id。
            raise HTTPException(status_code=400,
                                detail=f"不支援的資料源：{provider}")
        _db().save_credential(ProviderCredential(
            provider=provider, token=req.token, updated_at=now_utc_iso(),
            owner_id=_persistent_owner()))
        return _settings_view()

    @app.post("/api/settings/credentials/{provider}/test")
    def test_credential(provider: str, request: Request) -> dict:
        """測試連線：用已儲存的 token 對該 Provider 做一次真實驗證。

        結果存起來（設定頁重載不必重測）。驗證失敗**不是** HTTP 錯誤——
        「這把 token 不能用」是這個端點的正常答案之一，回 200 帶狀態，
        呼叫端才不必為了讀一個預期內的結果去 catch。

        PB-09（#298）／AUTH-03（#310）：同一組 gate（CLAUDE-BETA-LAUNCH-
        FINAL-001 起最低 Super User）——沒帶有效 SU／SA role session 的
        請求拿不到「用已存好的 token 打一次外部 API」這個能力，不能只靠
        「Normal User 反正沒有 credential 可測」這個間接後果當防線。只測
        這次請求自己 owner 的 credential。
        """
        superuser.require_role(superuser.Role.SUPERUSER)
        if not providers.is_supported(provider):
            raise HTTPException(status_code=400,
                                detail=f"不支援的資料源：{provider}")
        owner = identity_resolver()
        cred = _db().get_credential(provider, owner=owner)
        if cred is None:
            raise HTTPException(status_code=400,
                                detail="尚未設定 token，無法測試連線")
        outcome = verify_provider(provider, cred.token)
        _db().save_verification(ProviderVerification(
            provider=provider, ok=outcome.ok, reason=outcome.reason,
            checked_at=now_utc_iso(), owner_id=owner))
        return _settings_view()

    @app.delete("/api/settings/credentials/{provider}")
    def delete_credential(provider: str, request: Request) -> dict:
        """PB-09（#298）／AUTH-03（#310）：刪除也是對
        `owner_credentials` 的寫入，同一套 gate（最低 Super User，只刪
        這次請求自己 owner 的那把）——一致性優先於「反正 Normal User 也
        刪不到自己沒有的東西」這個間接推論。"""
        superuser.require_role(superuser.Role.SUPERUSER)
        if not providers.is_supported(provider):
            raise HTTPException(status_code=400,
                                detail=f"不支援的資料源：{provider}")
        _db().delete_credential(provider, owner=identity_resolver())
        # 不存在也回 200＋現況：呼叫端要的是「現在沒有這把 credential」，
        # 而那在兩種情況下都已經成立。
        return _settings_view()

    return app
