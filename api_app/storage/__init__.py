"""儲存層的 port（介面）與領域型別（V2／#50）。

語意沿用既有工作區概念：劇本 CRUD、封存＝軟刪除（紀錄保留）、每次
刷新落下一份完整結果、事件為 append-only 紀錄。實作可替換——測試用
記憶體假體（`memory.py`），正式用 Neon Postgres（`postgres.py`）。

時間一律由呼叫端傳入 ISO 字串，儲存層零 wall-clock（沿用
`option_chaser/store.py` 的既有原則，測試才有決定性）。
"""
from __future__ import annotations

import hashlib
from contextlib import AbstractContextManager
from dataclasses import dataclass, replace
from typing import Callable, Mapping, Protocol, Sequence

from ..diagnostics import DiagnosticEvent


# ---------- IRI-04：身分墓碑（identity tombstones） ----------
#
# 憑證被我們自己作廢時（retention 清理、使用者自刪、SA 刪除、Beta Reset、
# 登入時併入主帳號、登入輪替、登出）留下 `sha256(token) → 原因`。它只服務
# 一件事：之後再收到一顆形狀合法、伺服器卻不認得的 token 時，分得出
# 「這個瀏覽器以前有過身分、被作廢了」（`unknown`，要鑄一顆全新的憑證，
# 不沿用舊顆）與「前端第一次來自己產生、還沒綁定的 token」（`none`，照舊
# 原樣綁定——跨分頁共用同一顆才能靠 PK 保證只建一個 owner）。不存明文
# token、不存 owner_id；只存 hash、原因與時間。
IDENTITY_TOMBSTONE_REASONS = (
    "retention_expired",    # 匿名 owner 180＋7 天沒有任何有效憑證回訪
    "empty_owner_cleanup",  # 沒有劇本／設定／credential 的 owner 1 天沒回訪
    "self_deleted",         # 使用者自己按「刪除我的資料」
    "admin_deleted",        # Super Admin 單筆／批次刪除
    "beta_reset",           # Super Admin Beta Reset
    "absorbed_into_main",   # 匿名裝置登入主帳號，資料併入、舊憑證作廢
    "rotated",              # 主帳號裝置重新登入，舊憑證輪替
    "logged_out",           # 主帳號裝置重設為 Normal（登出）
    "deleted",              # 其他（直接呼叫 storage 原語、腳本）
)


class RevokedCredential(Exception):
    """TOKEN-REPLAY-FIX-001：企圖把一顆**已作廢**（有墓碑）的 token 綁到 owner。
    撤銷就是死——兩個後端的 `claim_browser_token()`／`add_browser_identity()`
    在同一交易內先查墓碑，命中就拋這個例外，絕不 insert。"""


def identity_token_hash(token: str) -> str:
    """墓碑的 key：token 的 SHA-256 hex。墓碑表裡永遠不出現明文 token。"""
    return hashlib.sha256(token.encode("utf-8")).hexdigest()


def require_tombstone_reason(reason: str) -> str:
    """兩個後端寫墓碑前都經過這裡：原因必須是 `IDENTITY_TOMBSTONE_REASONS`
    之一——它是指標的維度與日後前端提示的依據，不接受自由字串。"""
    if reason not in IDENTITY_TOMBSTONE_REASONS:
        raise ValueError(f"不是已定義的身分墓碑原因：{reason!r}")
    return reason


@dataclass(frozen=True)
class Scenario:
    id: str
    symbol: str
    direction: str            # "bullish" | "bearish"
    target_price: float
    target_month: str         # YYYY-MM
    notes: str
    strategies: tuple[str, ...]
    created_at: str           # ISO 8601
    archived_at: str | None = None   # 非 None ＝ 已封存（軟刪除）
    # V7（#55）劇本區間兩端，選填。既有劇本讀回來是 None，行為不變。
    best_price: float | None = None
    worst_price: float | None = None
    # SCALE-06（#256，Scaling Foundation Ownership A-1 Expand）：資料
    # boundary 用的 owner 標記——**不是** authentication／privacy
    # （那是 out-of-scope 的 A-2）。今天固定解析成同一個 solo-owner
    # 值（`api_app.identity.default_identity_resolver()`），純加法、
    # nullable：既有部署的舊列讀回來是 `None`，
    # `Storage.backfill_missing_owner_ids()` 負責補齊。本票**不**在任何
    # 查詢路徑套用過濾（那是 SCALE-11 的範圍）。
    owner_id: str | None = None
    # V3.1-T12（#433）：從機會存成劇本時的**原始推薦**（策略、各腿、到期日、收益率、目標價、共識
    # 版本、報價與分析時間）。唯讀、永久獨立保存：重新分析或修改劇本條件都不會覆蓋它
    # （`update_scenario` 不寫這個欄位）。一般建立的劇本是 None。
    origin: dict | None = None

    def archived(self, ts: str) -> "Scenario":
        return replace(self, archived_at=ts)

    def restored(self) -> "Scenario":
        return replace(self, archived_at=None)


@dataclass(frozen=True)
class ResultRecord:
    scenario_id: str
    analyzed_at: str          # ISO 8601（＝快照的 fetched_at）
    # store.serialize_result 的完整 view dict。SCALE-16（#267，Stage
    # 1-5）起可為 `None`——這個型別現在同時服務兩種用途：historical
    # fact ledger（`results` 表，append-only，`view` 永遠是 `None`，
    # 完整 payload 不再永久累積）與 current full-view materialization
    # （`current_results` 表，`view` 永遠是完整 dict，覆寫更新）。
    # 呼叫端從欄位本身分不出這一列來自哪張表——分不出來是刻意的：
    # `ResultRecord` 只是共用的列形狀，「這是哪一種」完全由呼叫的是
    # `save_result()`（ledger）還是 `save_current_result()`（current）
    # 決定，型別本身不記錄這個維度。
    view: dict | None
    # baseline 期最高收益率（`store.best_return(view)`）。存成獨立欄位而
    # 不是每次從 view 現算：劇本清單只要這一個數字，卻得為此把整份 view
    # 撈回來。規則仍只有一份（引擎的純函式），這裡只是它的落盤結果。
    best_return: float | None = None
    # 代表候選的完整身分（`store.representative_candidate(view)`，
    # MVP-v2／#77、#78）：策略、各腿履約價與權別、實際到期日。與
    # `best_return` 同一個模式——規則只有一份，這裡只是落盤結果。形狀
    # 不假設腿數固定（單腳與價差共用），保留未來策略種類增加時不必
    # 改 schema 的空間。
    representative_candidate: dict | None = None
    # 這次分析當下的標的現價（`store.spot(view)`）。與 `best_return`／
    # `representative_candidate` 同一個模式：清單卡片只要這一個數字，
    # 不該為它把整份 view 撈回來。
    spot: float | None = None
    # T07（#224，Initial V2）：每個 strategy family 各自的代表候選與
    # 最高報酬（`store.representative_candidates_by_family(view)`）。
    # Owner 裁示的「B 儲存＋A 顯示」——顯示面本輪仍只用上面的 scalar
    # 冠軍（跨 family），這份 map 純粹是額外落盤、供日後若要改成逐
    # family 顯示時零遷移可切換。鍵是 family 代碼（`"single-leg"`／
    # `"vertical-spread"`／`"butterfly"`），值與 `representative_
    # candidate` 同一種形狀（`{strategy, legs, expiry, baseline_
    # return}`）。純加法，預設 `None`——舊結果紀錄讀回來時這裡是
    # `None`；寫入端（`_refresh_and_save()`）在純函式回傳空 dict（沒有
    # baseline 期可比）時也一併落成 `None`，與 `representative_
    # candidate` 的既有慣例一致——這個欄位本來就只用 `None` 表達
    # 「沒有東西可顯示」，不新增第二種空值語意。
    per_family: dict | None = None
    # T10（#227，Initial V2）：最近一次分析當下算出的 family 可選／
    # 不可選 verdict（`store._family_eligibility_map()` 的輸出，鍵是
    # family 代碼）。與 `per_family` 同一個模式（額外落盤、供編輯表單
    # 讀取），差別是這個真的被本票的前端消費——編輯表單要顯示「這個
    # family 現在為什麼不可選」，不該為此把整份 view 撈回來。
    family_eligibility: dict | None = None
    # SCALE-01（#252，Scaling Foundation Stage 1-0）：以下 6 個欄位是
    # 這一列歷史 fact 「重建能力」真正所需、目前寄生在 `view` 內部的
    # 估值輸入與 provenance，獨立持久化成一等公民欄位——`view` 本身
    # 完全不變，這幾個欄位只是它們的**複本**（見
    # `option_chaser.store.historical_fact_context()`，唯一算出這些
    # 值的地方，新寫入與既有資料 backfill 共用同一份邏輯）。全部
    # 先 nullable：既有部署的舊列讀回來是 `None`，backfill 腳本負責
    # 把它們補齊，讀取端在 backfill 完成前必須容忍 `None`。
    #
    # 這些欄位存在的唯一理由是讓未來的 storage 瘦身（例如 SCALE-16
    # 停止永久保存完整 `view`）不會把「回答這個歷史時刻當時發生了
    # 什麼」的能力一併砍掉——它們本身**不是**給一般讀取路徑用的（那些
    # 路徑今天仍然讀 `view`），而是給未來的 candidate-specific
    # historical resolver（SCALE-09）當輸入。
    resolved_params: dict | None = None
    requested_strategies: tuple[str, ...] | None = None
    engine_version: str | None = None
    view_schema_version: int | None = None
    history_replay_version: int | None = None
    # `analyzed_at` 本身就是快照的 `fetched_at`（見上方欄位註解：
    # 「＝快照的 fetched_at」），provenance 的「fetched_at」半邊因此
    # 不需要另開欄位；`snapshot_source` 補上另外半邊（資料源，
    # `"cboe"`／`"yfinance"`——`view["meta"]["source"]`），`/code-review`
    # Spec 軸抓到的真缺口：原本 5 個欄位漏了這一項，provenance 只有
    # rate/q 那一半（藏在 `resolved_params` 裡）、沒有快照本身的
    # 資料源，仍得解析 `view` 才查得到，牴觸 AC-1。
    snapshot_source: str | None = None
    # SCALE-06（#256，Ownership A-1 Expand）：與 `Scenario.owner_id`
    # 同一個模式——資料 boundary 標記，非 privacy，nullable，本票不
    # 加任何查詢過濾。
    owner_id: str | None = None


@dataclass(frozen=True)
class ResultFactContext:
    """SCALE-01（#252）：`ResultRecord` 上述歷史 fact 欄位的**窄查詢
    投影**——刻意不含 `view`（也不含 `best_return`／
    `representative_candidate` 等其餘既有欄位），滿足 AC-1「用一個窄
    查詢取得完整 resolved params、analysis context、provenance、
    engine/schema/replay version，不解析 view」：Postgres adapter 的
    對應 SQL 從一開始就不 SELECT `view` 欄位，不是「查了再丟棄」。"""
    scenario_id: str
    analyzed_at: str
    resolved_params: dict | None
    requested_strategies: tuple[str, ...] | None
    engine_version: str | None
    view_schema_version: int | None
    history_replay_version: int | None
    snapshot_source: str | None


@dataclass(frozen=True)
class ResultSummary:
    """劇本清單卡片要的欄位——不含 view。"""
    analyzed_at: str
    best_return: float | None
    representative_candidate: dict | None = None
    spot: float | None = None
    # T07（#224，Initial V2）：與 `ResultRecord.per_family` 同一個模式，
    # 供清單卡片讀取——本輪 UI 尚未消費它（顯示面仍是單一冠軍），
    # 純粹型別同步／落盤攜帶。
    per_family: dict | None = None
    # T10（#227，Initial V2）：與 `ResultRecord.family_eligibility`
    # 同一個模式——編輯表單開啟時讀這裡，不打 detail 端點。
    family_eligibility: dict | None = None
    # V3.1-T0（#430）：產生這份結果時的輸入（`ResultRecord` 同名欄位的複本）——
    # 清單判斷「待重新分析」（`refresh_rules.analysis_state()`）用，不必為此把
    # 整份 view 撈回來。舊列讀回是 `None`＝視為目前有效。
    resolved_params: dict | None = None
    requested_strategies: tuple[str, ...] | None = None


@dataclass(frozen=True)
class RateCacheEntry:
    """利率曲線快取的一筆狀態（#67）——單一一筆、每次寫入即覆蓋，跨
    serverless 呼叫共用同一條曲線，也是 `/api/health` 運維診斷的資料
    來源。`curve` 是 `option_chaser.ratecurve.curve_to_dict()` 的輸出、
    目前沒有堪用曲線時為 `None`（見 `api_app.rate_cache` 的緊急備援窗
    邏輯——抓取失敗但舊曲線還沒過期時會沿用它，`curve` 因此不是簡單
    對應「這次嘗試有沒有成功」）；`note` 說明 `curve` 這個值的來龍去脈
    （成功來源與日期，或沿用舊曲線的原因，或純粹失敗的原因）。

    `last_success_at` 獨立於以上兩者：只在**真正成功**時前進，之後無論
    連續失敗多少次、或失敗久到超過緊急備援窗（`curve` 因此變回
    `None`），這個時間戳都不會被覆蓋掉——`/api/health` 靠它回答「最後
    一次成功取得利率曲線是什麼時候」，不會因為最近剛好在失敗就答不
    出來。

    `market_day`：同一市場日內只成功抓取一次的判準（利率一天內不會
    劇烈變動，沒必要每次刷新都重打來源）。存的是**呼叫端傳入的
    `today`**（`option_chaser.data.snapshot.snapshot_today()`，紐約
    曆日），不是 `fetched_at` 的日期部分——兩者時區不同（`fetched_at`
    是 UTC wall-clock），午夜前後直接切 `fetched_at` 的日期會跟「今天
    是哪個市場日」對不起來。只在**真正成功直接抓到**時前進；沿用
    緊急備援窗舊曲線那個分支不算，維持舊值，好讓當天稍後的呼叫仍會
    再次嘗試（同一市場日內的失敗重試節奏交給 `attempted_day`＋
    `_FAILURE_MAX_AGE` 短窗，見下）。

    `attempted_day`：**不論成功或失敗**、每次寫入都蓋成當次的
    `today`——跟 `market_day` 不同，這個欄位不代表「上次成功是哪天」，
    只代表「上次真的問過底層來源是哪個市場日」。存在的理由：短窗內
    避免同一輪刷新的 N 個劇本把同一個失敗中的來源打好幾次，這個
    dedup 判準只能用 `fetched_at` 的時間差（`market_day` 只在成功時
    前進，失敗／沿用舊曲線時查不到「今天」）；但單看時間差在市場日
    剛好跨過午夜的那幾分鐘會誤把「昨天的紀錄」當「今天也還新鮮」而
    沿用，`attempted_day` 就是用來擋這個邊界情況——時間差夠短
    **而且**是同一個市場日的嘗試，才算數。"""
    fetched_at: str          # 這筆狀態寫入的時間（ISO），不是曲線本身的日期
    curve: dict | None
    note: str
    last_success_at: str | None = None
    market_day: str | None = None
    attempted_day: str | None = None


@dataclass(frozen=True)
class DividendCacheEntry:
    """股利／配息資料快取的一筆狀態，**per-symbol**（#123）——與
    `RateCacheEntry` 的差異：q 是標的的性質，不是全站單一值，因此鍵是
    symbol 而非固定單一筆。欄位語意逐一對應 `RateCacheEntry`（同一套
    三態快取設計），差異只在：

    - `history` 存的是 `option_chaser.dividends.history_to_dict()` 的
      輸出（金額清單＋as_of），**不是算好的 q**——q 是比例，分母會隨
      每次分析的快照 spot 變動，快取比例會把一個過期的價格基準凍結
      進去（研究文件 `dividend-yield-source-selection.md` §7.5／§9
      第 5 點）。
    - 陳舊備援窗是 90 天而非利率的 7 天（同文件 §9：分配是月頻事件，
      7 天窗會讓一次短暫斷線就把使用者踢回 q=0 這個已知會印 +81% 的
      狀態）。
    """
    symbol: str
    fetched_at: str          # 這筆狀態寫入的時間（ISO），不是資料本身的日期
    history: dict | None
    note: str
    last_success_at: str | None = None
    market_day: str | None = None
    attempted_day: str | None = None


@dataclass(frozen=True)
class ConsensusSnapshotRecord:
    """分析師共識快取的一筆（OS-03／#392）：某 symbol 在某美東交易日
    `as_of` 由資料來源 `source` 算出的 Consensus Snapshot。**全站共用、
    不含 owner**——同一檔股票的共識不因人而異。

    每個 (symbol, as_of) 一筆；同一天重算覆蓋，跨天累積成 point-in-time
    稽核紀錄（保存年限待 #385/#386，本輪不修剪）。`snapshot` 是
    `api_app.consensus_cache.snapshot_to_dict()` 的輸出（Decimal 存成
    字串，不失精度）。`is_fixture` 為真代表這筆來自測試用固定資料，
    畫面必須標示「測試資料，非真實市場資料」。"""
    symbol: str
    as_of: str               # YYYY-MM-DD（美東交易日）
    source: str
    is_fixture: bool
    snapshot: dict
    computed_at: str
    # V3.1-T14（#435）：唯一、不可覆寫的共識快照識別碼——同一天手動刷新多次是不同版本，已發布結果、
    # 未完成掃描與已保存劇本都以它指向實際使用的那一版。`None`＝由儲存層產生。
    snapshot_id: str | None = None


@dataclass(frozen=True)
class ConsensusVersionRef:
    """一個共識版本的**識別資訊**（不含快照 JSON）：`latest_consensus_versions()` 的回傳，給「只需要知道最新版本是哪一個」的
    呼叫端用（DB-01／#469）——排行榜判斷「有沒有比已發布版本更新的版本」，不必把每檔約 3.5 KB 的快照整份讀回來。"""
    symbol: str
    snapshot_id: str
    as_of: str
    computed_at: str


@dataclass(frozen=True)
class ConsensusDetailRecord:
    """個股共識明細（LIVE-T2／#399）：某 symbol 最新一次成功更新時的有效集合
    （券商、原始／分割換算後目標價、發布日）與每月歷史序列（每個取樣點的人數、
    平均、標準差、D、是否合格與原因）。**全站共用、不含 owner**。

    每個 symbol 只留最新一筆（同一次更新與 `ConsensusSnapshotRecord` 一起寫，
    `as_of`／`source` 相同）；不跨天累積——每日的 point-in-time 稽核紀錄是
    consensus_snapshots（含合格歷史點），明細大小因此以母體大小為上限。
    `detail` 是 `api_app.consensus_cache.detail_to_dict()` 的輸出（Decimal
    存字串）。"""
    symbol: str
    as_of: str               # YYYY-MM-DD（美東交易日）
    source: str
    detail: dict
    computed_at: str
    snapshot_id: str | None = None      # 與同一次計算的 Snapshot 相同（#435）


@dataclass(frozen=True)
class ConsensusVersionInfo:
    """一個共識版本（`snapshot_id`）在版本表裡的清冊（V3.5 FINAL-B5／#463 版本修剪用）：快照與明細共用同一個 id，
    兩邊各自可能缺一（`has_snapshot`／`has_detail`）；位元組是資料庫實際儲存大小（壓縮後的 JSON 欄位）。"""
    snapshot_id: str
    symbol: str
    as_of: str
    source: str
    computed_at: str
    snapshot_bytes: int
    detail_bytes: int
    has_snapshot: bool = True
    has_detail: bool = True


@dataclass(frozen=True)
class AnalystEventRow:
    """分析師**原始事件**的一個版本（V3.1-T15／#436，FINAL-B1）。

    身分＝(symbol, firm_norm, event_date, content_hash)：`firm_norm` 只做大小寫／空白正規化（**不套別名表**，
    所以別名表改版不會改變事件身分）；`content_hash` 涵蓋會影響計算的欄位。值都存**原始未換算**的字串
    （目標價是 `Decimal` 的字串），分割換算只在計算時做。`firm_key`／`alias_version` 是衍生值（隨別名表重算）。
    同一個 (symbol, firm_norm, event_date) 內容改變＝上游修訂：舊版本標 `superseded_at`、不刪除；新版本 `revision_of` 指向被取代的版本。
    事件從上游窗口消失時**保留**（只有 `last_seen_at` 停止更新）。"""
    symbol: str
    firm_norm: str
    event_date: str                     # 美東日 ISO
    content_hash: str
    firm_raw: str
    firm_key: str
    alias_version: str
    action: str | None
    target_price: str | None
    prior_target: str | None
    split_adjusted_through: str | None
    source: str
    first_seen_at: str
    last_seen_at: str
    superseded_at: str | None = None
    revision_of: str | None = None


@dataclass(frozen=True)
class ConsensusRefreshState:
    """每個 symbol 最後一次向分析師資料來源嘗試的狀態（OS-03／#392）。

    `attempted_day` 是「同一交易日最多抓一次上游」的依據，也是每日 cron
    的進度游標（最久沒嘗試的先跑，跑不完的下次接續）。`error` 非 `None`
    代表那次失敗——上一份成功的 Snapshot 原樣保留。

    LIVE-T3（#398）新增三欄（只新增；舊列讀回預設值）：
    - `attempts`：`attempted_day` 這一天已經打了幾次上游（含成功那次）——
      失敗的重試上限依它判斷，換日歸零重算。
    - `next_retry_at`：失敗後最早可以再試的時間（ISO UTC；冷卻、429
      `Retry-After`、重試用完時＝下一個美東日零時）。成功時為 `None`。
    - `last_success_at`：最後一次成功的時間（ISO UTC），失敗時沿用。"""
    symbol: str
    source: str
    attempted_day: str       # YYYY-MM-DD（美東）
    attempted_at: str        # ISO UTC
    error: str | None = None
    attempts: int = 1
    next_retry_at: str | None = None
    last_success_at: str | None = None


@dataclass(frozen=True)
class JobRun:
    """一次動作的執行紀錄（V3.1-T5／#422）：每次手動單筆、手動全部（含掃描的
    每個批次）、缺失補齊各一列。沒有人操作時沒有任何一列——這就是「系統沒有
    自動抓市場資料」的證據。全站共用、不含 owner 或任何使用者資料。

    `cpu_seconds` 是程式自己量的 `time.process_time()`，**不是** Vercel 計費的
    Active CPU（兩者的換算要靠 Owner 讀後台對帳，見 docs/job-runs.md）。
    `reserved_cpu`：動作還在跑的時候先預留的預估成本——並行請求靠它在預算
    只剩一個單位時只放行一個。`cpu_over_budget`：放行後實際超出預算的部分
    （單檔成本容忍），必須記錄。"""
    run_id: str
    job: str                       # consensus_refresh | option_analysis | scenario_refresh
    trigger: str                   # auto_fill | manual_single | manual_all
    budget_day: str                # 每日預算的日界線（同每日上游上限）
    started_at: str                # ISO 8601 UTC
    scan_run_id: str | None = None
    scope: str | None = None
    finished_at: str | None = None
    attempted: int = 0
    succeeded: int = 0
    failed: int = 0
    skipped: int = 0
    remaining: int = 0
    outcome: str | None = None     # complete | partial | failed；None＝還在跑／被平台中止
    stopped_reason: str | None = None
    upstream_requests: int = 0
    upstream_detail: dict | None = None
    elapsed_seconds: float | None = None
    cpu_seconds: float | None = None
    reserved_cpu: float = 0.0
    cpu_over_budget: float = 0.0
    detail: dict | None = None


@dataclass(frozen=True)
class ScanRun:
    """一次手動全量掃描的進度紀錄（V3.1-T8／#425）。**進度紀錄，不是工作佇列**：
    按「刷新全部」開一個、按「繼續上次掃描」接續同一個；全站同時至多一個未完成
    （`running`／`interrupted`）。保留 180 天。

    `status`：`running`／`interrupted`／`complete`／`partial`／`abandoned`；
    `step`：`analyst`（分析師資料）→ `options`（選擇權資料與策略）→ `done`（已發布）；
    `frozen_scope`：步驟（2）篩選完成時凍結的入選名單（續跑用它，不重新篩選）；
    `frozen_consensus`：同一時間點、整個掃描範圍的共識版本對照（發布用，見欄位說明）；
    `metrics`：三個完成指標與各步驟的完成數／總數（分開記錄，防止灌水）。"""
    scan_id: str
    scope: str                       # all | watch
    owner_id: str | None
    owner_role: str                  # superuser | superadmin
    started_at: str
    updated_at: str
    step: str
    status: str
    analyst_since: str               # 分析師資料「本次掃描已更新」的起點（ISO）
    budget_day: str
    interrupt_reason: str | None = None
    resume_at: str | None = None
    metrics: dict | None = None
    frozen_scope: list | None = None
    published_at: str | None = None
    finished_at: str | None = None
    # V3.1 收尾：步驟（2）凍結時，**整個掃描範圍**每一檔當下最新的共識版本（symbol → snapshot_id），
    # 不只入選名單。發布時沒被分析的股票就用這一份，不再重讀發布當下的最新版（那可能是掃描期間別的
    # 操作寫入、沒經過這次篩選的新版本）。沒有共識的股票不在裡面＝發布後仍是「尚未發布」。
    frozen_consensus: dict | None = None
    # V3.2（#443）：逐檔發布的掃描狀態——門檻與關注快照（`gate`）、每種工作的進度與中斷（`work`）、計數與
    # 轉換紀錄。**只有 V3.2 程式讀寫**；V3.2 的未完成掃描用獨立的狀態值（`running_v2`／`interrupted_v2`），
    # 回滾後的 V3.1 程式看不到、也碰不到它（見 manual-scan.md 第 11 節與 `scripts/v32_rollback_rehearsal.py`）。
    v32: dict | None = None


@dataclass(frozen=True)
class ScanItem:
    """掃描裡一檔股票在某個步驟的狀態與（暫存的）結果。每完成一檔就寫入——被平台
    中止或使用者關頁時最多損失正在處理的那一檔。`record` 是還沒發布的暫存結果
    （`OpportunityAnalysisRecord` 的欄位 dict）；掃描走完才一次發布。"""
    scan_id: str
    symbol: str
    status: str                      # pending | done | failed | cooldown
    origin: str                      # watched | recommended | personal
    step: str = "options"
    position: int = 0                # 凍結時的處理順序
    result_state: str | None = None  # 狀態目錄代碼（done／no_candidates／quote_insufficient…）
    attempts: int = 0
    next_try_at: str | None = None
    record: dict | None = None
    cpu_seconds: float | None = None
    error: str | None = None
    updated_at: str | None = None
    # V3.2（#443）：這一檔的篩選結果與分析條件（來源旗標、平均目標價、目標月份、綁定的共識版本…）。
    # V3.2 的 `status` 另有 `filtered`（共識已發布、未通過篩選、不抓選擇權資料）。
    entry: dict | None = None


@dataclass(frozen=True)
class OpportunityAnalysisRecord:
    """一檔股票的選擇權背景分析（V3-03／#412），全站共用、每檔一筆。

    兩組欄位：
    - **最後一次嘗試**：`status`（`done`／`no_candidates`／`failed`／
      `unavailable`）、`attempted_day`（美東交易日）、`attempted_at`、
      `attempts`（該交易日第幾次）、`next_retry_at`、`error`。
    - **最後一份完成的結果**（`done` 或 `no_candidates` 時寫入；之後的嘗試
      失敗時原樣保留，畫面照實標「過期」）：`computed_at`、`trading_day`、
      `target_price`（算的時候用的平均目標價）、`target_month`、
      `consensus_as_of`、`chain_source`、`chain_as_of`、`result`
      （每個策略類型的候選列，形狀見 `api_app/opportunity_analysis.py`）。
    `elapsed_seconds`／`cpu_seconds`：那次完成的分析的經過時間與行程 CPU
    時間（成本紀錄；兩者不是同一個數字）。"""
    symbol: str
    status: str
    attempted_day: str
    attempted_at: str
    attempts: int = 1
    next_retry_at: str | None = None
    error: str | None = None
    computed_at: str | None = None
    trading_day: str | None = None
    target_price: float | None = None
    target_month: str | None = None
    consensus_as_of: str | None = None
    chain_source: str | None = None
    chain_as_of: str | None = None
    elapsed_seconds: float | None = None
    cpu_seconds: float | None = None
    result: dict | None = None
    # V3.1-T14（#435）：這份結果實際使用的共識快照（`ConsensusSnapshotRecord.snapshot_id`）；
    # #435 之前的舊結果沒有＝版本未知。
    consensus_snapshot_id: str | None = None


@dataclass(frozen=True)
class TreasuryYearCacheEntry:
    """Treasury 利率曲線列的快取，**per-year**（PERF-03／#179）——鍵是
    年份，不是「今天」：歷史 reconstruction 對任一觀測日 D 的查詢，結構
    上只可能被 D 所在年份的這筆紀錄滿足，快取鍵本身就不留「不小心套用
    到今天曲線回答歷史查詢」的路徑（本輪風險最高的一項，正確性必須靠
    鍵設計本身鎖死，不能只靠呼叫端小心）。

    `rows` 是 `option_chaser.data.treasury.fetch_curve_rows_for_year()`
    的輸出（`option_chaser.ratecurve.CurveRows`）序列化成 JSON 安全形狀
    `[[date, [[tenor, rate], ...]], ...]`；目前沒有堪用資料時為 `None`。
    其餘欄位語意逐一對應 `RateCacheEntry`／`DividendCacheEntry` 同一套
    三態快取設計（成功／近期嘗試失敗／陳舊備援），差異只在「成功是否
    永久新鮮」由呼叫端依 `year` 是否早於今年判斷，不是看這個 dataclass
    本身——過去年份一旦成功即永久有效（Treasury 不會回頭修正已公布的
    歷史曲線），當年比照既有市場日語意，隔天第一次請求才重新嘗試。
    """
    year: int
    fetched_at: str          # 這筆狀態寫入的時間（ISO），不是曲線本身的年份
    rows: list | None
    note: str
    last_success_at: str | None = None
    market_day: str | None = None
    attempted_day: str | None = None


@dataclass(frozen=True)
class Owner:
    """PB-01（#292，Anonymous Public Beta）：匿名／已知使用者的資料
    boundary 本身——`owner_id` 沿用既有 SCALE-06 的 owner_id 概念
    （5+1 張 row-scoped 表既有的那個值），這張表替它掛上 lifecycle
    中繼資料，供 PB-08 判斷 abandoned／cleanup 使用。

    **本票是純 expand**：新建的 owner 列不會被任何既有查詢路徑讀到，
    `identity_resolver()` 仍固定回傳 `SOLO_OWNER`（切換是 PB-02 的
    範圍）。

    `protected`：純布林旗標，**不是** `owner_kind`——spec #291 §18
    明文禁止用「怎麼建立」決定「是什麼身份型態」這種設計。它只標記
    「這個 owner 的資料不受匿名 lifecycle cleanup 影響」（PB-03 會
    用它保護 Owner 自己遷移過去的資料），與這個 owner 最初怎麼被建立
    出來無關——任何 owner_id 理論上都可能被標記／解除標記。

    `last_activity_at`：「哪些動作算 activity」的語意判斷屬 PB-08，
    本票只建立欄位與讀寫方法（`touch_owner_activity()`），不先寫死
    任何判準。`None`＝這個 owner 還沒被記過任何一次 activity。

    `is_synthetic`（PB-07／#304，Anonymous Public Beta）：Controlled
    Beta 合成壓測 harness 產生的 owner 標記——**唯一的生產面作用是
    清理排程分開處理**（票面 §7 明文：不得擴散成別的行為差異）。
    PB-01 當時刻意**沒有**預先加這個欄位（避免數週內沒有消費端的
    欄位躺在 production），本票才是它真正的消費端。harness 產生的
    owner 由呼叫端在建構 `Owner` 物件時直接設 `True`——不經過任何
    HTTP 端點（一般使用者的 lazy-creation 路徑，`PB-02`，永遠產生
    `is_synthetic=False` 的 owner；沒有任何請求能讓自己被標記成
    synthetic，這不是一個可以透過網路操縱的旗標）。"""
    owner_id: str
    created_at: str
    last_activity_at: str | None = None
    protected: bool = False
    is_synthetic: bool = False
    # OPTION-CHASER-UNIFIED-IDENTITY-001：這個 user 的權限（`normal`／
    # `superuser`／`superadmin`）直接掛在 user 記錄上，取代獨立的 role
    # session／role cookie。只有輸入正確密碼才會升級，只有明確的「重設
    # 權限」才會降回 `normal`。
    role: str = "normal"


@dataclass(frozen=True)
class BrowserIdentity:
    """PB-01：cookie 帶的不透明 token → `owner_id` 的映射。

    **`token` 與 `owner_id` 刻意是兩個不同的值**——`tests/
    test_scale06_ownership_expand.py` 既有斷言 `owner_id` 永不出現
    在任何 HTTP 回應 body；cookie 本身就是回應的一部分，若 cookie
    值直接等於 `owner_id`，這條既有不變量在 cookie 簽發的那一刻就
    被打破。分開儲存同時讓 token 可被伺服器單方作廢（例如未來的
    找回機制）而不必變動 `owner_id`（研究 #275 的核心建議）。

    `issued_at`：這個 token 第一次被簽發的時間。`last_seen_at`：最近
    一次帶著這個 token 的請求時間——本票只建立欄位與續命方法
    （`touch_browser_identity()`），「多久沒見就算失效」屬 PB-02
    範圍。

    `cookie_issued_at`（IDENTITY-FIX-002）：伺服器最近一次把這個 token
    以固定期限 cookie 簽給瀏覽器的時間。`None`＝這顆 token 只被舊版
    滑動窗 cookie 簽過，下一次帶著它的請求會升級一次。
    """
    token: str
    owner_id: str
    issued_at: str
    last_seen_at: str
    cookie_issued_at: str | None = None
    # OPTION-CHASER-CROSS-DEVICE-ACCOUNT-001：權限掛在**這顆憑證**上，不是
    # owner 上——同一個主帳號可以同時有 SU 登入的裝置與 SA 登入的裝置，
    # 各自依當初輸入的密碼判斷，互不污染。`None`＝normal（匿名裝置）。
    role: str | None = None


@dataclass(frozen=True)
class ResolvedCredential:
    """一次請求的身分解析結果——這顆憑證屬於哪個 user、**這顆憑證**是什麼
    權限（CROSS-DEVICE-ACCOUNT-001 起看 `browser_identities.role`，不再看
    `owners.role`）、固定期限 cookie 簽過了沒。"""
    owner_id: str
    role: str
    cookie_issued_at: str | None


@dataclass(frozen=True)
class OwnerLifecycleFacts:
    """SECURITY-FIX-01：匿名 owner 清理判定需要的全部原始事實，一次查齊
    （不是逐一 owner 再查 N 次）。

    - `last_seen_at`：這個 owner 名下所有 browser identity 裡最近的一次
      `last_seen_at`——任何帶有效 cookie 的請求都會推這個值，是新的
      inactivity 錨點。沒有任何 identity 列時為 `None`（例如合成壓測
      owner），呼叫端退回 `created_at`。
    - `has_data`：名下還有沒有使用者真正存下來的東西——劇本（含已封存）、
      per-owner 設定或 provider credential。沒有的就是「空 owner」。
    """
    owner_id: str
    created_at: str
    last_seen_at: str | None
    has_data: bool
    protected: bool
    # UNIFIED-IDENTITY-001：有權限的 user（SU／SA）不是匿名閒置資料，
    # 清理排程跳過它們——權限「永久保留，除非使用者主動重設」。
    role: str = "normal"


# per-owner vendor quota 的 bucket scope：`key` 就是 owner_id。
# `delete_owner()` 靠這個 scope 把該 owner 的計數列一起刪掉（Codex P2，
# PR #346：「刪除我的全部資料」要立刻清乾淨，不等 purge）。
OWNER_RATE_LIMIT_SCOPE = "owner_vendor"


@dataclass(frozen=True)
class RateLimitBucket:
    """SECURITY-FIX-02：一個短時間窗計數格——`(scope, key)` 這個對象在
    `[window_start, window_start + window_seconds)` 這段時間內最多
    `limit` 次。視窗起點由呼叫端算（per-owner／source 用 UTC 對齊，
    new-owner tier 用 global fuse 同一條紐約日界線）。"""
    scope: str
    key: str
    window_seconds: int
    window_start: int
    limit: int


@dataclass(frozen=True)
class RoleSession:
    """AUTH-01（#308，三層角色模型 spec #307）：cookie 帶的不透明
    token → 角色（`"superuser" | "superadmin"`）的映射。

    刻意鏡射 `BrowserIdentity`（token → owner_id）的既有形狀，但是
    **獨立**的表／方法組——不與 `BrowserIdentity`／`Owner` 共用任何
    函式或資料列，這是軸一（Owner Identity）／軸二（User Level）維持
    正交的既有硬性約束（SUPERUSER-007）延伸到三層角色版本的具體落地。

    `token` 與 `role` 分開儲存的理由與 `BrowserIdentity` 完全相同：
    token 本身不含角色明文、不可反推，角色只能透過伺服器端查表得知，
    且 token 可被伺服器單方作廢（登出）而不需要變動任何其他狀態。

    **本票（AUTH-01）刻意只有四個欄位**——spec #307 2026-09-17 修正
    明確排除 password rotation／password fingerprint 設計，因此這裡
    沒有任何密碼雜湊、指紋或版本號欄位。`revoked_at` 為 `None` 代表
    仍然有效；一旦寫入非 `None` 值即視為永久失效，不會被清空重新
    啟用（要恢復存取需要重新登入產生新的 token）。

    `issued_at`：這個 token 第一次被簽發的時間，供未來除錯／稽核
    使用；本身不參與任何有效性判斷（AUTH-01 不設過期時間，是否要
    加過期時間屬未來範圍，非本票決定）。
    """
    token: str
    role: str
    issued_at: str
    revoked_at: str | None = None


@dataclass(frozen=True)
class SuperUserAuditEvent:
    """PB-10（#301，Anonymous Public Beta）：Super Admin 高風險跨
    owner 操作的 audit trail。

    **刻意不是 `diagnostics` 或 `events`**（票面 §4 硬性約束，repo 現況
    已確認兩者語意衝突）：`diagnostics`（`api_app/diagnostics.py`）是
    owner-scoped 且 trim-on-write 只留全域最新 200 筆——正常診斷事件
    洪流會把 audit 記錄沖掉，那就不是 audit trail；`events` 是
    scenario-scoped 的領域事實（`SCENARIO_CREATED` 等），語意上不承載
    「誰對誰做了管理操作」。這張表是獨立、system-wide、**不設保留
    上限**的記錄面——高風險操作量體遠低於一般診斷事件（一次 Super
    Admin 動作才一筆，不是每個 request 都發），截斷它等於讓最需要
    留存的紀錄先消失，違背它存在的目的。

    `actor`：AUTH-03（#310）起這些高風險端點的授權門檻是三層角色的
    `minimum=SUPERADMIN`（取代 PB-09 當時單一共用的 `ADMIN_SECRET`），
    仍舊沒有多重身份機制（spec 明文禁止為此新增識別系統）——固定為
    `"superadmin"`，誠實反映現況，不是假裝有更細緻的身份可查。

    `target_owner_id`：這次操作影響的 owner；純瀏覽（無明確目標，
    例如列出全部 owner 這種不針對單一 owner 的動作）時可為 `None`。

    `detail`：操作內容的結構化描述（例如
    `{"deleted_rows": {"scenarios": 3, ...}}`）——**絕不含第三方
    token 明文**，呼叫端（`api_app/main.py`）只放進安全欄位（列數、
    布林值等），從不把 `ProviderCredential.token` 這類欄位塞進來。

    **`delete_owner()`（PB-04）刻意不清除這張表**——它不在
    `_OWNER_SCOPED_TABLES` 清單裡：audit trail 的目的正是留存「這個
    owner 曾經存在、曾經被刪除」這件事本身，若隨著被刪 owner 一起
    清空，等於刪除操作抹去了自己的證據。"""
    event_id: str
    ts: str
    actor: str
    action: str
    target_owner_id: str | None
    detail: dict


@dataclass(frozen=True)
class Feedback:
    """CLAUDE-BETA-LAUNCH-FINAL-001：Normal User 的一則意見回饋——只有
    「稱呼」與「內容」兩個使用者欄位，純文字。

    `owner_id`：送出當下這個瀏覽器**已經綁定**的 owner；還沒綁定的新訪客
    為 `None`——送回饋本身絕不建立 owner（不為了一張回饋製造 ghost owner）。
    只給 Super Admin 的 inbox 讀，一般使用者讀不到任何一則。"""
    feedback_id: str
    display_name: str
    content: str
    created_at: str
    owner_id: str | None = None


@dataclass(frozen=True)
class ChainBackoffEntry:
    """SCALE-04（#255，Scaling Foundation Cboe 429 韌性）：上游限流的
    控制狀態——**provider-global 鍵**（`source` 單獨，不分 symbol，
    見 `docs/spec/scaling-foundation.md` §8.4 2026-09-06 訂正：沒有
    證據顯示 Cboe 限流是 per-symbol，安全預設是整個來源一起封鎖，
    否則使用者換個 symbol 就能繞過封鎖窗）。

    **RL-19（紅線）：這張表不得儲存任何 chain payload、任何市場報價、
    任何合約資料**。它只回答「上游現在讓不讓我打」，欄位逐一都是
    控制中繼資料，不是市場事實——這與 ADR-0001／OD-05 evidence gate
    卡住的 chain shared cache（存市場資料本身）是不同的東西，未來
    讀到這張表切勿誤讀成偷渡的 chain cache。

    `source`：PK，例如 `"cboe"`。
    `blocked_until`：封鎖窗結束時間（ISO 8601），`None`＝目前未封鎖。
    `retry_after_seconds`：上游最近一次給的原始 `Retry-After` 值
    （供揭露與診斷，`None`＝上游沒給或給的值解析不出來，這次改用
    保守預設退避時間）。
    `consecutive_failures`：目前連續幾次被限流，供 incident 判定
    （FR-5.7）——只在遇到 429 時遞增，一次成功即歸零。
    `observed_at`：最近一次觀測到限流的時間。
    `last_success_at`：最近一次成功抓取的時間——獨立於
    `blocked_until`／`consecutive_failures`，只在真正成功時前進。
    """
    source: str
    blocked_until: str | None
    retry_after_seconds: float | None
    consecutive_failures: int
    observed_at: str
    last_success_at: str | None = None


@dataclass(frozen=True)
class UsageSetting:
    """`Data / API` 其中一列的選擇（Settings／#124）。

    `mode` ＝ "default" | "custom"。`provider` 只在 custom 時有意義，且
    必須是 `api_app.providers.SUPPORTED_PROVIDERS` 裡的 id——自訂只能挑
    已內建 adapter 的資料源，不接受任意 endpoint／schema。
    """
    mode: str
    provider: str | None = None


@dataclass(frozen=True)
class DataSourceSettings:
    """兩列的模式選擇，單一一筆狀態（比照 `RateCacheEntry`，不是歷史序列）。

    **不含 token**：credential 是 per-Provider 的一把，存在
    `ProviderCredential`。兩列都選同一個 Provider 時因此天然共用同一把，
    不必也不該要求使用者輸入兩次（#124）。

    `owner_id`（SCALE-13／#264）：新表 `owner_settings` 的 PK 本身就是
    `owner_id`（一人一筆單一狀態，取代舊表 `data_source_settings` 的
    `id=1` 單例）——這裡標 `str | None = None` 只是為了讓型別在讀取
    舊表相容分支（尚未遷移過的資料）時也能構造這個物件，寫入新表的
    正式路徑一律要求真值（`require_owner()` 守門，見
    `Storage.save_settings()`）。"""
    market_data: UsageSetting
    historical_iv: UsageSetting
    updated_at: str
    owner_id: str | None = None
    # OS-02（#391）：機會搜尋的選填設定（已驗證、正規化的完整 dict，
    # 契約見 `api_app/opportunity_settings.py`）。`None`＝從沒存過，讀取端
    # 一律回預設。跟兩列資料源存在同一份 JSON 裡，不需要 DDL。
    opportunity_search: dict | None = None
    # V3-02（#411）：機會頁「我的關注」——與 `opportunity_search` 的自訂清單
    # 是**兩個不同功能**，各自新增、移除，互不影響。每筆 `{"symbol",
    # "added_at"}`（canonical 代號、UTC ISO 時間），依加入順序；`None`＝從沒
    # 存過。存在同一份 JSON 裡：跨裝置合併、刪除帳號、封測清場等既有的
    # `owner_settings` 生命週期自動涵蓋，不需要 DDL。契約見 `api_app/watchlist.py`。
    opportunity_watch: list | None = None


@dataclass(frozen=True)
class ProviderCredential:
    """某個 Provider 的一把 token。key ＝ (owner_id, provider)——
    SCALE-13／#264 之前是單純 `provider`（全站唯一一把），新表
    `owner_credentials` 把它擴成複合鍵，兩個 owner 可以各自保存不同
    token。`owner_id` 語意同 `DataSourceSettings`。

    `token` 是完整明文，**只活在後端**：API 回應一律只給
    `providers.mask_token()` 的遮罩形式（#124 硬性 AC）。
    """
    provider: str
    token: str
    updated_at: str
    owner_id: str | None = None


@dataclass(frozen=True)
class ProviderVerification:
    """「測試連線」的結果（Settings／#125）。key ＝ (owner_id,
    provider)——SCALE-13／#264 起與 `ProviderCredential` 同一種複合鍵
    擴充，`owner_id` 語意相同。

    成功與失敗都存——設定頁重新載入時要看得到上次測的結果與時間，不必
    為了知道現況再打一次 vendor。`reason` 只在失敗時有值，而且是給人看
    的整句話（認證被拒／額度用盡／連不上），**不含 token**。
    """
    provider: str
    ok: bool
    reason: str | None
    checked_at: str
    owner_id: str | None = None


@dataclass(frozen=True)
class IvObservation:
    """某個 **underlying symbol** 在某一天的歷史選擇權曲面（#129）。

    鍵是 **(symbol, 日期)**，**刻意不帶 scenario 身分**——同一 ticker 的
    所有 Scenario 共用同一份歷史資料，各自再投影到需要的 (tenor, delta)
    座標。target price 不同、target month 不同、scenario id 不同，都不
    構成向 vendor 重抓的理由（vendor 額度有限，重抓是純浪費）。

    `surface` 是 `{"call": [[dte, delta, iv], ...], "put": [...]}`——存成
    三元組陣列而不是具名物件，一天的鏈有數千筆，欄位名重複數千次只是
    在燒儲存空間。
    """
    symbol: str
    observed_on: str          # YYYY-MM-DD（市場日，不是抓取時間）
    surface: dict
    fetched_at: str           # ISO 8601，這筆是什麼時候抓回來的


@dataclass(frozen=True)
class IvBackfillRun:
    """某 symbol 最近一次 backfill 批次的結果（#130）。

    存在的理由是「**同一 symbol 每天只跑一個 backfill job**」：沒有這筆
    紀錄的話，同一天每開一個同 ticker 的 Scenario 就會再燒一批額度，正是
    需求方要避免的浪費。也讓「今日額度已用完」不必每次都再打一次
    vendor 才知道。

    `outcome` ＝ "ok" | "quota" | "vendor"，`ran_on` 是市場日（紐約曆日）。
    """
    symbol: str
    ran_on: str
    outcome: str
    note: str | None = None


@dataclass(frozen=True)
class ContractHistory:
    """某個 **exact option contract**（同一 underlying／expiration／strike／
    option_type 的組合，spec #151 §2 絕對紅線）的歷史 IV 觀測快取
    （HIVT-02／#153）。

    鍵是 **OCC contract symbol**——這就是 exact contract identity 本身
    （不同 strike／expiry／call-put 天然是不同 symbol），不需要另外組
    複合鍵。跟 `IvObservation`（per-symbol、per-day、整條鏈，(tenor,
    delta) 重錨定家族專用）刻意不同的資料模型：vendor 的單合約端點一次
    呼叫回整段日期區間（已由 #152 真實驗證：真實 TLT LEAPS 案例 34 筆
    觀測只花 1 credit），這裡整個合約的觀測史因此存成**一筆**，不是
    逐日一筆。

    `points` 是逐日 quote dict 的 tuple，依日期遞增排序（HIVR-04／#163
    起的寬版形狀：`date`／`updated`／`dte`／`bid`／`ask`／`mid`／
    `underlying_price`／`vendor_iv` 八個 key——比 HIVT-02／#153 當初的
    `(date, iv)` 二元組寬，保留 reconstruction（#164）需要的原始欄位，
    `vendor_iv` 為 `None` 就是 vendor 那天真的沒給可信報價（missing
    observation），不補、不插值、不換合約（spec #151 §2／§3 紅線）。
    **這個型別本身不驗證形狀**——storage 是啞的 port，`points` 裡混進
    HIVR-04 之前的舊版 `(date, iv)` 二元組在型別系統上不會被擋下；舊
    格式的辨識與「當 cache miss 重抓」由呼叫端（`api_app/main.py`）
    負責，見那裡的 docstring。

    `fetched_through`：上一次成功呼叫時用的 `to=` 日期——下一次刷新只
    抓這個日期之後到今天的缺口，不是每次整年重抓。從未成功過時是
    `None`。

    `last_attempt_on`：上一次嘗試呼叫 vendor 的日期（不論成功失敗）——
    比照 `IvBackfillRun.ran_on`，用來擋「同一天內對已快取合約的重複
    vendor 請求」（HIVT-02 acceptance criteria 明文要求同一天內重複請求
    的 vendor 呼叫次數為 0）。

    `last_status`／`last_note`：比照 `IvBackfillRun.outcome`／`note`
    （"ok"｜"quota"｜"vendor"）——只描述**這次嘗試**，已快取的 `points`
    不因今天補不下去就被藏起來（沿用既有 #133 原則）。
    """
    contract_symbol: str
    points: tuple[dict, ...]
    fetched_through: str | None
    last_attempt_on: str | None
    last_status: str
    last_note: str | None = None


def require_owner(owner: str | None) -> str:
    """SCALE-11（#262）／`/code-review` 抓到的真缺口：`owner: str`
    這個型別標註在 Python 執行期完全不強制——`memory.py`／
    `postgres.py` 兩個後端過去各自用 `==`／`!=` 比對 `owner_id`，
    若呼叫端不慎傳入 `owner=None`，`None` 會被當成一個合法的過濾值，
    對尚未 backfill（同樣是 `owner_id=None`）的舊列悄悄「配對成功」
    ——等於在型別系統看不到的地方重新開了一個不經 owner scope 的
    旁路。兩個後端共用同一份守門實作（而非各自複製一份可能漂移的
    檢查），讓凡是簽章寫著 `owner: str`（非 optional）的 15 個方法
    之一，只要真的傳入 `None` 就會在執行期立刻拋錯，不會被 `==`／
    `!=` 悄悄吃掉。**唯一例外**：`list_scenarios()`／
    `result_history()` 的簽章本身是 `owner: str | None`，那是
    `backfill_result_fact_context()` 僅有的合法跨 owner 遷移用途，
    這兩個方法不呼叫本函式。"""
    if owner is None:
        raise TypeError(
            "owner 不得為 None——只有 list_scenarios()/result_history() "
            "允許 owner=None 代表跨 owner 的遷移用途")
    return owner


class Storage(Protocol):
    """API 層唯一的資料存取介面——不得繞過它直接碰 SQL 或檔案。"""

    def create_scenario(self, sc: Scenario) -> None:
        """id 已存在時拋 `ScenarioExists`。"""

    def get_scenario(self, scenario_id: str, *, owner: str) -> Scenario | None:
        """SCALE-11（#262，Ownership A-1 Enforce）：`owner` 為必填
        keyword-only 參數——存在但屬於別的 owner 的劇本，與根本不存在，
        對呼叫端而言必須是同一種結果（`None`），這是 AC-2「猜到另一
        owner 的 scenario_id 也不能讀到資料」成立的關鍵：不能讓
        呼叫端從回應差異分辨出「這個 id 存在，只是不是你的」。"""

    def list_scenarios(self, *, owner: str | None,
                       include_archived: bool = False) -> list[Scenario]:
        """依 created_at 遞增排序；預設不含已封存者。

        `owner`：SCALE-11 必填 keyword-only（無預設值，逼呼叫端每次
        明確做選擇）。production HTTP 路徑一律傳目前解析出的 owner
        字串；`owner=None` 是唯一的例外——**只給
        `api_app.storage.backfill.backfill_result_fact_context()`
        這種跨全部 owner 的一次性遷移腳本使用**，代表「不過濾、列出
        全部」，比照既有 `backfill_missing_owner_ids()` 的既有先例
        （那個方法本身就是要看見全部資料才能修復它，不是一般查詢
        路徑）。這不是預設值——沒有任何呼叫端能「不小心」漏帶 owner
        就拿到全部資料，要拿到就得顯式寫 `owner=None`，grep 得到。"""

    def update_scenario(self, sc: Scenario, *, owner: str) -> bool:
        """就地更新一個既有劇本（#132）。回傳是否真的更新了（不存在、
        或存在但屬於別的 owner，皆回 `False`）。

        **同一個 id，不是刪除＋重建**：重建會換掉身分，讓所有以
        scenario_id 為鍵的東西（結果、快照、事件）變成孤兒，而使用者只是
        改了個目標價。`id` 與 `created_at` 由呼叫端負責原樣帶回。

        SCALE-11：比對的是資料庫裡**既有那一列**的 `owner_id`，不是
        `sc.owner_id`（`update_scenario()` 本來就刻意不寫入
        `sc.owner_id`，見既有 `test_updating_a_scenario_does_not_
        touch_its_owner_id`——`sc` 這個參數上的 `owner_id` 欄位值
        本來就不代表任何權威，不能拿來做授權判斷）。"""

    def clear_results(self, scenario_id: str, *, owner: str) -> None:
        """清掉該劇本的全部結果與原始快照，保留劇本本身與事件紀錄（#132）。

        用於 thesis 改變之後：目標價餵進 baseline_return、目標月決定選哪
        些到期日，兩者一改，舊結果的每個數字都是對著另一個問題算出來的。
        留著它們就是拿舊結果冒充新的。事件不刪——那是不可變的事實。

        SCALE-16（#267）：一併清掉 `current_results` 那一份——否則
        thesis 改變後，historical ledger 雖然清空了，`latest_result()`
        （現在讀 `current_results`）仍會回傳改變前那份過期的完整
        view，使用者會在詳細頁看到「對著舊問題算出來的答案」冒充新
        結果，這正是本方法存在的目的所要防止的那種狀態。

        `owner` 不符時整個是 no-op（不清空別人的資料）。"""

    def archive_scenario(self, scenario_id: str, *, owner: str, ts: str) -> bool:
        """回傳是否真的封存了（不存在、已封存、或屬於別的 owner，皆回
        False）。資料不刪除。"""

    def restore_scenario(self, scenario_id: str, *, owner: str, ts: str) -> bool:
        """回傳是否真的還原了（不存在、本來就未封存、或屬於別的
        owner，皆回 False）。清空 `archived_at`，results／snapshots／
        events 不受影響。`ts` 只為跟 `archive_scenario` 同一種呼叫慣例
        （呼叫端算一次 timestamp，同時餵給這裡與事件紀錄）保留，
        `Scenario` 沒有「還原於」欄位需要落盤。"""

    def delete_scenario(self, scenario_id: str, *, owner: str) -> bool:
        """永久刪除（TR3／#90）。回傳是否真的刪了東西——**只允許刪除
        已封存、且屬於這個 owner 的劇本**：不存在、尚未封存
        （`archived_at is None`）、或屬於別的 owner，皆回 `False`、
        資料原封不動，這是安全閘門，永久刪除必須先進垃圾桶。
        真的刪除時 cascade 清掉該 `scenario_id` 名下的
        results／snapshots／events／**current_results**（SCALE-16／
        #267 新增，同一種「劇本沒了、它的資料也不該留著」道理），不留
        任何痕跡（不是軟刪除）。"""

    def save_result(self, rec: ResultRecord) -> None:
        """SCALE-16（#267，Stage 1-5）：寫進 historical fact ledger——
        每次刷新恆定新增**一列**（PK 含 `analyzed_at`），append-only，
        同一 `(scenario_id, analyzed_at)` 重複寫入才覆蓋（冪等）。
        呼叫端自本票起一律傳入 `rec.view=None`（歷史列不再永久保存
        完整 view payload），但 SCALE-01 的 6 個 fact context 欄位、
        `best_return`／`representative_candidate`／`spot`／
        `per_family`／`family_eligibility` 仍照常寫入——這一列存在的
        目的正是永久保留「這個歷史時刻當時發生了什麼」的事實，只是不
        再連帶背負它的完整衍生 payload。舊資料（本票之前寫入、`view`
        非 `None` 的既有列）**原封不動**，本方法對它們的既有內容零
        影響（不做任何 UPDATE／NULL 化）。"""

    def save_current_result(self, rec: ResultRecord) -> None:
        """SCALE-16（#267，Stage 1-5）：current full-view
        materialization——每個 `scenario_id` 恆定**一份**，覆寫更新
        （PK 是 `scenario_id` 本身，不含 `analyzed_at`）。`rec.view`
        必須是完整、非 `None` 的 view dict——這張表存在的唯一理由就是
        持有它，供 current detail／heatmap／champion／ranking／
        `/iv-history` 等既有 hot read path 使用（`latest_result()` 自
        本票起改讀這張表，不再讀 historical ledger）。與
        `save_result()`（ledger，append-only）分開呼叫、分開寫入，
        `main.py::_refresh_and_save()` 對同一次刷新算出的
        `ResultRecord` 各呼叫一次，兩邊各自扮演自己的角色。"""

    def latest_result(self, scenario_id: str, *, owner: str) -> ResultRecord | None:
        """SCALE-16（#267）：改讀 `current_results`（不再是 historical
        ledger 裡 `analyzed_at` 最大的那一列）——語意對呼叫端沒有變化
        （仍然是「這個劇本現在的完整結果」），只是來源換成一張恆定
        一列、不需要 `ORDER BY ... LIMIT 1` 掃描歷史的表，且該列的
        `view` 保證非 `None`（`save_current_result()` 的唯一寫入來源
        本來就要求如此）。這個劇本從未成功刷新過（含 thesis 改變後
        `clear_results()` 剛清空）時回 `None`。"""

    def latest_summaries(self, *, owner: str) -> dict[str, ResultSummary]:
        """每個劇本最新一次結果的摘要，key ＝ scenario_id，範圍限定
        `owner` 名下的劇本。

        沒跑過的劇本不出現在結果裡（呼叫端據此顯示「—」，而不是拿一個
        假的零值當成真的收益率）。專屬查詢的理由見契約測試：清單頁
        不該為了一個數字把每份 view（十萬字元等級）都搬一次。

        SCALE-16（#267）：改讀 `current_results`——每個劇本恆定一列，
        不再需要對 historical ledger 做 `DISTINCT ON`／`ORDER BY`
        才能挑出最新一筆（該表本身就是最新一筆，不含 view 欄位的
        窄選取沿用既有慣例）。"""

    def result_history(self, scenario_id: str, *, owner: str | None) -> list[ResultRecord]:
        """依 analyzed_at 遞增排序的完整歷史。

        排序依 `analyzed_at` 的字典序——所有產生端都輸出同一種格式的
        ISO 字串（UTC offset、秒精度），字典序才等於時間序。

        `owner`：SCALE-11 必填 keyword-only。`owner=None` 比照
        `list_scenarios()` 的同一種例外，只給
        `backfill_result_fact_context()` 使用（該腳本已經從
        `list_scenarios(owner=None)` 拿到跨全部 owner 的劇本清單，
        對每一筆歷史結果一視同仁地補齊 fact context，不該再對它們的
        owner 過濾一次）；production HTTP 路徑一律傳真實 owner 字串，
        不符的劇本回空清單（與「這個劇本不存在」同一種行為）。"""

    def result_timestamps(self, scenario_id: str, *, owner: str) -> list[str]:
        """SCALE-02（#253，Scaling Foundation C2）：這個劇本歷史上有
        哪幾次分析時間戳——依遞增排序，**不撈 `view`**。主要索引來源是
        `snapshots` 的 `(scenario_id, analyzed_at)` 主鍵（Prototype #065
        實測：對這張表做這個查詢比對 narrow 候選表做 `DISTINCT` 快
        1.58×；對 narrow 候選表做 `DISTINCT` 反而慢 12.6×，**這個方法
        本身不得走那條路**），輔以 `results` 表同一個主鍵的窄查詢
        UNION 補回——理由：`api_app/main.py::_refresh_and_save()` 對
        `save_result()`／`save_snapshot()` 是兩次獨立呼叫、未包在同一
        個交易裡，兩者之間若中斷（逾時／崩潰），會留下一筆有 `results`
        沒有 `snapshots` 的孤兒列；只讀 `snapshots` 會讓那次分析的
        時間戳從歷史索引裡憑空消失。兩邊都只選 `analyzed_at`
        （`results` 這邊的 SELECT 完全不觸碰 `view` 欄位），UNION 本身
        會處理去重，不需要額外的 `DISTINCT`。

        SCALE-11：`owner` 是繼 `scenario_id` 之後**第二個**（也是最後
        一個）過濾參數——當年 SCALE-02 的 docstring 已預告「直接在這裡
        的兩段 WHERE 子句上各加一個條件即可覆蓋，不構成繞過 owner
        boundary 的旁路」，這裡就是那個承諾的兌現。劇本不屬於這個
        owner 時回空清單，不拋錯（與「這個劇本不存在」同一種行為，
        呼叫端在此之前已經過 `_require()` 授權，這裡是防禦性的第二
        層，不是主要判斷點）。"""

    def result_fact_context(self, scenario_id: str,
                            analyzed_at: str) -> ResultFactContext | None:
        """SCALE-01（#252）：單一 `(scenario_id, analyzed_at)` 的窄查詢
        ——只回傳 `ResultFactContext` 的欄位，不觸碰／不解析 `view`
        （Postgres 這條路徑的 SQL 一開始就不 SELECT `view`）。找不到
        這個 fact row 時回 `None`；找得到但尚未 backfill（各欄位皆為
        `None`）時回傳一個全欄位皆 `None` 的 `ResultFactContext`，
        呼叫端據此分辨「這列還沒 backfill」與「這列根本不存在」。"""

    def save_snapshot(self, scenario_id: str, analyzed_at: str,
                      snapshot: dict, *, owner_id: str | None = None) -> None:
        """原始選擇權鏈快照（`ChainSnapshot` 的 dict 形式）。

        與結果分開存：一份快照數百 KB（數千筆合約），歷史查詢
        （`result_history`）不該每次把它一起撈出來。

        `owner_id`（SCALE-06／#256）：選填，預設 `None`——與
        `Scenario.owner_id` 同一個資料 boundary 標記，本票不查詢
        過濾。"""

    def get_snapshot(self, scenario_id: str, analyzed_at: str, *,
                     owner: str) -> dict | None:
        """SCALE-11：`owner` 不符時回 `None`（與「這一列不存在」同一種
        行為）。"""

    def get_snapshot_owner(self, scenario_id: str,
                           analyzed_at: str) -> str | None:
        """SCALE-06（#256）：窄讀取，只回這一列的 `owner_id`，不解析／
        回傳快照本身（那份是數百 KB 等級，`get_snapshot()` 已有的用途
        不該為了讀一個欄位被迫多做一次）。找不到這一列與「這一列存在但
        `owner_id` 尚未 backfill」都回 `None`——與 `get_snapshot()` 找不到
        列時的既有語意一致（呼叫端本來就無法從 `None` 分辨這兩種情況，
        `result_fact_context()` 才需要分辨「找不到」與「NULL」，那是
        因為它回傳一整個具名物件；這裡只回一個值，`None` 天然涵蓋兩種
        情況，不需要引入哨兵）。"""

    def append_event(self, *, ts: str, scenario_id: str | None,
                     event: str, payload: dict,
                     owner_id: str | None = None) -> None: ...

    def list_events(self, *, scenario_id: str | None = None,
                    owner: str) -> list[dict]:
        """依寫入順序（append-only）回傳。

        SCALE-11：`owner` 必填 keyword-only——`scenario_id=None`
        （既有的「不指定就回全部」語意）過去會回傳**每一個 owner**
        的事件，是本票明文點名「不得漏 diagnostics」同一類別裡最寬
        的既有開放面之一。加上 `owner` 之後，即使不指定
        `scenario_id`，也只回落盤時記到這個 owner 名下的事件。"""

    def get_rate_cache(self) -> RateCacheEntry | None:
        """尚未有任何嘗試（成功或失敗）時回 `None`。"""

    def save_rate_cache(self, entry: RateCacheEntry) -> None:
        """覆蓋既有那一筆——單一狀態，不是歷史序列。"""

    def get_dividend_cache(self, symbol: str) -> DividendCacheEntry | None:
        """該 symbol 尚未有任何嘗試（成功或失敗）時回 `None`。"""

    def save_dividend_cache(self, entry: DividendCacheEntry) -> None:
        """覆蓋該 symbol 既有那一筆——per-symbol 單一狀態，不是歷史序列。"""

    # ---------- 分析師共識快取（OS-03／#392，全站共用、不含 owner） ----------

    def save_consensus_snapshot(self, record: ConsensusSnapshotRecord) -> None:
        """新增一筆版本（V3.1-T14／#435：以 `snapshot_id` 識別、不可覆寫；同一天多次刷新是
        多個版本，「最新」依 (as_of, computed_at)）。"""

    def consensus_snapshots_by_id(self, snapshot_ids: Sequence[str]
                                  ) -> dict[str, ConsensusSnapshotRecord]:
        """指定版本（#435）；不存在的 id 不出現在回傳中。一次查完。"""

    def get_consensus_detail_by_id(self, snapshot_id: str) -> ConsensusDetailRecord | None:
        """指定版本的明細（#435）；不存在回 `None`。"""

    def consensus_details_by_ids(self, snapshot_ids: Sequence[str]
                                 ) -> dict[str, ConsensusDetailRecord]:
        """指定版本的明細，一次查完（V3.3-C／#449：排行榜一次帶回目前分頁每一列的 Trend Chart 資料，
        不是每檔一個查詢）；不存在的 id 不出現在回傳中。"""

    def scenario_origin_snapshot_ids(self) -> set[str]:
        """全部劇本（含封存）的機會原始推薦引用的共識版本（#433／#435：這些版本永久保留）。"""

    def published_consensus(self, symbols: Sequence[str] | None) -> dict[str, str]:
        """已發布的共識版本指標 symbol → snapshot_id（#435：排行榜只讀已發布版本）；
        `None`＝全部（清理未引用版本時用）。"""

    def publish_consensus(self, pointers: Mapping[str, str], *, published_at: str,
                          only_missing: bool = False) -> None:
        """設定已發布版本指標；`only_missing`＝只補還沒有指標的 symbol（掃描開始時凍結上一版）。"""

    def publish_consensus_forward(self, pointers: Mapping[str, str], *, published_at: str
                                  ) -> dict[str, str]:
        """V3.2（#443）：逐檔發布共識——指標**只往較新的版本移動**（比 `(as_of, computed_at)`；
        沒有指標、或指標指向不存在的版本，一律設成新版本）。較舊的版本不會把指標拉回去。回傳實際移動的
        `{symbol: snapshot_id}`。版本不存在的 symbol 不發布（不留空指標）。在呼叫端的交易內執行。"""

    def opportunity_analyses_for_update(self, symbols: Sequence[str]
                                        ) -> dict[str, OpportunityAnalysisRecord]:
        """交易內讀取並鎖住這些 symbol 的已發布結果（Postgres `FOR UPDATE`），供「較新的不被
        較舊的蓋掉」在同一個交易裡判斷與寫入（#435）。"""

    def prune_consensus_versions(self, keep: set[str]) -> dict[str, int]:
        """清除沒有被引用的共識版本（#435）：`keep` 之外、且不是該 symbol 最新一筆的明細，以及
        不是該 (symbol, as_of) 當天最新一筆的快照（每日的 point-in-time 稽核紀錄照舊保留）。
        回傳刪除筆數。

        **這個舊原語正常流程不得自動呼叫**（V3.1 收尾；V3.5 起的修剪走 `api_app/consensus_prune.py` 的
        `list_consensus_versions`／`delete_consensus_versions`，有保留期限、引用盤點與重新確認）：呼叫端收集 `keep` 與這裡的刪除之間沒有鎖，收集之後才
        新增的引用（單筆刷新發布、從機會存成劇本、新掃描凍結、分析進行中的單筆）會被刪掉。只能在
        沒有任何人操作、沒有未完成掃描時離線使用；`tests/test_consensus_publish_boundary.py` 釘住這個危險。"""

    def list_consensus_versions(self) -> "list[ConsensusVersionInfo]":
        """全部共識版本的清冊（快照表與明細表合併；修剪規劃用，不讀 JSON 內容）。"""

    def delete_consensus_versions(self, snapshot_ids: Sequence[str]) -> dict[str, int]:
        """依 id 刪除版本（快照與明細兩張表各自刪），回傳 `{"snapshots": n, "details": m}`。**只是刪除原語**：
        哪些 id 能刪由 `api_app/consensus_prune.py` 依引用關係決定，並在同一個交易裡重新確認；V3 形狀的相容鏡像
        （`consensus_snapshots`／`consensus_details`）永遠只有最新值，不受影響。冪等：不存在的 id 略過。"""

    def trim_consensus_mirror(self, *, dry_run: bool = False) -> dict[str, int]:
        """DB-03（#471）：修剪 V3 相容鏡像 `consensus_snapshots`——只刪「V3 程式不會讀、回填也不會再補」的歷史列（同檔同來源有更新的
        鏡像列，而且版本表已有同一時間點或更新的版本）；每檔每個來源最新的一列永遠保留。`dry_run=True` 只計數。
        回傳 `{rows_total, bytes_total, trimmable_rows, trimmable_bytes, deleted_rows}`；沒有鏡像的 adapter（記憶體）全回 0。"""

    def record_maintenance_run(self, *, run_id: str, job: str, mode: str, started_at: str,
                               finished_at: str, report: dict) -> None:
        """維護工作的執行紀錄（V3.5 #463：版本修剪每次——含 dry-run——各一列，Owner 可回頭查）。"""

    def list_maintenance_runs(self, *, job: str | None = None, limit: int = 20) -> list[dict]:
        """最近的維護執行紀錄，新到舊；每列 `{run_id, job, mode, started_at, finished_at, report}`。"""

    def purge_maintenance_runs(self, *, before: str) -> int:
        """刪掉 `started_at < before` 的維護紀錄，回傳筆數。"""

    def snapshot_read(self) -> AbstractContextManager[None]:
        """一致性讀取（#435）：區塊內的多次查詢看到同一個時間點的資料（Postgres REPEATABLE READ
        READ ONLY），不會讀到發布到一半的半新半舊。"""

    def latest_consensus_snapshots(self, symbols: Sequence[str], *,
                                   source: str) -> dict[str, ConsensusSnapshotRecord]:
        """每個 symbol 由 `source` 產生的最新一筆（as_of 最大）。沒有任何
        紀錄的 symbol 不出現在回傳的 dict 裡。一次查完，不逐檔連線。"""

    def latest_consensus_versions(self, symbols: Sequence[str], *,
                                  source: str) -> dict[str, ConsensusVersionRef]:
        """與 `latest_consensus_snapshots` **同一個「最新」排序與來源過濾**，但只回版本識別、不讀快照 JSON
        （DB-01／#469）。沒有任何紀錄的 symbol 不出現在回傳的 dict 裡。"""

    def save_consensus_detail(self, record: ConsensusDetailRecord) -> None:
        """新增一筆明細版本（#435：與 Snapshot 同一個 `snapshot_id`；舊版本由
        `prune_consensus_versions` 清除未被引用的）。"""

    def get_consensus_detail(self, symbol: str) -> ConsensusDetailRecord | None:
        """該 symbol 最新一筆明細；從沒成功更新過回 `None`。"""

    def list_analyst_events(self, symbol: str) -> list[AnalystEventRow]:
        """該 symbol 已保存的全部事件版本（含已被修訂取代的）；沒有資料回空 list（#436）。"""

    def upsert_analyst_events(self, rows: Sequence[AnalystEventRow]) -> None:
        """以 (symbol, firm_norm, event_date, content_hash) 為鍵整列覆寫；呼叫端（`analyst_events.merge_window`）
        負責決定每一列的內容。保存只在既有抓取之後發生，**不產生任何上游請求**（#436）。"""

    def analyst_event_stats(self) -> dict:
        """容量與覆蓋的稽核數字：`rows`、`symbols`、`superseded`、`earliest`（最早事件日）、`bytes`（記憶體實作為 `None`）。"""

    def save_consensus_refresh_state(self, state: ConsensusRefreshState) -> None:
        """覆蓋該 symbol 的嘗試狀態——per-symbol 單一狀態。"""

    def consensus_refresh_states(self) -> dict[str, ConsensusRefreshState]:
        """全部 symbol 的最後一次嘗試狀態（數量 ≈ 母體大小，數百筆以內）。"""

    def get_consensus_refresh_state(self, symbol: str) -> ConsensusRefreshState | None:
        """單一 symbol 的嘗試狀態；從沒嘗試過回 `None`。取得處理中標記後
        重新讀它，才知道別人是不是剛剛已經抓完（LIVE-T3／#398）。"""

    def acquire_consensus_refresh_lease(self, symbol: str, holder: str, *,
                                        now: float, ttl_seconds: float) -> bool:
        """「處理中」標記（LIVE-T3／#398）：同一個 symbol 同一時間只能有一次
        上游呼叫。沒有標記、或既有標記已逾時（`expires_at <= now`，函式中斷
        沒釋放）時原子地取得並回 `True`（到期時間 `now + ttl_seconds`，
        epoch 秒）；別人的標記還沒逾時回 `False`。"""

    def release_consensus_refresh_lease(self, symbol: str, holder: str) -> None:
        """只釋放 `holder` 自己的標記；已被別人（逾時後）取得的不動。"""

    def consensus_refresh_leases(self, *, now: float) -> dict[str, float]:
        """還沒逾時的處理中標記：symbol → 到期時間（epoch 秒）。"""

    def save_opportunity_analysis(self, record: OpportunityAnalysisRecord) -> None:
        """寫入（覆蓋）一檔的背景分析紀錄（V3-03／#412）。"""

    def opportunity_analyses(self) -> dict[str, OpportunityAnalysisRecord]:
        """全部背景分析紀錄：symbol → 紀錄（筆數＝分析過的股票數，最多數百）。"""

    def opportunity_analyses_for(self, symbols: Sequence[str]) -> dict[str, OpportunityAnalysisRecord]:
        """只讀指定股票的背景分析紀錄（DB-01／#469：展開一檔不必把全部分析結果——每列約 25 KB——讀回來）。
        內容與 `opportunity_analyses()` 對同一批 symbol 逐項相同；沒有紀錄的不出現。"""

    def privileged_opportunity_settings(self) -> list[dict]:
        """目前權限為 SU／SA 的 owner 各自存的 `opportunity_search` 設定（沒
        存過的不列）。V3-03（#412）：個人門檻比系統預設寬時，那些股票進有
        額度限制的待計算流程。只回設定內容，不回 owner 資訊。"""

    def opportunity_watch_symbols(self) -> dict[str, str]:
        """**目前權限為 SU／SA** 的 owner 的「我的關注」聯集（V3-02／#411）：
        symbol → 全站最早的 `added_at`（同一檔多人關注只算一次）。「目前權限」
        與 `opportunity_custom_symbols()` 同一套判定；只回 ticker 與時間，不回
        任何 owner 資訊。"""

    def opportunity_custom_symbols(self) -> list[str]:
        """**目前權限為 SU／SA** 的 owner 的 `opportunity_search.custom_symbols`
        聯集（排序、去重）——每日共識更新的母體之一。「目前權限」＝owner
        層級是特權帳號（`owners.role`），或名下任一顆裝置憑證是 SU／SA
        （`browser_identities.role`）；Normal、沒有 owner 紀錄、已被降回
        Normal 的 owner 的清單一律不併入。只回 ticker，不回任何 owner 資訊。"""

    # ---------- Treasury 曲線列快取（PERF-03／#179，per-year） ----------

    def get_treasury_year_cache(self, year: int) -> TreasuryYearCacheEntry | None:
        """該年份尚未有任何嘗試（成功或失敗）時回 `None`。"""

    def save_treasury_year_cache(self, entry: TreasuryYearCacheEntry) -> None:
        """覆蓋該年份既有那一筆——per-year 單一狀態，不是歷史序列。"""

    # ---------- Chain 429 backoff（SCALE-04／#255，provider-global） ----------

    def get_chain_backoff(self, source: str) -> ChainBackoffEntry | None:
        """該來源尚未有任何觀測（成功或限流）時回 `None`。"""

    def save_chain_backoff(self, entry: ChainBackoffEntry) -> None:
        """覆蓋該來源既有那一筆——provider-global 單一狀態，不是歷史
        序列，鍵是 `entry.source`（不分 symbol，見
        `ChainBackoffEntry` docstring）。"""

    # ---------- 資料源設定與 credential（Settings／#124，owner 化 SCALE-13／#264） ----------
    #
    # SCALE-13（#264）起寫入只進 per-owner 表（`owner_settings`／
    # `owner_credentials`／`owner_verifications`）。CLAUDE-DB-HYGIENE-002
    # 退役了 3 張 legacy singleton 表（`data_source_settings`／
    # `provider_credentials`／`provider_verifications`）與 `solo` 的
    # read-through 相容分支：PB-02 之後沒有任何請求會解析成 `solo`，
    # read-through 永遠不會再被觸發；legacy 內容改由 maintenance script
    # 一次性收進 owner-scoped 表（`adopt_legacy_settings()`）後 DROP。

    def get_settings(self, *, owner: str) -> DataSourceSettings | None:
        """這個 owner 從未存過任何設定時回 `None`（呼叫端據此用兩列的
        預設值）。"""

    def save_settings(self, settings: DataSourceSettings) -> None:
        """寫進新表 `owner_settings`，覆蓋既有那一筆——單一狀態，不是
        歷史序列。`settings.owner_id` 必須非 `None`（`require_owner()`
        守門）。"""

    def update_settings(
            self, owner: str,
            mutate: Callable[[DataSourceSettings | None], DataSourceSettings],
    ) -> DataSourceSettings:
        """原子的「讀 → 改 → 寫」：鎖住這個 owner 的設定（Postgres：同一個
        交易裡的 advisory lock＋列鎖；記憶體：互斥鎖），把目前的值（從沒
        存過是 `None`）交給 `mutate`，存下它回傳的新值並回傳。同一 owner
        的並發更新因此依序執行，各自的部分更新都不會被另一個蓋掉（lost
        update）。`mutate` 拋例外 → 什麼都不寫、例外原樣往外拋。回傳值的
        `owner_id` 必須就是 `owner`。"""

    def get_credential(self, provider: str, *, owner: str) -> ProviderCredential | None: ...

    def save_credential(self, cred: ProviderCredential) -> None:
        """寫進新表 `owner_credentials`，同一個 (owner, provider) 重複
        寫入即覆蓋（換 token 就是這條路徑）。`cred.owner_id` 必須非
        `None`。"""

    def delete_credential(self, provider: str, *, owner: str) -> bool:
        """回傳是否真的刪了東西（本來就沒存過回 `False`）。

        一併清掉該 (owner, provider) 的驗證結果——那筆結果講的是
        「**那把** token 能不能用」，token 沒了它就失去意義，留著會讓
        設定頁在沒有 credential 的情況下顯示「已連線」。"""

    # ---------- 歷史 IV 觀測快取（#129，per-symbol） ----------

    def save_iv_observation(self, obs: IvObservation) -> None:
        """同一 (symbol, 日期) 重複寫入即覆蓋（冪等）。"""

    def iv_observation_dates(self, symbol: str) -> list[str]:
        """這個 symbol 已經有哪些日期（遞增）。

        **不回傳曲面本身**：backfill 只需要知道「還缺哪幾天」，為此把
        數十天、每天數千筆的資料整包撈出來是離譜的浪費。"""

    def iv_observations(self, symbol: str) -> list[IvObservation]:
        """依日期遞增回傳該 symbol 的全部觀測。"""

    def get_iv_backfill_run(self, symbol: str) -> IvBackfillRun | None:
        """該 symbol 最近一次 backfill 批次；從未跑過回 `None`。"""

    def save_iv_backfill_run(self, run: IvBackfillRun) -> None:
        """覆蓋該 symbol 既有那一筆——單一狀態，不是歷史序列。"""

    def get_verification(self, provider: str, *, owner: str) -> ProviderVerification | None:
        """從未測過時回 `None`（＝「未設定」或「尚未驗證」）。"""

    def save_verification(self, v: ProviderVerification) -> None:
        """寫進新表 `owner_verifications`，覆蓋該 (owner, provider)
        既有那一筆——單一狀態，不是歷史序列。`v.owner_id` 必須非
        `None`。"""

    def owner_settings_bundle(self, owner_id: str) -> OwnerSettingsBundle:
        """這個 owner 名下 3 張 singleton／provider 表的全部內容——搬遷前
        的衝突比對用（`settings_bundle_merge_plan()`）。沒有任何資料時回
        一個全空的 bundle，不是 `None`。"""

    def legacy_settings_bundle(self) -> OwnerSettingsBundle | None:
        """CLAUDE-DB-HYGIENE-002：3 張已退役 legacy singleton 表
        （`LEGACY_SINGLETON_TABLES`）現在還實體存在時，回它們的內容；
        全都不存在（已 DROP，或從來沒有這些表的後端）時回 `None`。
        純讀取，只給 maintenance 用。"""

    def adopt_legacy_settings(self, owner: str) -> dict[str, int]:
        """把 legacy singleton 表的內容收進 `owner` 的 owner-scoped 表——
        **只補 owner 還沒有的那幾列，絕不覆蓋**（owner-scoped 表是
        SCALE-13 起的 canonical 來源，可能比 legacy 新）。legacy 表不存在
        時是 no-op。回傳 `{"settings": 0|1, "credentials": N,
        "verifications": M}`。"""

    # ---------- Exact-contract 歷史 IV 快取（HIVT-02／#153） ----------

    def get_contract_history(self, contract_symbol: str) -> ContractHistory | None:
        """該 exact contract 尚未有任何觀測快取時回 `None`。"""

    def save_contract_history(self, history: ContractHistory) -> None:
        """同一 `contract_symbol` 重複寫入即覆蓋（冪等）——整份觀測史是
        單一狀態，不是逐日一筆。"""

    # ---------- Application diagnostics（DG-02／#145） ----------

    def append_diagnostic(self, event: DiagnosticEvent) -> None:
        """寫入一筆診斷事件。**trim-on-write**：寫入後只保留全域最新
        `diagnostics.RETENTION_LIMIT` 筆，較舊的直接淘汰——不是靠背景
        清理 job（serverless 沒有地方掛），上限因此是結構性的。"""

    def append_diagnostics(self, events: list[DiagnosticEvent]) -> None:
        """批次版（PERF-02／#178）——與單筆版 `append_diagnostic()` 並存，
        不取代（既有呼叫端／測試直接呼叫單筆版的地方不受影響）。同一份
        trim-on-write 語意：整批寫完後只保留全域最新
        `diagnostics.RETENTION_LIMIT` 筆，跟逐筆呼叫單筆版比較，最終
        保留集合完全一致。空清單是合法的 no-op。"""

    def list_diagnostics(self, *, limit: int = 50,
                         owner: str) -> list[DiagnosticEvent]:
        """最新在最上（依寫入順序反排），只回落盤時記到這個 owner
        名下的事件（SCALE-11，`owner` 必填 keyword-only）。"""

    def clear_diagnostics(self, *, owner: str) -> int:
        """清空這個 owner 名下的診斷事件，回傳清掉的筆數
        （SCALE-11——過去無條件清空全部 owner 的資料，是本票明文點名
        「不得漏 diagnostics」的另一個既有開放面）。"""

    # ---------- Ownership A-1 Expand（SCALE-06／#256） ----------

    def backfill_missing_owner_ids(self, owner_id: str) -> dict[str, int]:
        """對 5 張 row-scoped 表（`scenarios`／`results`／`snapshots`／
        `events`／`diagnostics`——SCALE-06／#256 原始 5 張；SW-12／
        #342 前還多一張 SCALE-14／#265 補上的 `narrow_history`，該表
        隨 Spread 淨成本走勢功能整個退休一併移除）**既有**
        `owner_id IS NULL` 的列，整批補上 `owner_id`。回傳
        `{table_name: 更新筆數}`。

        冪等、可重跑：條件式的 `WHERE owner_id IS NULL` 讓重跑只影響
        「還沒補過」的列，不會覆蓋已經有值（含未來若真的支援多重
        owner）的既有資料，重跑第二次全部回 0。**這 5 張表以外的表
        （3 張 singleton user tables、system-wide 市場事實表、
        `chain_backoff`）本方法不觸碰**——見票面範圍界線。

        ⚠ **SCALE-11（#262）部署順序（`/code-review` Spec 軸點名的
        風險，記錄於此供部署前查核）**：一旦 SCALE-11 的 owner query
        boundary 上線（`require_owner()` 等機制強制拒絕 `owner=None`，
        `get_scenario()`／`archive_scenario()` 等改用逐字比對
        `owner_id`），`owner_id IS NULL` 的舊列會對**任何**已解析出的
        身分（含 `identity.SOLO_OWNER`＝`"solo"`）永遠比對失敗——不是
        「讀不到」而已，是連 `_require()` 這個 chokepoint 都會回
        404，等於那些劇本連編輯／封存／刷新都做不到。這是刻意的
        fail-closed 設計，**不是遺漏**，但正式環境部署 SCALE-11 之前
        必須先完成 NULL-owner 救援（CLAUDE-DB-HYGIENE-002 起由
        `scripts/repair_production_data_lifecycle.py` 只救劇本血緣）——
        順序顛倒會讓既有存量資料看起來像全部憑空消失。"""

    # ---------- Ownership A-1 Contract（SCALE-13／#264） ----------

    def owner_id_null_counts(self) -> dict[str, int]:
        """AC-5：對「5＋3 共 8 張 user tables」各自回報目前還有幾筆
        `owner_id IS NULL`——結構性核對用，不是拿來觸發任何行為。

        **5 張**＝SCALE-06 原始 row-scoped 表（`scenarios`／`results`／
        `snapshots`／`events`／`diagnostics`，跟 `backfill_missing_
        owner_ids()` 同一份清單——票面（#264）明文只算「5＋3」，
        SCALE-09／14 才出現的 `narrow_history` 不在這張票枚舉的表列
        裡，本方法刻意不多加；該表已隨 SW-12／#342 Spread 淨成本走勢
        功能退休整個移除，這句話現在恆真）。**3 張**＝
        本票新增的 `owner_settings`／`owner_credentials`／
        `owner_verifications`——它們的 `owner_id` 是 PK 的一部分，
        Postgres／記憶體兩邊都結構上不可能存在 NULL（查詢它們只是
        為了讓呼叫端用同一份 8 表清單一次核對完畢，不必另外記得
        哪 3 張不必查），因此**恆為 0**，不是假設出來的。

        本票**刻意不**把這 5 張既有表的 `owner_id` 收斂成 DB 層級
        `NOT NULL`（`ALTER COLUMN ... SET NOT NULL`）——這 5 張表的
        `owner_id IS NULL` 目前是被至少 14 處既有 storage 契約測試
        （`tests/test_storage_contract.py`）刻意寫入、用來模擬「尚未
        backfill 的舊列」以驗證 `backfill_missing_owner_ids()` 冪等性
        與 SCALE-11 fail-closed 行為本身正確性的必要手段；對 Postgres
        後端加上硬性 `NOT NULL` 會讓這些測試全數以
        `NotNullViolation` 失敗，等於為了一個 AC-5 字面上沒有要求
        （AC-1～AC-7 沒有任何一條要求 DB 層級約束）的額外保證，犧牲
        既有、仍在使用中的回歸覆蓋。SCALE-11 的 `require_owner()`
        fail-closed 讀取路徑已經達成同等的實務保證——任何
        `owner_id IS NULL` 的舊列對任何身分都永久查不到，這正是
        NOT NULL 想要的行為，只是強制點不同（應用層而非 schema
        層）。這是刻意記錄的取捨，Owner 若仍要 DB 層級約束，需要先
        另開一票把那些測試改成不依賴 dataclass 建構式寫入 NULL（例如
        改用繞過型別驗證的原生 SQL helper），非本票能安全一併完成。"""

    # ---------- solo → Owner 一次性遷移（PB-03／#295，Anonymous
    # Public Beta） ----------

    def migrate_owner(self, *, from_owner: str, to_owner: str) -> dict[str, int]:
        """把 `from_owner` 名下全部資料搬到 `to_owner`（涵蓋
        `_OWNER_SCOPED_TABLES` 這 9 張表：`scenarios`／`results`／
        `snapshots`／`events`／`diagnostics`／`current_results`／
        `owner_settings`／`owner_credentials`／`owner_verifications`）。

        CLAUDE-DB-HYGIENE-002（修 audit P1-A）：

        - **原子**：整個搬遷在一個 `transaction()` 裡，任何一步失敗都
          整批 rollback，不會留下半搬遷狀態。
        - **先預檢、再寫入**：3 張 singleton／provider 表用
          `settings_bundle_merge_plan()` 比對——target 沒有就照搬；內容
          等價就當作已經搬過（丟掉 source 那一列）；內容不同就在第一次
          寫入之前拋 `OwnerMigrationConflict`，零寫入。**絕不**替使用者
          挑一把 credential。
        - **冪等**：搬過一次後 `from_owner` 底下已無列，重跑全部回 0。
        - 兩個後端語意一致（契約測試同時跑）。

        回傳 `{table_name: 受影響列數}`（等價而被丟掉的 source 列也算
        進該表的數字——結果一樣是「這一列現在由 target 持有」）。"""

    def claim_null_owner_lineage(self, *, to_owner: str,
                                 legacy_owners: Sequence[str] = (),
                                 dry_run: bool = False) -> dict[str, int]:
        """CLAUDE-DB-HYGIENE-002：救援 SCALE-06 backfill 之前遺留的
        `owner_id IS NULL` 劇本血緣——**只**限劇本本身與它的子列，不做
        全庫 NULL→owner 的通用轉換（無關的 NULL diagnostics、
        `scenario_id IS NULL` 的 events、指向不存在劇本的子列一律不碰）。

        1. `scenarios.owner_id IS NULL` → `to_owner`（archived 狀態、
           時間戳、id 全部保留）。
        2. 子表（`SCENARIO_CHILD_TABLES`）裡，`owner_id IS NULL` 且所屬
           劇本現在由 `to_owner` 持有的列 → `to_owner`（包含原本就屬於
           `to_owner` 的劇本底下殘留的 NULL 子列）。

        預檢（第一次寫入之前）：NULL 劇本底下若有子列掛在
        `to_owner`／`legacy_owners`／NULL 以外的某個 owner 名下 →
        `OwnerMigrationConflict`，零寫入。原子、冪等。回傳
        `{table_name: 更新筆數}`。

        `dry_run=True`：同樣的預檢，但不寫入，回傳「會更新幾筆」——把
        `legacy_owners` 名下的劇本也當成「搬遷後會歸 `to_owner`」來數
        （maintenance 的 dry-run 在 solo 還沒搬之前就要預估）。"""

    def lineage_report(self, owner_id: str) -> LineageReport:
        """這個 owner 名下劇本血緣的一致性核對（純讀取），maintenance 的
        post-condition 用。"""

    def transaction(self) -> AbstractContextManager[None]:
        """CLAUDE-DB-HYGIENE-002：把一串 Storage 呼叫包成一個原子單位——
        區塊內任何例外都讓區塊內的全部寫入 rollback。巢狀呼叫會併入最外層
        的那一個（內層不是獨立的交易）。給 maintenance 這種「多步驟、
        不得留下半狀態」的操作用；一般 request 路徑不需要。"""

    def owner_row_counts(self, owner_id: str | None) -> dict[str, int]:
        """`_OWNER_SCOPED_TABLES` 9 張表各有幾列屬於 `owner_id`
        （`None` ＝ `owner_id IS NULL`）。純讀取，maintenance 的 dry-run／
        before-after 摘要用。"""

    def table_row_counts(self) -> dict[str, dict]:
        """每張 code 認得的表：`{"rows": N, "bytes": B | None}`（`bytes`
        只有 Postgres 量得到）。純讀取。"""

    # ---------- 資料生命週期 retention（CLAUDE-DB-HYGIENE-002） ----------
    #
    # 每個 purge 方法都支援 `dry_run=True`（只數、不刪），回傳「會刪／
    # 已刪」的列數；時間一律由呼叫端傳入 ISO 字串（storage 零 wall-clock）。

    def snapshot_timestamps(self, scenario_id: str, *, owner: str) -> list[str]:
        """這個劇本目前還留著原始快照的 `analyzed_at`（遞增）。窄查詢，
        不撈 snapshot 本體。"""

    def purge_snapshots(self, *, historical_since: str, max_historical: int,
                        dry_run: bool = False) -> int:
        """Snapshot bounded retention：

        - 每個劇本**最新**那一份（`analyzed_at` 最大）永遠保留，
          `current_results.analyzed_at` 指到的那一份也永遠保留
          （raw-data／CSV 的唯一來源）；
        - 其餘「歷史份」同時受兩個上限約束（取較緊者）：只留
          `analyzed_at >= historical_since` 的，而且每個劇本最多
          `max_historical` 份（新的優先）；
        - 已封存的劇本同一套規則；刪除劇本本來就會刪光它的快照。

        對應的 `results` fact 列不受影響（輕量歷史 ledger）。"""

    def result_view_stats(self) -> dict[str, int]:
        """`results`（fact ledger）上仍帶著 SCALE-16 之前完整 `view` 的
        列：`with_view`（總數）、`missing_fact_context`（6 個 SCALE-01
        fact 欄位不齊）、`clearable`（fact 欄位齊全、可以安全清掉 view）。"""

    def clear_historical_result_views(self, *, dry_run: bool = False) -> int:
        """把 `results.view` 設成 NULL——**只**限 SCALE-01 fact context
        6 個欄位都已經齊全的列（fact 還沒補齊的列保留 view，由呼叫端回報
        「無法 backfill」的數量）。`current_results.view` 完全不碰。"""

    def purge_role_sessions(self, *, revoked_before: str, issued_before: str,
                            dry_run: bool = False) -> int:
        """刪掉兩種已經不可能再被使用的 role session：`revoked_at <
        revoked_before`（撤銷超過保留期），以及 `issued_at <
        issued_before`（已超過 role cookie 的 Max-Age，瀏覽器不可能再
        送出這顆 token）。有效、未過期的 session 一律不動。"""

    def purge_audit_events(self, *, before: str, dry_run: bool = False) -> int:
        """刪掉 `ts < before` 的 Super User audit 紀錄（保留窗之外）。"""

    def purge_events(self, *, before: str, dry_run: bool = False) -> int:
        """刪掉 `ts < before` 的 scenario events（保留窗之外）。只碰
        `events` 表，劇本本身與它的結果／快照完全不受影響。"""

    def retired_tables_present(self) -> list[str]:
        """`RETIRED_TABLES` 裡目前還實體存在的表（依清單順序）。"""

    def drop_retired_tables(self, tables: Sequence[str]) -> list[str]:
        """DROP `tables`（必須是 `RETIRED_TABLES` 的子集，否則拋
        `ValueError`）裡目前還存在的表，回傳真的 DROP 掉的那幾張。"""

    # ---------- Owner-wide 刪除原語（PB-04／#296，Anonymous Public
    # Beta） ----------

    def delete_owner(self, owner_id: str, *,
                     reason: str = "deleted") -> dict[str, int]:
        """把 `owner_id` 名下全部資料徹底清除——沿用
        `migrate_owner()` 那份 9 張表清單（本站目前**唯一**「owner-
        scoped 表清單」，兩個方法共用，見兩後端實作裡的
        `_OWNER_SCOPED_TABLES` 常數／等義結構），**外加**
        `browser_identities`／`owners` 兩張身份基礎表本身——本方法是
        本站第一個、也是目前唯一一個「刪掉一個 owner」的原語，
        PB-08（閒置清理排程）與 PB-10（Super User 刪除他人資料）都
        直接呼叫它，不是各自重寫一份可能漂移的複本。

        **明確不觸碰**的 shared market facts 表（system-wide，與任何
        單一 owner 無關）：`rate_cache`／`treasury_year_cache`／
        `dividend_cache`／`chain_backoff`／`operational_metrics`／
        `contract_iv_history`／`iv_observations`／`iv_backfill_runs`／
        `consensus_snapshots`／`consensus_refresh_state`／
        `consensus_refresh_leases`／`consensus_details`
        ——這些表結構上沒有 `owner_id` 欄位。

        **單一交易內完成**（postgres 無 FK cascade，全部手動
        DELETE，避免任一張表刪到一半中斷留下半刪狀態）。

        刪掉 `browser_identities`／`owners` 是刻意的：自助刪除
        （PB-04）之後不得留下一顆指向已刪除 owner 的 cookie——下一次
        帶著那顆舊 cookie 的請求在 `resolve_owner_by_token()` 會查
        不到，直接走 PB-02（#294）既有的「token 查不到＝新訪客」
        lazy-creation 路徑自動拿到一個全新身份，不需要另外設計一套
        「重新簽發」邏輯。

        回傳 `{table_name: 受影響列數}`，含 `owners`／
        `browser_identities` 兩張，以及 `rate_limits`（這個 owner 的
        per-owner quota 計數列，scope = `OWNER_RATE_LIMIT_SCOPE`）與
        `feedback`（這個人送過的意見回饋，CLAUDE-BETA-LAUNCH-FINAL-001：
        **去識別化**成 `owner_id = None`、內容保留——匿名閒置清理也呼叫
        本方法，直接刪會讓封測回饋悄悄消失），共 14 個鍵。這個 owner_id 本來就
        不存在時，全部鍵值皆為 0（不拋錯——「刪除一個不存在的東西」
        視同已經達成目標狀態，冪等）。"""

    def reset_beta_data(self, *,
                        keep_metrics: Sequence[tuple[str, str]] = ()) -> dict[str, int]:
        """CLAUDE-BETA-LAUNCH-FINAL-001：封測清場——回到「乾淨封測狀態」，
        不是 DROP 任何表。**單一交易**，任何一步失敗整批 rollback。

        刪除：
        - 劇本產品資料**全部**（不分 owner，含 protected owner 與 legacy
          NULL owner 的列）：`scenarios`／`results`／`current_results`／
          `snapshots`／`events`／`diagnostics`。
        - 非 protected owner 本身與它的 `browser_identities`、
          `owner_settings`／`owner_credentials`／`owner_verifications`。
        - `rate_limits` 全部（per-owner quota、source burst、登入嘗試、
          過期 bucket）；`operational_metrics` 全部，**除了**
          `keep_metrics` 列出的 `(metric, bucket)`（呼叫端用它保住今天的
          `chain_fetch_count`——global vendor fuse 唯一的真相來源，清掉
          等於用 reset 把今天的 vendor 預算歸零）。
        - protected owner 的 `last_activity_at` 歸 `None`。
        - `feedback` 全部（封測回饋跟封測數據一起歸零）。

        保留：protected owner 本身、它的 browser identity 與 provider
        settings／credentials／verifications；`role_sessions`（執行 reset 的
        Super Admin 不會被自己踢出去）；`superuser_audit_log`；全部 shared
        market cache（rate／dividend／treasury／IV／contract history／
        chain_backoff／analyst consensus）。

        回傳 `{名稱: 受影響列數}`（`owner_activity` 是被歸零的 protected
        owner 數）。冪等：已經是乾淨狀態時全部為 0。"""

    # ---------- Owner registry ＋ Browser Identity（PB-01／#292，
    # Anonymous Public Beta，expand，零行為變更） ----------

    def get_owner(self, owner_id: str) -> Owner | None:
        """這個 owner_id 尚未在 `owners` 表建立過列時回 `None`——既有
        `SOLO_OWNER`（`"solo"`）在本票之前從未寫進這張新表，因此本票
        上線當下對它呼叫這個方法也會回 `None`（純粹反映這張表是全新
        的，不代表 solo owner 不存在——它仍然活在既有 5+1 張表裡）。"""

    def resolve_owner_by_token(self, token: str) -> str | None: ...

    def resolve_credential(self, token: str) -> ResolvedCredential | None:
        """UNIFIED-IDENTITY-001：請求解析用——一次查詢拿到 token 對應的
        user、它的權限與 `cookie_issued_at`。token 不存在回 `None`。"""

    def set_owner_role(self, owner_id: str, role: str) -> None:
        """更新 owner 層級的權限標記（`normal`／`superuser`／`superadmin`）。
        CROSS-DEVICE-ACCOUNT-001 起它只代表「這是特權帳號」（匿名清理與
        Beta Reset 跳過它），請求的權限看憑證（`set_credential_role()`）；
        只有 DI 覆寫身分的測試路徑仍以它當權限。owner 不存在時安靜地什麼
        都不做。"""

    def set_credential_role(self, token: str, role: str | None) -> None:
        """CROSS-DEVICE-ACCOUNT-001：設定這顆憑證的權限（`None`＝normal）。
        token 不存在時安靜地什麼都不做。"""

    def add_browser_identity(self, identity: BrowserIdentity) -> None:
        """CROSS-DEVICE-ACCOUNT-001：替**既有** owner 再綁一顆裝置憑證（登入
        主帳號）。一個 owner 可以有任意多顆；token 是 PK，撞到時照資料庫的
        PK 違反行為處理（呼叫端用密碼學安全隨機值產生）。"""

    def delete_browser_identity(self, token: str, *,
                                reason: str = "rotated") -> bool:
        """作廢一顆憑證（重新登入的輪替、登出主帳號）。回傳是否真的刪到。
        同一交易內先留墓碑（`reason`，見 `identity_token_hash()`）。"""

    def lookup_identity_tombstone(self, token: str) -> str | None:
        """IRI-04：這顆（伺服器已不認得的）token 以前是不是被我們自己作廢
        的——是就回作廢原因（`IDENTITY_TOMBSTONE_REASONS` 之一），不是回
        `None`。只在「兩份憑證都查不到」的路徑上查一次。"""

    def purge_identity_tombstones(self, *, before: str,
                                  dry_run: bool = False) -> int:
        """刪掉 `deleted_at < before` 的墓碑（保留窗＝cookie 最長壽命，瀏覽
        器已不可能再送出那顆 token）。"""

    def get_main_account(self) -> str | None:
        """主帳號的完整 owner_id（持久對應，`main_account` 單列表）；還沒
        建立時回 `None`。"""

    def set_main_account(self, owner_id: str, *, now: str,
                         expected: str | None) -> str:
        """compare-and-set：目前的對應等於 `expected`（`None`＝還沒有）時才
        改成 `owner_id`。回傳寫入後**實際**的主帳號——並發下兩台裝置同時
        建立時只會有一個贏，輸的那邊拿到贏家，自己再併進去。"""

    def get_system_setting(self, key: str) -> dict | None:
        """全站層級設定（`system_settings`，V3.1-T1／#421）：不屬於任何 owner。
        存在時回 `{"value": <JSON>, "updated_at": ISO}`，沒存過回 `None`。"""

    def set_system_setting(self, key: str, value: object, *, now: str) -> None:
        """覆寫一筆全站設定（單鍵單值，JSON 可序列化）。"""

    def try_start_job_run(self, run: "JobRun", *, budget: float | None,
                          stale_before: str) -> tuple[bool, dict]:
        """原子地「檢查每日 CPU 預算＋插入一列」（V3.1-T5／#422）。`budget` 為
        `None` 時只記錄、不擋；否則今日已用（含預留）≥ `budget` 就拒絕並**不**
        插入。`stale_before`（ISO）之前開始卻沒結束的列視為已結束、以預留成本入帳
        （函式被平台中止的動作不會永遠占著預算）。回傳 (是否放行, 帳)。"""

    def finish_job_run(self, run_id: str, fields: dict) -> bool:
        """更新一列的結果欄位並寫入 `finished_at`（`fields` 內給）。列不存在回 False。"""

    def list_job_runs(self, *, limit: int = 20, job: str | None = None,
                      trigger: str | None = None) -> list["JobRun"]:
        """最近的執行紀錄，新到舊。"""

    def job_runs_ledger(self, budget_day: str, *, stale_before: str) -> dict:
        """某個 budget_day 的 CPU 帳：`cpu_finished`、`cpu_reserved`、
        `cpu_over_budget`、`runs`。已用＝`cpu_finished + cpu_reserved`。"""

    def purge_job_runs(self, before: str) -> int:
        """刪掉 `started_at < before` 的列，回傳刪掉幾列（保留 180 天）。"""

    # ---------- 手動全量掃描的進度（V3.1-T8／#425） ----------

    def create_scan_run(self, run: "ScanRun") -> bool:
        """開一個新掃描；同一代狀態值（V3.1 `running`／`interrupted`、V3.2 `running_v2`／
        `interrupted_v2`）已經有未完成的掃描時不建立並回 `False`（原子：並行的兩個「刷新全部」只有
        一個會成功；兩代各有自己的部分唯一索引）。"""

    def get_scan_run(self, scan_id: str) -> "ScanRun | None":
        """依 id 取一個掃描。"""

    def open_scan_run(self) -> "ScanRun | None":
        """目前未完成的掃描（V3.1 的 `running`／`interrupted`，或 V3.2 的 `running_v2`／
        `interrupted_v2`，取較晚開始的）；沒有回 `None`。"""

    def open_scan_runs(self) -> "list[ScanRun]":
        """全部未完成的掃描（兩代狀態值各至多一個），較晚開始的在前。V3.2 程式用它處理「V3.1 形狀的
        未完成掃描」的轉換；回滾後的 V3.1 程式只看得到自己那一代。"""

    def latest_published_scan(self) -> "ScanRun | None":
        """最近一次發布（`complete`／`partial`，有 `published_at`）的掃描。"""

    def update_scan_run(self, scan_id: str, fields: dict) -> bool:
        """更新掃描的欄位（`status`／`step`／`metrics`…）；找不到回 `False`。`abandoned` 是終態：帶 `status` 的
        更新對已放棄的掃描一律不生效、回 `False`（晚到的結算不得把它寫回進行中，#481）。"""

    def put_scan_items(self, scan_id: str, items: "list[ScanItem]") -> None:
        """凍結入選名單時一次寫入全部項目（已存在的 (scan, symbol, step) 不覆蓋）。"""

    def update_scan_item(self, scan_id: str, symbol: str, fields: dict, *,
                         step: str = "options") -> bool:
        """每完成一檔就更新那一列。"""

    def list_scan_items(self, scan_id: str) -> "list[ScanItem]":
        """依 `position` 排序的全部項目。"""

    def purge_scan_runs(self, before: str, *, dry_run: bool = False) -> dict:
        """DB-04（#472）：清掉**已結束**且結束時間（`finished_at`，沒有就 `updated_at`／`started_at`）早於 `before` 的掃描與它的
        項目（同一個交易）。**永遠保留**：①未完成的掃描（`running`／`interrupted`／`running_v2`／`interrupted_v2`，含等待額度、
        限流、手動暫停、異常中斷與背景任務停滯——它們隨時可以續跑）；②最近一次已發布的掃描（排行榜頂端的「完整結果／部分結果」
        標示讀它）。判斷與刪除在同一個敘述裡完成（刪除時再確認一次狀態），與背景任務的續跑沒有競態。冪等。
        `dry_run=True` 只計數。回傳 `{scans, items, bytes, protected_open, protected_latest}`（`scans`／`items`／`bytes` 是
        刪掉的——dry-run 時是「會刪」的；兩個 `protected_*` 是「已超過期限、卻因保護而留下」的掃描數）。"""

    def owners_with_id_prefix(self, prefix: str) -> list[Owner]:
        """owner_id 以 `prefix` 開頭的 owner（字面比對，`_`／`%` 不是萬用
        字元）。主帳號第一次建立對應時用。"""

    def absorb_owner(self, source: str, *, into: str, now: str) -> dict[str, int]:
        """CROSS-DEVICE-ACCOUNT-001：把 `source` 名下全部資料安全併進 `into`
        （已經有匿名劇本的裝置登入主帳號時），單一交易：

        - 劇本與它的結果／current results／快照／事件、診斷、意見回饋全部
          改掛 `into`（所屬劇本歸 `into`、自己 owner 是 NULL 的子列一併補上）；
        - 三張設定表：`into` 沒有的直接搬過去；`into` 已經有的保留
          `into` 的，`source` 那一列完整存進 `owner_merge_archive`（不覆蓋
          主帳號、也不遺失）；
        - 刪掉 `source` 的 browser identity（**不**改綁）、per-owner quota
          計數列與 owner 列本身。

        回傳各表受影響的列數。`source == into` 或 `source` 不存在時什麼都
        不做。"""

    def mark_owner_cookie_issued(self, token: str, *, now: str) -> None:
        """IDENTITY-FIX-002：記下這次回應已把 token 以固定期限 cookie
        簽給瀏覽器。token 不存在時安靜地什麼都不做。"""

    def create_owner_with_token(self, owner: Owner,
                                identity: BrowserIdentity) -> None:
        """依 cookie token 建立新 owner＋token（spec §3／§4 的唯一建立
        路徑）——兩筆寫入視為同一次邏輯操作的兩半，呼叫端（PB-02）保證
        `identity.owner_id == owner.owner_id`。`token`／`owner_id`
        皆須事先確定不存在（呼叫端用密碼學安全隨機來源產生，衝突機率
        可忽略），本方法**不**檢查衝突後靜默覆寫——衝突時兩後端各自
        按資料庫既有的 PK 違反行為處理（不吞掉、不假裝成功）。"""

    def touch_browser_identity(self, token: str, *, now: str) -> bool:
        """續命 `last_seen_at`。回傳是否真的更新到東西（token 不存在
        時回 `False`，呼叫端據此判斷這把 cookie 已失效，需要走建立新
        owner 的路徑）。"""

    def touch_owner_activity(self, owner_id: str, *, now: str) -> None:
        """更新 `last_activity_at`。owner 不存在時安靜地什麼都不做
        （不拋錯）——「哪些動作算 activity」與「activity 發生時 owner
        是否保證已存在」都是 PB-02／PB-08 的範圍，本方法只負責寫入這
        個值，不對呼叫時機做任何假設。"""

    def set_owner_protected(self, owner_id: str, protected: bool) -> None:
        """讀寫 `protected` 旗標的寫入半邊；讀取走 `get_owner()`。owner
        不存在時安靜地什麼都不做（不拋錯，理由同 `touch_owner_
        activity()`）。"""

    def claim_browser_token(self, token: str, owner: Owner, *,
                            now: str) -> tuple[str, bool]:
        """SECURITY-FIX-01（deferred owner creation）：把一顆「還沒綁定
        任何 owner」的 cookie token 原子地綁到一個新 owner 上。
        TOKEN-REPLAY-FIX-001：token 若有墓碑（已作廢）→ 拋 `RevokedCredential`，
        不 insert。

        回傳 `(實際綁定的 owner_id, 這次是不是真的新建)`。同一顆 token
        若已經被綁定（包含同一瞬間另一個 serverless instance 搶先綁定），
        **不建立新 owner**，直接回既有的 owner_id 與 `False`——正確性
        建立在 `browser_identities.token` 這個 PK 上，不靠任何
        process-local lock，因此多個 instance 同時首次寫入也只會得到
        一個 owner。"""

    def owner_lifecycle_facts(self) -> list[OwnerLifecycleFacts]:
        """全部 owner 的清理判定原始事實（見 `OwnerLifecycleFacts`），
        一次查詢取得。本方法不套用任何判準——判準在
        `api_app.anonymous_lifecycle.classify()`，這裡只供事實。"""

    def rate_limit_consume(self, buckets: Sequence[RateLimitBucket]) -> int | None:
        """SECURITY-FIX-02：短時間窗濫用計數的「檢查＋扣一次」，**跨所有
        bucket 原子、全有或全無**。

        任何一個 bucket 已經達到上限就回那個 bucket 在 `buckets` 裡的
        索引、**全部都不扣**；全部還有額度才全部加一、回 `None`。呼叫端
        因此可以把「這一次上游抓取」要過的每一層（per-owner、source、
        new-owner tier）一次交進來：被任何一層擋下的那次，不會先在前面
        幾層被扣掉額度——額度只算真的放行（＝真的打上游）的那幾次。

        並發下是精確的，不是軟性上限：多個 serverless instance 同時扣
        同一格時，後到的會等先到的交易結束再讀到新的計數（Postgres 用
        列鎖、依主鍵順序上鎖避免死結；記憶體後端用 lock）。"""

    def rate_limit_count(self, bucket: RateLimitBucket) -> int:
        """這個計數格目前的次數（不扣、不建立；沒有這一列＝0）。LIVE-T3
        （#398）的每日上游呼叫上限沿用 `rate_limit_consume()` 這套計數，
        狀態 API 用本方法讀今天已用了幾次。"""

    def purge_rate_limits(self, *, before_epoch: int) -> int:
        """刪掉視窗在 `before_epoch` 之前就已經結束的計數列，回傳刪了
        幾列。source 狀態因此不會被永久保存。"""

    def list_owners(self) -> list[Owner]:
        """跨 owner 的列舉逃生門——供 PB-08 依 lifecycle 條件（例如
        `last_activity_at` 早於某個截止日、且 `protected` 為否）掃描
        待清理的 owner。本方法本身**不套用任何 lifecycle 判準**，只是
        原樣回傳全部 owner 列；篩選邏輯留給 PB-08（沿用既有
        `list_scenarios(owner=None)`／`result_history(owner=None)`
        「刻意的跨 owner 逃生門，語意由呼叫端決定」先例）。"""

    def lock_owners(self, owner_ids: Sequence[str]) -> list[Owner]:
        """CLAUDE-BETA-LAUNCH-FINAL-001：在目前的 `transaction()` 裡讀出並
        **鎖住**這些 owner 列（Postgres `SELECT ... FOR UPDATE`）直到交易
        結束——批次刪除據此檢查 `protected`，之後別人才改得動旗標，檢查與
        刪除之間不會有空窗。不存在的 id 直接略過。"""

    def list_protected_owners(self) -> list[Owner]:
        """只回 `protected=True` 的 owner（#345 A-4）。Historical IV 每次
        請求都要找「那一個」protected owner——用這個窄查詢，不必每次把
        整張 `owners` 表載進記憶體。判準（恰好一個才算數）仍在
        `api_app.main._the_protected_owner_id()`，這裡只負責篩出候選。"""

    # ---------- Role session（AUTH-01／#308，三層角色模型） ----------
    #
    # 本區塊是 spec #307 的儲存層地基，**純 expand**——不接任何 HTTP
    # 端點、不讀任何環境變數、不修改 `identity_resolver()` 或既有
    # `is_superuser()` 行為。呼叫端（AUTH-02）負責產生 token（沿用
    # 既有 `secrets.token_urlsafe(32)` 慣例，比照 `create_owner_
    # with_token()` 的既有分工：token 由呼叫端生成，Storage 只負責
    # 存取）與比對密碼，這裡只回答「這個 token 現在算哪個角色、還
    # 有沒有效」。
    #
    # **UNIFIED-IDENTITY-001 起 runtime 不再讀寫 role session**——權限改掛
    # 在 user 記錄上（`Owner.role`／`set_owner_role()`）。這裡只留下寫入
    # （測試種舊資料）與 `purge_role_sessions()`（既有舊列的保留期清理），
    # 表本身保留不刪。

    def create_role_session(self, session: RoleSession) -> None:
        """寫入一筆全新的 role session（呼叫端已生成 token、決定好
        `role`）。token 須事先確定不存在（呼叫端用密碼學安全隨機來源
        產生，衝突機率可忽略）——本方法不檢查衝突後靜默覆寫，衝突時
        兩後端各自按資料庫既有的 PK 違反行為處理。"""

    # ---------- Super User audit trail（PB-10／#301） ----------

    def append_audit_event(self, event: SuperUserAuditEvent) -> None:
        """寫入一筆 Super User 高風險操作紀錄——append-only，**無保留
        上限**（見 `SuperUserAuditEvent` docstring，這是它與
        `diagnostics`／`operational_metrics` 兩者刻意不同之處）。"""

    def list_audit_events(self, *, limit: int = 200) -> list[SuperUserAuditEvent]:
        """最新在最上，供 Super User 自己查閱／稽核使用。`limit`
        只決定這次查詢回幾筆，不是保留政策本身——底層紀錄不會因為
        沒被查詢就消失（與 `list_diagnostics(limit=...)` 的
        `RETENTION_LIMIT` 語意不同，那裡的上限是真的物理刪除）。"""

    # ---------- 意見回饋（CLAUDE-BETA-LAUNCH-FINAL-001） ----------

    def add_feedback(self, feedback: Feedback) -> None:
        """寫入一則意見回饋（append-only；呼叫端已驗證長度）。"""

    def list_feedback(self, *, limit: int = 100) -> list[Feedback]:
        """最新在最上，最多 `limit` 則——Super Admin inbox 專用。"""

    # ---------- S0 最小可觀測性（SCALE-08／#258） ----------

    def record_metric(self, metric: str, bucket: str, *, source: str = "",
                      symbol: str = "", count: int = 0,
                      amount: float = 0.0) -> None:
        """`api_app.metrics.record()` 唯一呼叫的寫入點——upsert 到
        `(metric, bucket, source, symbol)` 這個桶：`count`／`total`
        累加，`max_value` 取較大值。同時把同一個 `metric` 底下比
        `api_app.metrics.retention_cutoff(bucket)` 更舊的桶清掉
        （trim-on-write，比照既有 `diagnostics` 表的既有慣例，只是
        這裡按天而非按總筆數裁，讓「回答昨天」這件事永遠可行）——
        AC-3 要求 bounded，不得無限成長。"""

    def metric_summary(self) -> list[MetricEntry]:
        """目前還在 retention 窗內的全部桶——供 operator 端點彙整成
        `METRIC_CATALOGUE` 全部類別（SCALE-08 當時七類，PB-08／#300
        起八類）的答案。不分頁、不搜尋（AC-6：這是給運維人工核對用，
        不是給一般使用者的 API）。"""

    def metric_total(self, metric: str, bucket: str) -> int:
        """PB-06（#299，Anonymous Public Beta）：`(metric, bucket)`
        這個切片下、跨全部 `source`／`symbol` 的 `count` 總和——
        `Global Vendor Fuse`（`api_app.vendor_fuse`）每次抓鏈前都要
        查一次，因此需要比 `metric_summary()`（撈出整個 30 天視窗
        全部桶）便宜的 targeted 查詢，同一張表、同一個既有欄位，不是
        新的計數維度。查無資料時回 `0`，不是 `None`——「今天還沒有
        任何一次抓取」是合法的、不特殊的初始狀態。"""

    def table_size_metrics(self) -> dict:
        """S0 第 6 項——`results`／`snapshots` 兩表的列數、總大小、
        單列大小分布，**query-time gauge，不持久化**（每次呼叫即時
        查詢，不寫進 `operational_metrics`）。回傳形狀：
        `{"results": {"row_count", "total_bytes", "avg_row_bytes",
        "max_row_bytes"}, "snapshots": {同上}}`——任一表沒有任何列時
        對應的大小/分布欄位為 `None`（沒有東西可以算平均／最大值，
        不是假裝成 0）。"""

    def scenario_count_total(self) -> int:
        """PB-11（#303，Anonymous Public Beta）：site-wide 劇本總數
        （跨全部 owner，含已封存）——**query-time gauge，不持久化**，
        與 `table_size_metrics()` 同一種形狀（單純 `COUNT(*)`，不是
        撈出每一列再數）。供 `/api/ops/metrics` 算「每個 owner 平均
        幾個劇本」使用；本方法不接受 `owner` 參數、不做任何過濾——
        這正是它跟既有 `list_scenarios(owner=...)` 不同的地方，也是
        SCALE-08 AC-7 紅線（`operational_metrics` 無 `owner_id`）
        自然成立的原因之一：這裡連 `operational_metrics` 表都不碰。"""

    @property
    def kind(self) -> str:
        """"memory" | "postgres"——供 /api/health 如實回報實際用的是哪個。"""

    def request_scope(self) -> AbstractContextManager[None]:
        """一次 HTTP request 期間的資源 scope——由 `main.py` 的
        `_request_scope_middleware` 在每個 request 最外層 `with` 起來。

        ARCH-REVIEW-001（#343）：兩個後端本來就都實作了這個方法
        （`postgres.py` 共用同一條惰性連線；`memory.py` 是純 no-op，
        它的 docstring 明說「存在的唯一理由是讓 middleware 走跟
        production 同一條分支」），唯獨 Protocol 沒宣告，於是 middleware
        只能 `getattr(_db(), "request_scope", None)` 去猜——抽象在這裡
        是漏的：契約沒講的東西，呼叫端卻依賴它存在。補進契約後
        middleware 直接呼叫，契約測試也涵蓋得到。

        對沒有連線概念的後端，實作成 no-op contextmanager 即可，不是
        選配。"""


@dataclass(frozen=True)
class MetricEntry:
    """S0 最小可觀測性（SCALE-08／#258，見 `api_app/metrics.py`）：一個
    `(metric, bucket, source, symbol)` 桶的目前聚合值。**只存這幾個
    純量欄位**——不存 `scenario_id`／`owner_id`／任何報價或合約資料
    （AC-7 紅線）。

    `source`／`symbol` 未使用時為空字串 `""`、不是 `None`——複合主鍵裡
    `NULL` 在 SQL 語意上不等於自己（`NULL != NULL`），會讓 Postgres 的
    `ON CONFLICT` upsert 對「兩個維度都缺席」的列每次都當成新列插入，
    而不是疊加到同一個桶；空字串沒有這個問題，兩個後端因此可以共用
    同一套「缺席維度＝空字串」語意。

    `count`：這個桶累積的事件次數。`total`：累積量值總和（供
    `refresh_duration_ms` 這類需要平均值的指標；純計數型指標不傳
    `amount`，維持 0）。`max_value`：這個桶目前看過的單筆最大值（供
    概略回答「量級大概多大」，不是完整分位數）——這個欄位在
    `MetricEntry` 直接建構時預設 `None` 只是型別上允許，實際透過
    `Storage.record_metric()` 寫入的列一定會是浮點數（純計數型指標
    `amount` 恆為 0.0，因此 `max_value` 也會穩定停在 0.0，不是
    `None`——`None` 不代表任何特別語意，只是尚未寫過的列在型別系統
    上的合法初值）。"""
    metric: str
    bucket: str            # 日粒度 "YYYY-MM-DD"
    source: str = ""
    symbol: str = ""
    count: int = 0
    total: float = 0.0
    max_value: float | None = None


class ScenarioExists(Exception):
    pass


# ---------- Owner 資料搬遷／legacy 救援（CLAUDE-DB-HYGIENE-002） ----------


class OwnerMigrationConflict(Exception):
    """`migrate_owner()`／legacy 救援在**第一次寫入之前**就發現無法安全
    合併的衝突——整個操作不動任何資料（fail closed）。

    `conflicts` 只放**描述**（例如 `"owner_settings"`、
    `"owner_credentials:marketdata-app"`、`"scenario_child:results:s1"`），
    絕不放 credential／token 的值本身。"""

    def __init__(self, conflicts: Sequence[str]) -> None:
        self.conflicts = tuple(conflicts)
        super().__init__("無法安全搬遷，衝突項目：" + ", ".join(self.conflicts))


@dataclass(frozen=True)
class OwnerSettingsBundle:
    """一個 owner 名下 3 張 singleton／provider 表的內容——搬遷前比對
    「目標已經有沒有、內容一不一樣」用。`credentials`／`verifications`
    的鍵是 provider。"""
    settings: DataSourceSettings | None
    credentials: dict[str, ProviderCredential]
    verifications: dict[str, ProviderVerification]


def _settings_equivalent(a: DataSourceSettings, b: DataSourceSettings) -> bool:
    # updated_at 只是寫入時間，不是設定內容。
    return (a.market_data == b.market_data and a.historical_iv == b.historical_iv
            and a.opportunity_search == b.opportunity_search
            and a.opportunity_watch == b.opportunity_watch)


def _credential_equivalent(a: ProviderCredential, b: ProviderCredential) -> bool:
    import secrets
    return secrets.compare_digest(a.token.encode(), b.token.encode())


def _verification_equivalent(a: ProviderVerification,
                             b: ProviderVerification) -> bool:
    # checked_at 只是測試時間；「那把 token 能不能用」的結論才是內容。
    return a.ok == b.ok and a.reason == b.reason


def settings_bundle_merge_plan(source: OwnerSettingsBundle,
                               target: OwnerSettingsBundle
                               ) -> tuple[list[str], list[str]]:
    """比對 source 與 target 的 3 張 singleton／provider 表，回傳
    `(conflicts, redundant)`：

    - target 沒有 → source 照常搬過去（兩個清單都不列）；
    - 內容等價 → 視為已經搬過（`redundant`：source 那一列直接丟掉，冪等）；
    - 內容不同 → `conflicts`，呼叫端必須在寫入前 fail closed，**絕不**
      替使用者挑一把 credential。

    兩個清單都只有描述字串，不含任何值。"""
    conflicts: list[str] = []
    redundant: list[str] = []
    if source.settings is not None and target.settings is not None:
        (redundant if _settings_equivalent(source.settings, target.settings)
         else conflicts).append("owner_settings")
    for provider, cred in sorted(source.credentials.items()):
        other = target.credentials.get(provider)
        if other is not None:
            (redundant if _credential_equivalent(cred, other)
             else conflicts).append(f"owner_credentials:{provider}")
    for provider, ver in sorted(source.verifications.items()):
        other = target.verifications.get(provider)
        if other is not None:
            (redundant if _verification_equivalent(ver, other)
             else conflicts).append(f"owner_verifications:{provider}")
    return conflicts, redundant


@dataclass(frozen=True)
class LineageReport:
    """一個 owner 名下劇本血緣的一致性核對（maintenance 的 post-condition）。

    - `child_owner_mismatch`：子列（results／current_results／snapshots／
      events）指向這個 owner 的劇本，自己的 owner_id 卻不是這個 owner。
    - `child_orphans`：這個 owner 名下的子列，指向不存在的劇本。"""
    child_owner_mismatch: dict[str, int]
    child_orphans: dict[str, int]

    @property
    def ok(self) -> bool:
        return not any(self.child_owner_mismatch.values()) and \
            not any(self.child_orphans.values())


# 劇本的子表：搬遷／救援／一致性核對共用同一份清單。
SCENARIO_CHILD_TABLES = ("results", "current_results", "snapshots", "events")

# CLAUDE-DB-HYGIENE-002：已退役、code 完全不再讀寫的實體表。
# `narrow_history`（SW-12／#342 退役）、`chain_cache`（沒有任何消費端）、
# 以及 SCALE-13（#264）凍結的 3 張 singleton／provider legacy 表。
RETIRED_TABLES = ("narrow_history", "chain_cache", "data_source_settings",
                  "provider_credentials", "provider_verifications")
LEGACY_SINGLETON_TABLES = ("data_source_settings", "provider_credentials",
                           "provider_verifications")
