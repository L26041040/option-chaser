"""Neon Postgres 儲存 adapter（V2／#50）。

serverless 前提：函式壽命極短，不在程序內自行維護長連線，仍靠 Neon 的
pooler 端點負責連線池化。**PERF-01（#177）／T02（#186）修形**：同一個
HTTP request 期間共用同一條連線（`request_scope()`，由 `main.py` 的
middleware 進入時註冊、離開時歸還），不是像 warm `/iv-history` 這種一次
觸發十幾次 `Storage` method 呼叫的路徑那樣，每次呼叫都各自重新開一條
全新連線；**惰性**：scope 進入時不主動開連線，第一次真正呼叫到某個
`Storage` method 才開——完全不碰 storage 的 request 因此零連線握手。
沒有進到 `request_scope()`（例如測試直接呼叫 adapter method）或 scope
內共用連線已經試過且失敗時，退回逐次開連線的既有行為，見 `_connect()`。

大 JSON（結果 view dict，十萬字元等級）存 JSONB：psycopg 直接對應
Python dict，不需自己 `json.dumps`。時間欄位存 ISO 字串而非 timestamptz
——與引擎既有的 ISO 字串慣例一致，避免時區在邊界上被悄悄轉換。
"""
from __future__ import annotations

import contextvars
import uuid
from collections.abc import Iterable, Mapping, Sequence
from contextlib import contextmanager

import psycopg
from psycopg.types.json import Jsonb

from . import (AnalystEventRow, RevokedCredential, identity_token_hash, require_tombstone_reason, LEGACY_SINGLETON_TABLES, RETIRED_TABLES, SCENARIO_CHILD_TABLES,
               BrowserIdentity, ChainBackoffEntry, ConsensusDetailRecord, ConsensusRefreshState, OpportunityAnalysisRecord,
               ConsensusSnapshotRecord, ConsensusVersionRef, ContractHistory,
               ResolvedCredential,
               DataSourceSettings, DividendCacheEntry, Feedback, IvBackfillRun,
               IvObservation, JobRun, LineageReport, MetricEntry, Owner,
               OwnerLifecycleFacts, OwnerMigrationConflict, OwnerSettingsBundle,
               OWNER_RATE_LIMIT_SCOPE, ProviderCredential, ProviderVerification,
               RateCacheEntry, RateLimitBucket,
               ResultFactContext, ResultRecord, ResultSummary, RoleSession,
               ScanItem, ScanRun, Scenario, ScenarioExists, SuperUserAuditEvent,
               TreasuryYearCacheEntry, UsageSetting, require_owner,
               settings_bundle_merge_plan)
from ..clock import now_utc_iso
from ..diagnostics import RETENTION_LIMIT, DiagnosticEvent
from ..metrics import retention_cutoff

# 每個 lambda 程序只需建表一次。`IF NOT EXISTS` 在 Postgres 並非完全
# race-free（同時冷啟動可能撞上 duplicate 錯誤），因此除了這個旗標，
# 下面也把重複建立視為良性。
_schema_ready: set[str] = set()

class _ScopeState:
    """一個 `request_scope()` 的可變狀態——`conn` 惰性填入（T02／#186）：
    scope 剛進入時是 `None`，第一次真正呼叫 `_connect()` 才開。`failed`
    記著這個 scope 內共用連線是否已經試過且失敗，避免同一個 scope 反覆
    對著暫時連不上的資料庫重試。"""

    __slots__ = ("dsn", "conn", "failed")

    def __init__(self, dsn: str) -> None:
        self.dsn = dsn
        self.conn = None
        self.failed = False


# PERF-01（#177）／T02（#186）：目前 request 的 scope 狀態——放在
# `contextvars.ContextVar`（模組層級）而不是 `PostgresStorage` 單例
# 物件的一般屬性上，避免併發 request 互相汙染彼此借到的連線（ASGI
# 併發處理多個 request 時，同一個 `PostgresStorage` 實例會被共用，
# 一般屬性沒有 per-request 隔離）。狀態物件存 `dsn` 一起是防禦性寫法：
# 理論上若同一個 process 裡有兩個不同 DSN 的 `PostgresStorage` 實例，
# 借到的連線也不會被錯誤的實例借走。
_request_scope_state: contextvars.ContextVar = contextvars.ContextVar(
    "postgres_request_scope_state", default=None)

# CLAUDE-DB-HYGIENE-002：`PostgresStorage.transaction()` 的狀態——
# `(dsn, conn)`。區塊內所有 Storage 呼叫都借用這條連線，因此整串操作是
# 同一個 Postgres transaction；方法內部原本的 `conn.transaction()` 在這裡
# 自動變成 savepoint。
_transaction_state: contextvars.ContextVar = contextvars.ContextVar(
    "postgres_transaction_state", default=None)


class _BorrowedConnection:
    """讓 `with self._connect() as conn:` 這個既有呼叫慣例完全不用改
    ——借用中的連線在 `__exit__` 不真的關閉，它的生命週期歸
    `PostgresStorage.request_scope()` 的 `finally` 管，不是每個個別
    method 呼叫自己的 `with` 區塊。"""

    def __init__(self, conn) -> None:
        self._conn = conn

    def __enter__(self):
        return self._conn

    def __exit__(self, *exc_info) -> bool:
        return False   # 不吞例外、不關閉連線

_SCHEMA = """
CREATE TABLE IF NOT EXISTS scenarios (
    id            TEXT PRIMARY KEY,
    symbol        TEXT NOT NULL,
    direction     TEXT NOT NULL,
    target_price  DOUBLE PRECISION NOT NULL,
    target_month  TEXT NOT NULL,
    notes         TEXT NOT NULL DEFAULT '',
    strategies    JSONB NOT NULL,
    created_at    TEXT NOT NULL,
    archived_at   TEXT,
    best_price    DOUBLE PRECISION,
    worst_price   DOUBLE PRECISION
);
CREATE TABLE IF NOT EXISTS results (
    scenario_id             TEXT NOT NULL,
    analyzed_at             TEXT NOT NULL,
    view                    JSONB NOT NULL,
    best_return             DOUBLE PRECISION,
    representative_candidate JSONB,
    spot                    DOUBLE PRECISION,
    -- T07（#224，Initial V2）：per-family 代表候選與最高報酬，見
    -- `_MIGRATIONS` 底下同名欄位的 ALTER 說明。
    per_family              JSONB,
    -- T10（#227，Initial V2）：最近一次分析當下算出的 family 可選／
    -- 不可選 verdict，見 `_MIGRATIONS` 底下同名欄位的 ALTER 說明。
    family_eligibility      JSONB,
    PRIMARY KEY (scenario_id, analyzed_at)
);
-- V3（#51）／MVP-v2（#77、#78）加的欄位。既有部署已經有 results 表，
-- `CREATE TABLE IF NOT EXISTS` 不會補欄位——沒有這兩行，正式環境會在
-- INSERT 時炸 UndefinedColumn。
ALTER TABLE results ADD COLUMN IF NOT EXISTS best_return DOUBLE PRECISION;
ALTER TABLE results ADD COLUMN IF NOT EXISTS representative_candidate JSONB;
ALTER TABLE results ADD COLUMN IF NOT EXISTS spot DOUBLE PRECISION;
CREATE TABLE IF NOT EXISTS snapshots (
    scenario_id   TEXT NOT NULL,
    analyzed_at   TEXT NOT NULL,
    snapshot      JSONB NOT NULL,
    PRIMARY KEY (scenario_id, analyzed_at)
);
CREATE TABLE IF NOT EXISTS events (
    seq           BIGSERIAL PRIMARY KEY,
    ts            TEXT NOT NULL,
    scenario_id   TEXT,
    event         TEXT NOT NULL,
    payload       JSONB NOT NULL
);
CREATE INDEX IF NOT EXISTS results_scenario_idx ON results (scenario_id, analyzed_at);
CREATE INDEX IF NOT EXISTS events_scenario_idx ON events (scenario_id, seq);
-- 利率曲線快取（#67）：單一一筆狀態，不是歷史序列——`id` 固定為 1，
-- `CHECK` 讓「只有一列」在資料庫層面成立，不只是應用層的約定。
CREATE TABLE IF NOT EXISTS rate_cache (
    id                INTEGER PRIMARY KEY DEFAULT 1,
    fetched_at        TEXT NOT NULL,
    curve             JSONB,
    note              TEXT NOT NULL,
    last_success_at   TEXT,
    market_day        TEXT,
    attempted_day     TEXT,
    CHECK (id = 1)
);
-- 配息資料快取（#123）：**per-symbol**（q 是標的的性質，不是全站單一
-- 值，跟 rate_cache 的單筆設計不同），否則欄位語意逐一對應 rate_cache。
CREATE TABLE IF NOT EXISTS dividend_cache (
    symbol            TEXT PRIMARY KEY,
    fetched_at        TEXT NOT NULL,
    history           JSONB,
    note              TEXT NOT NULL,
    last_success_at   TEXT,
    market_day        TEXT,
    attempted_day     TEXT
);
-- 分析師共識快取（OS-03／#392）：**全站共用、不含 owner**。每個 symbol
-- 每個美東交易日一筆 Snapshot（point-in-time 稽核紀錄，跨天累積）。
-- **這兩張表的形狀（主鍵 (symbol, as_of)／symbol）維持 V3 原樣、V3.1 不改**——這是 V3.1 能「純加法
-- 遷移」、回滾到 V3 程式時舊程式仍能讀寫的前提（V3 的 `ON CONFLICT (symbol, as_of)` 需要這個主鍵）。
-- V3.1 把它們當成「最新值的相容鏡像」寫（見 `save_consensus_snapshot`／`save_consensus_detail`），
-- 版本本身存在下面的 `consensus_versions`／`consensus_detail_versions`。
CREATE TABLE IF NOT EXISTS consensus_snapshots (
    symbol            TEXT NOT NULL,
    as_of             TEXT NOT NULL,
    source            TEXT NOT NULL,
    is_fixture        BOOLEAN NOT NULL,
    snapshot          JSONB NOT NULL,
    computed_at       TEXT NOT NULL,
    PRIMARY KEY (symbol, as_of)
);
-- 個股共識明細（LIVE-T2／#399）：**全站共用、不含 owner**。每個 symbol
-- 只留最新一筆（有效集合＋每月序列），跨天稽核由 consensus_snapshots 承擔。
CREATE TABLE IF NOT EXISTS consensus_details (
    symbol            TEXT PRIMARY KEY,
    as_of             TEXT NOT NULL,
    source            TEXT NOT NULL,
    detail            JSONB NOT NULL,
    computed_at       TEXT NOT NULL
);
-- V3.1-T14（#435）：共識**版本**——每一次計算是一個版本，以 snapshot_id 識別、不可覆寫（同一天多次
-- 刷新是多筆）。純新增的表：V3 程式不認得它們、也不需要它們。V3 回滾期間寫進 consensus_snapshots／
-- consensus_details 的資料，下次 V3.1 冷啟動時由 `_MIGRATIONS` 的回填補進來（冪等）。
CREATE TABLE IF NOT EXISTS consensus_versions (
    snapshot_id       TEXT PRIMARY KEY,
    symbol            TEXT NOT NULL,
    as_of             TEXT NOT NULL,
    source            TEXT NOT NULL,
    is_fixture        BOOLEAN NOT NULL,
    snapshot          JSONB NOT NULL,
    computed_at       TEXT NOT NULL
);
CREATE TABLE IF NOT EXISTS consensus_detail_versions (
    snapshot_id       TEXT PRIMARY KEY,
    symbol            TEXT NOT NULL,
    as_of             TEXT NOT NULL,
    source            TEXT NOT NULL,
    detail            JSONB NOT NULL,
    computed_at       TEXT NOT NULL
);
-- V3.1-T14（#435）：已發布的共識版本指標——排行榜只讀這一版；掃描發布與結果在同一個交易裡切換。
CREATE TABLE IF NOT EXISTS consensus_published (
    symbol            TEXT PRIMARY KEY,
    snapshot_id       TEXT NOT NULL,
    published_at      TEXT NOT NULL
);
-- V3.5（#463）：維護工作的執行紀錄（版本修剪每次——含 dry-run——各一列）。純新增、小表，保留 400 天。
CREATE TABLE IF NOT EXISTS maintenance_runs (
    run_id            TEXT PRIMARY KEY,
    job               TEXT NOT NULL,
    mode              TEXT NOT NULL,
    started_at        TEXT NOT NULL,
    finished_at       TEXT NOT NULL,
    report            JSONB NOT NULL
);
CREATE INDEX IF NOT EXISTS maintenance_runs_job_idx ON maintenance_runs (job, started_at);
-- 每個 symbol 最後一次向資料來源嘗試的狀態（同日最多抓一次＋cron 游標）。
CREATE TABLE IF NOT EXISTS consensus_refresh_state (
    symbol            TEXT PRIMARY KEY,
    source            TEXT NOT NULL,
    attempted_day     TEXT NOT NULL,
    attempted_at      TEXT NOT NULL,
    error             TEXT
);
-- Treasury 利率曲線列快取（PERF-03／#179）：per-year——歷史 reconstruction
-- 逐一觀測日查表，任何歷史日期的查詢結構上只可能被它所在年份的這筆
-- 紀錄滿足；欄位語意逐一對應 rate_cache／dividend_cache 同一套三態
-- 設計，差異只在「成功是否永久新鮮」由呼叫端依 year 是否早於今年判斷。
CREATE TABLE IF NOT EXISTS treasury_year_cache (
    year              INTEGER PRIMARY KEY,
    fetched_at        TEXT NOT NULL,
    rows              JSONB,
    note              TEXT NOT NULL,
    last_success_at   TEXT,
    market_day        TEXT,
    attempted_day     TEXT
);
-- SCALE-04（#255，Scaling Foundation Cboe 429 韌性）：上游限流的控制
-- 狀態，鍵是 **source**（provider-global，不分 symbol——見
-- docs/spec/scaling-foundation.md §8.4 2026-09-06 訂正）。
--
-- ⚠ RL-19（紅線）：這張表只存「上游現在讓不讓我打」的控制中繼資料，
-- **不得儲存任何 chain payload、市場報價、合約資料**。它與
-- ADR-0001／OD-05 evidence gate 卡住的 chain shared cache（存市場
-- 資料本身）是不同的東西，未來擴充這張表前務必重讀這條紅線。
CREATE TABLE IF NOT EXISTS chain_backoff (
    source                TEXT PRIMARY KEY,
    blocked_until         TEXT,
    retry_after_seconds   DOUBLE PRECISION,
    consecutive_failures  INTEGER NOT NULL,
    observed_at           TEXT NOT NULL,
    last_success_at       TEXT
);
-- 資料源設定／provider credential／測試結果：SCALE-13（#264）起改用
-- per-owner 的 `owner_settings`／`owner_credentials`／`owner_verifications`
-- （見 `_MIGRATIONS`）。原本的 3 張 singleton legacy 表
-- （`data_source_settings`／`provider_credentials`／`provider_verifications`）
-- 在 CLAUDE-DB-HYGIENE-002 退役：不再建立，既有部署由
-- `scripts/repair_production_data_lifecycle.py` 收進 owner-scoped 表後 DROP。
-- 歷史 IV 觀測（#129）：鍵是 **(symbol, 日期)**，沒有 scenario 欄位——
-- 同一 ticker 的所有 Scenario 共用同一份，資料模型上就不可能因 scenario
-- 不同而分家、重複燒 vendor 額度。
CREATE TABLE IF NOT EXISTS iv_observations (
    symbol        TEXT NOT NULL,
    observed_on   TEXT NOT NULL,
    surface       JSONB NOT NULL,
    fetched_at    TEXT NOT NULL,
    PRIMARY KEY (symbol, observed_on)
);
-- 每 symbol 每天只跑一個 backfill 批次（#130）：沒有這張表的話，同一天
-- 每開一個同 ticker 的 Scenario 就會再燒一批額度。
CREATE TABLE IF NOT EXISTS iv_backfill_runs (
    symbol        TEXT PRIMARY KEY,
    ran_on        TEXT NOT NULL,
    outcome       TEXT NOT NULL,
    note          TEXT
);
-- Exact-contract 歷史 IV 快取（HIVT-02／#153）：鍵是 OCC contract
-- symbol——exact contract identity 本身（spec #151 §2 絕對紅線）。跟
-- `iv_observations`（per-symbol、per-day、整條鏈）刻意不同的資料模型：
-- 單合約端點一次呼叫回整段區間，這裡整個合約的觀測史存成一筆 JSONB
-- 陣列，不是逐日一列。
CREATE TABLE IF NOT EXISTS contract_iv_history (
    contract_symbol   TEXT PRIMARY KEY,
    points            JSONB NOT NULL,
    fetched_through   TEXT,
    last_attempt_on   TEXT,
    last_status       TEXT NOT NULL,
    last_note         TEXT
);
-- Application diagnostics（DG-02／#145）：**不併進 `events` 表**——後者
-- 是 scenario-scoped、永不修剪的領域事實，這張是運維紀錄、會被修剪、
-- 且不必然掛在某個 scenario 底下。`seq` 沿用 `events` 同一個排序慣例
-- （時間戳字串同秒時仍有確定順序）。
CREATE TABLE IF NOT EXISTS diagnostics (
    seq             BIGSERIAL PRIMARY KEY,
    event_id        TEXT NOT NULL,
    correlation_id  TEXT NOT NULL,
    ts              TEXT NOT NULL,
    subsystem       TEXT NOT NULL,
    stage           TEXT NOT NULL,
    severity        TEXT NOT NULL,
    message         TEXT NOT NULL,
    context         JSONB NOT NULL
);
"""

# 遷移**必須與建表分開送**。psycopg 對「無參數、多語句」的 execute 走
# simple-query 協定，Postgres 會把整批包成一個 implicit transaction——
# 同時冷啟動撞上 DuplicateTable 時，整批（含這行 ALTER）會一起 rollback，
# 而下面仍會把 dsn 標成 ready，該 process 從此每次寫入都撞 UndefinedColumn。
_MIGRATIONS = """
ALTER TABLE results ADD COLUMN IF NOT EXISTS best_return DOUBLE PRECISION;
ALTER TABLE results ADD COLUMN IF NOT EXISTS representative_candidate JSONB;
ALTER TABLE results ADD COLUMN IF NOT EXISTS spot DOUBLE PRECISION;
ALTER TABLE scenarios ADD COLUMN IF NOT EXISTS best_price DOUBLE PRECISION;
ALTER TABLE scenarios ADD COLUMN IF NOT EXISTS worst_price DOUBLE PRECISION;
ALTER TABLE rate_cache ADD COLUMN IF NOT EXISTS last_success_at TEXT;
ALTER TABLE rate_cache ADD COLUMN IF NOT EXISTS market_day TEXT;
ALTER TABLE rate_cache ADD COLUMN IF NOT EXISTS attempted_day TEXT;
-- PC-03（#201，spec #198）：nullable——既有部署的舊列沒有這一欄，讀回
-- 時用跟 `emit()` 相同的規則（severity 為 warning／error 視為 true）
-- 補一份合理值，而不是硬性 NOT NULL 逼一次資料回填。
ALTER TABLE diagnostics ADD COLUMN IF NOT EXISTS user_facing BOOLEAN;
-- T07（#224，Initial V2）：既有部署的 results 表沒有這一欄——舊列
-- 讀回時是 NULL，`ResultRecord.per_family` 天然是 `None`，不影響任何
-- 既有行為（純加法欄位，非 NOT NULL，不需要資料回填）。
ALTER TABLE results ADD COLUMN IF NOT EXISTS per_family JSONB;
-- T10（#227，Initial V2）：既有部署的 results 表沒有這一欄——舊列
-- 讀回時是 NULL，`ResultRecord.family_eligibility` 天然是 `None`，
-- 不影響任何既有行為（純加法欄位）。
ALTER TABLE results ADD COLUMN IF NOT EXISTS family_eligibility JSONB;
-- SCALE-01（#252，Scaling Foundation Stage 1-0）：把寄生在 `view`
-- JSONB 內部的估值輸入與 provenance 複製成獨立、可窄查詢的欄位（見
-- `option_chaser.store.historical_fact_context()`）。既有部署的舊列
-- 讀回時全部是 NULL——backfill 腳本
-- （`scripts/repair_production_data_lifecycle.py`）負責補齊，讀取端在
-- backfill 完成前必須容忍 NULL。純加法，不影響 `view` 本身。
ALTER TABLE results ADD COLUMN IF NOT EXISTS resolved_params JSONB;
ALTER TABLE results ADD COLUMN IF NOT EXISTS requested_strategies JSONB;
ALTER TABLE results ADD COLUMN IF NOT EXISTS engine_version TEXT;
ALTER TABLE results ADD COLUMN IF NOT EXISTS view_schema_version INTEGER;
ALTER TABLE results ADD COLUMN IF NOT EXISTS history_replay_version INTEGER;
-- SCALE-01（`/code-review` Spec 軸回饋）：provenance 明文要求的
-- 「snapshot source」半邊——原本 5 個欄位只有 rate/q 那一半（藏在
-- resolved_params 裡），沒有快照本身的資料源，仍得解析 view 才查得
-- 到；「snapshot fetched_at」半邊不需要獨立欄位，`analyzed_at` 本身
-- 就是它。
ALTER TABLE results ADD COLUMN IF NOT EXISTS snapshot_source TEXT;
-- SCALE-06（#256，Scaling Foundation Ownership A-1 Expand）：5 張
-- row-scoped 表新增 nullable `owner_id`——只是資料 boundary 標記，
-- **不是** authentication／privacy（那是 out-of-scope 的 A-2）。既有
-- 部署的舊列讀回時是 NULL，`Storage.backfill_missing_owner_ids()`
-- 負責補齊；本票**不**在任何查詢路徑加過濾（那是 SCALE-11 的範圍）。
-- 3 張 singleton／provider-key 表（`provider_credentials`／
-- `data_source_settings`／`provider_verifications`）與 system-wide
-- 共用表（rate/treasury/dividend/IV caches、`chain_backoff`）刻意
-- 不在這裡——前者留給 SCALE-13 做結構遷移，後者本來就不該有 owner。
ALTER TABLE scenarios ADD COLUMN IF NOT EXISTS owner_id TEXT;
ALTER TABLE results ADD COLUMN IF NOT EXISTS owner_id TEXT;
ALTER TABLE snapshots ADD COLUMN IF NOT EXISTS owner_id TEXT;
ALTER TABLE events ADD COLUMN IF NOT EXISTS owner_id TEXT;
ALTER TABLE diagnostics ADD COLUMN IF NOT EXISTS owner_id TEXT;
-- S0 最小可觀測性（SCALE-08／#258）：獨立、極小、system-wide 的 bounded
-- operational metrics store——刻意不是 `diagnostics` 的擴充（後者
-- owner-scoped 且只留最新 200 筆事件，語意與 retention 都跟這裡的
-- 「不分 owner、天級聚合、bounded by RETENTION_DAYS」衝突，見
-- `api_app/metrics.py` 檔頭）。只存 metric 名稱／day bucket／
-- `source`／`symbol` 兩個允許維度／數值聚合——不存 scenario_id、
-- owner、任何報價／合約／chain payload（AC-7 紅線）。
CREATE TABLE IF NOT EXISTS operational_metrics (
    metric      TEXT NOT NULL,
    bucket      TEXT NOT NULL,
    source      TEXT NOT NULL DEFAULT '',
    symbol      TEXT NOT NULL DEFAULT '',
    count       BIGINT NOT NULL DEFAULT 0,
    total       DOUBLE PRECISION NOT NULL DEFAULT 0,
    max_value   DOUBLE PRECISION,
    PRIMARY KEY (metric, bucket, source, symbol)
);
-- SW-12（#342）：`narrow_history`（SCALE-09／#261 引入的 Spread 淨
-- 成本走勢熱快取）隨該功能整個退休——不再 `CREATE TABLE IF NOT
-- EXISTS`／`ALTER TABLE`，程式碼也不再讀寫這張表。Production 上的
-- 實體表已由 Owner 在 dependency audit 後正式 DROP（LEGACY-CLEANUP-003），
-- 不存在任何仍帶著這張表的部署需要相容。
-- SCALE-13（#264，Scaling Foundation Ownership A-1 Contract）：3 張
-- singleton／provider-key 表（`data_source_settings`／
-- `provider_credentials`／`provider_verifications`）不能用「加欄位再
-- WHERE owner」直接硬改——它們既有的主鍵（`id=1` 或 `provider`）本身
-- 就是「全站只有一份」的形狀，加一欄 owner_id 不會讓它變成
-- per-owner，只會讓同一列被不同 owner 互相覆寫。改用 additive-first：
-- 建立 3 張全新、從第一天就是正確 per-owner 形狀的表；owner_id 是
-- PK 的一部分，因此天生 NOT NULL，不需要另外的收斂步驟。舊表當時凍結
-- 保留（Rollback Point）；CLAUDE-DB-HYGIENE-002 起退役（見 `_SCHEMA`
-- 對應說明），read-through 相容分支一併移除。
CREATE TABLE IF NOT EXISTS owner_settings (
    owner_id      TEXT PRIMARY KEY,
    settings      JSONB NOT NULL,
    updated_at    TEXT NOT NULL
);
CREATE TABLE IF NOT EXISTS owner_credentials (
    owner_id      TEXT NOT NULL,
    provider      TEXT NOT NULL,
    token         TEXT NOT NULL,
    updated_at    TEXT NOT NULL,
    PRIMARY KEY (owner_id, provider)
);
CREATE TABLE IF NOT EXISTS owner_verifications (
    owner_id      TEXT NOT NULL,
    provider      TEXT NOT NULL,
    ok            BOOLEAN NOT NULL,
    reason        TEXT,
    checked_at    TEXT NOT NULL,
    PRIMARY KEY (owner_id, provider)
);
-- SCALE-16（#267，Scaling Foundation Stage 1-5）：分離 historical fact
-- ledger 與 current full-view materialization。`results` 表本身
-- （PK 含 analyzed_at，append-only）繼續扮演 fact ledger，但這個方法
-- 起新寫入的列不再背負完整 `view` payload——`view NOT NULL` 因此鬆綁
-- 成 nullable；**既有（本票之前寫入）的列完全不受影響，它們的 `view`
-- 原封不動**（這一行只鬆綁約束，不改動任何既有資料，AC-3）。
ALTER TABLE results ALTER COLUMN view DROP NOT NULL;
-- current full-view materialization：每個 scenario_id 恆定一列，
-- 覆寫更新，供 latest_result()／latest_summaries() 等 hot read path
-- 使用。欄位逐一對應 `results` 表（同一個 `ResultRecord` 形狀），
-- 差異只在 PK——這裡是 `scenario_id` 單獨，不含 `analyzed_at`。
-- `view NOT NULL`：這張表存在的唯一理由就是持有完整 view，不該有
-- 一列連這個都沒有。
CREATE TABLE IF NOT EXISTS current_results (
    scenario_id             TEXT PRIMARY KEY,
    analyzed_at             TEXT NOT NULL,
    view                    JSONB NOT NULL,
    best_return             DOUBLE PRECISION,
    representative_candidate JSONB,
    spot                    DOUBLE PRECISION,
    per_family              JSONB,
    family_eligibility      JSONB,
    resolved_params         JSONB,
    requested_strategies    JSONB,
    engine_version          TEXT,
    view_schema_version     INTEGER,
    history_replay_version  INTEGER,
    snapshot_source         TEXT,
    owner_id                TEXT
);
CREATE INDEX IF NOT EXISTS current_results_owner_idx ON current_results (owner_id);
-- PB-01（#292，Anonymous Public Beta，expand，零行為變更）：owner
-- registry——lifecycle 中繼資料的來源，獨立於既有 6 張表上單純當
-- 資料 boundary 用的 `owner_id` TEXT 欄位。`protected` 是純布林
-- 旗標，**不是** `owner_kind`（spec #291 §18 明文禁止用建立方式
-- 決定身份型態）。
CREATE TABLE IF NOT EXISTS owners (
    owner_id          TEXT PRIMARY KEY,
    created_at        TEXT NOT NULL,
    last_activity_at  TEXT,
    protected         BOOLEAN NOT NULL DEFAULT FALSE
);
-- Browser Identity：cookie 帶的不透明 token → owner_id 映射。
-- **token 與 owner_id 是兩個不同的值**（`tests/
-- test_scale06_ownership_expand.py` 既有斷言 owner_id 永不出現在
-- 任何 HTTP 回應 body，cookie 本身就是回應的一部分）。
CREATE TABLE IF NOT EXISTS browser_identities (
    token          TEXT PRIMARY KEY,
    owner_id       TEXT NOT NULL,
    issued_at      TEXT NOT NULL,
    last_seen_at   TEXT NOT NULL
);
CREATE INDEX IF NOT EXISTS browser_identities_owner_idx ON browser_identities (owner_id);
-- OPTION-CHASER-IDENTITY-FIX-002：owner cookie 改成簽一次、固定期限。
-- nullable：既有列（舊版滑動窗 cookie）讀回 NULL，下一次帶著它的請求
-- 升級一次，不需要資料回填。
ALTER TABLE browser_identities ADD COLUMN IF NOT EXISTS cookie_issued_at TEXT;
-- PB-07（#304，Anonymous Public Beta）：Controlled Beta 合成壓測
-- harness 的清理標記——PB-01 當時刻意未預先加這個欄位（避免數週內
-- 沒有消費端的欄位躺在 production），本票才是它真正的消費端。純
-- 加法、`DEFAULT FALSE` 讓既有列讀回時天然是「不是 synthetic」，
-- 不需要資料回填。
ALTER TABLE owners ADD COLUMN IF NOT EXISTS is_synthetic BOOLEAN NOT NULL DEFAULT FALSE;
-- OPTION-CHASER-UNIFIED-IDENTITY-001：權限掛在 user 記錄上，取代獨立的
-- role session／role cookie。既有列讀回 'normal'，不需要資料回填。
ALTER TABLE owners ADD COLUMN IF NOT EXISTS role TEXT NOT NULL DEFAULT 'normal';
-- PB-10（#301，Anonymous Public Beta）：Super User 高風險操作 audit
-- trail——刻意獨立於 `diagnostics`（owner-scoped、trim-on-write 只留
-- 全域最新 200 筆）與 `events`（scenario-scoped 領域事實）。這張表
-- **不設保留上限**、**不在 `_OWNER_SCOPED_TABLES` 清單裡**——
-- `delete_owner()` 刪除一個 owner 時不會連帶清掉它被刪除這件事本身
-- 的紀錄（見 `SuperUserAuditEvent` docstring）。
CREATE TABLE IF NOT EXISTS superuser_audit_log (
    seq              BIGSERIAL PRIMARY KEY,
    event_id         TEXT NOT NULL,
    ts               TEXT NOT NULL,
    actor            TEXT NOT NULL,
    action           TEXT NOT NULL,
    target_owner_id  TEXT,
    detail           JSONB NOT NULL
);
-- AUTH-01（#308，三層角色模型 spec #307）：role-session——cookie 帶的
-- 不透明 token → 角色（"superuser" | "superadmin"）映射。刻意獨立於
-- `owners`／`browser_identities`（軸一／軸二正交，spec #307 §「授權
-- 判斷點」明文要求）。2026-09-17 修正：不含任何密碼雜湊／指紋／
-- 版本欄位——password rotation 明確不在本輪 scope（見 spec #307
-- Further Notes 第 7 條），因此本表只有四欄。
CREATE TABLE IF NOT EXISTS role_sessions (
    token       TEXT PRIMARY KEY,
    role        TEXT NOT NULL,
    issued_at   TEXT NOT NULL,
    revoked_at  TEXT
);
-- SECURITY-FIX-02：短時間窗的濫用計數（per-owner vendor quota、source
-- burst、new-owner tier、登入嘗試）。`key` 是 owner_id 或
-- `abuse_control.source_key()` 算出的 HMAC——**從不存 IP**。沒有
-- owner_id 欄位、不在 `_OWNER_SCOPED_TABLES`：每一列在視窗結束一小時
-- 後就會被 `purge_rate_limits()` 清掉，最長也只活一天多；per-owner
-- quota 的列（scope = `OWNER_RATE_LIMIT_SCOPE`、key = owner_id）另外在
-- `delete_owner()` 同一個交易裡直接刪。
CREATE TABLE IF NOT EXISTS rate_limits (
    scope           TEXT NOT NULL,
    key             TEXT NOT NULL,
    window_seconds  INTEGER NOT NULL,
    window_start    BIGINT NOT NULL,
    count           INTEGER NOT NULL DEFAULT 0,
    PRIMARY KEY (scope, key, window_seconds, window_start)
);
-- CLAUDE-BETA-LAUNCH-FINAL-001：Normal User 的意見回饋——稱呼＋內容兩個
-- 純文字欄位。`owner_id` nullable：還沒綁定 owner 的新訪客送回饋時為
-- NULL（送回饋本身不建立 owner）。`seq` 只用來排序（最新在最上）。
CREATE TABLE IF NOT EXISTS feedback (
    seq           BIGSERIAL PRIMARY KEY,
    feedback_id   TEXT NOT NULL,
    display_name  TEXT NOT NULL,
    content       TEXT NOT NULL,
    created_at    TEXT NOT NULL,
    owner_id      TEXT
);
-- OPTION-CHASER-CROSS-DEVICE-ACCOUNT-001：權限改掛在每一顆裝置憑證上
-- （SU 登入的裝置、SA 登入的裝置各自判斷，互不污染）。NULL＝normal。
-- 既有特權 owner 的憑證回填一次 owner 層級的權限（只碰 role 還是 NULL、
-- owner 不是 normal 的列；之後特權帳號的憑證只會由登入建立、一定帶 role，
-- 重跑是 no-op）。
ALTER TABLE browser_identities ADD COLUMN IF NOT EXISTS role TEXT;
UPDATE browser_identities bi SET role = o.role FROM owners o
 WHERE bi.owner_id = o.owner_id AND bi.role IS NULL AND o.role <> 'normal';
-- 主帳號的持久對應：任何裝置輸入正確的 SU／SA 密碼都登入這個 owner。
-- 單列表（id 恆為 1）；欄位刻意不叫 `owner_id`——它不是 owner-scoped
-- 資料，是指向 owner 的系統設定。
CREATE TABLE IF NOT EXISTS main_account (
    id              INTEGER PRIMARY KEY DEFAULT 1 CHECK (id = 1),
    main_owner_id   TEXT NOT NULL,
    established_at  TEXT NOT NULL
);
-- V3.1-T5（#422）：每次手動動作與補齊各一列的執行紀錄（沒有人操作時沒有列）。
-- 全站共用、不含 owner 或使用者資料；保留 180 天。`cpu_seconds` 是程式測得的
-- process_time，不是 Vercel 計費用量。`budget_day` 與每日上游上限同一個日界線，
-- 是每日 CPU 帳的分組鍵；`reserved_cpu` 讓並行請求在預算只剩一個單位時只放行一個。
CREATE TABLE IF NOT EXISTS job_runs (
    run_id             TEXT PRIMARY KEY,
    job                TEXT NOT NULL,
    trigger_kind       TEXT NOT NULL,
    scan_run_id        TEXT,
    scope              TEXT,
    budget_day         TEXT NOT NULL,
    started_at         TEXT NOT NULL,
    finished_at        TEXT,
    attempted          INTEGER NOT NULL DEFAULT 0,
    succeeded          INTEGER NOT NULL DEFAULT 0,
    failed             INTEGER NOT NULL DEFAULT 0,
    skipped            INTEGER NOT NULL DEFAULT 0,
    remaining          INTEGER NOT NULL DEFAULT 0,
    outcome            TEXT,
    stopped_reason     TEXT,
    upstream_requests  INTEGER NOT NULL DEFAULT 0,
    upstream_detail    JSONB,
    elapsed_seconds    DOUBLE PRECISION,
    cpu_seconds        DOUBLE PRECISION,
    reserved_cpu       DOUBLE PRECISION NOT NULL DEFAULT 0,
    cpu_over_budget    DOUBLE PRECISION NOT NULL DEFAULT 0,
    detail             JSONB
);
CREATE INDEX IF NOT EXISTS job_runs_budget_day_idx ON job_runs (budget_day);
CREATE INDEX IF NOT EXISTS job_runs_started_idx ON job_runs (started_at);
-- 同一秒啟動的兩列靠單調序號排序（不靠隨機的 run_id）。新增表，無資料遷移。
ALTER TABLE job_runs ADD COLUMN IF NOT EXISTS seq BIGSERIAL;
-- V3.1-T8（#425）：手動全量掃描的進度紀錄（只新增兩張小表，是進度紀錄、不是工作佇列）。
-- 全站同時至多一個未完成（running／interrupted）的掃描由部分唯一索引保證；每完成一檔就
-- 寫一列 scan_items（被平台中止時最多損失正在處理的那一檔）；暫存結果在 record，掃描走完
-- 才一次發布。保留 180 天。新增表，無資料遷移。
CREATE TABLE IF NOT EXISTS scan_runs (
    scan_id          TEXT PRIMARY KEY,
    scope            TEXT NOT NULL,
    owner_id         TEXT,
    owner_role       TEXT NOT NULL,
    started_at       TEXT NOT NULL,
    updated_at       TEXT NOT NULL,
    step             TEXT NOT NULL,
    status           TEXT NOT NULL,
    interrupt_reason TEXT,
    resume_at        TEXT,
    analyst_since    TEXT NOT NULL,
    budget_day       TEXT NOT NULL,
    metrics          JSONB,
    frozen_scope     JSONB,
    published_at     TEXT,
    finished_at      TEXT,
    frozen_consensus JSONB
);
CREATE UNIQUE INDEX IF NOT EXISTS scan_runs_one_open_idx
    ON scan_runs ((1)) WHERE status IN ('running', 'interrupted');
CREATE INDEX IF NOT EXISTS scan_runs_started_idx ON scan_runs (started_at);
CREATE TABLE IF NOT EXISTS scan_items (
    scan_id       TEXT NOT NULL,
    symbol        TEXT NOT NULL,
    step          TEXT NOT NULL DEFAULT 'options',
    position      INTEGER NOT NULL DEFAULT 0,
    status        TEXT NOT NULL,
    origin        TEXT NOT NULL,
    result_state  TEXT,
    attempts      INTEGER NOT NULL DEFAULT 0,
    next_try_at   TEXT,
    record        JSONB,
    cpu_seconds   DOUBLE PRECISION,
    error         TEXT,
    updated_at    TEXT,
    PRIMARY KEY (scan_id, symbol, step)
);
-- V3.1-T15（#436）：分析師原始事件（保存機制預設關閉：ANALYST_EVENT_ARCHIVE）。純加性新表；
-- 沒有外鍵、沒有 owner（全站共用的市場事實）；回復＝關閉旗標，表保留不刪。
CREATE TABLE IF NOT EXISTS analyst_events (
    symbol                 TEXT NOT NULL,
    firm_norm              TEXT NOT NULL,
    event_date             TEXT NOT NULL,
    content_hash           TEXT NOT NULL,
    firm_raw               TEXT NOT NULL,
    firm_key               TEXT NOT NULL,
    alias_version          TEXT NOT NULL,
    action                 TEXT,
    target_price           TEXT,
    prior_target           TEXT,
    split_adjusted_through TEXT,
    source                 TEXT NOT NULL,
    first_seen_at          TEXT NOT NULL,
    last_seen_at           TEXT NOT NULL,
    superseded_at          TEXT,
    revision_of            TEXT,
    PRIMARY KEY (symbol, firm_norm, event_date, content_hash)
);
-- V3.1-T1（#421）：全站層級設定（例如 `enabled_strategy_families`）。單鍵
-- 單值 JSONB，不屬於任何 owner；沒有資料列時由程式給預設值，所以升級不需
-- 要資料遷移。
CREATE TABLE IF NOT EXISTS system_settings (
    key         TEXT PRIMARY KEY,
    value       JSONB NOT NULL,
    updated_at  TEXT NOT NULL
);
-- 裝置登入主帳號時併入的匿名資料裡，跟主帳號衝突（主帳號已經有同一項
-- 設定／同一家 provider 的憑證）而沒被採用的那一列：完整留存，不遺失。
-- 主帳號被刪時一併清掉（`delete_owner()`）。
CREATE TABLE IF NOT EXISTS owner_merge_archive (
    seq              BIGSERIAL PRIMARY KEY,
    merged_at        TEXT NOT NULL,
    source_owner_id  TEXT NOT NULL,
    target_owner_id  TEXT NOT NULL,
    table_name       TEXT NOT NULL,
    row_data         JSONB NOT NULL
);
-- IRI-04：身分墓碑——我們自己作廢過的憑證（只存 sha256、原因、時間；見
-- `storage/__init__.py` 的 `IDENTITY_TOMBSTONE_REASONS`）。讓「形狀合法但
-- 查無此 token」分得出「以前有過身分」與「前端剛產生、還沒綁定」。保留
-- 400 天（cookie 最長壽命）後由 retention 清掉。
CREATE TABLE IF NOT EXISTS identity_tombstones (
    token_hash   TEXT PRIMARY KEY,
    reason       TEXT NOT NULL,
    deleted_at   TEXT NOT NULL
);
-- LIVE-T3（#398）：分析師資料更新的重試狀態（只新增欄位；舊列＝第 1 次、
-- 沒有冷卻、不知道最後成功時間）。
ALTER TABLE consensus_refresh_state ADD COLUMN IF NOT EXISTS attempts INTEGER NOT NULL DEFAULT 1;
ALTER TABLE consensus_refresh_state ADD COLUMN IF NOT EXISTS next_retry_at TEXT;
ALTER TABLE consensus_refresh_state ADD COLUMN IF NOT EXISTS last_success_at TEXT;
-- V3-03（#412）：選擇權背景分析，全站共用、每檔一筆（不分 owner，所以
-- 不在 `_OWNER_SCOPED_TABLES`）。最後一次嘗試與最後一份完成的結果分開存，
-- 失敗時舊結果原樣保留。
CREATE TABLE IF NOT EXISTS opportunity_analysis (
    symbol           TEXT PRIMARY KEY,
    status           TEXT NOT NULL,
    attempted_day    TEXT NOT NULL,
    attempted_at     TEXT NOT NULL,
    attempts         INTEGER NOT NULL DEFAULT 1,
    next_retry_at    TEXT,
    error            TEXT,
    computed_at      TEXT,
    trading_day      TEXT,
    target_price     DOUBLE PRECISION,
    target_month     TEXT,
    consensus_as_of  TEXT,
    chain_source     TEXT,
    chain_as_of      TEXT,
    elapsed_seconds  DOUBLE PRECISION,
    cpu_seconds      DOUBLE PRECISION,
    result           JSONB
);
-- 「處理中」標記：同一 symbol 同一時間只有一次上游呼叫；`expires_at`（epoch
-- 秒）逾時後別人可以重新取得，函式中途被砍也不會永久卡住。全站共用、不含 owner。
CREATE TABLE IF NOT EXISTS consensus_refresh_leases (
    symbol       TEXT PRIMARY KEY,
    holder       TEXT NOT NULL,
    expires_at   DOUBLE PRECISION NOT NULL
);
-- V3.1-T14（#435）：共識版本表的索引，以及把 V3 留下的（或 V3 回滾期間又寫進去的）共識列補進版本表。
-- **只加不改、冪等**：沒有任何 ALTER／DROP 作用在 V3 的表上，V3 程式（回滾）照舊能讀寫。
-- 回填的 id 是 `legacy:<symbol>:<as_of>:<computed_at>`（同一次計算的快照與明細 id 相同）。
-- DB-03（#471）：**只補比版本表裡該檔最新版本（as_of, computed_at）更新的鏡像列**——第一次從 V3 遷移（版本表沒有這檔）
-- 全補；回滾到 V3 期間 V3 只寫鏡像，新的列（含同一天被 V3 覆寫、computed_at 較新的那列）回來時補進去；但**版本表已經有
-- 同一時間點或更新的版本**，就不補——否則 #463 修剪刪掉的舊版本，會在下一次冷啟動被鏡像裡還留著的舊列「復活」。
CREATE INDEX IF NOT EXISTS consensus_versions_symbol_idx
    ON consensus_versions (symbol, as_of, computed_at);
CREATE INDEX IF NOT EXISTS consensus_detail_versions_symbol_idx
    ON consensus_detail_versions (symbol, as_of, computed_at);
INSERT INTO consensus_versions
    (snapshot_id, symbol, as_of, source, is_fixture, snapshot, computed_at)
SELECT 'legacy:' || s.symbol || ':' || s.as_of || ':' || s.computed_at,
       s.symbol, s.as_of, s.source, s.is_fixture, s.snapshot, s.computed_at
FROM consensus_snapshots s
WHERE NOT EXISTS (SELECT 1 FROM consensus_versions v
                  WHERE v.symbol = s.symbol
                    AND (v.as_of, v.computed_at) >= (s.as_of, s.computed_at))
ON CONFLICT (snapshot_id) DO NOTHING;
INSERT INTO consensus_detail_versions
    (snapshot_id, symbol, as_of, source, detail, computed_at)
SELECT 'legacy:' || d.symbol || ':' || d.as_of || ':' || d.computed_at,
       d.symbol, d.as_of, d.source, d.detail, d.computed_at
FROM consensus_details d
WHERE NOT EXISTS (SELECT 1 FROM consensus_detail_versions v
                  WHERE v.symbol = d.symbol
                    AND (v.as_of, v.computed_at) >= (d.as_of, d.computed_at))
ON CONFLICT (snapshot_id) DO NOTHING;
CREATE TABLE IF NOT EXISTS consensus_published (
    symbol            TEXT PRIMARY KEY,
    snapshot_id       TEXT NOT NULL,
    published_at      TEXT NOT NULL
);
ALTER TABLE opportunity_analysis ADD COLUMN IF NOT EXISTS consensus_snapshot_id TEXT;
-- V3.1-T12（#433）：劇本的機會原始推薦（唯讀、永久；`update_scenario` 不寫它）。
ALTER TABLE scenarios ADD COLUMN IF NOT EXISTS origin JSONB;
-- V3.1 收尾：掃描凍結時整個範圍的共識版本對照（只給本版程式用；新表 scan_runs 的新欄位）。
ALTER TABLE scan_runs ADD COLUMN IF NOT EXISTS frozen_consensus JSONB;
-- V3.2（#443）：逐檔發布的掃描狀態。純加法；只有 V3.2 程式讀寫。V3.2 的未完成掃描用獨立的狀態值
-- running_v2／interrupted_v2 與自己的部分唯一索引，V3.1 的 open_scan_run()（只看 running／interrupted）
-- 看不到它，回滾後 V3.1 不會誤續跑一個它不認得形狀的掃描。
ALTER TABLE scan_runs ADD COLUMN IF NOT EXISTS v32 JSONB;
ALTER TABLE scan_items ADD COLUMN IF NOT EXISTS entry JSONB;
CREATE UNIQUE INDEX IF NOT EXISTS scan_runs_one_open_v2_idx
    ON scan_runs ((1)) WHERE status IN ('running_v2', 'interrupted_v2');
"""

# IRI-06：所有「一次鎖多張 owner 相關表」的操作（Beta Reset、absorb）共用
# **這一份**順序，各自取子序列——兩份各寫一次、順序不一致，就是並發 absorb
# 與 reset 死鎖的來源（2026-10-26 稽核實際發現兩份不一致）。
_OWNER_LOCK_ORDER = (
    "owners", "browser_identities", "identity_tombstones", "owner_settings",
    "owner_credentials", "owner_verifications", "owner_merge_archive",
    "scenarios", "results", "current_results", "snapshots", "events",
    "diagnostics", "feedback", "rate_limits", "operational_metrics")


def _lock_order(tables: Iterable[str]) -> tuple[str, ...]:
    """`tables` 依 `_OWNER_LOCK_ORDER` 排序；不在清單裡的表是程式錯誤。"""
    missing = set(tables) - set(_OWNER_LOCK_ORDER)
    if missing:
        raise ValueError(f"不在 canonical 鎖序裡的表：{sorted(missing)}")
    wanted = set(tables)
    return tuple(t for t in _OWNER_LOCK_ORDER if t in wanted)


# 冷啟動競爭下的良性錯誤：別人已經建好／加好了。
_BENIGN = (psycopg.errors.DuplicateTable, psycopg.errors.DuplicateObject,
           psycopg.errors.DuplicateColumn, psycopg.errors.UniqueViolation)

_RESULT_COLS = ("scenario_id, analyzed_at, view, best_return, "
                "representative_candidate, spot, per_family, "
                "family_eligibility, resolved_params, requested_strategies, "
                "engine_version, view_schema_version, history_replay_version, "
                "snapshot_source, owner_id")

# SCALE-01（#252）：`result_fact_context()` 的窄查詢欄位——刻意不含
# `view`／`best_return`／`representative_candidate` 等，這是它與
# `_RESULT_COLS` 唯一的差異來源。
_RESULT_FACT_COLS = ("resolved_params, requested_strategies, "
                     "engine_version, view_schema_version, "
                     "history_replay_version, snapshot_source")

# `_row_to_result()` 用來對 `requested_strategies` 做 list→tuple 轉換
# 的欄位位置——算一次存起來，不必每讀一列就重新 `.split(", ").index(...)`
# 一次（`result_history()` 對長歷史的劇本會呼叫這條路徑很多次）。
_REQUESTED_STRATEGIES_IDX = _RESULT_COLS.split(", ").index(
    "requested_strategies")

_SCENARIO_COLS = ("id, symbol, direction, target_price, target_month, "
                  "notes, strategies, created_at, archived_at, "
                  "best_price, worst_price, owner_id, origin")

# PERF-02（#178）：`append_diagnostic()`／`append_diagnostics()` 共用
# 同一份欄位清單與 trim-on-write 查詢——單筆／批次寫入本來就該是同一套
# SQL 的兩種呼叫方式，不是各自維護一份容易漂移的複本。trim 只留全域
# 最新 RETENTION_LIMIT 筆：子查詢在不到上限時回空，`seq <= NULL`
# 恆假，DELETE 是安全的 no-op。
_DIAGNOSTICS_INSERT_COLS = ("(event_id, correlation_id, ts, subsystem, "
                           "stage, severity, user_facing, message, context, "
                           "owner_id)")
_DIAGNOSTICS_TRIM_SQL = (
    "DELETE FROM diagnostics WHERE seq <= ("
    "SELECT seq FROM diagnostics ORDER BY seq DESC OFFSET %s LIMIT 1)")


def _usage_to_dict(u: UsageSetting) -> dict:
    return {"mode": u.mode, "provider": u.provider}


def _usage_from_dict(d: dict | None) -> UsageSetting:
    """讀回時對缺漏寬容：舊的那一筆設定可能還沒有新加的資料用途，
    當成「預設」而不是炸掉——預設是安全的那一邊（不啟用自訂資料源）。"""
    if not d:
        return UsageSetting(mode="default", provider=None)
    return UsageSetting(mode=d.get("mode", "default"), provider=d.get("provider"))


def _settings_blob(settings: DataSourceSettings) -> dict:
    blob = {"market_data": _usage_to_dict(settings.market_data),
            "historical_iv": _usage_to_dict(settings.historical_iv)}
    # OS-02（#391）：選填鍵——沒存過就不寫這個鍵，舊資料的 JSON 形狀不變。
    if settings.opportunity_search is not None:
        blob["opportunity_search"] = settings.opportunity_search
    # V3-02（#411）：同一種選填鍵。
    if settings.opportunity_watch is not None:
        blob["opportunity_watch"] = settings.opportunity_watch
    return blob


def _settings_from_row(row, owner_id: str | None) -> DataSourceSettings:
    blob = row[0]
    return DataSourceSettings(
        market_data=_usage_from_dict(blob.get("market_data")),
        historical_iv=_usage_from_dict(blob.get("historical_iv")),
        updated_at=row[1], owner_id=owner_id,
        opportunity_search=blob.get("opportunity_search"),
        opportunity_watch=blob.get("opportunity_watch"))


def _row_to_scenario(row) -> Scenario:
    return Scenario(id=row[0], symbol=row[1], direction=row[2],
                    target_price=row[3], target_month=row[4], notes=row[5],
                    strategies=tuple(row[6]), created_at=row[7],
                    archived_at=row[8],
                    best_price=row[9], worst_price=row[10],
                    owner_id=row[11], origin=row[12] if len(row) > 12 else None)


class PostgresStorage:
    def __init__(self, dsn: str) -> None:
        """T02（#186）：建構本身不再連線／不再確保 schema——那個代價
        現在掛在第一次真正呼叫 `_connect()` 上（見下），才能跟該次
        request 自己要用的共用連線一起分攤，而不是在 middleware 為了
        判斷「這個 adapter 有沒有 `request_scope`」而呼叫 `_db()` 時，
        於 scope 都還沒進入前就先付掉。"""
        self._dsn = dsn

    @property
    def kind(self) -> str:
        return "postgres"

    def _raw_connect(self):
        """實際借用／開連線的邏輯，不含 schema 就緒檢查——供 `_connect()`
        （已確保 schema 就緒後）與 `_ensure_schema()` 自己（就緒檢查
        本身要用連線）共用，避免兩者互相呼叫造成無窮遞迴。"""
        txn = _transaction_state.get()
        if txn is not None and txn[0] == self._dsn:
            return _BorrowedConnection(txn[1])
        state = _request_scope_state.get()
        if state is None or state.dsn != self._dsn or state.failed:
            return psycopg.connect(self._dsn, autocommit=True)
        if state.conn is None:
            try:
                state.conn = psycopg.connect(self._dsn, autocommit=True)
            except Exception:  # noqa: BLE001 — 這次共用開不成，這次呼叫退回逐次開連線
                state.failed = True
                return psycopg.connect(self._dsn, autocommit=True)
        return _BorrowedConnection(state.conn)

    def _connect(self):
        """T02（#186）：連線改成**惰性**——scope 內第一次真正呼叫
        `_connect()` 時才開、開好後存回 scope 狀態物件供同一 scope
        內其餘呼叫重用；完全不碰 storage 的 request 因此零連線。

        沒有進到 `request_scope()`（測試直接呼叫 adapter method）或
        scope 內先前已經開失敗過（`state.failed`）時，退回今天
        「開一條、`with` 結束就關」的既有行為。

        第一次呼叫時順便確保 schema 就緒（`_ensure_schema()` 內部走
        `_raw_connect()`，不會回頭呼叫這裡造成遞迴）——這樣冷啟動後
        第一個真正碰 storage 的 request，schema 的兩次連線也能跟這次
        request 本身要用的共用連線一起分攤，而不是額外多付兩條。
        """
        if self._dsn not in _schema_ready:
            self._ensure_schema()
        return self._raw_connect()

    @contextmanager
    def request_scope(self):
        """PERF-01（#177）／T02（#186）修形：一次 HTTP request 期間，
        這個實例的全部 `Storage` method 呼叫共用同一條連線——由
        `main.py` 的 middleware 在每個 request 最外層呼叫。

        **惰性**：進入時只註冊一個空的 scope 狀態，不主動開連線；第一次
        真正呼叫到 `_connect()` 時才開（見上）。完全不碰 storage 的
        request（例如健康檢查）因此零連線握手，這是 T02 相對 PERF-01
        （進入就無條件開一條）的主要修正。

        scope 結束時（無論成功或例外）都在 `finally` 關閉「如果有開過」
        的那條連線並清空 ContextVar。開連線本身失敗時不讓那次呼叫跟著
        炸掉——退回逐次開連線的既有行為，且該次失敗後這個 scope 剩餘的
        呼叫不再嘗試共用（`state.failed`），避免對著暫時連不上的資料庫
        重複重試。

        `autocommit=True` 連著這條共用連線走，共用之後每個敘述依然
        各自 autocommit——沒有因為共用連線而引入橫跨多個敘述的隱含
        交易。
        """
        state = _ScopeState(self._dsn)
        token = _request_scope_state.set(state)
        try:
            yield
        finally:
            _request_scope_state.reset(token)
            if state.conn is not None:
                try:
                    state.conn.close()
                except Exception:  # noqa: BLE001 — 關閉失敗不影響這次 request 已經跑完的結果
                    pass

    @contextmanager
    def transaction(self):
        """CLAUDE-DB-HYGIENE-002：區塊內全部 Storage 呼叫共用一條連線、
        包在同一個 Postgres transaction 裡；任何例外 → 整批 rollback。
        巢狀呼叫併入最外層。schema 就緒檢查在開交易之前先做——冷啟動
        的 `CREATE TABLE IF NOT EXISTS` 撞上良性 duplicate 錯誤時會讓
        交易進入 aborted 狀態，不能放在交易裡面跑。"""
        if _transaction_state.get() is not None:
            yield
            return
        self._ensure_schema()
        conn = psycopg.connect(self._dsn, autocommit=True)
        token = _transaction_state.set((self._dsn, conn))
        try:
            with conn.transaction():
                yield
        finally:
            _transaction_state.reset(token)
            conn.close()

    def _ensure_schema(self) -> None:
        """`CREATE TABLE IF NOT EXISTS` 冪等——單人專案不值得為此扛一整套
        migration 工具鏈；schema 有實質變動時再引入。

        每個程序只跑一次（省下每次冷啟動的一趟 DDL 往返）；多個冷啟動
        同時建表時 Postgres 可能拋 duplicate-object，那代表別人已經建好
        了，視為良性。

        建表與遷移**各送一次**：同批送的話，建表撞上冷啟動競爭會讓遷移
        跟著 rollback（見 `_MIGRATIONS` 的說明）。ready 只在兩批都不是
        致命錯誤時才標記——標了卻沒真的建好，後面每次寫入都會炸。

        T02（#186）：走 `_raw_connect()` 而非 `_connect()`——`_connect()`
        本身在就緒檢查沒過時會回頭呼叫這裡，兩者互相呼叫會無窮遞迴；
        `_raw_connect()` 不含就緒檢查，且一樣享有 scope 內的惰性連線
        共用（如果已經在 scope 內、且這是第一次真正用到連線，這兩次
        `_raw_connect()` 呼叫會開同一條、供這次 request 剩餘操作繼續
        重用）。"""
        if self._dsn in _schema_ready:
            return
        for stmt in (_SCHEMA, _MIGRATIONS):
            try:
                with self._raw_connect() as conn:
                    conn.execute(stmt)
            except _BENIGN:
                pass
        _schema_ready.add(self._dsn)

    # ---------- 劇本 ----------

    def create_scenario(self, sc: Scenario) -> None:
        with self._connect() as conn:
            try:
                conn.execute(
                    f"INSERT INTO scenarios ({_SCENARIO_COLS}) "
                    "VALUES (%s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s)",
                    (sc.id, sc.symbol, sc.direction, sc.target_price,
                     sc.target_month, sc.notes, Jsonb(list(sc.strategies)),
                     sc.created_at, sc.archived_at,
                     sc.best_price, sc.worst_price, sc.owner_id,
                     Jsonb(sc.origin) if sc.origin is not None else None))
            except psycopg.errors.UniqueViolation as e:
                raise ScenarioExists(sc.id) from e

    def get_scenario(self, scenario_id: str, *, owner: str) -> Scenario | None:
        owner = require_owner(owner)
        with self._connect() as conn:
            row = conn.execute(
                f"SELECT {_SCENARIO_COLS} FROM scenarios "
                "WHERE id = %s AND owner_id = %s",
                (scenario_id, owner)).fetchone()
        return _row_to_scenario(row) if row else None

    def list_scenarios(self, *, owner: str | None,
                       include_archived: bool = False) -> list[Scenario]:
        clauses: list[str] = []
        params: list = []
        if not include_archived:
            clauses.append("archived_at IS NULL")
        if owner is not None:
            clauses.append("owner_id = %s")
            params.append(owner)
        sql = f"SELECT {_SCENARIO_COLS} FROM scenarios"
        if clauses:
            sql += " WHERE " + " AND ".join(clauses)
        sql += " ORDER BY created_at, id"
        with self._connect() as conn:
            rows = conn.execute(sql, params).fetchall()
        return [_row_to_scenario(r) for r in rows]

    def update_scenario(self, sc: Scenario, *, owner: str) -> bool:
        owner = require_owner(owner)
        with self._connect() as conn:
            cur = conn.execute(
                "UPDATE scenarios SET symbol = %s, direction = %s, "
                "target_price = %s, target_month = %s, notes = %s, "
                "strategies = %s, best_price = %s, worst_price = %s "
                "WHERE id = %s AND owner_id = %s",
                (sc.symbol, sc.direction, sc.target_price, sc.target_month,
                 sc.notes, Jsonb(list(sc.strategies)), sc.best_price,
                 sc.worst_price, sc.id, owner))
            return cur.rowcount == 1   # 連線關閉前讀

    def clear_results(self, scenario_id: str, *, owner: str) -> None:
        owner = require_owner(owner)
        with self._connect() as conn:
            owned = conn.execute(
                "SELECT 1 FROM scenarios WHERE id = %s AND owner_id = %s",
                (scenario_id, owner)).fetchone()
            if owned is None:
                return
            conn.execute("DELETE FROM results WHERE scenario_id = %s",
                        (scenario_id,))
            conn.execute("DELETE FROM current_results WHERE scenario_id = %s",
                        (scenario_id,))
            conn.execute("DELETE FROM snapshots WHERE scenario_id = %s",
                        (scenario_id,))

    def archive_scenario(self, scenario_id: str, *, owner: str, ts: str) -> bool:
        owner = require_owner(owner)
        with self._connect() as conn:
            cur = conn.execute(
                "UPDATE scenarios SET archived_at = %s "
                "WHERE id = %s AND owner_id = %s AND archived_at IS NULL",
                (ts, scenario_id, owner))
            return cur.rowcount == 1   # 連線關閉前讀

    def restore_scenario(self, scenario_id: str, *, owner: str, ts: str) -> bool:
        owner = require_owner(owner)
        with self._connect() as conn:
            cur = conn.execute(
                "UPDATE scenarios SET archived_at = NULL "
                "WHERE id = %s AND owner_id = %s AND archived_at IS NOT NULL",
                (scenario_id, owner))
            return cur.rowcount == 1   # 連線關閉前讀

    def delete_scenario(self, scenario_id: str, *, owner: str) -> bool:
        # 安全閘門在 DELETE FROM scenarios 那一行的 WHERE 子句本身檢查
        # （id 存在＋屬於這個 owner＋已封存）：rowcount==1 才代表真的
        # 刪了，這時才進一步 cascade 清 results／snapshots／events——
        # 避免對一個其實沒被刪除的劇本（未封存、不存在、或屬於別的
        # owner）誤刪其他表的資料。三張表各自一次 DELETE（不依賴 FK
        # `ON DELETE CASCADE`，沿用專案既有「不用 FK 約束，應用層自己
        # 保證一致性」的設計慣例）。
        owner = require_owner(owner)
        with self._connect() as conn:
            cur = conn.execute(
                "DELETE FROM scenarios WHERE id = %s AND owner_id = %s "
                "AND archived_at IS NOT NULL",
                (scenario_id, owner))
            if cur.rowcount != 1:
                return False
            conn.execute("DELETE FROM results WHERE scenario_id = %s",
                        (scenario_id,))
            conn.execute("DELETE FROM current_results WHERE scenario_id = %s",
                        (scenario_id,))
            conn.execute("DELETE FROM snapshots WHERE scenario_id = %s",
                        (scenario_id,))
            conn.execute("DELETE FROM events WHERE scenario_id = %s",
                        (scenario_id,))
            return True

    # ---------- 結果 ----------

    def save_result(self, rec: ResultRecord) -> None:
        with self._connect() as conn:
            conn.execute(
                "INSERT INTO results (scenario_id, analyzed_at, view, "
                "best_return, representative_candidate, spot, per_family, "
                "family_eligibility, resolved_params, requested_strategies, "
                "engine_version, view_schema_version, history_replay_version, "
                "snapshot_source, owner_id) "
                "VALUES (%s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s) "
                "ON CONFLICT (scenario_id, analyzed_at) DO UPDATE "
                "SET view = EXCLUDED.view, best_return = EXCLUDED.best_return, "
                "representative_candidate = EXCLUDED.representative_candidate, "
                "spot = EXCLUDED.spot, per_family = EXCLUDED.per_family, "
                "family_eligibility = EXCLUDED.family_eligibility, "
                "resolved_params = EXCLUDED.resolved_params, "
                "requested_strategies = EXCLUDED.requested_strategies, "
                "engine_version = EXCLUDED.engine_version, "
                "view_schema_version = EXCLUDED.view_schema_version, "
                "history_replay_version = EXCLUDED.history_replay_version, "
                "snapshot_source = EXCLUDED.snapshot_source, "
                "owner_id = EXCLUDED.owner_id",
                (rec.scenario_id, rec.analyzed_at,
                 Jsonb(rec.view) if rec.view is not None else None,
                 rec.best_return,
                 Jsonb(rec.representative_candidate)
                 if rec.representative_candidate is not None else None,
                 rec.spot,
                 Jsonb(rec.per_family) if rec.per_family is not None else None,
                 Jsonb(rec.family_eligibility)
                 if rec.family_eligibility is not None else None,
                 Jsonb(rec.resolved_params)
                 if rec.resolved_params is not None else None,
                 Jsonb(list(rec.requested_strategies))
                 if rec.requested_strategies is not None else None,
                 rec.engine_version, rec.view_schema_version,
                 rec.history_replay_version, rec.snapshot_source,
                 rec.owner_id))

    def save_current_result(self, rec: ResultRecord) -> None:
        # SCALE-16（#267）：`current_results` 的 PK 是 `scenario_id`
        # 單獨（不含 `analyzed_at`）——`ON CONFLICT (scenario_id)`，跟
        # `save_result()` 的 `ON CONFLICT (scenario_id, analyzed_at)`
        # 刻意不同，這正是「ledger 每次新增一列、current 恆定一列」
        # 兩種語意在 SQL 層面的體現。`rec.view` 這裡不做 `None` 防禦
        # ——這張表的 `view` 是 `NOT NULL`，呼叫端傳 `None` 進來就該讓
        # Postgres 直接拒絕，而不是悄悄吞掉一筆本該報錯的呼叫。
        with self._connect() as conn:
            conn.execute(
                "INSERT INTO current_results (scenario_id, analyzed_at, view, "
                "best_return, representative_candidate, spot, per_family, "
                "family_eligibility, resolved_params, requested_strategies, "
                "engine_version, view_schema_version, history_replay_version, "
                "snapshot_source, owner_id) "
                "VALUES (%s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s) "
                "ON CONFLICT (scenario_id) DO UPDATE "
                "SET analyzed_at = EXCLUDED.analyzed_at, view = EXCLUDED.view, "
                "best_return = EXCLUDED.best_return, "
                "representative_candidate = EXCLUDED.representative_candidate, "
                "spot = EXCLUDED.spot, per_family = EXCLUDED.per_family, "
                "family_eligibility = EXCLUDED.family_eligibility, "
                "resolved_params = EXCLUDED.resolved_params, "
                "requested_strategies = EXCLUDED.requested_strategies, "
                "engine_version = EXCLUDED.engine_version, "
                "view_schema_version = EXCLUDED.view_schema_version, "
                "history_replay_version = EXCLUDED.history_replay_version, "
                "snapshot_source = EXCLUDED.snapshot_source, "
                "owner_id = EXCLUDED.owner_id",
                (rec.scenario_id, rec.analyzed_at, Jsonb(rec.view),
                 rec.best_return,
                 Jsonb(rec.representative_candidate)
                 if rec.representative_candidate is not None else None,
                 rec.spot,
                 Jsonb(rec.per_family) if rec.per_family is not None else None,
                 Jsonb(rec.family_eligibility)
                 if rec.family_eligibility is not None else None,
                 Jsonb(rec.resolved_params)
                 if rec.resolved_params is not None else None,
                 Jsonb(list(rec.requested_strategies))
                 if rec.requested_strategies is not None else None,
                 rec.engine_version, rec.view_schema_version,
                 rec.history_replay_version, rec.snapshot_source,
                 rec.owner_id))

    @staticmethod
    def _row_to_result(row) -> ResultRecord:
        """SCALE-01（#252）：`requested_strategies` 從 JSONB 讀回是
        `list`——`ResultRecord(*row)` 直接 splat 不會做任何型別轉換，
        這裡補上 list→tuple（比照既有 `_row_to_scenario()` 對
        `strategies` 的處理），`None`（尚未 backfill 的舊列）原樣穿透。
        其餘欄位（dict／str／int／`None`）JSONB／純量本來就對應正確
        的 Python 型別，不需轉換。"""
        row = list(row)
        if row[_REQUESTED_STRATEGIES_IDX] is not None:
            row[_REQUESTED_STRATEGIES_IDX] = tuple(row[_REQUESTED_STRATEGIES_IDX])
        return ResultRecord(*row)

    def latest_result(self, scenario_id: str, *, owner: str) -> ResultRecord | None:
        # SCALE-16（#267）：改讀 `current_results`——恆定一列，不需要
        # `ORDER BY ... LIMIT 1` 掃描歷史（該表本身沒有歷史可掃）。
        owner = require_owner(owner)
        with self._connect() as conn:
            row = conn.execute(
                f"SELECT {_RESULT_COLS} FROM current_results "
                "WHERE scenario_id = %s AND owner_id = %s",
                (scenario_id, owner)).fetchone()
        return self._row_to_result(row) if row else None

    def latest_summaries(self, *, owner: str) -> dict[str, ResultSummary]:
        """SCALE-16（#267）：改讀 `current_results`——每個劇本恆定一列，
        不再需要 `DISTINCT ON` 從 historical ledger 裡挑出最新一筆
        （該表本身就是最新一筆）；**不選 view 欄位**，清單頁因此不會把
        每份十萬字元的 view 從資料庫搬過來，這條既有理由不變。
        `representative_candidate` 是小型 JSONB（幾個履約價與策略代號），
        跟 `best_return` 同樣可以安全地隨這條清單查詢一起選（MVP-v2／
        #77、#78）——這正是它獨立落盤成一個欄位、而不是每次從 view
        現算的理由。"""
        owner = require_owner(owner)
        with self._connect() as conn:
            rows = conn.execute(
                "SELECT scenario_id, analyzed_at, "
                "best_return, representative_candidate, spot, per_family, "
                "family_eligibility, resolved_params, requested_strategies "
                "FROM current_results WHERE owner_id = %s", (owner,)).fetchall()
        return {r[0]: ResultSummary(analyzed_at=r[1], best_return=r[2],
                                    representative_candidate=r[3], spot=r[4],
                                    per_family=r[5], family_eligibility=r[6],
                                    resolved_params=r[7],
                                    requested_strategies=(tuple(r[8])
                                                          if r[8] is not None else None))
                for r in rows}

    def result_history(self, scenario_id: str, *,
                       owner: str | None) -> list[ResultRecord]:
        sql = f"SELECT {_RESULT_COLS} FROM results WHERE scenario_id = %s"
        params: list = [scenario_id]
        if owner is not None:
            sql += " AND owner_id = %s"
            params.append(owner)
        sql += " ORDER BY analyzed_at"
        with self._connect() as conn:
            rows = conn.execute(sql, params).fetchall()
        return [self._row_to_result(r) for r in rows]

    def result_timestamps(self, scenario_id: str, *, owner: str) -> list[str]:
        # SCALE-02（#253）：兩段皆窄查詢——`snapshots` 用它自己的主鍵，
        # `results` 這半只選 `analyzed_at`，完全不觸碰 `view` JSONB
        # 欄位。UNION（非 UNION ALL）本身就會去重與排序前的集合運算，
        # 外層 ORDER BY 只負責排序，不需要另外 DISTINCT。SCALE-11：
        # 兩段各自的 `WHERE` 子句上各加一條 `owner_id = %s`——當年
        # docstring 的承諾兌現，兩張表各自用自己的 owner_id 欄位過濾，
        # 不需要 JOIN 到 scenarios。
        owner = require_owner(owner)
        with self._connect() as conn:
            rows = conn.execute(
                "SELECT analyzed_at FROM ("
                "  SELECT analyzed_at FROM snapshots "
                "  WHERE scenario_id = %s AND owner_id = %s"
                "  UNION"
                "  SELECT analyzed_at FROM results "
                "  WHERE scenario_id = %s AND owner_id = %s"
                ") AS ts ORDER BY analyzed_at",
                (scenario_id, owner, scenario_id, owner)).fetchall()
        return [r[0] for r in rows]

    def result_fact_context(self, scenario_id: str,
                            analyzed_at: str) -> ResultFactContext | None:
        with self._connect() as conn:
            row = conn.execute(
                f"SELECT {_RESULT_FACT_COLS} FROM results "
                "WHERE scenario_id = %s AND analyzed_at = %s",
                (scenario_id, analyzed_at)).fetchone()
        if row is None:
            return None
        (resolved_params, requested_strategies, engine_version,
         view_schema_version, history_replay_version, snapshot_source) = row
        return ResultFactContext(
            scenario_id=scenario_id, analyzed_at=analyzed_at,
            resolved_params=resolved_params,
            requested_strategies=(tuple(requested_strategies)
                                  if requested_strategies is not None else None),
            engine_version=engine_version,
            view_schema_version=view_schema_version,
            history_replay_version=history_replay_version,
            snapshot_source=snapshot_source)

    def save_snapshot(self, scenario_id: str, analyzed_at: str,
                      snapshot: dict, *, owner_id: str | None = None) -> None:
        with self._connect() as conn:
            conn.execute(
                "INSERT INTO snapshots (scenario_id, analyzed_at, snapshot, "
                "owner_id) VALUES (%s, %s, %s, %s) "
                "ON CONFLICT (scenario_id, analyzed_at) DO UPDATE "
                "SET snapshot = EXCLUDED.snapshot, "
                "owner_id = EXCLUDED.owner_id",
                (scenario_id, analyzed_at, Jsonb(snapshot), owner_id))

    def get_snapshot(self, scenario_id: str, analyzed_at: str, *,
                     owner: str) -> dict | None:
        owner = require_owner(owner)
        with self._connect() as conn:
            row = conn.execute(
                "SELECT snapshot FROM snapshots "
                "WHERE scenario_id = %s AND analyzed_at = %s AND owner_id = %s",
                (scenario_id, analyzed_at, owner)).fetchone()
        return row[0] if row else None

    def get_snapshot_owner(self, scenario_id: str,
                           analyzed_at: str) -> str | None:
        """SCALE-06（#256）：窄讀取，只選 `owner_id`——不撈 `snapshot`
        JSONB（數百 KB 等級）。"""
        with self._connect() as conn:
            row = conn.execute(
                "SELECT owner_id FROM snapshots "
                "WHERE scenario_id = %s AND analyzed_at = %s",
                (scenario_id, analyzed_at)).fetchone()
        return row[0] if row else None

    # ---------- 事件 ----------

    def append_event(self, *, ts: str, scenario_id: str | None,
                     event: str, payload: dict,
                     owner_id: str | None = None) -> None:
        with self._connect() as conn:
            conn.execute(
                "INSERT INTO events (ts, scenario_id, event, payload, "
                "owner_id) VALUES (%s, %s, %s, %s, %s)",
                (ts, scenario_id, event, Jsonb(payload), owner_id))

    def list_events(self, *, scenario_id: str | None = None,
                    owner: str) -> list[dict]:
        owner = require_owner(owner)
        sql = "SELECT ts, scenario_id, event, payload, owner_id FROM events " \
             "WHERE owner_id = %s"
        params: list = [owner]
        if scenario_id is not None:
            sql += " AND scenario_id = %s"
            params.append(scenario_id)
        sql += " ORDER BY seq"
        with self._connect() as conn:
            rows = conn.execute(sql, params).fetchall()
        return [{"ts": r[0], "scenario_id": r[1], "event": r[2],
                 "payload": r[3], "owner_id": r[4]} for r in rows]

    # ---------- 利率曲線快取 ----------

    def get_rate_cache(self) -> RateCacheEntry | None:
        with self._connect() as conn:
            row = conn.execute(
                "SELECT fetched_at, curve, note, last_success_at, market_day, "
                "attempted_day FROM rate_cache WHERE id = 1").fetchone()
        return (RateCacheEntry(fetched_at=row[0], curve=row[1], note=row[2],
                               last_success_at=row[3], market_day=row[4],
                               attempted_day=row[5])
                if row else None)

    def save_rate_cache(self, entry: RateCacheEntry) -> None:
        with self._connect() as conn:
            conn.execute(
                "INSERT INTO rate_cache "
                "(id, fetched_at, curve, note, last_success_at, market_day, "
                "attempted_day) "
                "VALUES (1, %s, %s, %s, %s, %s, %s) "
                "ON CONFLICT (id) DO UPDATE "
                "SET fetched_at = EXCLUDED.fetched_at, curve = EXCLUDED.curve, "
                "note = EXCLUDED.note, last_success_at = EXCLUDED.last_success_at, "
                "market_day = EXCLUDED.market_day, "
                "attempted_day = EXCLUDED.attempted_day",
                (entry.fetched_at, Jsonb(entry.curve) if entry.curve is not None else None,
                 entry.note, entry.last_success_at, entry.market_day,
                 entry.attempted_day))

    # ---------- 配息資料快取（#123，per-symbol） ----------

    def get_dividend_cache(self, symbol: str) -> DividendCacheEntry | None:
        with self._connect() as conn:
            row = conn.execute(
                "SELECT symbol, fetched_at, history, note, last_success_at, "
                "market_day, attempted_day FROM dividend_cache "
                "WHERE symbol = %s", (symbol,)).fetchone()
        return (DividendCacheEntry(symbol=row[0], fetched_at=row[1], history=row[2],
                                   note=row[3], last_success_at=row[4],
                                   market_day=row[5], attempted_day=row[6])
                if row else None)

    def save_dividend_cache(self, entry: DividendCacheEntry) -> None:
        with self._connect() as conn:
            conn.execute(
                "INSERT INTO dividend_cache "
                "(symbol, fetched_at, history, note, last_success_at, market_day, "
                "attempted_day) "
                "VALUES (%s, %s, %s, %s, %s, %s, %s) "
                "ON CONFLICT (symbol) DO UPDATE "
                "SET fetched_at = EXCLUDED.fetched_at, history = EXCLUDED.history, "
                "note = EXCLUDED.note, last_success_at = EXCLUDED.last_success_at, "
                "market_day = EXCLUDED.market_day, "
                "attempted_day = EXCLUDED.attempted_day",
                (entry.symbol, entry.fetched_at,
                 Jsonb(entry.history) if entry.history is not None else None,
                 entry.note, entry.last_success_at, entry.market_day,
                 entry.attempted_day))

    # ---------- 分析師共識快取（OS-03／#392） ----------

    # V3.1-T14（#435）：版本化——寫進 `consensus_versions`，INSERT 不覆寫（同一個 snapshot_id 重送是
    # no-op）；「最新」依 (as_of, computed_at, snapshot_id)。同一個交易裡再把「最新值」寫進 V3 形狀的
    # `consensus_snapshots`／`consensus_details`（相容鏡像：只有 computed_at 不比現有舊才覆寫）——V3.1
    # 自己不讀它們，留著是為了回滾到 V3 程式時舊程式看到的是最新資料、而且舊程式的寫入不會失敗。
    _SNAP_COLS = "symbol, as_of, source, is_fixture, snapshot, computed_at, snapshot_id"
    _DETAIL_COLS = "symbol, as_of, source, detail, computed_at, snapshot_id"

    def save_consensus_snapshot(self, record: ConsensusSnapshotRecord) -> None:
        sid = record.snapshot_id or uuid.uuid4().hex
        args = (record.symbol, record.as_of, record.source, record.is_fixture,
                Jsonb(record.snapshot), record.computed_at)
        with self._connect() as conn:
            with conn.transaction():
                conn.execute(
                    f"INSERT INTO consensus_versions ({self._SNAP_COLS}) "
                    "VALUES (%s, %s, %s, %s, %s, %s, %s) ON CONFLICT (snapshot_id) DO NOTHING",
                    (*args, sid))
                conn.execute(
                    "INSERT INTO consensus_snapshots "
                    "(symbol, as_of, source, is_fixture, snapshot, computed_at) "
                    "VALUES (%s, %s, %s, %s, %s, %s) ON CONFLICT (symbol, as_of) DO UPDATE "
                    "SET source = EXCLUDED.source, is_fixture = EXCLUDED.is_fixture, "
                    "snapshot = EXCLUDED.snapshot, computed_at = EXCLUDED.computed_at "
                    "WHERE consensus_snapshots.computed_at <= EXCLUDED.computed_at", args)

    @staticmethod
    def _snap(r) -> ConsensusSnapshotRecord:
        return ConsensusSnapshotRecord(symbol=r[0], as_of=r[1], source=r[2], is_fixture=r[3],
                                       snapshot=r[4], computed_at=r[5], snapshot_id=r[6])

    def latest_consensus_snapshots(self, symbols: Sequence[str], *,
                                   source: str) -> dict[str, ConsensusSnapshotRecord]:
        symbols = list(symbols)
        if not symbols:
            return {}
        with self._connect() as conn:
            rows = conn.execute(
                f"SELECT DISTINCT ON (symbol) {self._SNAP_COLS} FROM consensus_versions "
                "WHERE symbol = ANY(%s) AND source = %s "
                "ORDER BY symbol, as_of DESC, computed_at DESC, snapshot_id DESC",
                (symbols, source)).fetchall()
        return {r[0]: self._snap(r) for r in rows}

    def latest_consensus_versions(self, symbols: Sequence[str], *,
                                  source: str) -> dict[str, ConsensusVersionRef]:
        """DB-01（#469）：與 `latest_consensus_snapshots` 同一個排序與來源過濾，只選識別欄位——不碰 TOAST 裡的快照 JSON。"""
        symbols = list(symbols)
        if not symbols:
            return {}
        with self._connect() as conn:
            rows = conn.execute(
                "SELECT DISTINCT ON (symbol) symbol, snapshot_id, as_of, computed_at FROM consensus_versions "
                "WHERE symbol = ANY(%s) AND source = %s "
                "ORDER BY symbol, as_of DESC, computed_at DESC, snapshot_id DESC",
                (symbols, source)).fetchall()
        return {r[0]: ConsensusVersionRef(symbol=r[0], snapshot_id=r[1], as_of=r[2], computed_at=r[3])
                for r in rows}

    def consensus_snapshots_by_id(self, snapshot_ids: Sequence[str]
                                  ) -> dict[str, ConsensusSnapshotRecord]:
        ids = list(dict.fromkeys(snapshot_ids))
        if not ids:
            return {}
        with self._connect() as conn:
            rows = conn.execute(
                f"SELECT {self._SNAP_COLS} FROM consensus_versions WHERE snapshot_id = ANY(%s)",
                (ids,)).fetchall()
        return {r[6]: self._snap(r) for r in rows}

    def save_consensus_detail(self, record: ConsensusDetailRecord) -> None:
        sid = record.snapshot_id or uuid.uuid4().hex
        args = (record.symbol, record.as_of, record.source, Jsonb(record.detail),
                record.computed_at)
        with self._connect() as conn:
            with conn.transaction():
                conn.execute(
                    f"INSERT INTO consensus_detail_versions ({self._DETAIL_COLS}) "
                    "VALUES (%s, %s, %s, %s, %s, %s) ON CONFLICT (snapshot_id) DO NOTHING",
                    (*args, sid))
                conn.execute(
                    "INSERT INTO consensus_details "
                    "(symbol, as_of, source, detail, computed_at) "
                    "VALUES (%s, %s, %s, %s, %s) ON CONFLICT (symbol) DO UPDATE "
                    "SET as_of = EXCLUDED.as_of, source = EXCLUDED.source, "
                    "detail = EXCLUDED.detail, computed_at = EXCLUDED.computed_at "
                    "WHERE (consensus_details.as_of, consensus_details.computed_at) "
                    "<= (EXCLUDED.as_of, EXCLUDED.computed_at)", args)

    @staticmethod
    def _detail(row) -> ConsensusDetailRecord:
        return ConsensusDetailRecord(symbol=row[0], as_of=row[1], source=row[2],
                                     detail=row[3], computed_at=row[4], snapshot_id=row[5])

    def get_consensus_detail(self, symbol: str) -> ConsensusDetailRecord | None:
        with self._connect() as conn:
            row = conn.execute(
                f"SELECT {self._DETAIL_COLS} FROM consensus_detail_versions WHERE symbol = %s "
                "ORDER BY as_of DESC, computed_at DESC, snapshot_id DESC LIMIT 1",
                (symbol,)).fetchone()
        return None if row is None else self._detail(row)

    def get_consensus_detail_by_id(self, snapshot_id: str) -> ConsensusDetailRecord | None:
        with self._connect() as conn:
            row = conn.execute(
                f"SELECT {self._DETAIL_COLS} FROM consensus_detail_versions WHERE snapshot_id = %s",
                (snapshot_id,)).fetchone()
        return None if row is None else self._detail(row)

    def consensus_details_by_ids(self, snapshot_ids: Sequence[str]
                                 ) -> dict[str, ConsensusDetailRecord]:
        ids = list(dict.fromkeys(snapshot_ids))
        if not ids:
            return {}
        with self._connect() as conn:
            rows = conn.execute(
                f"SELECT {self._DETAIL_COLS} FROM consensus_detail_versions "
                "WHERE snapshot_id = ANY(%s)", (ids,)).fetchall()
        return {r[5]: self._detail(r) for r in rows}

    def scenario_origin_snapshot_ids(self) -> set[str]:
        with self._connect() as conn:
            rows = conn.execute(
                "SELECT DISTINCT origin->>'consensus_snapshot_id' FROM scenarios "
                "WHERE origin IS NOT NULL AND origin->>'consensus_snapshot_id' IS NOT NULL"
            ).fetchall()
        return {r[0] for r in rows}

    def published_consensus(self, symbols: Sequence[str] | None) -> dict[str, str]:
        with self._connect() as conn:
            if symbols is None:
                rows = conn.execute("SELECT symbol, snapshot_id FROM consensus_published").fetchall()
            else:
                symbols = list(symbols)
                if not symbols:
                    return {}
                rows = conn.execute(
                    "SELECT symbol, snapshot_id FROM consensus_published WHERE symbol = ANY(%s)",
                    (symbols,)).fetchall()
        return {r[0]: r[1] for r in rows}

    def publish_consensus(self, pointers: Mapping[str, str], *, published_at: str,
                          only_missing: bool = False) -> None:
        if not pointers:
            return
        conflict = ("DO NOTHING" if only_missing else
                    "DO UPDATE SET snapshot_id = EXCLUDED.snapshot_id, "
                    "published_at = EXCLUDED.published_at")
        with self._connect() as conn:
            with conn.cursor() as cur:
                cur.executemany(
                    "INSERT INTO consensus_published (symbol, snapshot_id, published_at) "
                    f"VALUES (%s, %s, %s) ON CONFLICT (symbol) {conflict}",
                    [(symbol, sid, published_at) for symbol, sid in pointers.items()])

    def publish_consensus_forward(self, pointers, *, published_at):
        """V3.2：只往較新的版本移動（見 Storage 協定）。每個 symbol 先鎖住它的指標列（`FOR UPDATE`；
        還沒有列就以 `ON CONFLICT` 序列化），再比版本時間，所以兩個並行的發布者不會把指標拉回舊版本。"""
        moved: dict[str, str] = {}
        if not pointers:
            return moved
        ids = list(dict.fromkeys(pointers.values()))
        versions = self.consensus_snapshots_by_id(ids)
        with self._connect() as conn:
            for symbol, sid in pointers.items():
                new = versions.get(sid)
                if new is None:
                    continue                                   # 版本不存在：不發布空指標
                row = conn.execute(
                    "SELECT snapshot_id FROM consensus_published WHERE symbol = %s FOR UPDATE",
                    (symbol,)).fetchone()
                if row is not None and row[0] == sid:
                    continue
                if row is not None:
                    cur = self.consensus_snapshots_by_id([row[0]]).get(row[0])
                    if cur is not None and (cur.as_of, cur.computed_at) >= (new.as_of, new.computed_at):
                        continue                               # 目前的指標不比新版本舊：不倒退、不橫移
                conn.execute(
                    "INSERT INTO consensus_published (symbol, snapshot_id, published_at) "
                    "VALUES (%s, %s, %s) ON CONFLICT (symbol) DO UPDATE SET "
                    "snapshot_id = EXCLUDED.snapshot_id, published_at = EXCLUDED.published_at",
                    (symbol, sid, published_at))
                moved[symbol] = sid
        return moved

    def opportunity_analyses_for_update(self, symbols: Sequence[str]
                                        ) -> dict[str, OpportunityAnalysisRecord]:
        symbols = list(symbols)
        if not symbols:
            return {}
        with self._connect() as conn:
            rows = conn.execute(
                f"SELECT {self._ANALYSIS_COLUMNS} FROM opportunity_analysis "
                "WHERE symbol = ANY(%s) ORDER BY symbol FOR UPDATE", (symbols,)).fetchall()
        return {r[0]: OpportunityAnalysisRecord(*r) for r in rows}

    def list_consensus_versions(self):
        from . import ConsensusVersionInfo
        with self._connect() as conn:
            rows = conn.execute(
                "SELECT COALESCE(s.snapshot_id, d.snapshot_id), COALESCE(s.symbol, d.symbol), "
                "COALESCE(s.as_of, d.as_of), COALESCE(s.source, d.source), "
                "COALESCE(s.computed_at, d.computed_at), "
                "COALESCE(pg_column_size(s.snapshot), 0), COALESCE(pg_column_size(d.detail), 0), "
                "s.snapshot_id IS NOT NULL, d.snapshot_id IS NOT NULL "
                "FROM consensus_versions s FULL OUTER JOIN consensus_detail_versions d "
                "ON d.snapshot_id = s.snapshot_id").fetchall()
        return [ConsensusVersionInfo(*r) for r in rows]

    def delete_consensus_versions(self, snapshot_ids):
        ids = sorted(set(snapshot_ids))
        if not ids:
            return {"snapshots": 0, "details": 0}
        with self._connect() as conn:
            details = conn.execute("DELETE FROM consensus_detail_versions WHERE snapshot_id = ANY(%s)",
                                   (ids,)).rowcount
            snaps = conn.execute("DELETE FROM consensus_versions WHERE snapshot_id = ANY(%s)",
                                 (ids,)).rowcount
        return {"snapshots": snaps, "details": details}

    # DB-03（#471）：V3 相容鏡像 `consensus_snapshots` 的修剪。V3 程式（回滾用）只讀「每檔、每個來源 as_of 最大的那一列」，
    # 其餘歷史列沒有任何讀者；V3.1 起它們只在冷啟動的回填裡被比對。可刪的列必須**同時**滿足：
    #   (a) 同一檔、同一來源有 as_of 更大的鏡像列（它不是 V3 會讀的那一列）；
    #   (b) 版本表已經有該檔在同一時間點或更新的版本（＝回填本來就不會再補它，刪掉不會遺失任何尚未進版本表的 V3 資料）。
    _MIRROR_TRIMMABLE = (
        "FROM consensus_snapshots s "
        "WHERE EXISTS (SELECT 1 FROM consensus_snapshots t "
        "              WHERE t.symbol = s.symbol AND t.source = s.source AND t.as_of > s.as_of) "
        "  AND EXISTS (SELECT 1 FROM consensus_versions v "
        "              WHERE v.symbol = s.symbol AND (v.as_of, v.computed_at) >= (s.as_of, s.computed_at))")

    def trim_consensus_mirror(self, *, dry_run: bool = False) -> dict[str, int]:
        with self._connect() as conn:
            total = conn.execute(
                "SELECT count(*), COALESCE(sum(pg_column_size(snapshot)), 0) FROM consensus_snapshots").fetchone()
            trim = conn.execute(
                f"SELECT count(*), COALESCE(sum(pg_column_size(s.snapshot)), 0) {self._MIRROR_TRIMMABLE}").fetchone()
            deleted = 0
            if not dry_run and trim[0]:
                deleted = conn.execute(f"DELETE {self._MIRROR_TRIMMABLE}").rowcount
        return {"rows_total": int(total[0]), "bytes_total": int(total[1]),
                "trimmable_rows": int(trim[0]), "trimmable_bytes": int(trim[1]), "deleted_rows": int(deleted)}

    def record_maintenance_run(self, *, run_id, job, mode, started_at, finished_at, report):
        with self._connect() as conn:
            conn.execute(
                "INSERT INTO maintenance_runs (run_id, job, mode, started_at, finished_at, report) "
                "VALUES (%s, %s, %s, %s, %s, %s) ON CONFLICT (run_id) DO NOTHING",
                (run_id, job, mode, started_at, finished_at, Jsonb(report)))

    def list_maintenance_runs(self, *, job=None, limit=20):
        with self._connect() as conn:
            rows = conn.execute(
                "SELECT run_id, job, mode, started_at, finished_at, report FROM maintenance_runs "
                "WHERE (%s::text IS NULL OR job = %s) ORDER BY started_at DESC, run_id DESC LIMIT %s",
                (job, job, limit)).fetchall()
        return [{"run_id": r[0], "job": r[1], "mode": r[2], "started_at": r[3], "finished_at": r[4],
                 "report": r[5]} for r in rows]

    def purge_maintenance_runs(self, *, before):
        with self._connect() as conn:
            return conn.execute("DELETE FROM maintenance_runs WHERE started_at < %s", (before,)).rowcount

    def prune_consensus_versions(self, keep: set[str]) -> dict[str, int]:
        """清掉沒有被 `keep` 引用、也不是「最新」的版本（只動版本表；V3 形狀的相容鏡像永遠只有最新值）。
        **不要在有人正在操作時自動呼叫**——收集 `keep` 與這裡的刪除之間沒有鎖（見 #435 收尾說明）。"""
        keep_list = sorted(keep)
        with self._connect() as conn:
            details = conn.execute(
                "DELETE FROM consensus_detail_versions d WHERE NOT (d.snapshot_id = ANY(%s)) "
                "AND d.snapshot_id <> (SELECT d2.snapshot_id FROM consensus_detail_versions d2 "
                "WHERE d2.symbol = d.symbol "
                "ORDER BY d2.as_of DESC, d2.computed_at DESC, d2.snapshot_id DESC LIMIT 1)",
                (keep_list,)).rowcount
            snaps = conn.execute(
                "DELETE FROM consensus_versions s WHERE NOT (s.snapshot_id = ANY(%s)) "
                "AND s.snapshot_id <> (SELECT s2.snapshot_id FROM consensus_versions s2 "
                "WHERE s2.symbol = s.symbol AND s2.as_of = s.as_of "
                "ORDER BY s2.computed_at DESC, s2.snapshot_id DESC LIMIT 1)",
                (keep_list,)).rowcount
        return {"details": details, "snapshots": snaps}

    @contextmanager
    def snapshot_read(self):
        """REPEATABLE READ READ ONLY：區塊內的多次查詢看到同一個時間點（#435）。已經在交易內時
        併入那一個。"""
        if _transaction_state.get() is not None:
            yield
            return
        self._ensure_schema()
        conn = psycopg.connect(self._dsn, autocommit=True)
        token = _transaction_state.set((self._dsn, conn))
        try:
            with conn.transaction():
                conn.execute("SET TRANSACTION ISOLATION LEVEL REPEATABLE READ, READ ONLY")
                yield
        finally:
            _transaction_state.reset(token)
            conn.close()

    _EVENT_COLUMNS = ("symbol, firm_norm, event_date, content_hash, firm_raw, firm_key, alias_version, "
                      "action, target_price, prior_target, split_adjusted_through, source, "
                      "first_seen_at, last_seen_at, superseded_at, revision_of")

    def list_analyst_events(self, symbol: str) -> list[AnalystEventRow]:
        with self._connect() as conn:
            rows = conn.execute(
                f"SELECT {self._EVENT_COLUMNS} FROM analyst_events WHERE symbol = %s "
                "ORDER BY event_date, firm_norm, content_hash", (symbol,)).fetchall()
        return [AnalystEventRow(*r) for r in rows]

    def upsert_analyst_events(self, rows) -> None:
        if not rows:
            return
        with self._connect() as conn:
            for r in rows:
                conn.execute(
                    f"INSERT INTO analyst_events ({self._EVENT_COLUMNS}) "
                    "VALUES (%s,%s,%s,%s,%s,%s,%s,%s,%s,%s,%s,%s,%s,%s,%s,%s) "
                    "ON CONFLICT (symbol, firm_norm, event_date, content_hash) DO UPDATE SET "
                    "firm_raw = EXCLUDED.firm_raw, firm_key = EXCLUDED.firm_key, "
                    "alias_version = EXCLUDED.alias_version, action = EXCLUDED.action, "
                    "target_price = EXCLUDED.target_price, prior_target = EXCLUDED.prior_target, "
                    "split_adjusted_through = EXCLUDED.split_adjusted_through, source = EXCLUDED.source, "
                    "first_seen_at = EXCLUDED.first_seen_at, last_seen_at = EXCLUDED.last_seen_at, "
                    "superseded_at = EXCLUDED.superseded_at, revision_of = EXCLUDED.revision_of",
                    (r.symbol, r.firm_norm, r.event_date, r.content_hash, r.firm_raw, r.firm_key,
                     r.alias_version, r.action, r.target_price, r.prior_target,
                     r.split_adjusted_through, r.source, r.first_seen_at, r.last_seen_at,
                     r.superseded_at, r.revision_of))

    def analyst_event_stats(self) -> dict:
        with self._connect() as conn:
            row = conn.execute(
                "SELECT COUNT(*), COUNT(DISTINCT symbol), "
                "COUNT(*) FILTER (WHERE superseded_at IS NOT NULL), MIN(event_date), "
                "pg_total_relation_size('analyst_events') FROM analyst_events").fetchone()
        return {"rows": row[0], "symbols": row[1], "superseded": row[2],
                "earliest": row[3], "bytes": row[4]}

    def save_consensus_refresh_state(self, state: ConsensusRefreshState) -> None:
        with self._connect() as conn:
            conn.execute(
                "INSERT INTO consensus_refresh_state "
                "(symbol, source, attempted_day, attempted_at, error, attempts, "
                "next_retry_at, last_success_at) "
                "VALUES (%s, %s, %s, %s, %s, %s, %s, %s) "
                "ON CONFLICT (symbol) DO UPDATE "
                "SET source = EXCLUDED.source, "
                "attempted_day = EXCLUDED.attempted_day, "
                "attempted_at = EXCLUDED.attempted_at, error = EXCLUDED.error, "
                "attempts = EXCLUDED.attempts, "
                "next_retry_at = EXCLUDED.next_retry_at, "
                "last_success_at = EXCLUDED.last_success_at",
                (state.symbol, state.source, state.attempted_day,
                 state.attempted_at, state.error, state.attempts,
                 state.next_retry_at, state.last_success_at))

    _REFRESH_STATE_COLUMNS = ("symbol, source, attempted_day, attempted_at, error, "
                              "attempts, next_retry_at, last_success_at")

    @staticmethod
    def _refresh_state(r) -> ConsensusRefreshState:
        return ConsensusRefreshState(symbol=r[0], source=r[1], attempted_day=r[2],
                                     attempted_at=r[3], error=r[4], attempts=r[5],
                                     next_retry_at=r[6], last_success_at=r[7])

    def consensus_refresh_states(self) -> dict[str, ConsensusRefreshState]:
        with self._connect() as conn:
            rows = conn.execute(
                f"SELECT {self._REFRESH_STATE_COLUMNS} "
                "FROM consensus_refresh_state").fetchall()
        return {r[0]: self._refresh_state(r) for r in rows}

    def get_consensus_refresh_state(self, symbol: str) -> ConsensusRefreshState | None:
        with self._connect() as conn:
            row = conn.execute(
                f"SELECT {self._REFRESH_STATE_COLUMNS} "
                "FROM consensus_refresh_state WHERE symbol = %s", (symbol,)).fetchone()
        return self._refresh_state(row) if row else None

    def acquire_consensus_refresh_lease(self, symbol: str, holder: str, *,
                                        now: float, ttl_seconds: float) -> bool:
        # 單一敘述＝原子：不存在就插入；存在時只有逾時的標記會被覆寫。
        with self._connect() as conn:
            row = conn.execute(
                "INSERT INTO consensus_refresh_leases (symbol, holder, expires_at) "
                "VALUES (%s, %s, %s) ON CONFLICT (symbol) DO UPDATE "
                "SET holder = EXCLUDED.holder, expires_at = EXCLUDED.expires_at "
                "WHERE consensus_refresh_leases.expires_at <= %s RETURNING symbol",
                (symbol, holder, now + ttl_seconds, now)).fetchone()
        return row is not None

    def release_consensus_refresh_lease(self, symbol: str, holder: str) -> None:
        with self._connect() as conn:
            conn.execute("DELETE FROM consensus_refresh_leases "
                         "WHERE symbol = %s AND holder = %s", (symbol, holder))

    def consensus_refresh_leases(self, *, now: float) -> dict[str, float]:
        with self._connect() as conn:
            rows = conn.execute("SELECT symbol, expires_at FROM consensus_refresh_leases "
                                "WHERE expires_at > %s", (now,)).fetchall()
        return {r[0]: r[1] for r in rows}

    # 「目前權限為 SU／SA」的 owner。與既有 `opportunity_custom_symbols()` 內嵌的
    # 判定同一套（那支是既有程式，這次不動），V3 新增的查詢都用這一份。
    _PRIVILEGED_OWNER_SQL = (
        "(EXISTS (SELECT 1 FROM owners o WHERE o.owner_id = s.owner_id "
        "AND o.role IN ('superuser', 'superadmin')) OR "
        "EXISTS (SELECT 1 FROM browser_identities b "
        "JOIN owners o2 ON o2.owner_id = b.owner_id "
        "WHERE b.owner_id = s.owner_id "
        "AND b.role IN ('superuser', 'superadmin')))")

    _ANALYSIS_COLUMNS = ("symbol, status, attempted_day, attempted_at, attempts, "
                         "next_retry_at, error, computed_at, trading_day, "
                         "target_price, target_month, consensus_as_of, chain_source, "
                         "chain_as_of, elapsed_seconds, cpu_seconds, result, "
                         "consensus_snapshot_id")

    def save_opportunity_analysis(self, record: OpportunityAnalysisRecord) -> None:
        cols = [c.strip() for c in self._ANALYSIS_COLUMNS.split(",")]
        values = [getattr(record, c) for c in cols]
        values[cols.index("result")] = Jsonb(record.result) if record.result is not None else None
        updates = ", ".join(f"{c} = EXCLUDED.{c}" for c in cols[1:])
        with self._connect() as conn:
            conn.execute(
                f"INSERT INTO opportunity_analysis ({self._ANALYSIS_COLUMNS}) "
                f"VALUES ({', '.join(['%s'] * len(cols))}) "
                f"ON CONFLICT (symbol) DO UPDATE SET {updates}", values)

    def opportunity_analyses(self) -> dict[str, OpportunityAnalysisRecord]:
        with self._connect() as conn:
            rows = conn.execute(
                f"SELECT {self._ANALYSIS_COLUMNS} FROM opportunity_analysis").fetchall()
        return {r[0]: OpportunityAnalysisRecord(*r) for r in rows}

    def opportunity_analyses_for(self, symbols: Sequence[str]) -> dict[str, OpportunityAnalysisRecord]:
        symbols = list(dict.fromkeys(symbols))
        if not symbols:
            return {}
        with self._connect() as conn:
            rows = conn.execute(
                f"SELECT {self._ANALYSIS_COLUMNS} FROM opportunity_analysis WHERE symbol = ANY(%s)",
                (symbols,)).fetchall()
        return {r[0]: OpportunityAnalysisRecord(*r) for r in rows}

    def privileged_opportunity_settings(self) -> list[dict]:
        with self._connect() as conn:
            rows = conn.execute(
                "SELECT settings->'opportunity_search' FROM owner_settings s "
                "WHERE jsonb_typeof(settings->'opportunity_search') = 'object' "
                f"AND {self._PRIVILEGED_OWNER_SQL} ORDER BY owner_id").fetchall()
        return [r[0] for r in rows]

    def opportunity_watch_symbols(self) -> dict[str, str]:
        with self._connect() as conn:
            rows = conn.execute(
                "SELECT w->>'symbol', min(w->>'added_at') "
                "FROM owner_settings s, "
                "jsonb_array_elements(CASE WHEN jsonb_typeof("
                "settings->'opportunity_watch') = 'array' "
                "THEN settings->'opportunity_watch' ELSE '[]'::jsonb END) w "
                f"WHERE {self._PRIVILEGED_OWNER_SQL} "
                "GROUP BY 1").fetchall()
        return {r[0]: r[1] for r in rows if r[0]}

    def opportunity_custom_symbols(self) -> list[str]:
        with self._connect() as conn:
            rows = conn.execute(
                "SELECT DISTINCT jsonb_array_elements_text("
                "settings->'opportunity_search'->'custom_symbols') "
                "FROM owner_settings s "
                "WHERE jsonb_typeof(settings->'opportunity_search'->'custom_symbols') "
                "= 'array' AND ("
                "EXISTS (SELECT 1 FROM owners o WHERE o.owner_id = s.owner_id "
                "AND o.role IN ('superuser', 'superadmin')) OR "
                "EXISTS (SELECT 1 FROM browser_identities b "
                "JOIN owners o2 ON o2.owner_id = b.owner_id "
                "WHERE b.owner_id = s.owner_id "
                "AND b.role IN ('superuser', 'superadmin')))").fetchall()
        return sorted(r[0] for r in rows)

    # ---------- Treasury 曲線列快取（PERF-03／#179，per-year） ----------

    def get_treasury_year_cache(self, year: int) -> TreasuryYearCacheEntry | None:
        with self._connect() as conn:
            row = conn.execute(
                "SELECT year, fetched_at, rows, note, last_success_at, "
                "market_day, attempted_day FROM treasury_year_cache "
                "WHERE year = %s", (year,)).fetchone()
        return (TreasuryYearCacheEntry(year=row[0], fetched_at=row[1], rows=row[2],
                                       note=row[3], last_success_at=row[4],
                                       market_day=row[5], attempted_day=row[6])
                if row else None)

    def save_treasury_year_cache(self, entry: TreasuryYearCacheEntry) -> None:
        with self._connect() as conn:
            conn.execute(
                "INSERT INTO treasury_year_cache "
                "(year, fetched_at, rows, note, last_success_at, market_day, "
                "attempted_day) "
                "VALUES (%s, %s, %s, %s, %s, %s, %s) "
                "ON CONFLICT (year) DO UPDATE "
                "SET fetched_at = EXCLUDED.fetched_at, rows = EXCLUDED.rows, "
                "note = EXCLUDED.note, last_success_at = EXCLUDED.last_success_at, "
                "market_day = EXCLUDED.market_day, "
                "attempted_day = EXCLUDED.attempted_day",
                (entry.year, entry.fetched_at,
                 Jsonb(entry.rows) if entry.rows is not None else None,
                 entry.note, entry.last_success_at, entry.market_day,
                 entry.attempted_day))

    # ---------- Chain 429 backoff（SCALE-04／#255，provider-global） ----------

    def get_chain_backoff(self, source: str) -> ChainBackoffEntry | None:
        with self._connect() as conn:
            row = conn.execute(
                "SELECT source, blocked_until, retry_after_seconds, "
                "consecutive_failures, observed_at, last_success_at "
                "FROM chain_backoff WHERE source = %s", (source,)).fetchone()
        return (ChainBackoffEntry(source=row[0], blocked_until=row[1],
                                  retry_after_seconds=row[2],
                                  consecutive_failures=row[3], observed_at=row[4],
                                  last_success_at=row[5])
                if row else None)

    def save_chain_backoff(self, entry: ChainBackoffEntry) -> None:
        with self._connect() as conn:
            conn.execute(
                "INSERT INTO chain_backoff "
                "(source, blocked_until, retry_after_seconds, "
                "consecutive_failures, observed_at, last_success_at) "
                "VALUES (%s, %s, %s, %s, %s, %s) "
                "ON CONFLICT (source) DO UPDATE "
                "SET blocked_until = EXCLUDED.blocked_until, "
                "retry_after_seconds = EXCLUDED.retry_after_seconds, "
                "consecutive_failures = EXCLUDED.consecutive_failures, "
                "observed_at = EXCLUDED.observed_at, "
                "last_success_at = EXCLUDED.last_success_at",
                (entry.source, entry.blocked_until, entry.retry_after_seconds,
                 entry.consecutive_failures, entry.observed_at,
                 entry.last_success_at))

    # ---------- Owner-scoped 表清單（PB-03／#295 ＋ PB-04／#296 共用） ----------
    #
    # PB-04（#296）Implementation constraint 明文要求：「任何未來新增的
    # owner-scoped 表都必須同步納入這個原語」——單一常數驅動
    # `migrate_owner()`（PB-03）與 `delete_owner()`（PB-04）兩個方法，
    # 遺漏在閱讀這一份清單時就看得出來，不是散在兩處、十幾行各自獨立
    # 維護、容易漂移的 DELETE／UPDATE。
    #
    # 與既有兩份更早的清單的差異（PB-03 施工前 repo 現況已確認兩份既有
    # 清單互相不一致，記錄於此避免未來誤以為可以照抄）：
    # - `backfill_missing_owner_ids()` 只有 5 張（同上少
    #   `current_results`／`owner_settings`／`owner_credentials`／
    #   `owner_verifications`）——它服務的是「把 NULL 補成某個值」，
    #   這裡服務的是「換值」／「刪除」，目的不同、範圍也因此不同。
    # - `owner_id_null_counts()` 涵蓋另外 8 張（5 張 row-scoped ＋
    #   3 張 `owner_*`）。
    # SW-12（#342）：`narrow_history`（SCALE-09／#261 引入，SCALE-14／
    # #265 補上 owner_id）隨 Spread 淨成本走勢功能整個退休，已從這份
    # 清單移除——任何部署都不再建立這張表（Production 的實體表也已由
    # Owner 正式 DROP，LEGACY-CLEANUP-003），留在清單裡只會讓
    # `migrate_owner()`／`delete_owner()` 對不存在的表下 SQL 而炸掉。
    _OWNER_SCOPED_TABLES = (
        "scenarios", "results", "snapshots", "events", "diagnostics",
        "current_results", "owner_settings",
        "owner_credentials", "owner_verifications",
    )

    # ---------- solo → Owner 一次性遷移（PB-03／#295） ----------

    def migrate_owner(self, *, from_owner: str, to_owner: str) -> dict[str, int]:
        # CLAUDE-DB-HYGIENE-002（audit P1-A）：原本 9 條 autocommit UPDATE、
        # 沒有交易也不處理衝突——`owner_settings` 撞 PK 時會留下「劇本已經
        # 搬走、設定還卡在 solo」的半狀態。現在：同一個交易裡先預檢（任何
        # 寫入之前），衝突就零寫入地拋錯；等價的 source 列直接丟掉。
        with self.transaction():
            conflicts, redundant = settings_bundle_merge_plan(
                self.owner_settings_bundle(from_owner),
                self.owner_settings_bundle(to_owner))
            if conflicts:
                raise OwnerMigrationConflict(conflicts)
            counts: dict[str, int] = {}
            with self._connect() as conn:
                for item in redundant:
                    table, _, provider = item.partition(":")
                    if table == "owner_settings":
                        conn.execute("DELETE FROM owner_settings "
                                     "WHERE owner_id = %s", (from_owner,))
                    else:
                        conn.execute(f"DELETE FROM {table} "
                                     "WHERE owner_id = %s AND provider = %s",
                                     (from_owner, provider))
                    counts[table] = counts.get(table, 0) + 1
                for table in self._OWNER_SCOPED_TABLES:
                    cur = conn.execute(
                        f"UPDATE {table} SET owner_id = %s WHERE owner_id = %s",
                        (to_owner, from_owner))
                    counts[table] = counts.get(table, 0) + cur.rowcount
            return counts

    # ---------- legacy NULL-owner 劇本血緣救援（CLAUDE-DB-HYGIENE-002） ----------

    def claim_null_owner_lineage(self, *, to_owner: str,
                                 legacy_owners: Sequence[str] = (),
                                 dry_run: bool = False) -> dict[str, int]:
        to_owner = require_owner(to_owner)
        allowed = [to_owner, *legacy_owners]
        future = allowed if dry_run else [to_owner]
        with self.transaction(), self._connect() as conn:
            conflicts: list[str] = []
            for table in SCENARIO_CHILD_TABLES:
                rows = conn.execute(
                    f"SELECT DISTINCT c.scenario_id FROM {table} c "
                    "JOIN scenarios s ON s.id = c.scenario_id "
                    "WHERE s.owner_id IS NULL AND c.owner_id IS NOT NULL "
                    "AND NOT (c.owner_id = ANY(%s))", (allowed,)).fetchall()
                conflicts += [f"scenario_child:{table}:{r[0]}" for r in rows]
            if conflicts:
                raise OwnerMigrationConflict(sorted(conflicts))
            # 子列：owner 還是 NULL、所屬劇本是 NULL（這次一起救）或已經／
            # 即將歸 to_owner。先更新子列、再更新劇本本身，條件才一致。
            child_where = (
                "c.owner_id IS NULL AND EXISTS ("
                "  SELECT 1 FROM scenarios s WHERE s.id = c.scenario_id"
                "  AND (s.owner_id IS NULL OR s.owner_id = ANY(%s)))")
            counts = {"scenarios": conn.execute(
                "SELECT COUNT(*) FROM scenarios WHERE owner_id IS NULL"
            ).fetchone()[0]}
            for table in SCENARIO_CHILD_TABLES:
                if dry_run:
                    counts[table] = conn.execute(
                        f"SELECT COUNT(*) FROM {table} c WHERE {child_where}",
                        (future,)).fetchone()[0]
                else:
                    counts[table] = conn.execute(
                        f"UPDATE {table} c SET owner_id = %s WHERE {child_where}",
                        (to_owner, future)).rowcount
            if not dry_run:
                conn.execute(
                    "UPDATE scenarios SET owner_id = %s WHERE owner_id IS NULL",
                    (to_owner,))
            return counts

    def lineage_report(self, owner_id: str) -> LineageReport:
        mismatch: dict[str, int] = {}
        orphans: dict[str, int] = {}
        with self._connect() as conn:
            for table in SCENARIO_CHILD_TABLES:
                mismatch[table] = conn.execute(
                    f"SELECT COUNT(*) FROM {table} c "
                    "JOIN scenarios s ON s.id = c.scenario_id "
                    "WHERE s.owner_id = %s AND c.owner_id IS DISTINCT FROM %s",
                    (owner_id, owner_id)).fetchone()[0]
                orphans[table] = conn.execute(
                    f"SELECT COUNT(*) FROM {table} c "
                    "WHERE c.owner_id = %s AND c.scenario_id IS NOT NULL "
                    "AND NOT EXISTS (SELECT 1 FROM scenarios s "
                    "                WHERE s.id = c.scenario_id)",
                    (owner_id,)).fetchone()[0]
        return LineageReport(child_owner_mismatch=mismatch, child_orphans=orphans)

    def owner_row_counts(self, owner_id: str | None) -> dict[str, int]:
        cond = "owner_id IS NULL" if owner_id is None else "owner_id = %s"
        params = () if owner_id is None else (owner_id,)
        with self._connect() as conn:
            return {table: conn.execute(
                        f"SELECT COUNT(*) FROM {table} WHERE {cond}",
                        params).fetchone()[0]
                    for table in self._OWNER_SCOPED_TABLES}

    # code 認得的全部表（`table_row_counts()` 用；`RETIRED_TABLES` 另外報）。
    _KNOWN_TABLES = (
        "scenarios", "results", "current_results", "snapshots", "events",
        "diagnostics", "owner_settings", "owner_credentials",
        "owner_verifications", "owners", "browser_identities", "role_sessions",
        "superuser_audit_log", "rate_limits", "operational_metrics",
        "feedback", "iv_observations", "iv_backfill_runs", "contract_iv_history",
        "rate_cache", "dividend_cache", "treasury_year_cache", "chain_backoff",
        "main_account", "owner_merge_archive", "identity_tombstones",
        "consensus_snapshots", "consensus_refresh_state",
        "consensus_refresh_leases", "consensus_details", "consensus_published",
        "consensus_versions", "consensus_detail_versions", "opportunity_analysis",
        "system_settings", "job_runs", "scan_runs", "scan_items", "analyst_events",
        "maintenance_runs")

    def table_row_counts(self) -> dict[str, dict]:
        out: dict[str, dict] = {}
        with self._connect() as conn:
            for table in (*self._KNOWN_TABLES,
                          *self._present_tables(conn, RETIRED_TABLES)):
                row = conn.execute(
                    f"SELECT COUNT(*), pg_total_relation_size(%s) FROM {table}",
                    (table,)).fetchone()
                out[table] = {"rows": row[0], "bytes": row[1]}
        return out

    # ---------- Owner-wide 刪除原語（PB-04／#296） ----------

    @staticmethod
    def _tombstone_owner_identities(conn, owner_id: str, reason: str,
                                    now: str) -> int:
        """同一交易內，替 `owner_id` 名下每一顆憑證留墓碑（再由呼叫端刪
        identity 列）。重複作廢同一顆 token 以最新的原因與時間為準。回傳
        留了幾顆。"""
        rows = conn.execute(
            "SELECT token FROM browser_identities WHERE owner_id = %s",
            (owner_id,)).fetchall()
        PostgresStorage._tombstone_tokens(conn, [r[0] for r in rows], reason, now)
        return len(rows)

    @staticmethod
    def _tombstone_tokens(conn, tokens: Sequence[str], reason: str, now: str) -> None:
        require_tombstone_reason(reason)
        if not tokens:
            return
        with conn.cursor() as cur:
            cur.executemany(
                "INSERT INTO identity_tombstones (token_hash, reason, deleted_at) "
                "VALUES (%s, %s, %s) ON CONFLICT (token_hash) DO UPDATE SET "
                "reason = EXCLUDED.reason, deleted_at = EXCLUDED.deleted_at",
                [(identity_token_hash(t), reason, now) for t in tokens])

    def delete_owner(self, owner_id: str, *,
                     reason: str = "deleted") -> dict[str, int]:
        """完整清除這個 owner 名下全部資料，含 owner registry
        （`owners`）與 browser identity 對照（`browser_identities`）
        本身——**單一交易內完成**（`conn.transaction()`，postgres 這些
        表沒有 FK cascade，既有既定設計，全部手動 DELETE，避免任一張
        表刪到一半就中斷留下半刪狀態）。

        **明確不觸碰**的 shared market facts 表（system-wide，與任何
        單一 owner 無關）：`rate_cache`／`treasury_year_cache`／
        `dividend_cache`／`chain_backoff`／`operational_metrics`／
        `contract_iv_history`／`iv_observations`／`iv_backfill_runs`／
        `consensus_snapshots`／`consensus_refresh_state`／
        `consensus_refresh_leases`／`consensus_details`
        ——這些表結構上就沒有 `owner_id` 欄位，本方法從不觸碰它們。

        刪除 `browser_identities`／`owners` 的理由（PB-04 §7
        Implementation constraint：「不得留下一個指向已刪除 owner 的
        cookie」）：自助刪除後，下一次帶著那顆舊 cookie 的請求在
        `resolve_owner_by_token()` 會查不到（token 的列已被刪掉），
        直接走 PB-02（#294）既有的「token 查不到＝新訪客」lazy-
        creation 路徑自動拿到一個全新身份——不需要另外寫一套「重新
        簽發」邏輯，重用既有機制。

        回傳 `{table_name: 受影響列數}`，含 `owners`／
        `browser_identities` 兩張，以及 `rate_limits`（該 owner 的 per-owner
        quota 計數列）與 `feedback`（這個人送過的意見回饋——去識別化成
        `owner_id = NULL`，內容保留），共 14 個鍵。"""
        counts: dict[str, int] = {}
        with self._connect() as conn:
            with conn.transaction():
                for table in self._OWNER_SCOPED_TABLES:
                    cur = conn.execute(
                        f"DELETE FROM {table} WHERE owner_id = %s", (owner_id,))
                    counts[table] = cur.rowcount
                # rate_limits 沒有 owner_id 欄位：per-owner quota 的列以
                # owner_id 當 `key`（Codex P2，PR #346：刪除要立刻清乾淨）。
                cur = conn.execute(
                    "DELETE FROM rate_limits WHERE scope = %s AND key = %s",
                    (OWNER_RATE_LIMIT_SCOPE, owner_id))
                counts["rate_limits"] = cur.rowcount
                # 意見回饋只去識別化、不刪：匿名閒置清理也走這個原語，刪掉
                # 會讓封測回饋隨著寄件人的 owner 被清而悄悄消失。
                cur = conn.execute(
                    "UPDATE feedback SET owner_id = NULL WHERE owner_id = %s",
                    (owner_id,))
                counts["feedback"] = cur.rowcount
                # IRI-04：先留墓碑、再刪憑證——同一交易。
                counts["identity_tombstones"] = self._tombstone_owner_identities(
                    conn, owner_id, reason, now_utc_iso())
                cur = conn.execute(
                    "DELETE FROM browser_identities WHERE owner_id = %s",
                    (owner_id,))
                counts["browser_identities"] = cur.rowcount
                # CROSS-DEVICE-ACCOUNT-001：併入時留存的衝突列屬於主帳號本人。
                cur = conn.execute(
                    "DELETE FROM owner_merge_archive WHERE target_owner_id = %s",
                    (owner_id,))
                counts["owner_merge_archive"] = cur.rowcount
                cur = conn.execute(
                    "DELETE FROM owners WHERE owner_id = %s", (owner_id,))
                counts["owners"] = cur.rowcount
        return counts

    # 封測清場時不分 owner 全部清掉的劇本產品資料（protected owner 的也清）。
    _BETA_PRODUCT_TABLES = ("scenarios", "results", "current_results",
                            "snapshots", "events", "diagnostics")
    # 只清非 protected owner 的列：protected owner 的 provider 設定要留著。
    _BETA_OWNER_TABLES = ("owner_settings", "owner_credentials",
                          "owner_verifications", "browser_identities")
    # IRI-06：見模組層 `_OWNER_LOCK_ORDER`／`_lock_order()`。
    _BETA_LOCK_TABLES = _lock_order((
        "owners", *_BETA_OWNER_TABLES, *_BETA_PRODUCT_TABLES,
        "rate_limits", "operational_metrics", "feedback"))

    def reset_beta_data(self, *,
                        keep_metrics: Sequence[tuple[str, str]] = ()) -> dict[str, int]:
        counts: dict[str, int] = {}
        with self.transaction(), self._connect() as conn:
            # READ COMMITTED 下每條 DELETE 各自一個 snapshot，擋不住「刪完之後
            # 才寫進來」的列（Codex P1，PR #351）。先把受影響的表全部上 SHARE
            # ROW EXCLUSIVE：讀照常，所有並行寫入等到這次 reset commit 之後
            # 才進來，回應的「已清場」因此是真的。固定順序上鎖。
            conn.execute("LOCK TABLE " + ", ".join(self._BETA_LOCK_TABLES)
                         + " IN SHARE ROW EXCLUSIVE MODE")
            kept = [r[0] for r in conn.execute(
                "SELECT owner_id FROM owners "
                "WHERE protected OR role <> 'normal'").fetchall()]
            for table in self._BETA_PRODUCT_TABLES:
                counts[table] = conn.execute(f"DELETE FROM {table}").rowcount
            # IRI-04：被清掉的匿名 owner 的憑證先留墓碑（同一交易）。
            doomed = conn.execute(
                "SELECT token FROM browser_identities WHERE NOT (owner_id = ANY(%s))",
                (kept,)).fetchall()
            self._tombstone_tokens(conn, [r[0] for r in doomed], "beta_reset",
                                   now_utc_iso())
            for table in self._BETA_OWNER_TABLES:
                counts[table] = conn.execute(
                    f"DELETE FROM {table} WHERE NOT (owner_id = ANY(%s))",
                    (kept,)).rowcount
            counts["owners"] = conn.execute(
                "DELETE FROM owners WHERE NOT protected "
                "AND role = 'normal'").rowcount
            counts["owner_activity"] = conn.execute(
                "UPDATE owners SET last_activity_at = NULL "
                "WHERE last_activity_at IS NOT NULL").rowcount
            counts["rate_limits"] = conn.execute(
                "DELETE FROM rate_limits").rowcount
            counts["feedback"] = conn.execute("DELETE FROM feedback").rowcount
            keep_sql = " AND ".join(
                "NOT (metric = %s AND bucket = %s)" for _ in keep_metrics)
            counts["operational_metrics"] = conn.execute(
                "DELETE FROM operational_metrics"
                + (f" WHERE {keep_sql}" if keep_sql else ""),
                [v for pair in keep_metrics for v in pair]).rowcount
        return counts

    # ---------- Owner registry ＋ Browser Identity（PB-01／#292） ----------

    def get_owner(self, owner_id: str) -> Owner | None:
        with self._connect() as conn:
            row = conn.execute(
                "SELECT owner_id, created_at, last_activity_at, protected, "
                "is_synthetic, role FROM owners WHERE owner_id = %s",
                (owner_id,)).fetchone()
        return (Owner(owner_id=row[0], created_at=row[1],
                      last_activity_at=row[2], protected=row[3],
                      is_synthetic=row[4], role=row[5])
                if row else None)

    def resolve_owner_by_token(self, token: str) -> str | None:
        with self._connect() as conn:
            row = conn.execute(
                "SELECT owner_id FROM browser_identities WHERE token = %s",
                (token,)).fetchone()
        return row[0] if row else None

    def resolve_credential(self, token: str) -> ResolvedCredential | None:
        with self._connect() as conn:
            row = conn.execute(
                "SELECT owner_id, COALESCE(role, 'normal'), cookie_issued_at "
                "FROM browser_identities WHERE token = %s", (token,)).fetchone()
        return (ResolvedCredential(owner_id=row[0], role=row[1],
                                   cookie_issued_at=row[2])
                if row else None)

    def set_owner_role(self, owner_id: str, role: str) -> None:
        with self._connect() as conn:
            conn.execute("UPDATE owners SET role = %s WHERE owner_id = %s",
                         (role, owner_id))

    def set_credential_role(self, token: str, role: str | None) -> None:
        with self._connect() as conn:
            conn.execute("UPDATE browser_identities SET role = %s WHERE token = %s",
                         (role, token))

    def add_browser_identity(self, identity: BrowserIdentity) -> None:
        with self._connect() as conn, conn.transaction():
            if conn.execute(
                    "SELECT 1 FROM identity_tombstones WHERE token_hash = %s",
                    (identity_token_hash(identity.token),)).fetchone():
                raise RevokedCredential(identity_token_hash(identity.token))
            conn.execute(
                "INSERT INTO browser_identities (token, owner_id, issued_at, "
                "last_seen_at, cookie_issued_at, role) "
                "VALUES (%s, %s, %s, %s, %s, %s)",
                (identity.token, identity.owner_id, identity.issued_at,
                 identity.last_seen_at, identity.cookie_issued_at, identity.role))

    def delete_browser_identity(self, token: str, *,
                                reason: str = "rotated") -> bool:
        with self._connect() as conn:
            with conn.transaction():
                deleted = conn.execute(
                    "DELETE FROM browser_identities WHERE token = %s",
                    (token,)).rowcount > 0
                # 只替真的存在過的憑證留墓碑：從未綁定的 token 之後仍是首訪
                # （`none`），不會被誤判成「以前有過身分」。
                if deleted:
                    self._tombstone_tokens(conn, [token], reason, now_utc_iso())
                return deleted

    def lookup_identity_tombstone(self, token: str) -> str | None:
        with self._connect() as conn:
            row = conn.execute(
                "SELECT reason FROM identity_tombstones WHERE token_hash = %s",
                (identity_token_hash(token),)).fetchone()
        return row[0] if row else None

    def purge_identity_tombstones(self, *, before: str,
                                  dry_run: bool = False) -> int:
        return self._purge("identity_tombstones", "deleted_at < %s", (before,),
                           dry_run)

    def get_main_account(self) -> str | None:
        with self._connect() as conn:
            row = conn.execute(
                "SELECT main_owner_id FROM main_account WHERE id = 1").fetchone()
        return row[0] if row else None

    def set_main_account(self, owner_id: str, *, now: str,
                         expected: str | None) -> str:
        with self._connect() as conn:
            if expected is None:
                conn.execute(
                    "INSERT INTO main_account (id, main_owner_id, established_at) "
                    "VALUES (1, %s, %s) ON CONFLICT (id) DO NOTHING",
                    (owner_id, now))
            else:
                conn.execute(
                    "UPDATE main_account SET main_owner_id = %s, "
                    "established_at = %s WHERE id = 1 AND main_owner_id = %s",
                    (owner_id, now, expected))
            return conn.execute(
                "SELECT main_owner_id FROM main_account WHERE id = 1").fetchone()[0]

    # ---------- 執行紀錄與每日 CPU 帳（V3.1-T5／#422） ----------

    _JOB_RUN_COLS = ("run_id, job, trigger_kind, scan_run_id, scope, budget_day, "
                     "started_at, finished_at, attempted, succeeded, failed, skipped, "
                     "remaining, outcome, stopped_reason, upstream_requests, "
                     "upstream_detail, elapsed_seconds, cpu_seconds, reserved_cpu, "
                     "cpu_over_budget, detail")

    @staticmethod
    def _job_run_from_row(row) -> JobRun:
        return JobRun(
            run_id=row[0], job=row[1], trigger=row[2], scan_run_id=row[3],
            scope=row[4], budget_day=row[5], started_at=row[6], finished_at=row[7],
            attempted=row[8], succeeded=row[9], failed=row[10], skipped=row[11],
            remaining=row[12], outcome=row[13], stopped_reason=row[14],
            upstream_requests=row[15], upstream_detail=row[16],
            elapsed_seconds=row[17], cpu_seconds=row[18],
            reserved_cpu=row[19] or 0.0, cpu_over_budget=row[20] or 0.0,
            detail=row[21])

    @staticmethod
    def _ledger_in(conn, budget_day: str, stale_before: str) -> dict:
        row = conn.execute(
            "SELECT "
            " COALESCE(SUM(CASE WHEN finished_at IS NOT NULL OR started_at < %s "
            "    THEN COALESCE(cpu_seconds, reserved_cpu) ELSE 0 END), 0), "
            " COALESCE(SUM(CASE WHEN finished_at IS NULL AND started_at >= %s "
            "    THEN reserved_cpu ELSE 0 END), 0), "
            " COALESCE(SUM(cpu_over_budget), 0), COUNT(*) "
            "FROM job_runs WHERE budget_day = %s",
            (stale_before, stale_before, budget_day)).fetchone()
        return {"cpu_finished": float(row[0]), "cpu_reserved": float(row[1]),
                "cpu_over_budget": float(row[2]), "runs": int(row[3])}

    def try_start_job_run(self, run, *, budget, stale_before):
        with self._connect() as conn:
            with conn.transaction():
                # 同一時間只有一個請求在「查帳＋插入」，並行請求才不會同時通過守門。
                conn.execute("SELECT pg_advisory_xact_lock(hashtextextended(%s, 0))",
                             ("job_runs:budget",))
                ledger = self._ledger_in(conn, run.budget_day, stale_before)
                if budget is not None and (
                        ledger["cpu_finished"] + ledger["cpu_reserved"] >= budget):
                    return False, ledger
                conn.execute(
                    f"INSERT INTO job_runs ({self._JOB_RUN_COLS}) VALUES "
                    "(%s,%s,%s,%s,%s,%s,%s,%s,%s,%s,%s,%s,%s,%s,%s,%s,%s,%s,%s,%s,%s,%s)",
                    (run.run_id, run.job, run.trigger, run.scan_run_id, run.scope,
                     run.budget_day, run.started_at, run.finished_at, run.attempted,
                     run.succeeded, run.failed, run.skipped, run.remaining,
                     run.outcome, run.stopped_reason, run.upstream_requests,
                     Jsonb(run.upstream_detail) if run.upstream_detail is not None else None,
                     run.elapsed_seconds, run.cpu_seconds, run.reserved_cpu,
                     run.cpu_over_budget,
                     Jsonb(run.detail) if run.detail is not None else None))
                return True, ledger

    _JOB_RUN_UPDATABLE = {
        "finished_at", "attempted", "succeeded", "failed", "skipped", "remaining",
        "outcome", "stopped_reason", "upstream_requests", "upstream_detail",
        "elapsed_seconds", "cpu_seconds", "reserved_cpu", "cpu_over_budget",
        "detail", "scope", "scan_run_id"}

    def finish_job_run(self, run_id, fields):
        bad = set(fields) - self._JOB_RUN_UPDATABLE
        if bad:
            raise ValueError(f"不能更新的欄位：{sorted(bad)}")
        if not fields:
            return True
        sets, args = [], []
        for k, v in fields.items():
            sets.append(f"{k} = %s")
            args.append(Jsonb(v) if k in ("upstream_detail", "detail") and v is not None else v)
        with self._connect() as conn:
            cur = conn.execute(
                f"UPDATE job_runs SET {', '.join(sets)} WHERE run_id = %s",
                (*args, run_id))
            return cur.rowcount > 0

    def list_job_runs(self, *, limit=20, job=None, trigger=None):
        where, args = [], []
        if job is not None:
            where.append("job = %s")
            args.append(job)
        if trigger is not None:
            where.append("trigger_kind = %s")
            args.append(trigger)
        sql = f"SELECT {self._JOB_RUN_COLS} FROM job_runs"
        if where:
            sql += " WHERE " + " AND ".join(where)
        sql += " ORDER BY started_at DESC, seq DESC LIMIT %s"
        with self._connect() as conn:
            rows = conn.execute(sql, (*args, limit)).fetchall()
        return [self._job_run_from_row(r) for r in rows]

    def job_runs_ledger(self, budget_day, *, stale_before):
        with self._connect() as conn:
            return self._ledger_in(conn, budget_day, stale_before)

    def purge_job_runs(self, before):
        with self._connect() as conn:
            return conn.execute(
                "DELETE FROM job_runs WHERE started_at < %s", (before,)).rowcount

    # ---------- 手動全量掃描的進度（V3.1-T8／#425） ----------

    _SCAN_RUN_COLS = ("scan_id, scope, owner_id, owner_role, started_at, updated_at, step, "
                      "status, interrupt_reason, resume_at, analyst_since, budget_day, "
                      "metrics, frozen_scope, published_at, finished_at, frozen_consensus, v32")

    @staticmethod
    def _scan_run_from_row(row) -> ScanRun:
        return ScanRun(
            scan_id=row[0], scope=row[1], owner_id=row[2], owner_role=row[3],
            started_at=row[4], updated_at=row[5], step=row[6], status=row[7],
            interrupt_reason=row[8], resume_at=row[9], analyst_since=row[10],
            budget_day=row[11], metrics=row[12], frozen_scope=row[13],
            published_at=row[14], finished_at=row[15], frozen_consensus=row[16], v32=row[17])

    def create_scan_run(self, run):
        with self._connect() as conn:
            try:
                with conn.transaction():
                    conn.execute(
                        f"INSERT INTO scan_runs ({self._SCAN_RUN_COLS}) VALUES "
                        "(%s,%s,%s,%s,%s,%s,%s,%s,%s,%s,%s,%s,%s,%s,%s,%s,%s,%s)",
                        (run.scan_id, run.scope, run.owner_id, run.owner_role,
                         run.started_at, run.updated_at, run.step, run.status,
                         run.interrupt_reason, run.resume_at, run.analyst_since,
                         run.budget_day,
                         Jsonb(run.metrics) if run.metrics is not None else None,
                         Jsonb(run.frozen_scope) if run.frozen_scope is not None else None,
                         run.published_at, run.finished_at,
                         Jsonb(run.frozen_consensus) if run.frozen_consensus is not None else None,
                         Jsonb(run.v32) if run.v32 is not None else None))
            except psycopg.errors.UniqueViolation:
                return False          # 同一代狀態值已經有未完成的掃描（部分唯一索引）
        return True

    def get_scan_run(self, scan_id):
        with self._connect() as conn:
            row = conn.execute(
                f"SELECT {self._SCAN_RUN_COLS} FROM scan_runs WHERE scan_id = %s",
                (scan_id,)).fetchone()
        return None if row is None else self._scan_run_from_row(row)

    def open_scan_run(self):
        runs = self.open_scan_runs()
        return runs[0] if runs else None

    def open_scan_runs(self):
        with self._connect() as conn:
            rows = conn.execute(
                f"SELECT {self._SCAN_RUN_COLS} FROM scan_runs "
                "WHERE status IN ('running', 'interrupted', 'running_v2', 'interrupted_v2') "
                "ORDER BY started_at DESC").fetchall()
        return [self._scan_run_from_row(r) for r in rows]

    def latest_published_scan(self):
        with self._connect() as conn:
            row = conn.execute(
                f"SELECT {self._SCAN_RUN_COLS} FROM scan_runs "
                "WHERE published_at IS NOT NULL "
                "ORDER BY published_at DESC, started_at DESC LIMIT 1").fetchone()
        return None if row is None else self._scan_run_from_row(row)

    _SCAN_RUN_UPDATABLE = {
        "step", "status", "interrupt_reason", "resume_at", "metrics", "frozen_scope",
        "published_at", "finished_at", "updated_at", "analyst_since", "frozen_consensus", "v32"}

    def update_scan_run(self, scan_id, fields):
        bad = set(fields) - self._SCAN_RUN_UPDATABLE
        if bad:
            raise ValueError(f"不能更新的欄位：{sorted(bad)}")
        if not fields:
            return True
        sets, args = [], []
        for k, v in fields.items():
            sets.append(f"{k} = %s")
            args.append(Jsonb(v) if k in ("metrics", "frozen_scope", "frozen_consensus", "v32")
                        and v is not None else v)
        # 「已放棄」是終態（#481）：晚到的結算不得把它寫回進行中；只有非狀態欄位（例如清掉喚醒排程）可寫。
        guard = " AND status <> 'abandoned'" if "status" in fields else ""
        with self._connect() as conn:
            cur = conn.execute(
                f"UPDATE scan_runs SET {', '.join(sets)} WHERE scan_id = %s{guard}",
                (*args, scan_id))
            return cur.rowcount > 0

    def put_scan_items(self, scan_id, items):
        if not items:
            return
        with self._connect() as conn:
            with conn.transaction():
                for i in items:
                    conn.execute(
                        "INSERT INTO scan_items (scan_id, symbol, step, position, status, "
                        "origin, result_state, attempts, next_try_at, record, cpu_seconds, "
                        "error, updated_at, entry) "
                        "VALUES (%s,%s,%s,%s,%s,%s,%s,%s,%s,%s,%s,%s,%s,%s) "
                        "ON CONFLICT (scan_id, symbol, step) DO NOTHING",
                        (scan_id, i.symbol, i.step, i.position, i.status, i.origin,
                         i.result_state, i.attempts, i.next_try_at,
                         Jsonb(i.record) if i.record is not None else None,
                         i.cpu_seconds, i.error, i.updated_at,
                         Jsonb(i.entry) if i.entry is not None else None))

    _SCAN_ITEM_UPDATABLE = {"status", "result_state", "attempts", "next_try_at", "record",
                            "cpu_seconds", "error", "updated_at", "origin", "position", "entry"}

    def update_scan_item(self, scan_id, symbol, fields, *, step="options"):
        bad = set(fields) - self._SCAN_ITEM_UPDATABLE
        if bad:
            raise ValueError(f"不能更新的欄位：{sorted(bad)}")
        if not fields:
            return True
        sets, args = [], []
        for k, v in fields.items():
            sets.append(f"{k} = %s")
            args.append(Jsonb(v) if k in ("record", "entry") and v is not None else v)
        with self._connect() as conn:
            cur = conn.execute(
                f"UPDATE scan_items SET {', '.join(sets)} "
                "WHERE scan_id = %s AND symbol = %s AND step = %s",
                (*args, scan_id, symbol, step))
            return cur.rowcount > 0

    def list_scan_items(self, scan_id):
        with self._connect() as conn:
            rows = conn.execute(
                "SELECT scan_id, symbol, step, position, status, origin, result_state, "
                "attempts, next_try_at, record, cpu_seconds, error, updated_at, entry "
                "FROM scan_items WHERE scan_id = %s ORDER BY position, symbol",
                (scan_id,)).fetchall()
        return [ScanItem(scan_id=r[0], symbol=r[1], step=r[2], position=r[3], status=r[4],
                         origin=r[5], result_state=r[6], attempts=r[7], next_try_at=r[8],
                         record=r[9], cpu_seconds=r[10], error=r[11], updated_at=r[12],
                         entry=r[13])
                for r in rows]

    def purge_scan_runs(self, before, *, dry_run=False):
        open_states = ["running", "interrupted", "running_v2", "interrupted_v2"]
        aged = "COALESCE(finished_at, updated_at, started_at) < %s"
        with self._connect() as conn:
            with conn.transaction():
                latest = conn.execute(
                    "SELECT scan_id FROM scan_runs WHERE published_at IS NOT NULL "
                    "ORDER BY published_at DESC, started_at DESC LIMIT 1").fetchone()
                latest_id = latest[0] if latest else None
                protected_open = conn.execute(
                    f"SELECT count(*) FROM scan_runs WHERE status = ANY(%s) AND {aged}",
                    (open_states, before)).fetchone()[0]
                protected_latest = conn.execute(
                    f"SELECT count(*) FROM scan_runs WHERE scan_id = %s AND NOT (status = ANY(%s)) AND {aged}",
                    (latest_id, open_states, before)).fetchone()[0] if latest_id else 0
                ids = [r[0] for r in conn.execute(
                    f"SELECT scan_id FROM scan_runs WHERE NOT (status = ANY(%s)) AND {aged} "
                    "AND scan_id IS DISTINCT FROM %s", (open_states, before, latest_id)).fetchall()]
                items, size = conn.execute(
                    "SELECT count(*), COALESCE(sum(pg_column_size(i.*)), 0) FROM scan_items i "
                    "WHERE scan_id = ANY(%s)", (ids,)).fetchone() if ids else (0, 0)
                scans = len(ids)
                if ids and not dry_run:
                    # 刪除時再確認一次「還是已結束」——判斷與刪除在同一個交易裡，與續跑沒有競態。
                    gone = [r[0] for r in conn.execute(
                        "DELETE FROM scan_runs WHERE scan_id = ANY(%s) AND NOT (status = ANY(%s)) "
                        "RETURNING scan_id", (ids, open_states)).fetchall()]
                    conn.execute("DELETE FROM scan_items WHERE scan_id = ANY(%s)", (gone,))
                    scans = len(gone)
        return {"scans": scans, "items": int(items), "bytes": int(size),
                "protected_open": int(protected_open), "protected_latest": int(protected_latest)}

    def get_system_setting(self, key: str) -> dict | None:
        with self._connect() as conn:
            row = conn.execute(
                "SELECT value, updated_at FROM system_settings WHERE key = %s",
                (key,)).fetchone()
        return None if row is None else {"value": row[0], "updated_at": row[1]}

    def set_system_setting(self, key: str, value: object, *, now: str) -> None:
        with self._connect() as conn:
            conn.execute(
                "INSERT INTO system_settings (key, value, updated_at) "
                "VALUES (%s, %s, %s) ON CONFLICT (key) DO UPDATE "
                "SET value = EXCLUDED.value, updated_at = EXCLUDED.updated_at",
                (key, Jsonb(value), now))

    def owners_with_id_prefix(self, prefix: str) -> list[Owner]:
        with self._connect() as conn:
            rows = conn.execute(
                "SELECT owner_id, created_at, last_activity_at, protected, "
                "is_synthetic, role FROM owners "
                "WHERE left(owner_id, char_length(%s)) = %s", (prefix, prefix)
                ).fetchall()
        return [Owner(owner_id=r[0], created_at=r[1], last_activity_at=r[2],
                      protected=r[3], is_synthetic=r[4], role=r[5]) for r in rows]

    # 併入時 owner_id 直接改掛的內容表（設定表另外處理衝突）。
    _ABSORB_CONTENT_TABLES = ("scenarios", "results", "current_results",
                              "snapshots", "events", "diagnostics", "feedback")
    _ABSORB_LOCK_TABLES = _lock_order((
        "owners", "browser_identities", "owner_settings", "owner_credentials",
        "owner_verifications", "scenarios", "results", "current_results",
        "snapshots", "events", "diagnostics", "feedback", "rate_limits"))

    def absorb_owner(self, source: str, *, into: str, now: str) -> dict[str, int]:
        if source == into:
            return {}
        counts: dict[str, int] = {}
        with self.transaction(), self._connect() as conn:
            # 併入期間擋住兩邊的並行寫入（讀照常），不會有一筆劇本在搬完之後
            # 才寫進即將被刪掉的 source。登入併入很少發生，鎖只持有幾毫秒。
            conn.execute("LOCK TABLE " + ", ".join(self._ABSORB_LOCK_TABLES)
                         + " IN SHARE ROW EXCLUSIVE MODE")
            for table in SCENARIO_CHILD_TABLES:
                conn.execute(
                    f"UPDATE {table} SET owner_id = %s WHERE owner_id IS NULL "
                    "AND scenario_id IN (SELECT id FROM scenarios "
                    "WHERE owner_id = %s)", (into, source))

            def settle(table: str, conflict: str) -> None:
                """`conflict`（以 `s` 指 source 那一列、`%(into)s` 指主帳號）
                成立的列：主帳號優先，source 那一列存進 archive 後移除；
                其餘直接改掛主帳號。"""
                params = {"now": now, "source": source, "into": into,
                          "table": table}
                conn.execute(
                    "INSERT INTO owner_merge_archive (merged_at, source_owner_id, "
                    "target_owner_id, table_name, row_data) "
                    "SELECT %(now)s, %(source)s, %(into)s, %(table)s, to_jsonb(s) "
                    f"FROM {table} s WHERE s.owner_id = %(source)s AND ({conflict})",
                    params)
                archived = conn.execute(
                    f"DELETE FROM {table} s WHERE s.owner_id = %(source)s "
                    f"AND ({conflict})", params).rowcount
                moved = conn.execute(
                    f"UPDATE {table} SET owner_id = %(into)s "
                    "WHERE owner_id = %(source)s", params).rowcount
                counts[table] = moved
                counts[f"{table}_archived"] = archived

            settle("owner_settings",
                   "EXISTS (SELECT 1 FROM owner_settings t "
                   "WHERE t.owner_id = %(into)s)")
            # verification 描述的是同一家 provider 的那把 credential：主帳號
            # 已經有那家的 credential（或自己的 verification）時，source 的
            # verification 跟著 source 的 credential 一起留存，不跟主帳號的
            # credential 配錯對。先處理 verification，判斷才看得到主帳號原本
            # 的 credential。
            settle("owner_verifications",
                   "EXISTS (SELECT 1 FROM owner_verifications t "
                   "WHERE t.owner_id = %(into)s AND t.provider = s.provider) "
                   "OR EXISTS (SELECT 1 FROM owner_credentials t "
                   "WHERE t.owner_id = %(into)s AND t.provider = s.provider)")
            settle("owner_credentials",
                   "EXISTS (SELECT 1 FROM owner_credentials t "
                   "WHERE t.owner_id = %(into)s AND t.provider = s.provider)")
            for table in self._ABSORB_CONTENT_TABLES:
                counts[table] = conn.execute(
                    f"UPDATE {table} SET owner_id = %s WHERE owner_id = %s",
                    (into, source)).rowcount
            counts["rate_limits"] = conn.execute(
                "DELETE FROM rate_limits WHERE scope = %s AND key = %s",
                (OWNER_RATE_LIMIT_SCOPE, source)).rowcount
            # IRI-04：這台裝置的舊憑證作廢（不改綁）——先留墓碑。
            self._tombstone_owner_identities(conn, source, "absorbed_into_main", now)
            counts["browser_identities"] = conn.execute(
                "DELETE FROM browser_identities WHERE owner_id = %s",
                (source,)).rowcount
            counts["owners"] = conn.execute(
                "DELETE FROM owners WHERE owner_id = %s", (source,)).rowcount
        return counts

    def mark_owner_cookie_issued(self, token: str, *, now: str) -> None:
        with self._connect() as conn:
            conn.execute(
                "UPDATE browser_identities SET cookie_issued_at = %s "
                "WHERE token = %s", (now, token))

    def create_owner_with_token(self, owner: Owner,
                                identity: BrowserIdentity) -> None:
        with self._connect() as conn:
            conn.execute(
                "INSERT INTO owners (owner_id, created_at, "
                "last_activity_at, protected, is_synthetic) "
                "VALUES (%s, %s, %s, %s, %s)",
                (owner.owner_id, owner.created_at, owner.last_activity_at,
                 owner.protected, owner.is_synthetic))
            conn.execute(
                "INSERT INTO browser_identities "
                "(token, owner_id, issued_at, last_seen_at) "
                "VALUES (%s, %s, %s, %s)",
                (identity.token, identity.owner_id, identity.issued_at,
                 identity.last_seen_at))

    def claim_browser_token(self, token: str, owner: Owner, *,
                            now: str) -> tuple[str, bool]:
        with self._connect() as conn:
            with conn.transaction():
                # TOKEN-REPLAY-FIX-001：已作廢的 token 永不重綁（同一交易內查）。
                if conn.execute(
                        "SELECT 1 FROM identity_tombstones WHERE token_hash = %s",
                        (identity_token_hash(token),)).fetchone():
                    raise RevokedCredential(identity_token_hash(token))
                # token 是 PK：兩個 instance 同時執行時，後到的那一筆會等
                # 前一筆 commit，然後 DO NOTHING——只有真正搶到的那一筆
                # 會拿到 RETURNING，才去建 owner 列。
                row = conn.execute(
                    "INSERT INTO browser_identities "
                    "(token, owner_id, issued_at, last_seen_at) "
                    "VALUES (%s, %s, %s, %s) "
                    "ON CONFLICT (token) DO NOTHING RETURNING owner_id",
                    (token, owner.owner_id, now, now)).fetchone()
                if row is not None:
                    conn.execute(
                        "INSERT INTO owners (owner_id, created_at, "
                        "last_activity_at, protected, is_synthetic) "
                        "VALUES (%s, %s, %s, %s, %s)",
                        (owner.owner_id, owner.created_at,
                         owner.last_activity_at, owner.protected,
                         owner.is_synthetic))
                    return owner.owner_id, True
                existing = conn.execute(
                    "SELECT owner_id FROM browser_identities WHERE token = %s",
                    (token,)).fetchone()
        return existing[0], False

    def owner_lifecycle_facts(self) -> list[OwnerLifecycleFacts]:
        with self._connect() as conn:
            rows = conn.execute(
                "SELECT o.owner_id, o.created_at, bi.last_seen, "
                "(EXISTS (SELECT 1 FROM scenarios s WHERE s.owner_id = o.owner_id) "
                " OR EXISTS (SELECT 1 FROM owner_settings st WHERE st.owner_id = o.owner_id) "
                " OR EXISTS (SELECT 1 FROM owner_credentials c WHERE c.owner_id = o.owner_id)) "
                "AS has_data, o.protected, o.role "
                "FROM owners o "
                "LEFT JOIN (SELECT owner_id, max(last_seen_at) AS last_seen "
                "           FROM browser_identities GROUP BY owner_id) bi "
                "  ON bi.owner_id = o.owner_id "
                "ORDER BY o.created_at, o.owner_id").fetchall()
        return [OwnerLifecycleFacts(owner_id=r[0], created_at=r[1],
                                    last_seen_at=r[2], has_data=r[3],
                                    protected=r[4], role=r[5])
                for r in rows]

    def rate_limit_consume(self, buckets: Sequence[RateLimitBucket]) -> int | None:
        if not buckets:
            return None
        # 依主鍵排序後逐列建立（不存在時 count=0）再逐列 `FOR UPDATE`：
        # 所有交易都用同一個順序拿鎖，重疊的 bucket 集合不會互相死結。
        order = sorted(range(len(buckets)), key=lambda i: (
            buckets[i].scope, buckets[i].key, buckets[i].window_seconds,
            buckets[i].window_start))
        with self._connect() as conn:
            with conn.transaction():
                counts: dict[int, int] = {}
                for i in order:
                    b = buckets[i]
                    pk = (b.scope, b.key, b.window_seconds, b.window_start)
                    conn.execute(
                        "INSERT INTO rate_limits (scope, key, window_seconds, "
                        "window_start, count) VALUES (%s, %s, %s, %s, 0) "
                        "ON CONFLICT (scope, key, window_seconds, window_start) "
                        "DO NOTHING", pk)
                    counts[i] = conn.execute(
                        "SELECT count FROM rate_limits WHERE scope = %s AND "
                        "key = %s AND window_seconds = %s AND window_start = %s "
                        "FOR UPDATE", pk).fetchone()[0]
                for i, b in enumerate(buckets):
                    if counts[i] >= b.limit:
                        return i
                for i in order:
                    b = buckets[i]
                    conn.execute(
                        "UPDATE rate_limits SET count = count + 1 WHERE scope = %s "
                        "AND key = %s AND window_seconds = %s AND window_start = %s",
                        (b.scope, b.key, b.window_seconds, b.window_start))
        return None

    def rate_limit_count(self, bucket: RateLimitBucket) -> int:
        with self._connect() as conn:
            row = conn.execute(
                "SELECT count FROM rate_limits WHERE scope = %s AND key = %s AND "
                "window_seconds = %s AND window_start = %s",
                (bucket.scope, bucket.key, bucket.window_seconds,
                 bucket.window_start)).fetchone()
        return row[0] if row else 0

    def purge_rate_limits(self, *, before_epoch: int) -> int:
        with self._connect() as conn:
            cur = conn.execute(
                "DELETE FROM rate_limits WHERE window_start + window_seconds < %s",
                (before_epoch,))
            return cur.rowcount

    def touch_browser_identity(self, token: str, *, now: str) -> bool:
        with self._connect() as conn:
            cur = conn.execute(
                "UPDATE browser_identities SET last_seen_at = %s "
                "WHERE token = %s", (now, token))
            return cur.rowcount > 0

    def touch_owner_activity(self, owner_id: str, *, now: str) -> None:
        with self._connect() as conn:
            conn.execute(
                "UPDATE owners SET last_activity_at = %s WHERE owner_id = %s",
                (now, owner_id))

    def set_owner_protected(self, owner_id: str, protected: bool) -> None:
        with self._connect() as conn:
            conn.execute(
                "UPDATE owners SET protected = %s WHERE owner_id = %s",
                (protected, owner_id))

    def list_owners(self) -> list[Owner]:
        with self._connect() as conn:
            rows = conn.execute(
                "SELECT owner_id, created_at, last_activity_at, protected, "
                "is_synthetic, role FROM owners "
                "ORDER BY created_at, owner_id").fetchall()
        return [Owner(owner_id=r[0], created_at=r[1], last_activity_at=r[2],
                      protected=r[3], is_synthetic=r[4], role=r[5]) for r in rows]

    def lock_owners(self, owner_ids: Sequence[str]) -> list[Owner]:
        with self._connect() as conn:
            rows = conn.execute(
                "SELECT owner_id, created_at, last_activity_at, protected, "
                "is_synthetic, role FROM owners WHERE owner_id = ANY(%s) "
                "ORDER BY owner_id FOR UPDATE", (list(owner_ids),)).fetchall()
        return [Owner(owner_id=r[0], created_at=r[1], last_activity_at=r[2],
                      protected=r[3], is_synthetic=r[4], role=r[5]) for r in rows]

    def list_protected_owners(self) -> list[Owner]:
        with self._connect() as conn:
            rows = conn.execute(
                "SELECT owner_id, created_at, last_activity_at, protected, "
                "is_synthetic, role FROM owners WHERE protected "
                "ORDER BY created_at, owner_id").fetchall()
        return [Owner(owner_id=r[0], created_at=r[1], last_activity_at=r[2],
                      protected=r[3], is_synthetic=r[4], role=r[5]) for r in rows]

    # ---------- Role session（AUTH-01／#308，三層角色模型） ----------

    def create_role_session(self, session: RoleSession) -> None:
        with self._connect() as conn:
            conn.execute(
                "INSERT INTO role_sessions (token, role, issued_at, "
                "revoked_at) VALUES (%s, %s, %s, %s)",
                (session.token, session.role, session.issued_at,
                 session.revoked_at))

    # ---------- Super User audit trail（PB-10／#301） ----------

    def append_audit_event(self, event: SuperUserAuditEvent) -> None:
        with self._connect() as conn:
            conn.execute(
                "INSERT INTO superuser_audit_log "
                "(event_id, ts, actor, action, target_owner_id, detail) "
                "VALUES (%s, %s, %s, %s, %s, %s)",
                (event.event_id, event.ts, event.actor, event.action,
                 event.target_owner_id, Jsonb(event.detail)))

    def add_feedback(self, feedback: Feedback) -> None:
        with self._connect() as conn:
            conn.execute(
                "INSERT INTO feedback (feedback_id, display_name, content, "
                "created_at, owner_id) VALUES (%s, %s, %s, %s, %s)",
                (feedback.feedback_id, feedback.display_name, feedback.content,
                 feedback.created_at, feedback.owner_id))

    def list_feedback(self, *, limit: int = 100) -> list[Feedback]:
        with self._connect() as conn:
            rows = conn.execute(
                "SELECT feedback_id, display_name, content, created_at, owner_id "
                "FROM feedback ORDER BY seq DESC LIMIT %s", (limit,)).fetchall()
        return [Feedback(feedback_id=r[0], display_name=r[1], content=r[2],
                         created_at=r[3], owner_id=r[4]) for r in rows]

    def list_audit_events(self, *, limit: int = 200) -> list[SuperUserAuditEvent]:
        with self._connect() as conn:
            rows = conn.execute(
                "SELECT event_id, ts, actor, action, target_owner_id, detail "
                "FROM superuser_audit_log ORDER BY seq DESC LIMIT %s",
                (limit,)).fetchall()
        return [SuperUserAuditEvent(event_id=r[0], ts=r[1], actor=r[2],
                                    action=r[3], target_owner_id=r[4],
                                    detail=r[5]) for r in rows]

    # ---------- 資料源設定與 credential（Settings／#124，owner 化 SCALE-13／#264） ----------

    def get_settings(self, *, owner: str) -> DataSourceSettings | None:
        owner = require_owner(owner)
        with self._connect() as conn:
            row = conn.execute(
                "SELECT settings, updated_at FROM owner_settings "
                "WHERE owner_id = %s", (owner,)).fetchone()
        return _settings_from_row(row, owner) if row is not None else None

    def save_settings(self, settings: DataSourceSettings) -> None:
        owner = require_owner(settings.owner_id)
        with self._connect() as conn:
            conn.execute(
                "INSERT INTO owner_settings (owner_id, settings, updated_at) "
                "VALUES (%s, %s, %s) "
                "ON CONFLICT (owner_id) DO UPDATE SET "
                "settings = EXCLUDED.settings, "
                "updated_at = EXCLUDED.updated_at",
                (owner, Jsonb(_settings_blob(settings)), settings.updated_at))

    def update_settings(self, owner, mutate):
        owner = require_owner(owner)
        with self._connect() as conn:
            with conn.transaction():
                # advisory lock 先排隊：從沒存過（還沒有列可鎖）的 owner 也一樣
                # 依序執行；交易結束自動釋放。
                conn.execute("SELECT pg_advisory_xact_lock(hashtextextended(%s, 0))",
                             (f"owner_settings:{owner}",))
                row = conn.execute(
                    "SELECT settings, updated_at FROM owner_settings "
                    "WHERE owner_id = %s FOR UPDATE", (owner,)).fetchone()
                updated = mutate(_settings_from_row(row, owner)
                                 if row is not None else None)
                if require_owner(updated.owner_id) != owner:
                    raise ValueError("update_settings 不能改寫成別的 owner")
                conn.execute(
                    "INSERT INTO owner_settings (owner_id, settings, updated_at) "
                    "VALUES (%s, %s, %s) "
                    "ON CONFLICT (owner_id) DO UPDATE SET "
                    "settings = EXCLUDED.settings, "
                    "updated_at = EXCLUDED.updated_at",
                    (owner, Jsonb(_settings_blob(updated)), updated.updated_at))
        return updated

    def get_credential(self, provider: str, *, owner: str) -> ProviderCredential | None:
        owner = require_owner(owner)
        with self._connect() as conn:
            row = conn.execute(
                "SELECT provider, token, updated_at FROM owner_credentials "
                "WHERE owner_id = %s AND provider = %s",
                (owner, provider)).fetchone()
        return ProviderCredential(*row, owner_id=owner) if row is not None else None

    def save_credential(self, cred: ProviderCredential) -> None:
        owner = require_owner(cred.owner_id)
        with self._connect() as conn:
            conn.execute(
                "INSERT INTO owner_credentials "
                "(owner_id, provider, token, updated_at) "
                "VALUES (%s, %s, %s, %s) "
                "ON CONFLICT (owner_id, provider) DO UPDATE SET "
                "token = EXCLUDED.token, updated_at = EXCLUDED.updated_at",
                (owner, cred.provider, cred.token, cred.updated_at))

    def delete_credential(self, provider: str, *, owner: str) -> bool:
        owner = require_owner(owner)
        with self._connect() as conn:
            cur = conn.execute(
                "DELETE FROM owner_credentials "
                "WHERE owner_id = %s AND provider = %s", (owner, provider))
            removed = cur.rowcount == 1   # 連線關閉前讀
            conn.execute(
                "DELETE FROM owner_verifications "
                "WHERE owner_id = %s AND provider = %s", (owner, provider))
            return removed

    def get_verification(self, provider: str, *, owner: str) -> ProviderVerification | None:
        owner = require_owner(owner)
        with self._connect() as conn:
            row = conn.execute(
                "SELECT provider, ok, reason, checked_at FROM "
                "owner_verifications WHERE owner_id = %s AND provider = %s",
                (owner, provider)).fetchone()
        return ProviderVerification(*row, owner_id=owner) if row is not None else None

    def save_verification(self, v: ProviderVerification) -> None:
        owner = require_owner(v.owner_id)
        with self._connect() as conn:
            conn.execute(
                "INSERT INTO owner_verifications "
                "(owner_id, provider, ok, reason, checked_at) "
                "VALUES (%s, %s, %s, %s, %s) "
                "ON CONFLICT (owner_id, provider) DO UPDATE SET "
                "ok = EXCLUDED.ok, reason = EXCLUDED.reason, "
                "checked_at = EXCLUDED.checked_at",
                (owner, v.provider, v.ok, v.reason, v.checked_at))

    def owner_settings_bundle(self, owner_id: str) -> OwnerSettingsBundle:
        with self._connect() as conn:
            settings = conn.execute(
                "SELECT settings, updated_at FROM owner_settings "
                "WHERE owner_id = %s", (owner_id,)).fetchone()
            creds = conn.execute(
                "SELECT provider, token, updated_at FROM owner_credentials "
                "WHERE owner_id = %s", (owner_id,)).fetchall()
            vers = conn.execute(
                "SELECT provider, ok, reason, checked_at FROM owner_verifications "
                "WHERE owner_id = %s", (owner_id,)).fetchall()
        return OwnerSettingsBundle(
            settings=_settings_from_row(settings, owner_id) if settings else None,
            credentials={r[0]: ProviderCredential(*r, owner_id=owner_id)
                         for r in creds},
            verifications={r[0]: ProviderVerification(*r, owner_id=owner_id)
                           for r in vers})

    def _present_tables(self, conn, tables) -> list[str]:
        return [t for t in tables
                if conn.execute("SELECT to_regclass(%s)", (t,)).fetchone()[0]
                is not None]

    def legacy_settings_bundle(self) -> OwnerSettingsBundle | None:
        with self._connect() as conn:
            present = set(self._present_tables(conn, LEGACY_SINGLETON_TABLES))
            if not present:
                return None
            settings = None
            if "data_source_settings" in present:
                row = conn.execute(
                    "SELECT settings, updated_at FROM data_source_settings "
                    "WHERE id = 1").fetchone()
                settings = _settings_from_row(row, None) if row else None
            creds = (conn.execute(
                "SELECT provider, token, updated_at FROM provider_credentials"
            ).fetchall() if "provider_credentials" in present else [])
            vers = (conn.execute(
                "SELECT provider, ok, reason, checked_at FROM provider_verifications"
            ).fetchall() if "provider_verifications" in present else [])
        return OwnerSettingsBundle(
            settings=settings,
            credentials={r[0]: ProviderCredential(*r) for r in creds},
            verifications={r[0]: ProviderVerification(*r) for r in vers})

    def adopt_legacy_settings(self, owner: str) -> dict[str, int]:
        owner = require_owner(owner)
        counts = {"settings": 0, "credentials": 0, "verifications": 0}
        legacy = self.legacy_settings_bundle()
        if legacy is None:
            return counts
        with self._connect() as conn:
            if legacy.settings is not None:
                counts["settings"] += conn.execute(
                    "INSERT INTO owner_settings (owner_id, settings, updated_at) "
                    "VALUES (%s, %s, %s) ON CONFLICT (owner_id) DO NOTHING",
                    (owner, Jsonb(_settings_blob(legacy.settings)),
                     legacy.settings.updated_at)).rowcount
            for cred in legacy.credentials.values():
                counts["credentials"] += conn.execute(
                    "INSERT INTO owner_credentials "
                    "(owner_id, provider, token, updated_at) "
                    "VALUES (%s, %s, %s, %s) "
                    "ON CONFLICT (owner_id, provider) DO NOTHING",
                    (owner, cred.provider, cred.token, cred.updated_at)).rowcount
            for v in legacy.verifications.values():
                counts["verifications"] += conn.execute(
                    "INSERT INTO owner_verifications "
                    "(owner_id, provider, ok, reason, checked_at) "
                    "VALUES (%s, %s, %s, %s, %s) "
                    "ON CONFLICT (owner_id, provider) DO NOTHING",
                    (owner, v.provider, v.ok, v.reason, v.checked_at)).rowcount
        return counts

    # ---------- 歷史 IV 觀測快取（#129，per-symbol） ----------

    def save_iv_observation(self, obs: IvObservation) -> None:
        with self._connect() as conn:
            conn.execute(
                "INSERT INTO iv_observations "
                "(symbol, observed_on, surface, fetched_at) "
                "VALUES (%s, %s, %s, %s) "
                "ON CONFLICT (symbol, observed_on) DO UPDATE "
                "SET surface = EXCLUDED.surface, "
                "fetched_at = EXCLUDED.fetched_at",
                (obs.symbol, obs.observed_on, Jsonb(obs.surface), obs.fetched_at))

    def iv_observation_dates(self, symbol: str) -> list[str]:
        """只選日期欄——backfill 要的是缺口，不是幾十天份的曲面。"""
        with self._connect() as conn:
            rows = conn.execute(
                "SELECT observed_on FROM iv_observations WHERE symbol = %s "
                "ORDER BY observed_on", (symbol,)).fetchall()
        return [r[0] for r in rows]

    def iv_observations(self, symbol: str) -> list[IvObservation]:
        with self._connect() as conn:
            rows = conn.execute(
                "SELECT symbol, observed_on, surface, fetched_at "
                "FROM iv_observations WHERE symbol = %s ORDER BY observed_on",
                (symbol,)).fetchall()
        return [IvObservation(*r) for r in rows]

    def get_iv_backfill_run(self, symbol: str) -> IvBackfillRun | None:
        with self._connect() as conn:
            row = conn.execute(
                "SELECT symbol, ran_on, outcome, note FROM iv_backfill_runs "
                "WHERE symbol = %s", (symbol,)).fetchone()
        return IvBackfillRun(*row) if row else None

    def save_iv_backfill_run(self, run: IvBackfillRun) -> None:
        with self._connect() as conn:
            conn.execute(
                "INSERT INTO iv_backfill_runs (symbol, ran_on, outcome, note) "
                "VALUES (%s, %s, %s, %s) "
                "ON CONFLICT (symbol) DO UPDATE SET ran_on = EXCLUDED.ran_on, "
                "outcome = EXCLUDED.outcome, note = EXCLUDED.note",
                (run.symbol, run.ran_on, run.outcome, run.note))

    # ---------- Exact-contract 歷史 IV 快取（HIVT-02／#153） ----------

    def get_contract_history(self, contract_symbol: str) -> ContractHistory | None:
        with self._connect() as conn:
            row = conn.execute(
                "SELECT contract_symbol, points, fetched_through, "
                "last_attempt_on, last_status, last_note "
                "FROM contract_iv_history WHERE contract_symbol = %s",
                (contract_symbol,)).fetchone()
        if row is None:
            return None
        # HIVR-04（#163）：`points` 現在是逐日 quote dict 的 JSONB 陣列
        # （不是舊版 `[date, iv]` 二元組陣列）——psycopg 把 JSON object
        # 讀回 Python dict，這裡原樣傳遞，不重新拆解成固定欄位。舊格式
        # 列（元素是 list 而非 dict）的辨識與「當 cache miss 重抓」由
        # 呼叫端（`api_app/main.py`）負責，storage 層不解讀形狀。
        points = tuple(row[1])
        return ContractHistory(contract_symbol=row[0], points=points,
                               fetched_through=row[2], last_attempt_on=row[3],
                               last_status=row[4], last_note=row[5])

    def save_contract_history(self, history: ContractHistory) -> None:
        with self._connect() as conn:
            conn.execute(
                "INSERT INTO contract_iv_history (contract_symbol, points, "
                "fetched_through, last_attempt_on, last_status, last_note) "
                "VALUES (%s, %s, %s, %s, %s, %s) "
                "ON CONFLICT (contract_symbol) DO UPDATE "
                "SET points = EXCLUDED.points, "
                "fetched_through = EXCLUDED.fetched_through, "
                "last_attempt_on = EXCLUDED.last_attempt_on, "
                "last_status = EXCLUDED.last_status, "
                "last_note = EXCLUDED.last_note",
                (history.contract_symbol, Jsonb(list(history.points)),
                 history.fetched_through, history.last_attempt_on,
                 history.last_status, history.last_note))

    # ---------- Application diagnostics（DG-02／#145） ----------

    def append_diagnostic(self, event: DiagnosticEvent) -> None:
        with self._connect() as conn:
            conn.execute(
                f"INSERT INTO diagnostics {_DIAGNOSTICS_INSERT_COLS} "
                "VALUES (%s, %s, %s, %s, %s, %s, %s, %s, %s, %s)",
                (event.event_id, event.correlation_id, event.ts,
                 event.subsystem, event.stage, event.severity,
                 event.user_facing, event.message,
                 Jsonb(event.context), event.owner_id))
            conn.execute(_DIAGNOSTICS_TRIM_SQL, (RETENTION_LIMIT,))

    def append_diagnostics(self, events: list[DiagnosticEvent]) -> None:
        """批次版（PERF-02／#178）：一次多列 INSERT，不是逐筆迴圈呼叫
        `append_diagnostic()`——政策（哪些 event 值得進資料庫）掛在
        `main.py` 呼叫端，這裡只負責把給定的清單一次寫完。trim-on-write
        插入後只跑一次，跟逐筆寫入「每筆各自跑一次」比較，兩者都是
        「只留全域最新 RETENTION_LIMIT 筆」，最終保留集合完全一致。"""
        if not events:
            return
        values_sql = ", ".join(
            ["(%s, %s, %s, %s, %s, %s, %s, %s, %s, %s)"] * len(events))
        params: list = []
        for event in events:
            params.extend([event.event_id, event.correlation_id, event.ts,
                          event.subsystem, event.stage, event.severity,
                          event.user_facing, event.message,
                          Jsonb(event.context), event.owner_id])
        with self._connect() as conn:
            conn.execute(
                f"INSERT INTO diagnostics {_DIAGNOSTICS_INSERT_COLS} "
                f"VALUES {values_sql}", params)
            conn.execute(_DIAGNOSTICS_TRIM_SQL, (RETENTION_LIMIT,))

    def list_diagnostics(self, *, limit: int = 50,
                         owner: str) -> list[DiagnosticEvent]:
        owner = require_owner(owner)
        with self._connect() as conn:
            rows = conn.execute(
                "SELECT event_id, correlation_id, ts, subsystem, stage, "
                "severity, user_facing, message, context, owner_id "
                "FROM diagnostics WHERE owner_id = %s "
                "ORDER BY seq DESC LIMIT %s",
                (owner, limit)).fetchall()
        # `user_facing`（r[6]）為 NULL 只會發生在遷移前寫入的舊列——套用
        # 跟 `diagnostics.emit()` 完全相同的預設規則補值，讀回的行為因此
        # 對新舊列一致，不會讓查詢端還要另外處理 NULL。`owner_id`（r[9]）
        # 為 NULL 則原樣穿透——不像 `user_facing` 有個明確的推導規則，
        # `None` 本身就是這個欄位合法、穩定的值（見 `DiagnosticEvent`
        # 欄位註解）。
        return [DiagnosticEvent(
            event_id=r[0], correlation_id=r[1], ts=r[2], subsystem=r[3],
            stage=r[4], severity=r[5],
            user_facing=r[6] if r[6] is not None else r[5] in ("warning", "error"),
            message=r[7], context=r[8], owner_id=r[9]) for r in rows]

    def clear_diagnostics(self, *, owner: str) -> int:
        owner = require_owner(owner)
        with self._connect() as conn:
            n = conn.execute(
                "SELECT COUNT(*) FROM diagnostics WHERE owner_id = %s",
                (owner,)).fetchone()[0]
            conn.execute("DELETE FROM diagnostics WHERE owner_id = %s", (owner,))
        return n

    # ---------- Ownership A-1 Expand（SCALE-06／#256） ----------

    def backfill_missing_owner_ids(self, owner_id: str) -> dict[str, int]:
        """5 張 row-scoped 表各自一條 `UPDATE ... WHERE owner_id IS
        NULL`——條件式 WHERE 讓重跑天然冪等（第二次呼叫全部回 0），
        `cur.rowcount` 直接就是「這次真的補了幾筆」，不需要另外
        SELECT COUNT 再 UPDATE 兩趟。SW-12（#342）：原本第 6 張表
        `narrow_history` 隨 Spread 淨成本走勢功能整個退休一併移除。"""
        tables = ("scenarios", "results", "snapshots", "events",
                 "diagnostics")
        counts: dict[str, int] = {}
        with self._connect() as conn:
            for table in tables:
                cur = conn.execute(
                    f"UPDATE {table} SET owner_id = %s "
                    "WHERE owner_id IS NULL", (owner_id,))
                counts[table] = cur.rowcount
        return counts

    # ---------- Ownership A-1 Contract（SCALE-13／#264） ----------

    def owner_id_null_counts(self) -> dict[str, int]:
        # 5＝SCALE-06 原始 row-scoped 表，`narrow_history` 刻意不算在
        # 這 5+3 裡（見 Protocol docstring）。3 張新表的 `owner_id` 是
        # PK 一部分，天生 NOT NULL——仍真的下 SQL 查一次而非直接寫死
        # 0，讓這個方法本身就是可信的結構性核對，不是假設。
        tables = ("scenarios", "results", "snapshots", "events",
                 "diagnostics", "owner_settings", "owner_credentials",
                 "owner_verifications")
        counts: dict[str, int] = {}
        with self._connect() as conn:
            for table in tables:
                row = conn.execute(
                    f"SELECT COUNT(*) FROM {table} "
                    "WHERE owner_id IS NULL").fetchone()
                counts[table] = row[0]
        return counts

    # ---------- S0 最小可觀測性（SCALE-08／#258） ----------

    def record_metric(self, metric: str, bucket: str, *, source: str = "",
                      symbol: str = "", count: int = 0,
                      amount: float = 0.0) -> None:
        with self._connect() as conn:
            conn.execute(
                "INSERT INTO operational_metrics "
                "(metric, bucket, source, symbol, count, total, max_value) "
                "VALUES (%s, %s, %s, %s, %s, %s, %s) "
                "ON CONFLICT (metric, bucket, source, symbol) DO UPDATE "
                "SET count = operational_metrics.count + EXCLUDED.count, "
                "total = operational_metrics.total + EXCLUDED.total, "
                "max_value = GREATEST(operational_metrics.max_value, "
                "EXCLUDED.max_value)",
                (metric, bucket, source, symbol, count, amount, amount))
            # trim-on-write：同一個 metric 底下比 retention 窗更舊的桶
            # 整批清掉，讓這張表 bounded（AC-3）。
            conn.execute(
                "DELETE FROM operational_metrics "
                "WHERE metric = %s AND bucket < %s",
                (metric, retention_cutoff(bucket)))

    def metric_summary(self) -> list[MetricEntry]:
        with self._connect() as conn:
            rows = conn.execute(
                "SELECT metric, bucket, source, symbol, count, total, "
                "max_value FROM operational_metrics").fetchall()
        return [MetricEntry(*r) for r in rows]

    def metric_total(self, metric: str, bucket: str) -> int:
        with self._connect() as conn:
            row = conn.execute(
                "SELECT COALESCE(SUM(count), 0) FROM operational_metrics "
                "WHERE metric = %s AND bucket = %s",
                (metric, bucket)).fetchone()
        return int(row[0]) if row is not None else 0

    def table_size_metrics(self) -> dict:
        # `table`／`size_col` 只會是下面 `_stats()` 兩次呼叫寫死的字面
        # 值（`"results"`／`"view"`、`"snapshots"`／`"snapshot"`）——不是
        # 外部輸入，f-string 拼接安全（比照 `backfill_missing_owner_
        # ids()` 對固定表名清單的既有慣例）。
        def _stats(table: str, size_col: str) -> dict:
            with self._connect() as conn:
                row = conn.execute(
                    f"SELECT COUNT(*), pg_total_relation_size(%s), "
                    f"AVG(pg_column_size({size_col})), "
                    f"MAX(pg_column_size({size_col})) FROM {table}",
                    (table,)).fetchone()
            row_count = row[0]
            return {"row_count": row_count,
                   "total_bytes": row[1],
                   "avg_row_bytes": float(row[2]) if row[2] is not None else None,
                   "max_row_bytes": row[3]}

        return {"results": _stats("results", "view"),
               "snapshots": _stats("snapshots", "snapshot")}

    def scenario_count_total(self) -> int:
        with self._connect() as conn:
            row = conn.execute("SELECT COUNT(*) FROM scenarios").fetchone()
        return row[0]

    # ---------- 資料生命週期 retention（CLAUDE-DB-HYGIENE-002） ----------

    def snapshot_timestamps(self, scenario_id: str, *, owner: str) -> list[str]:
        owner = require_owner(owner)
        with self._connect() as conn:
            rows = conn.execute(
                "SELECT analyzed_at FROM snapshots "
                "WHERE scenario_id = %s AND owner_id = %s ORDER BY analyzed_at",
                (scenario_id, owner)).fetchall()
        return [r[0] for r in rows]

    # 「歷史份」快照：扣掉每個劇本最新那一份、以及 current_results 指到的
    # 那一份之後，依新到舊編號（`hrn` 從 1 起算）。
    _HISTORICAL_SNAPSHOTS_CTE = (
        "WITH ranked AS ("
        "  SELECT s.scenario_id, s.analyzed_at,"
        "         ROW_NUMBER() OVER (PARTITION BY s.scenario_id"
        "                            ORDER BY s.analyzed_at DESC) AS rn,"
        "         (cr.analyzed_at = s.analyzed_at) IS TRUE AS is_current"
        "  FROM snapshots s"
        "  LEFT JOIN current_results cr ON cr.scenario_id = s.scenario_id"
        "), hist AS ("
        "  SELECT scenario_id, analyzed_at,"
        "         ROW_NUMBER() OVER (PARTITION BY scenario_id"
        "                            ORDER BY analyzed_at DESC) AS hrn"
        "  FROM ranked WHERE rn > 1 AND NOT is_current"
        ") ")

    def purge_snapshots(self, *, historical_since: str, max_historical: int,
                        dry_run: bool = False) -> int:
        params = (max_historical, historical_since)
        with self._connect() as conn:
            if dry_run:
                return conn.execute(
                    self._HISTORICAL_SNAPSHOTS_CTE +
                    "SELECT COUNT(*) FROM hist WHERE hrn > %s OR analyzed_at < %s",
                    params).fetchone()[0]
            return conn.execute(
                self._HISTORICAL_SNAPSHOTS_CTE +
                "DELETE FROM snapshots s USING hist h "
                "WHERE s.scenario_id = h.scenario_id "
                "AND s.analyzed_at = h.analyzed_at "
                "AND (h.hrn > %s OR h.analyzed_at < %s)", params).rowcount

    _FACT_COMPLETE_SQL = (
        "resolved_params IS NOT NULL AND requested_strategies IS NOT NULL "
        "AND engine_version IS NOT NULL AND view_schema_version IS NOT NULL "
        "AND history_replay_version IS NOT NULL AND snapshot_source IS NOT NULL")

    def result_view_stats(self) -> dict[str, int]:
        with self._connect() as conn:
            row = conn.execute(
                "SELECT COUNT(*), COUNT(*) FILTER (WHERE "
                + self._FACT_COMPLETE_SQL +
                ") FROM results WHERE view IS NOT NULL").fetchone()
        return {"with_view": row[0], "missing_fact_context": row[0] - row[1],
                "clearable": row[1]}

    def clear_historical_result_views(self, *, dry_run: bool = False) -> int:
        where = "view IS NOT NULL AND " + self._FACT_COMPLETE_SQL
        with self._connect() as conn:
            if dry_run:
                return conn.execute(
                    f"SELECT COUNT(*) FROM results WHERE {where}").fetchone()[0]
            return conn.execute(
                f"UPDATE results SET view = NULL WHERE {where}").rowcount

    def _purge(self, table: str, where: str, params: tuple,
               dry_run: bool) -> int:
        # `table`／`where` 只會是下面幾個 method 寫死的字面值，不是外部輸入。
        with self._connect() as conn:
            if dry_run:
                return conn.execute(f"SELECT COUNT(*) FROM {table} WHERE {where}",
                                    params).fetchone()[0]
            return conn.execute(f"DELETE FROM {table} WHERE {where}",
                                params).rowcount

    def purge_role_sessions(self, *, revoked_before: str, issued_before: str,
                            dry_run: bool = False) -> int:
        return self._purge(
            "role_sessions",
            "(revoked_at IS NOT NULL AND revoked_at < %s) OR issued_at < %s",
            (revoked_before, issued_before), dry_run)

    def purge_audit_events(self, *, before: str, dry_run: bool = False) -> int:
        return self._purge("superuser_audit_log", "ts < %s", (before,), dry_run)

    def purge_events(self, *, before: str, dry_run: bool = False) -> int:
        return self._purge("events", "ts < %s", (before,), dry_run)

    def retired_tables_present(self) -> list[str]:
        with self._connect() as conn:
            return self._present_tables(conn, RETIRED_TABLES)

    def drop_retired_tables(self, tables: Sequence[str]) -> list[str]:
        unknown = set(tables) - set(RETIRED_TABLES)
        if unknown:
            raise ValueError(f"不是已退役的表：{sorted(unknown)}")
        with self._connect() as conn:
            present = self._present_tables(
                conn, [t for t in RETIRED_TABLES if t in tables])
            for table in present:
                conn.execute(f"DROP TABLE {table}")
        return present
