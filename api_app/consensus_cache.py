"""分析師共識的全站快取、每日更新與清單 view（OS-03／#392，母票 #389 §3／§7／§8）。

三件事，都只透過 `Storage` 與注入的 `AnalystSource`，數值一律交給
`option_chaser.consensus`（本模組不做任何共識計算）：

1. **更新**（`refresh_symbols()`，給新增當下的補齊與 SU／SA 的
   `POST /api/opportunity/consensus/update`，同一套核心；V3.1-T0／#430 起沒有
   任何自動排程，更新只有補齊、手動單筆、手動「全部」三種觸發）：
   - **成功**的 symbol 同一交易日不再抓（補齊與單筆重試）；手動「全部」
     （`force_since`）則不因「今天已更新」而跳過，只有這一輪已處理過的不重抓；**失敗**的同一交易日內可以有限次
     重試（`RefreshPolicy`，LIVE-T3／#398 經 LIVE-TICKET-CORRECTION-001
     修正）：每次重試前要過冷卻；429 有 `Retry-After` 時取它和冷卻較長者，
     沒有就用 429 專用冷卻；重試用完改到下一個交易日（`trading_day()`：
     週末算前一個週五）；遇到 429 整個來源暫停（`pause_source()`），這次
     立刻停、暫停期間不打上游；
   - 每次上游呼叫先在全站共用的每日上限（沿用 `rate_limits` 計數）扣一次——
     重試也算，扣不到就停止並回報，不打上游；
   - 同一 symbol 同一時間只有一次上游呼叫：先取「處理中」標記（有逾時），
     取到後**重讀狀態**再確認一次（別人可能剛抓完）；兩次上游呼叫之間有間隔；
   - 成功 → 以 `compute_snapshot()` 算出當天的 Snapshot，寫一筆
     (symbol, as_of)；失敗 → 只記錄嘗試（`ConsensusRefreshState.error`），
     **上一份成功的 Snapshot 原樣保留**，清單照實標出它的 as_of；
   - **進度游標**＝每個 symbol 的嘗試紀錄：每次呼叫依**公平輪替**
     （`rotation_key()`：從沒嘗試過 → 最久沒嘗試 → 同日嘗試的資料最舊者，
     V2-02／#403）處理，受時間預算（與 SU 端點的每批檔數）約束；
     跑不完的放 `remaining`，由下一次呼叫（前端依 `remaining` 續跑，或使用者之後手動繼續）接續。
   狀態 API 用 `refresh_status()`。
2. **清單**（`consensus_view()`，給 `GET /api/opportunity/consensus`）：只讀
   快取、不打上游；讀取時才以使用者的兩道門檻 `evaluate_gate()`——改門檻
   立即生效，不必重抓。
3. **每日摘要統計**（`digest_counts()`）。實際發生過的更新看 `job_runs`。

只採用**目前設定的來源**產生的快取（`source` 名稱比對）：來源換掉之後，
舊來源（例如測試資料）的 Snapshot 不會被當成新來源的結果顯示。
"""
from __future__ import annotations

import hashlib
import json
import os
import time
import uuid
from dataclasses import asdict, dataclass
from datetime import date, datetime, timedelta, timezone
from decimal import Decimal
from typing import Callable, Mapping, Sequence
from zoneinfo import ZoneInfo

from option_chaser import consensus
from option_chaser.consensus import ConsensusCrossCheck, ConsensusRules, ConsensusSnapshot

from . import analyst_events, metrics, search_universe
from .price_quote import quote_record, upside_fields
from .opportunity_settings import DEFAULT_DISPERSION_MAX, DEFAULT_PERCENTILE_MAX
from .analyst_source import AnalystSource
from .storage import (ConsensusDetailRecord, ConsensusRefreshState,
                      ConsensusSnapshotRecord, RateLimitBucket, Storage)

# 資料品質規則 R 與 target_month 規則：全站一份（不在使用者設定，#389 §6），
# 數值待 #385／#381。這裡只是**暫定預設**——實際值由
# `create_app(consensus_rules=, target_month_rule=)` 注入、一路傳進本模組，
# 改規則不必改程式（user story 40）。
DEFAULT_RULES = ConsensusRules()
DEFAULT_TARGET_MONTH_RULE = "fixed_12m"
# 每日更新範圍的總上限（V2-02／#403）：S&P 500（約 503 檔）＋約兩份滿額
# （各 `CUSTOM_SYMBOLS_MAX`＝50 檔）的成分股以外自訂清單。超出的照實列為
# `out_of_scope`。可用 `create_app(consensus_refresh_symbol_cap=)` 或
# `CONSENSUS_REFRESH_SYMBOL_CAP` 覆寫。
DEFAULT_REFRESH_SYMBOL_CAP = 600
NOT_CONFIGURED_MESSAGE = "尚未設定分析師資料來源"
_NOT_REFRESHED = "no_data: 尚未更新"
# 「有資料但不足」：資料品質規則沒過（不含完全沒資料、來源失敗）。
_INSUFFICIENT = ("insufficient_analysts", "insufficient_history", "stale",
                 "split_unresolved")


# ---------- Snapshot ⇄ JSON（Decimal 存字串，不失精度） ----------

def _decimal_to_str(x: Decimal | None) -> str | None:
    return None if x is None else str(x)


def snapshot_to_dict(s: ConsensusSnapshot) -> dict:
    return {
        "symbol": s.symbol, "as_of": s.as_of.isoformat(), "status": s.status,
        "n_analysts": s.n_analysts, "mean": _decimal_to_str(s.mean),
        "stdev": _decimal_to_str(s.stdev),
        "dispersion": _decimal_to_str(s.dispersion),
        "high": _decimal_to_str(s.high), "low": _decimal_to_str(s.low),
        "history_points": s.history_points,
        "percentile": _decimal_to_str(s.percentile),
        "history": [[t.isoformat(), str(d)] for t, d in s.history],
        "reasons": list(s.reasons),
        "freshness_share": _decimal_to_str(s.freshness_share),
        "median_published_on": (s.median_published_on.isoformat()
                                if s.median_published_on else None),
        "latest_published_on": (s.latest_published_on.isoformat()
                                if s.latest_published_on else None),
        "coverage": s.coverage, "source": s.source,
        "rules_version": s.rules_version,
        "cross_check": ({"consensus_mean_from_source":
                             _decimal_to_str(s.cross_check.consensus_mean_from_source),
                         "n_from_source": s.cross_check.n_from_source}
                        if s.cross_check else None),
        "computed_at": s.computed_at.isoformat() if s.computed_at else None,
    }


def _str_to_decimal(x: str | None) -> Decimal | None:
    return None if x is None else Decimal(x)


def snapshot_from_dict(d: dict) -> ConsensusSnapshot:
    cross = d.get("cross_check")
    return ConsensusSnapshot(
        symbol=d["symbol"], as_of=date.fromisoformat(d["as_of"]), status=d["status"],
        n_analysts=d["n_analysts"], mean=_str_to_decimal(d["mean"]),
        stdev=_str_to_decimal(d["stdev"]),
        dispersion=_str_to_decimal(d["dispersion"]),
        high=_str_to_decimal(d["high"]), low=_str_to_decimal(d["low"]),
        history_points=d["history_points"],
        percentile=_str_to_decimal(d["percentile"]),
        history=tuple((date.fromisoformat(t), Decimal(v)) for t, v in d["history"]),
        reasons=tuple(d["reasons"]),
        freshness_share=_str_to_decimal(d["freshness_share"]),
        median_published_on=(date.fromisoformat(d["median_published_on"])
                             if d.get("median_published_on") else None),
        latest_published_on=(date.fromisoformat(d["latest_published_on"])
                             if d.get("latest_published_on") else None),
        coverage=d["coverage"], source=d["source"], rules_version=d["rules_version"],
        cross_check=(ConsensusCrossCheck(
            _str_to_decimal(cross["consensus_mean_from_source"]),
            cross["n_from_source"]) if cross else None),
        computed_at=(datetime.fromisoformat(d["computed_at"])
                     if d.get("computed_at") else None))


# ---------- 個股明細 ⇄ JSON（LIVE-T2／#399） ----------

def detail_to_dict(s: ConsensusSnapshot) -> dict:
    """`compute_snapshot()` 同一次計算的有效集合與每月序列（Decimal 存字串）。
    與 Snapshot 分開存：清單一次讀幾百檔的 Snapshot，不該拖著明細。"""
    return {
        "effective": [{"analyst_key": e.analyst_key, "firm": e.firm,
                       "target_price": str(e.target_price),
                       "adjusted_price": str(e.adjusted_price),
                       "published_on": e.published_on.isoformat(),
                       "action": e.action,
                       "prior_target": _decimal_to_str(e.prior_target)}
                      for e in s.effective],
        "series": [{"on": p.on.isoformat(), "n_analysts": p.n_analysts,
                    "mean": _decimal_to_str(p.mean), "stdev": _decimal_to_str(p.stdev),
                    "dispersion": _decimal_to_str(p.dispersion),
                    "qualified": p.qualified, "reason": p.reason}
                   for p in s.series],
    }


# ---------- 更新 ----------

def refresh_universe(storage: Storage, *,
                     cap: int = DEFAULT_REFRESH_SYMBOL_CAP) -> list[str]:
    """每日更新的母體 = 預設掃描範圍（S&P 500 成分股，V2-01／#404）∪
    **目前權限為 SU／SA** 的 owner 的自訂清單（#392；Normal 寫不進、也不會
    被併入——`Storage.opportunity_custom_symbols()` 只回特權 owner 的清單）
    ∪ 他們的「我的關注」（V3-02／#411，`opportunity_watch_symbols()`）。

    總數不超過 `cap`（預設 600：整份成分股＋約兩份滿額的自訂清單，V2-02／
    #403；超出的照實列為 `out_of_scope`）。這裡的順序**只**決定超出上限時
    誰被截掉，而且是決定性的（同一份資料每天選出同一批）；每次續跑先抓誰
    由公平輪替決定（`rotation_key()`），與這個順序無關：
    1. `REFRESH_PRIORITY`（原大型股樣本 50 檔，全是成分股）；
    2. 自訂清單，canonical 化後依代號排序——維持 #392 起「自訂清單一定在
       樣本之後、成分股其餘之前」的承諾，不會被 500 檔擠掉；
    3. 我的關注（V3-02／#411），依全站最早加入時間；
    4. 其餘成分股，依清單順序。"""
    return full_refresh_universe(storage)[:cap]


def full_refresh_universe(storage: Storage) -> list[str]:
    """`refresh_universe()` 截斷之前的完整母體（順序相同）。V3-02（#411）：
    「我的關注」（SU／SA 的聯集，依全站最早加入時間）排在自訂清單之後、
    其餘成分股之前——新增關注時先用它檢查全站總數有沒有超過上限，不讓
    關注把成分股擠出更新範圍。"""
    custom = search_universe.canonical_symbols(storage.opportunity_custom_symbols())
    watch = storage.opportunity_watch_symbols()
    watched = sorted(watch, key=lambda sym: (watch[sym], sym))
    default = search_universe.resolve_universe(None).symbols
    ordered = [*search_universe.REFRESH_PRIORITY, *sorted(custom),
               *search_universe.canonical_symbols(watched), *default]
    return list(dict.fromkeys(ordered))


def out_of_scope(search_symbols: Sequence[str],
                 refresh_symbols: Sequence[str]) -> list[str]:
    """使用者母體裡、不在每日更新母體（`refresh_universe()`，有上限）的代號——
    它們永遠不會被更新，進度與「建立中」不能等它們（母體順序）。"""
    allowed = set(refresh_symbols)
    return [s for s in dict.fromkeys(search_symbols) if s not in allowed]


@dataclass(frozen=True)
class RefreshPolicy:
    """更新的重試／限流參數（LIVE-T3／#398，全部可設定、有明確預設）。

    `create_app(consensus_refresh_policy=)` 注入；沒注入時 `from_env()` 讀
    `CONSENSUS_*` 環境變數，再落回這裡的預設。時間單位都是秒。"""

    max_retries: int = 3                     # 失敗後同一交易日最多再試幾次
    retry_cooldown_seconds: int = 900        # 每次重試前的冷卻（15 分）
    rate_limit_cooldown_seconds: int = 1800  # 429 沒給 Retry-After 時（30 分）
    # 每日上游呼叫上限（一次＝一檔 fetch，約 2 個 HTTP 請求）。V2-02／#403：
    # 900＝每日更新範圍上限 600 × 1.5——一整輪（最多 600 檔）之外還留給失敗
    # 重試約 300 次；實測見 docs/spec/options-scanner/daily-rotation.md。
    daily_upstream_cap: int = 900
    lease_seconds: int = 330                 # 處理中標記逾時（> 函式上限 300，V3-01／#410）
    call_spacing_seconds: float = 1.0        # 同一次呼叫裡兩次上游呼叫的間隔
    batch_size: int = 10                     # SU 端點每次呼叫最多處理幾檔
    # V3.1-T15（#436）：保存分析師原始事件並用「已保存 ∪ 本次窗口」計算。**預設關閉**——長期保存 Yahoo 事件須先
    # 確認資料供應商授權；關閉時行為與施工前逐位元相同。環境變數 ANALYST_EVENT_ARCHIVE（1／true／on／yes）。
    archive_events: bool = False

    @classmethod
    def from_env(cls, env=None) -> "RefreshPolicy":
        """讀不懂或低於下限的值一律用預設——打錯字不會變成「無上限」或
        「不冷卻」。"""
        env = os.environ if env is None else env
        values = {}
        for field_name, (name, kind, minimum) in _POLICY_ENV.items():
            raw = (env.get(name) or "").strip()
            try:
                value = kind(raw)
            except ValueError:
                continue
            if value >= minimum:
                values[field_name] = value
        values["archive_events"] = analyst_events.archive_enabled(env)
        return cls(**values)

    def view(self) -> dict:
        # API 回報的是節流數值；`archive_events` 是部署旗標（#436，預設關閉），不進既有回應契約（additive 也不加）。
        return {k: v for k, v in asdict(self).items() if k != "archive_events"}


_POLICY_ENV = {
    "max_retries": ("CONSENSUS_MAX_RETRIES", int, 0),
    "retry_cooldown_seconds": ("CONSENSUS_RETRY_COOLDOWN_SECONDS", int, 0),
    "rate_limit_cooldown_seconds": ("CONSENSUS_RATE_LIMIT_COOLDOWN_SECONDS", int, 0),
    "daily_upstream_cap": ("CONSENSUS_DAILY_UPSTREAM_CAP", int, 1),
    "lease_seconds": ("CONSENSUS_LEASE_SECONDS", int, 1),
    "call_spacing_seconds": ("CONSENSUS_CALL_SPACING_SECONDS", float, 0),
    "batch_size": ("CONSENSUS_REFRESH_BATCH_SIZE", int, 1),
}
DEFAULT_POLICY = RefreshPolicy()
CRON_RUN_METRIC = "consensus_cron_run_count"
NOT_RETRYABLE_STAGE = "consensus_not_retryable"
DAILY_CAP_STAGE = "consensus_daily_cap"
DAILY_CAP_MESSAGE = "今日分析師資料的上游呼叫已達每日上限，下一個交易日可再手動更新"
RATE_LIMITED_STAGE = "consensus_rate_limited"
RATE_LIMITED_MESSAGE = ("資料來源回應限流（429），所有分析師資料更新暫停到冷卻結束，"
                        "期間不會再呼叫來源")
# 429 後的全站暫停：存在既有的「處理中」標記表裡一個保留鍵（不是合法代號，
# 不會跟任何 symbol 撞），到期時間＝暫停結束——不用新表，memory／Postgres
# 同一套語意。
_PAUSE_KEY = "!rate_limited:{source}"
_PAUSE_HOLDER = "source-pause"
# 全站同時只跑一個更新（cron 與 SU「繼續更新」／「重試」共用）：同一張處理中
# 標記表裡的另一個保留鍵。Hobby 方案的 cron 在指定那一小時內任一時刻觸發，
# 相鄰時段可能重疊；沒有這把鎖，兩次執行會同時打上游、讓請求速率加倍。
# 鎖的期限＝函式上限＋`RUN_LOCK_MARGIN_SECONDS`（呼叫端傳入
# `run_lock_seconds`；V3-01／#410 起以函式上限 300 秒為準）：正常執行中不會
# 過期；函式被砍、沒釋放時，最晚過了期限就自動失效。
RUN_LOCK_KEY = "!refresh_run"
RUN_LOCK_MARGIN_SECONDS = 30
DEFAULT_RUN_LOCK_SECONDS = 330
RUN_ACTIVE_STAGE = "consensus_run_active"
RUN_ACTIVE_MESSAGE = ("另一個分析師資料更新（其他使用者或另一次手動更新）正在執行，這次沒有更新；"
                      "請稍後再按「繼續更新」")
_UPSTREAM_SCOPE = "consensus_upstream"
_DAY_SECONDS = 86400
_EASTERN = ZoneInfo("America/New_York")
# 現在可以抓的狀態（其餘：done／cooling／exhausted／in_progress）。
_ELIGIBLE = ("pending", "retry_ready")
_FAILED_STATES = ("cooling", "retry_ready", "exhausted")
_SKIP_MESSAGES = {
    "done": "今天已經更新成功，同一交易日不再重抓",
    "cooling": "上次失敗，冷卻中",
    "exhausted": "今天的重試次數已用完，下一個交易日再試",
    "in_progress": "另一個更新正在處理這一檔",
}


def _iso(epoch: float) -> str:
    return datetime.fromtimestamp(int(epoch), timezone.utc).isoformat()


def _epoch(iso: str) -> float:
    return datetime.fromisoformat(iso).timestamp()


def _day_start(day: date) -> datetime:
    """美東 `day` 的零時（UTC）——「下一個交易日再試」與每日上限（仍以美東
    日曆日計）的界線。"""
    return datetime.combine(day, datetime.min.time(), tzinfo=_EASTERN).astimezone(
        timezone.utc)


def trading_day(day: date) -> date:
    """美東日期 `day` 所屬的交易日：週六、週日算前一個週五。本站不維護美股
    假日表（比照 `option_chaser.ivpipeline._most_recent_trading_day_before`），
    假日照平日算——最多多抓一次，不會漏抓。"""
    return day - timedelta(days=max(0, day.weekday() - 4))


def next_trading_day(day: date) -> date:
    """`day` 之後的第一個交易日（週五、週六、週日 → 下週一）。"""
    nxt = trading_day(day) + timedelta(days=1)
    return nxt + timedelta(days=7 - nxt.weekday()) if nxt.weekday() >= 5 else nxt


def _same_trading_day(attempted_day: str, today: date) -> bool:
    return trading_day(date.fromisoformat(attempted_day)) == trading_day(today)


def _upstream_bucket(source: AnalystSource, today: date,
                     policy: RefreshPolicy) -> RateLimitBucket:
    """每日上游呼叫上限的計數格：沿用 `rate_limits`（SECURITY-FIX-02）的原子
    「檢查＋扣一次」，鍵＝來源名稱＋美東日；過期列由既有清理 cron 刪掉。"""
    return RateLimitBucket(_UPSTREAM_SCOPE, source.name, _DAY_SECONDS,
                           int(_day_start(today).timestamp()),
                           policy.daily_upstream_cap)


def _rate_limit_cooldown(policy: RefreshPolicy, retry_after: int | None) -> int:
    """429 的冷卻秒數：有 `Retry-After` 取它和一般冷卻較長者，沒有用 429 專用
    冷卻（預設 30 分）。單檔的下次重試與全站暫停用同一條規則。"""
    if retry_after is None:
        return policy.rate_limit_cooldown_seconds
    return max(policy.retry_cooldown_seconds, retry_after)


def rate_limited_until(storage: Storage, source: AnalystSource, *,
                       now: float) -> float | None:
    """這個來源的 429 全站暫停到什麼時候（epoch 秒）；沒有暫停回 `None`。"""
    return storage.consensus_refresh_leases(now=now).get(
        _PAUSE_KEY.format(source=source.name))


def pause_source(storage: Storage, source: AnalystSource, *, now: float,
                 seconds: float) -> None:
    """429 之後暫停這個來源的所有上游呼叫 `seconds` 秒；已經有更晚結束的暫停
    就沿用它（只延長、不縮短）。"""
    current = rate_limited_until(storage, source, now=now)
    if current is not None and current >= now + seconds:
        return
    key = _PAUSE_KEY.format(source=source.name)
    storage.release_consensus_refresh_lease(key, _PAUSE_HOLDER)
    storage.acquire_consensus_refresh_lease(key, _PAUSE_HOLDER, now=now,
                                            ttl_seconds=seconds)


def _own(st: ConsensusRefreshState | None,
         source: AnalystSource) -> ConsensusRefreshState | None:
    """只認目前來源寫的狀態——換來源等於從沒試過。"""
    return st if st is not None and st.source == source.name else None


def _classify(st: ConsensusRefreshState | None, today: date, now: float,
              policy: RefreshPolicy) -> str:
    """一檔現在的狀態（不含處理中標記）：`pending`（這個交易日還沒試過）／
    `done`（這個交易日已成功）／`cooling`（失敗、冷卻中）／`retry_ready`（失敗、
    冷卻已過、還有重試次數）／`exhausted`（這個交易日重試用完）。「今天」以
    交易日（`trading_day()`）比較：週五成功，週末不重抓。"""
    if st is None or not _same_trading_day(st.attempted_day, today):
        return "pending"
    if st.error is None:
        return "done"
    if st.attempts >= 1 + policy.max_retries:
        return "exhausted"
    if st.next_retry_at is not None and now < _epoch(st.next_retry_at):
        return "cooling"
    return "retry_ready"


def rotation_key(symbol: str, st: ConsensusRefreshState | None) -> tuple:
    """公平輪替的順序（V2-02／#403）：cron 與 SU「繼續更新」每次呼叫都依它挑
    下一檔，不再是固定的清單順序。

    1. 從沒嘗試過的先（`attempted_day` 空字串最小）；
    2. 最久沒嘗試的先（以嘗試的美東日比）；
    3. 同一天嘗試過的，資料最舊的先（從沒成功過＝最舊）；
    4. 再依嘗試時刻、代號——決定性的。

    為什麼每一檔都會在 N＝ceil(範圍／每日處理量) 個交易日內輪到：某檔 X 上次
    在第 d 天被嘗試後，排在它前面的只可能是「嘗試日 ≤ d」的那些（至多 範圍−1
    檔）；X 沒被輪到的每一個交易日都有「每日處理量」檔排在它前面的被嘗試、
    嘗試日變成今天、從此排到 X 後面。所以 X 最多被跳過 floor((範圍−1)／處理量)
    個交易日。同一交易日的失敗重試（嘗試日＝今天）一定排在所有還沒輪到的
    後面，重試不會吃掉首次嘗試的名額。"""
    if st is None:
        return ("", "", "", symbol)
    return (st.attempted_day, _ny_date(st.last_success_at), st.attempted_at, symbol)


def _ny_date(iso: str | None) -> str:
    """ISO 時間戳 → 它的美東日（`YYYY-MM-DD`）；沒有或讀不懂回空字串（＝最舊）。
    輪替的另一個鍵 `attempted_day` 是美東日，兩者要同一個時區才能比。"""
    if not iso:
        return ""
    try:
        at = datetime.fromisoformat(iso)
    except ValueError:
        return ""
    if at.tzinfo is None:
        at = at.replace(tzinfo=timezone.utc)
    return at.astimezone(_EASTERN).date().isoformat()


def _skip(symbol: str, state: str, st: ConsensusRefreshState | None) -> dict:
    return {"symbol": symbol, "state": state,
            "next_retry_at": st.next_retry_at if st is not None and st.error else None,
            "message": _SKIP_MESSAGES.get(state, state)}


def _refresh_one(storage: Storage, source: AnalystSource, symbol: str,
                 today: date, rules: ConsensusRules, now: float,
                 previous: ConsensusRefreshState | None,
                 policy: RefreshPolicy) -> tuple[str, int | None]:
    """抓一檔、存結果；回傳 (`"ok"`（成功算出 Snapshot，不論資料品質）／
    `"failed"`（來源回報錯誤或丟例外）／`"rate_limited"`（429），429 的冷卻
    秒數)。失敗時依重試規則寫下次可重試時間。"""
    rate_limited, retry_after = False, None
    try:
        result = source.fetch(symbol, today)
        error = result.error
        rate_limited, retry_after = result.rate_limited, result.retry_after
    except Exception as e:  # noqa: BLE001 — 來源出錯一律收斂成失敗，不讓 cron 炸掉
        result, error = None, f"資料來源丟出例外：{e}"
    at = datetime.fromtimestamp(int(now), timezone.utc)
    day = today.isoformat()
    attempts = (previous.attempts + 1
                if previous is not None and _same_trading_day(previous.attempted_day, today)
                else 1)
    if error is None:
        records, archive_rows, archive = result.records, (), None
        if policy.archive_events:
            # V3.1-T15（#436）：不新增任何上游請求——只把這次窗口併進已保存的事件，再用「已保存 ∪ 窗口」計算。
            merged = analyst_events.merge_window(storage.list_analyst_events(symbol), result.records,
                                                 seen_at=at.isoformat(), aliases=rules.aliases)
            records = analyst_events.union_records(result.records, merged.after)
            archive_rows = merged.rows_to_write
            archive = analyst_events.archive_summary(merged.after, today, merged.stats)
        snap = consensus.compute_snapshot(
            records, result.splits, today, rules, symbol=symbol,
            coverage=result.coverage, source=source.name,
            cross_check=result.cross_check, computed_at=at,
            weekly_closes=result.weekly_closes)
        stored = snapshot_to_dict(snap)
        if archive is not None:
            stored["archive"] = archive
        if result.no_coverage:                         # #462：無分析師覆蓋（成功取得、沒有資料）
            stored["no_coverage"] = True
        if result.pooled_from:                         # #461：白名單內雙股別——共識合併了同公司另一股別的券商事件
            stored["dual_class"] = {"pooled_from": list(result.pooled_from)}
        # V2-05（#407）：同一次抓取的目前股價跟快照一起存（JSON 欄位，additive；
        # 舊快照沒有這個鍵 → 畫面「尚未取得股價」）。
        stored["quote"] = quote_record(result.quote, result.splits, today)
        # V3.1-T14（#435）：每次計算是一個新版本（唯一、不可覆寫的 snapshot_id）；快照與明細同一個
        # id、同一個交易寫入——不會出現「有快照沒明細」的半狀態。
        snapshot_id = version_id(source.name, symbol, day, at.isoformat(), stored)
        with storage.transaction():
            if archive_rows:
                storage.upsert_analyst_events(archive_rows)
            storage.save_consensus_snapshot(ConsensusSnapshotRecord(
                symbol=symbol, as_of=day, source=source.name,
                is_fixture=bool(source.is_fixture), snapshot=stored,
                computed_at=at.isoformat(), snapshot_id=snapshot_id))
            save_detail(storage, source, snap, snapshot_id=snapshot_id)
        next_retry_at, last_success_at = None, at.isoformat()
    else:
        if attempts >= 1 + policy.max_retries:
            # 重試用完：改到下一個交易日（那天 attempts 歸零重算）。
            next_retry_at = _day_start(next_trading_day(today)).isoformat()
        elif rate_limited:
            next_retry_at = _iso(int(now) + _rate_limit_cooldown(policy, retry_after))
        else:
            next_retry_at = _iso(int(now) + max(policy.retry_cooldown_seconds,
                                                retry_after or 0))
        last_success_at = previous.last_success_at if previous is not None else None
    storage.save_consensus_refresh_state(ConsensusRefreshState(
        symbol=symbol, source=source.name, attempted_day=day,
        attempted_at=at.isoformat(), error=error, attempts=attempts,
        next_retry_at=next_retry_at, last_success_at=last_success_at))
    if error is None:
        return "ok", None
    if rate_limited:
        return "rate_limited", _rate_limit_cooldown(policy, retry_after)
    return "failed", None


def refresh_symbols(storage: Storage, source: AnalystSource, symbols: Sequence[str],
                    today: date, *, budget_exhausted: Callable[[], bool],
                    rules: ConsensusRules = DEFAULT_RULES,
                    policy: RefreshPolicy = DEFAULT_POLICY,
                    clock: Callable[[], float] = time.time,
                    sleep: Callable[[float], None] = time.sleep,
                    batch_limit: int | None = None,
                    run_lock_seconds: float = DEFAULT_RUN_LOCK_SECONDS,
                    force_since: float | None = None,
                    continuing: bool = False) -> dict:
    """全站單一執行鎖（`RUN_LOCK_KEY`，期限 `run_lock_seconds`）包住
    `_refresh_symbols_locked()`：別的更新正在跑時立刻回
    `stopped_reason: "another_run_active"`，不讀狀態、不打上游。"""
    holder = uuid.uuid4().hex
    if not storage.acquire_consensus_refresh_lease(RUN_LOCK_KEY, holder, now=clock(),
                                                   ttl_seconds=run_lock_seconds):
        bucket = _upstream_bucket(source, today, policy)
        return {"source": source.name, "as_of": today.isoformat(), "processed": 0,
                "processed_symbols": [], "succeeded": 0, "failed": 0,
                "already_attempted_today": 0, "remaining": [], "skipped": [],
                "stopped_reason": "another_run_active", "message": RUN_ACTIVE_MESSAGE,
                "rate_limited_until": None,
                "upstream_calls_today": storage.rate_limit_count(bucket),
                "daily_cap": policy.daily_upstream_cap}
    try:
        return _refresh_symbols_locked(
            storage, source, symbols, today, budget_exhausted=budget_exhausted,
            rules=rules, policy=policy, clock=clock, sleep=sleep,
            batch_limit=batch_limit, force_since=force_since, continuing=continuing)
    finally:
        storage.release_consensus_refresh_lease(RUN_LOCK_KEY, holder)


def _refresh_symbols_locked(storage: Storage, source: AnalystSource,
                            symbols: Sequence[str], today: date, *,
                            budget_exhausted: Callable[[], bool],
                            rules: ConsensusRules, policy: RefreshPolicy,
                            clock: Callable[[], float],
                            sleep: Callable[[float], None],
                            batch_limit: int | None,
                            force_since: float | None = None,
                            continuing: bool = False) -> dict:
    """處理 `symbols` 裡現在可以抓的（今天還沒試過，或失敗後冷卻已過、還有
    重試次數），最久沒嘗試的先；每處理完一檔檢查一次預算與 `batch_limit`
    （至少處理一檔）。

    回傳本次統計、`remaining`（可以抓、這次沒輪到的，依處理順序）、
    `skipped`（現在不能抓的與原因）、`stopped_reason`（`"another_run_active"`
    ＝另一個更新正在跑（`refresh_symbols()` 的單一執行鎖）；`"daily_cap"`＝每日
    上限已滿；`"rate_limited"`＝來源回 429，或 429 的全站暫停還沒結束，
    `rate_limited_until` 是暫停結束時間；`message` 說明）與今天已用的上游
    呼叫數。

    429 不只冷卻那一檔：整個來源暫停（`pause_source()`），這次呼叫立刻停下、
    剩下的不打；暫停期間的續跑、cron 與重試都不呼叫上游。"""
    day = today.isoformat()
    states = storage.consensus_refresh_states()
    leases = storage.consensus_refresh_leases(now=clock())
    wanted = list(dict.fromkeys(symbols))
    own = {s: _own(states.get(s), source) for s in wanted}

    def classify(st: ConsensusRefreshState | None) -> str:
        """手動「全部」模式（`force_since`，V3.1-T0／#430）：同一個交易日已成功的也要
        再抓——只有「這一輪手動更新開始之後」才嘗試過的才算這一輪已處理。其餘狀態
        （冷卻、重試用完、處理中、每日上限、429 暫停）規則照舊。"""
        if (continuing and force_since is not None and st is not None and st.error is None
                and _epoch(st.attempted_at) >= force_since):
            # V3.3-A（#447）：**續跑同一輪**時，這一輪開始之後已成功的就是這一輪已完成的工作——跨日也一樣。
            # `_classify` 用「同一個交易日」判斷成功，所以額度中斷、隔天繼續時，前一天這一輪已更新的股票會被
            # 當成「還沒做」重抓（違反「已完成的工作 0 次重抓」，還白花每日上游額度）。新的一輪（不是續跑）
            # 沿用舊規則：隔一個交易日就重抓。
            return "done"
        state = _classify(st, today, clock(), policy)
        if (force_since is not None and state == "done" and st is not None
                and _epoch(st.attempted_at) < force_since):
            return "pending"
        return state

    skipped: list[dict] = []
    pending: list[str] = []
    for symbol in wanted:
        state = ("in_progress" if symbol in leases
                 else classify(own[symbol]))
        if state in _ELIGIBLE:
            pending.append(symbol)
        else:
            skipped.append(_skip(symbol, state, own[symbol]))
    pending.sort(key=lambda s: rotation_key(s, own[s]))
    done_today = sum(1 for s in wanted
                     if own[s] and _same_trading_day(own[s].attempted_day, today))

    holder = uuid.uuid4().hex
    bucket = _upstream_bucket(source, today, policy)
    succeeded = failed = calls = 0
    processed: list[str] = []
    stopped_reason = message = None
    index = 0
    paused_until = None
    while index < len(pending):
        if processed and (budget_exhausted() or (batch_limit is not None
                                                 and len(processed) >= batch_limit)):
            break
        paused_until = rate_limited_until(storage, source, now=clock())
        if paused_until is not None:
            stopped_reason, message = "rate_limited", RATE_LIMITED_MESSAGE
            break
        symbol = pending[index]
        if not storage.acquire_consensus_refresh_lease(
                symbol, holder, now=clock(), ttl_seconds=policy.lease_seconds):
            skipped.append(_skip(symbol, "in_progress", None))
            index += 1
            continue
        try:
            # 取得標記後重讀：別人可能在我們排隊時剛抓完（成功或失敗）。
            current = _own(storage.get_consensus_refresh_state(symbol), source)
            state = classify(current)
            if state not in _ELIGIBLE:
                skipped.append(_skip(symbol, state, current))
                index += 1
                continue
            if storage.rate_limit_consume([bucket]) is not None:
                stopped_reason, message = "daily_cap", DAILY_CAP_MESSAGE
                break
            # 間隔是對上游的禮貌；測試資料（`is_fixture`）沒有上游，不等。
            if calls and policy.call_spacing_seconds > 0 and not source.is_fixture:
                sleep(policy.call_spacing_seconds)
            calls += 1
            outcome, pause_seconds = _refresh_one(storage, source, symbol, today,
                                                  rules, clock(), current, policy)
            if outcome == "rate_limited":
                pause_source(storage, source, now=clock(), seconds=pause_seconds)
        finally:
            storage.release_consensus_refresh_lease(symbol, holder)
        processed.append(symbol)
        index += 1
        if outcome == "ok":
            succeeded += 1
        else:
            failed += 1
        if outcome == "rate_limited":
            paused_until = rate_limited_until(storage, source, now=clock())
            stopped_reason, message = "rate_limited", RATE_LIMITED_MESSAGE
            break
    return {"source": source.name, "as_of": day, "processed": len(processed),
            "processed_symbols": processed,
            "succeeded": succeeded, "failed": failed,
            "already_attempted_today": done_today,
            "remaining": pending[index:], "skipped": skipped,
            "stopped_reason": stopped_reason, "message": message,
            "rate_limited_until": _iso(paused_until) if paused_until is not None else None,
            "upstream_calls_today": storage.rate_limit_count(bucket),
            "daily_cap": policy.daily_upstream_cap}


def refresh_status(storage: Storage, source: AnalystSource | None,
                   symbols: Sequence[str], today: date, *, now: float,
                   policy: RefreshPolicy = DEFAULT_POLICY,
                   search_symbols: Sequence[str] = (),
                   metrics_enabled: bool = True) -> dict:
    """狀態 API（`GET /api/opportunity/consensus/status`，只限 SU／SA）：每檔
    最後成功／嘗試時間、失敗原因、今日已重試次數、下次可重試時間；全體進度、
    資料日期與今天已用的上游呼叫數。

    `symbols` 是每日更新母體，進度只算它；`search_symbols`（這位使用者的
    母體）裡超出更新母體的另外列在 `out_of_scope`／`out_of_scope_symbols`。"""
    outside = out_of_scope(search_symbols, symbols) if source is not None else []
    base = {"today": today.isoformat(), "now": _iso(now), "policy": policy.view(),
            "daily_cap": policy.daily_upstream_cap,
            "out_of_scope": len(outside), "out_of_scope_symbols": outside}
    if source is None:
        return {**base, "source": {"configured": False, "name": None,
                                   "is_fixture": False},
                "progress": _progress([]), "symbols": [], "data_as_of": None,
                "upstream_calls_today": 0, "rate_limited_until": None}
    wanted = list(dict.fromkeys(symbols))
    states = storage.consensus_refresh_states()
    leases = storage.consensus_refresh_leases(now=now)
    snaps = storage.latest_consensus_snapshots(wanted, source=source.name)
    rows = []
    for symbol in wanted:
        st = _own(states.get(symbol), source)
        state = "in_progress" if symbol in leases else _classify(st, today, now, policy)
        attempts_today = (st.attempts if st and _same_trading_day(st.attempted_day, today)
                          else 0)
        rec = snaps.get(symbol)
        rows.append({
            "symbol": symbol, "state": state,
            "last_success_at": st.last_success_at if st else None,
            "last_attempt_at": st.attempted_at if st else None,
            "error": st.error if st else None,
            "retries_today": max(0, attempts_today - 1),
            "next_retry_at": (st.next_retry_at
                              if st and st.error and state in ("cooling", "exhausted")
                              else None),
            "retryable_now": state in _ELIGIBLE,
            "as_of": rec.as_of if rec else None})
    return {**base,
            "source": {"configured": True, "name": source.name,
                       "is_fixture": bool(source.is_fixture)},
            "progress": _progress(rows), "symbols": rows,
            "data_as_of": max((r["as_of"] for r in rows if r["as_of"]), default=None),
            "upstream_calls_today": storage.rate_limit_count(
                _upstream_bucket(source, today, policy)),
            "rate_limited_until": (_iso(paused) if (paused := rate_limited_until(
                storage, source, now=now)) is not None else None)}


def _progress(rows: Sequence[dict]) -> dict:
    """全體進度：已完成（今天成功）／失敗（今天失敗：冷卻中、可重試、用完）／
    還沒試／處理中。"""
    count = {"done": 0, "failed": 0, "pending": 0, "in_progress": 0}
    for r in rows:
        count["failed" if r["state"] in _FAILED_STATES else r["state"]] += 1
    return {"total": len(rows), **count}


# ---------- 清單 view ----------

def _decimal_to_float(x: Decimal | None) -> float | None:
    return None if x is None else float(x)


def _pct_to_ratio(pct) -> Decimal:
    return Decimal(str(pct)) / 100


def rules_view(rules: ConsensusRules = DEFAULT_RULES,
               target_month_rule: str = DEFAULT_TARGET_MONTH_RULE) -> dict:
    """清單回應的 `rules` 區塊——照實回報**這個 app 實際注入**的規則。"""
    return {"rules_version": rules.version, "provisional": True,
            "n_min": rules.n_min, "validity_months": rules.validity_months,
            "freshness_days": rules.freshness_days,
            "freshness_min_share": float(rules.freshness_min_share),
            "h_min": rules.h_min, "stdev_kind": rules.stdev_kind,
            "lookback_points": rules.lookback_points, "sampling": "month_end",
            "target_month_rule": target_month_rule}


def _gate_view(gate: consensus.GateResult) -> dict:
    return {"first": gate.first, "second": gate.second, "selected": gate.selected,
            "reasons": list(gate.reasons)}


def _item(symbol: str, status: str, *, reasons: Sequence[str], gate: dict,
          snap: ConsensusSnapshot | None = None,
          today: date, target_month: str | None = None,
          quote: dict | None = None) -> dict:
    """清單項目的唯一形狀（有無 Snapshot 都走這裡，鍵不會分家）。沒有
    Snapshot 時數值一律 `None`、人數與歷史點數為 0。股價欄位（`price`…
    `target_upside_reason`，V2-05／#407）見 `price_quote.upside_fields()`；
    `today` 必填——有報價時要靠它判斷股價過舊。"""
    def number(name: str) -> float | None:
        return _decimal_to_float(getattr(snap, name)) if snap else None
    return {"symbol": symbol, "status": status,
            "as_of": snap.as_of.isoformat() if snap else None,
            "n_analysts": snap.n_analysts if snap else 0,
            "mean": number("mean"), "stdev": number("stdev"),
            "dispersion": number("dispersion"), "percentile": number("percentile"),
            "history_points": snap.history_points if snap else 0,
            "coverage": snap.coverage if snap else None,
            "freshness_share": number("freshness_share"),
            "high": number("high"), "low": number("low"),
            "median_published_on": (snap.median_published_on.isoformat()
                                    if snap and snap.median_published_on else None),
            "latest_published_on": (snap.latest_published_on.isoformat()
                                    if snap and snap.latest_published_on else None),
            "reasons": list(reasons), "gate": gate,
            "target_month": target_month,
            "rules_version": snap.rules_version if snap else None,
            "refresh_error": None,
            **upside_fields(quote, snap.mean if snap else None, today)}


def _empty_item(symbol: str, status: str, reason: str, *, today: date) -> dict:
    return _item(symbol, status, reasons=[reason], today=today,
                 gate={"first": False, "second": False, "selected": False,
                       "reasons": [reason]})


def _snapshot_item(snap: ConsensusSnapshot, today: date, p_max: Decimal,
                   d_max: Decimal, target_month_rule: str,
                   quote: dict | None = None) -> dict:
    try:
        month = consensus.target_month(snap, today, target_month_rule)
    except ValueError:
        month = None
    return _item(snap.symbol, snap.status, reasons=snap.reasons, snap=snap,
                 gate=_gate_view(consensus.evaluate_gate(snap, p_max, d_max)),
                 target_month=month, quote=quote, today=today)


def version_id(source: str, symbol: str, as_of: str, computed_at: str, stored: dict) -> str:
    """V3.1-T14（#435）：共識版本識別碼＝（來源、股票、日期、計算時間、內容）的雜湊。每次刷新的
    計算時間不同 → 不同版本；同一次計算重送 → 同一個 id（`INSERT … DO NOTHING`，不可覆寫）。
    可重現（契約樣本、稽核比對都拿得到同一個值）。"""
    payload = json.dumps([source, symbol, as_of, computed_at, stored], sort_keys=True,
                         ensure_ascii=False, default=str)
    return hashlib.sha256(payload.encode("utf-8")).hexdigest()[:32]


def published_snapshots(storage: Storage, source: AnalystSource, symbols: Sequence[str]
                        ) -> dict[str, ConsensusSnapshotRecord]:
    """V3.1-T14（#435）：每檔**已發布**的共識版本——排行榜、展開明細、機會頁只讀這一版。

    **沒有已發布指標（從沒發布過）或指標指向不存在的版本 → 這一檔不在回傳裡，不退回讀最新版。**
    （V3.1 收尾：先前的「退回最新一版」會讓第一次使用、V3 資料剛遷移、掃描期間新增的關注股票，
    把還沒發布的共識提前放上排行榜、冒充已發布。）呼叫端把缺的當成「尚未發布」照實顯示
    （`unpublished_as_of`，見 `main._mark_newer_consensus`）；第一次發布在掃描發布交易或單筆刷新
    寫入時才發生。掃描期間分析師資料逐檔更新只會產生新版本，不會改變這裡。"""
    symbols = list(symbols)
    pointers = storage.published_consensus(symbols)
    by_id = storage.consensus_snapshots_by_id(list(pointers.values()))
    return {s: by_id[sid] for s, sid in pointers.items()
            if sid in by_id and by_id[sid].source == source.name}


def latest_snapshots(storage: Storage, source: AnalystSource, symbols: Sequence[str], *,
                     published: Mapping[str, ConsensusSnapshotRecord]) -> dict[str, ConsensusSnapshotRecord]:
    """DB-01（#469）：每檔**最新**版本的完整快照，結果與 `storage.latest_consensus_snapshots(symbols, source=…)` 逐項相同，
    但只把「最新版本不同於已發布版本」的那幾檔從資料庫讀回完整 JSON——其餘直接重用呼叫端已經讀好的已發布版本
    （掃描之間絕大多數股票最新＝已發布）。先用只含識別欄位的窄查詢比對，不為了「有沒有更新版」把整份最新版本再讀一遍。"""
    refs = storage.latest_consensus_versions(list(symbols), source=source.name)
    out: dict[str, ConsensusSnapshotRecord] = {}
    missing: dict[str, str] = {}
    for symbol, ref in refs.items():
        known = published.get(symbol)
        if known is not None and known.snapshot_id == ref.snapshot_id:
            out[symbol] = known
        else:
            missing[symbol] = ref.snapshot_id
    if missing:
        by_id = storage.consensus_snapshots_by_id(list(missing.values()))
        out.update({s: by_id[sid] for s, sid in missing.items() if sid in by_id})
    return out


def _items(storage: Storage, source: AnalystSource, symbols: Sequence[str],
           today: date, p_max: Decimal, d_max: Decimal,
           target_month_rule: str,
           snapshots: Mapping[str, ConsensusSnapshotRecord] | None = None,
           states: Mapping[str, ConsensusRefreshState] | None = None) -> list[dict]:
    """`snapshots`（#435）：呼叫端已經在同一個一致性讀取裡讀好的版本（通常是已發布版本）；
    不給＝最新版本（分析師資料頁與更新流程）。`states`（DB-01／#469）：呼叫端同一個請求內已經讀好的更新狀態；
    不給＝這裡讀一次。排行榜一次請求會算好幾組項目，各讀一次就是重複讀同一張表。"""
    if snapshots is None:
        snapshots = storage.latest_consensus_snapshots(symbols, source=source.name)
    if states is None:
        states = storage.consensus_refresh_states()
    items = []
    for symbol in symbols:
        rec = snapshots.get(symbol)
        st = states.get(symbol)
        failure = st if (st is not None and st.source == source.name
                         and st.error is not None) else None
        if rec is None:
            items.append(_empty_item(symbol, "source_error",
                                     f"source_error: {failure.error}", today=today)
                         if failure else _empty_item(symbol, "no_data", _NOT_REFRESHED,
                                                     today=today))
            continue
        item = _snapshot_item(snapshot_from_dict(rec.snapshot), today, p_max, d_max,
                              target_month_rule, quote=rec.snapshot.get("quote"))
        item["snapshot_id"] = rec.snapshot_id          # #435：這一項來自哪一個共識版本
        if rec.snapshot.get("no_coverage"):            # #462：畫面顯示「無分析師覆蓋」，不是失敗
            item["no_coverage"] = True
        if rec.snapshot.get("dual_class"):             # #461：畫面標示「共識合併自 GOOGL＋GOOG」
            item["dual_class"] = rec.snapshot["dual_class"]
        if rec.snapshot.get("archive"):                # #436：保存開啟時才有（歷史涵蓋月數、最早事件）
            item["archive"] = rec.snapshot["archive"]
        if failure is not None and failure.attempted_day > rec.as_of:
            # 最新一次嘗試失敗：沿用上一份成功資料，as_of 照實是那一天。
            item["refresh_error"] = {"day": failure.attempted_day,
                                     "message": failure.error}
        items.append(item)
    return items


def _universe_items(storage: Storage, source: AnalystSource,
                    opportunity: dict, today: date,
                    target_month_rule: str,
                    snapshots: Mapping[str, ConsensusSnapshotRecord] | None = None,
                    states: Mapping[str, ConsensusRefreshState] | None = None) -> list[dict]:
    """這位使用者母體裡每一檔的清單項目（含依其門檻算出的 `gate`）——
    共識清單與搜尋（`selected_items()`）共用同一份，入選集合不會分家。"""
    universe = search_universe.resolve_universe(opportunity)
    return _items(storage, source, universe.symbols, today,
                  _pct_to_ratio(opportunity["percentile_max"]),
                  _pct_to_ratio(opportunity["dispersion_max"]), target_month_rule,
                  snapshots=snapshots, states=states)


def watch_items(storage: Storage, source: AnalystSource, symbols: Sequence[str],
                opportunity: dict, today: date, *,
                target_month_rule: str = DEFAULT_TARGET_MONTH_RULE,
                snapshots: Mapping[str, ConsensusSnapshotRecord] | None = None,
                states: Mapping[str, ConsensusRefreshState] | None = None) -> list[dict]:
    """「我的關注」（V3-02／#411）每一檔的清單項目，與共識清單同一個形狀；
    `gate` 依這位使用者的門檻計算，但呼叫端**不**用它過濾——關注不受門檻限制。"""
    return _items(storage, source, list(symbols), today,
                  _pct_to_ratio(opportunity["percentile_max"]),
                  _pct_to_ratio(opportunity["dispersion_max"]), target_month_rule,
                  snapshots=snapshots, states=states)


def selected_items(storage: Storage, source: AnalystSource,
                   opportunity: dict, today: date, *,
                   target_month_rule: str = DEFAULT_TARGET_MONTH_RULE,
                   snapshots: Mapping[str, ConsensusSnapshotRecord] | None = None,
                   states: Mapping[str, ConsensusRefreshState] | None = None) -> list[dict]:
    """共識清單裡 `gate.selected` 的項目（母體順序）——機會搜尋（OS-04／
    #393）省略 `symbols` 時的預設集合，與 `consensus_view()` 逐項相同。
    `snapshots`（#435）：排行榜傳入已發布版本，推薦名單因此在掃描期間維持上一版。"""
    return [i for i in _universe_items(storage, source, opportunity, today,
                                       target_month_rule, snapshots=snapshots, states=states)
            if i["gate"]["selected"]]


def consensus_view(storage: Storage, source: AnalystSource | None,
                   opportunity: dict, today: date, *,
                   rules: ConsensusRules = DEFAULT_RULES,
                   target_month_rule: str = DEFAULT_TARGET_MONTH_RULE,
                   refresh_symbols: Sequence[str] | None = None) -> dict:
    """`GET /api/opportunity/consensus` 的完整回應。`opportunity` 是
    `opportunity_settings.effective()` 的輸出（門檻為百分比 0–100）。

    `refresh_symbols`＝每日更新母體（`refresh_universe()`）：使用者母體裡不在
    其中的代號永遠不會被更新，不算 `not_built`，另列在 `out_of_scope`／
    `out_of_scope_symbols`。`None`＝不區分（全部視為在更新範圍內）。"""
    universe = search_universe.resolve_universe(opportunity)
    thresholds = {"percentile_max": opportunity["percentile_max"],
                  "dispersion_max": opportunity["dispersion_max"]}
    if source is None:
        items: list[dict] = []
        source_view = {"configured": False, "name": None, "is_fixture": False}
    else:
        items = _universe_items(storage, source, opportunity, today,
                                target_month_rule)
        source_view = {"configured": True, "name": source.name,
                       "is_fixture": bool(source.is_fixture)}
    outside = (out_of_scope(universe.symbols, refresh_symbols)
               if refresh_symbols is not None and source is not None else [])
    outside_set = set(outside)
    with_data = [i for i in items if i["status"] not in ("no_data", "source_error")]
    coverage = {c: 0 for c in ("complete", "partial", "unknown")}
    for i in with_data:
        coverage[i["coverage"]] = coverage.get(i["coverage"], 0) + 1
    body = {
        "source": source_view,
        "universe": {"id": universe.id, "label": universe.label,
                     "provisional": universe.provisional,
                     # 清單版本日期（S&P 500 成分股，#404）；自訂清單為 null。
                     "version_date": universe.version_date,
                     "symbols": len(universe.symbols),
                     "with_data": len(with_data),
                     "insufficient": sum(1 for i in with_data
                                         if i["status"] in _INSUFFICIENT),
                     # 還沒建立（沒有快取、也還沒失敗過）的檔數（LIVE-T4／
                     # #400）：搜尋頁據此顯示「資料建立中」，不顯示空結果。
                     # 超出每日更新母體的不算（它們不會被建立，`out_of_scope`）。
                     "not_built": sum(1 for i in items
                                      if i["reasons"] == [_NOT_REFRESHED]
                                      and i["symbol"] not in outside_set),
                     "out_of_scope": len(outside),
                     "out_of_scope_symbols": outside,
                     "coverage": coverage,
                     "as_of": max((i["as_of"] for i in items if i["as_of"]),
                                  default=None)},
        "thresholds": thresholds,
        "rules": rules_view(rules, target_month_rule),
        "items": items,
    }
    if source is None:
        body["message"] = NOT_CONFIGURED_MESSAGE
    return body


# ---------- 個股詳細資料（LIVE-T2／#399） ----------

def save_detail(storage: Storage, source: AnalystSource, snap: ConsensusSnapshot, *,
                snapshot_id: str | None = None) -> None:
    """與 Snapshot 同一次計算的明細（#435：同一個 `snapshot_id`，版本化保存）。"""
    storage.save_consensus_detail(ConsensusDetailRecord(
        symbol=snap.symbol, as_of=snap.as_of.isoformat(), source=source.name,
        detail=detail_to_dict(snap),
        computed_at=(snap.computed_at or datetime.now(timezone.utc)).isoformat(),
        snapshot_id=snapshot_id))


def _float_fields(row: dict, names: Sequence[str]) -> dict:
    return {k: (float(v) if k in names and v is not None else v) for k, v in row.items()}


#: Yahoo 自家共識對照的固定說明（畫面原文；不是獨立第三方驗證、不是計算依據）。
CROSS_CHECK_NOTE = "Yahoo 自家公布的共識，非獨立第三方驗證；策略計算仍以本系統逐券商平均為準"


def first_level_view(snap: ConsensusSnapshot, percentile_max_pct, rules: ConsensusRules) -> dict:
    """V3.1-T16（#437）：機會頁展開第一層的衍生值——後端算好，前端只顯示。

    - `range`：最低／平均／最高目標價（快照本來就算好的 low／mean／high，分割換算後）。
    - `fresh`：近 F（預設 90）天有更新的券商數與比例（快照的 `freshness_share` × 有效券商數）。
    - `cross_check`：本系統平均與有效券商數 vs Yahoo 公布的平均與分析師人數、兩者差異；只供對照，
      不參與計算、不設門檻（L9）。
    - `pr_threshold`：第一道門檻（PR 門檻）換算成分歧率的界線，用同一個 midrank 函式
      （`consensus.percentile_threshold`）；有效月份不足 `h_min`、沒有排序時為 `None`。"""
    n = snap.n_analysts
    fresh = (round(float(snap.freshness_share) * n)
             if snap.freshness_share is not None and n else None)
    cross = None
    if snap.cross_check is not None:
        theirs = snap.cross_check.consensus_mean_from_source
        diff = (float(snap.mean - theirs) if snap.mean is not None and theirs is not None
                else None)
        cross = {"ours_mean": _float_or_none(snap.mean), "ours_n": n,
                 "yahoo_mean": _float_or_none(theirs),
                 "yahoo_n": snap.cross_check.n_from_source,
                 "diff": diff,
                 "diff_pct": (round(diff / float(theirs) * 100, 2)
                              if diff is not None and theirs else None),
                 "note": CROSS_CHECK_NOTE}
    # 有效月份不足 h_min（預設 24）時不排序：第一道門檻本來就過不了，不畫一條誤導的門檻線。
    ranked = (snap.percentile is not None and snap.history
              and snap.history_points >= rules.h_min)
    threshold = (consensus.percentile_threshold([d for _, d in snap.history],
                                                _pct_to_ratio(percentile_max_pct))
                 if ranked else None)
    return {"range": {"low": _float_or_none(snap.low), "mean": _float_or_none(snap.mean),
                      "high": _float_or_none(snap.high)},
            "fresh": {"days": rules.freshness_days, "count": fresh, "total": n,
                      "share": _float_or_none(snap.freshness_share)},
            "cross_check": cross,
            "pr_threshold": threshold}


def _float_or_none(x) -> float | None:
    return None if x is None else float(x)


def detail_view(storage: Storage, source: AnalystSource | None, symbol: str,
                opportunity: dict, today: date, *,
                rules: ConsensusRules = DEFAULT_RULES,
                target_month_rule: str = DEFAULT_TARGET_MONTH_RULE,
                states: Mapping[str, ConsensusRefreshState] | None = None) -> dict:
    """`GET /api/opportunity/consensus-detail/{symbol}` 的完整回應——只讀快取。

    `item` 與共識清單的項目同一個形狀、同一份計算（含依這位使用者門檻的
    `gate`）；`effective`／`series` 來自同一次更新寫下的明細。明細與 Snapshot
    不是同一天、或不是同一個來源（例如明細寫入前中斷）時不拿來冒充目前的
    明細：`detail_available: false`、兩個清單為空，摘要數字照常。"""
    thresholds = {"percentile_max": opportunity["percentile_max"],
                  "dispersion_max": opportunity["dispersion_max"]}
    body: dict = {"symbol": symbol, "thresholds": thresholds,
                  "rules": rules_view(rules, target_month_rule),
                  "item": None, "effective": [], "series": [],
                  "qualified_points": 0, "detail_available": False}
    if source is None:
        body["source"] = {"configured": False, "name": None, "is_fixture": False}
        body["message"] = NOT_CONFIGURED_MESSAGE
        return body
    body["source"] = {"configured": True, "name": source.name,
                      "is_fixture": bool(source.is_fixture)}
    # V3.1-T14（#435）：與排行榜同一個**已發布**版本；摘要、券商明細、每月序列都出自同一個
    # snapshot_id，在一次一致性讀取裡讀完（不會一半新一半舊）。
    with storage.snapshot_read():
        snaps = published_snapshots(storage, source, [symbol])
        [item] = _items(storage, source, [symbol], today,
                        _pct_to_ratio(opportunity["percentile_max"]),
                        _pct_to_ratio(opportunity["dispersion_max"]), target_month_rule,
                        snapshots=snaps, states=states)
        sid = item.get("snapshot_id")
        rec = storage.get_consensus_detail_by_id(sid) if sid else None
        if symbol not in snaps:
            # 有資料但從沒發布：照實標「尚未發布」，不拿最新版冒充已發布。
            latest = storage.latest_consensus_snapshots([symbol], source=source.name).get(symbol)
            if latest is not None:
                item["unpublished_as_of"] = latest.as_of
    body["item"] = item
    if symbol in snaps:
        # V3.1-T16（#437）：第一層要的衍生值，全部出自同一個已發布版本（同一份快照）。
        body.update(first_level_view(snapshot_from_dict(snaps[symbol].snapshot),
                                     opportunity["percentile_max"], rules))
    if rec is None or rec.source != source.name or rec.as_of != item["as_of"]:
        return body
    body["effective"] = [_float_fields(e, ("target_price", "adjusted_price",
                                           "prior_target"))
                         for e in rec.detail["effective"]]
    body["series"] = [_float_fields(p, ("mean", "stdev", "dispersion"))
                      for p in rec.detail["series"]]
    body["qualified_points"] = sum(1 for p in rec.detail["series"] if p["qualified"])
    body["detail_available"] = True
    return body


def trend_views(storage: Storage, source: AnalystSource | None, items: Mapping[str, dict],
                published: Mapping[str, ConsensusSnapshotRecord], symbols: Sequence[str],
                opportunity: dict, *, rules: ConsensusRules = DEFAULT_RULES) -> dict[str, dict]:
    """V3.3-C（#449）：排行榜每一列的精簡 Trend Chart 資料，**隨排行榜同一次回應批次帶回**（`symbols`＝目前
    分頁要顯示的那些列；不預載全部 505 檔、不是每檔一個請求）。只讀資料庫、0 次上游請求。

    每一筆都出自這一檔**已發布的那一個版本**（`snapshot_id` 與排行榜列的共識同一個）：序列、目前分歧率、PR 門檻
    線（`first_level_view` 用同一個 midrank 函式換算）全部綁同一版；明細與這一檔現在的共識不是同一天、同一個來源
    （寫入前中斷）時不拿來冒充——那一檔沒有 `trend`，畫面寫「走勢圖尚未產生」。序列只帶畫圖需要的
    `on`／`dispersion`／`qualified`（讀數用），數值與展開明細的 `consensus_detail.series` 逐點相同。"""
    if source is None:
        return {}
    wanted = [s for s in dict.fromkeys(symbols)
              if s in published and (items.get(s) or {}).get("snapshot_id") == published[s].snapshot_id]
    details = storage.consensus_details_by_ids([published[s].snapshot_id for s in wanted])
    out: dict[str, dict] = {}
    for symbol in wanted:
        snap_rec = published[symbol]
        item = items[symbol]
        rec = details.get(snap_rec.snapshot_id)
        if rec is None or rec.source != source.name or rec.as_of != item.get("as_of"):
            continue
        view = first_level_view(snapshot_from_dict(snap_rec.snapshot),
                                opportunity["percentile_max"], rules)
        series = [{"on": p["on"], "dispersion": _float_or_none(p.get("dispersion")),
                   "qualified": bool(p["qualified"])} for p in rec.detail["series"]]
        out[symbol] = {
            "snapshot_id": snap_rec.snapshot_id, "as_of": item.get("as_of"),
            "current": {"dispersion": item.get("dispersion"), "as_of": item.get("as_of")},
            "series": series, "pr_threshold": view["pr_threshold"],
            "valid_months": sum(1 for p in series if p["qualified"] and p["dispersion"] is not None),
        }
    return out


# ---------- 每日摘要 ----------

def digest_counts(storage: Storage, source: AnalystSource | None,
                  today: date, universe: Sequence[str] = (), *,
                  metrics_enabled: bool = True) -> dict | None:
    """今天（同一來源）的更新統計；來源未設定回 `None`。入選數以預設門檻
    （#389 §6：PR ≥ 80／分歧率 ≤ 10%）計算——門檻是每位使用者自己的設定，
    摘要只看全站。

    V2-02／#403：`universe`＝每日更新範圍（`refresh_universe()`）；
    `not_reached`＝其中這個交易日還沒被嘗試過的檔數（公平輪替還沒輪到）。
    V3.1-T0（#430）：沒有任何自動排程，所以不再有排程執行紀錄（`cron`）；實際
    發生過的更新看 `job_runs`。"""
    if source is None:
        return None
    states = storage.consensus_refresh_states()
    wanted = list(dict.fromkeys(universe))
    not_reached = sum(
        1 for s in wanted
        if (st := _own(states.get(s), source)) is None
        or not _same_trading_day(st.attempted_day, today))
    p_max = _pct_to_ratio(DEFAULT_PERCENTILE_MAX)
    d_max = _pct_to_ratio(DEFAULT_DISPERSION_MAX)
    day = today.isoformat()
    attempted = [st for st in storage.consensus_refresh_states().values()
                 if st.source == source.name and st.attempted_day == day]
    ok_symbols = [st.symbol for st in attempted if st.error is None]
    snaps = storage.latest_consensus_snapshots(ok_symbols, source=source.name)
    todays = [snapshot_from_dict(r.snapshot) for r in snaps.values() if r.as_of == day]
    return {"source": source.name, "is_fixture": bool(source.is_fixture),
            "succeeded": len(ok_symbols),
            "failed": len(attempted) - len(ok_symbols),
            "insufficient": sum(1 for s in todays if s.status != "ok"),
            "selected": sum(1 for s in todays
                            if consensus.evaluate_gate(s, p_max, d_max).selected),
            "universe": len(wanted), "not_reached": not_reached}
