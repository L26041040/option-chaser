"""Cboe 429 韌性的控制狀態持久層（SCALE-04／#255，Scaling Foundation）。

包在任何 `Callable[[str], ChainSnapshot]`（今天是
`option_chaser.data.cboe.fetch_chain`）外面——與 `api_app/rate_cache.py`
／`treasury_cache.py`／`dividend_cache.py` 同一個「持久快取包住資料源」
的既有模式，差異是這裡包的不是「要不要重打」的快取，而是「上游現在
讓不讓我打」的限流控制狀態。

**鍵是 `source`（provider-global），不分 symbol**——`docs/spec/
scaling-foundation.md` §8.4 2026-09-06 訂正：沒有證據顯示 Cboe 的
429 限流是 per-symbol，若真是整個 provider 被限流，per-symbol 鍵會
讓使用者「換一個 symbol 繼續打」就繞過封鎖窗，等於 retry storm 換馬甲
繼續打上游。安全預設是整個來源一起封鎖。

**⚠ RL-19（紅線）：這一層完全不碰 chain payload／市場報價**——它只
讀寫 `ChainBackoffEntry`（純控制中繼資料），`snap`（`ChainSnapshot`）
只是原樣穿過這一層，從未被序列化進 backoff 狀態本身。

backoff 狀態讀寫失敗一律 fail-open（比照既有三層快取的既有哲學）：
視同沒有 backoff 狀態，不阻斷主抓取流程——backoff 是韌性機制本身，
它自己的故障不該變成新的單點失敗。
"""
from __future__ import annotations

from datetime import datetime, timedelta, timezone
from typing import Callable

from option_chaser.models import ChainSnapshot, FetchError, RateLimitedError

from .storage import ChainBackoffEntry, Storage

# 上游沒給（或給的值解析不出來）`Retry-After` 時的保守預設封鎖窗。
# **可調，含調成 `timedelta(0)`＝停用**——這是明文要求的 rollback 手段
# （circuit breaker 誤開，會讓功能在 vendor 其實健康時仍不可用）。
DEFAULT_BACKOFF = timedelta(seconds=60)


def _now() -> datetime:
    return datetime.now(timezone.utc)


def _now_iso() -> str:
    return _now().isoformat(timespec="seconds")


def _parse_blocked_until(entry: ChainBackoffEntry | None) -> datetime | None:
    if entry is None or entry.blocked_until is None:
        return None
    try:
        return datetime.fromisoformat(entry.blocked_until)
    except ValueError:
        return None   # 讀不懂的時間戳視同沒有封鎖，fail-open


def _is_blocked(blocked_until: datetime | None, now: datetime) -> bool:
    """`backoff_aware_fetch()`（該不該短路）與 `status()`（該不該回報
    正在封鎖）必須對同一個 entry 給出相反但一致的答案——兩處各自重寫
    一次「現在是不是還在封鎖窗內」曾在 `/code-review` 被抓到是同一個
    判準寫了兩遍（一個判真、一個判假），收斂成單一函式後兩者只能同時
    對或同時錯，不會各自漂移。"""
    return blocked_until is not None and now < blocked_until


def _read(storage: Storage, source: str) -> ChainBackoffEntry | None:
    try:
        return storage.get_chain_backoff(source)
    except Exception:  # noqa: BLE001 — 讀取失敗視同沒有 backoff 狀態
        return None


def _write(storage: Storage, entry: ChainBackoffEntry) -> None:
    try:
        storage.save_chain_backoff(entry)
    except Exception:  # noqa: BLE001 — 寫入失敗不影響這次已經發生的抓取結果
        pass


# SCALE-05（#260）：連續幾次被限流才算「持續性事故」，而不是單次偶發
# 限流——**唯一**判準來源，`is_sustained_incident()` 是全站判斷這件事
# 的唯一函式（AC-6：不得在多處各自硬編碼一次門檻）。可調常數。
INCIDENT_THRESHOLD_FAILURES = 3


def is_sustained_incident(consecutive_failures: int) -> bool:
    """`consecutive_failures` 達門檻＝持續性事故，UI 據此與偶發限流
    使用不同文案（票面：「sustained incident 使用明確 data-source
    文案，與 scenario params/analyze failure 分開」）。純比較，無 I/O。"""
    return consecutive_failures >= INCIDENT_THRESHOLD_FAILURES


def status(storage: Storage, source: str) -> dict | None:
    """`source` 目前 backoff 狀態的使用者可見投影（SCALE-05／#260）。

    這是唯一的 canonical 判斷點——`api_app.main` 判斷「這次抓鏈失敗
    是不是因為限流」與組出要揭露給使用者的 additive metadata，全部
    透過呼叫這個函式，不在多個端點各自重新判斷一次（AC-6）。

    目前**沒有**處於封鎖窗（無 entry，或 `blocked_until` 已過期）一律
    回 `None`——呼叫端據此退回既有「一般 fetch 失敗」分類；這也是既有
    fail-open 哲學的延伸：backoff 狀態讀不到，就當作沒有限流問題，不
    讓可觀測性機制本身的故障變成新的單點失敗（`_read()` 已經是
    fail-open，這裡不需要再包一層 try/except）。

    回傳值只包含**結構化事實**（AC-2：UI 不必解析 `message` 字串就能
    拿到 `blocked_until`／剩餘時間）：
    - `blocked_until`／`retry_after_seconds`：`ChainBackoffEntry` 原樣
      投影。
    - `remaining_seconds`：即時計算的「現在起還要等幾秒」，不是原始
      `Retry-After` 全長——UI 每次 render 重新問一次這個函式才會拿到
      新答案，不會自己拿著一個舊數字倒數到底（那是前端 state 該做的
      事，這裡只保證每次呼叫給的是誠實的當下剩餘量）。
    - `last_success_at`：最近一次成功抓取，獨立於封鎖狀態本身。
    - `incident`：`is_sustained_incident()` 的結果，前端不必自己重新
      判斷一次門檻。
    """
    entry = _read(storage, source)
    blocked_until_dt = _parse_blocked_until(entry)
    now = _now()
    if entry is None or not _is_blocked(blocked_until_dt, now):
        return None
    remaining = max(0, round((blocked_until_dt - now).total_seconds()))
    return {
        "blocked_until": entry.blocked_until,
        "retry_after_seconds": entry.retry_after_seconds,
        "remaining_seconds": remaining,
        "last_success_at": entry.last_success_at,
        "incident": is_sustained_incident(entry.consecutive_failures),
    }


class BlockedByBackoff(FetchError):
    """來源目前在 429 封鎖窗內，這次沒有送出任何上游請求（V3.1-T6／#426：讓批次迴圈分得出
    「這是限流造成的跳過」而不是一般失敗，好把整輪停下來而不是逐檔重試）。刻意仍是
    `FetchError`——既有 `except FetchError` 降級鏈相容性不變，也不是 `RateLimitedError`
    （這次根本沒有問過上游）。"""


def backoff_aware_fetch(storage: Storage, source: str,
                        underlying: Callable[[str], ChainSnapshot],
                        symbol: str, *,
                        default_backoff: timedelta = DEFAULT_BACKOFF
                        ) -> ChainSnapshot:
    """包住 `underlying`——呼叫前先查 `source` 的 provider-global
    backoff 狀態，窗口內直接短路（**`underlying` 完全不會被呼叫，
    零 upstream request**）；成功時清除封鎖狀態並更新
    `last_success_at`；遇到 `RateLimitedError`（HTTP 429）時記錄一次
    觀測並設定／延長封鎖窗（`retry_after_seconds` 有值就用它，否則用
    `default_backoff`）；其餘失敗（一般 `FetchError`／未預期例外）
    原樣往外拋、**不動 backoff 狀態**——那不是限流造成的，不該影響
    下一次是否嘗試。

    窗口內短路拋出一般 `FetchError`（不是 `RateLimitedError`）：這次
    呼叫根本沒有真的問過上游，用「限流專屬」例外型別描述它並不準確；
    且維持 `FetchError` 讓既有 `service.fetch_chain` 的
    `except FetchError: ... yfinance 備援` 邏輯原樣接住，不因為換了
    抓取路徑而改變既有降級鏈相容性。"""
    entry = _read(storage, source)
    blocked_until = _parse_blocked_until(entry)
    now = _now()
    if _is_blocked(blocked_until, now):
        raise BlockedByBackoff(
            f"{source} 目前處於限流封鎖窗（至 {entry.blocked_until} 前不"
            "重打上游）")

    try:
        snap = underlying(symbol)
    except RateLimitedError as e:
        consecutive = (entry.consecutive_failures + 1) if entry is not None else 1
        wait = (timedelta(seconds=e.retry_after_seconds)
               if e.retry_after_seconds is not None else default_backoff)
        _write(storage, ChainBackoffEntry(
            source=source,
            blocked_until=(now + wait).isoformat(timespec="seconds"),
            retry_after_seconds=e.retry_after_seconds,
            consecutive_failures=consecutive,
            observed_at=_now_iso(),
            last_success_at=entry.last_success_at if entry is not None else None))
        raise

    _write(storage, ChainBackoffEntry(
        source=source, blocked_until=None, retry_after_seconds=None,
        consecutive_failures=0,
        observed_at=entry.observed_at if entry is not None else _now_iso(),
        last_success_at=_now_iso()))
    return snap


# ---------------------------------------------------------------------------
# V3.1-T6（#426）：已知持續失敗的來源（例如 Cboe 被 Cloudflare 擋、回 403）
# ---------------------------------------------------------------------------
#
# 上面的 429 封鎖窗只處理「上游明說限流」。Cboe 被 Cloudflare 擋下是另一種：每次都
# 回一般 `FetchError`，不是 429，所以每一檔都白白先試一次 Cboe（本機每檔多花 0.3–
# 0.6 秒，還多扣一次全站保護額度），最後才由 Yahoo 接手。這裡補上「連續失敗達門檻就
# 冷卻」：冷卻期間直接跳過（上游 0 次、也不扣保護額度——跳過發生在 `_vendor_attempt`
# 之前），冷卻結束後放行**一次**探測：成功就恢復原順序，失敗立刻再冷卻。
#
# 狀態存在同一張 `chain_backoff` 表，key 是 `"<source>:unavailable"`，與 429 封鎖窗
# （key＝`"<source>"`）分開——兩者的使用者可見語意不同（限流會揭露 `blocked_until`
# 等事實；這裡只是內部節流，不對使用者說「限流」）。讀寫失敗一律 fail-open。

UNAVAILABLE_THRESHOLD = 3
UNAVAILABLE_COOLDOWN = timedelta(minutes=30)


class SkippedUnavailable(FetchError):
    """來源近期連續失敗、目前在冷卻中，這次沒有送出任何上游請求。"""


def _unavailable_key(source: str) -> str:
    return f"{source}:unavailable"


def unavailability_aware_fetch(storage: Storage, source: str,
                               underlying: Callable[[str], ChainSnapshot],
                               symbol: str, *,
                               threshold: int = UNAVAILABLE_THRESHOLD,
                               cooldown: timedelta = UNAVAILABLE_COOLDOWN,
                               passthrough: tuple[type[BaseException], ...] = ()
                               ) -> ChainSnapshot:
    """包住 `underlying`：連續 `threshold` 次一般失敗後，冷卻 `cooldown` 期間直接丟
    `SkippedUnavailable`（`underlying` 完全不呼叫）。

    - `RateLimitedError`（429）不算在這裡——那是上面 `backoff_aware_fetch` 的事，原樣往外丟。
    - `passthrough`：我們自己擋下的（全站 vendor fuse、使用額度）不是來源的錯，原樣往外丟、
      不計入連續失敗。
    - `threshold <= 0` 或 `cooldown <= 0`＝停用（rollback 開關）：完全不讀寫狀態。
    - 冷卻結束後那一次探測若失敗，連續失敗數仍在門檻以上，會立刻再冷卻一輪。"""
    if threshold <= 0 or cooldown <= timedelta(0):
        return underlying(symbol)
    key = _unavailable_key(source)
    entry = _read(storage, key)
    now = _now()
    until = _parse_blocked_until(entry)
    if _is_blocked(until, now):
        raise SkippedUnavailable(
            f"{source} 近期連續失敗，冷卻中（至 {entry.blocked_until} 前不再嘗試），本次跳過")
    try:
        snap = underlying(symbol)
    except RateLimitedError:
        raise
    except FetchError as e:
        if passthrough and isinstance(e, passthrough):
            raise
        consecutive = (entry.consecutive_failures + 1) if entry is not None else 1
        _write(storage, ChainBackoffEntry(
            source=key,
            blocked_until=((now + cooldown).isoformat(timespec="seconds")
                           if consecutive >= threshold else None),
            retry_after_seconds=None, consecutive_failures=consecutive,
            observed_at=_now_iso(),
            last_success_at=entry.last_success_at if entry is not None else None))
        raise
    if entry is not None and (entry.consecutive_failures or entry.blocked_until):
        _write(storage, ChainBackoffEntry(
            source=key, blocked_until=None, retry_after_seconds=None,
            consecutive_failures=0, observed_at=entry.observed_at,
            last_success_at=_now_iso()))
    return snap
